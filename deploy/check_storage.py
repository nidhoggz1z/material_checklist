"""Test the filesystem used for checklist state using only a disposable database."""
import argparse
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

from checklist.jobs.db import Database


CONTENDER = """
import sys
from pathlib import Path
from checklist.jobs.db import Database
from checklist.jobs.ownership import StorageOwned
try:
    with Database(Path(sys.argv[1])).open():
        pass
except StorageOwned:
    sys.exit(17)
"""


def check_storage(data_dir: Path):
    with TemporaryDirectory(dir=data_dir, prefix="checklist-fs-check-") as directory:
        root = Path(directory)
        database = Database(root / "probe.sqlite3")
        backup = root / "backup.sqlite3"
        with database.open():
            with database.write() as conn:
                if conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                    raise RuntimeError("WAL mode unavailable")
                conn.execute("CREATE TABLE probe (value INTEGER NOT NULL)")
                conn.execute("INSERT INTO probe VALUES (37)")
            contender = subprocess.run([sys.executable, "-B", "-c", CONTENDER, str(database.path)],
                                       capture_output=True, timeout=10)
            if contender.returncode != 17:
                raise RuntimeError(f"Storage owner check failed (exit code {contender.returncode})")
            with database.read() as source, closing(sqlite3.connect(backup)) as target:
                source.backup(target)

        with Database(database.path).open() as reopened, reopened.read() as conn:
            if conn.execute("SELECT value FROM probe").fetchone()[0] != 37:
                raise RuntimeError("Value missing after reopening")
        with Database(backup).open() as restored, restored.read() as conn:
            if (conn.execute("PRAGMA quick_check").fetchone()[0] != "ok"
                    or conn.execute("SELECT value FROM probe").fetchone()[0] != 37):
                raise RuntimeError("Backup integrity check failed")
    return "wal second_process_refused reopened backup_restored"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    print(check_storage(args.data_dir))


if __name__ == "__main__":
    main()
