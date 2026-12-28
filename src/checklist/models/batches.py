import json

from .profiles import DEFAULT_MAX_TOKENS


def size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def partition(items, context, count, input_limit=None, output_limit=DEFAULT_MAX_TOKENS):
    batches, current = [], []
    overhead = size(dict(context, items=[])) if input_limit is not None else 0
    used, expected = overhead, 0
    for item in items:
        cost, answer = (size(item)+1 if input_limit is not None else 0), size(item["key"])+200
        if (input_limit is not None and cost+overhead > input_limit) or answer > output_limit or count < 1:
            raise ValueError(f"Decision unit exceeds capacity: {item['key']}")
        if len(current) >= count or (input_limit is not None and used+cost > input_limit) or expected+answer > output_limit:
            batches.append(dict(context, items=current))
            current, used, expected = [], overhead, 0
        current.append(item)
        used += cost
        expected += answer
    if current:
        batches.append(dict(context, items=current))
    return batches
