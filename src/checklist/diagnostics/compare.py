
"""Compare ordered CP rows, repeated instances, and source evidence."""
from collections import Counter
import json


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _rows(report):
    return [{key: value for key, value in row.items() if key != "displayIndex"}
            for row in report.get("projection", {}).get("rows", [])]


def compare(before, after):
    old, new = _rows(before), _rows(after)
    left, right = Counter(map(canonical, old)), Counter(map(canonical, new))
    removed = [json.loads(row) for row in sorted((left-right).elements())]
    added = [json.loads(row) for row in sorted((right-left).elements())]
    differences = [i for i in range(max(len(old), len(new)))
                   if i >= len(old) or i >= len(new) or old[i] != new[i]]
    fields = ("audit", "trace", "facts", "directives", "phrases", "excluded", "items")
    evidence = [field for field in fields if before.get(field) != after.get(field)]
    old_owners = Counter((row.get("materialName"), row.get("materialOwner")) for row in removed)
    new_owners = Counter((row.get("materialName"), row.get("materialOwner")) for row in added)
    changed_owners = sorted({name for name, _ in old_owners} & {name for name, _ in new_owners})
    return {"equal": not differences and not evidence, "removed": removed, "added": added,
            "orderChanged": bool(differences) and not (removed or added),
            "differentPositions": [index + 1 for index in differences],
            "ownersChanged": changed_owners, "evidenceChanged": bool(evidence), "evidenceFields": evidence}
