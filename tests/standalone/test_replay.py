
import asyncio
from contextlib import closing
from zipfile import ZipFile
import json
from pathlib import Path
import sqlite3

from fastapi.testclient import TestClient

from checklist.models.profiles import NODES

if __package__:
    from .cp_samples import sample
    from .engine_samples import feature
    from .fakes import OfflineTestCase
    from .http_fixture import Site, wait_for
    from .test_pages import synthetic_pdf
else:
    from cp_samples import sample
    from engine_samples import feature
    from fakes import OfflineTestCase
    from http_fixture import Site, wait_for
    from test_pages import synthetic_pdf


class ReplayTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.site = Site(self.root)
        self.site.publish_rules()
        self.site.wait_images.set()
        self.replay = feature("cli.replay")
        self.test_run = feature("cli.test_run")
        self.env = {**self.site.env, **{f"CHECKLIST_MODEL_{node.upper()}_URL":
                                      f"https://model.invalid/{node}" for node in NODES}}

    def history(self, *, product="产品别名"):
        with TestClient(self.site.app()) as client:
            result = client.post("/api/v1/tasks", json=sample(prcsStage="签约、放款", cstNm="甲公司", aspdNm=product))
            self.assertEqual(result.status_code, 200)
            wait_for(lambda: self.site.callbacks)
            with client.app.state.runtime.db.read() as conn:
                return conn.execute("SELECT generation_id FROM submissions").fetchone()[0]

    def original(self):
        return self.site.settings.data_dir / "state" / "checklist.sqlite3"

    def test_offline_replay_matches_by_call_identity_despite_shuffled_records(self):
        generation = self.history()
        prior_calls = self.site.nodes.copy()
        prior_path = self.original().with_name("standalone.sqlite3")
        self.original().rename(prior_path)
        source = self.replay.read_history(self.site.settings, generation)
        preview = source.responses[:]
        source.responses.reverse()
        self.assertNotEqual(source.responses, preview)
        with closing(sqlite3.connect(prior_path)) as conn:
            original_state = conn.execute("SELECT * FROM latest").fetchall(), conn.execute("SELECT * FROM outbox").fetchall()

        report = asyncio.run(self.replay.replay(self.site.settings, source, output=self.root / "replays"))
        self.assertTrue(report["comparison"]["equal"], report["comparison"])
        self.assertEqual(report["calls"], {"recorded": len(preview), "live": 0})
        self.assertEqual(self.site.nodes, prior_calls)
        self.assertEqual(len(self.site.callbacks), 1)
        diagnose = feature("cli.diagnose").diagnose
        diagnostic_zip = diagnose(self.site.settings, generation, self.root / "diagnostic.zip")
        with ZipFile(diagnostic_zip) as bundle:
            self.assertIn("execution_report.md", bundle.namelist())
        self.assertTrue((self.root / "replays" / report["replayId"] / "result.json").is_file())
        again = asyncio.run(self.replay.replay(self.site.settings, source, output=self.root / "replays"))
        self.assertNotEqual(again["replayId"], report["replayId"])
        with closing(sqlite3.connect(prior_path)) as conn:
            self.assertEqual(original_state,
                             (conn.execute("SELECT * FROM latest").fetchall(), conn.execute("SELECT * FROM outbox").fetchall()))

    def test_missing_response_and_rule_are_explicit_and_do_not_fall_back(self):
        generation = self.history()
        source = self.replay.read_history(self.site.settings, generation)
        prior = self.site.nodes.copy()
        missing = source.responses.pop()
        with self.assertRaisesRegex(self.replay.ReplayUnavailable, missing["stage"]):
            asyncio.run(self.replay.replay(self.site.settings, source, output=self.root / "replays"))
        self.assertEqual(self.site.nodes, prior)
        for blob in (self.site.settings.data_dir / "rules" / "blobs").iterdir():
            blob.unlink()
        with self.assertRaisesRegex(self.replay.ReplayUnavailable, "rule"):
            self.replay.read_history(self.site.settings, generation)

    def test_explicit_live_recompute_reuses_front_and_only_sends_model_calls(self):
        generation = self.history()
        source = self.replay.read_history(self.site.settings, generation)
        prior = self.site.nodes.copy()
        report = asyncio.run(self.replay.replay(
            self.site.settings, source, output=self.root / "replays", model="live", from_stage="word_decide",
            env=self.env, transport=self.site.transports["model"],
        ))
        self.assertTrue(report["comparison"]["equal"])
        self.assertEqual(set(self.site.nodes - prior), {"word_decide", "grc_decide", "phrase_match"})
        self.assertGreater(report["calls"]["live"], 0)
        self.assertGreater(report["reusedCheckpoints"], 0)
        self.assertEqual(len(self.site.callbacks), 1)
        self.assertEqual(report["mode"], "live")
        with self.assertRaisesRegex(self.replay.ReplayUnavailable, "PDF"):
            asyncio.run(self.replay.replay(self.site.settings, source, output=self.root / "replays",
                                           from_stage="approval"))

    def test_text_only_input_explicit_fixture_and_pdf_not_retained(self):
        request = self.root / "request.json"
        request.write_text(json.dumps(sample(prcsStage="签约", cstNm="甲公司")), encoding="utf-8")
        text = self.root / "approval.md"
        text.write_text("Test approval text", encoding="utf-8")
        with self.assertRaisesRegex(self.replay.ReplayUnavailable, "responses"):
            asyncio.run(self.test_run.test_run(self.site.settings, request=request, text=text,
                                               output=self.root / "test_runs"))
        live = asyncio.run(self.test_run.test_run(self.site.settings, request=request, text=text, model="live",
                                                  output=self.root / "test_runs", env=self.env,
                                                  transport=self.site.transports["model"]))
        self.assertGreater(live["calls"]["live"], 0)
        self.assertFalse(self.site.callbacks)
        folder = self.root / "test_runs" / live["replayId"]
        records = json.loads((folder / "responses.json").read_text(encoding="utf8"))["records"]
        for row in records:
            self.assertIsInstance(row["request"]["body"]["messages"][1]["content"], dict)
            self.assertIsInstance(row["response"]["body"]["choices"][0]["message"]["content"], (list, dict))
        recorded = asyncio.run(self.test_run.test_run(
            self.site.settings, request=request, text=text, responses=folder / "responses.json",
            output=self.root / "test_runs"))
        self.assertGreater(recorded["calls"]["recorded"], 0)
        self.assertEqual(recorded["calls"]["live"], 0)
        pdf = self.root / "approval.pdf"
        pdf.write_bytes(synthetic_pdf("text"))
        from hashlib import sha256
        pages = self.root / "pages.json"
        pages.write_text(json.dumps({"digest": sha256(pdf.read_bytes()).hexdigest(), "pageCount": 1,
                                     "pages": {"1": "Do not exceed 100.50\nReference"}}), encoding="utf-8")
        asyncio.run(self.test_run.test_run(self.site.settings, request=request, pdf=pdf, ocr_pages=pages, model="live",
                                           output=self.root / "test_runs", env=self.env,
                                           transport=self.site.transports["model"]))
        self.assertFalse(list((self.root / "test_runs").rglob("*.pdf")))

    def test_order_multiset_and_evidence_comparisons(self):
        compare = feature("diagnostics.compare").compare
        a = {"materialName": "A", "materialOwner": "owner"}
        b = {"materialName": "B", "materialOwner": "owner"}
        before = {"projection": {"rows": [a, b, a]}, "trace": [{"object": "A", "status": "OUTPUT"}]}
        after = {"projection": {"rows": [a, a, b]}, "trace": before["trace"]}
        result = compare(before, after)
        self.assertFalse(result["equal"])
        self.assertTrue(result["orderChanged"])
        self.assertEqual(result["removed"], [])
        after["projection"]["rows"] = [a, b, dict(a, materialOwner="other")]
        after["trace"] = []
        result = compare(before, after)
        self.assertEqual(result["removed"], [a])
        self.assertEqual(result["added"], [dict(a, materialOwner="other")])
        self.assertTrue(result["evidenceChanged"])
