from dataclasses import dataclass, field

from .scope import candidates, reason, rule_view


@dataclass
class Ledger:
    rules: dict = field(default_factory=dict)
    expected: dict = field(default_factory=dict)
    excluded: dict = field(default_factory=dict)
    answers: dict = field(default_factory=dict)

    def answer(self, key, action):
        if key not in self.expected:
            raise ValueError("Unexpected object")
        self.answers[key] = action if self.answers.get(key, action) == action else "CONFLICT"

    def missing(self):
        return {k for k in self.expected if self.answers.get(k) in (None, "CONFLICT")}

    def check(self):
        tracked = set(self.excluded) | {k[0] for k in self.expected}
        if tracked != self.rules.keys() or self.missing() or self.answers.keys() != self.expected.keys():
            raise ValueError("Incomplete decision ledger")


def build(rows, graph, stage):
    stage = stage.replace("放贷", "放款")
    book = Ledger()
    for index, raw in enumerate(rows):
        rule = rule_view(raw)
        key = rule["key"]
        if key in book.rules:
            raise ValueError("Duplicate source key")
        book.rules[key] = rule
        rule["order"] = index
        excluded = reason(rule, stage)
        objects = [] if excluded else candidates(rule, graph)
        if not objects:
            book.excluded[key] = excluded or "NO_OBJECT"
        for obj in objects:
            book.expected[key, stage, obj["key"], obj["scope"]] = (rule, obj)
    return book
