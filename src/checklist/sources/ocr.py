"""Per-page OCR port and offline injected text provider."""
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import logging
import math
import os
from queue import Empty, LifoQueue
import re
from typing import Protocol
import unicodedata


Bounds = tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class TableCell:
    text: str
    bounds: Bounds


@dataclass(frozen=True, slots=True)
class PageTable:
    bounds: Bounds
    rows: tuple[tuple[TableCell, ...], ...]


def readable_text(text: str) -> bool:
    return (any(char.isalnum() for char in text)
            and not any(char == "\ufffd" or unicodedata.category(char) == "Co"
                        or (unicodedata.category(char) == "Cc" and not char.isspace()) for char in text))


@dataclass(frozen=True, slots=True)
class PageText:
    page_no: int
    text: str
    tables: tuple[PageTable, ...]
    method: str
    quality: str
    digest: str

    # Only historical checkpoints can contain tables. New OCR stores text alone.
    def record(self):
        record = asdict(self)
        if not self.tables:
            del record["tables"]
        return record

    def _coordinates(self):
        pieces = []
        references = []
        for match in re.finditer(r"\s+|\S", self.text):
            if match[0].isspace():
                if not pieces or match.end() == len(self.text):
                    continue
                pieces.append(" ")
            else:
                pieces.append(match[0])
            references.append(match.span())
        return "".join(pieces), tuple(references)

    @property
    def normalized(self):
        return self._coordinates()[0]

    @property
    def reference_map(self):
        return self._coordinates()[1]

    @classmethod
    def build(cls, page_no: int, text: str, *, method: str, quality: str,
              tables: tuple[PageTable, ...] = ()) -> "PageText":
        material = json.dumps([page_no, text, [asdict(table) for table in tables]],
                              ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        return cls(page_no, text, tables, method, quality, sha256(material.encode("utf-8")).hexdigest())

    @classmethod
    def from_record(cls, record: dict) -> "PageText":
        tables = tuple(PageTable(tuple(table["bounds"]),
                                 tuple(tuple(TableCell(cell["text"], tuple(cell["bounds"])) for cell in row)
                                       for row in table["rows"]))
                       for table in record.get("tables", ()))
        return cls(record["page_no"], record["text"], tables, record["method"], record["quality"],
                   record["digest"])


def no_check() -> None:
    pass


class OcrProvider(Protocol):
    def validate_source(self, digest: str, page_count: int) -> None: ...
    def recognize(self, page_no: int, image_bytes: bytes, *, check: Callable[[], None] = no_check) -> PageText | None: ...


class MockOcrProvider:
    def __init__(self, digest: str, page_count: int, results: Mapping[int, str | PageText]):
        self.digest = digest
        self.page_count = page_count
        self.results = dict(results)

    def validate_source(self, digest: str, page_count: int) -> None:
        if digest != self.digest or page_count != self.page_count:
            raise ValueError("OCR fixture does not match the approval source")
        if any(type(page) is not int or not 1 <= page <= page_count for page in self.results):
            raise ValueError("OCR fixture contains a page outside the document")

    def recognize(self, page_no: int, image_bytes: bytes, *, check: Callable[[], None] = no_check) -> PageText | None:
        check()
        result = self.results.get(page_no)
        if isinstance(result, PageText):
            return PageText.build(result.page_no, result.text, method="MOCK_OCR", quality="INJECTED",
                                  tables=result.tables)
        if result is None:
            return None
        if not isinstance(result, str):
            raise ValueError("OCR fixture requires page text")
        return PageText.build(page_no, result, method="MOCK_OCR", quality="INJECTED")


_LOGGER = logging.getLogger(__name__)
DETECTION_MODEL = "PP-OCRv5_mobile_det"
RECOGNITION_MODELS = {"ch": "PP-OCRv5_mobile_rec", "en": "en_PP-OCRv5_mobile_rec"}
MODEL_FILES = ("inference.json", "inference.pdiparams", "inference.yml")


class OcrUnavailable(RuntimeError):
    """The local OCR runtime cannot load its configured models."""


def _local_engine(settings):
    recognition = RECOGNITION_MODELS[settings.ocr_language]
    detection_dir = settings.ocr_model_dir / DETECTION_MODEL
    recognition_dir = settings.ocr_model_dir / recognition
    for directory in (detection_dir, recognition_dir):
        if any(not (directory / name).is_file() for name in MODEL_FILES):
            raise OcrUnavailable(f"Missing local OCR model files for {directory.name}")

    os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"
    import cv2
    import numpy as np
    from paddleocr import PaddleOCR

    def create_pipeline(accelerated):
        return PaddleOCR(
            text_detection_model_name=DETECTION_MODEL, text_detection_model_dir=str(detection_dir),
            text_recognition_model_name=recognition, text_recognition_model_dir=str(recognition_dir),
            use_doc_orientation_classify=False, use_doc_unwarping=False, use_textline_orientation=False,
            text_rec_score_thresh=0.0, device="cpu", cpu_threads=4 if accelerated else 2,
            enable_mkldnn=accelerated,
        )

    accelerated = True
    try:
        pipeline = create_pipeline(True)
    except Exception as exc:
        _LOGGER.warning("OCR acceleration unavailable (%s), using plain CPU", type(exc).__name__)
        accelerated = False
        pipeline = create_pipeline(False)

    def infer(image):
        nonlocal pipeline, accelerated
        try:
            output, = pipeline.predict(image)
        except Exception as exc:
            if not accelerated:
                raise
            _LOGGER.warning("OCR accelerated inference failed (%s), retrying on CPU", type(exc).__name__)
            accelerated = False
            pipeline = create_pipeline(False)
            output, = pipeline.predict(image)
        return output

    def predict(png):
        image = cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_COLOR)
        return infer(image)

    def confirm(png, cell, threshold):
        # Recheck a bounded crop. A different reading is never a silent correction.
        image = cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_COLOR)
        x, y, right, bottom = map(int, cell.bounds)
        crop = image[max(0, y-4):bottom+4, max(0, x-4):right+4]
        if not crop.size or crop.shape[0] * crop.shape[1] > 500_000:
            return False
        retry = infer(cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC))
        return (list(retry["rec_texts"]) == [cell.text] and len(retry["rec_scores"]) == 1
                and threshold <= float(retry["rec_scores"][0]) <= 1)

    predict.confirm = confirm
    return predict


def _cell(text, polygon) -> TableCell:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Empty OCR fragment")
    xs, ys = zip(*polygon)
    bounds = tuple(map(float, (min(xs), min(ys), max(xs), max(ys))))
    left, top, right, bottom = bounds
    if not all(map(math.isfinite, bounds)) or not (0 <= left < right and 0 <= top < bottom):
        raise ValueError("Bad OCR bounds")
    return TableCell(text, bounds)


class PaddleOcrProvider:
    """One reusable CPU predictor per concurrent inference slot."""

    def __init__(self, settings, *, engine_factory=None):
        self.settings = settings
        self._factory = engine_factory if engine_factory is not None else lambda: _local_engine(settings)
        self._engines = None

    def prepare(self):
        if self._engines is not None:
            return
        engines = LifoQueue(self.settings.ocr_concurrency)
        try:
            for _ in range(self.settings.ocr_concurrency):
                engines.put_nowait(self._factory())
        except OcrUnavailable:
            raise
        except Exception as exc:
            raise OcrUnavailable(f"Local OCR runtime could not initialize ({type(exc).__name__})") from None
        self._engines = engines

    def validate_source(self, digest: str, page_count: int) -> None:
        pass

    def recognize(self, page_no: int, image_bytes: bytes, *, check: Callable[[], None] = no_check) -> PageText | None:
        if self._engines is None:
            raise OcrUnavailable("Local OCR runtime has not been initialized")
        while True:
            check()
            try:
                engine = self._engines.get(timeout=.05)
                break
            except Empty:
                continue
        try:
            check()
            try:
                result = engine(image_bytes)
                fragments = list(zip(result["rec_texts"], result["rec_scores"], strict=True))
                if not fragments:
                    _LOGGER.warning("OCR returned no text (page %d)", page_no)
                    return None
                threshold = self.settings.ocr_min_confidence
                texts, uncertain = [], []
                total_chars = 0
                for index, (text, score) in enumerate(fragments):
                    score = float(score)
                    if not 0 <= score <= 1:
                        raise ValueError("Invalid OCR score")
                    if not text.strip():
                        continue
                    texts.append(text)
                    if any(c.isalnum() for c in text):
                        total_chars += len(text)
                        if score < threshold:
                            uncertain.append((index, text))
                if not total_chars:
                    return None
                confirm = getattr(engine, "confirm", None)
                # Geometry is used only for the existing low-confidence crop check.
                polygons = result.get("rec_polys")
                if confirm and 0 < len(uncertain) <= 5 and polygons is not None and len(polygons) == len(fragments):
                    uncertain = [(i, t) for i, t in uncertain if not confirm(image_bytes, _cell(t, polygons[i]), threshold)]
                quality = "CONFIDENT"
                if uncertain:
                    # Limit both the number and the length of uncertain fragments.
                    critical = any(re.search(r"\d|金额|期限|日期|担保|抵押|质押|保证|免交|不得|无需", t)
                                   for _, t in uncertain)
                    reject = (critical or len(uncertain) * 20 > len(texts)
                              or sum(len(t) for _, t in uncertain) * 20 > total_chars)
                    _LOGGER.warning("OCR page %d: %d uncertain fragments, %s", page_no,
                                    len(uncertain), "rejected" if reject else "review required")
                    if reject:
                        return None
                    quality = "REVIEW"
                text = "\n".join(texts)
                if not readable_text(text):
                    _LOGGER.warning("OCR returned unreadable text (page %d)", page_no)
                    return None
                return PageText.build(page_no, text, method="PADDLE_OCR", quality=quality)
            except Exception as exc:
                _LOGGER.warning("OCR inference failed (page %d, %s)", page_no, type(exc).__name__)
                return None
        finally:
            self._engines.put_nowait(engine)
