"""Fresh rechecks hand legacy review gaps to the real registration gate."""
import copy
import unittest
from unittest import mock

import test_required_review_handoff as handoff

server = handoff.server
LEGACY_SCOPE = "批准后的源码及消费者；独立Review属于人工语义检查，依赖为null。"


class LegacyReviewRegistrationTests(unittest.TestCase):
    setUp = handoff.RequiredReviewHandoffTests.setUp
    tearDown = handoff.RequiredReviewHandoffTests.tearDown
    seed_execution_task = handoff.RequiredReviewHandoffTests.seed_execution_task
    quick_result = handoff.RequiredReviewHandoffTests.quick_result
    seed_gap = handoff.RequiredReviewHandoffTests.seed_gap

    def seed_rechecked_gap(self):
        task_id, digest, scope = self.seed_gap(executor=None, scope=LEGACY_SCOPE)
        task = server.TASKS[task_id]
        execution = task["execution"]
        row, = [item for item in execution["checkResults"]["items"] if item["route"] == "blocking"]
        old_blocker = "旧控制台缺少独立审查检查登记入口"
        old_issue = server.blocker_recovery.normalize_blockers([old_blocker])[0]
        gap = {"id": row["recovery_issue_id"], "status": "actionable", "finding": "独立审查仍缺检查结果",
               "evidence": ["当前实现已核实；尚无精确检查审查记录"], "next_action": "执行独立审查。记录检查结果。"}
        execution["result"].update(outcome="partial", blockers=[old_blocker], issues=[copy.deepcopy(gap)])
        execution["completionBlockers"] = ["Agent 尚未完成全部实施。", old_blocker,
                                           server.check_results.blocker_message(row)]
        execution.update(review={"verdict": "pass", "findings": [], "rule_contract_digest": digest},
                         reviewStatus="complete")
        checks = [{**old_issue, "status": "resolved", "finding": "当前登记入口已修复并验证",
                   "evidence": ["server.py 的正式 check_reviews 分支可登记新独立执行回执"], "next_action": ""}, gap]
        execution["result"]["issues"][0]["finding"] = "上轮只完成自查，不能登记为独立审查"
        execution["recovery"] = server.blocker_recovery.recovery_state(checks)
        basis = server.execution_recheck_context(task, server.git_status(self.repo))
        execution["blockerRecheck"] = {
            "status": "complete", "baseline": basis, "finishedAt": "now",
            "requestFingerprint": server.blocker_recovery.recheck_fingerprint(task, basis),
            "acceptedResultFingerprint": server.execution_result_fingerprint(task),
            "blockers": server.blocker_recovery.normalize_blockers(execution["completionBlockers"], check_rows=[row]),
            "run": {"sessionSlot": "blockerRecheck", "runId": "fresh-recheck", "finishedAt": "now", "toolCompletions": 1},
            "result": {"can_continue": True, "summary": "原控制台问题已逐项核实，仅剩独立检查",
                       "rule_contract_digest": digest, "checks": checks},
        }
        review_scope = server.execution_delivery_paths(task, server.worktree_change_snapshot(self.repo), [])
        execution["reviewBeforeRequiredCheck"] = {
            "passed": True, "verdict": "pass", "finishedAt": "old-time",
            "inputBinding": server.required_check_review_binding(task, server.git_status(self.repo), review_scope),
            "reviewResult": copy.deepcopy(execution["review"]),
        }
        return task_id, digest, scope

    def reviewer(self, task_id, digest, scope, *, valid=True, receipt=True):
        def run(identity, operation, command, _cwd, _output, slot, **_kwargs):
            self.assertEqual((identity, operation, slot), (task_id, "execution", "review"))
            self.assertIn("check_reviews", command[-1])
            self.assertIn(scope, command[-1])
            self.assertNotIn("resume", command)
            if receipt:
                server.TASKS[identity]["execution"]["lastCodexRun"] = {
                    "sessionSlot": "review", "runId": "new-independent-review", "finishedAt": "now", "toolCompletions": 1}
            result = {"verdict": "pass", "summary": "源码审查完成", "findings": [],
                      "verification_gaps": [], "rule_contract_digest": digest}
            if valid:
                result["check_reviews"] = [{"check_id": "source-review", "scope": scope, "status": "passed",
                    "result": "当前源码满足已批准标准", "evidence_refs": ["feature.cs:1"]}]
            return result, "new-review-thread"
        return run

    def test_fresh_recheck_registers_legacy_review_and_preserves_original_evidence(self):
        for fast in (False, True):
            with self.subTest(fast=fast):
                task_id, digest, scope = self.seed_rechecked_gap()
                before = server.get_task_copy(task_id)
                with mock.patch.object(server, "recheck_execution_blockers", return_value=True) as recheck, \
                     mock.patch.object(server, "run_implementation", side_effect=AssertionError("No implementation")), \
                     mock.patch.object(server, "run_app_server_structured", side_effect=AssertionError("No fast edits")), \
                     mock.patch.object(server, "run_codex_structured", side_effect=self.reviewer(task_id, digest, scope)) as review:
                    (server.quick_execution_job if fast else server.execution_job)(task_id, "新的登记入口已修复，请核实")
                review.assert_called_once()
                recheck.assert_called_once()
                task = server.get_task_copy(task_id)
                execution = task["execution"]
                self.assertEqual((task["stage"], execution["status"], execution["flowMode"]), ("verify", "complete", "standard"))
                self.assertEqual(task["ruleContract"], before["ruleContract"])
                self.assertEqual(execution["recoveryHistory"][-1]["result"], before["execution"]["result"])
                self.assertEqual(execution["result"]["verification_history"][0]["item"]["status"], "skipped")
                self.assertEqual(execution["result"]["verification"][0]["verification_context"]["run_id"], "new-independent-review")
                self.assertTrue(all(item["status"] == "resolved" for item in execution["recovery"]["issues"]))
                self.assertFalse(execution["completionBlockers"])
                self.assertFalse(task["verification"]["approved"])
                self.assertFalse(task["git"]["committed"])

    def test_old_bare_pass_and_missing_new_receipt_cannot_register_check(self):
        for valid, receipt in ((False, True), (True, False)):
            with self.subTest(valid=valid, receipt=receipt):
                task_id, digest, scope = self.seed_rechecked_gap()
                before = copy.deepcopy(server.TASKS[task_id]["execution"]["result"]["verification"])
                with mock.patch.object(server, "run_codex_structured", side_effect=self.reviewer(
                        task_id, digest, scope, valid=valid, receipt=receipt)) as review:
                    self.assertTrue(server.resume_rechecked_verification(task_id))
                review.assert_called_once()
                task = server.get_task_copy(task_id)
                self.assertEqual(task["execution"]["result"]["verification"], before)
                self.assertEqual(task["stage"], "execute")
                self.assertTrue(task["execution"]["completionBlockers"])
                self.assertFalse(task["verification"]["approved"])
                self.assertFalse(task["git"]["committed"])

    def test_unresolved_or_omitted_legacy_issue_is_not_erased(self):
        for mode in ("open", "omitted", "actionable"):
            with self.subTest(mode=mode):
                task_id, _, _ = self.seed_rechecked_gap()
                execution = server.TASKS[task_id]["execution"]
                report = execution["blockerRecheck"]["result"]
                if mode == "omitted":
                    report["checks"].pop(0)
                else:
                    report["checks"][0].update(status=mode, next_action="先处理控制台故障")
                    report["can_continue"] = mode != "open"
                original = copy.deepcopy(execution["result"])
                with mock.patch.object(server, "run_review", return_value={
                        "verdict": "pass", "findings": [], "rule_contract_digest": server.task_rules.current_digest(server.TASKS[task_id])}):
                    server.resume_rechecked_verification(task_id)
                self.assertEqual(execution["result"], original)
                self.assertEqual(server.TASKS[task_id]["stage"], "execute")

    def test_changed_basis_or_required_failure_cannot_register_review(self):
        for mode in ("source", "fingerprint", "receipt", "failure", "prerequisite"):
            with self.subTest(mode=mode):
                task_id, _, _ = self.seed_rechecked_gap()
                task = server.TASKS[task_id]
                execution = task["execution"]
                if mode == "source":
                    (self.repo / "feature.cs").write_text("class ChangedFeature {}\n")
                elif mode == "fingerprint":
                    execution["blockerRecheck"]["acceptedResultFingerprint"] = "old-result"
                elif mode == "receipt":
                    execution["blockerRecheck"]["run"].pop("toolCompletions")
                elif mode == "failure":
                    execution["result"]["verification"][0]["status"] = "failed"
                else:
                    execution["blockerRecheck"]["result"]["checks"][-1]["next_action"] = "等待产品批准后执行独立审查。"
                original = copy.deepcopy(execution["result"]["verification"])
                with mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}):
                    server.resume_rechecked_verification(task_id)
                self.assertEqual(execution["result"]["verification"], original)
                self.assertEqual(task["stage"], "execute")
                self.assertNotIn("pendingReviewChecks", execution)

    def test_review_in_flight_source_or_scope_change_preserves_skipped_ledger(self):
        for change in ("source", "checks"):
            with self.subTest(change=change):
                task_id, digest, scope = self.seed_rechecked_gap()
                execution = server.TASKS[task_id]["execution"]
                original = copy.deepcopy(execution["result"]["verification"])

                def changed_review(*_args, **_kwargs):
                    if change == "source":
                        (self.repo / "feature.cs").write_text("class ChangedDuringReview {}\n")
                    else:
                        execution["pendingReviewChecks"][0]["scope"] = "different scope"
                    return {"verdict": "pass", "findings": [], "rule_contract_digest": digest,
                            "check_reviews": [{"check_id": "source-review", "scope": scope, "status": "passed",
                                               "result": "Checked", "evidence_refs": ["feature.cs:1"]}]}

                with mock.patch.object(server, "run_review", side_effect=changed_review):
                    with self.assertRaises(server.WorkflowError):
                        server.resume_rechecked_verification(task_id)
                self.assertEqual(execution["result"]["verification"], original)
                self.assertTrue(execution["completionBlockers"])
                self.assertFalse(server.TASKS[task_id]["verification"]["approved"])
