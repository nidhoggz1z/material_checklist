import asyncio
import unittest

from checklist.catalog.versions import RuleVersions
from checklist.api.contracts import AcceptedInput
from checklist.jobs.artifacts import FileArtifacts
from checklist.jobs.db import Database
from checklist.jobs.submit import RunConfig, SubmissionService
from checklist.settings import Settings
if __package__:
    from .cp_samples import sample
    from .fakes import FakeClock, OfflineTestCase
else:
    from cp_samples import sample
    from fakes import FakeClock, OfflineTestCase


class QueueTests(OfflineTestCase, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        try:
            from checklist.jobs.queue import TaskQueue
            from checklist.jobs.worker import WorkerPool
            from checklist.jobs.budget import GenerationExpired, JobCancelled
        except ModuleNotFoundError as exc:
            if exc.name not in {"checklist.jobs.queue", "checklist.jobs.worker", "checklist.jobs.budget"}:
                raise
            self.fail("Standalone task claiming and budgeting are missing")
        self.pool_type = WorkerPool
        self.expired = GenerationExpired
        self.cancelled = JobCancelled
        self.clock = FakeClock()
        self.db = Database(self.root / "test.db")
        self.enterContext(self.db.open())
        self.artifacts = FileArtifacts(self.root / "artifacts", self.db, self.clock)
        self.settings = Settings.from_env({}, root=self.root)
        rules = RuleVersions(self.root / "rules", self.db, self.artifacts, self.clock)
        manifest = self.artifacts.write("rule_manifest", {})
        with self.db.write() as conn:
            conn.execute("INSERT INTO rule_versions VALUES ('A',?,'1',0)", (manifest.id,))
            conn.execute("INSERT INTO active_rules VALUES (1,'A')")
        self.queue = TaskQueue(self.db, self.artifacts, self.clock)
        self.submitter = SubmissionService(self.db, self.artifacts, rules, self.clock, self.settings,
                                           configuration=lambda: RunConfig("cfg", "prompt", {}),
                                           on_cancel=lambda generation: None, on_wake=lambda: None)

    def submit(self, index):
        data = sample(bsnEvtId=f"B{index}", taskId=f"T{index}")
        self.submitter.accept(AcceptedInput(data, data))
        with self.db.read() as conn:
            return conn.execute("SELECT generation_id FROM latest WHERE bsn_evt_id=?",
                                (data["bsnEvtId"],)).fetchone()[0]

    async def until(self, predicate):
        async with asyncio.timeout(5):
            while not predicate():
                await asyncio.sleep(.01)

    async def test_five_slots_fifo_and_polling_without_notification(self):
        release = asyncio.Event()
        started = []
        active = peak = 0

        async def process(job):
            nonlocal active, peak
            active += 1
            peak = max(active, peak)
            started.append(job.claim)
            try:
                await release.wait()
                job.check()
            finally:
                active -= 1

        async with self.pool_type(self.queue, self.settings, process, poll_seconds=.02):
            self.clock.advance(20)
            ids = await asyncio.to_thread(lambda: [self.submit(i) for i in range(6)])
            await self.until(lambda: len(started) == 5)
            with self.db.read() as conn:
                order = conn.execute("SELECT generation_id,started_at FROM submissions ORDER BY seq").fetchall()
            self.assertEqual([row[0] for row in order if row[1] is not None], ids[:5])
            self.assertIsNone(order[-1][1])
            self.assertEqual(peak, 5)
            self.clock.advance(3)
            release.set()
            await self.until(lambda: len(started) == 6)
            self.assertEqual(started[-1].generation_id, ids[-1])
            self.assertEqual(started[-1].queued_ms, 3000)

    async def test_budget_uses_original_deadline_after_recovery_and_wall_clock_jump(self):
        self.submit(1)
        self.clock.advance(25)
        first = self.queue.claim()
        control = self.queue.control(first)
        self.assertEqual(first.queued_ms, 25000)
        self.assertEqual(control.budget.remaining(), 1760)
        self.assertEqual(control.budget.remaining(180), 180)
        self.clock.now_ms -= 20_000
        self.assertEqual(control.budget.remaining(), 1760)
        self.clock.now_ms += 20_000
        self.clock.advance(120)
        self.assertEqual(self.queue.recover(), 1)
        second = self.queue.claim()
        self.assertEqual(second.deadline, first.deadline)
        self.assertEqual(second.started_at, first.started_at)
        self.assertEqual(self.queue.control(second).budget.remaining(), 1640)

    async def test_pending_replacement_and_running_signal_reject_late_output(self):
        old_pending = self.submit(1)
        replacement = self.submit(1)
        first = self.queue.claim()
        self.assertNotEqual(old_pending, first.generation_id)
        self.assertEqual(replacement, first.generation_id)
        control = self.queue.control(first)
        self.submitter.on_cancel = lambda generation: control.cancelled.set() if generation == replacement else None
        self.clock.advance(1760)
        self.submit(1)
        self.assertTrue(control.cancelled.is_set())
        with self.assertRaises(self.cancelled):
            control.check()
        self.assertFalse(self.queue.update_stage(first, "download_complete"))
        self.assertFalse(self.queue.timeout(first))
        with self.db.read() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM outbox").fetchone()[0], 0)

    async def test_expired_generation_persists_failure_with_original_send_deadline(self):
        generation = self.submit(2)

        async def expire(job):
            self.clock.advance(1760)
            with self.assertRaises(self.expired):
                job.check()

        async with self.pool_type(self.queue, self.settings, expire, poll_seconds=.02):
            def failed():
                with self.db.read() as conn:
                    return conn.execute("SELECT state FROM submissions WHERE generation_id=?",
                                        (generation,)).fetchone()[0] == "FAILED"
            await self.until(failed)
        with self.db.read() as conn:
            row = conn.execute("SELECT reason,deadline FROM submissions").fetchone()
            outbox = conn.execute("SELECT state,send_deadline FROM outbox").fetchone()
        self.assertEqual(row["reason"], "GENERATION_TIMEOUT")
        self.assertEqual(tuple(outbox), ("READY", row["deadline"]))
