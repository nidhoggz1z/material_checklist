
import asyncio
from collections import Counter
import json
import threading
import time

import httpx

from checklist.catalog.publish import MARKER, manifest_for
from checklist.models.profiles import NODES
from checklist.settings import Settings

if __package__:
    from .docx_samples import HEADERS, document
    from .test_pages import synthetic_pdf
    from .xlsx_samples import workbook
else:
    from docx_samples import HEADERS, document
    from test_pages import synthetic_pdf
    from xlsx_samples import workbook


HEADERS_CP = {key: "offline" for key in (
    "c-version", "g-svc-cd", "g-cnsm-side-sys-ind", "g-chnl-id", "g-chnl-trans-cd",
)}


def wait_for(check, seconds=8):
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        if value := check():
            return value
        time.sleep(.015)
    raise AssertionError("Timed out waiting for standalone service")


class Site:
    def __init__(self, root):
        self.settings = Settings.from_env({}, root=root)
        self.env = {
            "CHECKLIST_IMAGE_URL": "https://image.invalid",
            "CHECKLIST_MODEL_URL": "https://model.invalid",
            "CHECKLIST_MODEL_NAME": "offline",
            "CHECKLIST_MODEL_KEY_FILE": "model.key",
            "CHECKLIST_CP_URL": "https://cp.invalid",
            "CHECKLIST_CP_HEADERS": json.dumps(HEADERS_CP),
        }
        self.settings.credentials_dir.mkdir(parents=True)
        (self.settings.credentials_dir / "model.key").write_text("offline-model-key", encoding="utf-8")
        self.downloads = self.models = self.model_peak = 0
        self.nodes = Counter()
        self.wait_images = threading.Event()
        self.callbacks = []
        self.statuses = []
        self.retry_payload = None
        self.attachment = synthetic_pdf("text")
        self.transports = {
            "image": httpx.MockTransport(self.image),
            "model": httpx.MockTransport(self.model),
            "cp": httpx.MockTransport(self.callback),
        }

    def publish_rules(self):
        root = self.settings.rules_dir
        root.mkdir(exist_ok=True)
        for suffix, grc in (("", False), ("GRC", True)):
            def row(*cells):
                return (*cells, "借款人") if grc else cells

            source = [
                (*HEADERS, "适用对象类型") if grc else HEADERS,
                ("1", ("签约", 5 if grc else 4)),
                row("1.1", f"签约资料{suffix}", "必须", "由批复判断", "条款"),
                ("2", ("放款", 5 if grc else 4)),
                row("2.1", f"放款资料{suffix}", "必须", "由批复判断", "条款"),
            ]
            (root / f"示例产品{suffix}材料清单.docx").write_bytes(document(source))
        (root / "话术库对应材料.xlsx").write_bytes(workbook())
        (root / MARKER).write_text(json.dumps(manifest_for(root)), encoding="utf-8")

    async def image(self, request):
        assert "authorization" not in request.headers
        self.downloads += 1
        while not self.wait_images.is_set():
            await asyncio.sleep(.01)
        return httpx.Response(200, stream=httpx.ByteStream(self.attachment))

    async def model(self, request):
        assert request.headers["authorization"] == "Bearer offline-model-key"
        body = json.loads(request.content)
        assert body["thinking"] == {"type": "disabled"}
        node = request.url.path.rsplit("/", 1)[1]
        assert node in NODES
        self.nodes[node] += 1
        self.models += 1
        self.model_peak = max(self.models, self.model_peak)
        try:
            await asyncio.sleep(.05)
            data = json.loads(body["messages"][1]["content"])
            if node == "product_match":
                answer = {"status": "MATCH", "key": data["candidates"][0]["key"]}
            elif node in {"word_decide", "grc_decide"}:
                answer = [dict(key=item["key"], action="KEEP", reason="适用", refs=[item["key"][2]])
                          for item in data["items"]]
            else:
                answer = []
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}]})
        finally:
            self.models -= 1

    async def callback(self, request):
        assert "authorization" not in request.headers
        self.callbacks.append(json.loads(request.content))
        body = self.callbacks[-1]
        if self.statuses and body["taskStCd"] == 1 and self.retry_payload is None:
            self.retry_payload = body
        status = self.statuses.pop(0) if self.statuses and body == self.retry_payload else 204
        return httpx.Response(status, json={"error": "ignored"})

    def app(self, *, use_local_ocr=False):
        if __package__:
            from .engine_samples import feature
        else:
            from engine_samples import feature

        env = {**self.env, **{f"CHECKLIST_MODEL_{node.upper()}_URL":
                            f"https://model.invalid/{node}" for node in NODES}}
        from hashlib import sha256
        from checklist.sources.ocr import MockOcrProvider
        ocr = None if use_local_ocr else MockOcrProvider(sha256(self.attachment).hexdigest(), 1,
                                                        {1: "Do not exceed 100.50\nReference"})
        return feature("app").create_app(self.settings, env=env, transports=self.transports,
                                         **({} if use_local_ocr else {"ocr_provider": ocr}),
                                         poll_seconds=.025, rules_refresh_seconds=.1, shutdown_seconds=.15)
