import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
import json

from checklist.domain.predicates import cp_material, direct_decision, equipment_material, personal_guarantee_material
from .batches import partition
from .profiles import DEFAULT_MAX_TOKENS

_ACTIONS = {"KEEP", "EXCLUDE", "UNKNOWN"}


@dataclass
class Decisions:
    rows: list = field(default_factory=list)
    rejected: list = field(default_factory=list)
    batches: list = field(default_factory=list)
    status: dict = field(default_factory=dict)


def _resolve_key(raw_key, keys, by_rule):
    if isinstance(raw_key, list):
        if len(raw_key) != 4:
            return None
        if all(isinstance(part, str) for part in raw_key):
            candidate = tuple(raw_key)
            if candidate in keys:
                return list(candidate)
            if raw_key[0].lstrip().startswith("["):
                try:
                    parsed = json.loads(raw_key[0])
                except ValueError:
                    return None
                if isinstance(parsed, list):
                    encoded = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
                    candidate = (encoded, *raw_key[1:])
                    if candidate in keys:
                        return list(candidate)
            return None
        if isinstance(raw_key[0], list) and all(isinstance(part, str) for part in raw_key[1:]):
            encoded = json.dumps(raw_key[0], ensure_ascii=False, separators=(",", ":"))
            candidate = (encoded, *raw_key[1:])
            if candidate in keys:
                return list(candidate)
            return None
        if raw_key[0] in ("WORD", "GRC"):
            encoded = json.dumps(raw_key, ensure_ascii=False, separators=(",", ":"))
            matches = by_rule.get(encoded, ())
            if len(matches) == 1:
                return list(matches[0])
        return None
    if isinstance(raw_key, str):
        matches = by_rule.get(raw_key, ())
        if len(matches) == 1:
            return list(matches[0])
        stripped = raw_key.strip()
        if stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
            except ValueError:
                return None
            if isinstance(parsed, list):
                return _resolve_key(parsed, keys, by_rule)
    return None


def bind(rows, payload):
    # The source key is the join key to a rule and its material owner.
    keys = set()
    by_rule = defaultdict(list)
    for item in payload["items"]:
        key = tuple(item["key"])
        keys.add(key)
        by_rule[key[0]].append(key)
    bound, unmapped = [], []
    for row in rows:
        if not isinstance(row, dict):
            unmapped.append(row)
            continue
        action = row.get("action")
        if not isinstance(action, str):
            unmapped.append(row)
            continue
        normalized_action = action.strip().upper()
        if normalized_action not in _ACTIONS:
            unmapped.append(row)
            continue
        resolved = _resolve_key(row.get("key"), keys, by_rule)
        if resolved is None:
            unmapped.append(row)
        elif resolved == row.get("key") and normalized_action == action:
            bound.append(row)
        else:
            bound.append(dict(row, key=resolved, action=normalized_action))
    return bound, unmapped


async def decide(book, facts, ask, *, count=None, input_limit=None, batch_sizes=None,
                 output_limit=DEFAULT_MAX_TOKENS, has_grc=None, grc_product=None, context=None, journal=None):
    result = Decisions()
    for source in ("WORD", "GRC"):
        node = source.lower()+"_decide"
        items = []
        first = len(result.rows)
        exists = any(r.get("source") == source for r in book.rules.values())
        if source == "GRC" and not (exists if has_grc is None else has_grc):
            result.status[source] = "SKIPPED_NO_FILE"
            continue
        for key, (rule, obj) in book.expected.items():
            if rule.get("source") != source:
                continue
            fixed = direct_decision(rule, obj)
            if fixed:
                action, reason = fixed
                result.rows.append(dict(key=list(key), action=action, reason=reason, refs=[obj["key"]]))
                continue
            if personal_guarantee_material(rule, obj):
                result.rows.append(dict(key=list(key), action="KEEP", reason="PERSONAL_GUARANTEE", refs=[obj["key"]]))
                continue
            if equipment_material(rule, obj):
                result.rows.append(dict(key=list(key), action="KEEP", reason="EQUIPMENT_COLLATERAL", refs=[obj["key"]]))
                continue
            if cp_material(rule, obj):
                result.rows.append(dict(key=list(key), action="KEEP", reason="CP_CONDITION", refs=[obj["key"]]))
                continue
            fields = ("name","directory","provide","condition","roles","object_types")
            items.append(dict(key=list(key), rule={k:rule[k] for k in fields if k in rule},
                              object={k:v for k,v in obj.items() if k not in ("path","conflicts","asset_id","number")}))
        if journal:
            journal.add(node, "输出", {"代码直接出件": result.rows[first:], "待模型判断数": len(items)})
        result.status[source] = "BATCHED" if items else "NO_PENDING"
        size = count if count is not None else (batch_sizes or {"WORD": 10, "GRC": 20})[source]
        common = dict(context or {}, facts=facts)
        if source == "GRC" and grc_product:
            common["checklistProduct"] = grc_product
        for i, payload in enumerate(partition(items, common, size, input_limit, output_limit)):
            result.batches.append((node, str(i), payload))

    slots = {"word_decide": asyncio.Semaphore(8), "grc_decide": asyncio.Semaphore(2)}

    async def request(node, batch, payload):
        async with slots[node]:
            rows = await ask(node, batch, payload, list)
        return bind(rows, payload)

    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(request(*args)) for args in result.batches]
    for task in tasks:
        good, bad = task.result()
        result.rows.extend(good)
        result.rejected.extend(bad)
    return result
