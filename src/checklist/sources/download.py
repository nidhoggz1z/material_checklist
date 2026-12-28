"""Fetch and verify approval PDFs without persisting source bytes."""
import asyncio
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from hashlib import sha256
import math
import re
from urllib.parse import parse_qsl, quote, unquote, urljoin, urlsplit

import httpx

from checklist.diagnostics.errors import ProcessingFailure
from checklist.diagnostics.redact import safe_location
from checklist.jobs.artifacts import FileArtifacts
from checklist.jobs.budget import GenerationExpired
from checklist.jobs.checkpoints import Checkpoints
from checklist.jobs.queue import JobControl
from checklist.ports import Clock


MAX_PDF_BYTES = 10 * 1024 * 1024
_MAX_REDIRECTS = 5
_DOWNLOAD_SECONDS = 60
_REDIRECTS = {301, 302, 303, 307, 308}
_BACKUP_STATUS = {404, 410, 429, 500, 502, 503, 504}
_BAD_ESCAPE = re.compile(r"%(?![0-9a-fA-F]{2})")


class DownloadError(ProcessingFailure):
    def __init__(self, code: str, *, retryable: bool = False, http_status: int | None = None,
                 attempts: tuple["DownloadAttempt", ...] = ()):
        message = {
            "SOURCE_CHANGED": "批复影像已变化",
            "SOURCE_UNRECOVERABLE": "原批复影像地址无法恢复",
            "SOURCE_TOO_LARGE": "批复影像超过大小限制",
        }.get(code, "批复影像下载失败")
        super().__init__(code, message)
        self.retryable = retryable
        self.http_status = http_status
        self.attempts = attempts


def _unchanged() -> None:
    pass


def _unbounded() -> float:
    return math.inf


def _safe_parts(path: str) -> bool:
    decoded = unquote(path)
    return ("\\" not in decoded and not any(ord(c) < 32 or ord(c) == 127 for c in decoded)
            and not any(part in {".", ".."} for part in decoded.split("/")))


def _address(url: str) -> tuple[tuple[str, str, int], str]:
    try:
        if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url) or _BAD_ESCAPE.search(url):
            raise ValueError()
        parts = urlsplit(url)
        if (parts.scheme not in {"http", "https"} or not parts.hostname or "\\" in parts.netloc
                or parts.username is not None or parts.password is not None or parts.fragment
                or not _safe_parts(parts.path)):
            raise ValueError()
        port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
        if not 1 <= port <= 65535:
            raise ValueError()
        return (parts.scheme, parts.hostname.lower(), port), unquote(parts.path or "/")
    except ValueError:
        raise DownloadError("SOURCE_NOT_ALLOWED") from None


def _encode_relative(value: str) -> str:
    parts = value.removeprefix("/").split("/")
    if ("://" in value or "\\" in value or any(ord(c) < 32 or ord(c) == 127 for c in value)
            or any(not part.strip() or part in {".", ".."} for part in parts)):
        raise DownloadError("SOURCE_NOT_ALLOWED")
    # Keep valid %HH escapes byte-for-byte. Encode literal percent signs and raw text once.
    return "/".join(quote(_BAD_ESCAPE.sub("%25", part), safe="%") for part in parts)


@dataclass(frozen=True, slots=True)
class DownloadEndpoint:
    base_url: str
    auth_params: Mapping[str, str] = field(default_factory=dict, repr=False)

    def __post_init__(self):
        _address(self.base_url)
        if urlsplit(self.base_url).query:
            raise ValueError("Download endpoint must be configured without a query")

    def url_for(self, encoded: str) -> str:
        base = f"{self.base_url.rstrip('/')}/{encoded}"
        return str(httpx.URL(base, params=self.auth_params)) if self.auth_params else base


def _query_keys(url: str, auth: Mapping[str, str]) -> tuple[str, ...]:
    if auth:
        return tuple(auth.keys())
    try:
        return tuple(dict.fromkeys(k for k, _ in parse_qsl(urlsplit(url).query, keep_blank_values=True)))
    except ValueError:
        return ()


def _masked_url(url: str, auth: Mapping[str, str]) -> str:
    base = safe_location(url)
    keys = _query_keys(url, auth)
    return f"{base}?{'&'.join(f'{key}=[redacted]' for key in keys)}" if keys else base


@dataclass(frozen=True, slots=True)
class DownloadAttempt:
    locator: str
    outcome: str
    elapsed_ms: int
    query_params: tuple[str, ...] = ()
    http_status: int | None = None


@dataclass(frozen=True, slots=True)
class DownloadMetadata:
    locator: str
    digest: str
    size: int
    attempts: tuple[DownloadAttempt, ...]


@dataclass(frozen=True, slots=True)
class Downloaded:
    pdf: bytes = field(repr=False)
    meta: DownloadMetadata


class Downloader:
    def __init__(self, clock: Clock, *, allowed: tuple[str, ...] = (), primary: DownloadEndpoint | None = None,
                 fallback: DownloadEndpoint | None = None, transport: httpx.AsyncBaseTransport | None = None):
        self.clock = clock
        self.timeout_seconds = _DOWNLOAD_SECONDS
        self.primary = primary
        self.fallback = fallback
        self.transport = transport
        bases = (*allowed, *(endpoint.base_url for endpoint in (primary, fallback) if endpoint is not None))
        self.scopes = tuple((origin, path.rstrip("/")) for origin, path in map(_address, bases))

    def _allow(self, url: str) -> tuple[str, str, int]:
        origin, path = _address(url)
        if not any(origin == allowed and (path == prefix or path.startswith(prefix + "/"))
                   for allowed, prefix in self.scopes):
            raise DownloadError("SOURCE_NOT_ALLOWED")
        return origin

    def _resolve(self, locator: str, *, live_link: str | None = None,
                 requires_live_link: bool = False) -> tuple[str, tuple[tuple[str, str, Mapping[str, str]], ...]]:
        if requires_live_link and live_link is None:
            raise DownloadError("SOURCE_UNRECOVERABLE")
        value = live_link if live_link is not None else locator
        if value.lower().startswith(("http://", "https://")):
            return "absolute", (("direct", value, {}),)
        if self.primary is None:
            raise DownloadError("SOURCE_NOT_CONFIGURED")
        encoded = _encode_relative(value)
        targets = tuple(
            (role, endpoint.url_for(encoded), endpoint.auth_params)
            for role, endpoint in (("primary", self.primary), ("fallback", self.fallback))
            if endpoint is not None
        )
        return "relative", targets

    def describe_targets(self, locator: str, *, live_link: str | None = None,
                         requires_live_link: bool = False) -> dict:
        value = live_link if live_link is not None else locator
        fallback_mode = "absolute" if value.lower().startswith(("http://", "https://")) else "relative"
        try:
            mode, targets = self._resolve(locator, live_link=live_link, requires_live_link=requires_live_link)
        except DownloadError as exc:
            return {"mode": fallback_mode, "targets": [], "error": exc.code}
        return {
            "mode": mode,
            "targets": [
                {
                    "role": role,
                    "url": safe_location(target_url),
                    "queryParams": list(_query_keys(target_url, auth)),
                    "requestUrl": _masked_url(target_url, auth),
                }
                for role, target_url, auth in targets
            ],
        }

    async def fetch(self, locator: str, *, live_link: str | None = None, requires_live_link: bool = False,
                    expected_digest: str | None = None, check: Callable[[], None] = _unchanged,
                    remaining: Callable[[], float] = _unbounded) -> Downloaded:
        _, targets = self._resolve(locator, live_link=live_link, requires_live_link=requires_live_link)

        attempts = []
        async with httpx.AsyncClient(transport=self.transport, trust_env=False, follow_redirects=False,
                                     headers={"Accept-Encoding": "identity"}) as client:
            for index, (_, url, auth) in enumerate(targets):
                check()
                started = self.clock.monotonic()
                query_params = _query_keys(url, auth)
                try:
                    timeout = min(self.timeout_seconds, remaining())
                    if timeout <= 0:
                        raise DownloadError("SOURCE_BUDGET_EXPIRED")
                    async with asyncio.timeout(timeout):
                        data, final = await self._stream(client, url, auth, check, timeout)
                except GenerationExpired:
                    raise
                except TimeoutError:
                    error = DownloadError("SOURCE_TIMEOUT", retryable=True)
                except httpx.HTTPError:
                    error = DownloadError("SOURCE_UNAVAILABLE", retryable=True)
                except DownloadError as failure:
                    error = failure
                else:
                    check()
                    digest = sha256(data).hexdigest()
                    if expected_digest is not None and digest != expected_digest:
                        raise DownloadError("SOURCE_CHANGED")
                    attempts.append(DownloadAttempt(safe_location(url), "OK", self._elapsed(started),
                                                    query_params=query_params, http_status=200))
                    return Downloaded(data, DownloadMetadata(safe_location(final), digest, len(data), tuple(attempts)))
                attempts.append(DownloadAttempt(safe_location(url), error.code, self._elapsed(started),
                                                query_params=query_params, http_status=error.http_status))
                if not error.retryable or index == len(targets) - 1:
                    error.attempts = tuple(attempts)
                    raise error from None
        raise DownloadError("SOURCE_UNAVAILABLE")

    def _elapsed(self, started: float) -> int:
        return round((self.clock.monotonic() - started) * 1000)

    async def _stream(self, client: httpx.AsyncClient, url: str, auth: Mapping[str, str],
                      check: Callable[[], None], timeout: float) -> tuple[bytes, str]:
        original_origin = self._allow(url)
        for hop in range(_MAX_REDIRECTS + 1):
            origin = self._allow(url)
            if origin != original_origin and auth:
                query_items = parse_qsl(urlsplit(url).query, keep_blank_values=True)
                if any(key in auth or value in auth.values() for key, value in query_items):
                    raise DownloadError("SOURCE_NOT_ALLOWED")
            check()
            async with client.stream("GET", url, timeout=timeout) as response:
                if response.status_code in _REDIRECTS:
                    location = response.headers.get("Location")
                    if not location or hop == _MAX_REDIRECTS:
                        raise DownloadError("SOURCE_BAD_REDIRECT")
                    url = urljoin(url, location)
                    continue
                if response.status_code != 200:
                    raise DownloadError("SOURCE_HTTP_ERROR", retryable=response.status_code in _BACKUP_STATUS,
                                        http_status=response.status_code)
                return await self._body(response, check), url
        raise DownloadError("SOURCE_BAD_REDIRECT")

    @staticmethod
    async def _body(response: httpx.Response, check: Callable[[], None]) -> bytes:
        if response.headers.get("Content-Encoding", "identity").strip().lower() != "identity":
            raise DownloadError("SOURCE_UNSUPPORTED_ENCODING")
        header = response.headers.get("Content-Length")
        if header is not None and (not header.isascii() or not header.isdecimal() or len(header) > 15):
            raise DownloadError("SOURCE_LENGTH_MISMATCH")
        declared = int(header) if header is not None else None
        if declared is not None and declared > MAX_PDF_BYTES:
            raise DownloadError("SOURCE_TOO_LARGE")
        result = bytearray()
        async for chunk in response.aiter_raw():
            check()
            if len(result) + len(chunk) > MAX_PDF_BYTES:
                raise DownloadError("SOURCE_TOO_LARGE")
            result.extend(chunk)
        if declared is not None and declared != len(result):
            raise DownloadError("SOURCE_LENGTH_MISMATCH")
        if not re.match(br"%PDF-[0-9]\.[0-9](?:\r|\n|\s)", result):
            raise DownloadError("SOURCE_INVALID_PDF")
        return bytes(result)


class DownloadStage:
    def __init__(self, downloader: Downloader, artifacts: FileArtifacts, checkpoints: Checkpoints,
                 source_link: Callable[[str], str | None], log=None):
        self.downloader = downloader
        self.artifacts = artifacts
        self.checkpoints = checkpoints
        self.source_link = source_link
        self.log = log

    async def run(self, job: JobControl) -> Downloaded:
        claim = job.claim
        key = (claim.generation_id, 0, "download", "source")
        job.check()
        source = self.artifacts.read(claim.input_ref)["source"]
        try:
            previous = self.checkpoints.load(*key)
        except KeyError:
            previous = None
        live_link = self.source_link(claim.generation_id)
        plan = self.downloader.describe_targets(
            source["locator"], live_link=live_link, requires_live_link=source["volatile"]
        )
        if self.log is not None:
            self.log.download(claim.generation_id, {
                "locator": source["locator"],
                "volatile": source["volatile"],
                **plan,
            })
        try:
            result = await self.downloader.fetch(
                source["locator"], live_link=live_link,
                requires_live_link=source["volatile"], expected_digest=previous["digest"] if previous else None,
                check=job.check, remaining=job.budget.remaining,
            )
        except DownloadError as exc:
            if self.log is not None:
                self.log.download(claim.generation_id, {
                    "locator": source["locator"],
                    "volatile": source["volatile"],
                    **plan,
                    "outcome": exc.code,
                    "httpStatus": exc.http_status,
                    "attempts": [asdict(attempt) for attempt in exc.attempts],
                })
            raise
        job.check()
        if previous is None:
            self.checkpoints.save(*key, "source", asdict(result.meta), processing_round=claim.round_number)
        return result
