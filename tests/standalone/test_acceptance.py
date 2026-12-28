"""S32 offline acceptance. Select one scenario with unittest discover -k test_R03."""
from copy import deepcopy
from dataclasses import replace
import unittest

if __package__:
    from . import acceptance_cases, golden, metrics
    from .fakes import OfflineTestCase
else:
    import acceptance_cases
    import golden
    import metrics
    from fakes import OfflineTestCase


class Acceptance(OfflineTestCase):
    def cases(self, *names):
        acceptance_cases.exercise(self, *names)

    def service(self, sizes, **options):
        return acceptance_cases.service(self, sizes, **options)

    def test_R01(self):
        run = self.service([1])
        self.assertEqual(run.last["grc"], "SKIPPED_NO_FILE")
        self.assertEqual(set(run.last["phrases"].values()), {"NO_MATCH"})
        self.assertEqual(run.last["directives"], [])

    def test_R02(self):
        self.service([0, 2])

    def test_R03(self):
        run = self.service([0, 0, 1], gap=True)
        self.assertEqual([row["after"] for row in run.last["audit"]], ["EXCLUDE", "KEEP", "MISSING"])
        self.assertEqual(run.metrics().gaps, 1)

    def test_R04(self):
        run = self.service([0, 0, 0])
        self.assertEqual(run.task["reason"], "EMPTY_AFTER_THREE")
        self.assertEqual(run.body["paramsJson"], "[]")
        self.assertIn("3 次", run.body["errorMsg"])
        self.assertIsNone(run.metrics().outputs.rate)

    def test_R05(self):
        run = self.service([19], gap=True)
        self.assertEqual([len(batch) for batch in run.word_batches], [10, 10, 1, 1])
        self.assertEqual(run.word_batches[3], run.word_batches[2])
        self.assertEqual(run.metrics().gaps, 1)
        self.cases("reconcile.Tests.test_only_missing_once")

    def test_R06(self):
        self.cases("reconcile.Tests.test_proven_and_waived", "property")
        run = self.service([1], omitted=True)
        row, = run.last["audit"]
        self.assertEqual((row["before"], row["predicate"], row["after"]), ("MISSING", "KEEP", "KEEP"))

    def test_R07(self):
        run = self.service([], malformed=True)
        self.assertEqual(run.task["round"], 1)
        self.assertIn("MODEL", run.task["reason"])
        self.assertEqual([c["state"] for c in run.calls if c["stage"] == "word_decide"],
                         ["INVALID", "INVALID"])
        self.cases("pages.PageTests.test_worker_commits_ocr_failure_with_safe_page_number",
                   "recovery.Tests.test_corrupt_and_expired")

    def test_R08(self):
        self.service([1], statuses=(503, 204))
        self.cases("delivery.Tests.test_restart_and_retry")

    def test_R09(self):
        self.cases("recovery", "delivery.Tests.test_power_loss_and_stale_lease",
                   "app.AppTests.test_exclusive_process_and_shutdown_restores_unfinished_work")

    def test_R10(self):
        self.cases("rounds.Tests.test_error_timeout_and_replacement", "queue",
                   "delivery.Tests.test_latest_rejection_and_redelivery_guard")

    def test_B01(self):
        self.cases("contracts.ContractTests.test_root_wrapper_legacy_and_four_cp_flows",
                   "app.AppTests.test_uvicorn_http_accepts_before_the_image_transport_finishes")

    def test_B02(self):
        self.cases("contracts", "submit.SubmissionTests.test_missing_fields_create_only_rejection_and_other_errors_do_not_replace")

    def test_B03(self):
        self.cases("selection")
        acceptance_cases.generic_inventory(self)

    def test_B04(self):
        self.cases("evidence", "directives.Tests.test_target_and_conflict")
        acceptance_cases.other_product(self)

    def test_B05(self):
        self.cases("parties.Tests.test_identity_contracts_and_roles", "merge", "property")

    def test_B06(self):
        self.cases("parties.Tests.test_scope_blocking_and_supplement",
                   "contracts.ContractTests.test_scope_amount_types_and_array_distinctions")

    def test_B07(self):
        self.cases("draws")

    def test_B08(self):
        self.cases("merge", "directives")

    def test_B09(self):
        self.cases("property")

    def test_B10(self):
        self.cases("projection", "merge.Tests.test_distinct_scope_and_suppression")
        run = self.service([4], combined=True)
        for row, number in zip(run.rows[:2], ("1", "2")):
            self.assertTrue(row["materialName"].endswith(f"从合同证明（{number}）"))
        self.assertEqual(run.rows[0]["materialOwner"], run.rows[1]["materialOwner"])
        self.assertEqual([i["object"] for i in run.last["items"]], ["C1", "C2", "BUSINESS", "R1"])

    def test_B11(self):
        acceptance_cases.switch_versions(self)

    def test_B12(self):
        self.cases("pages")

    def test_E01(self):
        self.cases("app.AppTests.test_http_admission_concurrency_four_flows_and_immutable_retry",
                   "queue.QueueTests.test_five_slots_fifo_and_polling_without_notification")

    def test_E02(self):
        self.cases("model_gateway", "replay.ReplayTests.test_explicit_live_recompute_reuses_front_and_only_sends_model_calls")

    def test_E03(self):
        run = self.service([], malformed=True, statuses=(None, 200))
        self.assertEqual(run.deliveries[0]["error"], "DELIVERY_UNKNOWN")
        self.cases("diagnostics", "events.EventTests.test_beijing_day_cutover_and_error_chain",
                   "model_gateway.GatewayTests.test_invalid_and_fatal")

    def test_E04(self):
        self.cases("settings", "events", "diagnostics.DiagnosticTests.test_boundary_active_send_and_interrupted_cleanup")

    def test_E05(self):
        self.cases("replay")

    def test_E06(self):
        self.cases("internal", "database.DatabaseTests.test_another_process_can_claim_only_after_owner_exits",
                   "app.AppTests.test_missing_configuration_never_contacts_external_services")

    def test_E08(self):
        run = self.service([2], contracts=True, gap=True)
        result = run.metrics()
        self.assertEqual((result.rules.total, result.outputs.total, result.stages.total), (6, 2, 10))
        self.assertEqual([m.rate for m in (result.rules, result.outputs, result.stages)], [1, 1, 1])
        self.assertEqual(result.gaps, 1)
        self.assertEqual(set(run.last["excluded"].values()), {"DIRECTORY"})
        check = next(r for r in run.indexes["word"][0]["rules"] if r["kind"] == "CHECK")
        self.assertIn(check["key"], [key[0] for key in run.word_batches[0]])
        self.assertEqual(run.last["audit"][0]["after"], "EXCLUDE")
        for row, number in zip(run.rows[:2], ("1", "2")):
            self.assertTrue(row["materialName"].endswith(f"从合同证明（{number}）"))
        self.assertEqual(run.rows[0]["materialOwner"], run.rows[1]["materialOwner"])
        rows = golden.extract(run.last)
        expected = [golden.Material("乙公司", "担保人", key, "放款", ("放款",), "从合同证明", "由批复判断")
                    for key in ("C1", "C2")]
        self.assertFalse(golden.compare(expected, rows).changed)

        untimed = deepcopy(run)
        del untimed.docs["rounds/01/calls/word_decide/0/1/timing.json"]
        self.assertEqual(untimed.metrics().stages.covered, 9)
        broken = deepcopy(run)
        rules = broken.indexes["word"][0]["rules"]
        rules.append(dict(rules[0], key="orphan"))
        broken.last["items"][1]["sources"].clear()
        del broken.docs["rounds/01/calls/word_decide/0/2/event.json"]
        bad = broken.metrics()
        self.assertEqual((bad.rules.covered, bad.rules.total), (6, 7))
        self.assertEqual((bad.outputs.covered, bad.outputs.total), (1, 2))
        self.assertEqual((bad.stages.covered, bad.stages.total), (9, 10))
        broken.last["audit"].pop(1)
        self.assertEqual(broken.metrics().rules.covered, 5)


class Verification(unittest.TestCase):
    def test_no_observations_are_not_success(self):
        metric = metrics.Coverage
        self.assertIsNone(metric(0, 0).rate)
        self.assertEqual(metric(0, 1).rate, 0)

    def test_lost_duplicate_and_wrong_owner_stage_order(self):
        a = golden.Material("甲", "借款人", "C1", "签约", ("合同",), "证明", "原件")
        b = replace(a, object_key="C2")
        diff = golden.compare([a, a, b], [a, b])
        self.assertEqual(diff.missing, [a])
        self.assertFalse(diff.extra)
        self.assertTrue(golden.compare([a, b], [b, a]).order)
        for field in ("owner", "role", "object_key", "stage", "directory", "requirement", "name"):
            other = replace(a, **{field: ("副本",) if field == "directory" else "其他"})
            diff = golden.compare([a, a], [other, a])
            self.assertEqual((diff.missing, diff.extra), ([a], [other]))
            self.assertEqual(bool(diff.wrong_owner), field in {"owner", "role", "object_key"})
            self.assertEqual(bool(diff.wrong_stage), field == "stage")
