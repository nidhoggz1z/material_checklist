
"""FastAPI submission endpoint for the standalone checklist service."""
from uuid import uuid4

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from checklist.jobs.submit import SubmissionService, SubmissionUnavailable

from .contracts import RejectedInput, SyncError
from .validation import validate_input


class TaskReply(BaseModel):
    bsnEvtId: str | None
    taskId: str
    userNo: str | None
    autoReply: str


class ErrorReply(BaseModel):
    reply: str


def task_router(service: SubmissionService | None = None) -> APIRouter:
    router = APIRouter()

    @router.post("/api/v1/tasks", response_model=TaskReply, responses={
        400: {"model": ErrorReply, "description": "Invalid media type or JSON"},
        422: {"model": ErrorReply, "description": "Invalid business fields"},
        503: {"model": ErrorReply, "description": "Admission unavailable"},
    }, openapi_extra={"requestBody": {"required": True, "content": {
        "application/json": {"schema": {"type": "object", "description":
            "CP fields at the root or in a businessData object. See standalone runtime contract T1."}},
    }}})
    async def create_task(request: Request):
        runtime = getattr(request.app.state, "runtime", None)
        log = getattr(runtime, "log", None)
        if runtime is not None:
            runtime.received += 1

        async def log_rejection(outcome):
            if log is not None:
                await run_in_threadpool(log.summary, uuid4().hex, "admission", outcome, error=True)

        result = validate_input(request.headers.get("content-type", ""), await request.body())
        if isinstance(result, SyncError):
            await log_rejection(f"HTTP_{result.status}")
            return JSONResponse(status_code=result.status, content={"reply": result.reply})
        submissions = service if service is not None else request.app.state.runtime.service
        try:
            if submissions is None:
                raise SubmissionUnavailable("Task configuration unavailable")
            operation = submissions.reject if isinstance(result, RejectedInput) else submissions.accept
            reply = await run_in_threadpool(operation, result)
            if isinstance(result, RejectedInput):
                await log_rejection("MISSING_FIELDS")
            return reply
        except SubmissionUnavailable:
            await log_rejection("HTTP_503")
            return JSONResponse(status_code=503, content={"reply": "服务暂不可用"})

    return router
