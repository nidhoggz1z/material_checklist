from dataclasses import replace
import logging

from checklist.delivery.payload import timestamp
from checklist.diagnostics.errors import Incident, ProcessingFailure
from checklist.jobs.artifacts import ArtifactCorrupt
from checklist.jobs.budget import GenerationExpired, JobCancelled
from checklist.jobs.checkpoints import Checkpoints
from checklist.jobs.terminal import commit
from checklist.models.validation import ModelError
from checklist.results.projection import verify


async def run(job, prepare, generate, *, log=None):
    queue = job.queue
    try:
        job.check()
        context = await prepare(job)
        while True:
            job.check()
            now = queue.clock.utc_ms()
            checkpoints = Checkpoints(queue.db,queue.artifacts,queue.clock)
            key = job.claim.generation_id,job.claim.round_number,"validated","report"
            try:
                report = checkpoints.load(*key)
            except KeyError:
                report = await generate(job,context,timestamp(now)[:10])
                verify(report["projection"])
                job.check()
                if report["projection"]["rows"] or job.claim.round_number == 3:
                    checkpoints.save(*key,"result",report)
            verify(report["projection"])
            if not commit(job,report,queue.clock.utc_ms()):
                return
            job = replace(job,claim=replace(job.claim,round_number=job.claim.round_number+1))
    except JobCancelled:
        return
    except Exception as exc:
        if not queue.is_current(job.claim) or job.cancelled.is_set():
            return
        if isinstance(exc,GenerationExpired) or not job.budget.remaining():
            queue.timeout(job.claim)
            return
        while isinstance(exc,ExceptionGroup):
            exc = exc.exceptions[0]
        code, message = "GENERATION_ERROR", "材料清单生成失败"
        if isinstance(exc,ProcessingFailure):
            code, message = exc.code, exc.cp_message
        elif isinstance(exc,ModelError):
            code, message = str(exc), "材料判断服务返回异常"
        elif isinstance(exc,(ArtifactCorrupt,KeyError)):
            code, message = "SNAPSHOT_INVALID", "任务快照不可用"
        model_failure = isinstance(exc, ModelError)
        cause = exc.cause if model_failure else type(exc).__name__
        logging.getLogger(__name__).error("Generation %s failed (%s, %s, stage=%s, batch=%s)",
                                          job.claim.generation_id, code, cause,
                                          getattr(exc, "node", None), getattr(exc, "batch", None))
        if queue.fail(job.claim,code,message) and log is not None:
            with queue.db.read() as conn:
                row = conn.execute("SELECT stage FROM submissions WHERE generation_id=?",
                                   (job.claim.generation_id,)).fetchone()
            stage = row["stage"] if row and row["stage"] else "prepare"
            stage = getattr(exc, "node", stage)
            direct_cause = str(exc) if isinstance(exc, ProcessingFailure) else cause
            if getattr(exc, "http_status", None) is not None:
                direct_cause = f"{direct_cause} (HTTP {exc.http_status})"
            suggestion = "核对当前阶段的输入、规则快照与调用记录"
            if model_failure:
                suggestion = "检查模型连接、超时和 HTTP 状态码"
                if cause.startswith(("MODEL_INVALID", "MODEL_TRUNCATED", "MODEL_INCOMPLETE")):
                    suggestion = "检查该批次模型返回的 JSON、字段结构和输出长度限制"
            incident = Incident(code, direct_cause, None, suggestion, message, False,
                                business_impact="本次生成失败", action="已提交失败终态", outcome="FAILED")
            log.error(job.claim.generation_id, stage, job.claim.round_number, incident, exc)
