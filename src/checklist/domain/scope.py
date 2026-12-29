"""Normalize indexed rows without using display numbers as identities."""
import re

from .assets import is_house, is_equipment


def stages(text):
    return set(re.findall("放款|签约", text.replace("放贷", "放款")))


def rule_view(row):
    if "cells" not in row:
        return dict(row)
    cells = row["cells"]
    return dict(row, directory=[g["title"] for g in row["groups"]], name=cells[1],
                provide=cells[2], condition=cells[3], basis=row["policy_basis"])


def reason(rule, stage):
    directory = stages((rule.get("directory") or [""])[0])
    provide = stages(rule.get("provide", ""))
    requested = stages(stage)
    if directory and directory.isdisjoint(requested):
        return "DIRECTORY"
    if provide and provide.isdisjoint(requested):
        return "STAGE"


def general_material(rule):
    return rule.get("source") == "WORD" and rule.get("provide", "").strip() == "通用"


def payment_condition(rule):
    condition = rule.get("condition", "").strip().rstrip("。")
    match = re.fullmatch(r"(?:采用)?(受托|自主)支付(?:时提供)?", condition)
    return match[1] if match else None


def candidates(rule, graph):
    types = set(rule.get("object_types", ())) - {"通用"}
    roles = set(rule.get("roles", ())) - {"通用"}
    text = " ".join([*rule.get("directory", []), rule.get("name", "")])
    name = rule.get("name", "")
    if general_material(rule):
        # The directory stage was checked by reason(). No guarantor or relative copies.
        if "借款人" in text or "借款人" in roles or "借款人" in rule.get("condition", ""):
            return [r for r in graph["roles"] if r["role"] == "借款人"]
        return [graph["business"]]
    if not roles:
        roles = set(re.findall("共同担保人|担保人|借款人|配偶|法定代表人", text))
        if "担保人" in roles:
            roles.add("共同担保人")
    target = "draw" if payment_condition(rule) else rule.get("target")
    if not target:
        if "入库" in text or "整笔" in text:
            target = "business"
        elif "产品专项及补充材料" in rule.get("directory", []) and "项目" in rule.get("condition",""):
            target = "business"
        elif "主合同" in name or "产品池业务合同" in name:
            target = "business"
        elif re.search("从合同|担保合同|保证合同|抵押合同|质押合同", name):
            target = "contract"
        elif types & {"动产","不动产","权利"} or re.search("押品|房产|抵押物|质物|应收账款", text):
            target = "asset"
        elif re.search("支付方式|自主支付|受托支付|逐笔支用", text):
            target = "draw"
        elif roles or types:
            target = "role"
        else:
            target = "business"
    if target == "business":
        return [graph["business"]]
    items = graph.get(target+"s", [])
    if target == "asset":
        group = (rule.get("directory") or [""])[-1]
        if group == "房产抵押":
            items = [o for o in items if is_house(o["asset"]) and "在建工程" not in o["asset"]]
        elif group in ("在建工程抵押", "土地使用权抵押", "其他抵押物", "机动车抵押"):
            items = [o for o in items if not is_house(o["asset"]) or "在建工程" in o["asset"]]
            if group == "机动车抵押":
                items = [o for o in items if not is_equipment(o["asset"])]
    if target == "contract":
        method = next((m for m in ("抵押","质押","保证") if m+"合同" in name), None)
        if method:
            items = [o for o in items if not o["methods"] or method in o["methods"]]
        # The sixth column describes the linked collateral, not the signer's type.
        types -= {"动产","不动产","权利"}
    if target == "draw":
        items = [dict(graph["business"], **d) for d in items]
    return [r for r in items if (not roles or r["role"] in roles)
            and (not types or r["type"] in types)]
