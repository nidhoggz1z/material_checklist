import asyncio
from dataclasses import dataclass, field

from checklist.domain.predicates import cp_material, equipment_material, personal_guarantee_material
from .batches import partition
from .profiles import DEFAULT_MAX_TOKENS


@dataclass
class Decisions:
    rows: list = field(default_factory=list)
    rejected: list = field(default_factory=list)
    batches: list = field(default_factory=list)
    status: dict = field(default_factory=dict)


def bind(rows, payload):
    # The source key is the join key to a rule and its material owner.
    keys = {tuple(item["key"]) for item in payload["items"]}
    bound, unmapped = [], []
    for row in rows:
        key = row.get("key")
        if isinstance(key, list) and tuple(key) in keys:
            bound.append(row)
        else:
            unmapped.append(row)
    return bound, unmapped


async def decide(book, facts, ask, *, count=None, input_limit=None, batch_sizes=None,
                 output_limit=DEFAULT_MAX_TOKENS, has_grc=None, context=None, journal=None):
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
