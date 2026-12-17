"""Exercise actual dispatch and supplement boundaries using isolated Git fixtures."""
import copy
import json
import unittest
from unittest import mock

import read_only_report_recovery as recovery
import test_structured_output_recovery as fixture


server = fixture.server


class IncrementalRepairTests(unittest.TestCase):
    setUp = fixture.StructuredOutputRecoveryTests.setUp
    seed = fixture.StructuredOutputRecoveryTests.seed
    report = fixture.StructuredOutputRecoveryTests.report
    cli = fixture.StructuredOutputRecoveryTests.cli

    def test_missing_id_with_extra_finding_keeps_both_and_only_sends_gap(self):
        self.seed()
        retained = {}

        def first():
            report = self.report()
            row = report["checks"][0]
            row["finding"] = "COMPLETE_FIRST_UNRELATED_DEFECT"
            report["checks"][1]["id"] = "new-extra"
            retained.update(copy.deepcopy(report))
            return report, json.dumps(report, indent=2)

        with self.cli([first, lambda: {"checks": self.report()["checks"][1:]}]):
            self.assertFalse(server.recheck_execution_blockers(self.task_id, ""))
        request = server.TASKS[self.task_id]["execution"]["blockerRecheck"]
        receipt = request["run"]["reportRecovery"]
        self.assertEqual(len(self.calls), 2)
        self.assertNotIn("COMPLETE_FIRST_UNRELATED_DEFECT", self.calls[1][-1])
        self.assertEqual(receipt["missing"]["checks"], request["modelBlockers"][1:])
        self.assertEqual(request["reportedResult"]["checks"][:2], retained["checks"])
        self.assertEqual(len(request["reportedResult"]["checks"]), 3)
        self.assertEqual(recovery.recovered_artifact(request["run"], server.task_dir(self.task_id))[0],
                         request["reportedResult"])

    def test_one_missing_field_preserves_original_facts_and_negative(self):
        self.seed()

        def first():
            report = self.report()
            del report["checks"][1]["next_action"]
            return report

        with self.cli([first, lambda: {"checks": self.report()["checks"][1:]}]):
            self.assertFalse(server.recheck_execution_blockers(self.task_id, ""))
        request = server.TASKS[self.task_id]["execution"]["blockerRecheck"]
        self.assertEqual(len(self.calls), 2)
        self.assertIn("missing_fields", self.calls[1][-1])
        self.assertEqual(request["reportedResult"], self.report())
        self.assertEqual(recovery.recovered_artifact(request["run"], server.task_dir(self.task_id))[0],
                         request["reportedResult"])

    def test_exact_duplicate_and_extra_evidence_only_need_one_run_and_keep_the_original(self):
        # Receipt replay requires canonical, non-symlink artifact paths.
        # macOS temp directories normally use /var -> /private/var.
        root = mock.patch.object(server, "TASK_ROOT", server.TASK_ROOT.resolve())
        root.start()
        self.addCleanup(root.stop)
        self.seed()

        def repeated():
            report = self.report()
            report["checks"].extend(copy.deepcopy(report["checks"]))
            report["checks"][-1]["evidence"].append("Another failure on device")
            return report

        with self.cli([repeated]):
            self.assertFalse(server.recheck_execution_blockers(self.task_id, ""))
        request = server.TASKS[self.task_id]["execution"]["blockerRecheck"]
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(request["reportedResult"]["checks"]), 2)
        self.assertIn("Another failure on device", request["reportedResult"]["checks"][1]["evidence"])
        self.assertTrue(server.director_check_recovery._original_report(
            self.task_id, request, server.task_dir(self.task_id)))

    def test_one_new_obligation_does_not_resend_untouched_whole_candidate_receipts(self):
        self.seed()
        with mock.patch.object(server, "run_codex_structured",
                               side_effect=lambda *_a, **_kw: self.fixture.response(self.task_id)):
            self.assertTrue(server.recheck_execution_blockers(self.task_id, ""))
        task = server.TASKS[self.task_id]
        execution = task["execution"]
        original = copy.deepcopy(execution["result"]["verification"])
        execution["completionBlockers"].append({"id": "new-input", "finding": "Pending external material"})
        pending = {"id": "new-input", "status": "open", "finding": "Pending external material",
                   "next_action": "Supply material", "evidence": []}
        report = {"can_continue": False, "summary": "New material required", "checks": [pending],
                  "rule_contract_digest": server.task_rules.current_digest(task)}
        with mock.patch.object(server, "run_codex_structured", return_value=(report, None)):
            self.assertFalse(server.recheck_execution_blockers(self.task_id, ""))
        request = execution["blockerRecheck"]
        self.assertEqual([row["id"] for row in request["modelBlockers"]], ["new-input"])
        self.assertEqual([row["reuseKind"] for row in request["dispatch"]["reusedIssues"]],
                         ["whole_candidate_receipt"] * 2)
        self.assertEqual(len(request["result"]["checks"]), 3)
        self.assertEqual(execution["result"]["verification"], original)
        self.assertFalse(task["verification"]["approved"])

    def test_different_failure_under_previously_passed_id_needs_independent_resolution(self):
        self.seed()
        with mock.patch.object(server, "run_codex_structured",
                               side_effect=lambda *_a, **_kw: self.fixture.response(self.task_id)):
            self.assertTrue(server.recheck_execution_blockers(self.task_id, ""))
        task = server.TASKS[self.task_id]
        execution = task["execution"]
        old_id = execution["blockerRecheck"]["result"]["checks"][0]["id"]
        execution["completionBlockers"].append({"id": old_id, "status": "actionable",
            "finding": "Regression on second restore", "evidence": ["Second restart fails"],
            "next_action": "Check restore path"})

        def classify(*args, **_kwargs):
            request = execution["blockerRecheck"]
            self.assertIn("Second restart fails", args[2][-1])
            rows = request["modelBlockers"]
            newer = [row for row in rows if "Regression on second restore" in row["finding"]]
            self.assertEqual(len(newer), 1)
            self.assertNotEqual(newer[0]["id"], old_id)
            self.assertEqual(newer[0]["next_action"], "Check restore path")
            return {"summary": "Pending reproduction", "can_continue": False,
                    "rule_contract_digest": server.task_rules.current_digest(task),
                    "checks": [{**row, "status": "open", "next_action": "Check restore path"}
                               for row in rows]}, None

        with mock.patch.object(server, "run_codex_structured", side_effect=classify):
            self.assertFalse(server.recheck_execution_blockers(self.task_id, ""))
        self.assertFalse(execution["blockerRecheck"]["result"]["can_continue"])
        self.assertFalse(task["verification"]["approved"])

    def test_failed_supplement_preserves_same_id_negative_without_reusing_old_success(self):
        self.seed()
        with mock.patch.object(server, "run_codex_structured",
                               side_effect=lambda *_a, **_kw: self.fixture.response(self.task_id)):
            self.assertTrue(server.recheck_execution_blockers(self.task_id, ""))
        task = server.TASKS[self.task_id]
        execution = task["execution"]
        execution["forceBlockerRecheck"] = True

        def incomplete():
            report = self.report()
            report["checks"][0]["finding"] = "Crash after upgrade"
            del report["checks"][0]["next_action"]
            return report

        with self.cli([incomplete, {"checks": []}]), self.assertRaises(server.ExecutionServiceError):
            server.recheck_execution_blockers(self.task_id, "")
        self.assertIn("Crash after upgrade", str(server.recheck_rejections.pending_checks(execution)))
        execution["forceBlockerRecheck"] = False
        self.assertIsNone(server.reusable_interrupted_recheck(task, execution["blockerRecheck"]["baseline"], ""))


class PartialCheckTests(unittest.TestCase):
    def setUp(self):
        self.blockers = [{"id": "first"}, {"id": "second"}]
        self.schema = json.loads((server.SCHEMA_ROOT / "blocker-recheck-v2.schema.json").read_text())
        self.report = {"summary": "pending", "can_continue": False, "checks": [
            dict(row, status="open", finding="Observed problem", next_action="Repair",
                 evidence=["negative"]) for row in self.blockers]}

    def plan(self):
        return recovery.gap_plan(self.report, self.schema, "blockerRecheck", blockers=self.blockers)

    def test_partial_cannot_be_reclassified_or_have_evidence_overwritten(self):
        delta = {"checks": copy.deepcopy(self.report["checks"][1:])}
        del self.report["checks"][1]["next_action"]
        plan = self.plan()
        self.assertEqual(plan["partial"], {"second": ["next_action"]})
        for change in ({"status": "resolved"}, {"evidence": ["positive"]}, {"finding": "No defects"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                recovery.merge_gap(plan, {"checks": [{**delta["checks"][0], **change}]}, self.schema)

    def test_partial_check_cannot_hide_a_second_conflicting_supplement(self):
        delta = {"checks": copy.deepcopy(self.report["checks"][1:])}
        del self.report["checks"][1]["next_action"]
        delta["checks"].append({**delta["checks"][0], "status": "actionable", "evidence": ["new failure"]})
        plan = self.plan()
        with self.assertRaisesRegex(ValueError, "数组长度"):
            recovery.merge_gap(plan, delta, self.schema)
        # The merge must defend the ID set even with a less restrictive schema.
        del plan["schema"]["properties"]["checks"]["maxItems"]
        with self.assertRaisesRegex(ValueError, "精确覆盖"):
            recovery.merge_gap(plan, delta, self.schema)

    def test_missing_and_partial_rows_can_be_merged_in_one_call(self):
        delta = {"checks": copy.deepcopy(self.report["checks"])}
        self.report["checks"].pop()
        del self.report["checks"][0]["evidence"]
        result = recovery.merge_gap(self.plan(), delta, self.schema)
        self.assertEqual(result["checks"], delta["checks"])
        self.assertFalse(result["can_continue"])

    def test_partial_cannot_lift_an_explicit_stop_but_can_add_a_stop(self):
        delta = {"checks": copy.deepcopy(self.report["checks"])}
        for row in self.report["checks"]:
            row.pop("status")
        for row in delta["checks"]:
            row["status"] = "resolved"
        with self.assertRaises(ValueError):
            recovery.merge_gap(self.plan(), delta, self.schema)
        self.report["can_continue"] = True
        delta["checks"][0]["status"] = "open"
        self.assertFalse(recovery.merge_gap(self.plan(), delta, self.schema)["can_continue"])

    def test_duplicate_unknown_or_ill_typed_identity_is_not_guessed(self):
        self.report["checks"][1]["finding"] = "A different negative finding"
        for invalid in ("first", " second ", "", [], None):
            with self.subTest(identity=invalid):
                self.report["checks"][1]["id"] = invalid
                self.assertIsNone(self.plan())

    def test_repeated_row_never_counts_as_coverage_for_a_missing_id(self):
        next_row = self.report["checks"].pop()
        self.report["checks"].append(copy.deepcopy(self.report["checks"][0]))
        plan = self.plan()
        self.assertEqual(plan["missing"]["checks"], [self.blockers[1]])
        self.assertEqual(len(plan["original"]["checks"]), 1)
        result = recovery.merge_gap(plan, {"checks": [next_row]}, self.schema)
        self.assertEqual([row["id"] for row in result["checks"]], ["first", "second"])

    def test_malformed_negative_is_not_removed_for_local_repair(self):
        row = self.report["checks"][1]
        row.pop("next_action")
        row["evidence"] = {"warning": "Additional defect"}
        self.assertIsNone(self.plan())
