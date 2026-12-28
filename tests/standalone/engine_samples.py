import importlib
import asyncio
from threading import Event
import unittest

from checklist.api.contracts import AcceptedInput
from checklist.catalog.versions import RuleVersions
from checklist.jobs.artifacts import FileArtifacts
from checklist.jobs.budget import Budget
from checklist.jobs.checkpoints import Checkpoints
from checklist.jobs.db import Database
from checklist.jobs.queue import TaskQueue, JobControl
from checklist.jobs.submit import SubmissionService, RunConfig
from checklist.settings import Settings
if __package__:
    from .cp_samples import sample
    from .fakes import FakeClock, OfflineTestCase
else:
    from cp_samples import sample
    from fakes import FakeClock, OfflineTestCase


def feature(module):
    try:
        return importlib.import_module("checklist." + module)
    except ModuleNotFoundError as e:
        if ("checklist." + module).startswith(e.name):
            raise AssertionError(f"Missing standalone behavior: {module}") from None
        raise


class EngineCase(OfflineTestCase, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.clock = FakeClock()
        self.db = Database(self.root / "task.db")
        self.enterContext(self.db.open())
        self.files = FileArtifacts(self.root / "artifacts", self.db, self.clock)
        self.cp = Checkpoints(self.db, self.files, self.clock)
        self.settings = Settings.from_env({}, root=self.root)
        self.rules = RuleVersions(self.root / "rules", self.db, self.files, self.clock)
        manifest = self.files.write("rule_manifest", {})
        with self.db.write() as conn:
            conn.execute("INSERT INTO rule_versions VALUES ('A',?,'1',0)", (manifest.id,))
            conn.execute("INSERT INTO active_rules VALUES (1,'A')")
        self.queue = TaskQueue(self.db, self.files, self.clock)
        self.service = SubmissionService(self.db, self.files, self.rules, self.clock, self.settings,
                                         configuration=lambda: RunConfig("cfg", "prompt", {}),
                                         on_cancel=lambda g: None, on_wake=lambda: None)
        self.submit()
        self.job = self.claim()

    def submit(self, **kwargs):
        data = sample(**kwargs)
        self.service.accept(AcceptedInput(data, data))

    def claim(self):
        claim = self.queue.claim()
        return JobControl(self.queue, claim, Budget.resume(self.clock, claim.deadline, 40), Event())

    def rows(self, sql):
        with self.db.read() as conn:
            return [tuple(row) for row in conn.execute(sql)]
