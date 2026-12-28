from collections import defaultdict

from checklist.models.decide import bind
from .assets import is_equipment
from .directives import semantic
from .predicates import evaluate


def _review_groups(book, directives):
    groups = defaultdict(list)
    for key, (rule, obj) in book.expected.items():
        condition = rule.get("condition", "").strip()
        if not condition or (obj["key"], semantic(rule.get("name", ""))) in directives:
            continue
        # Compare different materials on one object, or the same equipment rule
        # across models held by the same owner under the same contract.
        group = (rule.get("source"), key[1], tuple(rule.get("directory", ())),
                 rule.get("provide"), condition)
        groups[group, obj["key"]].append(key)
        if obj["kind"] == "asset" and is_equipment(obj["asset"]):
            groups[group, key[0], obj["owner"], obj["contract"], tuple(obj["methods"])].append(key)
    return [(keys, book.expected[keys[0]][1]["kind"] == "asset")
            for keys in groups.values() if len(keys) > 1]


def _conflicts(groups, answers):
    for keys, collateral in groups:
        actions = {answers.get(k) for k in keys}
        # Isolated uncertainty on a different document is not itself a contradiction.
        if {"KEEP", "EXCLUDE"} <= actions or (collateral and "UNKNOWN" in actions
                                              and actions.intersection({"KEEP", "EXCLUDE"})):
            yield from keys


async def reconcile(book, decisions, directives, follow, predicate=evaluate):
    for row in decisions.rows:
        book.answer(tuple(row["key"]), row["action"])
    before = book.answers.copy()
    groups = _review_groups(book, directives)
    reasons = dict.fromkeys(book.missing(), "MISSING_OR_CONFLICT")
    for _, _, data in decisions.batches:
        keys = [tuple(item["key"]) for item in data["items"]]
        if keys and all(before.get(k) == "UNKNOWN" for k in keys):
            reasons.update(dict.fromkeys(keys, "BATCH_UNKNOWN"))
    reasons.update(dict.fromkeys(_conflicts(groups, before), "CONDITION_CONFLICT"))
    asked, replies = set(), {}
    for node, batch, data in decisions.batches:
        missing = [item for item in data["items"] if tuple(item["key"]) in reasons and tuple(item["key"]) not in asked]
        if not missing:
            continue
        asked.update(tuple(item["key"]) for item in missing)
        payload = dict(data, items=missing)
        if any(reasons[tuple(i["key"])] != "MISSING_OR_CONFLICT" for i in missing):
            payload["review"] = ("首轮整批不确定或同条件判断不一致。复核适用时点、主体及押品，"
                                 "同条件应一致，逐项保留明确例外，证据不足仍返回 UNKNOWN。")
        rows, rejected = bind(await follow(node,batch,payload,list),payload)
        decisions.rejected.extend(rejected)
        for row in rows:
            key = tuple(row["key"])
            replies.setdefault(key, []).append(row)
    audit = []
    for key, (rule,obj) in book.expected.items():
        initial = before.get(key,"MISSING")
        answers = {r["action"] for r in replies.get(key, [])}
        action = next(iter(answers)) if len(answers)==1 else initial
        if len(answers)>1 or action=="CONFLICT":
            action = "UNKNOWN"
        directive = directives.get((key[2],semantic(rule.get("name",""))))
        fixed = predicate(rule,obj) if action == "MISSING" else None
        if directive:
            action = {"WAIVE":"WAIVED","ADD":"KEEP","CONFLICT":"UNKNOWN"}[directive["action"]]
        elif fixed:
            action = fixed
        book.answers[key] = action
        audit.append(dict(key=list(key),before=initial,asked=key in asked,
                          followup=replies.get(key,[]),predicate=fixed,version="1",
                          evidence=obj.get("path"),directive=directive,after=action))
    unresolved = set(_conflicts(groups, book.answers))
    for row in audit:
        key = tuple(row["key"])
        row["reviewReason"] = reasons.get(key)
        row["needsReview"] = key in unresolved or row["after"] in ("UNKNOWN", "MISSING")
    return audit
