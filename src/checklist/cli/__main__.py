
"""Local test, replay and diagnostic tools for the standalone gateway."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sqlite3
import sys

from checklist.catalog.versions import PublicationError
from checklist.jobs.db import DatabaseVersionError
from checklist.models.profiles import NODES
from checklist.runtime_config import model_configuration
from checklist.settings import Settings
from checklist.sources.pages import PageReadError

from .diagnose import diagnose
from .replay import ReplayUnavailable, read_history, replay
from .test_run import read_pdf, test_run


def _model(parser):
    parser.add_argument("--model", choices=("recorded", "live"), default="recorded")
    parser.add_argument("--output", type=Path, help="Parent directory for isolated results")


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    ocr = commands.add_parser("ocr", help="Recognize one PDF without checklist generation or callbacks")
    ocr.add_argument("--pdf", required=True, type=Path)
    ocr.add_argument("--output", required=True, type=Path)
    local = commands.add_parser("test", help="Run with a local request and approval source")
    local.add_argument("--request", required=True, type=Path)
    source = local.add_mutually_exclusive_group(required=True)
    source.add_argument("--text", type=Path)
    source.add_argument("--pdf", type=Path)
    local.add_argument("--ocr-pages", type=Path)
    local.add_argument("--responses", type=Path)
    local.add_argument("--rules", type=Path)
    _model(local)
    rerun = commands.add_parser("replay", help="Reproduce a stored generation")
    rerun.add_argument("--generation", required=True)
    rerun.add_argument("--from", dest="from_stage", choices=("approval", *NODES))
    rerun.add_argument("--pdf", type=Path)
    rerun.add_argument("--ocr-pages", type=Path)
    _model(rerun)
    bundle = commands.add_parser("diagnose", help="Export one generation to a local ZIP file")
    bundle.add_argument("--generation", required=True)
    bundle.add_argument("--output", type=Path, required=True)
    return parser


def main(argv=None):
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        settings = Settings.from_env()
        if args.command == "diagnose":
            path = diagnose(settings, args.generation, args.output)
            print(path)
            return 0
        output = args.output or settings.data_dir / "replays"
        if settings.ocr_backend == "mineru" and args.pdf and not getattr(args, "ocr_pages", None):
            print("MinerU OCR sends each PDF page to the configured endpoint.", file=sys.stderr)
        if args.command == "ocr":
            if output.exists():
                parser.error("Choose an unused output file for the OCR result")
            pages = read_pdf(args.pdf, settings=settings)
            output.parent.mkdir(parents=True, exist_ok=True)
            with output.open("x", encoding="utf-8") as stream:
                json.dump([dict(page_no=p.page_no, text=p.text) for p in pages], stream, ensure_ascii=False, indent=2)
            print(json.dumps({"backend": settings.ocr_backend, "pages": len(pages)}))
            return 0
        if args.model == "live":
            profiles, _ = model_configuration(settings, os.environ)
            selected = NODES[NODES.index(args.from_stage):] if getattr(args, "from_stage", None) in NODES else NODES
            endpoints = ", ".join(sorted({profiles[node].endpoint for node in selected}))
            print(f"Live {settings.model_kind} model calls to {endpoints}. "
                  "Selected nodes receive required approval, rule and business fields. Model calls may be billed.",
                  file=sys.stderr)
        if args.command == "test":
            result = asyncio.run(test_run(settings, request=args.request, text=args.text, pdf=args.pdf,
                                          ocr_pages=args.ocr_pages, responses=args.responses, rules_dir=args.rules,
                                          model=args.model, output=output))
        else:
            original = read_history(settings, args.generation)
            result = asyncio.run(replay(settings, original, model=args.model, from_stage=args.from_stage,
                                        pdf=args.pdf, ocr_pages=args.ocr_pages, output=output))
        summary = {key: result[key] for key in ("replayId", "state", "mode", "calls")}
        if "comparison" in result:
            summary["equal"] = result["comparison"]["equal"]
        print(json.dumps(summary, ensure_ascii=False))
        return 0 if result["state"] == "DONE" else 1
    except (DatabaseVersionError, KeyError, OSError, PageReadError, PublicationError,
            ReplayUnavailable, sqlite3.Error, ValueError) as exc:
        detail = str(exc) if isinstance(exc, (DatabaseVersionError, PageReadError, ReplayUnavailable)) else type(exc).__name__
        print(detail, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
