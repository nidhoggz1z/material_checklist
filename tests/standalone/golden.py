"""Compare manually specified materials before projecting away their identity."""
from collections import Counter
from dataclasses import dataclass

from checklist.results.owners import targets


@dataclass(frozen=True)
class Material:
    owner: str
    role: str
    object_key: str
    stage: str
    directory: tuple[str, ...]
    name: str
    requirement: str


def extract(report):
    objects = targets(report["graph"])
    rows = []
    for item in report["items"]:
        key = item["object"]
        owner = objects[objects[key]["owner"]]
        rows.append(Material(owner["name"], owner["role"], key, item["stage"],
                             tuple(item["directory"]), item["name"], item.get("requirement", "")))
    return rows


@dataclass
class Differences:
    missing: list
    extra: list
    wrong_owner: list
    wrong_stage: list
    order: bool

    @property
    def changed(self):
        return bool(self.missing or self.extra or self.order)


def compare(expected, actual):
    wanted, found = Counter(expected), Counter(actual)
    missing = list((wanted - found).elements())
    extra = list((found - wanted).elements())
    ownership, stages = [], []
    # Pair only residual occurrences. Exact matches have already been consumed.
    unmatched = extra.copy()
    for a in missing:
        candidates = [b for b in unmatched if (a.name, a.directory, a.requirement)
                      == (b.name, b.directory, b.requirement)]
        if not candidates:
            continue
        def owner(row):
            return row.owner, row.role, row.object_key

        b = min(candidates, key=lambda row: (owner(a) != owner(row), a.stage != row.stage))
        unmatched.remove(b)
        if owner(a) != owner(b):
            ownership.append((a, b))
        if a.stage != b.stage:
            stages.append((a, b))

    def common(rows):
        remaining = wanted & found
        for row in rows:
            if remaining[row]:
                remaining[row] -= 1
                yield row

    return Differences(missing, extra, ownership, stages, list(common(expected)) != list(common(actual)))
