"""Check that legacy contracts only route proven Review obligations to Review."""
import copy
import unittest

import check_results
import check_specs
import director_check_recovery
import test_task_rule_check_results as rule_fixtures
import workflow_review_gate as gate


LEGACY_SCOPE = "核对本轮源码及受影响的调用方。独立Review属于人工语义检查，依赖为null。"
CRITERIA = "对照主线计数规则核对调用方和存档恢复路径，并记录覆盖范围和证据。"
MIXED_CRITERIA = "运行升级验证脚本并核实执行结果。完成独立审查。"


class LegacyReviewBindingTests(unittest.TestCase):
    setUp = rule_fixtures.TaskRuleCheckResultsTests.setUp
    approve = rule_fixtures.TaskRuleCheckResultsTests.approve
    row = rule_fixtures.TaskRuleCheckResultsTests.row
    result = rule_fixtures.TaskRuleCheckResultsTests.result
    build = rule_fixtures.TaskRuleCheckResultsTests.build

    def approve_review_check(self, **overrides):
        check = {**self.check, "scope": LEGACY_SCOPE, "pass_criteria": CRITERIA, **overrides}
        self.task.pop("ruleContract", None)
        self.approve([check])
        return check

    def project(self, *rows):
        ledger = self.build(self.result(list(rows)))
        self.task["execution"] = {"checkResults": ledger}
        row, = ledger["items"]
        return row

    def test_legacy_contract_routes_to_review_without_rewriting_approval(self):
        for overrides in ({}, {"executor": None, "input_dependencies": None, "preflight_spec": None}):
            with self.subTest(overrides=overrides):
                check = self.approve_review_check(**overrides)
                approval = copy.deepcopy((self.task["ruleContract"], self.task["plan"]))
                expected = [{key: check[key] for key in ("check_id", "scope", "pass_criteria")}]
                skipped = self.row("skipped", scope=check["scope"], command="", evidence="")
                for records in ([], [skipped]):
                    with self.subTest(synthetic=not records):
                        row = self.project(*records)
                        self.assertEqual((row["status"], row["route"], row["next_step"]),
                                         ("skipped", "blocking", "independent_review"))
                        finding = check_results.blocker_message(row)
                        canonical = {"id": row["recovery_issue_id"], "finding": finding}
                        for blockers in ([finding], [canonical], [finding, canonical]):
                            self.assertEqual(gate.pending_review_checks(self.task, blockers), expected)
                        self.assertEqual(gate.pending_review_checks(
                            self.task, [finding, "仍需先取得产品批准。"]), [])
                        self.assertEqual((self.task["ruleContract"], self.task["plan"]), approval)

    def test_unproven_or_conflicting_executor_declarations_do_not_route_to_review(self):
        cases = {
            "explicit local executor": {"executor": "local_check"},
            "ordinary Review wording": {"scope": "Review 模块的主线计数调用方。"},
            "mixed criteria": {"scope": "核对本轮源码及受影响的调用方。", "pass_criteria": MIXED_CRITERIA},
            "conditional declaration": {"scope": "若产品批准，独立Review属于人工语义检查，依赖为null。"},
            "declared input dependencies": {"input_dependencies": {"paths": ["Tools/check_counter.py"], "complete": True}},
            "optional check": {"required": False},
            "manual acceptance": {"phase": "acceptance", "executor": "manual_acceptance"},
        }
        for name, overrides in cases.items():
            with self.subTest(name=name):
                check = self.approve_review_check(**overrides)
                row = self.project(self.row("skipped", scope=check["scope"], command="", evidence=""))
                self.assertFalse(director_check_recovery.required_review_binding(row["binding"]))
                self.assertFalse(gate.bound_required_review_check(self.task, row))
                self.assertEqual(gate.pending_review_checks(self.task, [check_results.blocker_message(row)]), [])

    def test_preflight_and_changed_bindings_do_not_route_to_review(self):
        check = self.approve_review_check()
        spec = {"type": check_specs.LOG_TYPE, "args": {"scope": "all"}}
        typed_row = self.project(self.row("skipped", scope=check["scope"], command="", evidence="", spec=spec))
        self.assertEqual(typed_row["spec"], spec)
        self.assertFalse(gate.bound_required_review_check(self.task, typed_row))
        self.assertEqual(gate.pending_review_checks(self.task, [check_results.blocker_message(typed_row)]), [])
        self.assertFalse(director_check_recovery.required_review_binding(
            {**typed_row["binding"], "preflight_spec": spec}))

        row = self.project()
        row["binding"]["pass_criteria"] = "改写后的通过标准"
        self.assertFalse(gate.bound_required_review_check(self.task, row))
        self.assertEqual(gate.pending_review_checks(self.task, [check_results.blocker_message(row)]), [])

    def test_exact_check_issue_can_request_review_but_cannot_hide_product_approval(self):
        check = self.approve_review_check()
        row = self.project()
        identity = row["recovery_issue_id"]
        canonical = {"id": identity, "finding": check_results.blocker_message(row)}
        review = {"id": identity, "finding": "批准范围的独立审查尚待执行。", "status": "actionable",
                  "next_action": "执行独立审查并记录审查证据。"}
        prerequisite = {"id": identity, "finding": "仍需先取得产品批准。", "status": "open",
                        "next_action": "先取得产品批准，再安排独立审查。"}
        expected = [{key: check[key] for key in ("check_id", "scope", "pass_criteria")}]
        self.assertEqual(gate.pending_review_checks(self.task, [review]), expected)
        self.assertEqual(gate.pending_review_checks(self.task, [prerequisite]), [])
        for blockers in ([canonical, prerequisite], [prerequisite, canonical],
                         [review, prerequisite], [prerequisite, review]):
            with self.subTest(blockers=blockers):
                self.assertEqual(gate.pending_review_checks(self.task, blockers), [])

        review_message = f"{identity}: {review['finding']}"
        self.assertEqual(gate.pending_review_checks(self.task, [review_message]), [])
        self.task["execution"]["result"] = {"issues": [review]}
        self.assertEqual(gate.pending_review_checks(self.task, [review_message]), expected)
        prerequisite_message = f"{identity}: {prerequisite['finding']}"
        self.task["execution"]["result"] = {"issues": [prerequisite]}
        for blockers in ([prerequisite_message], [canonical, prerequisite_message], [prerequisite_message, canonical]):
            with self.subTest(blockers=blockers):
                self.assertEqual(gate.pending_review_checks(self.task, blockers), [])

    def test_passed_legacy_check_needs_current_independent_review_receipt(self):
        check = self.approve_review_check()
        approval = copy.deepcopy((self.task["ruleContract"], self.task["plan"]))
        reported = self.row(scope=check["scope"], command="", evidence="Counter.cs:12")
        original_receipt = reported["verification_context"]
        for receipt in (original_receipt, {**original_receipt, "executor": "local_check"}):
            with self.subTest(receipt=receipt):
                row = self.project({**reported, "verification_context": receipt})
                self.assertEqual((row["status"], row["route"], row["reason_category"], row["next_step"]),
                                 ("passed", "blocking", "missing_evidence", "independent_review"))
                self.assertTrue(gate.pending_review_checks(self.task, [check_results.blocker_message(row)]))

        reviewed_receipt = {**original_receipt, "run_id": "review-run", "executor": "independent_review"}
        row = self.project({**reported, "verification_context": reviewed_receipt})
        self.assertEqual((row["status"], row["route"], row["next_step"]), ("passed", "passed", "complete"))
        stale_receipt = {**reviewed_receipt, "source_revision": "earlier-source"}
        stale = self.project({**reported, "verification_context": stale_receipt})
        self.assertEqual((stale["status"], stale["route"], stale["reason_category"]),
                         ("passed", "blocking", "stale_evidence"))
        self.assertEqual((self.task["ruleContract"], self.task["plan"]), approval)

    def test_actual_failed_review_requirement_does_not_route_as_missing_evidence(self):
        check = self.approve_review_check()
        row = self.project(self.row("failed", scope=check["scope"], command="", evidence="Counter.cs:12"))
        self.assertEqual((row["status"], row["route"], row["next_step"]), ("failed", "blocking", "repair"))
        self.assertEqual(gate.pending_review_checks(self.task, [check_results.blocker_message(row)]), [])


if __name__ == "__main__":
    unittest.main()
