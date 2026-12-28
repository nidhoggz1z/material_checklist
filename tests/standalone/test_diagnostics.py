
from io import BytesIO
import json
from unittest.mock import patch
from zipfile import ZipFile

from checklist.delivery.outbox import Outbox
from checklist.diagnostics.events import EventLog
from checklist.jobs.terminal import commit
from checklist.results.projection import project

if __package__:
    from .callback_samples import materials
    from .engine_samples import EngineCase, feature
else:
    from callback_samples import materials
    from engine_samples import EngineCase, feature


class DiagnosticTests(EngineCase):
    def setUp(self):
        super().setUp()
        self.log = EventLog(self.root / "logs", self.root / "traces", self.clock, detailed=True)
        self.diagnostics = feature("diagnostics.report").Diagnostics(self.db, self.files, self.log)
        self.generation = self.job.claim.generation_id

    def finish(self, report=None):
        if report is None:
            self.queue.fail(self.job.claim, "OCR_REQUIRED", "批复影像需要文字识别")
        else:
            commit(self.job, report, self.clock.utc_ms())

    def bundle(self):
        parts = feature("diagnostics.export").export(self.diagnostics, self.generation)
        return ZipFile(BytesIO(b"".join(parts)))

    def add_call(self, *, state="INVALID", request=True, response=True):
        with self.files.prepare("request", {"Authorization": "sample-secret", "body": {"items": [1]}},
                                generation_id=self.generation) as req:
            with self.files.prepare("response", {"body": '{"api_key":"other-secret"}'},
                                    generation_id=self.generation) as res:
                with self.db.write() as conn:
                    req.register(conn)
                    res.register(conn)
                    conn.execute("""INSERT INTO calls VALUES
                        (?,1,'word_decide','0',1,'INITIAL',?,?,?,?,?)""",
                                 (self.generation, state, req.id if request else None,
                                  res.id if response else None, 1, state if state != "DONE" else None))

    def test_readable_model_event_and_round_trip(self):
        from checklist.diagnostics.json_view import readable, response_text
        rule = json.dumps(["WORD", "a"*64, 1, 4], separators=(",", ":"))
        rows = [{"key": [rule, "签约", "R1", "BUSINESS"], "action": "KEEP"}]
        body = {"choices": [{"message": {"content": json.dumps(rows)}}],
                "usage": {"prompt_cache_hit_tokens": 5120, "prompt_cache_miss_tokens": 1800,
                          "total_tokens": 7000}, "system_fingerprint": "omit"}
        raw = json.dumps(body)
        self.log.call(self.generation, 1, "word_decide", "0", 1, request={"body": {"messages": [
            {"content": "提示词"}, {"content": json.dumps({"items": rows})}]}},
            response={"body": raw}, elapsed_ms=10, outcome="DONE")
        trace = next(self.log.traces.rglob("event.json")).read_text(encoding="utf8")
        self.assertNotIn("prompt_cache_", trace)
        self.assertNotIn("system_fingerprint", trace)
        event = json.loads(trace)
        self.assertEqual(event["request"]["body"]["messages"][1]["content"]["items"][0]["key"][0],
                         json.loads(rule))
        logged = event["response"]["body"]
        self.assertEqual(logged["usage"], {"total_tokens": 7000})
        self.assertEqual(json.loads(json.loads(response_text(logged))["choices"][0]["message"]["content"]), rows)
        self.assertEqual(response_text(raw), raw)
        self.assertEqual(readable({"body": "{broken", "paramsJson": "[]"}), {"body": "{broken", "paramsJson": []})

    def test_failed_unknown_delivery_and_unavailable_evidence(self):
        self.add_call(response=False)
        self.finish()
        box = Outbox(self.db, self.clock, self.settings)
        lease = box.claim()
        box.begin_send(lease)
        box.finish(lease, None, "DELIVERY_UNKNOWN")
        with self.bundle() as bundle:
            report = bundle.read("execution_report.md").decode()
            for value in ("OCR_REQUIRED", "DELIVERY_UNKNOWN", "缺失", "word_decide"):
                self.assertIn(value, report)
            manifest = json.loads(bundle.read("manifest.json"))
            self.assertEqual(manifest["generationId"], self.generation)
            self.assertTrue(manifest["missing"])
            self.assertTrue(manifest["artifacts"])
            self.assertIn("request/normalized.json", bundle.namelist())
            self.assertIn("final/callback.json", bundle.namelist())
            contents = b"".join(bundle.read(name) for name in bundle.namelist())
            self.assertNotIn(b"sample-secret", contents)
            self.assertNotIn(b"other-secret", contents)
            self.assertNotIn(b"%PDF", contents)

    def test_gap_followup_trace_and_report_version_for_later_delivery(self):
        key = ["rule-1", "放款", "OBJECT", "scope"]
        self.cp.save(self.generation, 0, "approval", "pages", "pages",
                     [{"text": "合成批复"}], processing_round=1)
        report = {"projection": project(materials()[:1], "2026-01-01"),
                  "audit": [{"key": key, "before": "MISSING", "after": "KEEP", "asked": True},
                            {"key": ["rule-2", "放款", "OBJECT", "scope"], "after": "MISSING"}],
                  "trace": [{"key": "rule-1", "object": "OBJECT", "status": "OUTPUT"}]}
        self.finish(report)
        first = self.diagnostics.record(self.generation)
        box = Outbox(self.db, self.clock, self.settings)
        lease = box.claim()
        box.begin_send(lease)
        box.finish(lease, 204)
        second = self.diagnostics.record(self.generation)
        self.assertNotEqual(first, second)
        self.assertTrue(first.exists())
        self.assertIn("SENT", second.read_text(encoding="utf-8"))
        with self.bundle() as bundle:
            report = bundle.read("execution_report.md").decode()
            self.assertIn("合成批复", bundle.read("approval/text.md").decode())
            for value in ("OBJECT", "rule-1", "rule-2", "MISSING", "KEEP"):
                self.assertIn(value, report)

    def test_whitelist_and_path_boundary(self):
        self.finish()
        self.add_call()
        target = self.log.traces / self.generation / "errors"
        target.mkdir(parents=True)
        (target / "unregistered.pdf").write_bytes(b"TEST-PDF")
        with self.db.write() as conn:
            conn.execute("UPDATE artifacts SET relative_path='../outside.json' WHERE kind='request'")
        (self.root / "outside.json").write_text("restricted marker", encoding="utf-8")
        with self.bundle() as bundle:
            self.assertNotIn("errors/unregistered.pdf", bundle.namelist())
            contents = b"".join(bundle.read(name) for name in bundle.namelist())
            self.assertNotIn(b"restricted marker", contents)
            self.assertNotIn(b"other-secret", contents)
        with self.assertRaises(KeyError):
            self.diagnostics.snapshot("../outside")

    def test_boundary_active_send_and_interrupted_cleanup(self):
        retention = feature("diagnostics.retention")
        self.add_call()
        self.finish()
        self.diagnostics.record(self.generation)
        pending_callback = self.rows("SELECT payload_ref FROM outbox")[0][0]
        self.submit(bsnEvtId="fresh-job")
        active = self.claim()
        self.clock.advance(30 * 86400 - .001)
        retention.clean(self.diagnostics, 30)
        self.assertTrue(self.diagnostics.snapshot(self.generation))
        self.clock.advance(.001)
        with patch.object(self.files, "reconcile", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                retention.clean(self.diagnostics, 30)
        with self.assertRaises(KeyError):
            self.diagnostics.snapshot(self.generation)
        retention.clean(self.diagnostics, 30)
        self.assertIsInstance(self.files.read(pending_callback), dict)
        self.assertTrue(self.diagnostics.snapshot(active.claim.generation_id))
        self.assertFalse(self.rows("SELECT id FROM artifacts WHERE kind IN ('request','response')"))

    def test_export_cleans_both_stringified_response_and_unregistered_files(self):
        self.add_call()
        self.finish()
        with self.bundle() as bundle:
            responses = [name for name in bundle.namelist() if name.endswith("response.json")]
            self.assertEqual(len(responses), 1)
            self.assertIn(b"[redacted]", bundle.read(responses[0]))
            self.assertNotIn(b"other-secret", bundle.read(responses[0]))
