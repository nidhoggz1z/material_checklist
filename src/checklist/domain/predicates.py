"""Deterministic predicates apply only when ALL conditions are understood."""
from .assets import is_equipment, is_house
from .property_rules import property_decision
from .scope import general_material, payment_condition, stages


def direct_decision(rule, obj):
    if general_material(rule):
        return "KEEP", "GENERAL_MATERIAL"
    required = payment_condition(rule)
    if required and obj["kind"] == "draw" and obj.get("payment"):
        return ("KEEP" if obj["payment"] == required else "EXCLUDE"), "PAYMENT_METHOD"
    if rule.get("source") != "WORD":
        return
    condition = rule.get("condition", "").strip().rstrip("。")
    if obj["kind"] == "business" and condition == "有抵押品时提供" and obj.get("hasMortgage"):
        return "KEEP", "MORTGAGE_INVENTORY"
    if (obj["kind"] == "asset" and condition == "房产为押品时提供"
            and "抵押" in obj["methods"] and is_house(obj["asset"]) and "在建工程" not in obj["asset"]):
        return "KEEP", "PROPERTY_COLLATERAL"
    if obj.get("origin") == "approval_collateral" and obj["kind"] == "contract":
        method = obj["methods"][0]
        if condition == f"采用{method}担保时提供" and method+"合同" in rule["name"]:
            return "KEEP", "APPROVAL_COLLATERAL"


def evaluate(rule, obj, *, graph=None, facts=(), product=None, stage=None):
    decision = property_decision(rule, obj, graph, facts, product, stage)
    if decision:
        return decision
    name = rule.get("name", "")
    condition = rule.get("condition", "").strip()
    if condition:
        if condition in ("低风险", "首贷", "增贷", "本笔在产品池"):
            values = {f["value"] for f in facts if f["name"] == condition and not f.get("negated")}
            if values != {True}:
                return "EXCLUDE" if values == {False} else "UNKNOWN"
        elif condition in ("受托支付", "自主支付") and obj["kind"] == "draw":
            if not obj["payment"]:
                return "UNKNOWN"
            if obj["payment"] != condition[:2]:
                return "EXCLUDE"
        else:
            return None
    provide = rule.get("provide", "").strip().replace("放贷","放款")
    for word in stages(provide):
        provide = provide.replace(word,"")
    if provide.strip() not in ("必须","必交","必须提供","必需","必提供"):
        return None
    if obj["kind"] == "contract":
        for method in ("保证","抵押","质押"):
            if name == method+"合同":
                return "KEEP" if method in obj["methods"] else "UNKNOWN"
    if obj["kind"] == "draw":
        for payment in ("受托","自主"):
            if payment+"支付" in name:
                if not obj["payment"]:
                    return "UNKNOWN"
                return "KEEP" if obj["payment"] == payment else "EXCLUDE"
    return "KEEP"

def personal_guarantee_material(rule, obj):
    """Use the selected product's existing stage-specific guarantee rules."""
    if (rule.get("source") != "WORD" or obj["kind"] != "role"
            or obj["role"] not in ("担保人", "共同担保人") or obj.get("type") != "自然人"):
        return False
    name = rule.get("name")
    if name in ("担保确认书", "核保影像"):
        return "保证" in obj["methods"]
    return name in {"个人担保人身份证件", "个人担保人单身证明、婚姻证明及配偶身份证件",
                    "个人担保人征信查询件", "个人担保人全国法院被执行人信息查询件"}


def equipment_material(rule, obj):
    """The schedule establishes collateral applicability, not the date it becomes due."""
    return (rule.get("source") == "WORD" and obj["kind"] == "asset"
            and obj.get("type") == "动产" and is_equipment(obj["asset"])
            and "抵押" in obj["methods"] and "质押" not in obj["methods"]
            and (rule.get("directory") or [""])[-1] == "机器设备、原辅材料及产品抵押"
            and rule.get("condition", "").strip().rstrip("。") == "机器设备、原辅材料或产品为押品时提供")


def cp_material(rule, obj):
    """Generate directly from explicit CP conditions in the selected rule book."""
    condition = rule.get("condition", "").strip().rstrip("。")
    if not obj.get("path", "").startswith(("subcontracts[", "subcontractInfoList[", "subcontractList[", "replyInfo.")):
        return False
    if obj["kind"] == "contract":
        return any(condition == f"采用{method}担保时提供" and method+"合同" in rule["name"]
                   for method in obj["methods"])
    if obj["kind"] == "asset":
        return (condition == "房产为押品时提供" and is_house(obj["asset"])
                and "在建工程" not in obj["asset"] and "质押" not in obj["methods"])
    if obj["kind"] != "role" or obj["role"] not in ("担保人", "共同担保人"):
        return False
    if condition == "有企业或个人保证人，或由第三方质押存单或结构性存款时提供":
        return "保证" in obj["methods"]
    if obj["type"] == "自然人":
        return condition == "有个人担保人时提供"
    return obj["type"] == "机构" and condition in {
        "有企业担保人或增信人时提供", "企业提供担保时提供", "有企业担保人时提供", "有企业担保人时，在放款前提供"
    }
