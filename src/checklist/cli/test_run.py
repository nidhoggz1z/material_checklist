
"""Run the standalone generator against explicit local files."""
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path

from checklist.api.contracts import AcceptedInput
from checklist.api.validation import validate_input
from checklist.models.profiles import NODES
from checklist.runtime_config import ALGORITHM_VERSION, model_configuration
from checklist.sources.download import MAX_PDF_BYTES
from checklist.sources.mineru import create_ocr
from checklist.sources.ocr import MockOcrProvider, OcrUnavailable, PageText, readable_text
from checklist.sources.pages import PageReader

from .replay import ReplayUnavailable, _frozen_settings, _profiles, execute


def read_pdf(pdf, ocr_pages=None, *, settings, expected=None, env=None):
    with Path(pdf).open("rb") as stream:
        data = stream.read(MAX_PDF_BYTES + 1)
    if len(data) > MAX_PDF_BYTES:
        raise ReplayUnavailable("PDF exceeds the 10 MiB limit")
    digest = sha256(data).hexdigest()
    if expected and digest != expected:
        raise ReplayUnavailable("PDF digest does not match the original approval image")
    if ocr_pages is not None:
        fixture = json.loads(Path(ocr_pages).read_text(encoding="utf-8"))
        ocr = MockOcrProvider(fixture["digest"], fixture["pageCount"],
                              {int(k): v for k, v in fixture["pages"].items()})
    else:
        ocr = create_ocr(settings, env)
        try:
            ocr.prepare()
        except OcrUnavailable as exc:
            raise ReplayUnavailable(str(exc)) from None
    return PageReader(ocr).read(data)


def _fixture(path):
    path = Path(path)
    file = path / "responses.json" if path.is_dir() else path
    try:
        value = json.loads(file.read_text(encoding="utf-8"))
        if value["schemaVersion"] != 1 or not isinstance(value["records"], list):
            raise ValueError("Unexpected fixture schema")
        return value
    except (OSError, ValueError, KeyError, TypeError):
        raise ReplayUnavailable("Unreadable recorded responses fixture") from None


async def test_run(settings, *, request, output, text=None, pdf=None, ocr_pages=None, responses=None,
                   model="recorded", rules_dir=None, env=None, transport=None):
    env = os.environ if env is None else env
    if (pdf is None) == (text is None) or (ocr_pages is not None and pdf is None):
        raise ReplayUnavailable("Choose exactly one approval source: text or PDF")
    if model not in {"recorded", "live"} or (model == "live" and responses is not None):
        raise ReplayUnavailable("Choose either recorded responses or an explicit live model")
    if model == "recorded" and responses is None:
        raise ReplayUnavailable("Recorded mode requires a responses fixture")
    accepted = validate_input("application/json", Path(request).read_bytes())
    if not isinstance(accepted, AcceptedInput):
        raise ReplayUnavailable("Invalid local CP request")
    if pdf:
        pages = read_pdf(pdf, ocr_pages, settings=settings, env=env)
    else:
        contents = Path(text).read_text(encoding="utf-8")
        if not readable_text(contents):
            raise ReplayUnavailable("Approval text is not readable")
        pages = (PageText.build(1, contents, method="TEXT", quality="PROVIDED"),)
    key = None
    if model == "live":
        profiles, key = model_configuration(settings, env)
        records, live_nodes = [], set(NODES)
        settings = replace(settings, detailed_logs=True)
    else:
        fixture = _fixture(responses)
        if fixture["configuration"].get("algorithmVersion") != ALGORITHM_VERSION:
            raise ReplayUnavailable("Recorded fixtures require the original algorithm version")
        profiles = _profiles(fixture["configuration"])
        settings = _frozen_settings(settings, fixture["configuration"])
        records, live_nodes = fixture["records"], set()
    return await execute(settings, accepted, pages, output=output, model=model, profiles=profiles,
                         records=records, live_nodes=live_nodes, key=key, transport=transport,
                         rules_dir=rules_dir or settings.rules_dir)
