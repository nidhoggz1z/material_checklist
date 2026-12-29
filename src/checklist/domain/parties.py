import re


def party_type(name):
    name = (name or "").strip()
    if re.search("公司|集团|企业|合作社|事务所|银行|有限合伙|研究院|医院|学校|委员会", name):
        return "机构"
    if re.fullmatch(r"[一-鿿]{2,4}", name) and not re.search(
            "担保|客户|自然人|借款|抵押|质押|未知|未提供|某某|中心|商行|工厂|机构|组织|本行|个体|法人|商店|商户|出质|支行|分行|商贸|实业|大厦|酒店|工会|科技|农场|基金|协会|商会|小学|中学", name):
        return "自然人"


def guarantor_name(value):
    if not isinstance(value, str):
        return value
    value = value.strip()
    # A personal annotation can be truncated by OCR. Keep registered company names intact.
    head = re.split(r"[（(]", value, 1)[0].strip()
    return head if party_type(head) == "自然人" and party_type(value) != "机构" else value


def approval_guarantor(fact, borrower_name):
    """A method's subject can be the credit recipient instead of the guarantor."""
    method = fact["name"] == "担保方式"
    name = guarantor_name(fact.get("subject") if method else fact.get("value"))
    if not isinstance(name, str) or not name or name == borrower_name:
        return None
    if method:
        quote = re.sub(r"\s+", "", fact.get("quote") or (fact.get("evidence") or {}).get("quote") or "")
        if party_type(name) == "机构" and ("个人" in str(fact.get("value")) or fact.get("partyType") == "自然人"):
            return None
        # Require a named provider, not just a name elsewhere in the same sentence.
        subject = re.escape(re.sub(r"\s+", "", name))
        if not re.search(subject + r"(?:[（(][^（）()]*[）)])?(?:为其|为本笔)?(?:提供|承担)?(?:个人|企业)?(?:无限)?(?:连带责任)?保证", quote):
            return None
    return name


def choose_list(data, primary, old):
    key = primary if data.get(primary) is not None else old
    return key, data.get(key)


def borrower(data, facts):
    choices = [(data.get("replyCstNm"), data.get("replyCstId"), "replyCstNm")]
    for key in ("contractInfo", "payoutPreAcceptInfo", ""):
        item = (data.get(key) or {}) if key else data
        choices.append((item.get("cstNm"), item.get("cstId"), (key+"." if key else "")+"cstNm"))
    names = [f for f in facts if f["name"] == "借款人" and not f["negated"]]
    choices.extend((f["value"], None, f["id"]) for f in sorted(
        names, key=lambda f: f.get("origin") != "approval_header"))
    choices = [(n.strip(), i, p) for n, i, p in choices if isinstance(n, str)]
    for name, identity, path in choices:
        if name and name not in ("借款人", "未知", "未提供", data.get("aspdNm")):
            ids = {i for n, i, _ in choices if n == name and i}
            return name, identity or (next(iter(ids)) if len(ids) == 1 else None), path
    return None, None, "unknown"


def guarantees(text):
    text = text.replace("保证金", "")
    return [k for k in ("保证", "抵押", "质押") if k in text and "不"+k not in text]


class Parties:
    def __init__(self):
        self.ids = {}
        self.roles = []

    def bind(self, role, name, identity, path, contract="BUSINESS", methods=(), owner=None, kind=None):
        if "担保人" in role:
            name = guarantor_name(name)
        key = f"R{len(self.roles)+1}"
        party = self.ids.setdefault((identity, name) if identity else (None, path), f"P{len(self.ids)+1}")
        if not kind and name:
            inferred = party_type(name)
            if inferred == "机构" or "担保人" in role:
                kind = inferred
        obj = dict(key=key, role=role, party=party, name=name or role, path=path, type=kind,
                   scope=contract, owner=owner or key, methods=list(methods), kind="role")
        self.roles.append(obj)
        return obj
