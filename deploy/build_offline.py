"""Prepare the explicitly listed source, Linux wheels and local OCR models."""
import argparse
import io
import json
from hashlib import file_digest
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
BASE = "python:3.12-slim-bullseye"
MODEL_NAMES = ("PP-OCRv5_mobile_det", "PP-OCRv5_mobile_rec")
ENGLISH_MODEL = "en_PP-OCRv5_mobile_rec"
MODEL_FILES = ("inference.json", "inference.pdiparams", "inference.yml")


def regular(root, relative):
    path = root / relative
    for item in (path, *path.parents):
        if item == root:
            break
        if item.is_symlink() or item.is_junction():
            raise ValueError(f"Linked input: {relative}")
    if (root.is_symlink() or root.is_junction()) or not path.is_file():
        raise ValueError(f"Missing input: {relative}")
    return path


def source_files():
    manifest = ROOT / "deploy/public_manifest.txt"
    for entry in manifest.read_text(encoding="utf-8").splitlines():
        relative = Path(entry)
        if relative.is_absolute() or ".." in relative.parts or relative.parts[:1] != ("src",):
            raise ValueError(f"Invalid source path: {entry}")
        yield regular(ROOT, relative), relative.relative_to("src")


def source_archive(output):
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as staging:
        candidate = Path(staging) / "sources.tar"
        with tarfile.open(candidate, "w", format=tarfile.PAX_FORMAT) as archive:
            for path, relative in source_files():
                archive.add(path, arcname=relative.as_posix(), recursive=False)
        candidate.replace(output)


def checksum(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _canonical(name):
    return re.sub(r"[-_.]+", "-", name.lower())


def _requirements(mineru):
    return ROOT / "src" / ("requirements-mineru.txt" if mineru else "requirements.txt")


def _wheels(directory, mineru=False):
    wheels = {}
    for candidate in sorted(directory.glob("*.whl")):
        wheel = regular(directory, candidate.name)
        name, version, *tags = wheel.stem.split("-")
        if len(tags) not in (3, 4):
            raise ValueError(f"Invalid wheel filename: {wheel.name}")
        platform = tags[-1]
        if platform != "any" and not all(
            tag.endswith("_x86_64") and tag.startswith(("linux_", "manylinux"))
            for tag in platform.split(".")
        ):
            raise ValueError(f"Expected Linux amd64 wheels: {wheel.name}")
        key = _canonical(name)
        if key in wheels:
            raise ValueError(f"Multiple wheels for {name}")
        wheels[key] = (version, wheel)
    if mineru and any(name.startswith("paddle") for name in wheels):
        raise ValueError("Use a separate MinerU wheelhouse without Paddle")
    for key in (() if mineru else ("paddlepaddle", "paddleocr")):
        if key not in wheels:
            raise ValueError(f"Missing {key} CPU wheel for Linux amd64")
    for line in _requirements(mineru).read_text(encoding="utf-8").splitlines():
        requirement = line.partition("#")[0].strip()
        if requirement:
            name, version = requirement.split("==", 1)
            entry = wheels.get(_canonical(name.split("[")[0]))
            if entry is None or entry[0] != version:
                raise ValueError(f"Missing locked dependency: {requirement}")
    return wheels


def stage(output, wheelhouse, models):
    if output.exists():
        raise ValueError("Build context output already exists")
    mineru = models is None
    wheels = _wheels(wheelhouse, mineru)
    expected = () if mineru else MODEL_NAMES + ((ENGLISH_MODEL,) if (models / ENGLISH_MODEL).exists() else ())
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as staging:
        context = Path(staging) / "context"
        context.mkdir()
        for name in ("Dockerfile", ".dockerignore"):
            shutil.copyfile(regular(ROOT, name), context / name)
        if mineru:
            dockerfile = context / "Dockerfile"
            text = dockerfile.read_text(encoding="utf-8").replace(
                "COPY ocr_models/ /opt/checklist/ocr_models/", "ENV CHECKLIST_OCR_BACKEND=mineru")
            dockerfile.write_text(text, encoding="utf-8", newline="\n")
        for path, relative in source_files():
            destination = context / "src" / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, destination)
        (context / "wheelhouse").mkdir()
        locked = []
        for name, (version, wheel) in sorted(wheels.items()):
            shutil.copyfile(wheel, context / "wheelhouse" / wheel.name)
            locked.append(f"{name}=={version} --hash=sha256:{checksum(wheel)}")
        (context / "requirements-linux-amd64.txt").write_text("\n".join(locked) + "\n", encoding="utf-8")
        for name in expected:
            target = context / "ocr_models" / name
            target.mkdir(parents=True)
            for filename in MODEL_FILES:
                model = regular(models, Path(name) / filename)
                shutil.copyfile(model, target / filename)
        paths = sorted(path for path in context.rglob("*") if path.is_file())
        (context / "SHA256SUMS").write_text(
            "".join(f"{checksum(path)}  {path.relative_to(context).as_posix()}\n" for path in paths),
            encoding="utf-8", newline="\n")
        context.rename(output)


def download_wheels(output, base, mineru=False):
    if output.exists():
        raise ValueError("Wheelhouse output already exists")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as staging:
        destination = Path(staging) / "wheelhouse"
        destination.mkdir()
        subprocess.run([
            "docker", "run", "--rm", "--platform", "linux/amd64",
            "--mount", f"type=bind,source={_requirements(mineru)},target=/requirements.txt,readonly",
            "--mount", f"type=bind,source={destination},target=/wheelhouse",
            base, "python", "-m", "pip", "download", "--only-binary=:all:", "--timeout", "120",
            "--dest", "/wheelhouse", "-r", "/requirements.txt",
        ], check=True)
        _wheels(destination, mineru)
        destination.rename(output)


def rule_archive(source, output):
    import sys
    sys.path.insert(0, str(ROOT / "src"))
    from checklist.catalog.publish import MARKER, MAPPING, _build_indexes, _from_directory, _manifest

    marker = regular(source, MARKER).read_bytes()
    manifest, files = _from_directory(source)
    if not files:
        raise ValueError("Rule inventory is empty")
    declared = _manifest(marker)
    if MAPPING in files:
        # Freeze the site's current editable workbook, retaining all other checksums.
        current = next(row for row in manifest["files"] if row["path"] == MAPPING)
        for row in declared["files"]:
            if row["path"] == MAPPING:
                row.update(current)
        _build_indexes(files)
        marker = json.dumps(declared, ensure_ascii=False, indent=2).encode()
    if declared != manifest:
        raise ValueError("Rule files do not match the published version marker")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as staging:
        candidate = Path(staging) / "rules.tar"
        with tarfile.open(candidate, "w", format=tarfile.PAX_FORMAT) as archive:
            for name, data in {MARKER: marker, **files}.items():
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
        candidate.replace(output)
    output.with_suffix(output.suffix + ".sha256").write_text(
        f"{checksum(output)}  {output.name}\n", encoding="utf-8", newline="\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    children = parser.add_subparsers(dest="command", required=True)
    for command in ("stage", "wheels", "rules"):
        children.add_parser(command).add_argument("--output", required=True, type=Path)
    children.choices["stage"].add_argument("--wheelhouse", required=True, type=Path)
    mode = children.choices["stage"].add_mutually_exclusive_group(required=True)
    mode.add_argument("--models", type=Path)
    mode.add_argument("--mineru", action="store_true", help="Build without local OCR weights")
    children.choices["wheels"].add_argument("--mineru", action="store_true")
    children.choices["wheels"].add_argument("--base", default=BASE)
    children.choices["rules"].add_argument("--source", required=True, type=Path)
    args = parser.parse_args(argv)
    output = args.output.absolute()
    try:
        if args.command == "stage":
            stage(output, args.wheelhouse.resolve(), None if args.mineru else args.models.resolve())
        elif args.command == "wheels":
            download_wheels(output, args.base, args.mineru)
        else:
            rule_archive(args.source.resolve(), output)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
