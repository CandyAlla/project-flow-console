"""No-change suppression through controller entry points, with real saved task gates."""
import copy
import unittest
from unittest import mock

import test_automatic_recovery as fixtures
import director_execution


server = fixtures.server


class RecoveryOptimizationFlowTests(unittest.TestCase):
    setUp = fixtures.AutomaticRecoveryTests.setUp
    tearDown = fixtures.AutomaticRecoveryTests.tearDown
    seed_execution_task = fixtures.AutomaticRecoveryTests.seed_execution_task
    quick_result = fixtures.AutomaticRecoveryTests.quick_result
    seed_blocked = fixtures.AutomaticRecoveryTests.seed_blocked
    reply = staticmethod(fixtures.AutomaticRecoveryTests.reply)
    wait_on_open = fixtures.AutomaticRecoveryTests.wait_on_open
    assert_unapproved = fixtures.AutomaticRecoveryTests.assert_unapproved

    def seed_external_wait(self):
        task_id = self.seed_blocked()
        self.wait_on_open(task_id)
        with server.mutate_task(task_id) as task:
            server.arm_automatic_recovery(task["execution"], continuous=True)
            context = server.execution_recheck_context(task, server.git_status(self.repo))
            self.assertTrue(server.hold_external_recovery(task, context))
        return task_id

    def test_rearm_keeps_spent_no_progress_and_transport_budget(self):
        execution = {}
        server.arm_automatic_recovery(execution, continuous=True)
        original = execution["automaticRecovery"]
        original.update(repairs=9, checks=12, noProgressRepairs=2, noProgressReadOnly=0, transportRetries=3,
                        progressHistory=[{"repair": 9, "closed": []}], externalWaitBasis={"digest": "same"})
        generation = original["generation"]
        server.arm_automatic_recovery(execution, "继续", continuous=True)
        current = execution["automaticRecovery"]
        self.assertNotEqual(current["generation"], generation)
        for key in ("repairs", "checks", "noProgressRepairs", "transportRetries", "progressHistory", "externalWaitBasis"):
            self.assertEqual(current[key], original[key])
        self.assertTrue(server.recovery_progress.stalled(current))
        self.assertEqual(current["maxTransportRetries"], 3)

    def test_generic_continue_is_rejected_before_new_input_or_generation(self):
        task_id = self.seed_external_wait()
        before = server.get_task_state_copy(task_id)
        with self.assertRaisesRegex(server.WorkflowError, "等待外部资料"):
            server.prepare_execution_request(task_id, False, feedback="继续")
        self.assertEqual(server.get_task_state_copy(task_id), before)
        with mock.patch.object(server, "launch_job") as launch, mock.patch.object(server, "run_codex_structured") as model:
            for _ in range(3):
                server.poll_automatic_execution_recovery()
        launch.assert_not_called()
        model.assert_not_called()

    def test_external_wait_ignores_unrelated_code_and_operation_inputs(self):
        task_id = self.seed_external_wait()
        with server.mutate_task(task_id) as task:
            server.blocker_recovery.record_user_input(task, source="execution", note="继续",
                answers={"recovery_choice": "按建议修复并继续"}, created_at="2026-12-11T10:00:00Z")
        (self.repo / "unrelated.txt").write_text("Other work changed.\n")
        with mock.patch.object(server, "launch_job") as launch:
            for _ in range(3):
                server.poll_automatic_execution_recovery()
        launch.assert_not_called()
        task = server.get_task_state_copy(task_id)
        self.assertEqual(task["execution"]["automaticRecovery"]["status"], "waiting_for_change")
        self.assertEqual(task["execution"]["recovery"]["issues"][0]["status"], "open")

    def test_real_new_decision_wakes_after_stable_observation(self):
        task_id = self.seed_external_wait()
        with server.mutate_task(task_id) as task:
            task["execution"]["automaticRecovery"]["repairs"] = 1
            server.blocker_recovery.record_user_input(task, source="execution",
                note="该实验仅限 iOS 首次安装用户，后台查询结果已附在批准材料中。", created_at="2026-12-11T10:00:00Z")
        def queue(*_args, **_kwargs):
            server.TASKS[task_id].update(activeJob="execution", jobState="queued")
        with mock.patch.object(server, "launch_job", side_effect=queue) as launch:
            server.poll_automatic_execution_recovery()
            launch.assert_not_called()
            server.poll_automatic_execution_recovery()
        launch.assert_called_once()
        self.assertEqual(server.TASKS[task_id]["execution"]["automaticRecovery"]["repairs"], 1)
        self.assertFalse(server.TASKS[task_id]["execution"]["forceBlockerRecheck"])

    def test_no_progress_stop_cannot_be_restarted_by_observer_code_changes(self):
        task_id = self.seed_external_wait()
        with server.mutate_task(task_id) as task:
            task["execution"]["automaticRecovery"].update(stopReason="no_progress", noProgressRepairs=2)
        (self.repo / "feature.cs").write_text("class Feature { public bool OtherEdit => true; }\n")
        with mock.patch.object(server, "launch_job") as launch:
            for _ in range(3):
                server.poll_automatic_execution_recovery()
        launch.assert_not_called()
        self.assertEqual(server.TASKS[task_id]["execution"]["automaticRecovery"]["noProgressRepairs"], 2)

    def test_no_progress_wait_survives_server_reload_without_reset_or_dispatch(self):
        task_id = self.seed_external_wait()
        with server.mutate_task(task_id) as task:
            automatic = task["execution"]["automaticRecovery"]
            automatic.update(stopReason="no_progress", noProgressRepairs=2, repairs=7,
                             progressHistory=[{"repair": 7, "closed": []}])
            expected = copy.deepcopy(automatic)
        server.TASKS.clear()
        with mock.patch.object(server, "launch_job") as launch:
            server.load_tasks()
            for _ in range(3):
                server.poll_automatic_execution_recovery()
        launch.assert_not_called()
        current = server.get_task_state_copy(task_id)["execution"]["automaticRecovery"]
        for key in ("generation", "status", "stopReason", "noProgressRepairs", "repairs", "progressHistory"):
            self.assertEqual(current[key], expected[key])

    def test_mixed_local_action_is_not_rejected_by_external_only_shortcut(self):
        task_id = self.seed_external_wait()
        local = {"id": "local", "status": "actionable", "finding": "Callback not wired",
                 "evidence": ["Local source line"], "next_action": "Repair the independent callback"}
        with server.mutate_task(task_id) as task:
            execution = task["execution"]
            for checks in (execution["recovery"]["issues"],
                           execution["blockerRecheck"]["result"]["checks"],
                           execution["blockerRecheck"]["reportedResult"]["checks"]):
                checks.append(copy.deepcopy(local))
        server.prepare_execution_request(task_id, False, feedback="继续")
        task = server.get_task_state_copy(task_id)
        self.assertTrue(task["execution"]["recheckBlockers"])
        self.assertEqual(task["execution"]["automaticRecovery"]["status"], "armed")
        self.assertTrue(any(issue["status"] == "open" for issue in task["execution"]["recovery"]["issues"]))

    def test_explicit_force_reopens_bounded_allowance_and_retains_history(self):
        task_id = self.seed_external_wait()
        with server.mutate_task(task_id) as task:
            task["execution"]["automaticRecovery"].update(stopReason="no_progress", noProgressRepairs=2,
                noProgressReadOnly=1, transportRetries=3, implementationInterruptions=3, repairs=8,
                progressHistory=[{"repair": 8, "closed": []}])
        server.prepare_execution_request(task_id, False, feedback="", recheck_blockers=True, force_recheck=True)
        task = server.get_task_state_copy(task_id)
        automatic = task["execution"]["automaticRecovery"]
        for key in ("noProgressRepairs", "noProgressReadOnly", "transportRetries", "implementationInterruptions"):
            self.assertEqual(automatic[key], 0)
        self.assertEqual(automatic["repairs"], 8)
        self.assertEqual(automatic["progressHistory"], [{"repair": 8, "closed": []}])
        self.assertEqual(automatic["manualRetryHistory"][-1]["noProgressRepairs"], 2)
        self.assertEqual(automatic["manualRetryHistory"][-1]["transportRetries"], 3)
        self.assertTrue(task["execution"]["forceBlockerRecheck"])
        self.assertTrue(any(issue["status"] == "open" for issue in task["execution"]["recovery"]["issues"]))
        self.assert_unapproved(task)

    def test_exhausted_round_requires_explicit_retry_before_mutation(self):
        task_id = self.seed_blocked()
        for stop in ({"status": "waiting_for_change", "stopReason": "no_progress", "noProgressRepairs": 2},
                     {"status": "waiting_for_change", "stopReason": "transport_exhausted"},
                     {"status": "retry_exhausted", "transportRetries": 3}):
            with self.subTest(stop=stop):
                with server.mutate_task(task_id) as task:
                    task["execution"]["automaticRecovery"] = {"enabled": True, "generation": "stopped",
                        "policy": "until_review_v1", **stop}
                before = server.get_task_state_copy(task_id)
                with self.assertRaises(server.WorkflowError):
                    server.prepare_execution_request(task_id, False, feedback="继续")
                self.assertEqual(server.get_task_state_copy(task_id), before)

    def test_director_waits_on_unchanged_external_input_and_exhausted_rounds(self):
        task_id = self.seed_external_wait()
        with mock.patch.object(director_execution, "_acceptance", return_value=None), \
                mock.patch.object(director_execution, "_launch") as launch:
            task = server.get_task_copy(task_id)
            status, _ = director_execution._step(server.DEVICE_CONTROLLER, task, lambda: True)
            self.assertEqual(status, "waiting")
            for reason in ("no_progress", "transport_exhausted", "token_budget", "report_recovery"):
                task["execution"]["automaticRecovery"]["stopReason"] = reason
                status, _ = director_execution._step(server.DEVICE_CONTROLLER, task, lambda: True)
                self.assertEqual(status, "blocked")
        launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
