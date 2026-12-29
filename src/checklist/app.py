
"""Standalone HTTP service and its single-owner runtime."""
import asyncio
from copy import copy
from contextlib import AsyncExitStack, asynccontextmanager
from hashlib import sha256
import json
import logging
import sqlite3
from uuid import uuid4

import httpx
from fastapi import FastAPI
from fastapi.responses import Response

from checklist.api.auth import TokenVerifier
from checklist.api.internal import create_internal_app, listener
from checklist.api.health import router as health_router
from checklist.api.tasks import task_router
from checklist.catalog.publish import MARKER, MAPPING, Publisher, _read_file
from checklist.catalog.versions import PublicationError, RuleVersions
from checklist.delivery.outbox import Outbox
from checklist.delivery.sender import Sender
from checklist.diagnostics.errors import ProcessingFailure
from checklist.diagnostics.events import EventLog
from checklist.diagnostics.report import Diagnostics, _atomic_text, local_path
from checklist.diagnostics.retention import clean
from checklist.jobs.artifacts import ArtifactCorrupt, FileArtifacts
from checklist.jobs.checkpoints import Checkpoints
from checklist.jobs.db import Database, DatabaseVersionError, database_path
from checklist.jobs.ownership import StorageOwned
from checklist.jobs.queue import TaskQueue
from checklist.jobs.submit import SubmissionService
from checklist.jobs.worker import WorkerPool, database_call
from checklist.models.gateway import Gateway
from checklist.pipeline.round import Round
from checklist.ports import SystemClock
from checklist.runtime_config import network_configuration
from checklist.tuning import ModelSlots, Tuning
from checklist.settings import Settings, service_environment
from checklist.sources.download import DownloadStage
from checklist.sources.mineru import create_ocr
from checklist.sources.ocr import OcrUnavailable
from checklist.sources.pages import PageReader, PageStage


_LOGGER = logging.getLogger("checklist.app")


class Runtime:
    def __init__(self, settings, clock):
        self.settings, self.clock = settings, clock
        self.instance_id = uuid4().hex
        self.log_ready = False
        self.received = 0
        self.accepting = False
        self.db = self.service = self.config = None
        self.rule_version = self.rule_error = self.rule_checked_at = None
        self.marker_digest = None

    def configuration(self):
        if not self.accepting or self.config is None or not self.rule_version:
            return None
        try:
            if self.rules.active_version() != self.rule_version:
                return None
        except (OSError, RuntimeError, sqlite3.Error):
            return None
        return self.config

    def refresh_rules(self):
        self.rule_error = None
        marker = self.settings.rules_dir / MARKER
        try:
            if marker.is_symlink() or marker.is_junction():
                raise PublicationError("Invalid publication marker")
            try:
                with marker.open("rb") as stream:
                    contents = stream.read(2 * 1024 * 1024 + 1)
            except FileNotFoundError:
                contents = None
            if contents is not None:
                if len(contents) > 2 * 1024 * 1024:
                    raise PublicationError("Publication marker exceeds size limit")
                try:
                    mapping_digest = sha256(_read_file(self.settings.rules_dir, MAPPING)).digest()
                except FileNotFoundError:
                    mapping_digest = None
                digest = (sha256(contents).digest(), mapping_digest)
                if digest != self.marker_digest:
                    if self.publisher.detect(self.settings.rules_dir):
                        self.marker_digest = digest
        except (OSError, PublicationError):
            self.rule_error = "RULE_LAYOUT_INVALID"
        try:
            version = self.rules.active_version()
            if version and (version != self.rule_version or self.rule_error):
                self.rules.load(version)
            self.rule_version = version
        except (ArtifactCorrupt, KeyError, OSError, ValueError, sqlite3.Error):
            self.rule_version = None
            self.rule_error = "RULE_SNAPSHOT_UNAVAILABLE"
        self.rule_checked_at = self.clock.utc_ms()


async def _periodic(stop, period, operation):
    while not stop.is_set():
        try:
            await operation()
        except (OSError, sqlite3.Error) as exc:
            _LOGGER.warning("Background storage operation failed (%s)", type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), period)
        except TimeoutError:
            pass


def _client(transport, **options):
    return httpx.AsyncClient(transport=transport, trust_env=False, **options)


def create_app(settings=None, *, env=None, clock=None, transports=None, ocr_provider=None, poll_seconds=1.0,
               rules_refresh_seconds=30.0, shutdown_seconds=10.0):
    if min(poll_seconds, rules_refresh_seconds, shutdown_seconds) <= 0:
        raise ValueError("Service intervals must be positive")
    clock = clock if clock is not None else SystemClock()
    transports = {} if transports is None else transports

    @asynccontextmanager
    async def lifespan(app):
        try:
            site_env = service_environment(env)
            site = settings if settings is not None else Settings.from_env(site_env)
            config_invalid = False
        except (ValueError, OSError):
            site = Settings.from_env({})
            config_invalid = True
        runtime = app.state.runtime = Runtime(site, clock)
        if config_invalid:
            _LOGGER.warning("Invalid standalone settings")
            yield
            return
        async with AsyncExitStack() as stack:
            db = Database(database_path(site.data_dir))
            try:
                stack.enter_context(db.open())
                runtime.db = db
                runtime.files = FileArtifacts(site.data_dir / "artifacts", db, clock)
                await asyncio.to_thread(runtime.files.reconcile)
                runtime.rules = RuleVersions(site.data_dir / "rules", db, runtime.files, clock)
                runtime.publisher = Publisher(runtime.rules)
                runtime.log = EventLog(site.logs_dir, site.data_dir / "traces", clock, detailed=site.detailed_logs, db=db)
                runtime.diagnostics = Diagnostics(db, runtime.files, runtime.log)
                await asyncio.to_thread(runtime.refresh_rules)
            except StorageOwned:
                raise
            except (OSError, sqlite3.Error, DatabaseVersionError) as exc:
                _LOGGER.warning("Standalone storage unavailable (%s)", type(exc).__name__)
                yield
                return

            stop_rules = asyncio.Event()

            async def refresh():
                await asyncio.to_thread(runtime.refresh_rules)

            async def retention():
                if runtime.accepting:
                    await asyncio.to_thread(clean, runtime.diagnostics, runtime.settings.log_retention_days)

            rules_task = asyncio.create_task(_periodic(stop_rules, rules_refresh_seconds, refresh))
            retention_task = None
            pool = delivery = internal_server = internal_task = None
            internal_socket = None
            stop_delivery = asyncio.Event()
            try:
                try:
                    verifier = TokenVerifier.from_env(site, site_env)
                except KeyError:
                    verifier = None
                except (ValueError, OSError) as exc:
                    _LOGGER.warning("Internal identity unavailable (%s)", type(exc).__name__)
                    verifier = None
                app.state.internal = create_internal_app(lambda: runtime, verifier)
                app.state.operations = create_internal_app(lambda: runtime, None, operations_only=True)
                if verifier is not None and site_env.get("CHECKLIST_INTERNAL_PORT"):
                    internal_server, internal_socket = listener(app.state.internal, site_env)
                    internal_task = asyncio.create_task(internal_server.serve(sockets=[internal_socket]))
                try:
                    network = network_configuration(site, site_env, clock, transports.get("image"))
                    provider = ocr_provider
                    if provider is None:
                        provider = create_ocr(site, site_env, transport=transports.get("mineru"))
                        await asyncio.to_thread(provider.prepare)
                    tuning = Tuning(site, site_env, clock, transports, network, provider)
                except OcrUnavailable as exc:
                    _LOGGER.warning("Standalone OCR unavailable (%s)", exc)
                except (KeyError, ValueError, OSError, httpx.InvalidURL) as exc:
                    _LOGGER.warning("Standalone transport configuration unavailable (%s)", type(exc).__name__)
                else:
                    runtime.config = tuning.current.config
                    runtime.settings = tuning.current.site
                    model = await stack.enter_async_context(_client(
                        transports.get("model"), headers={"authorization": f"Bearer {network.model_key}"}))
                    callback = await stack.enter_async_context(_client(transports.get("cp")))
                    checkpoints = Checkpoints(db, runtime.files, clock)
                    queue = TaskQueue(db, runtime.files, clock)
                    slots = ModelSlots(runtime.settings.model_concurrency)
                    runtime.box = Outbox(db, clock, site)
                    runtime.sender = Sender(runtime.box, runtime.files, callback, network.cp_url, network.cp_headers,
                                            on_result=runtime.diagnostics.delivery)

                    runtime.sender.routes = {name: net.cp_url for name, net in tuning.networks.items()}

                    def apply(plan):
                        pool.resize(plan.site.task_concurrency)
                        slots.resize(plan.site.model_concurrency)
                        runtime.settings, runtime.config = plan.site, plan.config

                    async def process(job):
                        try:
                            try:
                                plan = tuning.resolve(runtime.files.read(job.claim.config_ref))
                            except (KeyError, ValueError, ArtifactCorrupt, OSError) as exc:
                                raise ProcessingFailure("SNAPSHOT_INVALID", "任务快照不可用") from exc
                            log = copy(runtime.log)
                            log.detailed = plan.site.detailed_logs
                            gateway = Gateway(model, plan.network.profiles, plan.site, checkpoints, log, slots=slots)
                            downloads = DownloadStage(plan.network.images, runtime.files, checkpoints,
                                                      runtime.service.source_link, log=log)
                            pages = PageStage(downloads, PageReader(plan.provider), checkpoints)
                            await Round(runtime.rules, pages, gateway)(job)
                        finally:
                            runtime.service.release_source(job.claim.generation_id)
                        generation = job.claim.generation_id
                        try:
                            await database_call(runtime.diagnostics.record, generation)
                        except (KeyError, OSError, ValueError, sqlite3.Error) as exc:
                            _LOGGER.warning("Execution report unavailable (%s)", type(exc).__name__)

                    pool = WorkerPool(queue, runtime.settings, process, poll_seconds=poll_seconds)
                    runtime.service = SubmissionService(
                        db, runtime.files, runtime.rules, clock, site,
                        configuration=runtime.configuration, on_cancel=pool.cancel, on_wake=pool.wake,
                        on_request=runtime.diagnostics.record_request)
                    await stack.enter_async_context(pool)
                    runtime.tuning, runtime.apply = tuning, apply
                    retention_task = asyncio.create_task(_periodic(stop_rules, 3600, retention))
                    delivery = asyncio.create_task(_periodic(stop_delivery, poll_seconds, runtime.sender.once))
                    try:
                        marker = local_path(site.logs_dir, "service.json")
                        _atomic_text(marker, json.dumps({
                            "instanceId": runtime.instance_id, "environment": site.environment,
                            "startedAt": clock.utc_ms(), "detailedLogsAtStartup": runtime.settings.detailed_logs,
                        }, indent=2))
                        runtime.log_ready = True
                    except (OSError, ValueError) as exc:
                        _LOGGER.error("Cannot write service.json under %s (%s)", site.logs_dir, type(exc).__name__)
                    runtime.accepting = True
                yield
            finally:
                runtime.accepting = False
                if internal_server is not None:
                    internal_server.should_exit = True
                stop_rules.set()
                stop_delivery.set()
                try:
                    if pool is not None:
                        await pool.drain(shutdown_seconds)
                    if delivery is not None:
                        _, pending = await asyncio.wait({delivery}, timeout=shutdown_seconds)
                        for task in pending:
                            task.cancel()
                        await asyncio.gather(delivery, return_exceptions=True)
                finally:
                    try:
                        await rules_task
                        if retention_task is not None:
                            await retention_task
                        if internal_task is not None:
                            await internal_task
                    finally:
                        if internal_socket is not None:
                            internal_socket.close()

    app = FastAPI(title="Material Checklist Gateway", version="1.0.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None)
    app.state.runtime = Runtime(settings if settings is not None else Settings.from_env({}), clock)
    @app.middleware("http")
    async def identify_instance(request, call_next):
        response = await call_next(request)
        runtime = app.state.runtime
        response.headers["X-Checklist-Instance"] = runtime.instance_id
        if request.method == "POST" and response.status_code in (404, 405) and hasattr(runtime, "log"):
            await asyncio.to_thread(runtime.log.summary, uuid4().hex, "admission",
                                    f"HTTP_{response.status_code}", error=True)
        return response

    app.include_router(task_router())
    app.include_router(health_router)

    async def operations(scope, receive, send):
        target = getattr(app.state, "operations", None)
        if target is None:
            target = Response(status_code=404)
        await target(scope, receive, send)

    app.mount("/internal/v1", operations)
    return app
