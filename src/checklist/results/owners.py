def targets(graph):
    records = [graph["business"], *graph["roles"], *graph["contracts"], *graph["assets"]]
    records.extend(dict(graph["business"], **d) for d in graph.get("draws", []))
    return {o["key"]: o for o in records}


def display(obj, registry, directory, material):
    owner = registry[obj["owner"]]
    name, role = owner["name"], owner["role"]
    title = "-".join([name, *directory[:1], material])
    if obj["kind"] == "asset":
        title += f"（{obj['asset']}）"
    elif obj["kind"] == "contract" and obj.get("number"):
        title += f"（{obj['number']}）"
    return dict(materialName=title, materialOwner=name if name == role else f"{name}（{role}）")
