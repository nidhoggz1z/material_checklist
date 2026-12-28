"""Whitespace-only normalization with reversible page coordinates."""
import re


def locate(page, quote, start=None):
    offsets = [i for i, char in enumerate(page.text) if not char.isspace()]
    text = "".join(page.text[i] for i in offsets)
    needle = "".join(quote.split())
    if not needle:
        return None
    matches = [m.start() for m in re.finditer("(?=" + re.escape(needle) + ")", text)
               if start is None or offsets[m.start()] == start]
    if len(matches) != 1:
        return None
    i = matches[0]
    a, b = offsets[i], offsets[i+len(needle)-1]+1
    return dict(page=page.page_no, start=a, end=b, quote=page.text[a:b], digest=page.digest)


def chunks(pages, limit=None):
    if not pages or [p.page_no for p in pages] != list(range(1, len(pages)+1)):
        raise ValueError("Incomplete page sequence")
    result, previous = [], []
    for page in pages:
        tables = [[[c.text for c in row] for row in table.rows] for table in page.tables]
        start = 0
        while True:
            end = len(page.text) if limit is None else min(len(page.text), start+limit)
            if end < len(page.text):
                end = page.text.rfind("\n", start, end) + 1
                if end <= start:
                    raise ValueError(f"Unsplittable paragraph at {page.page_no}:{start}")
            result.append(dict(page=page.page_no, offset=start, text=page.text[start:end],
                               tables=tables, previous_header=previous))
            if end == len(page.text):
                break
            start = end
        previous = tables[-1][:1] if tables else []
    return result
