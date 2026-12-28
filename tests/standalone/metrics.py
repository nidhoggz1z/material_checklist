"""O5 denominators come from the frozen inventory, CP instances and SQLite schedule."""
from collections import defaultdict
from dataclasses import dataclass

from checklist.diagnostics.json_view import readable
from checklist.domain.ledger import build
from checklist.results.owners import targets


@dataclass(frozen=True)
class Coverage:
    covered: int
    total: int

    @property
    def rate(self):
        return self.covered / self.total if self.total else None


@dataclass
class Report:
    rules: Coverage
    outputs: Coverage
    stages: Coverage
    gaps: int


def coverage(checks):
    checks = list(checks)
    return Coverage(sum(bool(value) for value in checks), len(checks))


def rule_checks(rules, phrases, report, stage):
    # Reconstruct every expected object from the index, never from the answers.
    book = build(rules, report["graph"], stage)
    expected = defaultdict(list)
    for key in book.expected:
        expected[key[0]].append(key)
    answers = {tuple(a["key"]): a for a in report["audit"]}
    reasons = defaultdict(list)
    for row in report["decisions"]["rows"]:
        reasons[tuple(row["key"])].append(row)
    traces = {(t["key"], t["object"]) for t in report["trace"]
              if t["status"] in ("OUTPUT", "MERGED")}

    def recorded(key):
        row = answers.get(key)
        if not row:
            return False
        result = row.get("after")
        if result == "MISSING":
            return row.get("asked") and row.get("before") == "MISSING"
        if result == "KEEP" and (key[0], key[2]) not in traces:
            return False
        return result in {"KEEP", "EXCLUDE", "WAIVED", "UNKNOWN"} and (
            row.get("predicate") == result or row.get("directive") or
            any(r.get("reason") and r["action"] == result for r in reasons[key] + row["followup"]))

    for rule in rules:
        key = rule["key"]
        if key in book.excluded:
            yield report["excluded"].get(key) == book.excluded[key]
        else:
            yield bool(expected[key]) and all(recorded(k) for k in expected[key])
    for phrase in phrases:
        yield report["phrases"].get(phrase["key"]) in {"HIT", "NO_MATCH"}


def output_checks(rows, report, rules):
    indexed = {(r["source"], r["key"]) for r in rules}
    objects = targets(report["graph"])
    kept = {(a["key"][0], a["key"][2]) for a in report["audit"] if a["after"] == "KEEP"}
    traces = {(t["displayIndex"], t["key"], t["object"]) for t in report["trace"]
              if t["status"] in ("OUTPUT", "MERGED")}
    items = {item["displayIndex"]: item for item in report["items"]}

    def linked(source, index):
        key, obj = source.get("key"), source.get("object")
        if (index, key, obj) not in traces or not objects.get(obj, {}).get("path"):
            return False
        if source.get("source") in ("APPROVAL", "PHRASE"):
            return bool(source.get("evidence", {}).get("quote"))
        return (source.get("source"), key) in indexed and (key, obj) in kept

    for index, row in enumerate(rows, 1):
        item = items.get(index, {})
        sources = item.get("sources")
        yield (sources and item.get("materialName") == row["materialName"]
               and item.get("materialOwner") == row.get("materialOwner")
               and item["object"] == sources[0]["object"]
               and all(linked(source, index) for source in sources))


def stage_checks(run):
    docs, task = run.docs, run.task
    generation = task["generation_id"]
    checkpoints = {(p["stage"], p["round"]): p for p in run.points}
    previous = task["started_at"]
    inputs = docs.get("request/normalized.json")
    stages = [("runtime", 0, "request/binding.json"), ("download", 0, "approval/download.json"),
              ("approval", 0, "approval/pages.json")]
    stages.extend(("round", n, f"rounds/{n:02d}/result.json") for n in range(1, task["round"] + 1))
    for stage, number, path in stages:
        point = checkpoints.get((stage, number))
        if not point and stage == "round" and task["state"] == "FAILED":
            yield inputs and any(k.startswith("errors/") and e.get("generationId") == generation
                                 and e.get("round") == number and e.get("code") == task["reason"]
                                 and e.get("timestamp", 0) >= previous and e.get("chain")
                                 for k, e in docs.items())
            continue
        yield (point and inputs and docs.get(path) and point["generation_id"] == generation
               and point["artifact_ref"] and point["digest"] and point["updated_at"] >= previous)
        inputs = docs.get(path)
        if point:
            previous = point["updated_at"]

    for call in run.calls:
        path = "rounds/{round:02d}/calls/{stage}/{batch}/{call_no}".format(**call)
        event = docs.get(path + "/event.json", {})
        request = docs.get(path + "/request.json")
        response = docs.get(path + "/response.json")
        timing = {k: call[k] for k in ("purpose", "state", "elapsed_ms", "error_code")}
        yield (docs.get(path + "/timing.json") == timing
               and call["request_ref"] and request and event.get("request") == readable(request)
               and event.get("generationId") == generation and event.get("outcome") == call["state"]
               and event.get("callNo") == call["call_no"] and event.get("batch") == call["batch"]
               and event.get("round") == call["round"] and event.get("stage") == call["stage"]
               and call["elapsed_ms"] is not None and event.get("elapsedMs") == call["elapsed_ms"]
               and ((call["response_ref"] and response and event.get("response") == readable(response))
                    or (not event.get("hasResponse") and call["error_code"])))
    for delivery in run.deliveries:
        path = f"deliveries/{delivery['send_no']}/event.json"
        event = docs.get(path, {})
        detail = event.get("delivery", {})
        yield (docs.get(f"deliveries/{delivery['send_no']}/timing.json") == delivery
               and event.get("request") == readable(run.body) and detail.get("generation_id") == generation
               and detail.get("status") == delivery["status"]
               and detail.get("started_at") == delivery["started_at"]
               and detail.get("finished_at") == delivery["finished_at"] and delivery["finished_at"] is not None
               and detail.get("error") == delivery["error"]
               and (delivery["error"] or (event.get("response") or {}).get("status") == delivery["http_code"]))


def measure(run):
    cp = run.docs["request/normalized.json"]
    # All S32 service scenarios select a CP product by exact name.
    rules = [r for source in ("word", "grc") for entry in run.indexes[source]
             if entry["product"] == cp["aspdNm"] for r in entry["rules"]]
    phrases = run.indexes["phrases"]["rows"]
    checks, gaps = [], 0
    for number in range(1, run.task["round"] + 1):
        report = run.docs.get(f"rounds/{number:02d}/result.json")
        if report is None:
            checks.extend([False] * (len(rules) + len(phrases)))
            continue
        checks.extend(rule_checks(rules, phrases, report, cp["prcsStage"]))
        gaps += sum(a["after"] == "MISSING" for a in report["audit"])
    outputs = coverage(output_checks(run.rows, run.last, rules)) if run.rows else Coverage(0, 0)
    return Report(coverage(checks), outputs, coverage(stage_checks(run)), gaps)
