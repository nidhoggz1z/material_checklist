from fastapi import FastAPI
from fastapi.testclient import TestClient

from checklist.catalog.publish import Publisher
from checklist.catalog.versions import RuleVersions
from checklist.jobs.artifacts import FileArtifacts
from checklist.jobs.db import Database
from checklist.settings import Settings
if __package__:
    from .cp_samples import sample
    from .docx_samples import grc_document, rule_document
    from .fakes import FakeClock, OfflineTestCase
    from .xlsx_samples import workbook
else:
    from cp_samples import sample
    from docx_samples import grc_document, rule_document
    from fakes import FakeClock, OfflineTestCase
    from xlsx_samples import workbook


class SubmissionTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        try:
            from checklist.api.tasks import task_router
            from checklist.jobs.submit import RunConfig, SubmissionService
        except ModuleNotFoundError as exc:
            if exc.name not in {"checklist.api.tasks", "checklist.jobs.submit"}:
                raise
            self.fail("Transactional CP submission handling is missing")
        self.clock = FakeClock()
        self.db = Database(self.root / "state.db")
        self.enterContext(self.db.open())
        self.artifacts = FileArtifacts(self.root / "artifacts", self.db, self.clock)
        self.versions = RuleVersions(self.root / "catalog", self.db, self.artifacts, self.clock)
        self.publisher = Publisher(self.versions)
        self.source = self.root / "source"
        self.source.mkdir()
        self.notifications = []
        self.config = RunConfig("cfg1", "prompt1", {})
        self.service = SubmissionService(
            self.db, self.artifacts, self.versions, self.clock,
            Settings.from_env({}, root=self.root),
            configuration=lambda: self.config,
            on_cancel=lambda generation: self.notifications.append(("cancel", generation)),
            on_wake=lambda: self.notifications.append(("wake", self.latest())),
        )
        app = FastAPI()
        app.include_router(task_router(self.service))
        self.client = self.enterContext(TestClient(app))

    def publish(self, material="示例"):
        (self.source / "示例材料清单.docx").write_bytes(rule_document(material))
        (self.source / "示例GRC材料清单.docx").write_bytes(grc_document())
        (self.source / "话术库对应材料.xlsx").write_bytes(workbook())
        return self.publisher.import_directory(self.source)

    def submit(self, **kwargs):
        return self.client.post("/api/v1/tasks", json=sample(**kwargs))

    def latest(self):
        with self.db.read() as conn:
            row = conn.execute("SELECT generation_id FROM latest WHERE bsn_evt_id='B-1'").fetchone()
            return row[0] if row else None

    def test_acceptance_binds_version_and_replacement_suppresses_old_outbox(self):
        first_version = self.publish()
        reply = self.submit(replyImageUrl="https://example.invalid/a.pdf?sig=private-marker")
        self.assertEqual(reply.json(), {"bsnEvtId": "B-1", "taskId": "T-1", "userNo": "U-1",
                                        "autoReply": "task created"})
        first = self.latest()
        self.assertEqual(self.notifications, [("wake", first)])
        with self.db.read() as conn:
            saved = conn.execute("SELECT input_ref,config_ref FROM submissions").fetchone()
        self.assertNotIn("private-marker", str(self.artifacts.read(saved["input_ref"])))
        self.assertEqual(self.artifacts.read(saved["config_ref"])["promptVersion"], "prompt1")

        callback = self.artifacts.write("callback", {})
        with self.db.write() as conn:
            conn.execute("UPDATE submissions SET state='PROCESSING' WHERE generation_id=?", (first,))
            conn.execute("INSERT INTO outbox(generation_id,payload_ref,state,next_at,send_deadline) "
                         "VALUES (?,?,'RETRY_WAIT',0,100)", (first, callback.id))
        second_version = self.publish("更新后材料")
        self.assertEqual(self.submit(taskId="T-2").status_code, 200)
        second = self.latest()
        self.assertNotEqual(first, second)
        self.assertEqual(self.notifications[-2:], [("cancel", first), ("wake", second)])
        with self.db.read() as conn:
            rows = conn.execute("SELECT version,state FROM submissions ORDER BY seq").fetchall()
            self.assertEqual([tuple(row) for row in rows],
                             [(first_version, "SUPERSEDED"), (second_version, "PENDING")])
            self.assertEqual(conn.execute("SELECT state FROM outbox").fetchone()[0], "SUPPRESSED")

    def test_missing_fields_create_only_rejection_and_other_errors_do_not_replace(self):
        self.publish()
        self.submit()
        generation = self.latest()
        rejection = self.submit(aspdNm=None, bsnEvtId=None)
        self.assertEqual(rejection.status_code, 200)
        self.assertIsNone(rejection.json()["bsnEvtId"])
        self.assertIn("aspdNm", rejection.json()["autoReply"])
        self.assertEqual(self.submit(aspdNm=[]).status_code, 422)
        self.assertEqual(self.client.post("/api/v1/tasks", content=b"{").status_code, 400)
        self.assertEqual(self.latest(), generation)
        with self.db.read() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM submissions").fetchone()[0], 1)
            row = conn.execute("SELECT generation_id,rejection_id,payload_ref FROM outbox").fetchone()
        self.assertIsNone(row["generation_id"])
        self.assertIsNotNone(row["rejection_id"])
        body = self.artifacts.read(row["payload_ref"])
        self.assertEqual(body["taskStCd"], 2)
        self.assertEqual(body["paramsJson"], "[]")

    def test_no_active_configuration_or_atomic_commit_yields_503(self):
        self.assertEqual(self.submit().status_code, 503)
        self.publish()
        config = self.config
        self.config = None
        self.assertEqual(self.submit().status_code, 503)
        self.config = config
        self.assertEqual(self.submit().status_code, 200)
        current = self.latest()
        with self.db.write() as conn:
            conn.execute("""CREATE TRIGGER simulated_io BEFORE UPDATE ON latest
                           BEGIN SELECT RAISE(ABORT, 'private insertion error'); END""")
        before = list(self.notifications)
        result = self.submit(taskId="second")
        self.assertEqual(result.status_code, 503)
        self.assertNotIn("private", result.text)
        self.assertEqual(self.latest(), current)
        self.assertEqual(self.notifications, before)
        with self.db.read() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM submissions").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT state FROM submissions").fetchone()[0], "PENDING")
