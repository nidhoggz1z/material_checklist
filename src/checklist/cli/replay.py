
"""Replay through the production generator with isolated storage and transport."""
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx

from checklist.api.contracts import AcceptedInput
from checklist.catalog.publish import Publisher
from checklist.catalog.versions import PublicationError, RuleSnapshot, RuleVersions
from checklist.diagnostics.compare import canonical, compare
from checklist.diagnostics.events import EventLog
from checklist.diagnostics.json_view import readable, response_text
from checklist.jobs.artifacts import ArtifactCorrupt, FileArtifacts
from checklist.jobs.checkpoints import CheckpointConflict, Checkpoints
from checklist.jobs.db import Database, database_path
from checklist.jobs.queue import TaskQueue
from checklist.jobs.submit import SubmissionService
from checklist.models.gateway import Gateway
from checklist.models.profiles import NODES, Profile
from checklist.pipeline.round import Round
from checklist.pipeline.run import run
from checklist.ports import SystemClock
from checklist.runtime_config import ALGORITHM_VERSION, model_configuration, run_configuration
from checklist.sources.ocr import PageText


class ReplayUnavailable(ValueError):
    pass


@dataclass
class History:
    generation: str
    accepted: AcceptedInput
    pages: tuple
    pdf_digest: str | None
    snapshot: RuleSnapshot
    blobs: dict
    profiles: dict
    config: dict
    responses: list
    checkpoints: dict
    rounds: dict


@contextmanager
def open_source(settings):
    root = settings.data_dir
    path = database_path(root)
    if not path.is_file() or not (root / "artifacts").is_dir():
        raise ReplayUnavailable("Missing original state store or artifact directory")
    clock = SystemClock()
    with Database(path).open_reader() as db:
        files = FileArtifacts(root / "artifacts", db, clock)
        yield db, files


def digest(request):
    return sha256(canonical(request).encode("utf-8")).hexdigest()


def _profiles(parameters):
    if not parameters.get("algorithmVersion"):
        raise ReplayUnavailable("Missing original algorithm version")
    try:
        offered = parameters["profiles"]
        if offered.keys() != set(NODES):
            raise ValueError("Incomplete model profile set")
        profiles = {name: Profile(**data) for name, data in offered.items()}
    except (KeyError, TypeError, ValueError):
        raise ReplayUnavailable("Missing original model profiles or prompts") from None
    computed = sha256(json.dumps({k: asdict(v) for k, v in profiles.items()}, sort_keys=True).encode()).hexdigest()
    if computed != parameters.get("profilesDigest"):
        raise ReplayUnavailable("Original prompt and model profile digest does not match")
    return profiles


def _frozen_settings(settings, parameters):
    try:
        control = parameters["modelControl"]
        return replace(settings, model_kind=control["kind"], fixed_non_thinking=control["fixed"],
                       non_thinking_control=canonical(control["body"]) if control["body"] else None,
                       detailed_logs=True)
    except (KeyError, TypeError, ValueError):
        raise ReplayUnavailable("Missing original non-thinking model configuration") from None


def _records(db, files, generation):
    with db.read() as conn:
        rows = conn.execute("""SELECT round,stage,batch,call_no,purpose,state,elapsed_ms,error_code,request_ref,response_ref
                               FROM calls WHERE generation_id=?""", (generation,)).fetchall()
    records = []
    for row in rows:
        record = {key: row[key] for key in ("round", "stage", "batch", "call_no", "purpose", "state", "elapsed_ms", "error_code")}
        for kind in ("request", "response"):
            try:
                value = files.read(row[kind + "_ref"]) if row[kind + "_ref"] else None
            except (ArtifactCorrupt, KeyError):
                value = None
            record[kind] = value
        if record["request"] is not None:
            record["requestDigest"] = digest(record["request"])
        if row["response_ref"] and record["response"] is None:
            record["missingResponse"] = True
        records.append(record)
    return records


def read_history(settings, generation):
    issues = []

    def require(label, get):
        try:
            return get()
        except (ArtifactCorrupt, CheckpointConflict, KeyError, OSError, TypeError, ValueError):
            issues.append(label)
            return None

    with open_source(settings) as (db, files):
        with db.read() as conn:
            task = conn.execute("SELECT * FROM submissions WHERE generation_id=?", (generation,)).fetchone()
            if task is None:
                raise ReplayUnavailable("Unknown generation")
            if conn.execute("""SELECT 1 FROM audit WHERE generation_id=? AND action='DIAGNOSTICS_EXPIRED'""",
                            (generation,)).fetchone():
                raise ReplayUnavailable("Original diagnostic evidence has expired")
            keys = conn.execute("SELECT round,stage,unit FROM checkpoints WHERE generation_id=?",
                                (generation,)).fetchall()
        clock = SystemClock()
        points = Checkpoints(db, files, clock)
        original = require("original request", lambda: files.read(task["input_ref"]))
        configuration = require("frozen configuration", lambda: files.read(task["config_ref"]))
        profiles = None
        if configuration is not None:
            profiles = require("original model profiles, algorithm or prompt versions",
                               lambda: _profiles(configuration["parameters"]))
        pages = require("parsed approval pages", lambda: _pages(points.load(generation, 0, "approval", "pages")))
        try:
            source_digest = points.load(generation, 0, "download", "source")["digest"]
        except (ArtifactCorrupt, CheckpointConflict, KeyError):
            source_digest = None

        def original_rules():
            root = settings.data_dir / "rules"
            if not (root / "blobs").is_dir():
                raise ReplayUnavailable("Missing rule blobs")
            versions = RuleVersions(root, db, files, clock)
            snapshot = versions.load(task["version"])
            blobs = {entry["path"]: versions._read_blob(entry) for entry in snapshot.manifest["files"]}
            return snapshot, blobs

        rule_data = require(f"rule snapshot {task['version']}", original_rules)
        rounds, cached = {}, {}
        for number, stage, unit in keys:
            if stage == "round" and unit == "result":
                record = require(f"round {number} result", lambda: points.load(generation, number, stage, unit))
                if record is not None:
                    rounds[number] = record
            elif stage in NODES:
                record = require(f"round {number} {stage}/{unit} checkpoint",
                                 lambda: points.load(generation, number, stage, unit))
                if record is not None:
                    cached[number, stage, unit] = record
        if not rounds:
            issues.append("original round results")
        records = _records(db, files, generation)
    if issues:
        raise ReplayUnavailable("Missing or invalid evidence: " + ", ".join(issues))
    snapshot, blobs = rule_data
    accepted = AcceptedInput(original["original"], original["normalized"])
    return History(generation, accepted, pages, source_digest, snapshot, blobs, profiles, configuration,
                   records, cached, rounds)


def _pages(records):
    pages = tuple(PageText.from_record(record) for record in records)
    if not pages:
        raise ReplayUnavailable("No parsed approval pages")
    for number, page in enumerate(pages, 1):
        verified = PageText.build(number, page.text, method=page.method, quality=page.quality, tables=page.tables)
        if page.page_no != number or page.digest != verified.digest:
            raise ReplayUnavailable(f"Invalid approval page {number}")
    return pages


class RecordedTransport:
    def __init__(self, records, live_nodes, client):
        self.records = {}
        self.live_nodes, self.client = live_nodes, client
        self.counts = {"recorded": 0, "live": 0}
        self.issues = []
        for row in records:
            key = row["round"], row["stage"], row["batch"], row["call_no"]
            if key in self.records:
                raise ReplayUnavailable(f"Duplicate recorded response {key}")
            self.records[key] = row

    async def __call__(self, key, number, request, profile, timeout):
        _, round, node, batch = key
        if node in self.live_nodes:
            self.counts["live"] += 1
            return await self.client.post(profile.endpoint, json=request["body"], timeout=timeout,
                                          follow_redirects=False)
        label = f"round {round}/{node}/{batch}/{number}"
        record = self.records.get((round, node, batch, number))
        if record is None or not record.get("request") or record.get("requestDigest") != digest(request):
            return self._missing(f"Missing or nonmatching recorded request for {label}")
        raw = record.get("response")
        if raw is None and (record.get("missingResponse") or record["state"] not in
                            {"TRANSIENT", "CANCELLED", "INTERRUPTED"}):
            return self._missing(f"Missing recorded response for {label}")
        self.counts["recorded"] += 1
        if raw is None:
            raise httpx.ConnectError("Recorded transport did not receive a response")
        return httpx.Response(raw["status"], text=response_text(raw["body"]),
                              headers={"x-request-id": raw["requestId"]} if raw.get("requestId") else {})

    def _missing(self, issue):
        self.issues.append(issue)
        raise ReplayUnavailable(issue)


class InputPages:
    def __init__(self, points, pages):
        self.points, self.pages = points, pages

    async def run(self, job):
        self.points.save(job.claim.generation_id, 0, "approval", "pages", "pages",
                         [page.record() for page in self.pages], processing_round=job.claim.round_number)
        return self.pages


def _blocked(_request):
    raise RuntimeError("Network disabled for recorded runs")


def _save(path, document):
    path.write_text(json.dumps(readable(document), ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


async def execute(settings, accepted, pages, *, output, model, profiles, records, live_nodes, key=None,
                  transport=None, rules_dir=None, history=None, checkpoints=None, reparse=False, journal=None):
    clock = SystemClock()
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    run_id = journal.folder.name if journal else uuid4().hex
    destination = output / run_id
    destination.mkdir(exist_ok=journal is not None)
    _save(destination / "manifest.json", {"replayId": run_id, "state": "RUNNING"})
    try:
        with TemporaryDirectory(dir=output, prefix=".checklist-work-") as work:
            root = Path(work)
            db = Database(root / "isolated.sqlite3")
            with db.open():
                files = FileArtifacts(root / "artifacts", db, clock)
                versions = RuleVersions(root / "rules", db, files, clock)
                if history is None:
                    version = Publisher(versions).import_directory(rules_dir)
                else:
                    version = versions.publish(history.snapshot.manifest, history.snapshot.indexes, history.blobs)
                    if version != history.snapshot.version:
                        raise ReplayUnavailable("The original rule version could not be reconstructed")
                points = Checkpoints(db, files, clock)
                config = run_configuration(settings, profiles)
                submission = SubmissionService(db, files, versions, clock, settings, configuration=lambda: config,
                                               on_cancel=lambda _: None, on_wake=lambda: None)
                submission.accept(accepted)
                queue = TaskQueue(db, files, clock)
                claim = queue.claim()
                log = EventLog(root / "logs", root / "traces", clock, detailed=True)
                requester = transport if live_nodes else httpx.MockTransport(_blocked)
                headers = {"authorization": f"Bearer {key}"} if key and live_nodes else {}
                async with httpx.AsyncClient(transport=requester, headers=headers, trust_env=False) as client:
                    dispatcher = RecordedTransport(records, live_nodes, client)
                    gateway = Gateway(client, profiles, settings, points, log, respond=dispatcher, journal=journal)
                    engine = Round(versions, InputPages(points, pages), gateway)
                    imported = 0

                    async def generate(job, context, day):
                        nonlocal imported
                        number = job.claim.round_number
                        for (candidate_round, stage, unit), data in (checkpoints or {}).items():
                            if candidate_round == number:
                                points.save(job.claim.generation_id, number, stage, unit, "decisions", data)
                                imported += 1
                        original = history.rounds.get(number, {}) if history else {}
                        return await engine.generate(job, context, original.get("runDate", day))

                    try:
                        await run(queue.control(claim), engine.prepare, generate, log=log)
                    finally:
                        # Capture attempts while the isolated database and artifacts still exist.
                        recording = {"schemaVersion": 1, "configuration": config.parameters,
                                     "records": _records(db, files, claim.generation_id)}
                        if journal:
                            journal.write("responses.json", recording)
                            errors = root / "traces" / claim.generation_id / "errors"
                            journal.write("生成异常.json", [json.loads(file.read_text(encoding="utf8"))
                                                        for file in sorted(errors.glob("*.json"))])
                        else:
                            _save(destination / "responses.json", recording)
                if dispatcher.issues:
                    raise ReplayUnavailable("; ".join(dispatcher.issues))
                with db.read() as conn:
                    state, reason, pointer = conn.execute("SELECT state,reason,terminal_ref FROM submissions").fetchone()
                    computed_rounds = [row[0] for row in conn.execute(
                        "SELECT round FROM checkpoints WHERE stage='round' AND unit='result' ORDER BY round")]
                rounds = {number: points.load(claim.generation_id, number, "round", "result")
                          for number in computed_rounds}
                simulated = files.read(pointer) if pointer else None
                result = rounds.get(computed_rounds[-1], {}) if computed_rounds else {}
                _save(destination / "result.json", {"rounds": rounds, "result": result})
                if not result and state != "DONE":
                    raise ReplayUnavailable(f"Generation did not reach a valid round: {reason or state}")
                summary = {"schemaVersion": 1, "replayId": run_id, "generationId": history.generation if history else None,
                           "mode": model, "state": state, "reason": reason, "ruleVersion": version,
                           "promptVersion": config.prompt_version, "calls": dispatcher.counts,
                           "reusedCheckpoints": imported, "reparsed": reparse,
                           "simulatedCallback": simulated, "algorithmVersion": ALGORITHM_VERSION}
                if live_nodes:
                    summary["liveTargets"] = sorted({profiles[node].endpoint for node in live_nodes})
                    summary["sentDataScope"] = "model inputs required by the selected nodes"
                if history:
                    summary["sourceAlgorithmVersion"] = history.config["parameters"]["algorithmVersion"]
                    original_result = history.rounds[max(history.rounds)]
                    summary["comparison"] = compare(original_result, result)
                    _save(destination / "comparison.json", summary["comparison"])
                _save(destination / "manifest.json", summary)
                return summary
    except (ReplayUnavailable, PublicationError, OSError, sqlite3.Error) as exc:
        _save(destination / "manifest.json", {"replayId": run_id, "state": "ERROR",
                                             "error": str(exc) if isinstance(exc, ReplayUnavailable) else type(exc).__name__})
        raise


async def replay(settings, history, *, output, model="recorded", from_stage=None, env=None,
                 transport=None, pdf=None, ocr_pages=None):
    env = os.environ if env is None else env
    if model not in {"recorded", "live"}:
        raise ReplayUnavailable("Unknown replay model mode")
    if from_stage not in (None, "approval", *NODES):
        raise ReplayUnavailable("Unknown recomputation stage")
    parameters = history.config["parameters"]
    changed_algorithm = parameters["algorithmVersion"] != ALGORITHM_VERSION
    if changed_algorithm and (model == "recorded" or from_stage in NODES[1:]):
        raise ReplayUnavailable("Original algorithm version is incompatible with recorded decisions")
    frozen = _frozen_settings(settings, parameters)
    try:
        values = parameters.get("runtime", {}).get("values", {})
        keys = ("model_temperature", "model_output_limit", "word_batch_size", "grc_batch_size")
        frozen = replace(frozen, **{k: values[k] for k in keys if k in values},
                         total_budget_seconds=history.config["totalBudgetSeconds"],
                         callback_reserve_seconds=history.config["callbackReserveSeconds"])
    except (KeyError, ValueError):
        raise ReplayUnavailable("Missing original task time budget") from None
    pages, profiles, key = history.pages, history.profiles, None
    boundary = NODES.index(from_stage) if from_stage in NODES else 0
    if from_stage == "approval":
        if pdf is None:
            raise ReplayUnavailable("Reparsing requires the original PDF")
        if not history.pdf_digest:
            raise ReplayUnavailable("Missing original PDF digest")
        from .test_run import read_pdf
        pages = read_pdf(pdf, ocr_pages, settings=settings, expected=history.pdf_digest, env=env)
    elif pdf is not None or ocr_pages is not None:
        raise ReplayUnavailable("PDF and OCR fixtures require --from approval")
    live_nodes = set()
    reusable = {identity: value for identity, value in history.checkpoints.items()
                if identity[1] in NODES[:boundary]}
    if model == "live":
        configured, key = model_configuration(settings, env)
        live_nodes = set(NODES[boundary:])
        if boundary:
            live_control = run_configuration(settings, configured).parameters["modelControl"]
            if live_control != history.config["parameters"]["modelControl"]:
                raise ReplayUnavailable("Reusing checkpoints requires the original non-thinking control")
        if not boundary:
            frozen = replace(settings, detailed_logs=True)
        profiles = {node: configured[node] if node in live_nodes else history.profiles[node] for node in NODES}

    needed = set(NODES[boundary:]) - live_nodes
    missing = []
    for record in history.responses:
        if record["stage"] in needed:
            if record.get("request") is None or record.get("missingResponse") or (
                    record.get("response") is None and record["state"] not in {"TRANSIENT", "CANCELLED", "INTERRUPTED"}):
                missing.append(f"round {record['round']}/{record['stage']}/{record['batch']}/{record['call_no']}")
    if missing:
        raise ReplayUnavailable("Missing recorded evidence: " + ", ".join(sorted(missing)))
    return await execute(frozen, history.accepted, pages, output=output, model=model, profiles=profiles,
                         records=history.responses, live_nodes=live_nodes, key=key, transport=transport,
                         history=history, checkpoints=reusable, reparse=from_stage == "approval")
