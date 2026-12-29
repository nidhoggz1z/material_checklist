"""Extract the complete approval in a single model request per round."""
from checklist.domain.approval_header import header_facts
from checklist.domain.evidence import chunks


async def extract(pages, product, alias, ask):
    parts = chunks(pages)
    text = "\n\n".join(f"【第 {part['page']} 页】\n{part['text']}" for part in parts)
    rows = await ask("0", dict(product=product, alias=alias, text=text), list)
    by_number = {str(p.page_no): p for p in pages}
    facts = []
    for index, row in enumerate(rows, 1):
        quote = row.get("quote") or ""
        page = pages[0] if len(pages) == 1 else by_number.get(str(row.get("page")))
        if page is None and isinstance(quote, str) and quote:
            matches = [p for p in pages if quote in p.text]
            if len(matches) == 1:
                page = matches[0]
        fact = dict(name="", value="", negated=False, scope=product)
        fact.update(row)
        fact.update(id=f"F{index}", origin="approval",
                    evidence=dict(page=page.page_no if page else None, quote=quote,
                                  digest=page.digest if page else None))
        facts.append(fact)
    first = pages[0]
    for fact in header_facts(first, product):
        fact.update(origin="approval_header", negated=False,
                    evidence=dict(page=first.page_no, quote=fact["quote"], digest=first.digest))
        facts.append(fact)
    return facts, []
