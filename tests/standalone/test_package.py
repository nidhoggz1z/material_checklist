"""MinerU offline build context and assets."""
from pathlib import Path
import shutil
import subprocess
import sys

if __package__:
    from .fakes import OfflineTestCase
else:
    from fakes import OfflineTestCase


ROOT = Path(__file__).resolve().parents[2]


class OfflinePackageTests(OfflineTestCase):
    def run_stage(self, project, wheels):
        builder = project / "deploy/build_offline.py"
        self.assertTrue(builder.is_file(), "Offline context builder is missing")
        return subprocess.run(
            [sys.executable, "-B", str(builder), "stage",
             "--output", str(self.root / "context"), "--wheelhouse", str(wheels), "--mineru"],
            cwd=self.root, text=True, capture_output=True,
        )

    def fixture(self):
        project = self.root / "project"
        shutil.copytree(ROOT / "src", project / "src", ignore=shutil.ignore_patterns("__pycache__", "data"))
        (project / "src/requirements-mineru.txt").write_text("httpx==0.28.1\n", encoding="utf-8")
        (project / "deploy").mkdir()
        for name in ("Dockerfile", ".dockerignore", "deploy/build_offline.py", "deploy/public_manifest.txt"):
            if (ROOT / name).is_file():
                shutil.copyfile(ROOT / name, project / name)
        for relative in ("src/checklist/credential.py", "src/checklist/prompts/private.md", "src/.env",
                         "list/规则.docx", "task_storage/source.pdf", "log/events.jsonl"):
            path = project / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"private")
        wheels = self.root / "wheels"
        wheels.mkdir()
        for name in ("httpx-0.28.1-py3-none-any.whl", "private.env"):
            (wheels / name).write_bytes(b"test")
        return project, wheels

    def test_mineru_context_includes_locked_wheels_and_only_listed_sources(self):
        project, wheels = self.fixture()
        result = self.run_stage(project, wheels)
        self.assertEqual(result.returncode, 0, result.stderr)
        context = self.root / "context"
        files = {p.relative_to(context).as_posix() for p in context.rglob("*") if p.is_file()}
        self.assertTrue({"src/main.py", "src/checklist/jobs/schema.sql", "requirements-linux-amd64.txt",
                         "src/checklist/prompts/approval_facts.md", "src/checklist/models/decide.py",
                         "src/checklist/sources/mineru.py", "SHA256SUMS"} <= files)
        for removed in ("src/checklist/models/qwen.py", "src/checklist/domain/approval_scope.py", "src/requirements.txt"):
            self.assertNotIn(removed, files)
            self.assertNotIn("!" + removed, (context / ".dockerignore").read_text().splitlines())
        self.assertFalse((context / "ocr_models").exists())
        dockerfile = (context / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("ENV CHECKLIST_OCR_BACKEND=mineru", dockerfile)
        self.assertNotIn("COPY ocr_models/", dockerfile)
        self.assertTrue(any(p.startswith("wheelhouse/httpx-") for p in files))
        self.assertFalse(any("private" in p or p.endswith("/credential.py") or p in {"src/.env", "src/task_api.py"}
                             or p.startswith(("list/", "log/", "task_storage/")) for p in files))

    def test_context_rejects_foreign_platform_or_paddle_wheel_before_publish(self):
        project, wheels = self.fixture()
        (wheels / "pypdfium2-5.0.0-cp312-cp312-win_amd64.whl").write_bytes(b"test")
        result = self.run_stage(project, wheels)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Linux amd64", result.stderr)
        self.assertFalse((self.root / "context").exists())

        (wheels / "pypdfium2-5.0.0-cp312-cp312-win_amd64.whl").unlink()
        (wheels / "paddleocr-3.3.2-py3-none-any.whl").write_bytes(b"test")
        result = self.run_stage(project, wheels)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Paddle", result.stderr)
        self.assertFalse((self.root / "context").exists())
