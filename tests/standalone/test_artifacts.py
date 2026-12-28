from pathlib import Path
from unittest.mock import patch

if __package__:
    from .fakes import FakeClock, OfflineTestCase
else:
    from fakes import FakeClock, OfflineTestCase
from checklist.jobs.db import Database


class ArtifactTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        try:
            from checklist.jobs.artifacts import ArtifactCorrupt, FileArtifacts
            from checklist.jobs.checkpoints import Checkpoints, CheckpointConflict, StaleCheckpoint
        except ModuleNotFoundError as exc:
            if exc.name not in {"checklist.jobs.artifacts", "checklist.jobs.checkpoints"}:
                raise
            self.fail("Artifact and checkpoint storage is missing")
        self.corrupt = ArtifactCorrupt
        self.conflict = CheckpointConflict
        self.stale = StaleCheckpoint
        self.clock = FakeClock()
        self.db = Database(self.root / "test.db")
        self.enterContext(self.db.open())
        self.files = FileArtifacts(self.root / "artifacts", self.db, self.clock)
        self.checkpoints = Checkpoints(self.db, self.files, self.clock)

    def generation(self):
        input_ref = self.files.write("input", {"taskId": "../../outside"})
        version_ref = self.files.write("rule_manifest", {"entries": []})
        config_ref = self.files.write("config", {})
        with self.db.write() as conn:
            conn.execute("INSERT INTO rule_versions VALUES ('v1', ?, '1', 0)", (version_ref.id,))
            conn.execute(
                """INSERT INTO submissions(generation_id,bsn_evt_id,task_id,user_no,input_ref,version,
                                            config_ref,state,round,created_at)
                   VALUES('g1','b','../../outside','u',?,'v1',?,'PROCESSING',1,0)""",
                (input_ref.id, config_ref.id),
            )
            conn.execute("INSERT INTO latest VALUES ('b', 'g1')")
        return input_ref

    def test_checkpoint_is_idempotent_and_guarded_by_round_and_latest(self):
        self.generation()
        first = self.checkpoints.save("g1", 1, "pages", "all", "pages", [{"text": "示例"}])
        second = self.checkpoints.save("g1", 1, "pages", "all", "pages", [{"text": "示例"}])
        self.assertEqual(first.id, second.id)
        self.assertEqual(self.checkpoints.load("g1", 1, "pages", "all"), [{"text": "示例"}])
        with self.assertRaises(self.conflict):
            self.checkpoints.save("g1", 1, "pages", "all", "pages", [])
        with self.assertRaises(self.stale):
            self.checkpoints.save("g1", 2, "pages", "all", "pages", [])
        with self.db.write() as conn:
            conn.execute("DELETE FROM latest WHERE bsn_evt_id='b'")
        with self.assertRaises(self.stale):
            self.checkpoints.save("g1", 1, "pages", "later", "pages", [])

    def test_tampering_and_path_input_do_not_allow_outside_reads(self):
        artifact = self.generation()
        self.assertNotIn("outside", artifact.relative_path)
        self.assertFalse((self.root.parent / "outside").exists())
        with self.assertRaises(KeyError):
            self.files.read("../test.db")
        (self.files.root / artifact.relative_path).write_text("{}")
        with self.assertRaisesRegex(self.corrupt, artifact.id):
            self.files.read(artifact.id)

    def test_before_write_after_rename_and_before_commit_failures(self):
        input_ref = self.generation()
        with patch("checklist.jobs.artifacts.tempfile.NamedTemporaryFile", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                self.files.write("pages", [])
        with patch.object(self.files, "_verify", side_effect=self.corrupt("checksum")):
            with self.assertRaises(self.corrupt):
                self.files.write("pages", [])
        with self.files.prepare("pages", []) as pending:
            self.assertEqual(self.files.reconcile(), 1)
            self.assertTrue((self.files.root / pending.relative_path).is_file())
            with self.assertRaises(RuntimeError), self.db.write() as conn:
                pending.register(conn)
                raise RuntimeError("before commit")
        self.assertEqual(self.files.reconcile(), 1)
        self.assertEqual(self.files.read(input_ref.id), {"taskId": "../../outside"})
        with self.assertRaises(KeyError):
            self.files.read(pending.id)

    def test_rejects_binary_and_encoded_originals(self):
        for value in (b"%PDF-1.4", {"content": "JVBERi0xLjQ="}, {"image": "data:image/png;base64,ABCD"}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.files.write("pages", value)
        with self.assertRaises(ValueError):
            self.files.write("pdf", {"text": "unknown kind"})
