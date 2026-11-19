"""Interrupted repair writes stay owned across scanner, recheck and Review cycles.

The Daily incident's failed row/command shape is replayed in an isolated Git
repository. The scanner and ownership checks execute normally; only model
transports are replaced. No live task or Pawdoku checkout is read by these tests.
"""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_baseline_log_flow as fixtures
import test_interrupted_execution_ownership as ownership_fixtures

server = fixtures.server

DAILY_FAILURE = {
    "check": "维护日志扫描", "check_id": "DP-CHECK-MAINTENANCE",
    "scope": "任务日志查询daily-shape-puzzle-completion-limit及扫描器报告的全库错误",
    "command": "python3 -B Tools/Docs/search_maintenance_logs.py --scope task --query daily-shape-puzzle-completion-limit --format json",
    "evidence": "exit=1；13份其他任务日志共25条错误，complete=false；本任务日志成功返回。",
    "supersedes": [], "result": "失败保留；未扩大范围修复其他任务日志。", "status": "failed",
}


class InterruptedRepairRecoveryTests(unittest.TestCase):
    setUp = fixtures.BaselineLogFlowTests.setUp
    tearDown = fixtures.BaselineLogFlowTests.tearDown
    seed_execution_task = fixtures.BaselineLogFlowTests.seed_execution_task
    quick_result = fixtures.BaselineLogFlowTests.quick_result
    write = fixtures.BaselineLogFlowTests.write
    log_text = staticmethod(fixtures.BaselineLogFlowTests.log_text)
    seed_log_baseline = fixtures.BaselineLogFlowTests.seed_log_baseline
    old_log = fixtures.BaselineLogFlowTests.old_log
    own_log = fixtures.BaselineLogFlowTests.own_log
    code_path = fixtures.BaselineLogFlowTests.code_path
    scanner_path = fixtures.BaselineLogFlowTests.scanner_path

    write_receipt = ownership_fixtures.InterruptedExecutionOwnershipTests.write_receipt

    def seed_incident(self, *, bugfix=False):
        task_id = self.seed_log_baseline()
        self.write(self.own_log, self.log_text("daily-shape-puzzle-completion-limit owned log"))
        task = server.TASKS[task_id]
        result = self.quick_result()
        result.update(outcome="partial", changed_files=[self.code_path, self.own_log],
                      blockers=["自动检查未通过：维护日志扫描"], verification=[copy.deepcopy(DAILY_FAILURE)])
        task["execution"].update(result=result, mode="bugfix" if bugfix else "acceptance_fix",
                                 status="needs_attention", phase="implementation",
                                 completionBlockers=list(result["blockers"]),
                                 taskChangedFileFingerprints=server.worktree_change_snapshot(self.repo))
        if bugfix:
            task["stage"] = "bugfix"
            task["bugfix"].update(status="running", description="Repair the approved current behavior")
        return task_id

    def interrupt(self, task_id, *, cancel=False, running=False, foreign=False):
        error = (server.WorkflowError("用户已停止当前任务。") if cancel else
                 server.ExecutionServiceError("人工验收返修连续480秒没有新进展。", code="timeout"))
        original = copy.deepcopy(server.TASKS[task_id]["execution"]["result"])
        before_hash = server.TASKS[task_id]["execution"]["taskChangedFileFingerprints"][self.own_log]

        def implementation(*_args, **_kwargs):
            with (self.repo / self.own_log).open("a") as stream:
                stream.write("\n## Interrupted repair\nActual owned task log update.\n")
            if foreign:
                self.write("foreign.cs", "class ForeignMixed {}\n")
            self.write_receipt(task_id, [self.own_log] + (["foreign.cs"] if foreign else []))
            if cancel:
                server.CANCEL_REQUESTED.add(task_id)
            if running:
                server.ACTIVE_PROCESSES[task_id] = mock.Mock(poll=mock.Mock(return_value=None))
            raise error

        with mock.patch.object(server, "run_implementation", side_effect=implementation), \
                mock.patch.object(server, "run_review") as review:
            with self.assertRaises(type(error)) as raised:
                server.execution_job(task_id, "", acceptance_fix=server.TASKS[task_id]["stage"] != "bugfix")
        self.assertIs(raised.exception, error)
        review.assert_not_called()
        task = server.get_task_copy(task_id)
        self.assertEqual(task["execution"]["result"], original)
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        return task, before_hash

    def test_interrupted_daily_repair_rechecks_real_baseline_then_reviews_without_reimplementation(self):
        task_id = self.seed_incident()
        self.write("foreign.cs", "class ForeignBefore {}\n")
        task, before_hash = self.interrupt(task_id, foreign=True)
        current = server.worktree_change_snapshot(self.repo)
        self.assertNotEqual(current[self.own_log], before_hash)
        self.assertEqual(task["execution"]["taskChangedFileFingerprints"][self.own_log], current[self.own_log])
        self.assertNotIn("foreign.cs", task["execution"]["taskChangedFileFingerprints"])
        self.assertIn("foreign.cs", task["execution"]["taskMixedChangedFiles"])

        # Resume the same approved work after the process has stopped. The
        # original failed report is deliberately not replaced by a fresh pass.
        server.TASKS[task_id]["execution"].update(recheckBlockers=True, forceBlockerRecheck=True)

        def classify(*_args, **_kwargs):
            live = server.get_task_copy(task_id)
            assessment = live["execution"].get("baselineLogAssessment")
            self.assertIsNotNone(assessment)
            self.assertEqual(assessment["affected_paths"], [self.old_log])
            self.assertEqual(assessment["task_log_paths"], [self.own_log])
            self.assertEqual(live["execution"]["result"]["verification"], [DAILY_FAILURE])
            self.assertFalse(any(row["route"] == "blocking" for row in live["execution"]["checkResults"]["items"]))
            # Reproduce the incident's second-round model classification. A
            # model cannot turn a fresh controller-observed notice back into
            # an external-input gate merely by overlooking that observation.
            checks = [{**item, "status": "open", "evidence": ["Model still claims server baseline evidence is missing"],
                       "next_action": "Wait for server baseline evidence"}
                      for item in live["execution"]["blockerRecheck"]["blockers"]]
            return {"can_continue": False, "summary": "Model misclassifies the observed baseline as missing input",
                    "checks": checks, "verification": None}, None

        with mock.patch.object(server, "run_codex_structured", side_effect=classify) as recheck, \
                mock.patch.object(server, "run_implementation", side_effect=AssertionError("Must not reimplement a metadata notice")) as implement, \
                mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}) as review:
            self.assertTrue(server.recheck_execution_blockers(task_id, ""))
            rechecked = server.get_task_copy(task_id)["execution"]["blockerRecheck"]
            self.assertFalse(rechecked["reportedResult"]["can_continue"])
            self.assertTrue(rechecked["result"]["can_continue"])
            self.assertTrue(server.resume_rechecked_verification(task_id))
        recheck.assert_called_once()
        implement.assert_not_called()
        review.assert_called_once()
        task = server.get_task_copy(task_id)
        self.assertEqual((task["stage"], task["execution"]["status"]), ("verify", "complete"))
        self.assertEqual(task["execution"]["result"]["verification"], [DAILY_FAILURE])
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        self.assertFalse(server.manual_verification_checks_pass(task, []))
        self.assertEqual((self.repo / "foreign.cs").read_text(), "class ForeignMixed {}\n")
        with mock.patch.object(server, "run_codex_structured") as repeated:
            self.assertFalse(server.resume_rechecked_verification(task_id))
        repeated.assert_not_called()

    def test_bugfix_cancellation_captures_owned_delta_but_keeps_cancellation_and_failure(self):
        task_id = self.seed_incident(bugfix=True)
        task, before_hash = self.interrupt(task_id, cancel=True)
        after_hash = server.worktree_change_snapshot(self.repo)[self.own_log]
        self.assertNotEqual(before_hash, after_hash)
        self.assertEqual(task["execution"]["taskChangedFileFingerprints"][self.own_log], after_hash)
        self.assertIn(task_id, server.CANCEL_REQUESTED)
        self.assertEqual(task["stage"], "bugfix")
        self.assertEqual(task["execution"]["result"]["verification"], [DAILY_FAILURE])

    def test_acceptance_fix_running_process_cannot_refresh_owned_snapshot(self):
        task_id = self.seed_incident()
        task, before_hash = self.interrupt(task_id, running=True)
        self.assertNotEqual(server.worktree_change_snapshot(self.repo)[self.own_log], before_hash)
        self.assertEqual(task["execution"]["taskChangedFileFingerprints"][self.own_log], before_hash)
        self.assertIsNone(server.ACTIVE_PROCESSES[task_id].poll())
        self.assertEqual(task["stage"], "execute")
        self.assertNotEqual(task["execution"]["status"], "complete")
        self.assertEqual(task["execution"]["result"]["verification"], [DAILY_FAILURE])

    def test_success_after_new_state_keeps_writes_but_cannot_replace_failure_or_start_review(self):
        for change in ("pause", "input", "failed", "plan"):
            with self.subTest(change=change):
                task_id = self.seed_incident()
                server.arm_automatic_recovery(server.TASKS[task_id]["execution"])
                expected = copy.deepcopy(server.TASKS[task_id]["execution"]["result"])
                new_failure = {"check": "Independent failure arrived during the write", "status": "failed"}
                note = {"role": "user", "note": "A new instruction arrived during this attempt"}

                def implementation(*_args, **_kwargs):
                    with (self.repo / self.own_log).open("a") as stream:
                        stream.write("\nActual repair output completed just as task state changed.\n")
                    self.write_receipt(task_id, [self.own_log])
                    live = server.TASKS[task_id]
                    if change == "pause":
                        live["execution"]["automaticRecovery"]["status"] = "paused"
                    elif change == "input":
                        live.setdefault("userInputHistory", []).append(note)
                    elif change == "failed":
                        live["execution"]["result"]["verification"].append(new_failure)
                    else:
                        live["plan"]["approved"] = False
                    return self.quick_result(), None

                with mock.patch.object(server, "run_implementation", side_effect=implementation), \
                        mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}) as review:
                    with self.assertRaises(server.WorkflowError):
                        server.execution_job(task_id, "", acceptance_fix=True)
                review.assert_not_called()
                task = server.get_task_copy(task_id)
                if change == "failed":
                    expected["verification"].append(new_failure)
                self.assertEqual(task["execution"]["result"], expected)
                if change == "pause":
                    self.assertEqual(task["execution"]["automaticRecovery"]["status"], "paused")
                elif change == "input":
                    self.assertIn(note, task["userInputHistory"])
                elif change == "plan":
                    self.assertFalse(task["plan"]["approved"])
                self.assertEqual(task["execution"]["taskChangedFileFingerprints"][self.own_log],
                                 server.worktree_change_snapshot(self.repo)[self.own_log])
                self.assertEqual(task["stage"], "execute")
                self.assertFalse(task["verification"]["approved"])

    def test_superseding_attempt_cannot_take_the_old_attempt_delta_or_result(self):
        task_id = self.seed_incident()
        before = copy.deepcopy(server.TASKS[task_id]["execution"])

        def implementation(*_args, **_kwargs):
            with (self.repo / self.own_log).open("a") as stream:
                stream.write("\nOld writer output before a new owner took over.\n")
            server.TASKS[task_id]["execution"]["implementationAttempt"] = {
                "id": "new-attempt", "status": "running", "mode": "acceptance_fix"}
            return self.quick_result(), None

        with mock.patch.object(server, "run_implementation", side_effect=implementation), \
                mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}) as review:
            with self.assertRaises(server.WorkflowError):
                server.execution_job(task_id, "", acceptance_fix=True)
        review.assert_not_called()
        task = server.get_task_copy(task_id)
        self.assertEqual(task["execution"]["implementationAttempt"]["id"], "new-attempt")
        self.assertNotIn("afterSnapshot", task["execution"]["implementationAttempt"])
        self.assertEqual(task["execution"]["taskChangedFileFingerprints"], before["taskChangedFileFingerprints"])
        self.assertEqual(task["execution"]["result"], before["result"])

    def test_source_changed_during_review_cannot_complete_the_old_candidate(self):
        task_id = self.seed_incident()

        def review_old_candidate(*_args, **_kwargs):
            self.write(self.code_path, "class Feature { public bool Enabled => false; }\n")
            return {"verdict": "pass", "findings": []}

        with mock.patch.object(server, "run_implementation", return_value=(self.quick_result(), None)), \
                mock.patch.object(server, "run_review", side_effect=review_old_candidate) as review:
            with self.assertRaises(server.WorkflowError):
                server.execution_job(task_id, "", acceptance_fix=True)
        review.assert_called_once()
        task = server.get_task_copy(task_id)
        self.assertEqual(task["stage"], "execute")
        self.assertNotEqual(task["execution"]["status"], "complete")
        self.assertNotEqual((task["execution"].get("review") or {}).get("verdict"), "pass")
        self.assertIn(DAILY_FAILURE, task["execution"]["result"]["verification"])
        self.assertFalse(task["verification"]["approved"])
        self.assertIn("Enabled => false", (self.repo / self.code_path).read_text())


if __name__ == "__main__":
    unittest.main()
