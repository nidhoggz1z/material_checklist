"""Render PDF pages in memory and checkpoint only complete OCR results."""
import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, nullcontext
from hashlib import sha256
import logging
import math

import pypdfium2 as pdfium
import pypdfium2.raw as raw
from pdf_reader import _pdfium_lock, _png

from checklist.diagnostics.errors import ProcessingFailure
from checklist.jobs.checkpoints import Checkpoints
from checklist.jobs.queue import JobControl

from .download import DownloadStage
from .ocr import OcrProvider, PageText, no_check, readable_text


_LOGGER = logging.getLogger(__name__)


class PageReadError(ProcessingFailure):
    def __init__(self, code: str, pages: tuple[int, ...] = ()):
        message = "批复影像需要文字识别" if code == "OCR_REQUIRED" else "批复影像正文无法读取"
        if code.startswith("MINERU_"):
            message = "批复影像识别服务调用失败"
        if pages:
            message += "，页码 " + "、".join(map(str, pages))
        super().__init__(code, message)
        self.pages = pages


@contextmanager
def _pdfium(check):
    while not _pdfium_lock.acquire(timeout=.05):
        check()
    try:
        check()
        yield
    finally:
        _pdfium_lock.release()


class PageReader:
    def __init__(self, ocr: OcrProvider | None = None):
        self.ocr = ocr

    def read(self, pdf: bytes, *, check: Callable[[], None] = no_check) -> tuple[PageText, ...]:
        document = None
        try:
            with _pdfium(check):
                handle = raw.FPDF_LoadMemDocument64(pdf, len(pdf), None)
                if not handle:
                    raise PageReadError("PDF_PARSE_FAILED")
                document = pdfium.PdfDocument(handle)
                page_count = len(document)
                if page_count < 1:
                    raise PageReadError("PDF_EMPTY")

            if self.ocr is not None:
                try:
                    self.ocr.validate_source(sha256(pdf).hexdigest(), page_count)
                except ValueError:
                    raise PageReadError("OCR_INVALID") from None

            def recognize(number):
                check()
                try:
                    with _pdfium(check):
                        image = self._render(document, number)
                except (pdfium.PdfiumError, OverflowError):
                    _LOGGER.warning("PDF render failed (page %d)", number)
                    return None
                try:
                    return None if self.ocr is None else self.ocr.recognize(number, image, check=check)
                except ValueError:
                    raise PageReadError("OCR_INVALID", (number,)) from None
                finally:
                    del image

            pages, missing = [], []
            workers = min(page_count, getattr(self.ocr, "page_workers", 1))
            with ThreadPoolExecutor(max_workers=workers) if workers > 1 else nullcontext() as pool:
                for first in range(1, page_count + 1, workers):
                    batch = range(first, min(first + workers, page_count + 1))
                    results = pool.map(recognize, batch) if pool else map(recognize, batch)
                    for number, result in zip(batch, results):
                        check()
                        if result is None:
                            missing.append(number)
                        elif not isinstance(result, PageText) or result.page_no != number or not readable_text(result.text):
                            raise PageReadError("OCR_INVALID", (number,))
                        else:
                            pages.append(result)
            if missing:
                raise PageReadError("OCR_REQUIRED", tuple(missing))
            return tuple(pages)
        except (pdfium.PdfiumError, OverflowError):
            raise PageReadError("PDF_READ_FAILED") from None
        finally:
            if document is not None:
                with _pdfium_lock:
                    document.close()

    @staticmethod
    def _render(document, number: int) -> bytes:
        with closing(document[number - 1]) as page:
            extent = max(page.get_size())
            if not math.isfinite(extent) or extent <= 0:
                raise pdfium.PdfiumError("Invalid page dimensions")
            with closing(page.render(scale=min(3.0, 2480 / extent), force_bitmap_format=raw.FPDFBitmap_BGR,
                                     rev_byteorder=True)) as bitmap:
                return _png(bitmap)


class PageStage:
    def __init__(self, download: DownloadStage, reader: PageReader, checkpoints: Checkpoints):
        self.download = download
        self.reader = reader
        self.checkpoints = checkpoints

    async def run(self, job: JobControl) -> tuple[PageText, ...]:
        claim = job.claim
        key = (claim.generation_id, 0, "approval", "pages")
        job.check()
        try:
            records = self.checkpoints.load(*key)
        except KeyError:
            pass
        else:
            return tuple(PageText.from_record(record) for record in records)
        source = await self.download.run(job)
        reader = asyncio.create_task(asyncio.to_thread(self.reader.read, source.pdf, check=job.check))
        try:
            pages = await asyncio.shield(reader)
        except asyncio.CancelledError:
            job.cancelled.set()
            await asyncio.gather(reader, return_exceptions=True)
            raise
        job.check()
        self.checkpoints.save(*key, "pages", [page.record() for page in pages],
                              processing_round=claim.round_number)
        return pages
