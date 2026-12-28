import json
from unittest.mock import patch

if __package__:
    from .fakes import FakeClock, OfflineTestCase
else:
    from fakes import FakeClock, OfflineTestCase


class EventTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        try:
            from checklist.diagnostics.events import EventLog, NO_RESPONSE
            from checklist.diagnostics.errors import Incident
            from checklist.diagnostics.redact import redact
        except ModuleNotFoundError as exc:
            if exc.name != "checklist.diagnostics":
                raise
            self.fail("Diagnostic event recording is missing")
        self.incident = Incident
        self.redact = redact
        self.no_response = NO_RESPONSE
        self.clock = FakeClock(now_ms=0)
        self.log = EventLog(self.root / "logs", self.root / "traces", self.clock, detailed=True)

    def test_recursive_redaction_preserves_safe_fields(self):
        payload = {
            "headers": {"Authorization": "secret-bearer", "Cookie": "secret-cookie", "x-trace": "ok"},
            "body": json.dumps({"url": "https://site.invalid/doc.pdf?signature=secret-query#secret-fragment",
                                "API_KEY": "secret-key", "text": "正文"}),
            "inline": "authorization: Bearer secret-inline",
            "image": "data:image/png;base64,secret-image",
        }
        result = self.redact(payload)
        text = json.dumps(result)
        self.assertNotIn("secret-", text)
        self.assertEqual(result["headers"]["x-trace"], "ok")
        body = json.loads(result["body"])
        self.assertEqual(body["url"], "https://site.invalid/doc.pdf")
        self.assertEqual(body["text"], "正文")

    def test_attempt_numbers_and_no_response_are_distinct(self):
        for call, response in ((1, self.no_response), (2, [])):
            self.assertTrue(self.log.call("generation", 1, "word_decide", "batch-1", call,
                                          request={"text": "正文"}, response=response,
                                          elapsed_ms=17, outcome="COMPLETED"))
        calls = self.root / "traces" / "generation" / "rounds" / "01" / "calls" / "word_decide" / "batch-1"
        first = json.loads((calls / "1" / "event.json").read_text(encoding="utf-8"))
        second = json.loads((calls / "2" / "event.json").read_text(encoding="utf-8"))
        self.assertFalse(first["hasResponse"])
        self.assertNotIn("response", first)
        self.assertEqual(second["response"], [])
        text = next((self.root / "logs").rglob("application.txt")).read_text(encoding="utf-8")
        self.assertNotIn("正文", text)

    def test_beijing_day_cutover_and_error_chain(self):
        self.clock.now_ms = (16 * 3600 - 1) * 1000
        self.log.summary("generation", "download", "STARTED")
        self.clock.advance(1)
        secret_local = "secret-local-value"
        try:
            try:
                raise ValueError(secret_local)
            except ValueError as cause:
                raise RuntimeError("https://site.invalid/path?auth=secret-exception") from cause
        except RuntimeError as error:
            incident = self.incident("SOURCE_CHANGED", "影像摘要不一致", "核对来源版本",
                                     "检查文档中心", "批复影像已变化", retryable=False)
            self.assertTrue(self.log.error("generation", "download", 0, incident, error))
        self.assertTrue((self.root / "logs/1970-01-01/application.txt").is_file())
        self.assertTrue((self.root / "logs/1970-01-02/error.txt").is_file())
        detail = next((self.root / "traces").rglob("*.json")).read_text(encoding="utf-8")
        self.assertIn("ValueError", detail)
        self.assertIn("RuntimeError", detail)
        self.assertNotIn("secret-", detail)

    def test_optional_write_failure_is_reported_and_production_omits_details(self):
        with patch.object(self.log, "_write_record", side_effect=OSError("secret-path")):
            with self.assertLogs("checklist.diagnostics", level="WARNING") as logs:
                self.assertFalse(self.log.call("g", 1, "model", "b", 1, request={}, response=[],
                                               elapsed_ms=1, outcome="COMPLETED"))
            self.assertNotIn("secret-path", "\n".join(logs.output))
        from checklist.diagnostics.events import EventLog
        production_root = self.root / "production"
        production = EventLog(self.root / "logs", production_root, self.clock, detailed=False)
        self.assertTrue(production.call("g", 1, "model", "b", 1, request={"text": "敏感"},
                                        response=[], elapsed_ms=0, outcome="COMPLETED"))
        self.assertFalse(production_root.exists())
