"""Persist valid or narrowly rejected CP requests before notifying workers."""
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import sqlite3
from threading import Lock
from urllib.parse import urlsplit
from uuid import uuid4

from checklist.api.contracts import AcceptedInput, RejectedInput
from checklist.catalog.versions import RuleVersions
from checklist.diagnostics.folders import register
from checklist.diagnostics.redact import redact, safe_location
from checklist.ports import Clock
from checklist.settings import Settings

from .artifacts import FileArtifacts
from .db import Database


_LOGGER = logging.getLogger("checklist.submission")
_BEIJING = timezone(timedelta(hours=8))


class SubmissionUnavailable(RuntimeError):
    """The service could not durably accept a submission."""


@dataclass(frozen=True, slots=True)
class RunConfig:
    version: str
    prompt_version: str
    parameters: Mapping[str, object]

    def __post_init__(self):
        if not self.version.strip() or not self.prompt_version.strip():
            raise ValueError("Runtime configuration and prompt must have a version")


def _source_info(value: str) -> dict:
    if not value.lower().startswith(("http://", "https://")):
        return {"locator": value, "volatile": False}
    try:
        parsed = urlsplit(value)
        volatile = bool(parsed.query or parsed.fragment or parsed.username is not None)
    except ValueError:
        volatile = True
    return {"locator": safe_location(value) if volatile else value, "volatile": volatile}


def _freeze_callback(conn, request_id, options):
    if options:
        conn.execute("""INSERT INTO callback_policy(request_id,preset,callback_timeout,callback_attempts)
                        VALUES (?,?,?,?)""", (request_id, options["preset"], options["callback_timeout_seconds"],
                                             options["callback_attempts"]))


class SubmissionService:
    def __init__(self, db: Database, artifacts: FileArtifacts, rules: RuleVersions, clock: Clock,
                 settings: Settings, *, configuration: Callable[[], RunConfig | None],
                 on_cancel: Callable[[str], None], on_wake: Callable[[], None],
                 on_request: Callable[[str, bytes], None] | None = None):
        self.db = db
        self.artifacts = artifacts
        self.rules = rules
        self.clock = clock
        self.settings = settings
        self.configuration = configuration
        self.on_cancel = on_cancel
        self.on_wake = on_wake
        self.on_request = on_request
        self._sources: dict[str, str] = {}
        self._sources_lock = Lock()

    def source_link(self, generation: str) -> str | None:
        with self._sources_lock:
            return self._sources.get(generation)

    def release_source(self, generation: str) -> None:
        with self._sources_lock:
            self._sources.pop(generation, None)

    def accept(self, accepted: AcceptedInput) -> dict:
        generation = uuid4().hex
        data = accepted.normalized
        ids = {key: data[key] for key in ("bsnEvtId", "taskId", "userNo")}
        link = data["replyImageUrl"]
        source = _source_info(link)
        config = self.configuration()
        if config is None:
            raise SubmissionUnavailable("Task configuration unavailable")
        options = config.parameters.get("runtime", {}).get("values", {})
        snapshot = {
            "version": config.version, "promptVersion": config.prompt_version,
            "parameters": redact(config.parameters),
            "totalBudgetSeconds": options.get("total_budget_seconds", self.settings.total_budget_seconds),
            "callbackReserveSeconds": options.get("callback_reserve_seconds", self.settings.callback_reserve_seconds),
        }
        cleaned = {
            "original": redact(accepted.original, protect_identity=False),
            "normalized": redact(data, protect_identity=False), "source": source,
        }
        if source["volatile"]:
            with self._sources_lock:
                self._sources[generation] = link
        committed = False
        try:
            with (
                self.artifacts.prepare("input", cleaned, generation_id=generation) as input_ref,
                self.artifacts.prepare("config", snapshot, generation_id=generation) as config_ref,
                self.db.write() as conn,
            ):
                version = self.rules.active_version(conn)
                if version is None:
                    raise SubmissionUnavailable("No published rule version")
                old = conn.execute("SELECT generation_id FROM latest WHERE bsn_evt_id=?",
                                   (ids["bsnEvtId"],)).fetchone()
                created = self.clock.utc_ms()
                input_ref.register(conn)
                config_ref.register(conn)
                conn.execute(
                    """INSERT INTO submissions(generation_id,bsn_evt_id,task_id,user_no,input_ref,version,
                                                config_ref,state,created_at)
                       VALUES (?,?,?,?,?,?,?,'PENDING',?)""",
                    (generation, ids["bsnEvtId"], ids["taskId"], ids["userNo"], input_ref.id,
                     version, config_ref.id, created),
                )
                if options:
                    register(conn, generation, ids["taskId"], created, options["detailed_logs"])
                    _freeze_callback(conn, generation, options)
                if old:
                    conn.execute(
                        """UPDATE submissions SET state='SUPERSEDED', reason='REPLACED'
                           WHERE generation_id=? AND state IN ('PENDING','PROCESSING')""", (old[0],)
                    )
                    conn.execute(
                        """UPDATE outbox SET state='SUPPRESSED' WHERE generation_id=?
                           AND state IN ('READY','RETRY_WAIT')""", (old[0],)
                    )
                conn.execute(
                    """INSERT INTO latest(bsn_evt_id,generation_id) VALUES (?,?)
                       ON CONFLICT(bsn_evt_id) DO UPDATE SET generation_id=excluded.generation_id""",
                    (ids["bsnEvtId"], generation),
                )
            committed = True
        except (OSError, sqlite3.Error, ValueError) as error:
            raise SubmissionUnavailable("Task storage unavailable") from error
        finally:
            if not committed:
                self.release_source(generation)

        if self.on_request and accepted.raw_body is not None and options.get("detailed_logs"):
            self._notify("request log", self.on_request, generation, accepted.raw_body)
        if old:
            self.release_source(old[0])
            self._notify("cancellation", self.on_cancel, old[0])
        self._notify("wake", self.on_wake)
        return {**ids, "autoReply": "task created"}

    def reject(self, rejected: RejectedInput) -> dict:
        config = self.configuration()
        if config is None:
            raise SubmissionUnavailable("Task configuration unavailable")
        options = config.parameters.get("runtime", {}).get("values", {})
        reserve = options.get("callback_reserve_seconds", self.settings.callback_reserve_seconds)
        rejection_id = uuid4().hex
        reason = "缺少必填字段：" + "、".join(rejected.missing)
        now = self.clock.utc_ms()
        callback = {
            "taskId": rejected.identity["taskId"], "taskStCd": 2,
            "generatedAt": datetime.fromtimestamp(now / 1000, _BEIJING).strftime("%Y-%m-%dT%H:%M:%S"),
            "errorMsg": reason, "paramsJson": "[]",
        }
        try:
            with self.artifacts.prepare("callback", callback) as payload, self.db.write() as conn:
                conn.execute("INSERT INTO rejections VALUES (?,?,?,?)",
                             (rejection_id, rejected.identity["taskId"], reason, now))
                _freeze_callback(conn, rejection_id, options)
                payload.register(conn)
                conn.execute(
                    """INSERT INTO outbox(rejection_id,payload_ref,state,next_at,send_deadline)
                       VALUES (?,?,'READY',?,?)""",
                    (rejection_id, payload.id, now, now + reserve * 1000),
                )
        except (OSError, sqlite3.Error, ValueError) as error:
            raise SubmissionUnavailable("Unable to record rejected submission") from error
        self._notify("wake", self.on_wake)
        return {**rejected.identity, "autoReply": reason}

    @staticmethod
    def _notify(action: str, callback, *args: object) -> None:
        try:
            callback(*args)
        except Exception as error:
            _LOGGER.warning("Committed task notification failed (%s, %s)", action, type(error).__name__)
