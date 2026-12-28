"""Represent an equipment schedule once per model, independently of unit count."""
import re


_MODEL = re.compile(r"(?<![A-Za-z0-9])(?=[A-Za-z0-9./_-]*[A-Za-z])(?=[A-Za-z0-9./_-]*\d)"
                    r"[A-Za-z0-9]+(?:[./_-][A-Za-z0-9]+)*(?![A-Za-z0-9])")
_HEADER = re.compile(r"(?:设备|机器|机械设备)(?:机型|型号)|机型数量")
_SUMMARY = {"设备", "机器设备", "机械设备", "押品机器设备", "押品设备"}


def schedule(pages):
    models = {}
    for page in pages:
        for table in page.tables:
            if not table.rows:
                continue
            for column, cell in enumerate(table.rows[0]):
                if _HEADER.search(re.sub(r"\s+", "", cell.text)):
                    for row in table.rows[1:]:
                        if column < len(row):
                            for token in _MODEL.findall(row[column].text):
                                models.setdefault(token.upper(), page)
        reading = False
        model_column = None
        for line in page.text.splitlines():
            # MinerU may return a Markdown schedule. Read only the model column here.
            if "|" in line:
                cells = [c.strip() for c in line.strip().strip("|").split("|")]
                column = next((i for i, c in enumerate(cells) if _HEADER.search("".join(c.split()))), None)
                if column is not None:
                    model_column = column
                elif model_column is not None and model_column < len(cells):
                    for token in _MODEL.findall(cells[model_column]):
                        models.setdefault(token.upper(), page)
                reading = False
                continue
            model_column = None
            if _HEADER.search(re.sub(r"\s+", "", line)):
                reading = True
                continue
            if not reading or not line.strip():
                continue
            if re.fullmatch(r"数量(?:[（(]台[）)])?|\d+台?", "".join(line.split())):
                continue
            item = re.fullmatch(r"\s*(?:\d+[.、]?\s+)?([A-Za-z0-9./_-]+)(?:\s+\d+\s*台?)?\s*", line)
            if not item or not _MODEL.fullmatch(item[1]):
                reading = False
                continue
            models.setdefault(item[1].upper(), page)
    return models


def expand_equipment(facts, pages, product=None, alias=None):
    schedule_rows = schedule(pages)
    groups = {}
    for f in facts:
        if f.get("name") != "押品" or f.get("negated") or not isinstance(f.get("value"), str):
            continue
        value = f["value"].strip()
        parent = re.sub(r"\s+", "", str(f.get("parent") or ""))
        models = [m.upper() for m in _MODEL.findall(value)]
        if not (value in _SUMMARY or (models and ("设备" in value or parent in _SUMMARY
                                                  or any(m in schedule_rows for m in models)))
                or f.get("assetType") == "机器设备"):
            continue
        if parent not in _SUMMARY and parent not in ("", "BUSINESS", "产品名", "抵押物清单", product, alias):
            # A real contract reference is resolved under that contract by normalize().
            continue
        groups.setdefault(f.get("subject") or "", []).append((f, models))
    if not groups:
        return facts
    # A heading often has the owner, while the model rows omit it.
    if len(groups) == 2 and "" in groups:
        unnamed = groups.pop("")
        next(iter(groups.values())).extend(unnamed)
    replacements = {}
    for subject, rows in groups.items():
        by_model = {m: f for f, models in rows for m in models}
        codes = dict(by_model)
        if len(groups) == 1 and schedule_rows:
            codes = dict.fromkeys([*schedule_rows, *by_model])
        if not codes:
            continue
        base = rows[0][0]
        for f, _ in rows:
            replacements[f["id"]] = []
        for index, code in enumerate(codes, 1):
            src = by_model.get(code, base)
            item = dict(src, value=code + "设备", assetType="机器设备", model=code,
                        id=f"{base['id']}_M{index}", subject=subject or None, parent=None)
            if code in schedule_rows:
                page = schedule_rows[code]
                item["evidence"] = dict(page=page.page_no, digest=page.digest, quote=code)
                item.update(page=page.page_no, quote=code)
            replacements[base["id"]].append(item)
    return [item for f in facts for item in replacements.get(f["id"], [f])]
