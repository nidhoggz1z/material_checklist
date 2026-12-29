"""Resolve CP product inside one already verified RuleSnapshot."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Selection:
    product: str
    alias: str | None
    word: dict
    grc: dict | None
    method: str

    @property
    def grc_status(self):
        return "LOADED" if self.grc else "SKIPPED_NO_FILE"


async def select(product, indexes, match, generic="通用"):
    product = product.strip()
    words = {r["product"]: r for r in indexes["word"]}
    # A template is a source of rules, not another name for the CP product.
    mapped = indexes.get("product_templates", {}).get(product)
    name = mapped or product
    method = "mapping" if mapped else "exact"
    if not mapped and name not in words:
        names = {f"W{i}": name for i, name in enumerate(words) if name != generic}

        def validate(answer):
            if answer == {"status": "NO_MATCH"}:
                return
            if (not isinstance(answer, dict) or set(answer) != {"status", "key"}
                    or answer["status"] != "MATCH" or answer["key"] not in names):
                raise ValueError("Invalid product match")

        answer = await match({"product": product, "candidates": [
            {"key": k, "name": v} for k, v in names.items()]}, validate)
        validate(answer)
        name = generic if answer["status"] == "NO_MATCH" else names[answer["key"]]
        method = "generic" if name == generic else "model"
    word = words.get(name)
    grcs = {r["product"]: r for r in indexes["grc"]}
    grc = grcs.get(product) or grcs.get(name)
    if not word or any(not r.get("file") or not r.get("rules") for r in (word, grc) if r is not None):
        raise ValueError("Selected rule index unavailable")
    return Selection(product, name if method == "model" else None, word, grc, method)
