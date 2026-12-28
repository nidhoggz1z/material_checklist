"""Open an owned, separately versioned SQLite store."""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3

from .ownership import exclusive_owner


_SCHEMA_VERSION = 1
_SCHEMA = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
_BUSY_TIMEOUT_MS = 2000


def database_path(data_dir: Path) -> Path:
    state = data_dir / "state"
    current = state / "checklist.sqlite3"
    imported = state / "standalone.sqlite3"
    return imported if not current.exists() and imported.is_file() else current


class DatabaseVersionError(RuntimeError):
    """The file was created by a different application or schema version."""


class Database:
    def __init__(self, path: Path):
        self.path = Path(path).resolve()
        self._owned = False
        self._readonly = False

    @contextmanager
    def open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with exclusive_owner(self.path.with_name(self.path.name + ".lock")):
            with closing(self._connect()) as conn:
                self._initialize(conn)
            self._owned = True
            try:
                yield self
            finally:
                self._owned = False

    @contextmanager
    def open_reader(self):
        """Inspect the existing store with a SQLite read-only connection."""
        reader = Database(self.path)
        reader._readonly = True
        reader._owned = True
        try:
            with reader.read() as conn:
                if conn.execute("PRAGMA user_version").fetchone()[0] != _SCHEMA_VERSION:
                    raise DatabaseVersionError("Unexpected standalone schema version")
            yield reader
        finally:
            reader._owned = False

    def _connect(self) -> sqlite3.Connection:
        location = self.path.as_uri() + "?mode=ro" if self._readonly else self.path
        conn = sqlite3.connect(location, uri=self._readonly, isolation_level=None, timeout=_BUSY_TIMEOUT_MS / 1000)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA synchronous=FULL")
        except BaseException:
            conn.close()
            raise
        return conn

    @staticmethod
    def _initialize(conn: sqlite3.Connection) -> None:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        empty = conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone() is None
        if version == _SCHEMA_VERSION:
            try:
                applied = conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
            except sqlite3.OperationalError:
                raise DatabaseVersionError("Standalone migration record is missing") from None
            if [row[0] for row in applied] != [_SCHEMA_VERSION]:
                raise DatabaseVersionError("Standalone migration record is inconsistent")
        elif version != 0 or not empty:
            raise DatabaseVersionError("Incompatible database. Select an independent standalone store.")

        if conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
            raise sqlite3.OperationalError("Unable to enable SQLite WAL")
        if version == 0:
            try:
                conn.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA + "\nCOMMIT;")
            except BaseException:
                conn.rollback()
                raise

        conn.execute("CREATE INDEX IF NOT EXISTS audit_generation_action ON audit(generation_id,action)")
        # Additive index for new submissions. Older diagnostics retain their original paths.
        conn.execute("""CREATE TABLE IF NOT EXISTS task_folders (
            generation_id TEXT PRIMARY KEY REFERENCES submissions(generation_id),
            folder TEXT UNIQUE COLLATE NOCASE NOT NULL, detailed INTEGER NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS callback_policy (
            request_id TEXT PRIMARY KEY,
            preset TEXT NOT NULL, callback_timeout INTEGER NOT NULL, callback_attempts INTEGER NOT NULL)""")

    @contextmanager
    def read(self):
        if not self._owned:
            raise RuntimeError("Checklist database has no active ownership")
        with closing(self._connect()) as conn:
            conn.execute("PRAGMA query_only=ON")
            yield conn

    @contextmanager
    def write(self):
        if self._readonly or not self._owned:
            raise RuntimeError("Checklist database has no writable ownership")
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            with conn:
                yield conn
