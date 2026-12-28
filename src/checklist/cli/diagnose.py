
"""Export a diagnostic archive from the local owned data directory."""
import os
from pathlib import Path
import tempfile

from checklist.diagnostics.events import EventLog
from checklist.diagnostics.export import export
from checklist.diagnostics.report import Diagnostics
from checklist.ports import SystemClock

from .replay import open_source, ReplayUnavailable


def diagnose(settings, generation, output):
    destination = Path(output)
    with open_source(settings) as (db, files):
        log = EventLog(settings.logs_dir, settings.data_dir / "traces", SystemClock(),
                       detailed=settings.detailed_logs, db=db)
        diagnostics = Diagnostics(db, files, log)
        try:
            stream = export(diagnostics, generation)
        except KeyError:
            raise ReplayUnavailable("Unknown generation or expired diagnostics") from None
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as handle:
                temporary = Path(handle.name)
                for chunk in stream:
                    handle.write(chunk)
            os.replace(temporary, destination)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return destination
