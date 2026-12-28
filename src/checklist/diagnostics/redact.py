"""Remove sensitive transport and image data before serialization."""
from collections.abc import Mapping
import json
import math
import re
from urllib.parse import urlsplit, urlunsplit

from checklist.jobs.artifacts import contains_binary_document


_URL = re.compile(r"https?://[^\s<>\x22\x27，。；]+", re.IGNORECASE)
_HEADER_TEXT = re.compile(
    r"(?i)\b(?:authorization|cookie|api[_ -]?key|access[_ -]?token|password|secret)"
    r"[\x22\x27]?\s*[:=]|\bBearer\s+\S+"
)
_SECURE_NAMES = {
    "authorization", "proxyauthorization", "cookie", "setcookie", "apikey", "token",
    "credential", "credentials", "secret", "password", "signature", "accesstoken",
    "refreshtoken", "au", "checklistimageau", "imageauth", "downloadauth", "authparams", "idcardno", "pdf",
    "imagebytes", "encodedimage", "base64", "pdfbytes", "rawpdf",
}


def safe_location(value: str) -> str:
    """Return the path and origin without URL credentials, query or fragment."""
    try:
        parts = urlsplit(value)
        if not parts.netloc:
            return parts.path
        host = parts.hostname
        if not host:
            return "[redacted URL]"
        hostname = f"[{host}]" if ":" in host else host
        authority = f"{hostname}:{parts.port}" if parts.port is not None else hostname
        return urlunsplit((parts.scheme, authority, parts.path, "", ""))
    except ValueError:
        return "[redacted URL]"


def redact(value: object, *, protect_identity: bool = True, _depth: int = 0) -> object:
    if _depth > 30:
        return {"omitted": "nesting limit"}
    if isinstance(value, Mapping):
        result = {}
        for key, item in value.items():
            if not isinstance(key, str):
                continue
            normalized = re.sub(r"[^a-z0-9]", "", key.lower())
            sensitive = normalized in _SECURE_NAMES or normalized.endswith(("apikey", "password", "secret", "token"))
            if sensitive and (protect_identity or normalized != "idcardno"):
                result[key] = "[redacted]"
            elif normalized.endswith(("url", "uri")) and isinstance(item, str):
                result[key] = "[redacted]" if contains_binary_document(item) else safe_location(item)
            else:
                result[key] = redact(item, protect_identity=protect_identity, _depth=_depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [redact(item, protect_identity=protect_identity, _depth=_depth + 1) for item in value]
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"omitted": "binary", "length": len(value)}
    if isinstance(value, str):
        if contains_binary_document(value):
            return {"omitted": "document or image", "length": len(value)}
        if value.lstrip().startswith(("{", "[", '"')):
            try:
                parsed = json.loads(value)
            except (ValueError, RecursionError):
                pass
            else:
                protected = redact(parsed, protect_identity=protect_identity, _depth=_depth + 1)
                return value if protected == parsed else json.dumps(protected, ensure_ascii=False)
        cleaned = _URL.sub(lambda match: safe_location(match[0]), value)
        if _HEADER_TEXT.search(cleaned):
            return {"omitted": "credential", "length": len(value)}
        return cleaned
    if value is None or isinstance(value, (bool, int)) or (isinstance(value, float) and math.isfinite(value)):
        return value
    return {"omitted": "unsupported value"}
