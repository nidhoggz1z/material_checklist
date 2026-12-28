
"""Independent internal ASGI surface for trusted gateway callers."""
from contextlib import contextmanager
import ipaddress
import logging
import socket
import sqlite3
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Security
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError
import uvicorn

from checklist.catalog.versions import PublicationError
from checklist.diagnostics.export import export
from checklist.diagnostics.json_view import readable
from checklist.diagnostics.redact import redact
from checklist.jobs import audit
from checklist.jobs.artifacts import ArtifactCorrupt


_LOGGER = logging.getLogger("checklist.internal")
_BEARER = HTTPBearer(bearerFormat="JWT", auto_error=False)
_VALUE = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]
_REQUEST_ID = Annotated[str, StringConstraints(strip_whitespace=True, max_length=128,
                                              pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")]
_CURSOR = Annotated[int, Query(ge=0, le=2**63 - 1)]
_LIMIT = Annotated[int, Query(ge=1, le=100)]
_EVENT_CURSOR = Annotated[str, Query(pattern=r"^[0-9]{1,19}:[0-9]{1,19}:[0-9]{1,19}$")]
_ROUND = Annotated[int | None, Query(ge=0, le=3)]
_FIELDS = """s.seq, s.generation_id AS generationId, s.task_id AS taskId, s.bsn_evt_id AS bsnEvtId,
             s.state, s.stage, s.round, s.version AS ruleVersion, s.created_at AS createdAt,
             s.started_at AS startedAt, s.deadline, s.reason, o.state AS deliveryState"""


class Redelivery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: _VALUE
    requestId: _REQUEST_ID


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purpose: _VALUE


async def _input(request, model):
    content = bytearray()
    async for chunk in request.stream():
        content.extend(chunk)
        if len(content) > 4096:
            raise HTTPException(413, "Internal request is too large")
    try:
        return model.model_validate_json(content)
    except ValidationError:
        raise HTTPException(422, "Invalid internal request") from None


def _request_schema(model):
    return {"requestBody": {"required": True, "content": {
        "application/json": {"schema": model.model_json_schema()},
    }}}


def _audit(runtime, request, identity, action, operation, purpose=None):
    try:
        audit.record(runtime.db, runtime.clock, who=identity.subject if identity else "anonymous",
                     action=action, operation=operation, generation=request.path_params.get("generationId"),
                     purpose=purpose)
    except (AttributeError, OSError, RuntimeError, sqlite3.Error):
        _LOGGER.warning("Internal audit storage unavailable (%s)", action)
        if action != "INTERNAL_DENY":
            raise HTTPException(503, "Audit storage unavailable") from None


def create_internal_app(get_runtime, verifier, *, operations_only=False):
    app = FastAPI(title="Material Checklist Gateway Internal", version="1.0.0", docs_url=None, redoc_url=None,
                  openapi_url=None)

    @app.middleware("http")
    async def prevent_caching(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    def authorize(scope, operation, *, detail_switch=False):
        def check(request: Request, credentials: HTTPAuthorizationCredentials | None = Security(_BEARER)):
            runtime = get_runtime()
            identity = None
            try:
                if verifier is None:
                    raise HTTPException(404)
                if credentials is None:
                    raise HTTPException(401, "Internal authentication required", headers={"WWW-Authenticate": "Bearer"})
                try:
                    identity = verifier.verify(credentials.credentials)
                except (jwt.InvalidTokenError, ValueError, TypeError, OverflowError):
                    raise HTTPException(401, "Invalid internal credential", headers={"WWW-Authenticate": "Bearer"}) from None
                required = ("tasks:detail" if detail_switch and request.query_params.get("details", "").lower()
                            in {"1", "true", "on", "yes", "y", "t"} else scope)
                if required not in identity.scopes:
                    raise HTTPException(403, "Insufficient permission")
            except HTTPException:
                _audit(runtime, request, identity, "INTERNAL_DENY", operation)
                raise
            _audit(runtime, request, identity, "INTERNAL_ALLOW", operation)
            return identity

        return check

    if operations_only:
        from .operations import register
        register(app, get_runtime, authorize, _input)
        return app

    @app.get("/internal/v1/tasks", dependencies=[Depends(authorize("tasks:summary", "list_tasks"))])
    def tasks(taskId: _VALUE, bsnEvtId: _VALUE | None = None, cursor: _CURSOR = 2**63-1, limit: _LIMIT = 50):
        runtime = get_runtime()
        with runtime.db.read() as conn:
            rows = conn.execute(f"""SELECT {_FIELDS} FROM submissions s LEFT JOIN outbox o USING(generation_id)
                WHERE s.task_id=? AND (? IS NULL OR s.bsn_evt_id=?) AND s.seq<? ORDER BY s.seq DESC LIMIT ?""",
                                (taskId, bsnEvtId, bsnEvtId, cursor, limit+1)).fetchall()
        return {"items": [dict(row) for row in rows[:limit]],
                "nextCursor": rows[limit-1]["seq"] if len(rows)>limit else None}

    @app.get("/internal/v1/tasks/{generationId}",
             dependencies=[Depends(authorize("tasks:summary", "task", detail_switch=True))])
    def task(generationId: str, details: bool = False):
        runtime = get_runtime()
        with runtime.db.read() as conn:
            row = conn.execute(f"""SELECT {_FIELDS} FROM submissions s LEFT JOIN outbox o USING(generation_id)
                                  WHERE s.generation_id=?""", (generationId,)).fetchone()
            if row is None:
                raise HTTPException(404, "Unknown generation")
            round = conn.execute("""SELECT artifact_ref,updated_at FROM checkpoints
                                  WHERE generation_id=? AND stage='round' AND unit='result'
                                  ORDER BY round DESC LIMIT 1""", (generationId,)).fetchone()
        data = dict(row)
        end = round["updated_at"] if round else runtime.clock.utc_ms()
        data["elapsedMs"] = max(0, end - row["startedAt"]) if row["startedAt"] is not None else None
        data["materialCount"] = data["gapCount"] = None
        if round:
            try:
                result = runtime.diagnostics.files.read(round["artifact_ref"])
            except (ArtifactCorrupt, KeyError):
                pass
            else:
                data["materialCount"] = len(result["projection"]["rows"])
                data["gapCount"] = sum(r["after"] in {"MISSING", "UNKNOWN", "CONFLICT"}
                                       for r in result.get("audit", []))
        if details:
            try:
                snapshot = runtime.diagnostics.snapshot(generationId)
            except KeyError:
                raise HTTPException(404, "Diagnostic evidence unavailable") from None
            data["details"] = readable(redact(snapshot.documents))
        return data

    @app.get("/internal/v1/tasks/{generationId}/events",
             dependencies=[Depends(authorize("tasks:summary", "events", detail_switch=True))])
    def events(generationId: str, cursor: _EVENT_CURSOR = "0:0:0", limit: _LIMIT = 50,
               round: _ROUND = None, stage: _VALUE | None = None, details: bool = False):
        runtime = get_runtime()
        after = [int(position) for position in cursor.split(":")]
        if max(after) > 2**63-1:
            raise HTTPException(422, "Invalid event cursor")
        with runtime.db.read() as conn:
            if conn.execute("SELECT 1 FROM submissions WHERE generation_id=?", (generationId,)).fetchone() is None:
                raise HTTPException(404, "Unknown generation")
            rows = conn.execute("""WITH events AS (
                SELECT 0 AS source, rowid AS position, round, stage, unit AS reference, status AS outcome,
                       updated_at AS timestamp, NULL AS duration, artifact_ref AS evidence
                FROM checkpoints WHERE generation_id=? AND rowid>?
                UNION ALL
                SELECT 1, rowid, round, stage, CAST(call_no AS TEXT), state, NULL, elapsed_ms, response_ref
                FROM calls WHERE generation_id=? AND rowid>?
                UNION ALL
                SELECT 2, d.rowid, NULL, 'delivery', CAST(d.send_no AS TEXT), d.status,
                       d.started_at, d.finished_at-d.started_at, NULL
                FROM deliveries d JOIN outbox o ON o.id=d.outbox_id WHERE o.generation_id=? AND d.rowid>?
                )
                SELECT * FROM events WHERE (? IS NULL OR round=?) AND (? IS NULL OR stage=?)
                ORDER BY position,source LIMIT ?""",
                                (generationId, after[0], generationId, after[1], generationId, after[2],
                                 round, round, stage, stage, limit+1)).fetchall()
            expired = conn.execute("""SELECT 1 FROM audit WHERE generation_id=?
                                      AND action='DIAGNOSTICS_EXPIRED'""", (generationId,)).fetchone()
        items = []
        for row in rows[:limit]:
            item = dict(row)
            after[item.pop("source")] = item.pop("position")
            evidence = item.pop("evidence")
            if details and evidence and not expired:
                try:
                    item["details"] = readable(redact(runtime.diagnostics.files.read(evidence)))
                except (ArtifactCorrupt, KeyError):
                    item["details"] = None
            items.append(item)
        return {"items": items, "nextCursor": ":".join(map(str, after)) if len(rows)>limit else None}

    @app.get("/internal/v1/rules/versions", dependencies=[Depends(authorize("tasks:summary", "rules"))])
    def versions():
        runtime = get_runtime()
        with runtime.db.read() as conn:
            active = runtime.rules.active_version(conn)
            rows = conn.execute("SELECT version,manifest_ref,ready_at FROM rule_versions ORDER BY ready_at DESC").fetchall()
        items = []
        for row in rows:
            try:
                manifest = runtime.rules.load(row["version"]).manifest
                count = len(manifest["files"])
            except (ArtifactCorrupt, KeyError, PublicationError):
                count = None
            items.append({"version": row["version"], "fileCount": count, "readyAt": row["ready_at"],
                          "active": row["version"] == active})
        return {"items": items, "checkedAt": runtime.rule_checked_at, "error": runtime.rule_error}

    @app.post("/internal/v1/tasks/{generationId}/redeliver", status_code=202,
              openapi_extra=_request_schema(Redelivery))
    async def redeliver(generationId: str, request: Request,
                        identity=Depends(authorize("tasks:redeliver", "redeliver"))):
        runtime = get_runtime()
        body = await _input(request, Redelivery)
        if getattr(runtime, "box", None) is None:
            raise HTTPException(503, "Delivery unavailable")
        reason = redact(body.reason)
        result = runtime.box.enqueue_manual(generationId, body.requestId, identity.subject,
                                            reason if isinstance(reason, str) else "[redacted]")
        if result is None:
            raise HTTPException(409, "Delivery not eligible")
        return {"requestId": body.requestId, "sendNo": result, "generationId": generationId}

    @app.post("/internal/v1/tasks/{generationId}/diagnostics", response_class=StreamingResponse,
              responses={200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}}},
              openapi_extra=_request_schema(ExportRequest))
    async def diagnostics(generationId: str, request: Request,
                          identity=Depends(authorize("tasks:export", "diagnostics"))):
        runtime = get_runtime()
        body = await _input(request, ExportRequest)
        try:
            stream = export(runtime.diagnostics, generationId)
        except KeyError:
            raise HTTPException(404, "Diagnostic evidence unavailable") from None
        _audit(runtime, request, identity, "DIAGNOSTICS_EXPORT", "diagnostics", body.purpose)
        return StreamingResponse(stream, media_type="application/zip",
                                 headers={"Content-Disposition": f'attachment; filename="{generationId}.zip"',
                                          "Cache-Control": "no-store"})

    return app


class InternalServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self):
        yield


def listener(app, env):
    """Create a separately bound listener without installing a second signal handler."""
    port = int(env["CHECKLIST_INTERNAL_PORT"])
    if not 1 <= port <= 65535:
        raise ValueError("Internal port out of range")
    address = ipaddress.ip_address(env.get("CHECKLIST_INTERNAL_BIND", "127.0.0.1"))
    connection = socket.socket(socket.AF_INET6 if address.version == 6 else socket.AF_INET)
    try:
        connection.bind((str(address), port))
        connection.listen(128)
        connection.setblocking(False)
    except BaseException:
        connection.close()
        raise
    config = uvicorn.Config(app, lifespan="off", access_log=False, log_config=None,
                            timeout_graceful_shutdown=5)
    return InternalServer(config), connection
