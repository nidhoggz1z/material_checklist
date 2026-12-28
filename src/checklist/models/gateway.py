"""Gate model calls with service-wide capacity and use an HTTP client with retries off."""
import asyncio
from contextlib import nullcontext
from hashlib import sha256
import json

import httpx

from checklist.diagnostics.events import NO_RESPONSE
from checklist.diagnostics.redact import redact
from checklist.jobs.budget import JobCancelled
from checklist.jobs.checkpoints import current_processing
from .profiles import NODES, Profile
from .validation import ModelError, decode, validate


class Gateway:
    def __init__(self, client, profiles, settings, checkpoints, log, *, respond=None, journal=None, slots=None):
        self.client, self.profiles, self.settings = client, profiles, settings
        self.slots = slots if slots is not None else asyncio.Semaphore(settings.model_concurrency)
        self.cp, self.log = checkpoints, log
        self.respond = respond
        self.journal = journal

    def _record(self, key, purpose, request):
        artifact = (self.cp.artifacts.prepare("request", redact(request), generation_id=key[0])
                    if self.log.detailed else nullcontext())
        with artifact as ref, self.cp.db.write() as conn:
            if not current_processing(conn, *key[:2]):
                raise JobCancelled(key[0])
            history = conn.execute(
                "SELECT purpose,error_code FROM calls WHERE generation_id=? AND round=? "
                "AND stage=? AND batch=? ORDER BY call_no",
                key).fetchall()
            if purpose in ("REPAIR", "TRANSPORT") and any(r[0] == purpose for r in history):
                raise ModelError("MODEL_RETRY_EXHAUSTED", cause=history[-1]["error_code"])
            number = len(history) + 1
            if ref:
                ref.register(conn)
            conn.execute("""INSERT INTO calls(generation_id,round,stage,batch,call_no,purpose,state,request_ref)
                            VALUES (?,?,?,?,?,?,'RUNNING',?)""", (*key, number, purpose, ref and ref.id))
            return number

    def _update(self, key, **values):
        with self.cp.db.write() as conn:
            fields = ",".join(f"{k}=?" for k in values)
            conn.execute(f"""UPDATE calls SET {fields}
                WHERE generation_id=? AND round=? AND stage=? AND batch=? AND call_no=?""",
                         (*values.values(), *key))

    async def call(self, job, node, batch, payload, validator, *, purpose="INITIAL"):
        job.check()
        profile = self.profiles[node]
        key = (job.claim.generation_id, job.claim.round_number, node, batch)
        unit = batch + "_" + purpose
        data = redact(payload)
        signature = sha256(json.dumps([profile.__dict__, data], sort_keys=True).encode()).hexdigest()
        try:
            saved = self.cp.load(*key[:3], unit)
        except KeyError:
            pass
        else:
            if signature != saved["signature"]:
                raise ModelError("MODEL_INPUT_CHANGED")
            validate(saved["answer"], validator)
            return saved["answer"]
        with self.cp.db.read() as conn:
            history = conn.execute("""SELECT purpose,state FROM calls
                WHERE generation_id=? AND round=? AND stage=? AND batch=? ORDER BY call_no""",key).fetchall()
        last = history[-1]["state"] if history else None
        if last == "FAILED":
            raise ModelError("MODEL_PREVIOUS_FAILURE")
        retry = {"INTERRUPTED":"TRANSPORT", "TRANSIENT":"TRANSPORT",
                 "CANCELLED":"TRANSPORT", "INVALID":"REPAIR"}.get(last,purpose)
        repairing = retry == "REPAIR" or (retry == "TRANSPORT" and any(r[0]=="REPAIR" for r in history))
        while True:
            job.check()
            body = profile.body(self.settings, data, repairing)
            request = dict(body=body, promptVersion=profile.prompt_version,
                           schemaVersion=profile.schema_version, purpose=retry, origin=purpose)
            async with asyncio.timeout(job.budget.remaining()):
                async with self.slots:
                    job.check()
                    no = self._record(key, retry, request)
                    start = self.cp.clock.monotonic()
                    raw, result, outcome = NO_RESPONSE, None, "FAILED"
                    failure = None
                    try:
                        if self.journal:
                            self.journal.attempt(key, no, request)
                        timeout = job.budget.remaining(min(profile.timeout, self.settings.model_timeout_seconds))
                        async with asyncio.timeout(timeout):
                            if self.respond is None:
                                response = await self.client.post(profile.endpoint, json=body, timeout=timeout,
                                                                  follow_redirects=False)
                            else:
                                response = await self.respond(key, no, request, profile, timeout)
                        raw = dict(status=response.status_code, body=response.text,
                                   requestId=response.headers.get("x-request-id"))
                        if self.log.detailed:
                            with self.cp.artifacts.prepare("response", redact(raw), generation_id=key[0]) as ref:
                                with self.cp.db.write() as conn:
                                    ref.register(conn)
                                self._update((*key, no), response_ref=ref.id)
                        job.check()
                        if response.status_code == 429 or response.is_server_error:
                            failure = ModelError(f"MODEL_HTTP_{response.status_code}")
                            outcome = "TRANSIENT"
                        elif not response.is_success:
                            raise ModelError(f"MODEL_HTTP_{response.status_code}")
                        else:
                            try:
                                result = decode(response, validator)
                            except ModelError as exc:
                                failure = exc
                                outcome = "INVALID"
                            else:
                                self.cp.save(*key[:3], unit, "decisions",
                                             {"signature": signature, "answer": result})
                                outcome = "DONE"
                                return result
                    except (httpx.TransportError, TimeoutError) as exc:
                        failure = exc
                        outcome = "TRANSIENT"
                    except (asyncio.CancelledError, JobCancelled):
                        outcome = "CANCELLED"
                        raise
                    except Exception as exc:
                        failure = exc
                        raise
                    finally:
                        elapsed = int((self.cp.clock.monotonic() - start) * 1000)
                        error = None if outcome == "DONE" else outcome
                        if isinstance(failure, ModelError):
                            error = failure.cause
                        elif isinstance(failure, (httpx.TransportError, TimeoutError)):
                            error = "MODEL_" + type(failure).__name__.upper()
                        self._update((*key, no), state=outcome, elapsed_ms=elapsed, error_code=error)
                        self.log.call(*key, no, request=request, response=raw, parsed=result,
                                      elapsed_ms=elapsed, outcome=outcome)
                        if self.journal:
                            self.journal.response(key, no, retry, raw, result, outcome, elapsed, failure)
            retry = "TRANSPORT" if outcome == "TRANSIENT" else "REPAIR"
            repairing |= retry == "REPAIR"
