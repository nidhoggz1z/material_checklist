import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from tempfile import TemporaryDirectory


class SettingsTests(unittest.TestCase):
    def setUp(self):
        try:
            from checklist.settings import Settings
        except ModuleNotFoundError as exc:
            if exc.name != "checklist":
                raise
            self.fail("Standalone settings have not been implemented")
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.load = lambda **values: Settings.from_env(values, root=self.root)

    def test_defaults_and_site_isolation(self):
        for environment in ("development", "uat", "production"):
            with self.subTest(environment=environment):
                settings = self.load(CHECKLIST_ENV=environment)
                self.assertEqual(settings.task_concurrency, 5)
                self.assertEqual(settings.total_budget_seconds, 1800)
                self.assertEqual(settings.model_concurrency, 12)
                self.assertEqual(settings.model_timeout_seconds, 180)
                self.assertEqual(settings.followup_limit, 1)
                self.assertEqual(settings.repair_limit, 1)
                self.assertEqual(settings.transport_retry_limit, 1)
                self.assertEqual(settings.callback_attempts, 3)
                self.assertEqual(settings.callback_timeout_seconds, 10)
                self.assertEqual(settings.callback_delays_seconds, (2, 5))
                self.assertEqual(settings.callback_reserve_seconds, 40)
                self.assertEqual(settings.log_retention_days, 30)
                self.assertEqual(settings.detailed_logs, environment != "production")
                for path in (settings.rules_dir, settings.logs_dir, settings.credentials_dir,
                             settings.data_dir):
                    self.assertTrue(path.is_relative_to(self.root / environment))
                self.assertEqual(list(self.root.iterdir()), [])

    def test_invalid_parameter_limits(self):
        cases = (
            {"CHECKLIST_CALLBACK_RESERVE_SECONDS": "1800"},
            {"CHECKLIST_TOTAL_BUDGET_SECONDS": "0"},
            {"CHECKLIST_TASK_CONCURRENCY": "0"},
            {"CHECKLIST_MODEL_TIMEOUT_SECONDS": "inf"},
            {"CHECKLIST_ENV": "../uat"},
            {"CHECKLIST_DETAILED_LOGS": "maybe"},
        )
        for values in cases:
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.load(**values)

    def test_intranet_model_requires_confirmed_non_thinking(self):
        with self.assertRaisesRegex(ValueError, "non-thinking"):
            self.load(CHECKLIST_MODEL_KIND="intranet")
        settings = self.load(CHECKLIST_MODEL_KIND="intranet", CHECKLIST_FIXED_NON_THINKING="true")
        self.assertTrue(settings.fixed_non_thinking)
        with self.assertRaises(FrozenInstanceError):
            settings.fixed_non_thinking = False

    def test_explicit_non_thinking_control_and_log_override(self):
        settings = self.load(
            CHECKLIST_ENV="production",
            CHECKLIST_DETAILED_LOGS="true",
            CHECKLIST_MODEL_KIND="intranet",
            CHECKLIST_NON_THINKING_CONTROL='{"thinking": {"type": "disabled"}}',
        )
        self.assertEqual(settings.non_thinking_control, '{"thinking":{"type":"disabled"}}')
        self.assertTrue(settings.detailed_logs)
