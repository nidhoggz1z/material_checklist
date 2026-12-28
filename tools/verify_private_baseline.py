"""Offline inventory and recorded case checks. Only print aggregate evidence."""
import argparse
import asyncio
import json
from collections import Counter
from itertools import zip_longest
from pathlib import Path
from tempfile import TemporaryDirectory

from checklist.catalog.publish import _build_indexes, _from_directory
from checklist.catalog.select import select
from checklist.catalog.versions import PARSER_VERSION, _version
from checklist.cli.test_run import test_run
from checklist.domain.scope import stages
from checklist.settings import Settings


def differences(expected, actual):
    return [i for i, (a, b) in enumerate(zip_longest(expected, actual, fillvalue=object()), 1)
            if a != b]


def public(report):
    return {k: report[k] for k in ("status", "counts", "exact", "paired", "fixed", "cases")
            if k in report}


async def replay_cases(root, cases, version):
    errors = {}
    with TemporaryDirectory() as tmp:
        settings = Settings.from_env({}, root=tmp)
        for folder in cases:
            result = await test_run(settings, request=folder / "request.json", text=folder / "approval.txt",
                                    responses=folder / "responses.json", rules_dir=root, output=tmp)
            expected = json.loads((folder / "expected.json").read_text(encoding="utf8"))
            body = result["simulatedCallback"]
            if result["ruleVersion"] != version or not body or body["taskStCd"] != 1 or not expected:
                errors[folder.name] = "INVALID_CASE"
                continue
            delta = differences(expected, json.loads(body["paramsJson"]))
            if delta:
                errors[folder.name] = delta
    return errors


async def inspect(root, products=None, cases=None):
    if not root.is_dir():
        return {"status": "NOT_RUN"}
    manifest, raw = _from_directory(root.absolute())
    if not raw:
        return {"status": "NOT_RUN"}
    indexes = _build_indexes(raw)
    words = {r["product"]: r for r in indexes["word"]}
    generic = words.pop("通用", None)
    grc = {r["product"]: r for r in indexes["grc"]}
    totals = Counter()
    for rule in generic["rules"] if generic else []:
        if rule["groups"]:
            totals.update(stages(rule["groups"][0]["title"]))
    counts = [len(words), int(bool(generic)), len(grc), int(bool(indexes["phrases"])),
              totals["签约"], totals["放款"]]
    expected = set(products) if products is not None else set(words)
    version = _version(manifest, PARSER_VERSION)
    report = dict(status="FAIL", version=version, counts=counts, missing=sorted(expected - words.keys()),
                  extra=sorted(words.keys() - expected), unpaired=sorted(grc.keys() - words.keys()),
                  exact=0, paired=0, fixed=0, cases="NOT_RUN")

    async def unexpected(*args):
        raise ValueError("Exact product used semantic matching")

    for name, word in words.items():
        chosen = await select(name, indexes, unexpected)
        if chosen.word == word and chosen.grc == grc.get(name):
            report["exact"] += 1
            report["paired"] += int(chosen.grc is not None)

    if not words or not generic:
        return report

    async def fixed(data, validate):
        if any(row["name"] == "通用" for row in data["candidates"]):
            raise ValueError("Generic product leaked into candidates")
        return next(answers)

    answers = iter([{"status": "MATCH", "key": "W0" if indexes["word"][0] != generic else "W1"},
                    {"status": "NO_MATCH"}, {"status": "MATCH", "key": "unknown"}])
    probe = "__baseline_unlisted__"
    alias = await select(probe, indexes, fixed)
    fallback = await select(probe, indexes, fixed)
    report["fixed"] += int(alias.alias == next(iter(words)) and alias.product == probe)
    report["fixed"] += int(fallback.word == generic and fallback.product == probe)
    try:
        await select(probe, indexes, fixed)
    except ValueError:
        report["fixed"] += 1
    if cases:
        report["differences"] = await replay_cases(root, cases, version)
        report["cases"] = "FAIL" if report["differences"] else "PASS"
    if (counts == [75, 1, 26, 1, 26, 74] and report["exact"] == 75 and report["fixed"] == 3
            and not report["missing"] and not report["extra"] and report["cases"] != "FAIL"):
        report["status"] = "PASS"
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--products", type=Path)
    parser.add_argument("--case", action="append", type=Path)
    parser.add_argument("--private-report", type=Path)
    args = parser.parse_args()
    try:
        products = json.loads(args.products.read_text(encoding="utf8")) if args.products else None
        report = asyncio.run(inspect(args.root, products, args.case))
    except Exception as exc:
        report = {"status": "FAIL", "error": type(exc).__name__, "detail": str(exc)}
    if args.private_report:
        with args.private_report.open("x", encoding="utf8") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
    print(json.dumps(public(report)))
    return {"PASS": 0, "NOT_RUN": 2, "FAIL": 1}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
