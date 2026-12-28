
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from zipfile import ZipFile

from fastapi.testclient import TestClient
import jwt

from checklist.delivery.outbox import Outbox
from checklist.diagnostics.events import EventLog
from checklist.diagnostics.report import Diagnostics

if __package__:
    from .engine_samples import EngineCase, feature
    from .http_fixture import Site
else:
    from engine_samples import EngineCase, feature
    from http_fixture import Site


KEY = "fake-issuer-test-key-32-bytes-minimum"
ISSUER = "offline-issuer"
AUDIENCE = "checklist-tests"


def credential(scope="tasks:summary", **overrides):
    now = datetime.now(timezone.utc)
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": "offline-operator",
              "exp": now + timedelta(minutes=3), "scope": scope}
    return jwt.encode(dict(claims, **overrides), KEY, algorithm="HS256")


def bearer(token):
    return {"authorization": f"Bearer {token}"}


class InternalTests(EngineCase):
    def submit(self, **kwargs):
        super().submit(**({"bsnEvtId": "B-1", "taskId": "T-1"} | kwargs))

    def setUp(self):
        super().setUp()
        auth = feature("api.auth")
        router = feature("api.internal")
        self.box = Outbox(self.db, self.clock, self.settings)
        log = EventLog(self.root / "logs", self.root / "traces", self.clock, detailed=True)
        self.runtime = SimpleNamespace(db=self.db, clock=self.clock, box=self.box,
                                       diagnostics=Diagnostics(self.db, self.files, log),
                                       rules=self.rules, rule_error=None, rule_checked_at=self.clock.utc_ms())
        self.auth = auth.TokenVerifier(ISSUER, AUDIENCE, "HS256", KEY)
        self.api = router.create_internal_app(lambda: self.runtime, self.auth)
        self.client = self.enterContext(TestClient(self.api))
        self.generation = self.job.claim.generation_id
        self.prefix = f"/internal/v1/tasks/{self.generation}"

    def test_each_route_checks_signature_claims_and_scope_and_audits_denials(self):
        methods = [
            ("GET", "/internal/v1/tasks?taskId=T-1"),
            ("GET", self.prefix),
            ("GET", self.prefix + "/events"),
            ("GET", "/internal/v1/rules/versions"),
            ("POST", self.prefix + "/redeliver"),
            ("POST", self.prefix + "/diagnostics"),
        ]
        tokens = [
            (None, 401),
            (jwt.encode({"sub": "spoofed"}, "wrong-test-key", algorithm="HS256"), 401),
            (credential(exp=datetime.now(timezone.utc) - timedelta(seconds=1)), 401),
            (credential(aud="wrong-audience"), 401),
            (credential(iss="wrong-issuer"), 401),
            (credential(scope="other:read"), 403),
        ]
        for method, path in methods:
            for token, status in tokens:
                with self.subTest(method=method, path=path, status=status):
                    response = self.client.request(method, path, headers=bearer(token) if token else {},
                                                   json={} if method == "POST" else None)
                    self.assertEqual(response.status_code, status)
        self.assertEqual(len(self.rows("SELECT id FROM audit WHERE action='INTERNAL_DENY'")), 36)
        self.assertFalse(self.rows("SELECT id FROM audit WHERE principal='spoofed'"))
        schema = Path(__file__).resolve().parent / "schemas/internal.openapi.json"
        self.assertEqual(self.api.openapi(), json.loads(schema.read_text(encoding="utf-8")))

    def test_many_generations_summary_cursor_sensitive_detail_and_diagnostic(self):
        self.queue.fail(self.job.claim, "OCR_REQUIRED", "批复影像需要识别")
        self.submit()
        newer = self.claim().claim.generation_id
        self.submit(bsnEvtId="OTHER")
        hdr = bearer(credential())
        path = "/internal/v1/tasks?taskId=T-1&bsnEvtId=B-1&limit=1"
        first = self.client.get(path, headers=hdr).json()
        second = self.client.get(path + f"&cursor={first['nextCursor']}", headers=hdr).json()
        self.assertEqual(first["items"][0]["generationId"], newer)
        self.assertEqual(second["items"][0]["generationId"], self.generation)
        self.assertEqual(self.client.get(self.prefix, headers=hdr).status_code, 200)
        self.assertEqual(self.client.get(self.prefix + "?details=true", headers=hdr).status_code, 403)
        self.assertEqual(self.client.get(self.prefix + "/events?details=true", headers=hdr).status_code, 403)
        self.assertEqual(self.client.get(self.prefix + "/events?round=1", headers=hdr).status_code, 200)
        self.assertEqual(self.client.get("/internal/v1/rules/versions", headers=hdr).status_code, 200)
        self.assertEqual(self.client.post(self.prefix + "/diagnostics", headers=hdr,
                                          json={"purpose": "trace"}).status_code, 403)
        detail = bearer(credential("tasks:detail"))
        self.assertEqual(self.client.get(self.prefix + "?details=true", headers=detail).status_code, 200)
        self.assertEqual(self.client.get(self.prefix, headers=detail).status_code, 403)
        export = bearer(credential("tasks:export"))
        response = self.client.post(self.prefix + "/diagnostics", headers=export, json={"purpose": "trace"})
        self.assertEqual(response.status_code, 200)
        with ZipFile(BytesIO(response.content)) as zip_file:
            self.assertIn("manifest.json", zip_file.namelist())

    def test_manual_request_is_persisted_idempotent_and_latest_only(self):
        self.queue.fail(self.job.claim, "OCR_REQUIRED", "批复影像需要识别")
        hdr = bearer(credential("tasks:redeliver"))
        path = self.prefix + "/redeliver"
        first = self.client.post(path, headers=hdr, json={"reason": "核对后补发", "requestId": "repeat"})
        self.assertEqual(first.status_code, 202)
        same = self.client.post(path, headers=hdr, json={"reason": "核对后补发", "requestId": "repeat"})
        self.assertEqual(same.json(), first.json())
        busy = self.client.post(path, headers=hdr, json={"reason": "核对后补发", "requestId": "other"})
        self.assertEqual(busy.status_code, 409)
        self.assertEqual(self.rows("SELECT state FROM outbox"), [("MANUAL_READY",)])
        lease = self.box.claim()
        self.assertEqual(lease.send_no, first.json()["sendNo"])
        self.assertGreater(self.box.begin_send(lease), 0)
        self.box.finish(lease, 204)
        self.assertEqual(self.client.post(path, headers=hdr, json={"reason": "again", "requestId": "new"}).status_code, 409)
        self.submit()
        later = self.claim()
        self.queue.fail(later.claim, "OCR_REQUIRED", "缺少页内容")
        self.assertEqual(self.client.post(
            f"/internal/v1/tasks/{later.claim.generation_id}/redeliver", headers=hdr,
            json={"reason": "again", "requestId": "repeat"}).status_code, 409)
        self.assertEqual(self.client.post(path, headers=hdr, json={"reason": "old", "requestId": "old"}).status_code, 409)
        self.assertEqual(len(self.rows("SELECT id FROM audit WHERE action='REDELIVER'")), 1)

    def test_public_surfaces_hide_internal_and_no_verifier_disables_it(self):
        router = feature("api.internal")
        disabled = TestClient(router.create_internal_app(lambda: self.runtime, None))
        self.assertEqual(disabled.get("/internal/v1/rules/versions", headers=bearer(credential())).status_code, 404)
        self.assertTrue(self.rows("SELECT id FROM audit WHERE action='INTERNAL_DENY'"))
        site = Site(self.root / "site")
        site.env.update(CHECKLIST_INTERNAL_ISSUER=ISSUER, CHECKLIST_INTERNAL_AUDIENCE=AUDIENCE,
                        CHECKLIST_INTERNAL_ALGORITHM="HS256", CHECKLIST_INTERNAL_KEY_FILE="internal.key")
        (site.settings.credentials_dir / "internal.key").write_text(KEY, encoding="utf-8")
        app = site.app()
        with TestClient(app) as public:
            self.assertEqual(public.get("/internal/v1/rules/versions", headers=bearer(credential())).status_code, 404)
            self.assertEqual(TestClient(app.state.internal).get(
                "/internal/v1/rules/versions", headers=bearer(credential())).status_code, 200)


    def test_real_internal_listener_and_public_http_have_separate_surfaces(self):
        proc = subprocess.run(
            [sys.executable, "-B", "-c", """
from pathlib import Path
import socket
import sys
import httpx
from fastapi.testclient import TestClient
from http_fixture import Site, wait_for
from test_internal import AUDIENCE, ISSUER, KEY, bearer, credential

site = Site(Path(sys.argv[1]))
with socket.socket() as port:
    port.bind(("127.0.0.1", 0))
    internal_port = port.getsockname()[1]
site.env.update(CHECKLIST_INTERNAL_ISSUER=ISSUER, CHECKLIST_INTERNAL_AUDIENCE=AUDIENCE,
                CHECKLIST_INTERNAL_KEY_FILE="internal.key", CHECKLIST_INTERNAL_PORT=str(internal_port))
(site.settings.credentials_dir / "internal.key").write_text(KEY, encoding="utf-8")
path = "/internal/v1/rules/versions"
headers = bearer(credential())
with TestClient(site.app()) as public:
    assert public.get(path, headers=headers).status_code == 404
    with httpx.Client(base_url=f"http://127.0.0.1:{internal_port}", trust_env=False, timeout=1) as internal:
        def ready():
            try:
                return internal.get(path, headers=headers).status_code == 200
            except (httpx.ConnectError, httpx.ReadTimeout):
                return False
        wait_for(ready)
        assert internal.get("/health").status_code == 404
        assert internal.get(path).status_code == 401
""", str(self.root / "network-test")],
            cwd=Path(__file__).parent, env=os.environ.copy(), capture_output=True,
            text=True, encoding="utf-8", timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
