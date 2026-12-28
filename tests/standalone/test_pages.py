import hashlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Lock
import unittest
import httpx

from checklist.api.contracts import AcceptedInput
from checklist.catalog.versions import RuleVersions
from checklist.jobs.artifacts import FileArtifacts
from checklist.jobs.checkpoints import Checkpoints
from checklist.jobs.db import Database
from checklist.jobs.queue import TaskQueue
from checklist.jobs.submit import RunConfig, SubmissionService
from checklist.jobs.worker import WorkerPool
from checklist.settings import Settings
from checklist.sources.download import DownloadStage, Downloader
if __package__:
    from .cp_samples import sample
    from .fakes import FakeClock, OfflineTestCase
else:
    from cp_samples import sample
    from fakes import FakeClock, OfflineTestCase


def synthetic_pdf(*kinds):
    cmap = b"""begincmap
/CMapName /Broken def
/CMapType 2 def
1 begincodespacerange
<00> <FF>
endcodespacerange
1 beginbfchar
<41> <FFFD>
endbfchar
endcmap
"""
    image = b"\xff\x00\x00\x00\xff\x00\x00\x00\xff\xff\xff\xff"

    def stream(data, attributes=b""):
        return b"<< " + attributes + b" /Length " + str(len(data)).encode() + b" >>\nstream\n" + data + b"\nendstream"

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>", b"",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        stream(image, b"/Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceRGB /BitsPerComponent 8"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /ToUnicode 6 0 R >>",
        stream(cmap),
    ]
    drawing = b"q 150 0 0 95 25 40 cm /Im0 Do Q\n"
    table = (b"25 55 m 175 55 l 25 80 m 175 80 l 25 105 m 175 105 l "
             b"25 55 m 25 105 l 108 55 m 108 105 l 175 55 m 175 105 l S "
             b"BT /F1 10 Tf 30 90 Td (Product) Tj 90 0 Td (Amount) Tj "
             b"-90 -25 Td (Demo) Tj 90 0 Td (100.50) Tj ET")
    contents = {
        "text": b"BT /F1 12 Tf 20 125 Td (Do not exceed 100.50) Tj 0 -20 Td (Reference) Tj ET",
        "scan": drawing,
        "blank": b"",
        "header": b"BT /F1 12 Tf 20 185 Td (Header) Tj ET " + drawing,
        "garbled": b"BT /F2 12 Tf 20 125 Td (AAA) Tj ET",
        "table": table,
        "partial_table": table.replace(b"108 55 m 108 105 l", b"108 80 m 108 105 l"),
    }
    page_refs = []
    for kind in kinds:
        objects.append(stream(contents[kind]))
        contents_id = len(objects)
        objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] "
                       b"/Resources << /Font << /F1 3 0 R /F2 5 0 R >> /XObject << /Im0 4 0 R >> >> "
                       b"/Contents " + str(contents_id).encode() + b" 0 R >>")
        page_refs.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Count {len(kinds)} /Kids [{' '.join(page_refs)}] >>".encode()
    data = bytearray(b"%PDF-1.7\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref_pos = len(data)
    data.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        data.extend(f"{offset:010} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode())
    return bytes(data)


def prediction(*detections):
    return {"rec_texts": [text for text, _, _ in detections],
            "rec_scores": [score for _, score, _ in detections],
            "rec_polys": [[(left, top), (right, top), (right, bottom), (left, bottom)]
                          for _, _, (left, top, right, bottom) in detections]}


class PageTests(OfflineTestCase, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        try:
            from checklist.sources.ocr import MockOcrProvider
            from checklist.sources.pages import PageReadError, PageReader, PageStage
        except ModuleNotFoundError as exc:
            if exc.name not in {"checklist.sources.ocr", "checklist.sources.pages"}:
                raise
            self.fail("In-memory PDF pages and mock OCR are missing")
        self.reader, self.provider = PageReader, MockOcrProvider
        self.error, self.stage = PageReadError, PageStage

    def engine_provider(self, predict, **overrides):
        import checklist.sources.ocr as ocr

        provider_type = getattr(ocr, "PaddleOcrProvider", None)
        self.assertIsNotNone(provider_type, "PaddleOCR provider is missing")
        options = {"engine_factory": lambda: predict, **overrides}
        provider = provider_type(Settings.from_env({}, root=self.root), **options)
        provider.prepare()
        return provider

    def test_text_blank_and_required_ocr_are_per_page(self):
        pdf = synthetic_pdf("text", "scan", "blank", "header", "garbled")
        seen = []

        def predict(image):
            self.assertTrue(image.startswith(b"\x89PNG\r\n\x1a\n"))
            seen.append(len(seen) + 1)
            if seen[-1] == 3:
                return prediction()
            return prediction(("Do not exceed 100.50", .99, (20, 40, 160, 60)))

        with self.assertRaises(self.error) as failure:
            self.reader(self.engine_provider(predict)).read(pdf)
        self.assertEqual(failure.exception.code, "OCR_REQUIRED")
        self.assertEqual(failure.exception.pages, (3,))
        self.assertEqual(seen, [1, 2, 3, 4, 5])
        mock = self.provider(hashlib.sha256(pdf).hexdigest(), 5,
                             {1: "Do not exceed 100.50", 2: "扫描页文字", 3: "空页测试注入",
                              4: "标题下正文", 5: "识别后的乱码页"})
        pages = self.reader(mock).read(pdf)
        self.assertEqual([p.page_no for p in pages], [1, 2, 3, 4, 5])
        self.assertEqual([p.method for p in pages], ["MOCK_OCR"] * 5)
        self.assertEqual(pages[3].text, "标题下正文")
        start = pages[0].normalized.index("100.50")
        left, right = pages[0].reference_map[start][0], pages[0].reference_map[start + 5][1]
        self.assertEqual(pages[0].text[left:right], "100.50")
        self.assertTrue(pages[2].quality)

    def test_ocr_preserves_engine_order_without_guessing_columns(self):
        result = prediction((" 100.50 ", .98, (125, 72, 170, 84)), ("Demo", .99, (20, 73, 54, 85)),
                            ("Amount", .99, (124, 48, 170, 60)), ("Product", .97, (20, 47, 75, 59)),
                            ("批复标题", .98, (22, 12, 90, 25)))
        page = self.reader(self.engine_provider(lambda _: result)).read(synthetic_pdf("table"))[0]
        self.assertEqual(page.method, "PADDLE_OCR")
        self.assertEqual(page.text, " 100.50 \nDemo\nAmount\nProduct\n批复标题")
        self.assertFalse(page.tables)
        start = page.normalized.index("100.50")
        left, right = page.reference_map[start][0], page.reference_map[start + 5][1]
        self.assertEqual(page.text[left:right], "100.50")

    def test_confident_text_needs_no_layout_coordinates(self):
        result = dict(rec_texts=["甲", "甲", " 乙 "], rec_scores=[.99, .98, .99])
        page = self.engine_provider(lambda _: result).recognize(1, b"")
        self.assertIsNotNone(page)
        self.assertEqual(page.text, "甲\n甲\n 乙 ")
        self.assertEqual(set(page.record()), {"text", "page_no", "method", "quality", "digest"})
        self.assertEqual(type(page).from_record(page.record()), page)

    def test_noise_does_not_invalidate_readable_page(self):
        result = prediction(("批复", .99, (1, 1, 21, 12)), (":", .55, (23, 1, 29, 12)),
                            ("", 0, (30, 1, 40, 12)))
        page = self.engine_provider(lambda _: result).recognize(1, b"")
        self.assertEqual(page.text, "批复\n:")
        self.assertEqual(page.quality, "CONFIDENT")

    def test_review_limit_and_critical_fragments(self):
        good = [("审批意见", .99, (1, i*20, 51, i*20+12)) for i in range(19)]
        def read(text, score=.5, confirm=None):
            def engine(_):
                return prediction(*good, (text, score, (1, 400, 50, 412)))
            engine.confirm = confirm
            return self.engine_provider(engine).recognize(1, b"")
        page = read("附注")
        self.assertEqual(page.quality, "REVIEW")
        self.assertIn("附注", page.text)
        for text in ("100.00", "保证", "超出字数占比限制的正文"):
            self.assertIsNone(read(text))
        self.assertIsNone(read("附注", float("nan")))
        self.assertEqual(read("100.00", confirm=lambda *_: True).quality, "CONFIDENT")

    def test_low_confidence_empty_and_engine_error_report_every_failed_page(self):
        outputs = iter([prediction(("Visible", .99, (20, 40, 160, 60)),
                                   ("uncertain", .49, (20, 70, 160, 90))),
                        prediction(), RuntimeError("non-public text"),
                        prediction(("OK", .98, (20, 40, 160, 60)))])

        def predict(_):
            result = next(outputs)
            if isinstance(result, Exception):
                raise result
            return result

        with self.assertLogs("checklist.sources.ocr", level="WARNING") as logs:
            with self.assertRaises(self.error) as failure:
                self.reader(self.engine_provider(predict)).read(synthetic_pdf("text", "blank", "scan", "text"))
        self.assertEqual((failure.exception.code, failure.exception.pages), ("OCR_REQUIRED", (1, 2, 3)))
        self.assertNotIn("non-public text", " ".join(logs.output))

    def test_ocr_limit_and_cancellation_while_waiting(self):
        pdf = synthetic_pdf("text")
        entered, release, waiting = Event(), Event(), Event()
        calls = Counter()
        mutex = Lock()

        def predict(_):
            with mutex:
                calls["total"] += 1
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test failed to release inference")
            return prediction(("OK", .99, (20, 40, 160, 60)))

        def check():
            if waiting.is_set():
                raise RuntimeError("task expired while waiting")

        reader = self.reader(self.engine_provider(predict))
        with ThreadPoolExecutor(2) as workers:
            first = workers.submit(reader.read, pdf)
            try:
                self.assertTrue(entered.wait(2))
                second = workers.submit(reader.read, pdf, check=check)
                waiting.set()
                with self.assertRaisesRegex(RuntimeError, "task expired"):
                    second.result(timeout=2)
                self.assertEqual(calls["total"], 1)
            finally:
                release.set()
            self.assertEqual(first.result(timeout=2)[0].text, "OK")

    def test_ocr_settings_validate_concurrency_language_and_threshold(self):
        defaults = Settings.from_env({}, root=self.root)
        self.assertEqual(getattr(defaults, "ocr_concurrency", None), 1)
        settings = Settings.from_env({"CHECKLIST_OCR_CONCURRENCY": "2", "CHECKLIST_OCR_LANGUAGE": "en",
                                      "CHECKLIST_OCR_MIN_CONFIDENCE": ".85", "CHECKLIST_OCR_MODEL_DIR": "demo"},
                                     root=self.root)
        self.assertEqual((settings.ocr_concurrency, settings.ocr_language, settings.ocr_min_confidence),
                         (2, "en", .85))
        self.assertEqual(settings.ocr_model_dir, Path("demo").resolve())
        for key, value in (("CONCURRENCY", "0"), ("LANGUAGE", "bad"), ("MIN_CONFIDENCE", "nan")):
            with self.assertRaises(ValueError):
                Settings.from_env({f"CHECKLIST_OCR_{key}": value}, root=self.root)

    def test_incomplete_injection_and_wrong_document_fail_clearly(self):
        pdf = synthetic_pdf("text", "scan", "header")
        digest = hashlib.sha256(pdf).hexdigest()
        with self.assertRaises(self.error) as failure:
            self.reader(self.provider(digest, 3, {1: "文本页", 2: "扫描页"})).read(pdf)
        self.assertEqual(failure.exception.pages, (3,))
        for provider in (self.provider("0" * 64, 3, {}), self.provider(digest, 2, {})):
            with self.assertRaises(self.error) as failure:
                self.reader(provider).read(pdf)
            self.assertEqual(failure.exception.code, "OCR_INVALID")
        with self.assertRaises(self.error):
            self.reader().read(synthetic_pdf())
        with self.assertRaises(self.error):
            self.reader().read(b"not a PDF")

    def test_copy_restricted_pdf_proceeds_to_ocr(self):
        from unittest.mock import patch
        import checklist.sources.pages as pages_module

        pdf = synthetic_pdf("text", "scan")
        digest = hashlib.sha256(pdf).hexdigest()
        ocr = self.provider(digest, 2, {1: "批复第一页正文", 2: "批复第二页正文"})
        with patch.object(pages_module.raw, "FPDF_GetDocPermissions", return_value=0):
            pages = self.reader(ocr).read(pdf)
        self.assertEqual([(p.page_no, p.text) for p in pages], [(1, "批复第一页正文"), (2, "批复第二页正文")])

    def test_cancel_between_pages_releases_pdfium(self):
        pdf = synthetic_pdf("text", "text", "text")
        reader = self.reader(self.provider(hashlib.sha256(pdf).hexdigest(), 3, {i: "测试" for i in (1, 2, 3)}))
        checks = 0

        def check():
            nonlocal checks
            checks += 1
            if checks == 5:
                raise RuntimeError("cancelled midway")

        with self.assertRaisesRegex(RuntimeError, "cancelled midway"):
            reader.read(pdf, check=check)
        self.assertEqual(len(reader.read(pdf)), 3)

    def submitted_job(self, url):
        clock = FakeClock()
        db = Database(self.root / "state.db")
        self.enterContext(db.open())
        artifacts = FileArtifacts(self.root / "artifacts", db, clock)
        rules = RuleVersions(self.root / "rules", db, artifacts, clock)
        manifest = artifacts.write("rule_manifest", {})
        with db.write() as conn:
            conn.execute("INSERT INTO rule_versions VALUES ('A', ?,'1',0)", (manifest.id,))
            conn.execute("INSERT INTO active_rules VALUES (1,'A')")
        submit = SubmissionService(
            db, artifacts, rules, clock, Settings.from_env({}, root=self.root),
            configuration=lambda: RunConfig("cfg", "prompt", {}),
            on_cancel=lambda _: None, on_wake=lambda: None,
        )
        body = sample(replyImageUrl=url)
        submit.accept(AcceptedInput(body, body))
        return db, artifacts, clock, submit, TaskQueue(db, artifacts, clock)

    async def test_stage_commits_only_complete_pages_and_reads_committed_text(self):
        pdf = synthetic_pdf("text", "scan")
        url = "https://approval.invalid/archive/demo.pdf"
        signed = url + "?signature=one-shot"
        db, artifacts, clock, submit, queue = self.submitted_job(signed)
        claim = queue.claim()
        job = queue.control(claim)
        calls = []

        def request(req):
            calls.append(str(req.url))
            return httpx.Response(200, stream=httpx.ByteStream(pdf))

        checkpoints = Checkpoints(db, artifacts, clock)
        downloader = Downloader(clock, allowed=("https://approval.invalid/archive",),
                                transport=httpx.MockTransport(request))
        download = DownloadStage(downloader, artifacts, checkpoints, submit.source_link)
        with self.assertRaises(self.error):
            await self.stage(download, self.reader(), checkpoints).run(job)
        key = (claim.generation_id, 0, "approval", "pages")
        with self.assertRaises(KeyError):
            checkpoints.load(*key)
        source = checkpoints.load(claim.generation_id, 0, "download", "source")
        self.assertEqual(source["locator"], url)
        self.assertEqual(source["digest"], hashlib.sha256(pdf).hexdigest())

        ocr = self.provider(source["digest"], 2, {1: "文本页结果", 2: "扫描页结果"})
        stage = self.stage(download, self.reader(ocr), checkpoints)
        pages = await stage.run(job)
        self.assertEqual(len(pages), 2)
        self.assertEqual(checkpoints.load(*key)[1]["text"], "扫描页结果")
        submit.release_source(claim.generation_id)
        self.assertEqual(await stage.run(job), pages)
        self.assertEqual(calls, [signed] * 2)
        for path in artifacts.root.iterdir():
            self.assertNotIn(b"one-shot", path.read_bytes())
            self.assertNotIn(b"%PDF-", path.read_bytes())

    async def test_worker_commits_ocr_failure_with_safe_page_number(self):
        db, artifacts, _, _, queue = self.submitted_job("https://approval.invalid/archive/demo.pdf")
        job = queue.control(queue.claim())

        async def process(_):
            self.reader().read(synthetic_pdf("scan"))

        workers = WorkerPool(queue, Settings.from_env({}, root=self.root), process)
        await workers._run(job)
        with db.read() as conn:
            terminal = conn.execute("SELECT state,reason,terminal_ref FROM submissions").fetchone()
            self.assertEqual(conn.execute("SELECT count(*) FROM outbox").fetchone()[0], 1)
        self.assertEqual((terminal["state"], terminal["reason"]), ("FAILED", "OCR_REQUIRED"))
        body = artifacts.read(terminal["terminal_ref"])
        self.assertEqual(body["taskStCd"], 2)
        self.assertIn("1", body["errorMsg"])
