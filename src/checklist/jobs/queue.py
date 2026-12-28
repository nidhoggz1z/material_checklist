"""FIFO claims, persistent deadlines and conditional worker writes."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import Event

from checklist.ports import Clock

from .artifacts import FileArtifacts
from .budget import Budget, JobCancelled
from .checkpoints import current_processing
from .db import Database


_BEIJING = timezone(timedelta(hours=8))


@dataclass(frozen=True, slots=True)
class Claim:
    generation_id: str
    seq: int
    task_id: str
    input_ref: str
    config_ref: str
    version: str
    round_number: int
    created_at: int
    started_at: int
    deadline: int
    reserve_seconds: int

    @property
    def queued_ms(self) -> int:
        return max(0, self.started_at - self.created_at)


@dataclass(frozen=True, slots=True)
class JobControl:
    queue: "TaskQueue"
    claim: Claim
    budget: Budget
    cancelled: Event

    def check(self) -> None:
        if self.cancelled.is_set() or not self.queue.is_current(self.claim):
            self.cancelled.set()
            raise JobCancelled(self.claim.generation_id)
        self.budget.check()


class TaskQueue:
    def __init__(self, db: Database, artifacts: FileArtifacts, clock: Clock):
        self.db = db
        self.artifacts = artifacts
        self.clock = clock

    def claim(self) -> Claim | None:
        while True:
            with self.db.read() as conn:
                row = conn.execute(
                    """SELECT s.* FROM submissions s JOIN latest l ON l.generation_id=s.generation_id
                       WHERE s.state='PENDING' ORDER BY s.seq LIMIT 1"""
                ).fetchone()
            if row is None:
                return None
            snapshot = self.artifacts.read(row["config_ref"])
            total = snapshot["totalBudgetSeconds"]
            reserve = snapshot["callbackReserveSeconds"]
            if not (type(total) is int and type(reserve) is int and 0 < reserve < total):
                raise ValueError("Invalid frozen generation budget")
            with self.db.write() as conn:
                now = self.clock.utc_ms()
                updated = conn.execute(
                    """UPDATE submissions SET state='PROCESSING', started_at=coalesce(started_at,?),
                           deadline=coalesce(deadline,?), round=CASE WHEN round=0 THEN 1 ELSE round END
                       WHERE seq=? AND state='PENDING'
                       AND EXISTS(SELECT 1 FROM latest WHERE generation_id=submissions.generation_id)
                       RETURNING generation_id,seq,task_id,input_ref,config_ref,version,round,
                                 created_at,started_at,deadline""",
                    (now, now + total * 1000, row["seq"]),
                ).fetchone()
                if updated is not None:
                    return Claim(*updated, reserve)

    def control(self, claim: Claim) -> JobControl:
        return JobControl(self, claim, Budget.resume(self.clock, claim.deadline, claim.reserve_seconds), Event())

    def recover(self) -> int:
        from .recover import recover
        return recover(self)

    def is_current(self, claim: Claim) -> bool:
        with self.db.read() as conn:
            return current_processing(conn, claim.generation_id, claim.round_number)

    def update_stage(self, claim: Claim, stage: str) -> bool:
        with self.db.write() as conn:
            return conn.execute(
                """UPDATE submissions SET stage=? WHERE generation_id=? AND round=? AND state='PROCESSING'
                   AND EXISTS(SELECT 1 FROM latest WHERE generation_id=submissions.generation_id)""",
                (stage, claim.generation_id, claim.round_number),
            ).rowcount == 1

    def timeout(self, claim: Claim) -> bool:
        return self.fail(claim, "GENERATION_TIMEOUT", "材料清单生成超时")

    def fail(self, claim: Claim, code: str, cp_message: str) -> bool:
        if not self.is_current(claim):
            return False
        now = self.clock.utc_ms()
        callback = {
            "taskId": claim.task_id,
            "taskStCd": 2,
            "generatedAt": datetime.fromtimestamp(now / 1000, _BEIJING).strftime("%Y-%m-%dT%H:%M:%S"),
            "errorMsg": cp_message,
            "paramsJson": "[]",
        }
        with self.artifacts.prepare("callback", callback, generation_id=claim.generation_id) as payload:
            with self.db.write() as conn:
                if not current_processing(conn, claim.generation_id, claim.round_number):
                    return False
                payload.register(conn)
                conn.execute(
                    "UPDATE submissions SET state='FAILED', reason=?, terminal_ref=? "
                    "WHERE generation_id=?", (code, payload.id, claim.generation_id)
                )
                now = self.clock.utc_ms()
                state = "READY" if now < claim.deadline else "EXHAUSTED"
                conn.execute(
                    """INSERT INTO outbox(generation_id,payload_ref,state,next_at,send_deadline)
                       VALUES (?,?,?,?,?)""", (claim.generation_id, payload.id, state, now, claim.deadline)
                )
                return True
