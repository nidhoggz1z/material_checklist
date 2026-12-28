"""Durable JSON artifacts with internal names and verified content."""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from threading import Lock
from uuid import uuid4

from checklist.ports import Clock

from .db import Database


_JSON_KINDS = frozenset({
    "input", "config", "rule_manifest", "rule_index", "source", "pages", "facts",
    "directives", "ledger", "request", "response", "decisions", "result", "callback",
})
_FILE_NAME = re.compile(r"[0-9a-f]{32}\.json")
_TEMP_NAME = re.compile(r"\.[0-9a-f]{32}\.[\w-]+\.tmp")
_BINARY_PREFIXES = ("JVBERi0", "iVBORw0KGgo", "/9j/", "R0lGOD", "UklGR")


class ArtifactCorrupt(RuntimeError):
    """A referenced artifact cannot be verified."""


def contains_binary_document(value: str) -> bool:
    trimmed = value.lstrip()
    prefix = trimmed[:128].lower()
    if prefix.startswith(("%pdf-", "data:image/", "data:application/pdf")):
        return True
    compact = "".join(trimmed[:64].split())
    return compact.startswith(_BINARY_PREFIXES)


def _validate_json(value: object) -> None:
    if isinstance(value, str) and contains_binary_document(value):
        raise ValueError("Original document or image payload cannot be stored")
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("Artifact keys must be JSON strings")
            _validate_json(key)
            _validate_json(item)
    elif isinstance(value, (tuple, list)):
        for item in value:
            _validate_json(item)


@dataclass(frozen=True, slots=True)
class Artifact:
    id: str
    generation_id: str | None
    kind: str
    relative_path: str
    digest: str
    bytes: int
    created_at: int

    def register(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            """INSERT INTO artifacts(id,generation_id,kind,relative_path,digest,bytes,created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (self.id, self.generation_id, self.kind, self.relative_path,
             self.digest, self.bytes, self.created_at),
        )


def sync_directory(path: Path) -> None:
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class FileArtifacts:
    def __init__(self, root: Path, db: Database, clock: Clock):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = db
        self.clock = clock
        self._pending: set[str] = set()
        self._lock = Lock()

    @staticmethod
    def _verify(path: Path, identifier: str, expected_digest: str, expected_size: int) -> bytes:
        if path.is_symlink():
            raise ArtifactCorrupt(f"Artifact {identifier} is a symbolic link")
        try:
            with path.open("rb") as handle:
                payload = handle.read(expected_size + 1)
        except OSError:
            raise ArtifactCorrupt(f"Artifact {identifier} is unavailable") from None
        if len(payload) != expected_size or sha256(payload).hexdigest() != expected_digest:
            raise ArtifactCorrupt(f"Artifact {identifier} has a different size or digest")
        return payload

    @contextmanager
    def prepare(self, kind: str, value: object, *, generation_id: str | None = None):
        if kind not in _JSON_KINDS:
            raise ValueError("Unsupported artifact kind")
        try:
            _validate_json(value)
            payload = json.dumps(value, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"), allow_nan=False).encode("utf-8")
        except (RecursionError, TypeError) as error:
            raise ValueError("Artifact requires structured JSON data") from error
        identifier = uuid4().hex
        artifact = Artifact(identifier, generation_id, kind, f"{identifier}.json",
                            sha256(payload).hexdigest(), len(payload), self.clock.utc_ms())
        target = self.root / artifact.relative_path
        with self._lock:
            self._pending.add(identifier)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=self.root, prefix=f".{identifier}.", suffix=".tmp", delete=False
            ) as handle:
                temporary = Path(handle.name)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
            sync_directory(self.root)
            self._verify(target, identifier, artifact.digest, artifact.bytes)
            yield artifact
        finally:
            try:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
            finally:
                with self._lock:
                    self._pending.remove(identifier)

    def write(self, kind: str, value: object) -> Artifact:
        with self.prepare(kind, value) as artifact, self.db.write() as conn:
            artifact.register(conn)
            return artifact

    def read(self, artifact_id: str) -> object:
        with self.db.read() as conn:
            row = conn.execute("SELECT relative_path,digest,bytes FROM artifacts WHERE id=?",
                               (artifact_id,)).fetchone()
        if row is None:
            raise KeyError(artifact_id)
        name = row["relative_path"]
        if not _FILE_NAME.fullmatch(name) or name != f"{artifact_id}.json":
            raise ArtifactCorrupt(f"Artifact {artifact_id} has an invalid path")
        payload = self._verify(self.root / name, artifact_id, row["digest"], row["bytes"])
        try:
            return json.loads(payload)
        except (ValueError, RecursionError):
            raise ArtifactCorrupt(f"Artifact {artifact_id} is not valid JSON") from None

    def reconcile(self) -> int:
        """Discard unregistered files left by interrupted writes."""
        removed = 0
        with self._lock, self.db.write() as conn:
            registered = {row[0] for row in conn.execute("SELECT relative_path FROM artifacts")}
            for path in self.root.iterdir():
                if not (_FILE_NAME.fullmatch(path.name) or _TEMP_NAME.fullmatch(path.name)):
                    continue
                identifier = path.name.lstrip(".").split(".", 1)[0]
                if identifier not in self._pending and path.name not in registered:
                    path.unlink()
                    removed += 1
        return removed
