"""Actual recovery routing with isolated Git state and no model calls."""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_recovery_routing as routing
import test_workflow_review_gate as unit


server = routing.server


class WorkflowReviewGateFlowTests(unittest.TestCase):
    setUp = routing.RecoveryRoutingTests.setUp
    tearDown = routing.RecoveryRoutingTests.tearDown
    seed_execution_task = routing.RecoveryRoutingTests.seed_execution_task
    quick_result = routing.RecoveryRoutingTests.quick_result
    issue = staticmethod(routing.RecoveryRoutingTests.issue)
    seed_recovery = routing.RecoveryRoutingTests.seed_recovery

    def seed_handoff(self):
        task_id = self.seed_recovery("resolved")
        sample = unit.WorkflowReviewGateTests()
        sample.setUp()
        with server.mutate_task(task_id) as task:
            task["execution"]["blockerRecheck"]["result"]["checks"].append(copy.deepcopy(sample.issue))
        return task_id

    def test_both_workers_run_independent_review_without_another_implementation_or_manual_review_case(self):
        for fast in (False, True):
            with self.subTest(fast=fast):
                task_id = self.seed_handoff()
                server.TASKS[task_id]["execution"]["flowMode"] = "fast" if fast else "standard"
                before = server.get_task_copy(task_id)
                with mock.patch.object(server, "recheck_execution_blockers", return_value=True), \
                        mock.patch.object(server, "run_implementation") as implementation, \
                        mock.patch.object(server, "run_app_server_structured") as quick, \
                        mock.patch.object(server, "run_codex_structured") as model, \
                        mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}) as review:
                    (server.quick_execution_job if fast else server.execution_job)(task_id, "")
                implementation.assert_not_called()
                quick.assert_not_called()
                model.assert_not_called()
                review.assert_called_once()
                after = server.get_task_copy(task_id)
                self.assertEqual(after["stage"], "verify")
                self.assertEqual(after["execution"]["flowMode"], "standard")
                self.assertFalse(after["verification"]["approved"])
                self.assertFalse(after["git"]["committed"])
                self.assertEqual(after["execution"]["result"]["manual_cases"], before["execution"]["result"]["manual_cases"])
                history = after["execution"]["recoveryHistory"][-1]
                self.assertEqual(history["checks"], before["execution"]["blockerRecheck"]["result"]["checks"])
                self.assertEqual(history["checks"][-1]["status"], "actionable")
                self.assertEqual(history["workflowGateObservations"][0]["original"], history["checks"][-1])
                self.assertEqual(after["execution"]["result"]["verification"], before["execution"]["result"]["verification"])

    def test_real_failed_check_preserves_failure_and_never_starts_review(self):
        task_id = self.seed_handoff()
        failed = {"check_id": "business", "scope": "save-upgrade", "check": "存档升级", "status": "failed", "result": "旧档损坏"}
        server.TASKS[task_id]["execution"]["result"]["verification"].append(failed)
        before = copy.deepcopy(server.TASKS[task_id])
        with mock.patch.object(server, "run_review") as review:
            self.assertFalse(server.resume_rechecked_verification(task_id))
        review.assert_not_called()
        after = server.get_task_copy(task_id)
        self.assertEqual(after["execution"]["result"], before["execution"]["result"])
        self.assertIn(failed, after["execution"]["result"]["verification"])
        self.assertEqual(after["stage"], "execute")

    def test_existing_needs_fix_never_becomes_administrative_step(self):
        task_id = self.seed_handoff()
        needs_fix = {"verdict": "needs_fix", "findings": [{"priority": "P2", "title": "首装缺少门禁"}]}
        server.TASKS[task_id]["execution"]["review"] = copy.deepcopy(needs_fix)
        with mock.patch.object(server, "run_review") as review:
            self.assertFalse(server.resume_rechecked_verification(task_id, fast=True))
        review.assert_not_called()
        after = server.get_task_copy(task_id)
        self.assertEqual(after["execution"]["review"], needs_fix)
        self.assertEqual(after["stage"], "execute")

    def test_new_review_findings_are_retained_and_do_not_enter_acceptance(self):
        task_id = self.seed_handoff()
        needs_fix = {"verdict": "needs_fix", "findings": [{"priority": "P1", "title": "运行时可丢存档"}]}
        with mock.patch.object(server, "run_review", return_value=copy.deepcopy(needs_fix)) as review:
            self.assertTrue(server.resume_rechecked_verification(task_id, fast=True))
        review.assert_called_once()
        after = server.get_task_copy(task_id)
        self.assertEqual(after["stage"], "execute")
        self.assertEqual(after["execution"]["review"], needs_fix)
        self.assertEqual(after["execution"]["flowMode"], "standard")
        self.assertFalse(after["verification"]["approved"])

    def test_stale_source_does_not_resume_or_consume_raw_record(self):
        task_id = self.seed_handoff()
        (self.repo / "feature.cs").write_text("class Feature { /* new external edit */ }\n")
        before = copy.deepcopy(server.TASKS[task_id]["execution"]["blockerRecheck"])
        with mock.patch.object(server, "run_review") as review:
            self.assertFalse(server.resume_rechecked_verification(task_id))
        review.assert_not_called()
        self.assertEqual(server.TASKS[task_id]["execution"]["blockerRecheck"], before)
        self.assertEqual(server.TASKS[task_id]["stage"], "execute")

    def test_new_feedback_or_failure_during_handoff_review_prevents_old_pass(self):
        for kind in ("note", "failed", "cancel", "archive"):
            with self.subTest(kind=kind):
                task_id = self.seed_handoff()
                new_failure = {"check_id": "new-runtime-failure", "check": "当前档案", "status": "failed", "result": "新反馈丢进度"}

                def reviewed(*args, **kwargs):
                    with server.mutate_task(task_id) as task:
                        if kind == "failed":
                            task["execution"]["result"]["verification"].append(copy.deepcopy(new_failure))
                        elif kind == "note":
                            task.setdefault("userInputHistory", []).append({
                                "role": "user", "note": "刚才仍复现丢进度，需要保留这个问题", "time": "2026-10-28T20:00:00Z",
                            })
                        elif kind == "cancel":
                            server.CANCEL_REQUESTED.add(task_id)
                            self.addCleanup(server.CANCEL_REQUESTED.discard, task_id)
                            task["execution"]["phase"] = "stopping"
                        else:
                            task["archivedAt"] = "2026-10-28T20:00:00Z"
                    return {"verdict": "pass", "findings": []}

                with mock.patch.object(server, "run_review", side_effect=reviewed):
                    with self.assertRaises(server.WorkflowError):
                        server.resume_rechecked_verification(task_id)
                after = server.get_task_copy(task_id)
                self.assertEqual(after["stage"], "execute")
                self.assertFalse(after["verification"]["approved"])
                if kind == "failed":
                    self.assertIn(new_failure, after["execution"]["result"]["verification"])
                elif kind == "note":
                    self.assertIn("刚才仍复现丢进度", after["userInputHistory"][-1]["note"])
                elif kind == "cancel":
                    self.assertEqual(after["execution"]["phase"], "stopping")
                    server.CANCEL_REQUESTED.discard(task_id)
                else:
                    self.assertEqual(after["archivedAt"], "2026-10-28T20:00:00Z")

    def test_new_input_before_handoff_lock_is_not_erased_by_candidate(self):
        task_id = self.seed_handoff()
        previous_result = copy.deepcopy(server.TASKS[task_id]["execution"]["result"])
        actual_gate = server.execution_completion_blockers

        def gate_with_new_input(*args, **kwargs):
            blockers = actual_gate(*args, **kwargs)
            server.TASKS[task_id].setdefault("userInputHistory", []).append({
                "role": "user", "note": "新反馈：保存后继续仍丢失进度", "time": "2026-10-28T20:00:00Z",
            })
            return blockers

        with mock.patch.object(server, "execution_completion_blockers", side_effect=gate_with_new_input), \
                mock.patch.object(server, "run_review") as review:
            with self.assertRaises(server.WorkflowError):
                server.resume_rechecked_verification(task_id)
        review.assert_not_called()
        after = server.get_task_copy(task_id)
        self.assertEqual(after["execution"]["result"], previous_result)
        self.assertFalse(after["execution"]["blockerRecheck"].get("consumedAt"))
        self.assertEqual(after["stage"], "execute")


if __name__ == "__main__":
    unittest.main()
