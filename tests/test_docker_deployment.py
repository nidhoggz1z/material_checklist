"""Verify offline handover shell entry points under Linux or WSL."""
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest


@unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "Requires Linux Bash")
class DockerDeploymentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="offline deploy ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.deploy = self.root / "target"
        self.context = self.root / "context"
        self.context.mkdir()
        (self.context / "wheelhouse").mkdir()
        (self.context / "wheelhouse/httpx.whl").write_bytes(b"wheel")
        (self.context / "requirements-linux-amd64.txt").write_bytes(b"lock")
        self.seal(self.context / "requirements-linux-amd64.txt", self.context / "SHA256SUMS")
        self.rules = self.root / "approved-rules.tar"
        marker = self.root / "publication.json"
        marker.write_text("{}")
        with tarfile.open(self.rules, "w") as archive:
            archive.add(marker, arcname="publication.json")
        self.seal(self.rules, self.rules.with_suffix(".tar.sha256"))
        (self.root / "list").mkdir()
        (self.root / "list/真实材料清单.docx").write_bytes(b"PRIVATE")
        (self.root / "checklist.env").write_bytes(b"SECRET")
        (self.root / "file-retrieval-2.2.tar.gz").write_bytes(b"fake image")
        source = Path(__file__).resolve().parents[1]
        for name in ("huanban_tar.sh", "release.sh", "start.sh", "stop.sh", "show.sh",
                     "restore.sh", "rollback.sh", "DEPLOYMENT.md"):
            shutil.copyfile(source / name, self.root / name)
        (self.root / "deploy").mkdir()
        shutil.copyfile(source / "deploy/config.mineru.env.example", self.root / "deploy/config.mineru.env.example")
        binary = self.root / "bin"
        binary.mkdir()
        docker = binary / "docker"
        docker.write_text("""#!/bin/bash
printf '%s\n' "$*" >> "$DOCKER_TEST_LOG"
if [ "$1" = save ]; then
    printf 'fake image contents'
    [ "${FAIL_SAVE:-0}" != 1 ] || exit 7
elif [ "$1 $2" = "container inspect" ]; then
    exit 1
elif [ "$1" = exec ] && [[ "$*" == *instanceId* ]]; then
    printf '%s\\n' "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" | tee "$DEPLOY_DIR/runtime/production/logs/service.json"
elif [ "$1 $2" = "image inspect" ]; then
    printf '%s\\n' "${INSPECT_ID:-sha256:local}"
fi
""")
        docker.chmod(0o755)
        self.log = self.root / "calls.txt"
        self.env = dict(os.environ, PATH=str(binary) + os.pathsep + os.environ["PATH"],
                        DOCKER_TEST_LOG=str(self.log), DEPLOY_DIR=str(self.deploy), APP_NAME="file-retrieval",
                        VERSION="2.2", API_PORT="18008", BUILD_CONTEXT=str(self.context), RULES_ARCHIVE=str(self.rules))

    def seal(self, source, receipt):
        receipt.write_text(f"{sha256(source.read_bytes()).hexdigest()}  {source.name}\n")

    def run_script(self, name, root=None):
        return subprocess.run(["bash", str((root or self.root) / name)], cwd="/", env=self.env,
                              text=True, capture_output=True)

    def package(self):
        result = self.run_script("huanban_tar.sh")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return self.root / "dist/file-retrieval-2.2"

    def configured(self, target):
        (target / "rules").mkdir(parents=True)
        (target / "credentials").mkdir()
        (target / "checklist.env").write_bytes(b"KEEP_CONFIG")
        (target / "rules/publication.json").write_bytes(b"KEEP_RULES")
        (target / "credentials/model.key").write_bytes(b"KEEP_SECRET")
        data = target / "runtime/production/data"
        data.mkdir(parents=True)
        (data / "state.sqlite").write_bytes(b"KEEP_DATA")

    def test_shared_log_group_reads_atomic_files_but_not_runtime_config(self):
        from checklist.diagnostics.report import _atomic_text
        from checklist.diagnostics.events import EventLog
        root = self.root / "logs"
        root.mkdir()
        root.chmod(0o2750)
        old = os.umask(0o027)
        try:
            target = root / "day" / "task" / "manifest.json"
            _atomic_text(target, "{}")
            EventLog._write_record(target.parent / "event.json", {})
            config = self.root / "data" / "runtime.json"
            _atomic_text(config, "{}")
        finally:
            os.umask(old)
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(target.parent.stat().st_mode & 0o2777, 0o2750)
        for path in target.parent.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o640)

    def test_start_missing_config_keeps_existing_container(self):
        result = self.run_script("start.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.log.exists())

    def test_release_preserves_config_checklists_and_runtime_data(self):
        self.configured(self.deploy)
        bundle = self.root / "extracted"
        with tarfile.open(self.package() / "huanban.tar") as archive:
            archive.extractall(bundle, filter="data")
        self.env.pop("VERSION")
        result = self.run_script("release.sh", bundle)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.deploy / "checklist.env").read_bytes(), b"KEEP_CONFIG")
        self.assertEqual((self.deploy / "rules/publication.json").read_bytes(), b"KEEP_RULES")
        self.assertEqual((self.deploy / "credentials/model.key").read_bytes(), b"KEEP_SECRET")
        self.assertEqual((self.deploy / "runtime/production/data/state.sqlite").read_bytes(), b"KEEP_DATA")
        calls = self.log.read_text()
        self.assertIn("load -i file-retrieval-2.2.tar.gz", calls)
        self.assertIn("file-retrieval:2.2", calls)
        self.assertEqual((self.deploy / "image.version").read_text().strip(), "2.2")
        self.assertNotIn("run -d", calls)
        result = self.run_script("start.sh", self.deploy)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("verified in", result.stdout)
        calls = self.log.read_text()
        self.assertIn("-p 18008:8000", calls)
        self.assertIn("target=/var/lib/checklist/production/rules,readonly", calls)
        self.assertIn("target=/var/lib/checklist/production/credentials,readonly", calls)
        result = self.run_script("rollback.sh", self.deploy)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.deploy / "runtime/production/data/state.sqlite").exists())

    def test_package_reassembles_and_contains_no_real_config(self):
        output = self.package()
        pieces = b"".join(p.read_bytes() for p in sorted(output.glob("huanban.tar_*")))
        self.assertEqual(pieces, (output / "huanban.tar").read_bytes())
        with tarfile.open(output / "huanban.tar") as archive:
            names = archive.getnames()
            self.assertFalse(any(name.startswith(("list/", "log/", "task_storage/")) for name in names))
            self.assertNotIn("checklist.env", names)
            self.assertEqual(archive.extractfile("checklist.env.example").read(),
                             (self.root / "deploy/config.mineru.env.example").read_bytes())
            self.assertEqual(archive.extractfile("image.version").read(), b"2.2\n")
            self.assertIn("rollback.sh", names)
            self.assertEqual(archive.extractfile("internal/rules.tar").read(), self.rules.read_bytes())
            self.assertEqual(archive.extractfile("internal/wheelhouse/httpx.whl").read(), b"wheel")
        checks = subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=output, capture_output=True)
        self.assertEqual(checks.returncode, 0, checks.stderr)
        self.assertIn("--network none", self.log.read_text())

    def test_unpack_release_and_upgrade_keep_everything_beside_scripts(self):
        where = self.root / "onsite with spaces"
        package = self.package() / "huanban.tar"
        self.env["DEPLOY_DIR"] = str(where)
        with tarfile.open(package) as archive:
            archive.extractall(where, filter="data")
        result = self.run_script("release.sh", where)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("run -d", self.log.read_text())
        # A classic engine may return the archived config ID instead of the manifest ID.
        config = "c" * 64
        (where / "manifest.json").write_text('[{"Config":"blobs/sha256/' + config + '"}]')
        image = where / "file-retrieval-2.2.tar.gz"
        with tarfile.open(image, "w:gz") as archive:
            archive.add(where / "manifest.json", arcname="manifest.json")
        self.env["INSPECT_ID"] = "sha256:" + "d" * 64
        self.assertNotEqual(self.run_script("release.sh", where).returncode, 0)
        self.env["INSPECT_ID"] = "sha256:" + config
        self.assertEqual(self.run_script("release.sh", where).returncode, 0)
        self.env.pop("INSPECT_ID")
        self.assertEqual((where / "rules/publication.json").read_text(), "{}")
        (where / "rules/publication.json").write_bytes(b"KEEP_RULES")
        (where / "runtime/production/data").mkdir(parents=True)
        (where / "runtime/production/data/state.sqlite").write_bytes(b"KEEP_DATA")
        with tarfile.open(package) as archive:
            archive.extractall(where, filter="data")
        result = self.run_script("release.sh", where)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((where / "rules/publication.json").read_bytes(), b"KEEP_RULES")
        self.assertEqual((where / "runtime/production/data/state.sqlite").read_bytes(), b"KEEP_DATA")

    def test_start_with_configured_dir_from_another_working_directory(self):
        self.env["DEPLOY_DIR"] = str(self.root)
        (self.root / "checklist.env").unlink()
        self.configured(self.root)
        result = self.run_script("start.sh")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"source={self.root}/runtime,target=/var/lib/checklist", self.log.read_text())

    def test_save_failure_does_not_publish_package(self):
        self.env["FAIL_SAVE"] = "1"
        result = self.run_script("huanban_tar.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "dist/file-retrieval-2.2/huanban.tar").exists())
