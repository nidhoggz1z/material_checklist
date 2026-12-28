"""Narrow predicates for verified conditions, independent of row numbers."""


def mortgage(asset):
    return (asset["kind"] == "asset" and asset["type"] == "不动产"
            and "抵押" in asset["methods"])


def related(facts, obj, name):
    rows = [f for f in facts if f["name"] == name
            and f.get("subject") in (obj["key"], obj["path"])]
    if any(f["negated"] or f["value"] is False for f in rows):
        return "EXCLUDE"
    if any(f["value"] is True for f in rows):
        return "KEEP"
    return "UNKNOWN"


def property_decision(rule, obj, graph, facts, product, stage):
    if (stage != "放款" or product != "经营性物业贷款" or rule.get("product") != product
            or not graph or rule.get("provide") not in ("按条件", "放款按条件", "放款时提供")):
        return None
    condition = rule.get("condition")
    if condition == "存在房产抵押" and obj["kind"] == "business":
        return "KEEP" if any(map(mortgage, graph["assets"])) else "EXCLUDE"
    if condition == "房产抵押":
        return "KEEP" if mortgage(obj) else "EXCLUDE"
    if condition == "抵押房产已出租":
        return related(facts,obj,"出租") if mortgage(obj) else "EXCLUDE"
    if condition == "租金收入质押":
        if (obj["kind"] != "asset" or obj["type"] != "权利" or "质押" not in obj["methods"]
                or "应收账款" not in obj["asset"]):
            return "EXCLUDE"
        return related(facts,obj,condition)
