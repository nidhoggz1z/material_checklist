"""Exclusive startup reconciliation. Never grant extra time or a new round."""
import re

from checklist.sources.ocr import PageText
from .artifacts import ArtifactCorrupt
from .checkpoints import CheckpointConflict, Checkpoints, current_processing
from .queue import Claim


def verify(queue, row):
    config = queue.artifacts.read(row["config_ref"])
    queue.artifacts.read(row["input_ref"])
    if not config["promptVersion"] or not config["version"]:
        raise ValueError("Missing frozen configuration")
    with queue.db.read() as conn:
        manifest = conn.execute("SELECT manifest_ref FROM rule_versions WHERE version=?",
                                (row["version"],)).fetchone()
        keys = conn.execute("SELECT generation_id,round,stage,unit FROM checkpoints WHERE generation_id=?",
                            (row["generation_id"],)).fetchall()
    if manifest is None:
        raise ValueError("Rule version missing")
    queue.artifacts.read(manifest[0])
    checkpoints = Checkpoints(queue.db,queue.artifacts,queue.clock)
    for key in keys:
        value = checkpoints.load(*key)
        if key[2] == "download" and not re.fullmatch("[0-9a-f]{64}",value["digest"]):
            raise ValueError("Invalid download checkpoint")
        if key[2] == "approval":
            if not value:
                raise ValueError("Missing pages")
            for i,record in enumerate(value,1):
                page = PageText.from_record(record)
                actual = PageText.build(i,page.text,method=page.method,quality=page.quality,tables=page.tables)
                if page.page_no != i or page.digest != actual.digest:
                    raise ValueError("Invalid page identity")
    return config["callbackReserveSeconds"]


def recover(queue):
    with queue.db.read() as conn:
        rows = conn.execute("""SELECT s.* FROM submissions s JOIN latest l USING(generation_id)
                               WHERE state='PROCESSING' ORDER BY seq""").fetchall()
    restored = 0
    for row in rows:
        key = row["generation_id"],row["round"]
        claim = Claim(*(row[name if name!="round_number" else "round"] for name in Claim.__dataclass_fields__
                        if name != "reserve_seconds"),0)
        try:
            reserve = verify(queue,row)
        except (KeyError,ValueError,TypeError,ArtifactCorrupt,CheckpointConflict):
            queue.fail(claim,"SNAPSHOT_INVALID","恢复所需的任务快照损坏")
            continue
        if queue.clock.utc_ms() >= claim.deadline-reserve*1000:
            queue.timeout(claim)
            continue
        with queue.db.write() as conn:
            if not current_processing(conn,*key):
                continue
            count = conn.execute("""UPDATE calls SET state='INTERRUPTED',error_code='INTERRUPTED'
                                    WHERE generation_id=? AND round=? AND state='RUNNING'""",key).rowcount
            conn.execute("UPDATE submissions SET state='PENDING' WHERE generation_id=?",(key[0],))
            conn.execute("""INSERT INTO audit(generation_id,principal,action,reason,created_at)
                            VALUES (?,'system','RECOVER',?,?)""",
                         (key[0],f"round={key[1]} interrupted={count}",queue.clock.utc_ms()))
            restored += 1
    return restored
