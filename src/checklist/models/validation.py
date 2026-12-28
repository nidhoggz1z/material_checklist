import json
import re


_FENCE = re.compile(r"```(?:json)?[ \t]*\r?\n(.*?)(?:\r?\n)?[ \t]*```", re.IGNORECASE | re.DOTALL)
_WS = " \t\r\n"
_ESCAPES = '"\\/bfnrt'
_HEX = "0123456789abcdefABCDEF"
_CONTROLS = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}


class ModelError(RuntimeError):
    def __init__(self, code, *, cause=None):
        super().__init__(code)
        self.cause = cause or code


def _skip_ws(text, pos):
    n = len(text)
    while pos < n and text[pos] in _WS:
        pos += 1
    return pos


def _next_is_value(text, pos):
    k = _skip_ws(text, pos)
    n = len(text)
    if k >= n:
        return False
    if text[k] in '"{[-0123456789':
        return True
    for literal in ("true", "false", "null"):
        end = k + len(literal)
        if text.startswith(literal, k) and (end == n or text[end] in " \t\r\n,}]"):
            return True
    return False


def _starts_object_member(text, pos):
    k = _skip_ws(text, pos)
    n = len(text)
    if k >= n or text[k] != '"':
        return False
    i = k + 1
    limit = min(n, i + 256)
    while i < limit:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch in "\r\n":
            return False
        if ch == '"':
            colon = _skip_ws(text, i + 1)
            return colon < n and text[colon] == ":" and _next_is_value(text, colon + 1)
        i += 1
    return False


def _can_follow_closed(text, pos, stack, depth):
    n = len(text)
    while True:
        k = _skip_ws(text, pos)
        if depth == 0:
            return k == n
        parent = stack[depth - 1]
        if parent == "[":
            if k < n and text[k] == ",":
                return _next_is_value(text, k + 1)
            if k < n and text[k] == "]":
                pos = k + 1
                depth -= 1
                continue
            return False
        if parent == ":":
            if k < n and text[k] == ",":
                return _starts_object_member(text, k + 1)
            if k < n and text[k] == "}":
                pos = k + 1
                depth -= 1
                continue
            return False
        return False


def _is_closing_quote(text, pos, stack):
    j = _skip_ws(text, pos + 1)
    n = len(text)
    if not stack:
        return j == n
    ctx = stack[-1]
    if ctx == "{":
        return j < n and text[j] == ":"
    if ctx == ":":
        if j < n and text[j] == ",":
            return _starts_object_member(text, j + 1)
        if j < n and text[j] == "}":
            return _can_follow_closed(text, j + 1, stack, len(stack) - 1)
        return False
    if ctx == "[":
        if j < n and text[j] == ",":
            return _next_is_value(text, j + 1)
        if j < n and text[j] == "]":
            return _can_follow_closed(text, j + 1, stack, len(stack) - 1)
        return False
    return False


def _repair_json_strings(text):
    """Escape unescaped inner quotes, raw control characters, and invalid backslashes inside JSON strings."""
    out = []
    stack = []
    in_string = False
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if in_string:
            if ch == "\\":
                if i + 1 < n:
                    nxt = text[i + 1]
                    if nxt in _ESCAPES:
                        out.append(text[i:i + 2])
                        i += 2
                        continue
                    if nxt == "u" and i + 6 <= n and all(c in _HEX for c in text[i + 2:i + 6]):
                        out.append(text[i:i + 6])
                        i += 6
                        continue
                out.append("\\\\")
                i += 1
                continue
            if ch == '"':
                if _is_closing_quote(text, i, stack):
                    out.append('"')
                    in_string = False
                else:
                    out.append('\\"')
                i += 1
                continue
            if ord(ch) < 0x20:
                out.append(_CONTROLS.get(ch, f"\\u{ord(ch):04x}"))
                i += 1
                continue
            out.append(ch)
            i += 1
            continue
        out.append(ch)
        if ch == '"':
            in_string = True
        elif ch == "{":
            stack.append("{")
        elif ch == "[":
            stack.append("[")
        elif ch == ":":
            if stack and stack[-1] == "{":
                stack[-1] = ":"
        elif ch == ",":
            if stack and stack[-1] == ":":
                stack[-1] = "{"
        elif ch == "}":
            if stack and stack[-1] in ("{", ":"):
                stack.pop()
        elif ch == "]":
            if stack and stack[-1] == "[":
                stack.pop()
        i += 1
    return "".join(out)


def _loads(raw):
    try:
        return json.loads(raw, parse_constant=reject)
    except json.JSONDecodeError as first:
        repaired = _repair_json_strings(raw)
        if repaired == raw:
            raise
        try:
            return json.loads(repaired, parse_constant=reject)
        except json.JSONDecodeError:
            raise first from None


def decode(response, validator):
    try:
        choice = response.json()["choices"][0]
        if choice["finish_reason"] != "stop":
            cause = "MODEL_TRUNCATED" if choice["finish_reason"] == "length" else "MODEL_INCOMPLETE"
            raise ModelError("MODEL_INVALID_RESPONSE", cause=cause)
        content = choice["message"]["content"]
        if isinstance(content, list) and all(
            isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
            for part in content
        ):
            content = "".join(part["text"] for part in content)
        if not isinstance(content, str):
            raise TypeError("Expected text content")
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise ModelError("MODEL_INVALID_RESPONSE", cause="MODEL_INVALID_ENVELOPE") from exc

    # Only strip a complete leading reasoning block. Never search arbitrary prose for JSON.
    content = content.strip().removeprefix("\ufeff").lstrip()
    if content.startswith("<think>") and "</think>" in content:
        content = content.partition("</think>")[2].strip()
    match = _FENCE.fullmatch(content)
    raw = match.group(1) if match is not None else content
    try:
        result = _loads(raw)
        validate(result, validator)
        return result
    except json.JSONDecodeError as exc:
        reason = f"MODEL_INVALID_JSON_L{exc.lineno}_C{exc.colno}"
        raise ModelError("MODEL_INVALID_RESPONSE", cause=reason) from exc
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise ModelError("MODEL_INVALID_RESPONSE", cause="MODEL_INVALID_SCHEMA") from exc


def reject(value):
    raise ValueError(value)


def validate(value, validator):
    if isinstance(validator, type):
        if not isinstance(value, validator):
            raise ValueError("Unexpected JSON type")
    else:
        validator(value)
