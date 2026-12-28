import subprocess
from pathlib import Path

if __package__:
    from .fakes import OfflineTestCase
else:
    from fakes import OfflineTestCase


class ReleaseTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.assertTrue((Path(__file__).parents[2] / "tools/check_release.py").is_file(),
                        "No release gate for source, history and evidence")
        from tools import check_release
        self.gate = check_release

    def test_rejects_secrets_private_addresses_and_artifacts_without_echoing_data(self):
        for name, raw in [("README.md", b"token=" + b"sk-" + b"z" * 32),
                          ("src/main.py", b"http://" + b"172." + b"19.1.5/"),
                          ("src/main.py", b"api_key = '" + b"secret-value-here'"),
                          ("src/private.docx", b"rules"), ("diagnostics/run.json", b"{}"),
                          ("src/main.py", b"q" * 2_000_000), ("model.pdiparams", b"weights"),
                          ("tests/input.whl", b"wheel"), ("logs/trace.txt", b"abc")]:
            with self.subTest(name=name):
                findings = self.gate.scan(name, raw)
                self.assertTrue(findings)
                self.assertNotIn(raw.decode(), repr(findings))
        self.assertFalse(self.gate.scan("src/main.py", b"version=10.3.4"))
        self.assertFalse(self.gate.scan("docs/sdd/standalone/spec.md", b"http://127.0.0.1/"))

    def test_synthetic_exception_is_bound_to_one_path_and_one_literal(self):
        name = "tests/test_task_settings.py"
        sample = b"secret = " + b"'fixture-secret-must-not-leak'"
        self.assertEqual(self.gate.scan(name, sample), [])
        self.assertEqual(self.gate.scan("tests/test_other.py", sample), ["credential"])
        changed = sample.replace(b"leak", b"spread")
        self.assertEqual(self.gate.scan(name, sample + b"\n" + changed), ["credential"])

    def test_base_history_is_checked_even_when_tip_is_clean(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.root), "-c", "user.name=Test",
                            "-c", "user.email=test@example.invalid", *args], check=True)
        git("init", "-q")
        f = self.root / "old.docx"
        f.write_bytes(b"historical")
        git("add", ".")
        git("commit", "-qm", "old")
        git("rm", "-q", "old.docx")
        git("commit", "-qm", "clean")
        self.assertEqual(self.gate.audit(self.root, "HEAD")["history"], ["old.docx:restricted-file"])

    def test_missing_files_or_bad_test_log_block_release(self):
        path = self.root / "regression.log"
        path.write_text("Ran 2 tests in 1.1s\nOK", encoding="utf16")
        self.assertTrue(self.gate.passed(self.gate.read_log(path)))
        self.assertIn("DEPLOYMENT.md", self.gate.missing(self.root))
        for log in ["", "Ran 0 tests in 1s\nOK", "Ran 12 tests in 2s\nFAILED (errors=1)",
                    "Ran 12 tests in 1s\nOK (skipped=1)"]:
            self.assertFalse(self.gate.passed(log))
        self.assertTrue(self.gate.passed("Ran 12 tests in 1.2s\n\nOK\n"))

    def test_deleted_secret_and_existing_rule_are_reported_separately(self):
        def git(*args):
            return subprocess.check_output(["git", "-C", str(self.root), "-c", "user.name=Test",
                                           "-c", "user.email=test@example.invalid", *args])
        git("init", "-q")
        (self.root / "old.docx").write_bytes(b"rule")
        git("add", ".")
        git("commit", "-qm", "base")
        base = git("rev-parse", "HEAD").decode().strip()
        f = self.root / "README.md"
        f.write_bytes(b"sk-" + b"x" * 32)
        git("add", ".")
        git("commit", "-qm", "transient")
        f.write_bytes(b"clean")
        git("commit", "-qam", "replacement")
        report = self.gate.audit(self.root, base)
        self.assertEqual(report["commits"], 2)
        self.assertEqual(report["current"], [])
        self.assertEqual(report["history"], ["README.md:credential"])
        self.assertEqual(report["inherited"], ["old.docx:restricted-file"])

    def test_checksum_mismatch_and_unlisted_entry_are_blocking(self):
        from hashlib import sha256
        (self.root / "image").write_bytes(b"old")
        sums = self.root / "SHA256SUMS"
        sums.write_text(sha256(b"old").hexdigest() + "  image\n")
        self.assertTrue(self.gate.sealed(self.root))
        (self.root / "extra").write_bytes(b"private")
        self.assertFalse(self.gate.sealed(self.root))
        (self.root / "extra").unlink()
        (self.root / "image").write_bytes(b"new")
        self.assertFalse(self.gate.sealed(self.root))
        sums.write_text(sha256(b"new").hexdigest() + "  ../image\n")
        self.assertFalse(self.gate.sealed(self.root))
