from decimal import Decimal, InvalidOperation


def _method(value):
    return {"自主支付": "自主", "自主": "自主", "受托支付": "受托", "受托": "受托"}.get(value)


def _amount(row, field, path):
    if row.get(field) in (None, ""):
        return None
    currency = (row.get("ccy") or "CNY").strip().upper()
    try:
        value = Decimal(str(row[field]))
    except InvalidOperation:
        return (None, path, str(row[field]), currency)
    method = None
    if currency in ("", "CNY", "RMB", "人民币", "元") and value.is_finite() and value >= 0:
        method = "受托" if value >= 10000000 else "自主"
    return method, path, str(value), currency


def draws(data, facts=()):
    source = "payoutInfoList" if data.get("payoutInfoList") is not None else "payoutList"
    rows = data.get(source)
    legacy = rows is None
    if legacy:
        rows = [data]
    result = []
    for i, row in enumerate(rows):
        path = "" if legacy else f"{source}[{i}]."
        key = f"D{i+1}"
        related = [f for f in facts if not f["negated"] and
                   (f.get("parent") == key or (len(rows) == 1 and not f.get("parent")))]
        field = "crlnFndsPymdNm" if legacy else "fndsPymdNm"
        options = [(_method(row[field]), path+field)] if row.get(field) else []
        stated = [(_method(f["value"]), f["id"]) for f in related if f["name"] == "支付方式"]
        if not options and len({v for v, _ in stated}) > 1:
            options.append((None, "CONFLICT"))
        options.extend(stated)
        amount = _amount(row, "expdtrTamt", path+"expdtrTamt")
        if not amount and len(rows) == 1:
            amount = _amount(data.get("payoutPreAcceptInfo") or {}, "dsbrAmt", "payoutPreAcceptInfo.dsbrAmt")
        if not amount:
            candidates = [f for f in related if f["name"] == "指定产品金额"
                          and f.get("scope") == data.get("aspdNm")]
            if len(candidates) == 1:
                f = candidates[0]
                amount = _amount(f, "value", f["id"])
        if amount:
            options.append(amount[:2])
        choice, basis = options[0] if options else (None, "UNKNOWN")
        result.append(dict(key=key, scope=key, kind="draw", path=path.rstrip("."), payment=choice,
                           basis=basis, amount=amount, nature=row.get("expdtrCharNm") or row.get("expdtrHpnCharNm"),
                           conflicts=[o for o in options[1:] if o[0] != choice]))
    return result
