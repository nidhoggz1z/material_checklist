"""Page OCR through a dedicated OpenAI-compatible MinerU endpoint."""
import base64
import os
from threading import BoundedSemaphore

import httpx

from checklist.runtime_config import credential, url
from .ocr import PageText, PaddleOcrProvider, no_check, readable_text
from .pages import PageReadError


def create_ocr(settings, env=None, *, transport=None):
    if settings.ocr_backend == "local":
        return PaddleOcrProvider(settings)
    env = os.environ if env is None else env
    key = env.get("CHECKLIST_MINERU_API_KEY", "").strip()
    filename = env.get("CHECKLIST_MINERU_KEY_FILE")
    if filename:
        key = credential(settings.credentials_dir, filename)
    if key and (not key.isascii() or not key.isprintable() or any(c.isspace() for c in key)):
        raise ValueError("Invalid MinerU credential")
    return MineruOcrProvider(settings, key, transport)


def _text(response):
    choice = response.json()["choices"][0]
    if choice.get("finish_reason") not in (None, "stop"):
        raise ValueError("Incomplete recognition")
    content = choice["message"]["content"]
    if isinstance(content, list):
        content = "\n".join(block["text"] for block in content if block.get("type") == "text")
    if not isinstance(content, str) or not readable_text(content):
        raise ValueError("Invalid recognition")
    return content


def _mineru_endpoint(value: str) -> str:
    endpoint = url(value if "://" in value else "http://" + value)
    path = httpx.URL(endpoint).path.rstrip("/")
    if path.endswith("/chat/completions"):
        return endpoint
    if path.endswith("/v1"):
        return endpoint.rstrip("/") + "/chat/completions"
    return endpoint.rstrip("/") + "/v1/chat/completions"


class MineruOcrProvider:
    def __init__(self, settings, key, transport):
        self.endpoint = _mineru_endpoint(settings.mineru_url)
        self.model = settings.mineru_model
        self.timeout = settings.mineru_timeout
        self.page_workers = settings.mineru_max_concurrency
        self._slots = BoundedSemaphore(self.page_workers)
        self._headers = {"Authorization": "Bearer " + key} if key else {}
        self._transport = transport

    def prepare(self):
        # Do not send a probe image or load Paddle models at startup.
        pass

    def validate_source(self, digest, page_count):
        pass

    def recognize(self, page_no, image_bytes, *, check=no_check):
        while not self._slots.acquire(timeout=.05):
            check()
        try:
            check()
            image = "data:image/png;base64," + base64.b64encode(image_bytes).decode("ascii")
            body = dict(
                model=self.model, temperature=0, max_completion_tokens=2048, stream=False,
                messages=[dict(role="user", content=[
                    dict(type="image_url", image_url={"url": image}),
                    dict(type="text", text="\nText Recognition:"),
                ])],
            )
            try:
                with httpx.Client(timeout=self.timeout, trust_env=False, follow_redirects=False,
                                  transport=self._transport) as client:
                    response = client.post(self.endpoint, headers=self._headers, json=body)
                if not response.is_success:
                    raise PageReadError(f"MINERU_HTTP_{response.status_code}", (page_no,))
                text = _text(response)
            except httpx.TimeoutException:
                raise PageReadError("MINERU_TIMEOUT", (page_no,)) from None
            except httpx.HTTPError:
                raise PageReadError("MINERU_UNAVAILABLE", (page_no,)) from None
            except (ValueError, TypeError, KeyError, IndexError, AttributeError):
                raise PageReadError("MINERU_INVALID_RESPONSE", (page_no,)) from None
            check()
            return PageText.build(page_no, text, method="MINERU", quality="UNSCORED")
        finally:
            self._slots.release()
