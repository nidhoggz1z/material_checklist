import base64
import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import httpx

from checklist.settings import Settings
from checklist.sources.ocr import PaddleOcrProvider
from checklist.sources.pages import PageReadError, PageReader
from checklist.sources.mineru import create_ocr
from .test_pages import synthetic_pdf


ENV = dict(CHECKLIST_OCR_BACKEND="mineru", CHECKLIST_MINERU_URL="mineru.test:8088/Others/mineru-vlm-inference/")


def response(text="审批决议", finish="stop"):
    return httpx.Response(200, json={"choices": [{"finish_reason": finish, "message": {"content": text}}]})


class MineruTests(unittest.TestCase):
    def provider(self, handler, **values):
        env = dict(ENV, **values)
        return create_ocr(Settings.from_env(env), env, transport=httpx.MockTransport(handler))

    def test_combined_ini(self):
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from tools.mineru_config import mineru_env

        with TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            path = Path(tmp) / "配置.ini"
            path.write_text("[模型]\nAPI_KEY = chat-only\n[MineruModel]\n"
                            "openai_api_base = mineru.test:8088/ocr/\n"
                            "openai_api_name = custom\nopenai_api_key = image%#1\n"
                            "http_timeout = 15\nmax_concurrency = 2\n", encoding="utf-8-sig")
            env = mineru_env(path)
            site = Settings.from_env(env)
            self.assertEqual((site.ocr_backend, site.mineru_url, site.mineru_model,
                              site.mineru_timeout, site.mineru_max_concurrency),
                             ("mineru", "mineru.test:8088/ocr/", "custom", 15, 2))
            self.assertEqual(env["CHECKLIST_MINERU_API_KEY"], "image%#1")
            os.environ["CHECKLIST_MINERU_API_KEY"] = "override"
            self.assertEqual(mineru_env(path)["CHECKLIST_MINERU_API_KEY"], "override")

    def test_ini_missing_or_empty_mineru_credentials(self):
        import configparser
        import os
        from tools.mineru_config import mineru_env

        cfg = configparser.ConfigParser(interpolation=None)
        cfg.read_dict({"模型": {"API_KEY": "chat-only"}})
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "MineruModel"):
                mineru_env(cfg)
            cfg.read_dict({"MineruModel": {"openai_api_base": "mineru.test/ocr/"}})
            env = mineru_env(cfg)
            self.assertNotIn("CHECKLIST_MINERU_API_KEY", env)
            site = Settings.from_env(env)
            self.assertEqual((site.mineru_model, site.mineru_timeout, site.mineru_max_concurrency),
                             ("model", 30, 4))

    def test_local_default_and_invalid_config(self):
        self.assertIsInstance(create_ocr(Settings.from_env({}), {}), PaddleOcrProvider)
        for values in (dict(CHECKLIST_OCR_BACKEND="mistyped"), dict(CHECKLIST_MINERU_URL=""),
                       dict(CHECKLIST_MINERU_URL="http://key@foo.invalid/"),
                       dict(CHECKLIST_MINERU_MAX_CONCURRENCY="0"), dict(CHECKLIST_MINERU_TIMEOUT="-1")):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.provider(None, **values)

    def test_endpoint_normalization(self):
        cases = (
            ("mineru.test:8088/Others/mineru-vlm-inference/",
             "http://mineru.test:8088/Others/mineru-vlm-inference/v1/chat/completions"),
            ("mineru.test:8088/Others/mineru-vlm-inference",
             "http://mineru.test:8088/Others/mineru-vlm-inference/v1/chat/completions"),
            ("https://mineru.test:8088/Others/mineru-vlm-inference/v1/",
             "https://mineru.test:8088/Others/mineru-vlm-inference/v1/chat/completions"),
            ("http://mineru.test:8088/Others/mineru-vlm-inference/v1/chat/completions",
             "http://mineru.test:8088/Others/mineru-vlm-inference/v1/chat/completions"),
            ("http://mineru.test:8088",
             "http://mineru.test:8088/v1/chat/completions"),
        )
        for raw_url, expected in cases:
            with self.subTest(raw_url=raw_url):
                self.assertEqual(self.provider(None, CHECKLIST_MINERU_URL=raw_url).endpoint, expected)

    def test_request_and_response(self):
        def handle(req):
            self.assertEqual(str(req.url), "http://" + ENV["CHECKLIST_MINERU_URL"] + "v1/chat/completions")
            self.assertEqual(req.method, "POST")
            self.assertEqual(req.headers["authorization"], "Bearer example")
            self.assertEqual(req.extensions["timeout"]["read"], 30)
            data = json.loads(req.content)
            image = data["messages"][0]["content"][0]["image_url"]["url"]
            self.assertTrue(image.startswith("data:image/png;base64,"))
            self.assertTrue(base64.b64decode(image.split(",")[1]).startswith(b"\x89PNG"))
            self.assertEqual(data, dict(model="model", temperature=0, max_completion_tokens=2048,
                                         stream=False, messages=[dict(role="user", content=[
                                             dict(type="image_url", image_url=dict(url=image)),
                                             dict(type="text", text="\nText Recognition:")])]))
            return response([dict(type="text", text="  审批决议\n|设备机型|数量|\n|---|---|\n|ABC12|3|\n")])
        with patch.object(PaddleOcrProvider, "prepare", side_effect=AssertionError):
            provider = self.provider(handle, CHECKLIST_MINERU_API_KEY="example")
            provider.prepare()
            page, = PageReader(provider).read(synthetic_pdf("scan"))
        self.assertEqual((page.page_no, page.method), (1, "MINERU"))
        self.assertEqual(page.text, "  审批决议\n|设备机型|数量|\n|---|---|\n|ABC12|3|\n")
        self.assertFalse(page.tables)
        from checklist.domain.equipment import schedule
        self.assertEqual(list(schedule([page])), ["ABC12"])

    def test_reject_partial_pages_and_responses(self):
        for value in (response(""), response("部分", "length"), httpx.Response(401, text="private"),
                      httpx.Response(302, headers={"Location":"https://other.invalid/"}),
                      httpx.Response(200, text="oops"), httpx.Response(200, json={"choices":[]})):
            with self.subTest(status=value.status_code), self.assertRaises(PageReadError):
                PageReader(self.provider(lambda request: value)).read(synthetic_pdf("text"))
        def fail(req):
            raise httpx.ReadTimeout("private")
        with self.assertRaisesRegex(PageReadError, "MINERU_TIMEOUT") as caught:
            PageReader(self.provider(fail)).read(synthetic_pdf("text"))
        self.assertEqual(caught.exception.pages, (1,))

    def test_page_order_and_shared_limit(self):
        lock = threading.Lock()
        active = peak = 0
        def serve(req):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(.06)
            with lock:
                active -= 1
            return response("正文")
        reader = PageReader(self.provider(serve, CHECKLIST_MINERU_MAX_CONCURRENCY="2"))
        pdf = synthetic_pdf("scan", "text", "scan")
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(reader.read, [pdf, pdf]))
        self.assertEqual(peak, 2)
        for pages in results:
            self.assertEqual([p.page_no for p in pages], [1, 2, 3])

    def test_service_uses_separate_credentials_without_local_weights(self):
        from dataclasses import replace
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from fastapi.testclient import TestClient
        from .cp_samples import sample
        from .http_fixture import Site, wait_for

        with TemporaryDirectory() as temp:
            site = Site(Path(temp))
            site.settings = replace(site.settings, ocr_backend="mineru", mineru_url=ENV["CHECKLIST_MINERU_URL"])
            site.env["CHECKLIST_MINERU_KEY_FILE"] = "ocr.key"
            (site.settings.credentials_dir / "ocr.key").write_text("image-only", encoding="utf8")
            calls = []
            def handle(req):
                calls.append(req.headers.get("authorization"))
                return response()
            site.transports["mineru"] = httpx.MockTransport(handle)
            site.publish_rules()
            site.wait_images.set()
            with TestClient(site.app(use_local_ocr=True)) as client:
                self.assertEqual(client.get("/ready").status_code, 200)
                self.assertTrue(client.post("/api/v1/tasks", json=sample()).is_success)
                wait_for(lambda: site.callbacks)
                self.assertEqual(site.callbacks[0]["taskStCd"], 1)
            self.assertEqual(calls, ["Bearer image-only"])
            self.assertFalse(site.settings.ocr_model_dir.exists())
