"""Immutable rule snapshots and transactional publication."""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from threading import RLock

from checklist.jobs.artifacts import FileArtifacts, sync_directory
from checklist.jobs.db import Database
from checklist.ports import Clock


PARSER_VERSION = "1"
_DIGEST = re.compile(r"[0-9a-f]{64}")


class PublicationError(ValueError):
    """The offered or bound rule snapshot is incomplete or damaged."""


@dataclass(frozen=True, slots=True)
class RuleSnapshot:
    version: str
    manifest: dict
    indexes: dict


def _version(manifest: dict, parser_version: str) -> str:
    payload = json.dumps([parser_version, manifest], sort_keys=True,
                         separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return sha256(payload).hexdigest()


class RuleVersions:
    def __init__(self, root: Path, db: Database, artifacts: FileArtifacts, clock: Clock):
        self.root = Path(root).resolve()
        self.blobs = self.root / "blobs"
        self.blobs.mkdir(parents=True, exist_ok=True)
        self.db = db
        self.artifacts = artifacts
        self.clock = clock
        self._lock = RLock()

    def active_version(self, conn: sqlite3.Connection | None = None) -> str | None:
        if conn is None:
            with self.db.read() as store:
                return self.active_version(store)
        current = conn.execute("SELECT version FROM active_rules WHERE singleton=1").fetchone()
        return current[0] if current else None

    def _read_blob(self, entry: dict) -> bytes:
        digest = entry["sha256"]
        if not _DIGEST.fullmatch(digest):
            raise PublicationError("Invalid rule file digest")
        path = self.blobs / digest
        try:
            if path.is_symlink() or not path.is_file():
                raise OSError()
            with path.open("rb") as stream:
                payload = stream.read(entry["size"] + 1)
        except OSError:
            raise PublicationError(f"Bound rule file unavailable: {entry['path']}") from None
        if len(payload) != entry["size"] or sha256(payload).hexdigest() != digest:
            raise PublicationError(f"Bound rule file digest mismatch: {entry['path']}")
        return payload

    def _store_blob(self, entry: dict, raw: bytes) -> None:
        destination = self.blobs / entry["sha256"]
        if destination.exists() or destination.is_symlink():
            self._read_blob(entry)
            return
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.blobs, prefix=".rule-", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
            sync_directory(self.blobs)
            self._read_blob(entry)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def publish(self, manifest: dict, indexes: dict, raw_files: dict[str, bytes]) -> str:
        version = _version(manifest, PARSER_VERSION)
        with self._lock:
            with self.db.read() as conn:
                known = conn.execute("SELECT 1 FROM rule_versions WHERE version=?", (version,)).fetchone()
            if known:
                self.load(version)
                with self.db.write() as conn:
                    self._activate(conn, version)
                return version
            for entry in manifest["files"]:
                self._store_blob(entry, raw_files[entry["path"]])
            with self.artifacts.prepare("rule_manifest", {"manifest": manifest, "indexes": indexes}) as record:
                with self.db.write() as conn:
                    record.register(conn)
                    conn.execute("INSERT INTO rule_versions VALUES (?,?,?,?)",
                                 (version, record.id, PARSER_VERSION, self.clock.utc_ms()))
                    self._activate(conn, version)
        return version

    @staticmethod
    def _activate(conn: sqlite3.Connection, version: str) -> None:
        conn.execute(
            """INSERT INTO active_rules(singleton,version) VALUES (1,?)
               ON CONFLICT(singleton) DO UPDATE SET version=excluded.version""", (version,)
        )

    def load(self, version: str) -> RuleSnapshot:
        with self._lock:
            with self.db.read() as conn:
                record = conn.execute("SELECT manifest_ref,parser_version FROM rule_versions WHERE version=?",
                                      (version,)).fetchone()
            if record is None:
                raise PublicationError("Bound rule version is unavailable")
            data = self.artifacts.read(record["manifest_ref"])
            manifest = data["manifest"]
            if _version(manifest, record["parser_version"]) != version:
                raise PublicationError("Bound manifest digest mismatch")
            for entry in manifest["files"]:
                self._read_blob(entry)
            return RuleSnapshot(version, manifest, data["indexes"])

    def pin(self, version: str, owner: str) -> None:
        with self.db.write() as conn:
            conn.execute("INSERT INTO rule_pins VALUES (?,?) ON CONFLICT DO NOTHING", (version, owner))

    def unpin(self, version: str, owner: str) -> None:
        with self.db.write() as conn:
            conn.execute("DELETE FROM rule_pins WHERE version=? AND owner=?", (version, owner))

    def collect(self, keep_since_ms: int) -> tuple[str, ...]:
        with self._lock:
            with self.db.write() as conn:
                removable = conn.execute(
                    """SELECT version,manifest_ref FROM rule_versions v WHERE ready_at < ?
                       AND NOT EXISTS(SELECT 1 FROM active_rules a WHERE a.version=v.version)
                       AND NOT EXISTS(SELECT 1 FROM submissions s WHERE s.version=v.version)
                       AND NOT EXISTS(SELECT 1 FROM rule_pins p WHERE p.version=v.version)
                       ORDER BY ready_at,version""", (keep_since_ms,)
                ).fetchall()
                conn.executemany("DELETE FROM rule_versions WHERE version=?", ((r["version"],) for r in removable))
                conn.executemany("DELETE FROM artifacts WHERE id=?", ((r["manifest_ref"],) for r in removable))
                retained = [r[0] for r in conn.execute("SELECT manifest_ref FROM rule_versions")]
            referenced = {entry["sha256"] for identifier in retained
                          for entry in self.artifacts.read(identifier)["manifest"]["files"]}
            for blob in self.blobs.iterdir():
                if (_DIGEST.fullmatch(blob.name) and blob.name not in referenced
                        or blob.name.startswith(".rule-")):
                    blob.unlink()
            self.artifacts.reconcile()
        return tuple(r["version"] for r in removable)
