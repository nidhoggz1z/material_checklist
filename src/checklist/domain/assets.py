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
