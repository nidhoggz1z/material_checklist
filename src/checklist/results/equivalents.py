"""Apply the agreed material names after individual waivers, keeping every source."""
from collections import defaultdict

from checklist.domain.assets import is_equipment
from checklist.domain.directives import semantic
from checklist.domain.scope import stages
from .owners import display


def _combine(keep, others, removed):
    for item in others:
        if item is not keep:
            keep["sources"].extend(item["sources"])
            removed.add(id(item))


def consolidate_equipment_insurance(items, registry):
    """One policy per device when both specific and generic insurance rows apply."""
    groups = defaultdict(list)
    for item in items:
        obj = registry[item["object"]]
        if obj["kind"] == "asset" and is_equipment(obj["asset"]) and "抵押" in obj["methods"]:
            groups[item["product"], item["object"]].append(item)
    removed = set()
    for group in groups.values():
        specific = [i for i in group if i["source"] == "WORD"
                    and i["name"] == "机器设备、原辅材料或产品保险单及缴费凭证"]
        if len(specific) != 1:
            continue
        keep = specific[0]
        for item in group:
            if (item["source"], item["name"]) not in {
                ("WORD", "其他抵押物保险单及缴费凭证"),
                ("APPROVAL", "抵押物保险手续"), ("APPROVAL", "抵押物保险单")
            }:
                continue
            if stages(keep["stage"]) & stages(item["stage"]):
                _combine(keep, [item], removed)
    return [i for i in items if id(i) not in removed]


def _anonymous(obj, linked):
    return (not obj.get("number") and obj["name"] == obj["role"]
            and not obj.get("assets") and not obj.get("contract_type")
            and obj["key"] not in linked)


def consolidate(items, registry, directives, trace, rules):
    """Apply the optional workbook mappings after individual waivers."""
    if not rules:
        return items
    matches = {r["match"]: r for r in rules.values()}
    linked = {o["scope"] for o in registry.values() if o.get("role") == "共同担保人"}
    groups, approvals = defaultdict(list), defaultdict(list)
    removed = set()
    for item in items:
        obj = registry[item["object"]]
        name = semantic(item["name"])
        if item["source"] == "APPROVAL" and obj["owner"] == registry["BUSINESS"]["owner"]:
            approvals[item["product"], name].append(item)
        rule = rules.get(name) if item["source"] == "PHRASE" else matches.get(name)
        if not rule:
            continue
        if rule["scope"] == "从合同":
            if obj["kind"] != "contract":
                continue
            scope = None if rule["preferred"] and _anonymous(obj, linked) else obj["key"]
        elif rule["scope"] == "整笔" and obj["owner"] == registry["BUSINESS"]["owner"]:
            scope = "BUSINESS"
        else:
            scope = (obj["party"], obj["role"])
        groups[item["product"], rule["match"], scope].append(item)

    for (product, name, scope), group in groups.items():
        if scope is None:
            specific = approvals[product, matches[name]["preferred"]]
            keep = specific[0] if len(specific) == 1 else group[0]
            _combine(keep, group, removed)
            continue
        phrases = [i for i in group if i["source"] == "PHRASE"]
        if not phrases:
            continue
        others = [i for i in group if i["source"] != "PHRASE"]
        if others:
            for phrase in phrases:
                matched = [i for i in others if stages(i["stage"]) & stages(phrase["stage"])]
                if len(matched) == 1:
                    _combine(matched[0], [phrase], removed)
            continue
        keep = phrases[0]
        obj = registry[keep["object"]]
        keys = [keep["object"]] + (["BUSINESS"] if scope == "BUSINESS" else [])
        action = next((directives[k, name]["action"] for k in keys
                       if directives.get((k, name), {}).get("action") in ("WAIVE", "CONFLICT")), None)
        if action:
            for item in phrases:
                removed.add(id(item))
                trace.extend(dict(key=s["key"], object=s["object"], status=action) for s in item["sources"])
            continue
        directory = rules[semantic(keep["name"])]["directory"]
        if directory:
            keep.update(directory=directory, unmapped="",
                        **display(obj, registry, directory, keep["name"]))
        _combine(keep, phrases, removed)
    return [i for i in items if id(i) not in removed]
