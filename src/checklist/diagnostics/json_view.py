"""Readable diagnostic JSON. Wire payloads and checkpoint identities stay unchanged."""
import json
import re

_OMIT = {"prompt_cache_hit_tokens", "prompt_cache_miss_tokens", "system_fingerprint"}
_ENVELOPES = {"body", "content", "paramsJson"}
_RULE_ID = re.compile(r'\["(?:WORD|GRC)","[0-9a-f]{64}",[0-9]+,[0-9]+\]')


def _invalid_number(value):
    raise ValueError(value)


def readable(value, field=None):
    if isinstance(value, str):
        if field in _ENVELOPES and value.lstrip().startswith(("{", "[")):
            try:
                value = json.loads(value, parse_constant=_invalid_number)
            except (ValueError, RecursionError):
                return value  # Plain text and malformed responses remain inspectable.
        elif _RULE_ID.fullmatch(value):
            value = json.loads(value)
    if isinstance(value, dict):
        return {k: readable(v, k) for k, v in value.items() if k not in _OMIT}
    if isinstance(value, (list, tuple)):
        return [readable(v) for v in value]
    return value


def _wire_keys(value):
    if isinstance(value, list):
        if len(value) == 4 and value[0] in ("WORD", "GRC"):
            encoded = json.dumps(value, separators=(",", ":"))
            if _RULE_ID.fullmatch(encoded):
                return encoded
        return [_wire_keys(v) for v in value]
    if isinstance(value, dict):
        return {k: _wire_keys(v) for k, v in value.items()}
    return value


def response_text(body):
    """Accept legacy response strings and rebuild model message content for replay."""
    if isinstance(body, str):
        return body
    if isinstance(body, dict) and isinstance(body.get("choices"), list):
        choices = []
        for choice in body["choices"]:
            message = choice.get("message") if isinstance(choice, dict) else None
            if isinstance(message, dict) and isinstance(message.get("content"), (list, dict)):
                content = json.dumps(_wire_keys(message["content"]), ensure_ascii=False)
                choice = dict(choice, message=dict(message, content=content))
            choices.append(choice)
        body = dict(body, choices=choices)
    return json.dumps(body, ensure_ascii=False)
