
"""Persist auditable internal operations without retaining credentials."""
import json
import re

from checklist.diagnostics.redact import redact


_GENERATION = re.compile(r"[0-9a-f]{32}")


def record(db, clock, *, who, action, operation, generation=None, purpose=None):
    reason = {"operation": operation}
    if purpose is not None:
        reason["purpose"] = purpose
    with db.write() as conn:
        known = None
        if generation and _GENERATION.fullmatch(generation):
            known = conn.execute("SELECT generation_id FROM submissions WHERE generation_id=?",
                                 (generation,)).fetchone()
        conn.execute("""INSERT INTO audit(generation_id,principal,action,reason,created_at)
                        VALUES (?,?,?,?,?)""",
                     (known[0] if known else None, who, action,
                      json.dumps(redact(reason), ensure_ascii=False), clock.utc_ms()))
