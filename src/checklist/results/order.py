def ordered(items, registry):
    positions = {k:i for i,k in enumerate(registry)}
    directories = {}
    for item in items:
        key = tuple(item["directory"])
        directories[key] = min(directories.get(key, float("inf")), item["order"])

    def position(row):
        path = tuple(row["directory"])
        return (row["stage"] != "签约", not path, directories[path], path, row["order"],
                positions[row["object"]], row["key"], row["name"])

    return [dict(r,displayIndex=i) for i,r in enumerate(sorted(items,key=position),1)]
