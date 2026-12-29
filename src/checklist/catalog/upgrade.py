"""Install new rule supplements on a site with an existing publication."""
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import tarfile
from tempfile import NamedTemporaryFile

from .inventory import source_identity
from .publish import (MARKER, MAPPING, PublicationError, _assert_regular_path,
                      _build_indexes, _manifest, _read_file)


def upgrade(root: Path, archive: Path) -> None:
    old = _read_file(root, MARKER)
    manifest = _manifest(old)
    entries = {entry["path"] for entry in manifest["files"]}
    identities = {source_identity(PurePosixPath(name).name) for name in entries
                  if name.endswith("材料清单.docx")}
    additions = {}
    with tarfile.open(archive) as bundle:
        offered = _manifest(bundle.extractfile(MARKER).read())
        for entry in offered["files"]:
            name = entry["path"]
            path = PurePosixPath(name)
            if name in entries:
                continue
            if name != MAPPING:
                if path.parent != PurePosixPath("补充GRC") or not name.endswith("GRC材料清单.docx"):
                    continue
                if source_identity(path.name) in identities:
                    continue
            target = _assert_regular_path(root, name)
            if target.exists():
                data = _read_file(root, name)
            else:
                data = bundle.extractfile(name).read()
                if len(data) != entry["size"] or sha256(data).hexdigest() != entry["sha256"]:
                    raise PublicationError("Invalid packaged supplement")
                additions[target] = data
            manifest["files"].append(dict(path=name, size=len(data), sha256=sha256(data).hexdigest()))
    if len(entries) == len(manifest["files"]):
        return

    # Check compatibility before publishing any changes to the running site.
    manifest["files"].sort(key=lambda row: row["path"])
    contents = json.dumps(manifest, ensure_ascii=False, indent=2).encode()
    _manifest(contents)
    files = {}
    for entry in manifest["files"]:
        name = entry["path"]
        data = additions.get(root / name)
        if data is None:
            data = _read_file(root, name)
        if name != MAPPING and (len(data) != entry["size"] or sha256(data).hexdigest() != entry["sha256"]):
            raise PublicationError("Existing rule differs from its publication marker")
        files[name] = data
    _build_indexes(files)
    for target, data in additions.items():
        target.parent.mkdir(exist_ok=True)
        with target.open("xb") as stream:
            stream.write(data)
    with NamedTemporaryFile(dir=root, delete=False) as stream:
        stream.write(contents)
        temporary = Path(stream.name)
    try:
        if _read_file(root, MARKER) != old:
            raise PublicationError("Site publication changed during upgrade")
        temporary.replace(root / MARKER)
    finally:
        temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    upgrade(Path("/rules"), Path("/tmp/rules.tar"))
