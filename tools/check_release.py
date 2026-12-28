"""Fail closed on unsafe Git history, unverified test logs or a mismatched offline delivery."""
import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[1]
DOCS = "docs/standalone/"
SCRIPTS = ("release.sh", "restore.sh", "rollback.sh", "show.sh", "start.sh", "stop.sh")
REQUIRED = (*SCRIPTS, "DEPLOYMENT.md", "HANDOFF.md", "Dockerfile", "deploy/public_manifest.txt",
            "deploy/check_storage.py", "deploy/build_offline.py", "deploy/config.mineru.env.example",
            "deploy/k8s/deployment-mineru.yaml", "deploy/k8s/ingress.yaml", "deploy/k8s/service.yaml",
            DOCS + "材料清单服务接口文档.md", DOCS + "CP报错信息汇总与排查手册.md",
            DOCS + "业务筛选与校验规则确认清单.md")
LIMIT = 1024 * 1024
CREDENTIAL = re.compile(
    rb"sk-[\w-]{20,}|gh[pousr]_[\w]{30,}|github_pat_[\w]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    rb"|(?:api[_-]?key|password|secret|token)[\"']?\s*[:=]\s*[\"'][\w./+=-]{12,}[\"']", re.I)
PRIVATE = re.compile(rb"(?<![\d.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\."
                     rb"\d{1,3}\.\d{1,3}(?![\d.])")
BLOCKED = {"list", "rules", "log", "logs", "task_storage", "diagnostics", "dist", "ocr_models", "credentials"}


# Exact regex matches only. See release.md for the purpose of each synthetic fixture.
REVIEWED_FIXTURES = {
    ("tests/standalone/test_run_log.py",
     "e852d5891a77a3603fab3f600efdf7accbafd5f936d7f461ca2c591382d22e09"),
    ("tests/standalone/test_diagnostics.py",
     "898707447403931d9280cf7cc06afff39228b5d412e63be0430d57e2e4340870"),
    ("tests/task_integration_fixture.py",
     "cc18ff7feb2ce3b604b6e4a0f2c3bc41a42ac500f08eae686d7e3dcabdb2e30d"),
    ("tests/test_approval_extractor.py",
     "1ade844c52913cb9f75579f6bb9f279bb4725f20867b9707941c04549e10fe5c"),
    ("tests/test_model_client.py",
     "af4b11811ad2fd182cc4b0fdec21c8967c458be92952b240ab61297ad6e82bbe"),
    ("tests/test_model_client.py",
     "7a965003e3e14ece2ee0cb7c6a6ee826faa3dfb2fd6e49b69a68f7a591d35c4d"),
    ("tests/test_service_log.py",
     "5a97ad74a2f6faee583c3299d23cfa5fe6c4467007f3268a2af6656b846ecdec"),
    ("tests/test_task_app_lifecycle.py",
     "cf8a4c7dc8076c8d51b271c692e6e830d516c62f400a8872eb189f8a73dc8565"),
    ("tests/test_task_pipeline.py",
     "191716c0ac8032c4be18d02a130dbba83933681304625f5ab7f7cb49d3cc13a5"),
    ("tests/test_task_settings.py",
     "5d12e5e2ce3d474901af403e1894538f05dcd602229620cc82955509fb9da414"),
    ("tests/test_task_packaged_http.py",
     "955d289a252e33699959ed2a8eb294052d2af62fecd75308e674ada7bf37aa58"),
}


def scan(name, raw):
    path = PurePosixPath(name.lower())
    allowed = {".md", ".py", ".sh", ".txt", ".toml", ".yaml", ".json", ".sql", ".example"}
    if (path.suffix not in allowed and name not in {".gitignore", ".gitattributes", ".dockerignore",
                                                    "Dockerfile", "deploy/Dockerfile.base"}
            or BLOCKED.intersection(path.parts[:-1]) - ({"diagnostics"} if name.startswith(
                "src/checklist/diagnostics/") else set())
            or b"\x00" in raw or raw.startswith((b"PK\x03\x04", b"%PDF-", b"version https://git-lfs"))):
        return ["restricted-file"]
    credential = any((name, sha256(hit.group()).hexdigest()) not in REVIEWED_FIXTURES
                     for hit in CREDENTIAL.finditer(raw))
    return [reason for reason, hit in (("size", len(raw) > LIMIT), ("credential", credential),
                                      ("private-address", PRIVATE.search(raw))) if hit]


def audit(root, base):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args])

    def tree(commit):
        entries = {}
        for record in git("ls-tree", "-rlz", commit).split(b"\0"):
            if record:
                meta, path = record.split(b"\t", 1)
                mode, kind, oid, size = meta.split()
                entries[path.decode()] = (mode, oid, size)
        return entries

    base = git("rev-parse", "--verify", "--end-of-options", base + "^{commit}").strip().decode()
    git("merge-base", "--is-ancestor", base, "HEAD")
    original, head = tree(base), tree("HEAD")
    commits = git("rev-list", base + "..HEAD").decode().splitlines()
    ancestry = git("rev-list", base).decode().splitlines()
    findings = {"inherited": set(), "current": set(), "history": set()}
    seen = set()
    # Visit the tip first. Historical blobs include files removed before HEAD.
    blobs = {}
    for commit in ["HEAD", *commits, *ancestry]:
        for name, entry in (head if commit == "HEAD" else tree(commit)).items():
            if (name, entry) in seen:
                continue
            seen.add((name, entry))
            mode, oid, size = entry
            scope = "history" if commit != "HEAD" else "inherited" if original.get(name) == entry else "current"
            if mode not in {b"100644", b"100755"}:
                reasons = ["link"]
            elif int(size) > LIMIT:
                reasons = ["size"]
            else:
                blobs.setdefault(oid, []).append((scope, name))
                continue
            findings[scope].update(f"{name}:{r}" for r in reasons)
    data = subprocess.check_output(["git", "-C", str(root), "cat-file", "--batch"],
                                   input=b"".join(oid + b"\n" for oid in blobs))
    pos = 0
    for oid, paths in blobs.items():
        end = data.index(b"\n", pos)
        actual, kind, length = data[pos:end].split()
        if actual != oid or kind != b"blob":
            raise ValueError("Unexpected Git object")
        pos = end + 1 + int(length)
        for scope, name in paths:
            findings[scope].update(f"{name}:{r}" for r in scan(name, data[end+1:pos]))
        pos += 1
    for commit in [*commits, *ancestry]:
        for reason in scan("message.md", git("show", "-s", "--format=%B", commit)):
            findings["history"].add(f"{commit[:12]}:{reason}")
    return dict(commits=len(commits), **{k: sorted(v) for k, v in findings.items()})


def missing(root):
    return [name for name in REQUIRED if not (root / name).is_file() or not (root / name).stat().st_size]


def read_log(path):
    data = path.read_bytes()
    return data.decode("utf16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")


def passed(log, skips=0):
    summary = "OK" if not skips else f"OK (skipped={skips})"
    return (len(re.findall(r"^Ran \d+ tests? in ", log, re.M)) == 1
            and bool(re.search(r"(?m)^Ran [1-9]\d* tests? in [\d.]+s\s+" + re.escape(summary) + r"\s*\Z", log))
            and not re.search(r"^(?:FAIL|ERROR):", log, re.M))


def sealed(root):
    paths = list(root.rglob("*"))
    if not (root / "SHA256SUMS").is_file():
        return False
    if any(p.is_symlink() or p.is_junction() for p in [root, *paths]):
        return False
    expected = {p.relative_to(root).as_posix() for p in paths if p.is_file()} - {"SHA256SUMS"}
    if not expected:
        return False
    for line in (root / "SHA256SUMS").read_text(encoding="utf8").splitlines():
        digest, _, name = line.partition("  ")
        if name not in expected:
            return False
        expected.remove(name)
        with (root / name).open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != digest:
                return False
    return not expected


def verify_bundle(context, bundle, image, version, *, mineru_url=None):
    from checklist.catalog.versions import PARSER_VERSION, _version
    from checklist.catalog.publish import _build_indexes

    if not sealed(context) or not sealed(bundle):
        raise ValueError("Unsealed delivery")
    listed = (ROOT / "deploy/public_manifest.txt").read_text().splitlines()
    paths = {p.relative_to(context).as_posix() for p in (context / "src").rglob("*") if p.is_file()}
    if paths != set(listed) or len(paths) != len(listed):
        raise ValueError("Source inventory mismatch")
    mineru = not (context / "ocr_models").exists()
    template = "deploy/config.mineru.env.example" if mineru else "deploy/config.env.example"
    for name in [*listed, "Dockerfile", ".dockerignore"]:
        if not name.startswith(("src/", "Dockerfile", ".dockerignore")) or scan(name, (ROOT / name).read_bytes()):
            raise ValueError("Unsafe source")
        expected_source = (ROOT / name).read_bytes()
        if mineru and name == "Dockerfile":
            expected_source = expected_source.replace(b"\r\n", b"\n").replace(
                b"COPY ocr_models/ /opt/checklist/ocr_models/", b"ENV CHECKLIST_OCR_BACKEND=mineru")
        if expected_source != (context / name).read_bytes():
            raise ValueError("Stale source")
    wheels = {f"internal/wheelhouse/{p.name}": p for p in (context / "wheelhouse").glob("*.whl")}
    lock = context / "requirements-linux-amd64.txt"
    hashes = re.findall(r"--hash=sha256:([0-9a-f]{64})", lock.read_text())
    if not wheels or sorted(hashes) != sorted(sha256(p.read_bytes()).hexdigest() for p in wheels.values()):
        raise ValueError("Wheel lock mismatch")
    combined = sha256()
    for i, part in enumerate(sorted(bundle.glob("huanban.tar_*"))):
        if part.name != f"huanban.tar_{i:03}":
            raise ValueError("Unexpected part number")
        with part.open("rb") as stream:
            file_digest(stream, lambda: combined)
    with (bundle / "huanban.tar").open("rb") as stream:
        if file_digest(stream, "sha256").digest() != combined.digest():
            raise ValueError("Split archive mismatch")
    with tarfile.open(bundle / "huanban.tar") as archive:
        def read(name):
            return archive.extractfile(name).read()

        files = [m.name for m in archive if m.isfile()]
        images = [name for name in files if re.fullmatch(r"[\w.-]+\.tar\.gz", name)]
        expected = {"checklist.env.example": ROOT / template, **wheels, "internal/" + lock.name: lock, "build-SHA256SUMS": context / "SHA256SUMS",
                    **{s: ROOT / s for s in (*SCRIPTS, "DEPLOYMENT.md")}}
        if (len(images) != 1 or len(files) != len(set(files)) or any(not (m.isdir() or m.isfile()) for m in archive)
                or set(files) != set(expected) | {"image.id", "image.version", "internal/rules.tar", "internal/SHA256SUMS", *images}
                or images != [bundle.name + ".tar.gz"]
                or not bundle.name.endswith("-" + read("image.version").decode().strip())
                or read("image.id").decode().strip() != image):
            raise ValueError("Unexpected delivery inventory or image")
        for name, path in expected.items():
            content = path.read_bytes()
            if mineru and name == "checklist.env.example" and mineru_url:
                if not re.fullmatch(r"[a-zA-Z0-9_.:/-]+", mineru_url):
                    raise ValueError("Invalid site endpoint")
                content = re.sub(rb"(?m)^CHECKLIST_MINERU_URL=.*",
                                 b"CHECKLIST_MINERU_URL=" + mineru_url.encode("ascii"), content)
            if read(name) != content:
                raise ValueError("Bundle contents differ")
        sums = read("internal/SHA256SUMS").decode().splitlines()
        internal = {name for name in files if name.startswith("internal/")} - {"internal/SHA256SUMS"}
        for line in sums:
            digest, _, suffix = line.partition("  ")
            name = "internal/" + suffix
            if name not in internal or sha256(read(name)).hexdigest() != digest:
                raise ValueError("Unsealed dependency")
            internal.remove(name)
        if internal:
            raise ValueError("Missing checksum")
        with tarfile.open(fileobj=archive.extractfile("internal/rules.tar")) as rules:
            manifest = json.load(rules.extractfile("publication.json"))
            raw = {}
            for row in manifest["files"]:
                path = row["path"]
                if PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts or "\\" in path:
                    raise ValueError("Invalid archived path")
                raw[path] = rules.extractfile(path).read()
                if len(raw[path]) != row["size"] or sha256(raw[path]).hexdigest() != row["sha256"]:
                    raise ValueError("Rule digest mismatch")
            if (sorted(rules.getnames()) != sorted(["publication.json", *raw])
                    or any(not m.isfile() for m in rules) or _version(manifest, PARSER_VERSION) != version):
                raise ValueError("Invalid rule version")
            _build_indexes(raw)
    return {"source": len(paths), "wheels": len(wheels), "rules": len(raw), "image": image}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="origin/main")
    parser.add_argument("--mineru-url", help="Expected MINERU_URL supplied to huanban_tar.sh")
    for name in ("context", "bundle", "regression", "full", "bash", "baseline"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    report = audit(ROOT, args.base)
    report["missing"] = missing(ROOT)
    report["dirty"] = bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT))
    report["bad_logs"] = [p.name for p, skips in [(args.regression, 0), (args.full, 6), (args.bash, 0)]
                          if not passed(read_log(p), skips)]
    baseline = json.loads(args.baseline.read_text(encoding="utf8"))
    try:
        if baseline["status"] != "PASS":
            raise ValueError("Baseline failed")
        report["bundle"] = verify_bundle(args.context, args.bundle, args.image, baseline["version"], mineru_url=args.mineru_url)
    except Exception as exc:
        report["bundle_error"] = type(exc).__name__
    print(json.dumps(report, indent=2))
    return int(any(v for k, v in report.items() if k not in {"commits", "bundle"}))


if __name__ == "__main__":
    raise SystemExit(main())
