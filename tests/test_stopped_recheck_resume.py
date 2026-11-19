from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_controller as controller


server = controller.server


class StoppedRecheckResumeTests(unittest.TestCase):
    setUp = controller.ControllerTests.setUp
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task
    quick_result = controller.ControllerTests.quick_result

    def seed_stopped(self, status="error"):
        task_id = self.seed_execution_task()
        result = self.quick_result()
        result.update({"outcome": "blocked", "blockers": ["index_check: 原真实索引问题"]})
        result["verification"].append({"check": "真实索引", "status": "failed", "result": "原失败保留"})
        task = server.TASKS[task_id]
        task["execution"].update({
            "status": status, "phase": "stopping", "recheckBlockers": True,
            "result": result, "completionBlockers": ["index_check: 原真实索引问题"],
            "automaticRecovery": {"enabled": False, "status": "paused", "reason": "用户停止"},
        })
        baseline = server.execution_recheck_context(task, server.git_status(self.repo))
        fingerprint = server.blocker_recovery.recheck_fingerprint(task, baseline)
        blockers = [{"id": "index_check", "finding": "原真实索引问题", "evidence": [], "next_action": "核实真实索引"}]
        task["execution"]["blockerRecheck"] = {
            "status": "error", "error": "用户已停止当前任务。", "baseline": baseline,
            "requestFingerprint": fingerprint, "blockers": blockers,
        }
        task["execution"]["blockerRecheckHistory"] = [{
            "status": "complete", "baseline": copy.deepcopy(baseline), "requestFingerprint": fingerprint,
            "blockers": copy.deepcopy(blockers), "result": {"can_continue": True, "summary": "旧核实",
                "checks": [{"id": "index_check", "status": "resolved", "finding": "旧证据曾允许继续",
                            "evidence": ["旧记录"], "next_action": "继续原流程"}]},
        }]
        return task_id

    def test_explicit_execution_with_or_without_legacy_flag_prepares_fresh_readonly_retry(self):
        for status in ("error", "interrupted"):
            for flag in (False, True):
                with self.subTest(status=status, flag=flag):
                    task_id = self.seed_stopped(status)
                    before = copy.deepcopy(server.TASKS[task_id])
                    self.assertFalse(server.automatic_recovery_eligible(before))
                    server.prepare_execution_request(task_id, False, recheck_blockers=flag)
                    after = server.TASKS[task_id]
                    self.assertTrue(after["execution"]["recheckBlockers"])
                    self.assertTrue(after["execution"]["forceBlockerRecheck"])
                    self.assertEqual(after["execution"]["phase"], "blocker_recheck")
                    self.assertEqual(after["execution"]["blockerRecheck"], before["execution"]["blockerRecheck"])
                    self.assertEqual(after["execution"]["result"], before["execution"]["result"])
                    self.assertEqual(after["stage"], "execute")
                    self.assertFalse(after["verification"]["approved"])
                    self.assertIsNone(after["execution"]["review"])

    def test_retry_runs_new_readonly_request_and_does_not_reuse_old_can_continue(self):
        task_id = self.seed_stopped()
        stopped = copy.deepcopy(server.TASKS[task_id]["execution"]["blockerRecheck"])
        failed = copy.deepcopy(server.TASKS[task_id]["execution"]["result"]["verification"])
        server.prepare_execution_request(task_id, False, recheck_blockers=True)
        fresh = {"can_continue": False, "summary": "新核实仍有问题", "checks": [{
            "id": "index_check", "status": "open", "finding": "新核实发现真实索引仍失败",
            "evidence": ["当前只读验证失败"], "next_action": "保留并修复实际索引问题",
        }]}

        def model(*args, **kwargs):
            command = args[2]
            self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
            self.assertNotIn("resume", command)
            return copy.deepcopy(fresh), None

        with mock.patch.object(server, "run_codex_structured", side_effect=model) as run, \
                mock.patch.object(server, "reusable_interrupted_recheck", wraps=server.reusable_interrupted_recheck) as reuse, \
                mock.patch.object(server, "run_implementation") as implementation, \
                mock.patch.object(server, "run_review") as review:
            self.assertFalse(server.recheck_execution_blockers(task_id, ""))
        run.assert_called_once()
        reuse.assert_not_called()
        implementation.assert_not_called()
        review.assert_not_called()
        after = server.TASKS[task_id]
        self.assertEqual(after["execution"]["blockerRecheck"]["result"], fresh)
        self.assertIn(stopped, after["execution"]["blockerRecheckHistory"])
        self.assertEqual(after["execution"]["result"]["verification"], failed)
        self.assertEqual(after["execution"]["status"], "needs_attention")
        self.assertEqual(after["stage"], "execute")
        self.assertFalse(after["verification"]["approved"])

    def test_missing_provenance_or_normal_implementation_stop_does_not_gain_exception(self):
        for missing in ("recheck_flag", "blockers", "requestFingerprint", "baseline", "baseline_digest", "original_result", "error_status"):
            for flag in (False, True):
                with self.subTest(missing=missing, flag=flag):
                    task_id = self.seed_stopped()
                    execution = server.TASKS[task_id]["execution"]
                    if missing == "recheck_flag": execution["recheckBlockers"] = False
                    elif missing == "original_result": execution["result"] = None
                    elif missing == "baseline_digest": execution["blockerRecheck"]["baseline"].pop("code_digest")
                    elif missing == "error_status": execution["status"] = "complete"
                    else: execution["blockerRecheck"].pop(missing)
                    before = copy.deepcopy(server.TASKS[task_id])
                    # With no blocked-request origin the existing ordinary retry
                    # remains an ordinary retry; it cannot request this exception.
                    if missing == "blockers" and not flag:
                        continue
                    with self.assertRaises(server.WorkflowError):
                        server.prepare_execution_request(task_id, False, recheck_blockers=flag)
                    self.assertEqual(server.TASKS[task_id], before)

    def test_reset_or_active_request_is_rejected_without_mutation_and_health_marks_version(self):
        for reset, active in ((True, None), (False, "execution")):
            task_id = self.seed_stopped()
            server.TASKS[task_id]["activeJob"] = active
            before = copy.deepcopy(server.TASKS[task_id])
            with self.assertRaises(server.WorkflowError):
                server.prepare_execution_request(task_id, reset, recheck_blockers=True)
            self.assertEqual(server.TASKS[task_id], before)
        self.assertTrue(server.health_payload()["capabilities"]["stoppedReadOnlyRecheckResume"])


if __name__ == "__main__":
    unittest.main()
