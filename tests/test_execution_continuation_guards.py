"""Continuation respects cancellation, other edits and truthful review status."""
import contextlib
import copy
import types
import unittest
from unittest import mock

import execution_continuation as continuation
import test_controller as fixtures


class ContinuationRaceTests(unittest.TestCase):
    def test_pause_or_new_generation_during_scope_check_never_runs_old_feedback(self):
        for change in ("pause", "generation"):
            with self.subTest(change=change):
                task = {"execution": {"status": "needs_attention", "phase": "implementation",
                    "automaticRecovery": {"enabled": True, "status": "armed", "generation": "old",
                                          "feedback": "old feedback", "checks": 0}}}

                @contextlib.contextmanager
                def mutate(_):
                    yield task

                def scope_check(*_):
                    state = task["execution"]["automaticRecovery"]
                    if change == "pause":
                        state.update(enabled=False, status="paused")
                    else:
                        state.update(generation="new", feedback="new feedback")
                    return False

                recheck = mock.Mock()
                c = types.SimpleNamespace(
                    get_task_copy=lambda _: copy.deepcopy(task), mutate_task=mutate,
                    hold_stalled_review=lambda _: False,
                    hold_delivery_recovery=mock.Mock(return_value=False),
                    automatic_recovery_authorized=lambda t, **_: t["execution"]["automaticRecovery"]["enabled"],
                    automatic_rule_review_recovery_eligible=lambda *_, **__: False,
                    automatic_recovery_eligible=lambda *_, **__: True,
                    automatic_review_recovery_eligible=lambda *_, **__: False,
                    prepare_direct_check_recovery=scope_check,
                    recheck_execution_blockers=recheck)
                continuation.run(c, "fixture")
                c.hold_delivery_recovery.assert_called_once_with("fixture", "old")
                recheck.assert_not_called()
                state = task["execution"]["automaticRecovery"]
                self.assertEqual(state["checks"], 0)
                self.assertEqual(state["status"], "paused" if change == "pause" else "armed")

    def test_continuous_attempt_counts_are_not_legacy_confirmation_limits(self):
        state = {"policy": continuation.POLICY, "checks": 9, "repairs": 8}
        self.assertGreater(fixtures.server.recovery_progress.check_limit(state), 9)
        self.assertGreater(fixtures.server.recovery_progress.repair_limit(state), 8)
        state.pop("policy")
        self.assertLessEqual(fixtures.server.recovery_progress.check_limit(state), 4)
        self.assertLessEqual(fixtures.server.recovery_progress.repair_limit(state), 3)

    def test_implementation_interruptions_are_bounded_without_spending_business_repairs(self):
        class ServiceError(Exception):
            code = "disconnected"
        class PartialError(Exception):
            pass
        task = {"execution": {"phase": "implementation", "status": "interrupted",
            "automaticRecovery": {"policy": continuation.POLICY, "enabled": True,
                                  "generation": "same", "repairs": 0, "status": "armed"}}}
        events = []
        c = types.SimpleNamespace(PartialWorkflowError=PartialError, ExecutionServiceError=ServiceError,
            automatic_recovery_authorized=lambda *_, **__: True,
            automatic_recovery_fingerprint=lambda _: "same-input", time=types.SimpleNamespace(time=lambda: 1),
            add_event=lambda _task, message, *_args: events.append(message))
        for number in range(3):
            self.assertTrue(continuation.recover_interrupted_implementation(c, task, ServiceError()))
            if number < 2:
                self.assertEqual(task["execution"]["automaticRecovery"]["status"], "continuation_scheduled")
        state = task["execution"]["automaticRecovery"]
        self.assertEqual(state["status"], "waiting_for_change")
        self.assertEqual(state["stopReason"], "transport_exhausted")
        self.assertIsNone(state["nextRetryAt"])
        self.assertEqual(state["repairs"], 0)
        self.assertEqual(state["generation"], "same")
        self.assertEqual(task["execution"]["status"], "needs_attention")


class CleanConsumerTests(unittest.TestCase):
    setUp = fixtures.ControllerTests.setUp
    tearDown = fixtures.ControllerTests.tearDown
    seed_task = fixtures.ControllerTests.seed_task

    def allowed(self, path="README.md"):
        return continuation.clean_review_target(fixtures.server.DEVICE_CONTROLLER, self.repo, path)

    def test_clean_tracked_consumer_is_available_for_review_repair(self):
        self.assertTrue(self.allowed())

    def test_untracked_and_dirty_consumers_are_not_claimed(self):
        (self.repo / "other.cs").write_text("other task\n")
        self.assertFalse(self.allowed("other.cs"))
        (self.repo / "README.md").write_text("other task\n")
        self.assertFalse(self.allowed())

    def test_index_change_cannot_be_hidden_by_restoring_working_bytes(self):
        (self.repo / "README.md").write_text("staged other task\n")
        fixtures.run(["git", "add", "README.md"], self.repo)
        (self.repo / "README.md").write_text("baseline\n")
        self.assertFalse(self.allowed())

    def test_assume_unchanged_does_not_hide_other_task_content(self):
        fixtures.run(["git", "update-index", "--assume-unchanged", "README.md"], self.repo)
        (self.repo / "README.md").write_text("hidden other task\n")
        self.assertFalse(self.allowed())

    def test_symlinks_and_parent_escape_are_not_consumers(self):
        (self.repo / "link.md").symlink_to(self.repo / "README.md")
        self.assertFalse(self.allowed("link.md"))
        self.assertFalse(self.allowed("../repo/README.md"))

    def test_quick_prompt_describes_actual_policy(self):
        self.assertIn("本轮不启动独立 Review", fixtures.server.quick_mode_prompt("task"))
        self.assertIn("由控制台在实施完成后另行启动", fixtures.server.quick_mode_prompt("task", continuous=True))

    def test_review_can_restore_a_proven_task_owned_deletion(self):
        server = fixtures.server
        (self.repo / "README.md").unlink()
        task = {"worktree": {"path": str(self.repo)}, "execution": {
            "taskChangedFiles": ["README.md"], "taskMixedChangedFiles": [],
            "taskChangedFileFingerprints": server.worktree_change_snapshot(self.repo),
            "automaticRecovery": {"policy": continuation.POLICY},
            "review": {"verdict": "needs_fix", "findings": [{"file": "README.md", "line": 1,
                "title": "Restore required content", "detail": "The approved task still requires this document."}]}}}
        self.assertEqual(server.review_repair_scope_problem(task), "")
        task["execution"]["taskChangedFiles"] = []
        task["execution"]["taskChangedFileFingerprints"] = {}
        self.assertIn("归属", server.review_repair_scope_problem(task))

    def test_service_restart_schedules_started_continuous_implementation(self):
        server = fixtures.server
        task_id = fixtures.ControllerTests.seed_execution_task(self)
        with server.mutate_task(task_id) as task:
            server.arm_automatic_recovery(task["execution"], continuous=True)
            task["execution"].update(status="running", phase="implementation")
            task.update(activeJob="execution", jobState="running")
        server.TASKS.clear()
        with mock.patch.object(server, "launch_job") as launch:
            server.load_tasks()
        launch.assert_not_called()
        state = server.get_task_copy(task_id)["execution"]["automaticRecovery"]
        self.assertEqual(state["status"], "continuation_scheduled")
        self.assertEqual(state["resumeKind"], "implementation")
        self.assertIsNotNone(state["nextRetryAt"])

    def test_restart_does_not_resume_explicit_pause_or_legacy(self):
        server = fixtures.server
        task_id = fixtures.ControllerTests.seed_execution_task(self)
        for continuous, paused in ((False, False), (True, True)):
            task = server.get_task_copy(task_id)
            server.arm_automatic_recovery(task["execution"], continuous=continuous)
            task["execution"].update(status="interrupted", phase="implementation")
            if paused:
                task["execution"]["automaticRecovery"].update(enabled=False, status="paused")
            original = copy.deepcopy(task)
            self.assertFalse(continuation.restore(server.DEVICE_CONTROLLER, task))
            self.assertEqual(task, original)


if __name__ == "__main__":
    unittest.main()
