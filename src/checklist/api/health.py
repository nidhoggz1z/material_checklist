
"""Separate process liveness from durable admission readiness."""
import sqlite3

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse


router = APIRouter()


@router.get("/health", summary="Service liveness")
def health(request: Request):
    runtime = request.app.state.runtime
    tasks = {}
    storage_readable = False
    rejected = None
    if runtime.db is not None:
        try:
            with runtime.db.read() as conn:
                tasks = dict(conn.execute("SELECT state,count(*) FROM submissions GROUP BY state").fetchall())
                rejected = conn.execute("SELECT count(*) FROM rejections").fetchone()[0]
                storage_readable = True
        except (OSError, RuntimeError, sqlite3.Error):
            pass
    return {"status": "healthy", "service": "material-checklist-gateway",
            "ruleVersion": runtime.rule_version, "ruleError": runtime.rule_error,
            "storageReadable": storage_readable, "rejected": rejected,
            "instanceId": runtime.instance_id, "receivedSinceStart": runtime.received,
            "logReadyAtStartup": runtime.log_ready, "detailedLogs": runtime.settings.detailed_logs,
            "concurrency": {"tasks": runtime.settings.task_concurrency,
                            "models": runtime.settings.model_concurrency}, "tasks": tasks}


@router.get("/ready", include_in_schema=False)
def ready(request: Request):
    runtime = request.app.state.runtime
    available = runtime.configuration() is not None
    return JSONResponse({"status": "ready" if available else "unavailable"}, status_code=200 if available else 503)
