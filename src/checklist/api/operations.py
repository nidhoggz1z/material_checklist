"""Narrow operations API mounted on the business listener."""
import asyncio
from datetime import date as Date, datetime, time
from urllib.parse import quote, urlsplit

import httpx
from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from checklist.diagnostics.export import export
from checklist.diagnostics.folders import BEIJING
from checklist.diagnostics.steps import step_files
from checklist.tuning import Conflict


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    version: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=256)


class Patch(Change):
    changes: dict


class Rollback(Change):
    target: int = Field(ge=0)


def _lookup(runtime, task=None, status=None, day=None, seq=None, cursor=2**63-1, limit=1):
    where = ["s.seq<?", """NOT EXISTS (SELECT 1 FROM audit a WHERE a.generation_id=s.generation_id
                                       AND a.action='DIAGNOSTICS_EXPIRED')"""]
    args = [cursor]
    for field, value in (("s.task_id", task), ("s.state", status), ("s.seq", seq)):
        if value is not None:
            where.append(field+"=?")
            args.append(value)
    if day is not None:
        start = int(datetime.combine(day, time(), BEIJING).timestamp()*1000)
        where.append("s.created_at>=? AND s.created_at<?")
        args.extend([start, start+86400000])
    with runtime.db.read() as conn:
        rows = conn.execute(f"""SELECT s.seq,s.generation_id AS generationId,s.task_id AS taskId,
            s.bsn_evt_id AS bsnEvtId,s.state,s.stage,s.round,s.created_at AS createdAt,s.reason,
            o.state AS deliveryState,f.folder,f.detailed FROM submissions s
            LEFT JOIN outbox o USING(generation_id) LEFT JOIN task_folders f USING(generation_id)
            WHERE {' AND '.join(where)} ORDER BY s.seq DESC LIMIT ?""", [*args, limit]).fetchall()
    return [dict(row) for row in rows]


async def _probe(url):
    parts = urlsplit(url)
    try:
        async with asyncio.timeout(3):
            _, writer = await asyncio.open_connection(parts.hostname, parts.port or (443 if parts.scheme=="https" else 80))
            writer.close()
            await writer.wait_closed()
        return True
    except (TimeoutError, OSError):
        return False


def register(app, get_runtime, authorize, parse):
    def access(scope, operation):
        return Depends(authorize(scope, operation))

    def tuning():
        runtime = get_runtime()
        if not runtime.accepting:
            raise HTTPException(503, "Runtime unavailable")
        return runtime.tuning

    @app.get("/logs", dependencies=[access("tasks:summary", "list_logs")])
    def logs(taskId: str | None = None, status: str | None = None, date: Date | None = None,
             cursor: int = Query(2**63-1, ge=0, le=2**63-1), limit: int = Query(50, ge=1, le=100)):
        rows = _lookup(get_runtime(), taskId, status, date, cursor=cursor, limit=limit+1)
        return {"items": rows[:limit], "nextCursor": rows[limit-1]["seq"] if len(rows)>limit else None}

    def find(taskId: str, seq: int | None = Query(None, ge=1, le=2**63-1)):
        rows = _lookup(get_runtime(), taskId, seq=seq)
        if not rows:
            raise HTTPException(404, "Log unavailable")
        return rows[0]

    def detailed(row=Depends(find)):
        if row["detailed"] == 0 or (row["detailed"] is None and not get_runtime().log.detailed):
            raise HTTPException(404, "Detailed logs disabled for this task")
        return row

    def files(row=Depends(find)):
        try:
            return step_files(get_runtime().diagnostics.snapshot(row["generationId"]))
        except KeyError:
            raise HTTPException(404, "Log unavailable") from None

    def details(row=Depends(detailed)):
        return files(row)

    @app.get("/logs/{taskId:path}/steps/{step}", dependencies=[access("tasks:detail", "log_step")])
    def step(step: str, documents=Depends(details)):
        matches = {k: v for k, v in documents.items() if k.startswith(step+"_")}
        if not matches:
            raise HTTPException(404, "Unknown step")
        return matches

    @app.get("/logs/{taskId:path}/materials", dependencies=[access("tasks:detail", "log_materials")])
    def materials(documents=Depends(files)):
        return documents["材料清单.json"]

    @app.get("/logs/{taskId:path}/errors", dependencies=[access("tasks:detail", "log_errors")])
    def errors(documents=Depends(files)):
        return documents["生成异常.json"]

    @app.get("/logs/{taskId:path}/download", dependencies=[access("tasks:export", "log_download")])
    def download(row=Depends(detailed)):
        try:
            stream = export(get_runtime().diagnostics, row["generationId"])
        except KeyError:
            raise HTTPException(404, "Log unavailable") from None
        name = (row["folder"] or str(row["seq"])).split("/")[-1]+".zip"
        return StreamingResponse(stream, media_type="application/zip",
                                 headers={"Content-Disposition": "attachment; filename*=UTF-8''"+quote(name)})

    @app.get("/logs/{taskId:path}", dependencies=[access("tasks:summary", "get_log")])
    def log(row=Depends(find)):
        return row

    @app.get("/config", dependencies=[access("config:read", "read_config")])
    async def config():
        return tuning().view()

    @app.get("/config/history", dependencies=[access("config:read", "config_history")])
    async def history(limit: int = Query(50, ge=1, le=100), before: int = Query(2**63-1, ge=1)):
        entries = tuning().history
        end = min(len(entries), before-1)
        return {"items": entries[max(0, end-limit):end][::-1]}

    async def update(request, identity, model):
        change = await parse(request, model)
        try:
            return await tuning().update(get_runtime().apply, actor=identity.subject, **change.model_dump())
        except Conflict:
            raise HTTPException(409, "Reload current version") from None
        except (ValueError, KeyError, httpx.InvalidURL):
            raise HTTPException(422, "Invalid runtime parameters") from None
        except OSError:
            raise HTTPException(503, "Configuration storage unavailable") from None

    @app.patch("/config")
    async def patch(request: Request, identity=access("config:write", "patch_config")):
        return await update(request, identity, Patch)

    @app.post("/config/rollback")
    async def rollback(request: Request, identity=access("config:write", "rollback_config")):
        return await update(request, identity, Rollback)

    @app.post("/config/test", dependencies=[access("config:read", "test_config")])
    async def test():
        plan = tuning().current
        targets = {node: profile.endpoint for node, profile in plan.network.profiles.items()}
        targets["cp"] = plan.network.cp_url
        for name in ("primary", "fallback"):
            endpoint = getattr(plan.network.images, name)
            if endpoint:
                targets[name] = endpoint.base_url
        if plan.site.ocr_backend == "mineru":
            targets["mineru"] = plan.provider.endpoint
        urls = set(targets.values())
        results = dict(zip(urls, await asyncio.gather(*(_probe(url) for url in urls))))
        return {"tcp": {key: results[url] for key, url in targets.items()}}
