"""Commit the round report together with exactly one state transition."""
from contextlib import nullcontext

from checklist.delivery.payload import build
from .budget import JobCancelled
from .checkpoints import current_processing


def commit(job, report, now):
    job.check()
    claim = job.claim
    generation, number = claim.generation_id, claim.round_number
    queue = job.queue
    result = report["projection"]
    empty = not result["rows"]
    retry = empty and number < 3
    payload = nullcontext()
    if not retry:
        body = (build(claim.task_id, now, None, "3 次生成均未得到适用材料") if empty
                else build(claim.task_id, now, result))
        payload = queue.artifacts.prepare("callback", body, generation_id=generation)
    with (queue.artifacts.prepare("result", report, generation_id=generation) as saved,
          payload as ref, queue.db.write() as conn):
        if job.cancelled.is_set() or not current_processing(conn,generation,number):
            raise JobCancelled(generation)
        job.budget.check()
        saved.register(conn)
        conn.execute("""INSERT INTO checkpoints VALUES (?,?,'round','result',?,?,?,?)""",
                     (generation,number,"EMPTY" if empty else "DONE",saved.id,saved.digest,now))
        if retry:
            conn.execute("UPDATE submissions SET round=round+1,stage='product_match' WHERE generation_id=?",
                         (generation,))
        else:
            ref.register(conn)
            conn.execute("UPDATE submissions SET state=?,reason=?,terminal_ref=? WHERE generation_id=?",
                         ("FAILED" if empty else "DONE","EMPTY_AFTER_THREE" if empty else None,ref.id,generation))
            conn.execute("""INSERT INTO outbox(generation_id,payload_ref,state,next_at,send_deadline)
                            VALUES (?,?,'READY',?,?)""",(generation,ref.id,now,claim.deadline))
    return retry
