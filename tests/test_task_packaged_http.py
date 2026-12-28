"""Run the current CP contract over loopback from source and an isolated source archive."""
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]

RUN = """
import json
from pathlib import Path
import socket
import sys
import threading

import httpx
import uvicorn

from cp_samples import sample
from http_fixture import Site, wait_for
from test_internal import KEY, ISSUER, AUDIENCE, bearer, credential

site = Site(Path(sys.argv[1]) / "site")
site.publish_rules()
site.statuses = [503, 204]
site.env.update(CHECKLIST_INTERNAL_ISSUER=ISSUER, CHECKLIST_INTERNAL_AUDIENCE=AUDIENCE,
                CHECKLIST_INTERNAL_KEY_FILE="internal.key")
(site.settings.credentials_dir / "internal.key").write_text(KEY)
auth = bearer(credential("tasks:summary tasks:detail config:read config:write"))


def run_server(action):
    server = uvicorn.Server(uvicorn.Config(site.app(), log_level="warning", access_log=False))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
        worker.start()
        try:
            wait_for(lambda: server.started)
            base = f"http://127.0.0.1:{sock.getsockname()[1]}"
            with httpx.Client(base_url=base, trust_env=False) as client:
                wait_for(lambda: client.get("/ready").status_code == 200)
                action(client)
        finally:
            server.should_exit = True
            worker.join(10)
            assert not worker.is_alive()


def post(client, business, task, **fields):
    body = sample(bsnEvtId=business, taskId=task, **fields)
    response = client.post("/api/v1/tasks", json=body)
    assert response.status_code == 200, response.text
    assert response.json() == dict(bsnEvtId=business, taskId=task, userNo="U-1", autoReply="task created")


def before_restart(client):
    assert client.post("/api/v1/tasks/query", json={}).status_code == 404
    assert client.get("/internal/v1/rules/versions").status_code == 404
    post(client, "history", "1")
    wait_for(lambda: site.downloads == 1)
    assert not site.callbacks
    site.wait_images.set()
    wait_for(lambda: len(site.callbacks) == 2, seconds=12)
    history = site.callbacks[0]
    assert history["taskStCd"] == 1, history
    assert history == site.callbacks[1]
    rows = json.loads(history["paramsJson"])
    assert rows and any("放款资料" in row["materialName"] for row in rows), rows
    assert "sourceDocumentHash" not in history
    assert client.get("/internal/v1/logs").status_code == 401
    assert "Do not exceed" in client.get("/internal/v1/logs/1/steps/04", headers=auth).text
    result = client.patch("/internal/v1/config", headers=auth,
                          json={"version": 0, "reason": "test", "changes": {"model_concurrency": 3}})
    assert result.status_code == 200, result.text
    missing = sample(bsnEvtId="history", taskId="1", ctrTamt=5)
    assert client.post("/api/v1/tasks", json=missing).status_code == 422
    site.wait_images.clear()
    post(client, "replace", "replace-old")
    wait_for(lambda: site.downloads == 2)
    post(client, "replace", "replace-new")
    wait_for(lambda: site.downloads == 3)
    site.wait_images.set()
    wait_for(lambda: any(body["taskId"] == "replace-new" for body in site.callbacks))
    assert all(body["taskId"] != "replace-old" for body in site.callbacks)
    site.wait_images.clear()
    post(client, "unfinished", "unfinished")
    wait_for(lambda: site.downloads == 4)


def after_restart(client):
    assert client.get("/internal/v1/config", headers=auth).json()["values"]["model_concurrency"] == 3
    site.wait_images.set()
    result = wait_for(lambda: next((body for body in site.callbacks if body["taskId"] == "unfinished"), None))
    assert result["taskStCd"] == 1, result
    assert sum(body["taskId"] == "1" for body in site.callbacks) == 2
    assert sum(body["taskId"] in {"replace-old", "replace-new"} for body in site.callbacks) == 1
    assert client.get("/health").json()["service"] == "material-checklist-gateway"


run_server(before_restart)
run_server(after_restart)
"""


class PackagedHTTPTests(unittest.TestCase):
    def test_packaged_create_query_restart_over_http(self):
        for packaged in (True, False):
            with self.subTest(packaged=packaged), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                app_dir = ROOT / "src"
                if packaged:
                    source_tar = root / "source.tar"
                    subprocess.run([sys.executable, "-B", str(ROOT / "package.py"), "--output", str(source_tar)],
                                   check=True, capture_output=True, timeout=30)
                    app_dir = root / "installed"
                    with tarfile.open(source_tar) as archive:
                        archive.extractall(app_dir, filter="data")
                env = {**os.environ, "PYTHONPATH": os.pathsep.join(map(str, (app_dir, ROOT / "tests/standalone")))}
                result = subprocess.run([sys.executable, "-B", "-c", RUN, str(root)],
                                        cwd=root, env=env, capture_output=True, timeout=65)
                self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
