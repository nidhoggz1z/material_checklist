
"""Hide expired evidence transactionally before removing its files."""
from datetime import datetime, timedelta, timezone
import re
import shutil

from .report import local_path


_DAY_MS = 86_400_000
_BEIJING = timezone(timedelta(hours=8))
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_GENERATION = re.compile(r"[0-9a-f]{32}")


def _prune(directory, predicate):
    if directory.is_symlink() or directory.is_junction() or not directory.is_dir():
        return
    for path in directory.iterdir():
        if not predicate(path):
            continue
        if path.is_symlink() or path.is_junction():
            continue
        if path.is_dir():
            shutil.rmtree(path)


def clean(diagnostics, days):
    now = diagnostics.log.clock.utc_ms()
    cutoff = now - days * _DAY_MS
    with diagnostics.lock:
        with diagnostics.db.write() as conn:
            conn.execute("""INSERT INTO audit(generation_id,principal,action,reason,created_at)
                SELECT s.generation_id,'system','DIAGNOSTICS_EXPIRED','retention',?
                FROM submissions s
                WHERE s.state IN ('DONE','FAILED','SUPERSEDED') AND s.created_at<=?
                AND NOT EXISTS(SELECT 1 FROM audit a
                               WHERE a.generation_id=s.generation_id AND a.action='DIAGNOSTICS_EXPIRED')
                AND NOT EXISTS(SELECT 1 FROM outbox o WHERE o.generation_id=s.generation_id AND o.state='SENDING')
                AND NOT EXISTS(SELECT 1 FROM calls c WHERE c.generation_id=s.generation_id AND c.state='RUNNING')""",
                         (now, cutoff))
            conn.execute("""UPDATE artifacts SET cleanup_state='HIDDEN'
                WHERE kind IN ('request','response') AND coalesce(expires_at,created_at+?)<=?
                AND generation_id IN (SELECT generation_id FROM audit WHERE action='DIAGNOSTICS_EXPIRED')""",
                         (days * _DAY_MS, now))
            for field in ("request_ref", "response_ref"):
                conn.execute(f"""UPDATE calls SET {field}=NULL
                    WHERE {field} IN (SELECT id FROM artifacts WHERE cleanup_state='HIDDEN')""")
            conn.execute("""DELETE FROM artifacts WHERE cleanup_state='HIDDEN' AND kind IN ('request','response')
                            AND NOT EXISTS(SELECT 1 FROM checkpoints c WHERE c.artifact_ref=artifacts.id)""")
            expired = {row[0] for row in conn.execute(
                "SELECT generation_id FROM audit WHERE action='DIAGNOSTICS_EXPIRED'")}
            folders = conn.execute("""SELECT f.folder FROM task_folders f JOIN audit a USING(generation_id)
                                    WHERE a.action='DIAGNOSTICS_EXPIRED'""").fetchall()
        diagnostics.files.reconcile()
        for (folder,) in folders:
            if not re.fullmatch(r"\d{8}/[\w.-]+_\d{12}(?:_\d+)?", folder):
                continue
            try:
                target = local_path(diagnostics.log.logs, *folder.split("/"))
            except ValueError:
                continue
            if target.is_dir():
                shutil.rmtree(target)
        _prune(diagnostics.log.traces, lambda path: _GENERATION.fullmatch(path.name) and path.name in expired
               and path.stat().st_mtime <= now / 1000)
        cutoff_day = datetime.fromtimestamp(cutoff / 1000, _BEIJING).date().isoformat()
        _prune(diagnostics.log.logs, lambda path: _DAY.fullmatch(path.name) and path.name < cutoff_day)
        replays = local_path(diagnostics.log.traces.parent, "replays")
        _prune(replays, lambda path: _GENERATION.fullmatch(path.name) and path.stat().st_mtime <= cutoff / 1000)
        return len(expired)
