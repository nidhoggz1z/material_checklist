"""Parse and classify submissions before any storage or download."""
import json
import math

from pydantic import ValidationError

from .contracts import AcceptedInput, CPRequest, RejectedInput, SyncError


_IDENTIFIERS = ("bsnEvtId", "taskId", "userNo")
_REQUIRED = (*_IDENTIFIERS, "aspdNm", "prcsStage", "replyImageUrl")


def _reject_constant(value: str) -> float:
    raise ValueError("Non-finite JSON number")


def _finite_float(value: str) -> float:
    parsed = float(value)
    return parsed if math.isfinite(parsed) else _reject_constant(value)


def _missing(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def validate_input(content_type: str, body: bytes) -> AcceptedInput | RejectedInput | SyncError:
    if content_type.partition(";")[0].strip().lower() != "application/json":
        return SyncError(400, "请求须使用 application/json")
    try:
        original = json.loads(body.decode("utf-8"), parse_constant=_reject_constant, parse_float=_finite_float)
    except (ValueError, RecursionError):
        return SyncError(400, "JSON 格式无效")
    if not isinstance(original, dict):
        return SyncError(422, "请求须为 JSON 对象")

    fields = original
    if not any(key in original for key in _REQUIRED) and isinstance(original.get("businessData"), dict):
        fields = original["businessData"]
    missing = tuple(key for key in _REQUIRED if _missing(fields.get(key)))
    try:
        dto = CPRequest.model_validate({key: value for key, value in fields.items() if key not in missing})
    except ValidationError as error:
        missing_locations = {(key,) for key in missing}
        errors = error.errors(include_url=False, include_context=False, include_input=False)
        if "taskId" not in missing and all(
            item["type"] == "missing" and item["loc"] in missing_locations for item in errors
        ):
            identity = {key: None if key in missing else fields[key].strip() for key in _IDENTIFIERS}
            return RejectedInput(identity, missing)
        return SyncError(422, "请求字段缺失或格式无效")
    return AcceptedInput(original, dto.model_dump(), raw_body=body)
