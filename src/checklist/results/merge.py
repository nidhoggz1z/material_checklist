from collections import defaultdict

from checklist.domain.directives import semantic
from .equivalents import consolidate, consolidate_equipment_insurance
from .order import ordered
from .owners import display, targets


def merge(rows, graph, directives, phrase_rules=None):
    registry = targets(graph)
    priority = ("APPROVAL","WORD","GRC","PHRASE")
    groups, paths = defaultdict(list), defaultdict(set)
    trace = []
    for row in rows:
        if row.get("directory") and row["source"] in ("WORD","GRC"):
            paths[semantic(row["name"])].add(tuple(row["directory"]))
    # Keep the rule's precise directory and condition for duplicate phrase hits.
    rule_rows = defaultdict(list)
    for row in rows:
        if row["source"] in ("WORD", "GRC"):
            rule_rows[row["object"], semantic(row["name"])].append(row)
    for row in rows:
        obj = registry[row["object"]]
        material = semantic(row["name"])
        same = rule_rows[row["object"], material]
        if row["source"] == "PHRASE" and len(same) == 1 and not row.get("requirement"):
            rule = same[0]
            row = dict(row, stage=rule["stage"], directory=rule.get("directory", []),
                       requirement=rule.get("requirement", ""))
        action = directives.get((row["object"],material),{}).get("action")
        if action in ("WAIVE","CONFLICT"):
            trace.append(dict(key=row["key"],object=row["object"],status=action))
            continue
        directory = list(row.get("directory") or [])
        if not directory and len(paths[material]) == 1:
            directory = list(next(iter(paths[material])))
        scope = obj["scope"] if obj["kind"] != "role" else obj["party"]
        key = (row["product"],row["stage"],tuple(map(semantic,directory)),material,
               obj["party"],obj["role"],scope,semantic(row.get("requirement","")))
        groups[key].append(dict(row,directory=directory))
    items = []
    for key in sorted(groups):
        sources = sorted(groups[key],key=lambda r:(priority.index(r["source"]),r.get("order",10**9),
                                                    r["key"],r["object"]))
        main = sources[0]
        fields = display(registry[main["object"]],registry,main["directory"],main["name"])
        items.append(dict(main,**fields,sources=sources,order=min(r.get("order",10**9) for r in sources),
                          unmapped="" if main["directory"] else "NO_UNIQUE_DIRECTORY"))
    items = consolidate_equipment_insurance(items, registry)
    result = ordered(consolidate(items, registry, directives, trace, phrase_rules or {}), registry)
    for item in result:
        for i,row in enumerate(item["sources"]):
            trace.append(dict(key=row["key"],object=row["object"],displayIndex=item["displayIndex"],
                              status="MERGED" if i else "OUTPUT"))
    return result,trace
