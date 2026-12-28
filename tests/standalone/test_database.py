from contextlib import closing
import hashlib
import sqlite3
import subprocess
import sys
from unittest.mock import patch

if __package__:
    from .fakes import OfflineTestCase
else:
    from fakes import OfflineTestCase


class DatabaseTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        try:
            from checklist.jobs.db import Database, DatabaseVersionError
        except ModuleNotFoundError as exc:
            if exc.name != "checklist.jobs":
                raise
            self.fail("The standalone SQLite store is missing")
        self.database = Database(self.root / "standalone.sqlite3")
        self.version_error = DatabaseVersionError

    def test_repeated_initialization_and_wal(self):
        for _ in range(2):
            with self.database.open():
                with self.database.read() as conn:
                    self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                    self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                    self.assertGreater(conn.execute("PRAGMA busy_timeout").fetchone()[0], 0)

    def test_bad_schema_is_rolled_back(self):
        from checklist.jobs import db
        with patch.object(db, "_SCHEMA", "CREATE TABLE partial (id); INVALID SQL;"):
            with self.assertRaises(sqlite3.Error):
                with self.database.open():
                    self.fail("Partial schema was accepted")
        with closing(sqlite3.connect(self.database.path)) as conn:
            self.assertEqual(conn.execute("SELECT name FROM sqlite_master").fetchall(), [])
        with self.database.open():
            pass

    def test_historical_database_and_unknown_version_are_unchanged(self):
        for index, sql in enumerate(("CREATE TABLE tasks(id)", "PRAGMA user_version=100")):
            with self.subTest(sql=sql):
                path = self.root / f"history-{index}.db"
                with sqlite3.connect(path) as conn:
                    conn.execute(sql)
                conn.close()
                before = hashlib.sha256(path.read_bytes()).digest()
                with self.assertRaises(self.version_error):
                    with type(self.database)(path).open():
                        self.fail("Unrecognized database was accepted")
                self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), before)

    def test_foreign_keys_and_unique_outbox(self):
        with self.database.open():
            with self.assertRaises(sqlite3.IntegrityError), self.database.write() as conn:
                conn.execute("INSERT INTO latest VALUES ('business', 'missing')")
            with self.database.write() as conn:
                conn.execute("INSERT INTO artifacts(id,kind,relative_path,digest,bytes,created_at) "
                             "VALUES ('payload','callback','payload.json','hash',1,0)")
                conn.execute("INSERT INTO rejections VALUES ('rejection','task','missing',0)")
                conn.execute("INSERT INTO outbox(rejection_id,payload_ref,state,next_at,send_deadline) "
                             "VALUES ('rejection','payload','READY',0,10)")
            with self.assertRaises(sqlite3.IntegrityError), self.database.write() as conn:
                conn.execute("INSERT INTO outbox(rejection_id,payload_ref,state,next_at,send_deadline) "
                             "VALUES ('rejection','payload','READY',0,10)")
            with self.assertRaises(sqlite3.IntegrityError), self.database.write() as conn:
                conn.execute("INSERT INTO outbox(payload_ref,state,next_at,send_deadline) "
                             "VALUES ('payload','READY',0,10)")

    def test_another_process_can_claim_only_after_owner_exits(self):
        script = """
import pathlib, sys
from checklist.jobs.db import Database
from checklist.jobs.ownership import StorageOwned
db = Database(pathlib.Path(sys.argv[1]))
try:
    with db.open():
        with db.write() as conn:
            conn.execute("INSERT OR IGNORE INTO rejections VALUES ('id', 'task', 'missing', 0)")
        print("owned", flush=True)
        if len(sys.argv) == 3:
            sys.stdin.read(1)
except StorageOwned:
    print("busy", flush=True)
"""
        cmd = [sys.executable, "-B", "-c", script, str(self.database.path)]
        child = subprocess.Popen([*cmd, "hold"], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), "owned")
            other = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=True)
            self.assertEqual(other.stdout.strip(), "busy")
        finally:
            if child.poll() is None:
                child.kill()
            child.communicate(timeout=10)
        with self.database.open(), self.database.read() as conn:
            self.assertEqual(conn.execute("SELECT task_id FROM rejections").fetchone()[0], "task")
