"""Injectable boundaries for time, persistence and network I/O."""
from collections.abc import Callable, Mapping
import time
from typing import Protocol


class Clock(Protocol):
    def utc_ms(self) -> int: ...
    def monotonic(self) -> float: ...


class SystemClock:
    def utc_ms(self) -> int:
        return time.time_ns() // 1_000_000

    def monotonic(self) -> float:
        return time.monotonic()


class RuleRepository(Protocol):
    def active_version(self) -> str | None: ...
    def load(self, version: str) -> object: ...


class PageSource(Protocol):
    def read(self, pdf: bytes, *, check: Callable[[], None]) -> tuple[object, ...]: ...


class ModelGateway(Protocol):
    async def invoke(self, node: str, payload: Mapping[str, object], *, timeout: float) -> object: ...


class CallbackTransport(Protocol):
    async def send(self, payload: Mapping[str, object], *, timeout: float) -> int: ...


class ArtifactStore(Protocol):
    def write(self, kind: str, value: object) -> object: ...
    def read(self, artifact_id: str) -> object: ...
