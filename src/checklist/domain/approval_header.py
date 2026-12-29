"""Read the labelled customer and a unique product row from first-page OCR."""
import re
from html import unescape


def _plain(text):
    text = re.sub(r"</(?:td|th)>", "|", text, flags=re.I)
    text = re.sub(r"</tr>", "\n", text, flags=re.I)
    return unescape(re.sub(r"<[^>]+>", "", text))


def _customer(text):
    compact = "".join(text.split())
    header = re.split("送审单位|批复机构|审批结论|业务基本信息|审批决议|批复意见", compact, 1)[0]
    if header.count("客户名称") != 1:
        return
    before, after = header.split("客户名称")
    if before and not (before.endswith("|") or "批复编号" in before or "审批通知书" in before):
        return
    value = after.lstrip("：:").removeprefix("|").split("|", 1)[0]
    # In row-major OCR the first line of a wrapped customer can precede
    # the approval number, and the bank cell can precede its own label.
    split = re.search(r"审批通知书\s*[（(]单位[:：].+?[）)]\s*\n([^\n|]+)\n"
                      r"批复编号\s*PIFU\d+\s*客户名称\s*\n([^\n|]+)", text)
    if split and split[2].strip().endswith("公司"):
        value = "".join((split[1] + split[2]).split())
    if 2 <= len(value) <= 100 and not re.search(r"[:：,，。；]|批复编号|公司上海银行|^[-—]+$", value):
        return value


def _detail(text, product):
    text = re.sub(r"[\s|]+", "|", text)
    unit = re.search(r"单位[:：](亿元|万元|元)", text.partition("业务基本信息")[0].replace("|", ""))
    detail = re.split("单户额度信息|审批决议|批复意见", text.partition("业务明细列表")[2], 1)[0]
    if not unit or not detail or not product:
        return
    # Never use the business total or single-customer limit as a product amount.
    label = r"\|?".join(map(re.escape, product))
    rows = list(re.finditer(r"(?:^|\|)(?:" + label + r")?" + label +
                            r"\|?([0-9][0-9,，]*(?:\.[0-9]+)?)\|?人民币", detail))
    if len(rows) == 1:
        return rows[0][1] + unit[1], rows[0][0].strip("|").replace("|", " ")


def header_facts(page, product):
    text = _plain(page.text)
    if page.tables:
        text = "\n".join("|".join(c.text for c in row) for table in page.tables for row in table.rows)
    customer = _customer(text)
    if customer:
        yield dict(id="HEADER_CUSTOMER", name="借款人", value=customer, partyType="机构",
                   scope="公共", quote="客户名称" + customer)
    amount = _detail(text, product)
    if amount:
        yield dict(id="HEADER_AMOUNT", name="指定产品金额", value=amount[0], ccy="人民币",
                   scope=product, quote=amount[1])
