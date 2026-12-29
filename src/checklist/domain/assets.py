import re


def is_house(name):
    return bool(re.search(r"房地产|不动产权证|房产|房屋|住宅|商铺|厂房|写字楼|(?:路|街|弄|巷|小区).{0,40}号.*(?:层|室|楼|单元|幢|栋)", name))


def is_equipment(name):
    return "设备" in name or "机器" in name


def category(name):
    if is_house(name):
        return "不动产"
    for kind, pattern in (("不动产", "不动产|房产|房屋|土地|住宅|商铺|厂房|写字楼"),
                          ("权利", "应收账款|股权|存单|保证金|租金|债权|权利"),
                          ("动产", "动产|车辆|汽车|设备|机器|存货")):
        if re.search(pattern, name):
            return kind


def approval_method(fact, owner):
    """Use an asset's own clause before inferring from the kind of collateral."""
    value = fact["value"]
    quote = fact.get("quote") or (fact.get("evidence") or {}).get("quote") or ""
    clauses = re.split("[；;。]", "".join(str(quote).split()))
    clause = next((s for s in clauses if "".join(value.split()) in s), str(quote))
    if re.search(r"(?:不再|无需|免于|取消|解除|未|不)(?:提供|办理|作|设定)?(?:抵押|质押)", clause):
        return None
    if fact.get("method") in ("抵押", "质押"):
        return fact["method"]
    stated = set(re.findall("抵押|质押", clause))
    if len(stated) == 1:
        return stated.pop()
    if is_house(value) or "土地" in value:
        return "抵押"
    if re.search("租金|应收账款|存单", value):
        return "质押"
    methods = set(owner["methods"]) & {"抵押", "质押"}
    if len(methods) == 1:
        return methods.pop()
    if is_equipment(value):
        return "抵押"


def link_approval_collateral(graph, facts, product):
    """Group unnumbered approval collateral without inventing a CP contract number."""
    by_id = {f["id"]: f for f in facts if f["name"] == "押品" and not f["negated"]
             and f.get("scope") in (None, "", "公共", product)}
    for asset in graph["assets"]:
        fact = by_id.get(asset["path"])
        if not fact or asset["contract"] != "BUSINESS":
            continue
        owner = next(r for r in graph["roles"] if r["key"] == asset["owner"])
        if fact.get("subject") not in (None, "", "借款人", "授信人", "受信人", owner["name"]):
            graph["ignored"].append((fact["id"], "COLLATERAL_OWNER_REVIEW"))
            continue
        method = approval_method(fact, owner)
        asset["methods"] = [method] if method else []
        if not method:
            continue
        existing = [c for c in graph["contracts"] if method in c["methods"]]
        matches = [c for c in existing if c["owner"] == owner["key"] or c["name"] == owner["name"]]
        if not matches and existing and not fact.get("subject"):
            graph["ignored"].append((fact["id"], "COLLATERAL_OWNER_REVIEW"))
            continue
        if not matches:
            key = f"C{len(graph['contracts'])+1}"
            contract = dict(owner, key=key, kind="contract", scope=key, number=None,
                            methods=[method], contract_type=method+"合同", path=fact["id"],
                            origin="approval_collateral")
            graph["contracts"].append(contract)
            asset["contract"] = key
        elif len(matches) == 1:
            asset["contract"] = matches[0]["key"]
    graph["business"]["hasMortgage"] = any("抵押" in a["methods"] for a in graph["assets"])


def collect(graph, records, prefix, owner, facts=()):
    if records == []:
        graph["ignored"].append((prefix, "EXPLICIT_EMPTY"))
        return
    named = {}
    for i, record in enumerate(records or []):
        path = f"{prefix}[{i}]"
        name = (record.get("cltlNm") or "").strip()
        if not name:
            graph["ignored"].append((path, "UNNAMED"))
            continue
        named.setdefault(record.get("cltlId") or path, (name, path, record.get("cltlId")))
    if not named:
        named = {f["id"]: (f["value"], f["id"], None) for f in facts
                 if f["name"] == "押品" and not f["negated"] and isinstance(f["value"], str)}
    for name, path, asset_id in named.values():
        key = f"A{len(graph['assets'])+1}"
        graph["assets"].append(dict(owner, key=key, kind="asset", asset=name, type=category(name), asset_id=asset_id,
                                    path=path, owner=owner["key"], contract=owner["scope"], scope=key))
