"""Join matched phrase keys to the fixed workbook and its material recipients."""

from .directives import semantic


def recipients(role, targets, *, contract=False):
    label = role or ""
    kind = "自然人" if "个人担保人" in label else "机构" if "企业担保人" in label else None
    method = next((m for m in ("保证", "抵押", "质押") if "担保方式为"+m in label), None)
    owners = []
    for k, obj in targets.items():
        if obj.get("kind") != ("contract" if contract else "role"):
            continue
        if kind and obj.get("type") != kind:
            continue
        if method and method not in obj.get("methods", ()):
            continue
        if ("担保" in label and obj["role"] in ("担保人", "共同担保人")) or obj["role"] == role:
            owners.append(k)
    return owners


def expand(rows, hits, targets, facts, rules=None):
    rules = rules or {}
    offered = {row["key"]: row for row in rows}
    status = dict.fromkeys(offered, "NO_MATCH")
    items, unmapped = [], []
    for hit in hits:
        key = hit.get("rowKey") or hit.get("row")
        row = offered.get(key)
        if row is None:
            unmapped.append(hit)
            continue
        status[key] = "HIT"
        for material in row["materials"]:
            role = material.get("role")
            rule = rules.get(semantic(material["name"]), {})
            owners = recipients(role, targets, contract=rule.get("scope") == "从合同")
            if not owners and role and "担保" in role and "BUSINESS" in targets:
                owners = recipients(role, targets)
                if not owners:
                    unmapped.append(dict(hit, role=role))
                    continue
            if not owners:
                owners = [hit["object"]] if hit.get("object") in targets else ["BUSINESS"]
            for owner in owners:
                items.append(dict(material, source="PHRASE", object=owner,
                                  evidence={"quote": hit.get("quote") or ""}, row=key,
                                  directory=[material["group"]] if material.get("group") else []))
    return items, status, unmapped
