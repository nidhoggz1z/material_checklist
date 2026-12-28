"""Track the original task budget across wall-clock changes and restarts."""
from dataclasses import dataclass

from checklist.ports import Clock


class JobCancelled(RuntimeError):
    """Work no longer belongs to the effective generation and round."""


class GenerationExpired(TimeoutError):
    """Generation time is exhausted, with callback reserve measured separately."""


@dataclass(frozen=True, slots=True)
class Budget:
    clock: Clock
    total_end: float
    reserve_seconds: int

    @classmethod
    def resume(cls, clock: Clock, deadline_ms: int, reserve_seconds: int) -> "Budget":
        return cls(clock, clock.monotonic() + (deadline_ms - clock.utc_ms()) / 1000, reserve_seconds)

    def remaining(self, limit: float | None = None) -> float:
        remaining = max(0.0, self.total_end - self.reserve_seconds - self.clock.monotonic())
        return remaining if limit is None else min(remaining, limit)

    def callback_remaining(self) -> float:
        return max(0.0, self.total_end - self.clock.monotonic())

    def check(self) -> None:
        if self.remaining() <= 0:
            raise GenerationExpired("Generation budget exhausted")
