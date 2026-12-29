"""Validate a completed source directory before publishing one rule version."""
from dataclasses import asdict
from hashlib import sha256
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat

from phrase_rules import FILENAME

from .inventory import RuleLayoutError, index_word, source_identity
from .mapping import MAPPING, MappingError, product_templates
from .phrases import PhraseLayoutError, index_phrases
from .versions import PublicationError, RuleVersions


MARKER = "publication.json"
_LOGGER = logging.getLogger("checklist.catalog")
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _safe_name(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if (not name or path.is_absolute() or name != path.as_posix() or ".." in path.parts
            or ":" in name or "\\" in name or "\x00" in name):
        raise PublicationError("Invalid rule file path in manifest")
    return path


def _fingerprint(info) -> tuple[int, ...]:
    # On Windows, path stat and CRT fstat report different ctime semantics.
    identity_time = info.st_birthtime_ns if os.name == "nt" else info.st_ctime_ns
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, identity_time


def _assert_regular_path(root: Path, relative: str) -> Path:
    current = root
    if current.is_symlink() or current.is_junction():
        raise PublicationError("Linked rule directory is not allowed")
    for part in _safe_name(relative).parts:
        current = current / part
        if current.is_symlink() or current.is_junction():
            raise PublicationError("Linked rule entries are not allowed")
    return current


def _read_file(root: Path, relative: str) -> bytes:
    path = _assert_regular_path(root, relative)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise PublicationError("Rule entries must be regular files")
    with path.open("rb") as stream:
        if _fingerprint(os.fstat(stream.fileno())) != _fingerprint(before):
            raise PublicationError("Rule file identity changed during open")
        contents = stream.read(before.st_size + 1)
        after = os.fstat(stream.fileno())
    path = _assert_regular_path(root, relative)
    if not (_fingerprint(before) == _fingerprint(after) == _fingerprint(path.lstat())
            and len(contents) == before.st_size):
        raise PublicationError("Rule file changed during read")
    return contents


def _file_names(root: Path) -> list[str]:
    if not root.is_dir():
        raise PublicationError("Rules source directory is unavailable")
    files = []
    for directory, subdirs, names in os.walk(root, onerror=_walk_error):
        for child in (Path(directory) / name for name in (*subdirs, *names)):
            _assert_regular_path(root, child.relative_to(root).as_posix())
        for name in names:
            if Path(directory) == root and name == MAPPING:
                files.append(name)
            elif not name.startswith("~$") and (name.endswith("材料清单.docx") or name == FILENAME):
                files.append((Path(directory) / name).relative_to(root).as_posix())
    return sorted(files)


def _walk_error(error: OSError) -> None:
    raise error


def _from_directory(root: Path) -> tuple[dict, dict[str, bytes]]:
    raw = {name: _read_file(root, name) for name in _file_names(root)}
    return {"schema": 1, "files": [{"path": name, "size": len(data), "sha256": sha256(data).hexdigest()}
                                   for name, data in raw.items()]}, raw


def manifest_for(root: Path) -> dict:
    return _from_directory(Path(root).absolute())[0]


def _manifest(raw: bytes) -> dict:
    manifest = json.loads(raw.decode("utf-8"))
    if (not isinstance(manifest, dict) or set(manifest) != {"schema", "files"}
            or type(manifest["schema"]) is not int or manifest["schema"] != 1
            or not isinstance(manifest["files"], list)):
        raise PublicationError("Unsupported rule manifest format")

    names = []
    for entry in manifest["files"]:
        if (not isinstance(entry, dict) or set(entry) != {"path", "size", "sha256"}
                or not isinstance(entry["path"], str) or type(entry["size"]) is not int
                or entry["size"] < 1 or not isinstance(entry["sha256"], str) or not _DIGEST.fullmatch(entry["sha256"])):
            raise PublicationError("Invalid rule entry metadata")
        names.append(_safe_name(entry["path"]).as_posix())
    if sorted(names) != names or len({name.casefold() for name in names}) != len(names):
        raise PublicationError("Rule entries must be sorted and unique")
    return manifest


def _build_indexes(raw_files: dict[str, bytes]) -> dict:
    indexes = {"word": [], "grc": [], "phrases": None}
    identities = {"WORD": set(), "GRC": set()}
    for name, raw in raw_files.items():
        filename = PurePosixPath(name).name
        if name == MAPPING:
            continue
        if filename == FILENAME:
            if indexes["phrases"] is not None:
                raise PublicationError("Duplicate phrase workbook")
            indexes["phrases"] = asdict(index_phrases(raw))
        elif filename.endswith("材料清单.docx") and not filename.startswith("~$"):
            source, name = source_identity(filename)
            identity = name.casefold()
            if identity in identities[source]:
                raise PublicationError("Duplicate product within a rule source")
            identities[source].add(identity)
            indexes[source.lower()].append(asdict(index_word(filename, raw)))
        else:
            raise PublicationError("Unsupported rule entry in manifest")
    if not indexes["word"] or not indexes["grc"] or indexes["phrases"] is None:
        raise PublicationError("Incomplete Word, GRC and phrase rule set")
    if MAPPING in raw_files:
        indexes["product_templates"] = product_templates(
            raw_files[MAPPING], {row["product"] for row in indexes["word"]})
    return indexes


class Publisher:
    def __init__(self, versions: RuleVersions):
        self.versions = versions

    def detect(self, root: Path) -> str | None:
        root = Path(root).absolute()
        try:
            marker = _read_file(root, MARKER)
        except FileNotFoundError:
            return None
        except (OSError, ValueError, RuntimeError) as error:
            raise self._invalid(error) from None
        try:
            manifest = _manifest(marker)
            raw_files = {}
            for entry in manifest["files"]:
                raw = _read_file(root, entry["path"])
                if entry["path"] == MAPPING:
                    # Only this declared workbook can change independently of the marker.
                    entry.update(size=len(raw), sha256=sha256(raw).hexdigest())
                elif len(raw) != entry["size"] or sha256(raw).hexdigest() != entry["sha256"]:
                    raise PublicationError(f"Rule input digest mismatch: {entry['path']}")
                raw_files[entry["path"]] = raw
            indexes = _build_indexes(raw_files)
            if MAPPING in raw_files and raw_files[MAPPING] != _read_file(root, MAPPING):
                raise MappingError("映射表在加载时发生变化，将重试")
            if marker != _read_file(root, MARKER):
                raise PublicationError("Rule publication marker changed during indexing")
            return self.versions.publish(manifest, indexes, raw_files)
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
            raise self._invalid(error) from None

    def import_directory(self, root: Path) -> str:
        try:
            manifest, raw_files = _from_directory(Path(root).absolute())
            return self.versions.publish(manifest, _build_indexes(raw_files), raw_files)
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
            raise self._invalid(error) from None

    @staticmethod
    def _invalid(error: Exception) -> PublicationError:
        _LOGGER.warning("Rule publication failed (%s)", error if isinstance(error, MappingError) else type(error).__name__)
        if isinstance(error, (PublicationError, RuleLayoutError, PhraseLayoutError)):
            return PublicationError(str(error))
        return PublicationError(f"Rule update unavailable ({type(error).__name__})")
