import hashlib
import unittest

import httpx

if __package__:
    from .fakes import FakeClock, OfflineTestCase
else:
    from fakes import FakeClock, OfflineTestCase


PDF = b"%PDF-1.7\nsynthetic PDF"
PRIMARY = "https://source.invalid/archive"
BACKUP = "https://backup.invalid/archive"


class Parts(httpx.AsyncByteStream):
    def __init__(self, *parts):
        self.parts = parts
        self.closed = False

    async def __aiter__(self):
        for part in self.parts:
            yield part

    async def aclose(self):
        self.closed = True


def content(*parts, size=None):
    headers = {} if size is None else {"Content-Length": str(size)}
    return httpx.Response(200, headers=headers, stream=Parts(*parts))


class DownloadTests(OfflineTestCase, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        try:
            from checklist.sources.download import Downloader, DownloadEndpoint, DownloadError, MAX_PDF_BYTES
        except ModuleNotFoundError as exc:
            if exc.name != "checklist.sources":
                raise
            self.fail("Background document downloading is missing")
        self.downloader = Downloader
        self.endpoint = DownloadEndpoint
        self.error = DownloadError
        self.limit = MAX_PDF_BYTES

    def source(self, handler):
        return self.downloader(FakeClock(), primary=self.endpoint(PRIMARY, {"au": "primary-secret"}),
                               fallback=self.endpoint(BACKUP, {"au": "backup-secret"}),
                               allowed=(PRIMARY,), transport=httpx.MockTransport(handler))

    async def test_full_url_keeps_encoding_and_relative_uses_separate_backup_auth(self):
        calls = []

        def respond(request):
            calls.append(str(request.url))
            if request.url.host == "source.invalid" and "au" in request.url.params:
                return httpx.Response(404)
            return content(PDF)

        source = self.source(respond)
        absolute = PRIMARY + "/A%2BB.pdf?signature=temporary"
        result = await source.fetch(absolute)
        self.assertEqual(calls, [absolute])
        self.assertEqual(result.meta.locator, PRIMARY + "/A%2BB.pdf")
        self.assertNotIn("temporary", repr(result.meta))
        result = await source.fetch("app/type/批复/batch/A +.pdf")
        self.assertEqual(calls[-2:], [
            PRIMARY + "/app/type/%E6%89%B9%E5%A4%8D/batch/A%20%2B.pdf?au=primary-secret",
            BACKUP + "/app/type/%E6%89%B9%E5%A4%8D/batch/A%20%2B.pdf?au=backup-secret",
        ])
        self.assertEqual(result.pdf, PDF)
        self.assertEqual(len(result.meta.attempts), 2)
        self.assertNotIn("-secret", repr(result))

    async def test_relative_escapes_are_preserved_once_and_unsafe_segments_stay_blocked(self):
        calls = []

        def handle(req):
            calls.append(str(req.url))
            return content(PDF)

        downloader = self.source(handle)
        await downloader.fetch("docs/已%20编码%2Fid%3A1%2B2 + 50%.pdf")
        self.assertEqual(calls, [
            PRIMARY + "/docs/%E5%B7%B2%20%E7%BC%96%E7%A0%81%2Fid%3A1%2B2%20%2B%2050%25.pdf?au=primary-secret"
        ])
        for locator in ("docs/%2e%2e/file.pdf", "docs/%2F..%2Ffile.pdf", "a%5cb", "a%00b"):
            with self.subTest(locator=locator), self.assertRaises(self.error):
                await downloader.fetch(locator)
        self.assertEqual(len(calls), 1)

    async def test_redirect_revalidates_origin_port_scheme_and_path(self):
        for next_url in ("https://other.invalid/archive/file.pdf", "https://source.invalid:8443/archive/f.pdf",
                         "http://source.invalid/archive/f.pdf", "/outside/file.pdf"):
            calls = []

            def redirect(request):
                calls.append(request)
                return httpx.Response(302, headers={"Location": next_url})

            with self.subTest(next_url=next_url), self.assertRaises(self.error) as error:
                await self.source(redirect).fetch(PRIMARY + "/start.pdf")
            self.assertEqual(error.exception.code, "SOURCE_NOT_ALLOWED")
            self.assertEqual(len(calls), 1)
        route = iter((httpx.Response(302, headers={"Location": "/archive/final.pdf"}), content(PDF)))
        self.assertEqual((await self.source(lambda _: next(route)).fetch(PRIMARY + "/start.pdf")).pdf, PDF)

    async def test_actual_size_boundary_does_not_depend_on_content_length(self):
        full = PDF + b"x" * (self.limit - len(PDF))
        result = await self.source(lambda _: content(full)).fetch(PRIMARY + "/x.pdf")
        self.assertEqual(result.meta.size, self.limit)
        for response, code in (
            (content(full, b"x", size=1), "SOURCE_TOO_LARGE"),
            (content(PDF, size=self.limit + 1), "SOURCE_TOO_LARGE"),
            (content(PDF, size=1), "SOURCE_LENGTH_MISMATCH"),
            (content(PDF, size=len(PDF) + 1), "SOURCE_LENGTH_MISMATCH"),
            (content(b"not a PDF"), "SOURCE_INVALID_PDF"),
        ):
            with self.subTest(code=code), self.assertRaises(self.error) as error:
                await self.source(lambda _: response).fetch(PRIMARY + "/x.pdf")
            self.assertEqual(error.exception.code, code)
            self.assertTrue(response.is_closed)

    async def test_resume_digest_and_unavailable_signed_links(self):
        expected = hashlib.sha256(PDF).hexdigest()
        with self.assertRaises(self.error) as changed:
            await self.source(lambda _: content(PDF + b"changed")).fetch(PRIMARY + "/x.pdf", expected_digest=expected)
        self.assertEqual(changed.exception.code, "SOURCE_CHANGED")
        with self.assertRaises(self.error) as lost:
            await self.source(lambda _: self.fail("a missing signed link cannot be fetched")).fetch(
                PRIMARY + "/x.pdf", requires_live_link=True)
        self.assertEqual(lost.exception.code, "SOURCE_UNRECOVERABLE")

    async def test_cancel_releases_stream_before_publication(self):
        response = content(PDF[:8], PDF[8:])
        observed = 0

        def check():
            nonlocal observed
            observed += 1
            if observed == 4:
                raise RuntimeError("cancelled")

        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            await self.source(lambda _: response).fetch(PRIMARY + "/x.pdf", check=check)
        self.assertTrue(response.is_closed)
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_describe_targets_and_failed_attempts_record_concatenated_url_without_au_value(self):
        rel = "/NCPC/NCPCFILE/20261014/2026101437800099000002200481/MV7E7NX457UW/2110171217417539584.pdf"
        calls = []

        def fail(request):
            calls.append(str(request.url))
            return httpx.Response(404)

        source = self.source(fail)
        plan = source.describe_targets(rel)
        self.assertEqual(plan["mode"], "relative")
        self.assertEqual([t["role"] for t in plan["targets"]], ["primary", "fallback"])
        self.assertEqual(plan["targets"][0]["url"], PRIMARY + rel)
        self.assertEqual(plan["targets"][0]["queryParams"], ["au"])
        self.assertEqual(plan["targets"][0]["requestUrl"], PRIMARY + rel + "?au=[redacted]")
        self.assertNotIn("primary-secret", repr(plan))
        self.assertNotIn("backup-secret", repr(plan))

        with self.assertRaises(self.error) as exc:
            await source.fetch(rel)
        self.assertEqual(exc.exception.code, "SOURCE_HTTP_ERROR")
        self.assertEqual(exc.exception.http_status, 404)
        self.assertEqual(calls, [PRIMARY + rel + "?au=primary-secret", BACKUP + rel + "?au=backup-secret"])
        self.assertEqual([a.locator for a in exc.exception.attempts], [PRIMARY + rel, BACKUP + rel])
        self.assertEqual([a.http_status for a in exc.exception.attempts], [404, 404])
        self.assertEqual([a.query_params for a in exc.exception.attempts], [("au",), ("au",)])
        self.assertNotIn("primary-secret", repr(exc.exception.attempts))
        self.assertNotIn("backup-secret", repr(exc.exception.attempts))
