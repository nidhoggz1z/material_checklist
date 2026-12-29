from .assets import collect, category, link_approval_collateral
from .parties import Parties, approval_guarantor, borrower, choose_list, guarantees, guarantor_name


def normalize(data, facts=()):
    parties = Parties()
    contract = data.get("contractInfo") or {}
    reply = data.get("replyInfo") or {}
    methods = guarantees(contract.get("grtstlRcmbNm") or data.get("grtstlRcmbNm")
                         or reply.get("grtstlLrgclssRcmbCdNm") or "")
    name, identity, path = borrower(data, facts)
    kind = next((f.get("partyType") for f in facts
                 if f["name"] == "借款人" and f.get("id") == path and f.get("partyType") in ("机构", "自然人")), None)
    main = parties.bind("借款人", name, identity, path, methods=methods, kind=kind)
    graph = dict(roles=parties.roles, assets=[], contracts=[], ignored=[],
                 business=dict(main, key="BUSINESS", kind="business"))
    source, subs = choose_list(data, "subcontractInfoList", "subcontractList")
    if subs is None:
        source, subs = "subcontracts", data.get("subcontracts")
    if subs is None:
        subs = [dict(gnrNm=f["value"], evidence=f["id"], subcontractNum=f.get("parent"))
                for f in facts if f["name"] == "担保人" and not f["negated"] and approval_guarantor(f, main["name"])]
    for i, sub in enumerate(subs):
        path = sub.get("evidence", f"{source}[{i}]")
        key = f"C{i+1}"
        number = sub.get("subcontractNum")
        related = [f for f in facts if number and f.get("parent") == number
                   and sum(s.get("subcontractNum") == number for s in subs) == 1]
        kinds = guarantees(sub.get("frmCtrTpNm") or "") if sub.get("frmCtrTpNm") else methods
        owner = parties.bind("担保人", sub.get("gnrNm"), sub.get("gnrId"), path, key, kinds)
        graph["contracts"].append(dict(owner, key=key, kind="contract", number=number,
                                       contract_type=sub.get("frmCtrTpNm") or ""))
        name, joint = choose_list(sub, "jntGnrInfInfoList", "jntGnrInfs")
        if joint is None:
            joint = [dict(cstNm=f["value"], evidence=f["id"]) for f in related
                     if f["name"] == "共同担保人" and not f["negated"]]
        for j, row in enumerate(joint):
            parties.bind("共同担保人", row.get("cstNm"), row.get("cstId"),
                         row.get("evidence", f"{path}.{name}[{j}]"), key, kinds)
        name, assets = choose_list(sub, "subcontractCollateralRelInfoList", "SubcontractCollateralRels")
        collect(graph, assets, f"{path}.{name}", owner, related)
    # A reply-level asset can coexist with collateral under a different contract.
    known = {a["asset_id"] for a in graph["assets"] if a.get("asset_id")}
    reply_assets = reply.get("subcontractCollateralRelInfoList")
    if reply_assets:
        collect(graph, [a for a in reply_assets if a.get("cltlId") not in known],
                "replyInfo.subcontractCollateralRelInfoList", main)
    # Approval-only parties and assets do not belong to an arbitrary CP contract.
    for f in facts:
        if f.get("negated"):
            continue
        name = f.get("name")
        value = f.get("value")
        guarantor = None
        if name in ("担保人", "保证人") or (name == "担保方式" and "保证" in guarantees(str(value))):
            guarantor = approval_guarantor(f, main["name"])
            if not guarantor and (f.get("subject") if name == "担保方式" else value):
                graph["ignored"].append((f["id"], "GUARANTOR_REVIEW"))
        if guarantor and not any(
                r["name"] == guarantor and "担保人" in r["role"] for r in parties.roles):
            methods_for_party = guarantees(str(value)) if name == "担保方式" else (["保证"] if name == "保证人" else [])
            kind = f.get("partyType")
            parties.bind("担保人", guarantor, None, f["id"], methods=methods_for_party,
                         kind=kind if kind in ("自然人", "机构") else None)
        if name != "押品" or not isinstance(value, str) or not value or f.get("parent") not in (None, "", "BUSINESS"):
            continue
        if any(a["asset"] == value or (category(value) and a["type"] == category(value)
                                       and value in ("房产", "房地产", "不动产", "动产", "权利"))
               for a in graph["assets"]):
            continue
        owner = next((r for r in parties.roles if r["name"] == f.get("subject")), main)
        collect(graph, None, "approval", dict(owner, scope="BUSINESS"), [f])
    for fact in facts:
        owners = [r for r in parties.roles if r["name"] == guarantor_name(fact.get("subject"))]
        if len(owners) != 1 or fact["negated"]:
            continue
        owner = owners[0]
        if fact["name"] in ("配偶", "法定代表人"):
            parties.bind(fact["name"], fact["value"], None, fact["id"], owner["scope"],
                         owner=owner["key"], kind="自然人")
        if fact["name"] == "主体类型" and fact["value"] in ("机构", "自然人") and not owner["type"]:
            owner["type"] = fact["value"]
    if not main["type"]:
        main["type"] = "机构"
    graph["business"]["type"] = main["type"]
    link_approval_collateral(graph, facts, data.get("aspdNm"))
    for contract in graph["contracts"]:
        contract["type"] = next(r["type"] for r in parties.roles if r["key"] == contract["owner"])
        contract["assets"] = [a["asset"] for a in graph["assets"] if a["contract"] == contract["key"]]
    return graph
