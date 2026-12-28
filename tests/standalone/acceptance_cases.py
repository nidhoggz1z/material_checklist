"""Run offline scenarios through the standalone application and its persisted diagnostics."""
import asyncio
from dataclasses import asdict, dataclass
from importlib import import_module
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile
import json
import unittest

import httpx
from fastapi.testclient import TestClient

from checklist.catalog.inventory import index_word
from checklist.catalog.publish import MARKER, manifest_for
from checklist.catalog.select import select
from checklist.diagnostics.export import export
from checklist.domain.directives import resolve
from checklist.domain.ledger import build
from checklist.models.decide import Decisions
from checklist.models.extract import extract
from checklist.sources.ocr import PageText
from checklist.domain.normalize import normalize
from checklist.results.projection import verify

if __package__:
    from .cp_samples import sample
    from .docx_samples import HEADERS, document, grc_document, rule_document
    from .http_fixture import Site, wait_for
    from .xlsx_samples import workbook
    from . import metrics
else:
    from cp_samples import sample
    from docx_samples import HEADERS, document, grc_document, rule_document
    from http_fixture import Site, wait_for
    from xlsx_samples import workbook
    import metrics


def exercise(case, *names):
    """Run prior fixtures with their async runners, cleanups and failure details intact."""
    for name in names:
        module, _, path = name.partition(".")
        module = import_module(f"{__package__ + '.' if __package__ else ''}test_{module}")
        loader = unittest.TestLoader()
        suite = loader.loadTestsFromName(path, module) if path else loader.loadTestsFromModule(module)
        result = suite.run(unittest.TestResult())
        case.assertGreater(result.testsRun, 0, name)
        case.assertFalse(result.skipped, result.skipped)
        case.assertTrue(result.wasSuccessful(), result.errors + result.failures + result.unexpectedSuccesses)


def generic_inventory(case):
    rows = [HEADERS]
    for i, (stage, size) in enumerate((("签约", 26), ("放款", 74)), 1):
        rows.append((str(i), (stage, 4)))
        rows.extend((f"{i}.{j}", f"样例{j}", "必须", "", "条款") for j in range(1, size + 1))
    words = [asdict(index_word(name + "材料清单.docx", rule_document(name))) for name in ("甲", "乙")]
    words.append(asdict(index_word("通用材料清单.docx", document(rows))))
    indexes = dict(word=words, grc=[])

    async def no_match(data, validate):
        return {"status": "NO_MATCH"}

    for entry in words[:-1]:
        case.assertEqual(asyncio.run(select(entry["product"], indexes, None)).word, entry)
    picked = asyncio.run(select("丙", indexes, no_match))
    case.assertEqual((picked.product, picked.word["product"]), ("丙", "通用"))
    for stage, size in (("签约", 26), ("放款", 74)):
        case.assertEqual(len(build(picked.word["rules"], normalize({}), stage).expected), size)


def other_product(case):
    text = "乙产品免交证明。本笔适用公共条件。"
    page = PageText.build(1, text, method="text", quality="ok")

    async def ask(batch, data, validate):
        case.assertEqual(data["product"], "甲产品")
        return [dict(scope=scope, name=name, value=True, page=1, quote=quote, negated=False)
                for scope, name, quote in (("乙产品", "免交", "乙产品免交证明"), ("公共", "条件", "本笔适用公共条件"))]

    facts, rejected = asyncio.run(extract([page], "甲产品", None, ask))
    case.assertEqual([f["scope"] for f in facts], ["乙产品", "公共"])
    case.assertEqual(rejected, [])
    waiver = dict(action="WAIVE", object="R1", ref=facts[0]["id"], material="证明", stage="放款", conditions=[])
    active, bad = resolve([waiver], {"R1": {"name": "甲"}}, facts, "放款")
    case.assertEqual((active["R1","证明"]["action"], bad), ("WAIVE", []))


def publish(site, word, *, version="", grc=False):
    root = site.settings.rules_dir
    root.mkdir(exist_ok=True)
    (root / "示例产品材料清单.docx").write_bytes(word)
    # The repository requires a paired GRC, even when the selected product has none.
    product = "示例产品" if grc else "通用"
    if not grc:
        (root / "通用材料清单.docx").write_bytes(rule_document())
    (root / f"{product}GRC材料清单.docx").write_bytes(grc_document("登记" + version))
    phrases = workbook(rows={2: ("P", "条件" + version, "借款人：\n1.1 示例")}) if version else workbook()
    (root / "话术库对应材料.xlsx").write_bytes(phrases)
    (root / MARKER).write_text(json.dumps(manifest_for(root)), encoding="utf-8")


def switch_versions(case):
    site = Site(case.root)
    publish(site, rule_document("证明A"), version="A", grc=True)
    app = site.app()
    with TestClient(app) as client:
        rt = app.state.runtime
        versions = [rt.rule_version]
        try:
            for version in "AB":
                if version == "B":
                    publish(site, rule_document("证明B"), version="B", grc=True)
                    wait_for(lambda: rt.rule_version != versions[0])
                    versions.append(rt.rule_version)
                body = sample(taskId=version, bsnEvtId=version, prcsStage="签约、放款", cstNm="甲")
                case.assertEqual(client.post("/api/v1/tasks", json=body).status_code, 200)
                wait_for(lambda: site.downloads == len(versions))
        finally:
            site.wait_images.set()
        wait_for(lambda: len(site.callbacks) == 2)
        with rt.db.read() as conn:
            tasks = conn.execute("SELECT * FROM submissions ORDER BY seq").fetchall()
        case.assertEqual(len(tasks), 2)
        for task, version in zip(tasks, versions):
            snapshot = rt.diagnostics.snapshot(task["generation_id"])
            docs = snapshot.documents
            case.assertEqual((task["version"], snapshot.manifest["ruleVersion"],
                              docs["request/binding.json"]["version"]), (version,) * 3)
            suffix = task["task_id"]
            case.assertEqual([i["name"] for i in docs["rounds/01/result.json"]["items"]],
                             ["证明" + suffix, "登记" + suffix])
            request = docs["rounds/01/calls/phrase_match/0/1/request.json"]
            data = json.loads(request["body"]["messages"][1]["content"])
            case.assertEqual(data["phraseLibrary"][0]["phrase"], "条件" + suffix)


@dataclass
class Run:
    task: dict
    indexes: dict
    docs: dict
    calls: list
    deliveries: list
    points: list
    body: dict
    word_batches: list

    @property
    def rows(self):
        return json.loads(self.body["paramsJson"])

    @property
    def last(self):
        return self.docs[f"rounds/{self.task['round']:02d}/result.json"]

    def metrics(self):
        return metrics.measure(self)


def service(case, sizes, *, gap=False, contracts=False, combined=False,
            omitted=False, malformed=False, statuses=(200,)):
    site = Site(case.root)
    site.wait_images.set()
    body = sample(cstNm="甲公司")
    if contracts or combined:
        body["subcontractInfoList"] = [dict(gnrNm="乙公司", gnrId="G", subcontractNum=str(i))
                                       for i in (1, 2)]
    if combined:
        body["prcsStage"] = "签约、放款"
        rows = [HEADERS, ("1", ("签约", 4)), ("1.1", "从合同证明", "必须", "由批复判断", "依据"),
                ("2", ("放款", 4)), ("2.1", "放款证明", "必须", "由批复判断", "依据")]
        publish(site, document(rows), grc=True)
    else:
        rows = [HEADERS, ("1", ("签约", 4)), ("1.1", "签约证明", "必须", "", "依据"),
                ("2", ("放款", 4))]
        if not omitted:  # The missing-decision fixture contains only unconditional mandatory rows.
            rows.append(("2.1", "审核", "核查项", "", "依据"))
        count = 1 if contracts else max(1, max(sizes, default=0))
        titles = ["从合同证明"] if contracts else [f"证明{i}" for i in range(count)]
        if gap:
            titles.append("待核查证明")
        rows.extend((f"2.{i}", title, "必须", "" if omitted else "由批复判断", "依据") for i, title in enumerate(titles, 2))
        publish(site, document(rows))

    batches, sent = [], []

    async def model(request):
        if not request.url.path.endswith("/word_decide") or combined:
            return await site.model(request)
        messages = json.loads(request.content)["messages"]
        if malformed:
            answer = {}
        else:
            items = json.loads(messages[1]["content"])["items"]
            keys = [i["key"] for i in items]
            batches.append(keys)
            answer = []
            kept = 0
            for i, key in enumerate(keys):
                # Multiple Word batches can belong to one generation round.
                round_index = min(len(batches), len(sizes)) - 1
                if gap and round_index == len(sizes)-1 and items[i]["rule"]["name"] == "待核查证明":
                    continue
                keep = items[i]["rule"]["name"] != "审核" and kept < sizes[round_index]
                kept += int(keep)
                answer.append(dict(key=key, action="KEEP" if keep else "EXCLUDE",
                                   refs=[key[2]], reason="合成判断"))
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                                                      "message": {"content": json.dumps(answer)}}]})

    async def callback(request):
        sent.append(request.content)
        status = statuses[len(sent) - 1]
        if status is None:
            raise httpx.ReadTimeout("offline timeout")
        return httpx.Response(status, json={"error": "ignored"})

    if omitted:
        # Inject an empty decision at the boundary before deterministic reconciliation.
        case.enterContext(patch("checklist.pipeline.round.decide", return_value=Decisions()))
    site.transports.update(model=httpx.MockTransport(model), cp=httpx.MockTransport(callback))
    app = site.app()
    with TestClient(app) as client:
        rt = app.state.runtime
        case.assertEqual(client.post("/api/v1/tasks", json=body).status_code, 200)
        with rt.db.read() as conn:
            gid = conn.execute("SELECT generation_id FROM submissions").fetchone()[0]
        wait_for(lambda: len(sent) == len(statuses))
        event = rt.log.path(gid) / "deliveries" / str(len(statuses)) / "event.json"
        wait_for(event.exists)
        with rt.db.read() as conn:
            task, = conn.execute("SELECT * FROM submissions")
            box, = conn.execute("SELECT * FROM outbox")
            calls = list(map(dict, conn.execute("SELECT * FROM calls ORDER BY round,stage,batch,call_no")))
            deliveries = list(map(dict, conn.execute("SELECT * FROM deliveries ORDER BY send_no")))
            points = list(map(dict, conn.execute("SELECT * FROM checkpoints")))
        case.assertEqual((box["state"], box["payload_ref"]), ("SENT", task["terminal_ref"]))
        case.assertEqual([d["http_code"] for d in deliveries], list(statuses))
        case.assertEqual(sent, [sent[0]] * len(statuses))
        snapshot = rt.diagnostics.snapshot(gid)
        case.assertTrue(snapshot.manifest["detailed"])
        if None in statuses:
            with ZipFile(BytesIO(b"".join(export(rt.diagnostics, gid)))) as archive:
                report = archive.read("execution_report.md").decode()
                case.assertIn("DELIVERY_UNKNOWN", report)
                case.assertIn(task["reason"], report)
                error, = [json.loads(archive.read(k)) for k in archive.namelist() if k.startswith("errors/")]
                for key in ("chain", "direct_cause", "suggestion", "outcome"):
                    case.assertTrue(error[key])
                contents = b"".join(archive.read(k) for k in archive.namelist())
                case.assertNotIn(b"offline-model-key", contents)
                case.assertNotIn(b"%PDF", contents)
        case.assertEqual(snapshot.documents["final/callback.json"], json.loads(sent[0]))
        run = Run(dict(task), rt.rules.load(task["version"]).indexes, snapshot.documents,
                  calls, deliveries, points, json.loads(sent[0]), batches)

    success = bool(sizes and sizes[-1])
    case.assertEqual(task["state"], "DONE" if success else "FAILED")
    case.assertIs(type(run.body["taskStCd"]), int)
    case.assertEqual(run.body["taskStCd"], 1 if success else 2)
    case.assertEqual(bool(run.body["errorMsg"]), not success)
    case.assertEqual(task["round"], len(sizes) or 1)
    case.assertEqual([c["round"] for c in calls if c["stage"] == "approval_facts"],
                     list(range(1, task["round"] + 1)))
    case.assertEqual([c["round"] for c in calls if c["purpose"] == "FOLLOWUP"],
                     [len(sizes)] if gap else [])
    for number, size in enumerate(sizes, 1):
        projection = run.docs[f"rounds/{number:02d}/result.json"]["projection"]
        verify(projection)
        case.assertEqual(len(projection["rows"]), size)
    case.assertEqual(run.rows, run.last["projection"]["rows"] if sizes else [])
    if combined:
        case.assertEqual([item["stage"] for item in run.last["items"]], ["签约"] * 2 + ["放款"] * 2)
    result = run.metrics()
    if malformed:
        case.assertEqual((result.rules.covered, result.rules.total), (0, 5))
    else:
        case.assertEqual(result.rules.covered, result.rules.total)
    for metric in (result.outputs, result.stages):
        case.assertEqual(metric.covered, metric.total, metric)
    return run
