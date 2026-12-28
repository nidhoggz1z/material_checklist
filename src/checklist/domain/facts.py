"""Only explicit, applicable business flags qualify as predicate inputs."""


def business(data, approval):
    result = []
    for name, field in (("低风险", "lwrsIndNm"), ("本笔在产品池", "cprsvPdPoolIndNm"),
                        ("首贷", "firstLoanNm"), ("增贷", "additionalLoanNm"),
                        ("合同性质", "contractNatureNm")):
        contract = data.get("contractInfo") or {}
        source = contract if contract.get(field) else data
        value = source.get(field)
        if value is not None:
            if name != "合同性质":
                value = {"是": True, "否": False}.get(value)
            if value is not None:
                path = ("contractInfo." if source is contract else "") + field
                result.append(dict(id="CP_"+field, name=name, value=value, origin=path, negated=False))
        else:
            result.extend(f for f in approval if f["name"] == name and not f.get("subject")
                          and not f.get("parent") and not f.get("negated"))
    return result
