"""Error descriptions with separate evidence, inference and public messages."""
from dataclasses import dataclass
from pathlib import Path
import traceback


class ProcessingFailure(RuntimeError):
    def __init__(self, code: str, cp_message: str):
        self.code = code
        self.cp_message = cp_message
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class Incident:
    code: str
    direct_cause: str
    possible_cause: str | None
    suggestion: str
    cp_message: str
    retryable: bool
    parent_event_id: str | None = None
    object_key: str | None = None
    business_impact: str | None = None
    action: str | None = None
    outcome: str | None = None


def error_chain(error: BaseException | None) -> list[dict]:
    chain = []
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        chain.append({
            "type": type(error).__name__,
            "stack": [{"file": Path(frame.filename).name, "line": frame.lineno, "function": frame.name}
                      for frame in traceback.extract_tb(error.__traceback__)],
        })
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return chain
