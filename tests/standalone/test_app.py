
import json
import os
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient

if __package__:
    from .cp_samples import sample
    from .fakes import OfflineTestCase
    from .http_fixture import Site, wait_for
else:
    from cp_samples import sample
    from fakes import OfflineTestCase
    from http_fixture import Site, wait_for


class AppTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.site = Site(self.root)

    def test_public_contract_readiness_and_live_rule_publication(self):
        with TestClient(self.site.app()) as client:
            health = client.get("/health")
            self.assertEqual(health.status_code, 200)
            self.assertEqual(health.json()["service"], "material-checklist-gateway")
            self.assertEqual(health.json()["status"], "healthy")
            self.assertEqual(health.json()["concurrency"], {"tasks": 5, "models": 12})
            self.assertIn("tasks", health.json())
            self.assertEqual(client.get("/ready").status_code, 503)
            self.assertEqual(client.post("/api/v1/tasks", json=sample()).status_code, 503)
            self.site.publish_rules()
            wait_for(lambda: client.get("/ready").status_code == 200)
            api = client.get("/openapi.json").json()
            self.assertEqual(set(api["paths"]), {"/health", "/api/v1/tasks"})
            snapshot = Path(__file__).resolve().parent / "schemas/openapi.json"
            self.assertEqual(api, json.loads(snapshot.read_text(encoding="utf-8")))
            for path in ("/retrieve", "/projects", "/classes", "/internal/v1/rules/versions"):
                self.assertEqual(client.get(path).status_code, 404)

    def test_missing_offline_ocr_keeps_service_unready(self):
        self.site.publish_rules()
        with TestClient(self.site.app(use_local_ocr=True)) as client:
            self.assertEqual(client.get("/health").status_code, 200)
            self.assertEqual(client.get("/ready").status_code, 503)
            self.assertEqual(client.post("/api/v1/tasks", json=sample()).status_code, 503)
        self.assertEqual((self.site.downloads, len(self.site.callbacks), self.site.model_peak), (0, 0, 0))

    def test_missing_configuration_never_contacts_external_services(self):
        self.site.publish_rules()
        self.site.env.pop("CHECKLIST_CP_URL")
        with TestClient(self.site.app()) as client:
            self.assertEqual(client.get("/ready").status_code, 503)
            for body in (sample(), {"taskId": "incomplete"}):
                self.assertEqual(client.post("/api/v1/tasks", json=body).status_code, 503)
        self.assertEqual((self.site.downloads, len(self.site.callbacks), self.site.model_peak), (0, 0, 0))

    def test_http_admission_concurrency_four_flows_and_immutable_retry(self):
        self.site.publish_rules()
        self.site.statuses = [503, 200]
        examples = (
            sample(prcsStage="签约", contractInfo={"cstNm": "甲公司"}),
            sample(payoutInfoList=[{"expdtrTamt": "1", "fndsPymdNm": "自主支付"}]),
            sample(payoutPreAcceptInfo={"dsbrAmt": "1"}),
            sample(prcsStage="签约、放款", contractInfo={"cstNm": "甲公司"}, payoutInfoList=[]),
            sample(prcsStage="签约", cstNm="甲公司"),
            sample(prcsStage="签约", aspdNm="产品别名", cstNm="甲公司"),
        )
        with TestClient(self.site.app()) as client:
            try:
                for i, body in enumerate(examples):
                    body.update(bsnEvtId=f"B-{i}", taskId=f"T-{i}")
                    response = client.post("/api/v1/tasks", json={"businessData": body} if i % 2 else body)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json(), dict(bsnEvtId=f"B-{i}", taskId=f"T-{i}",
                                                           userNo="U-1", autoReply="task created"))
                wait_for(lambda: self.site.downloads == 5)
                self.assertEqual(client.get("/health").json()["tasks"], {"PENDING": 1, "PROCESSING": 5})
                self.assertFalse(self.site.callbacks)
            finally:
                self.site.wait_images.set()
            for raw, media, status in (("bad", "text/plain", 400), ("{", "application/json", 400)):
                self.assertEqual(client.post("/api/v1/tasks", content=raw,
                                             headers={"content-type": media}).status_code, status)
            self.assertEqual(client.post("/api/v1/tasks", json=sample(ctrTamt=5)).status_code, 422)
            missing = sample(taskId="missing")
            del missing["aspdNm"]
            self.assertIn("aspdNm", client.post("/api/v1/tasks", json=missing).json()["autoReply"])
            try:
                wait_for(lambda: len(self.site.callbacks) >= 8, seconds=12)
            except AssertionError:
                self.fail(f"Callbacks {self.site.callbacks}, models {self.site.nodes}, "
                          f"tasks {client.get('/health').json()['tasks']}")
            self.assertGreater(self.site.model_peak, 4)
            self.assertLessEqual(self.site.model_peak, 12)
            self.assertEqual(set(self.site.nodes), {"product_match", "approval_facts", "approval_directives",
                                                   "word_decide", "grc_decide", "phrase_match"})
            retried = self.site.retry_payload
            self.assertEqual(self.site.callbacks.count(retried), 2)
            self.assertEqual(retried["taskStCd"], 1)
            combined = next(body for body in self.site.callbacks if body["taskId"] == "T-3")
            names = [row["materialName"] for row in json.loads(combined["paramsJson"])]
            self.assertIn("签约资料", names[0])
            self.assertIn("放款资料", names[-1])
            for body in self.site.callbacks:
                self.assertEqual(body["taskStCd"], 2 if body["taskId"] == "missing" else 1,
                                 self.site.callbacks)
                self.assertIsInstance(json.loads(body["paramsJson"]), list)

    def test_uvicorn_http_accepts_before_the_image_transport_finishes(self):
        proc = subprocess.run(
            [sys.executable, "-B", "-c", '''
from pathlib import Path
import socket
import sys
from threading import Thread
import httpx
import uvicorn

from cp_samples import sample
from http_fixture import Site, wait_for

site = Site(Path(sys.argv[1]))
site.publish_rules()
server = uvicorn.Server(uvicorn.Config(site.app(), log_level="warning", access_log=False))
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    worker = Thread(target=server.run, kwargs={"sockets": [listener]})
    worker.start()
    try:
        wait_for(lambda: server.started)
        base = f"http://127.0.0.1:{listener.getsockname()[1]}"
        with httpx.Client(base_url=base, trust_env=False) as client:
            response = client.post("/api/v1/tasks", json=sample(cstNm="示例客户"))
            assert response.status_code == 200, response.text
            assert response.json()["autoReply"] == "task created"
            wait_for(lambda: site.downloads == 1)
            assert not site.callbacks
            site.wait_images.set()
            delivered = wait_for(lambda: site.callbacks)
            assert delivered[0]["taskStCd"] == 1, delivered
    finally:
        server.should_exit = True
        worker.join(8)
        assert not worker.is_alive()
''', str(self.root / "server")],
            cwd=Path(__file__).parent, env=os.environ.copy(), capture_output=True,
            text=True, encoding="utf-8", timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_exclusive_process_and_shutdown_restores_unfinished_work(self):
        self.site.publish_rules()
        app = self.site.app()
        with TestClient(app) as client:
            self.assertEqual(client.post("/api/v1/tasks", json=sample()).status_code, 200)
            wait_for(lambda: self.site.downloads == 1)
            database_path = self.site.settings.data_dir / "state" / "checklist.sqlite3"
            proc = subprocess.run(
                [sys.executable, "-B", "-c",
                 "import sys; from pathlib import Path; from checklist.jobs.db import Database; "
                 "with_owner = Database(Path(sys.argv[1])).open(); with_owner.__enter__()",
                 str(database_path)],
                env=os.environ.copy(), capture_output=True, text=True, timeout=10,
            )
            self.assertIn("StorageOwned", proc.stderr)
        self.assertFalse(app.state.runtime.accepting)
        self.assertFalse(self.site.callbacks)
        self.site.wait_images.set()
        with TestClient(self.site.app()):
            wait_for(lambda: bool(self.site.callbacks))
            self.assertEqual(self.site.callbacks[0]["taskId"], "T-1")
