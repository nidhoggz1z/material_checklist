"""Best-effort operational events; required checkpoint commits use FileArtifacts."""
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from threading import Lock
from uuid import uuid4

from checklist.ports import Clock

from .errors import Incident, error_chain
from .json_view import readable


NO_RESPONSE = object()
_BEIJING = timezone(timedelta(hours=8))
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}")
_LOGGER = logging.getLogger("checklist.diagnostics")


def _component(value: str) -> str:
    if not _SAFE_ID.fullmatch(value):
        raise ValueError("Diagnostic path requires an internal identifier")
    return value


class EventLog:
    def __init__(self, logs: Path, traces: Path, clock: Clock, *, detailed: bool, db=None):
        self.logs = Path(logs)
        self.traces = Path(traces)
        self.clock = clock
        self.detailed = detailed
        self._lock = Lock()
        self.db = db

    def folder(self, generation):
        _component(generation)
        if self.db:
            with self.db.read() as conn:
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name='task_folders'").fetchone():
                    row = conn.execute("SELECT folder,detailed FROM task_folders WHERE generation_id=?",
                                       (generation,)).fetchone()
                    if row:
                        from .report import local_path
                        return local_path(self.logs, *row["folder"].split("/")), bool(row["detailed"])
        return self.traces / generation, self.detailed

    def path(self, generation):
        return self.folder(generation)[0]

    def summary(self, generation: str, stage: str, outcome: str, *, elapsed_ms: int = 0,
                error: bool = False) -> bool:
        now = datetime.fromtimestamp(self.clock.utc_ms() / 1000, _BEIJING)
        record = dict(timestamp=now.isoformat(timespec="milliseconds"),
                      generationId=_component(generation), stage=_component(stage),
                      outcome=_component(outcome), elapsedMs=int(elapsed_ms))
        if stage == "admission" and error:
            record["requestId"] = record.pop("generationId")
        from .report import local_path
        try:
            target = local_path(self.logs, now.date().isoformat(), "error.txt" if error else "application.txt")
        except ValueError:
            _LOGGER.warning("Unsafe operational log path")
            return False
        try:
            with self._lock:
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            return True
        except OSError as exc:
            _LOGGER.warning("Operational log unavailable at %s (%s)", target, type(exc).__name__)
            return False

    def call(self, generation: str, round_number: int, stage: str, batch: str, call_no: int,
             *, request: object, response: object = NO_RESPONSE, elapsed_ms: int,
             outcome: str, parsed: object = None, skipped: str | None = None) -> bool:
        started_logging = self.summary(generation, stage, outcome, elapsed_ms=elapsed_ms)
        if not self.detailed:
            return started_logging
        if not 1 <= round_number <= 3 or call_no < 1:
            raise ValueError("Invalid diagnostic round or call number")
        relative = ("rounds", f"{round_number:02d}", "calls", _component(stage), _component(batch),
                    str(call_no), "event.json")
        record = dict(generationId=generation, stage=stage, round=round_number, batch=batch,
                      callNo=call_no, request=request, hasResponse=response is not NO_RESPONSE,
                      elapsedMs=elapsed_ms, outcome=outcome, skipped=skipped, parsed=parsed,
                      finishedAt=self.clock.utc_ms())
        if response is not NO_RESPONSE:
            record["response"] = response
        return self._event(generation, relative, record) and started_logging

    def download(self, generation: str, record: dict) -> bool:
        if not self.detailed:
            return True
        from .report import _atomic_text, local_path
        try:
            target = local_path(self.path(generation), "approval", "download_event.json")
            _atomic_text(target, json.dumps(readable(record), ensure_ascii=False, allow_nan=False, indent=2))
            return True
        except (OSError, ValueError, sqlite3.Error) as exc:
            _LOGGER.warning("Diagnostic download record unavailable (%s)", type(exc).__name__)
            return False

    def error(self, generation: str, stage: str, round_number: int, incident: Incident,
              exception: BaseException | None = None) -> bool:
        started_logging = self.summary(generation, stage, incident.code, error=True)
        if not self.detailed:
            return started_logging
        identifier = uuid4().hex
        record = dict(asdict(incident), eventId=identifier, stage=stage, round=round_number,
                      generationId=generation, timestamp=self.clock.utc_ms(), chain=error_chain(exception))
        if getattr(exception, "batch", None) is not None:
            record["batch"] = exception.batch
        return self._event(generation, ("errors", f"{identifier}.json"), record) and started_logging

    def _event(self, generation, relative, record):
        from .report import local_path
        try:
            return self._optional_record(local_path(self.path(generation), *relative), record)
        except (OSError, ValueError, sqlite3.Error) as exc:
            _LOGGER.warning("Diagnostic folder unavailable (%s)", type(exc).__name__)
            return False

    def _optional_record(self, target: Path, record: dict) -> bool:
        try:
            self._write_record(target, record)
            return True
        except (OSError, ValueError) as exc:
            _LOGGER.warning("Optional diagnostic record unavailable (%s)", type(exc).__name__)
            return False

    @staticmethod
    def _write_record(target: Path, record: object) -> None:
        from .report import _share_log_file
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False, mode="w", encoding="utf-8") as handle:
                temporary = Path(handle.name)
                json.dump(readable(record), handle, ensure_ascii=False, allow_nan=False, indent=2)
                handle.flush()
                _share_log_file(handle, target.parent)
                os.fsync(handle.fileno())
            os.link(temporary, target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
