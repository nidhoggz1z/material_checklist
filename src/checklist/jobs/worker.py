"""Run a resizable pool of polling consumers with thread-visible cancellation."""
import asyncio
from collections.abc import Awaitable, Callable
import logging
import sqlite3

from checklist.diagnostics.errors import ProcessingFailure
from checklist.settings import Settings

from .artifacts import ArtifactCorrupt
from .budget import GenerationExpired, JobCancelled
from .queue import JobControl, TaskQueue


_LOGGER = logging.getLogger("checklist.worker")


async def database_call(operation, *args):
    task = asyncio.create_task(asyncio.to_thread(operation, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Ownership must outlive any SQLite work that has already started.
        await asyncio.gather(task, return_exceptions=True)
        raise


class WorkerPool:
    def __init__(self, queue: TaskQueue, settings: Settings,
                 process: Callable[[JobControl], Awaitable[None]], *, poll_seconds: float = 1.0):
        if poll_seconds <= 0:
            raise ValueError("Queue polling interval must be positive")
        self.queue = queue
        self.settings = settings
        self.process = process
        self.poll_seconds = poll_seconds
        self._loop = None
        self._stopping = False
        self._active: dict[str, JobControl] = {}
        self._tasks = ()

    async def __aenter__(self):
        if self._loop is not None:
            raise RuntimeError("Worker pool is already running")
        await database_call(self.queue.recover)
        self._stopping = False
        self._event = asyncio.Event()
        self._claiming = 0
        self._loop = asyncio.get_running_loop()
        self._tasks = ()
        self.resize(self.settings.task_concurrency)
        return self

    def resize(self, limit):
        self._limit = limit
        self._tasks += tuple(asyncio.create_task(self._consume(index), name=f"checklist-consumer-{index}")
                             for index in range(len(self._tasks), limit))
        self.wake()

    async def __aexit__(self, exc_type, error, tb):
        self._stopping = True
        for job in self._active.values():
            job.cancelled.set()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._loop = None

    async def drain(self, timeout: float) -> None:
        self._stopping = True
        self._event.set()
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=timeout)

    def wake(self) -> None:
        loop = self._loop
        if loop is not None:
            loop.call_soon_threadsafe(self._event.set)

    def cancel(self, generation: str) -> None:
        loop = self._loop
        if loop is not None:
            loop.call_soon_threadsafe(self._cancel_active, generation)

    def _cancel_active(self, generation: str) -> None:
        job = self._active.get(generation)
        if job is not None:
            job.cancelled.set()

    async def _consume(self, index) -> None:
        while not self._stopping:
            if index >= self._limit or len(self._active) + self._claiming >= self._limit:
                await asyncio.sleep(min(self.poll_seconds, .25))
                continue
            try:
                self._claiming += 1
                try:
                    claim = await database_call(self.queue.claim)
                finally:
                    self._claiming -= 1
                if self._stopping:
                    return
                if claim is not None:
                    await self._run(self.queue.control(claim))
                    continue
            except (OSError, sqlite3.Error, ValueError, ArtifactCorrupt) as exc:
                _LOGGER.warning("Queue storage unavailable (%s)", type(exc).__name__)
            try:
                await asyncio.wait_for(self._event.wait(), timeout=self.poll_seconds)
            except TimeoutError:
                pass
            else:
                self._event.clear()

    async def _run(self, job: JobControl) -> None:
        generation = job.claim.generation_id
        self._active[generation] = job
        try:
            job.check()
            timeout = asyncio.timeout(job.budget.remaining())
            try:
                async with timeout:
                    await self.process(job)
                job.check()
            except TimeoutError:
                if not timeout.expired():
                    raise
                await database_call(self.queue.timeout, job.claim)
        except JobCancelled:
            return
        except GenerationExpired:
            await database_call(self.queue.timeout, job.claim)
        except ProcessingFailure as error:
            if job.budget.remaining() <= 0:
                await database_call(self.queue.timeout, job.claim)
            else:
                await database_call(self.queue.fail, job.claim, error.code, error.cp_message)
        finally:
            self._active.pop(generation, None)
