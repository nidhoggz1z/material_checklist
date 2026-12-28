import json
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient
import httpx

from checklist.app import create_app
from checklist.runtime_config import network_configuration
from checklist.settings import Settings, service_environment
from checklist.ports import SystemClock
from .cp_samples import sample
from .http_fixture import Site, wait_for


class SimpleMineruTests(unittest.TestCase):
    def test_single_file_task_to_callback(self):
        template = Path(__file__).parents[2] / "deploy/config.mineru.env.example"
        raw = template.read_text("utf8")
        cfg = dict(s.split("=", 1) for s in raw.splitlines() if s and not s.startswith("#"))
        self.assertEqual(len(cfg), 12)
        self.assertEqual(cfg["CHECKLIST_MINERU_API_KEY"], "")
        cfg.update(CHECKLIST_MODEL_URL="https://text.invalid/v1/", CHECKLIST_MODEL_NAME="uat",
                   CHECKLIST_MODEL_API_KEY="sample+#%=key", CHECKLIST_IMAGE_AU="x+&=#",
                   CHECKLIST_IMAGE_URL="https://image.invalid/archive/",
                   CHECKLIST_MINERU_URL="ocr.invalid:8088/Others/mineru-vlm-inference/",
                   CHECKLIST_CP_URL="https://cp.invalid/callback", CHECKLIST_TASK_CONCURRENCY="3")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "checklist.env"
            path.write_text("# test\n" + "\n".join(f"{k}={v}" for k, v in cfg.items()), "utf8")
            env = dict(CHECKLIST_CONFIG_FILE=str(path), CHECKLIST_ROOT=str(root),
                       CHECKLIST_ENV="production")
            site = Site(root)
            site.publish_rules()
            (root / "production").mkdir()
            site.settings.rules_dir.rename(root / "production/rules")
            site.wait_images.set()
            seen = []

            async def image(req):
                self.assertEqual(req.url.params["au"], cfg["CHECKLIST_IMAGE_AU"])
                self.assertTrue(req.url.path.startswith("/archive/"))
                return await site.image(req)

            def ocr(req):
                self.assertNotIn("authorization", req.headers)
                self.assertEqual(str(req.url), "http://" + cfg["CHECKLIST_MINERU_URL"] + "v1/chat/completions")
                self.assertEqual(json.loads(req.content)["model"], "model")
                seen.append("ocr")
                return httpx.Response(200, json={"choices": [{"message": {"content": "审批决议"}}]})

            async def model(req):
                self.assertEqual(str(req.url), "https://text.invalid/v1/chat/completions")
                self.assertEqual(req.headers["authorization"], "Bearer " + cfg["CHECKLIST_MODEL_API_KEY"])
                body = json.loads(req.content)
                self.assertNotIn("thinking", body)
                self.assertEqual(body["model"], "uat")
                data = json.loads(body["messages"][1]["content"])
                items = data.get("items", [])
                answer = [dict(key=i["key"], action="KEEP", reason="适用", refs=[i["key"][2]])
                          for i in items if isinstance(i, dict) and "key" in i]
                seen.append("text")
                return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                                      "message": {"content": json.dumps(answer)}}]})

            async def callback(req):
                self.assertEqual(str(req.url), cfg["CHECKLIST_CP_URL"])
                for k, v in {"c-version":"4.0", "g-svc-cd":"152517942", "g-cnsm-side-sys-ind":"HAW",
                             "g-chnl-id":"HAW", "g-chnl-trans-cd":"01"}.items():
                    self.assertEqual(req.headers[k], v)
                return await site.callback(req)

            transports = {name: httpx.MockTransport(handler) for name, handler in
                          dict(image=image, mineru=ocr, model=model, cp=callback).items()}
            app = create_app(env=env, transports=transports, poll_seconds=.025)
            with TestClient(app) as client:
                self.assertEqual(client.get("/ready").status_code, 200)
                self.assertEqual(app.state.runtime.settings.task_concurrency, 3)
                result = client.post("/api/v1/tasks", json=sample())
                self.assertEqual(result.json()["autoReply"], "task created")
                wait_for(lambda: site.callbacks)
                self.assertEqual(site.callbacks[0]["taskStCd"], 1)
                self.assertTrue(json.loads(site.callbacks[0]["paramsJson"]))
            self.assertEqual(seen.count("ocr"), 1)
            self.assertIn("text", seen)
            self.assertFalse((root / "production/credentials").exists())

    def test_full_endpoint_and_empty_au(self):
        env = dict(CHECKLIST_MODEL_URL="https://example.invalid/custom/chat/completions",
                   CHECKLIST_MODEL_NAME="test", CHECKLIST_MODEL_API_KEY="demo",
                   CHECKLIST_IMAGE_URL="https://image.invalid", CHECKLIST_IMAGE_AU="",
                   CHECKLIST_CP_URL="https://cp.invalid", CHECKLIST_ENV="production")
        site = Settings.from_env(env)
        net = network_configuration(site, env, SystemClock())
        self.assertEqual(net.profiles["approval_facts"].endpoint, env["CHECKLIST_MODEL_URL"])
        self.assertEqual(net.images.primary.auth_params, {})
        self.assertNotIn("demo", repr(net))
        with self.assertRaises(ValueError):
            network_configuration(site, dict(env, CHECKLIST_MODEL_API_KEY=""), SystemClock())

    def test_file_does_not_override_container_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "checklist.env"
            path.write_text("CHECKLIST_OCR_BACKEND=local\nCHECKLIST_IMAGE_AU=x#y=1\n", "utf8")
            env = service_environment(dict(CHECKLIST_CONFIG_FILE=str(path), CHECKLIST_OCR_BACKEND="mineru"))
            self.assertEqual(env["CHECKLIST_OCR_BACKEND"], "mineru")
            self.assertEqual(env["CHECKLIST_IMAGE_AU"], "x#y=1")
