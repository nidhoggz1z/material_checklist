import json
import re


_FENCE = re.compile(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n[ \t]*```", re.IGNORECASE | re.DOTALL)


class ModelError(RuntimeError):
    pass


def decode(response, validator):
    try:
        choice = response.json()["choices"][0]
        if choice["finish_reason"] != "stop":
            raise ValueError("Incomplete answer")
        content = choice["message"]["content"]
        if not isinstance(content, str):
            raise TypeError("Expected text content")
        match = _FENCE.fullmatch(content.strip())
        raw = match.group(1) if match is not None else content
        result = json.loads(raw, parse_constant=reject)
        validate(result, validator)
        return result
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise ModelError("MODEL_INVALID_RESPONSE") from exc


def reject(value):
    raise ValueError(value)


def validate(value, validator):
    if isinstance(validator, type):
        if not isinstance(value, validator):
            raise ValueError("Unexpected JSON type")
    else:
        validator(value)
