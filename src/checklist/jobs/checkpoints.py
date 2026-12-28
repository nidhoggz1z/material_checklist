"""Commit checkpoint references only for the current running generation."""
from checklist.ports import Clock

from .artifacts import Artifact, FileArtifacts
from .db import Database


class StaleCheckpoint(RuntimeError):
    """The worker no longer owns the generation and round."""


class CheckpointConflict(RuntimeError):
    """The same checkpoint was already committed with different data."""


def current_processing(conn, generation_id: str, round_number: int) -> bool:
    return conn.execute(
        """SELECT 1 FROM submissions s JOIN latest l ON l.generation_id=s.generation_id
           WHERE s.generation_id=? AND s.state='PROCESSING' AND s.round=?""",
        (generation_id, round_number),
    ).fetchone() is not None


class Checkpoints:
    def __init__(self, db: Database, artifacts: FileArtifacts, clock: Clock):
        self.db = db
        self.artifacts = artifacts
        self.clock = clock

    def save(self, generation_id: str, round_number: int, stage: str, unit: str,
             kind: str, value: object, *, status: str = "COMMITTED",
             processing_round: int | None = None) -> Artifact:
        if processing_round is not None and round_number != 0:
            raise ValueError("Only generation-wide checkpoints can use a separate processing round")
        current_round = round_number if processing_round is None else processing_round
        key = (generation_id, round_number, stage, unit)
        with self.artifacts.prepare(kind, value, generation_id=generation_id) as artifact:
            with self.db.write() as conn:
                if not current_processing(conn, generation_id, current_round):
                    raise StaleCheckpoint(generation_id)
                existing = conn.execute(
                    """SELECT c.status, a.* FROM checkpoints c JOIN artifacts a ON c.artifact_ref=a.id
                       WHERE c.generation_id=? AND c.round=? AND c.stage=? AND c.unit=?""", key
                ).fetchone()
                if existing is None:
                    artifact.register(conn)
                    conn.execute(
                        """INSERT INTO checkpoints(generation_id,round,stage,unit,status,artifact_ref,digest,updated_at)
                           VALUES (?,?,?,?,?,?,?,?)""",
                        (*key, status, artifact.id, artifact.digest, self.clock.utc_ms()),
                    )
                    return artifact
                if (existing["digest"], existing["kind"], existing["status"]) != (artifact.digest, kind, status):
                    raise CheckpointConflict(key)
                result = Artifact(*(existing[name] for name in Artifact.__dataclass_fields__))
            (self.artifacts.root / artifact.relative_path).unlink()
            self.artifacts.read(result.id)
            return result

    def load(self, generation_id: str, round_number: int, stage: str, unit: str) -> object:
        key = (generation_id, round_number, stage, unit)
        with self.db.read() as conn:
            row = conn.execute(
                """SELECT c.artifact_ref,c.digest,a.digest AS stored_digest
                   FROM checkpoints c JOIN artifacts a ON c.artifact_ref=a.id
                   WHERE c.generation_id=? AND c.round=? AND c.stage=? AND c.unit=?""",
                key,
            ).fetchone()
        if row is None:
            raise KeyError(key)
        if row["digest"] != row["stored_digest"]:
            raise CheckpointConflict(key)
        return self.artifacts.read(row["artifact_ref"])
