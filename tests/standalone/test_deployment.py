"""S34 deployment manifests and storage drill."""
import os
from pathlib import Path
import subprocess
import sys
import unittest

import yaml

if __package__:
    from .fakes import OfflineTestCase
else:
    from fakes import OfflineTestCase


ROOT = Path(__file__).resolve().parents[2]


class DeploymentTests(OfflineTestCase):
    def load(self, name):
        path = ROOT / "deploy/k8s" / name
        self.assertTrue(path.is_file(), f"Missing deployment manifest: {name}")
        return yaml.safe_load(path.read_text(encoding="utf-8"))

    def test_single_cpu_pod_uses_an_immutable_image_and_three_probes(self):
        deployment = self.load("deployment-mineru.yaml")
        spec = deployment["spec"]
        self.assertEqual(spec["replicas"], 1)
        self.assertEqual(spec["strategy"], {"type": "Recreate"})
        pod = spec["template"]["spec"]
        self.assertEqual(pod["nodeSelector"], {"kubernetes.io/os": "linux", "kubernetes.io/arch": "amd64"})
        app, = pod["containers"]
        self.assertRegex(app["image"], r"@sha256:[a-f0-9]{64}$")
        self.assertEqual(pod["initContainers"][0]["image"], app["image"])
        self.assertNotIn("nvidia.com/gpu", app["resources"]["limits"])
        self.assertEqual(app["readinessProbe"]["httpGet"], {"path": "/ready", "port": "http"})
        self.assertEqual(app["livenessProbe"]["httpGet"], {"path": "/health", "port": "http"})
        self.assertEqual(app["startupProbe"]["httpGet"]["path"], "/health")
        self.assertEqual(app["ports"], [{"name": "http", "containerPort": 8000}])
        startup = (ROOT / "src/start.sh").read_text(encoding="utf-8")
        self.assertRegex(startup, r"(?<!\S)--workers 1(?:\s|$)")
        self.assertGreater(pod["terminationGracePeriodSeconds"], 25)

    def test_state_is_exclusive_and_rules_and_credentials_are_read_only(self):
        spec = self.load("deployment-mineru.yaml")["spec"]["template"]["spec"]
        app, = spec["containers"]
        volumes = {item["name"]: item for item in spec["volumes"]}
        mounts = {item["name"]: item for item in app["volumeMounts"]}
        env = {item["name"]: item for item in app["env"]}
        self.assertEqual(mounts["state"]["mountPath"], "/var/lib/checklist/production")
        self.assertFalse(mounts["state"].get("readOnly", False))
        self.assertEqual(volumes["state"]["persistentVolumeClaim"]["claimName"], "checklist-state")
        self.assertNotIn("ocr-models", mounts)
        self.assertEqual(volumes["credential-source"]["secret"]["secretName"], "checklist-credentials")
        self.assertEqual(volumes["credentials"]["emptyDir"]["medium"], "Memory")
        for name in ("rules", "credentials"):
            self.assertTrue(mounts[name]["readOnly"])
        self.assertIn("secretKeyRef", env["CHECKLIST_CP_HEADERS"]["valueFrom"])
        self.assertEqual(env["CHECKLIST_OCR_BACKEND"]["value"], "mineru")

    def test_secret_projection_is_copied_to_regular_files_for_the_runtime(self):
        spec = self.load("deployment-mineru.yaml")["spec"]["template"]["spec"]
        self.assertIn("initContainers", spec, "Projected Secret files are symlinks")
        init, = spec["initContainers"]
        source = self.root / "projected"
        source.mkdir()
        version = source / "..data"
        version.mkdir()
        (version / "model.key").write_text("synthetic-fixture", encoding="utf-8")
        try:
            (source / "model.key").symlink_to(version / "model.key")
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            os.link(version / "model.key", source / "model.key")
        target = self.root / "credentials"
        target.mkdir()
        script = init["args"][0]
        result = subprocess.run([sys.executable, "-B", "-c", script, str(source), str(target)],
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        key, = target.iterdir()
        self.assertFalse(key.is_symlink())
        self.assertFalse(key.samefile(version / "model.key"))
        self.assertEqual(key.read_text(encoding="utf-8"), "synthetic-fixture")

    def test_public_ingress_only_routes_the_public_api_and_liveness(self):
        service = self.load("service.yaml")
        self.assertEqual(service["spec"]["ports"], [{"name": "http", "port": 8000, "targetPort": "http"}])
        ingress = self.load("ingress.yaml")
        rules = ingress["spec"]["rules"]
        paths = [path for rule in rules for path in rule["http"]["paths"]]
        self.assertEqual({path["path"] for path in paths}, {"/api/v1/tasks", "/health"})
        for path in paths:
            self.assertEqual(path["pathType"], "Exact")
            self.assertEqual(path["backend"]["service"]["name"], service["metadata"]["name"])

    def test_storage_drill_checks_wal_reopen_and_cross_process_lock_without_touching_state(self):
        script = ROOT / "deploy/check_storage.py"
        self.assertTrue(script.is_file(), "Storage validation tool is missing")
        state = self.root / "data"
        state.mkdir()
        existing = state / "existing"
        existing.write_bytes(b"original-state")
        result = subprocess.run([sys.executable, "-B", str(script), "--data-dir", str(state)],
                                env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
                                text=True, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for evidence in ("wal", "second_process_refused", "reopened", "backup_restored"):
            self.assertIn(evidence, result.stdout)
        self.assertEqual(list(state.iterdir()), [existing])
        self.assertEqual(existing.read_bytes(), b"original-state")

    def test_bad_credential_keeps_the_service_unready_without_using_transports(self):
        from fastapi.testclient import TestClient
        if __package__:
            from .http_fixture import Site
        else:
            from http_fixture import Site
        site = Site(self.root)
        site.publish_rules()
        site.env["CHECKLIST_MODEL_KEY_FILE"] = "typo.key"
        with TestClient(site.app()) as client:
            self.assertEqual(client.get("/health").status_code, 200)
            self.assertEqual(client.get("/ready").status_code, 503)
            self.assertEqual(client.get("/internal/v1/tasks").status_code, 404)
        self.assertEqual((site.downloads, site.models, site.callbacks), (0, 0, []))
