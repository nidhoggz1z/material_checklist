from datetime import date
import re

from .tree import build, leaves


def publication(value):
    match = re.fullmatch(r"(\d{4})(?:[年./-](\d{1,2})(?:[月./-](\d{1,2})日?|月)?|年)?",value.strip())
    if match:
        try:
            return date(*(int(x or 1) for x in match.groups())).isoformat()
        except ValueError:
            pass


def metadata(item):
    basis = item.get("basis","")
    fields = {"来源系统":"sourceSystem","制度依据":"policyBasis",
              "发布日期":"publishDate","发布部门":"publishDepartment"}
    parts = re.split(r"(来源系统|制度依据|发布日期|发布部门)\s*[：:]",basis)
    values = {"policyBasis":parts[0].strip()}
    values.update({fields[k]:v.strip() for k,v in zip(parts[1::2],parts[2::2])})
    values.update({k:item[k] for k in fields.values() if item.get(k)})
    return values


def project(items, day):
    rows, fallback = [], []
    for item in items:
        row = metadata(item)
        published = publication(row.get("publishDate",""))
        if not published:
            fallback.append(item["displayIndex"])
        row.update(materialName=item["materialName"], publishDate=published or day)
        if item.get("materialOwner"):
            row["materialOwner"] = item["materialOwner"]
        for key in ("sourceSystem","publishDepartment"):
            row[key] = row.get(key,"").rstrip(" 。.")
        rows.append(row)
    result = dict(tree=build(items,rows),rows=rows,fallback=fallback)
    verify(result)
    return result


def verify(result):
    entries = list(leaves(result["tree"]))
    for i,leaf in enumerate(entries,1):
        if leaf["itemId"] != f"R{i:04d}":
            raise ValueError("Invalid tree numbering")
    entries.sort(key=lambda leaf:leaf["displayIndex"])
    if ([leaf["displayIndex"] for leaf in entries] != list(range(1,len(entries)+1))
            or [leaf["row"] for leaf in entries] != result["rows"]):
        raise ValueError("Projection mismatch")
    for row in result["rows"]:
        if (set(row)-{"materialOwner"} != {"materialName","sourceSystem","policyBasis",
                                          "publishDate","publishDepartment"}
                or not all(isinstance(v,str) for v in row.values()) or not row["materialName"].strip()
                or publication(row["publishDate"]) != row["publishDate"]):
            raise ValueError("Invalid CP row")
