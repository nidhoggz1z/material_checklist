def leaves(tree):
    yield from tree["leaves"]
    for child in tree["children"]:
        yield from leaves(child)


def build(items, rows):
    root = dict(children=[], leaves=[])
    for item, row in zip(items, rows, strict=True):
        node = root
        for name in item["directory"]:
            child = next((c for c in node["children"] if c["name"] == name), None)
            if child is None:
                child = dict(name=name, children=[], leaves=[])
                node["children"].append(child)
            node = child
        node["leaves"].append(dict(displayIndex=item["displayIndex"], row=row.copy()))
    for i, leaf in enumerate(leaves(root),1):
        leaf["itemId"] = f"R{i:04d}"
    return root
