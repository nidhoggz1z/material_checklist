import unicodedata

from .assets import category


def semantic(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def recipient(row, targets):
    # Prefer an explicitly named asset or person over a guessed array position.
    wording = " ".join(str(row.get(k) or "") for k in ("subject", "quote", "material", "requirement"))
    for field, kind in (("asset", "asset"), ("name", "role")):
        matches = [k for k, obj in targets.items() if obj.get("kind") == kind
                   and obj.get(field) and obj[field] != obj.get("role") and obj[field] in wording]
        if len(matches) == 1:
            if kind == "role" and targets.get(row.get("object"), {}).get("kind") in ("asset", "contract"):
                break
            return matches[0]
    key = row.get("object")
    if key in targets:
        obj = targets[key]
        if obj.get("kind") == "asset":
            kind = category(wording)
            if kind and kind != obj["type"]:
                return "BUSINESS"
        return key
    return "BUSINESS"


def resolve(rows, targets, facts, stage):
    """Bind direct approval instructions to their recipient without requiring fact IDs."""
    active, ignored = {}, []
    quotes = {f["id"]: f.get("evidence", {}).get("quote") for f in facts}
    for i, row in enumerate(rows, 1):
        obj = recipient(row, targets)
        material = row.get("material") or row["materialName"]
        ref = row.get("ref") or f"A{i}"
        entry = dict(row, object=obj, material=material, ref=ref, stage=row.get("stage") or stage,
                     action=row.get("action") or "ADD",
                     evidence={"quote": row.get("quote") or quotes.get(ref) or ""})
        # A cross-reference to an attached inventory is not a request for another
        # inventory per model. Preserve explicit requests and individual waivers.
        quote = semantic(entry["evidence"]["quote"] or "")
        if (entry["action"] == "ADD" and semantic(material) == "抵押物清单"
                and targets[obj].get("kind") == "asset" and "详见抵押物清单" in quote
                and not any(word in quote for word in ("提交", "提供", "补交", "补齐", "出具", "报送", "签署"))):
            ignored.append(dict(entry, reason="ATTACHMENT_REFERENCE"))
            continue
        key = obj, semantic(material)
        history = active.get(key, {}).get("history", []) + [entry]
        active[key] = dict(entry, history=history)
    return active, ignored
