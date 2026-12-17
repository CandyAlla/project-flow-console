"""Progress is measured across workers, retries and reappearing findings."""
import copy
import unittest
from unittest import mock

import recovery_progress as progress
import test_review_recovery as fixtures


server = fixtures.server


class ConvergenceTests(unittest.TestCase):
    def setUp(self):
        self.state = {"policy": "until_review_v1", "generation": "one"}

    def view(self, blocked="", findings="", inputs="approved"):
        checks = [{"check_id": key, "scope": "scope", "route": "blocking" if key in blocked else "passed",
                   "evidence": ["command receipt"], "freshness": {"status": "current"}} for key in "abcd"]
        review = {"verdict": "needs_fix" if findings else "pass",
                  "findings": [{"file": "path.cs", "title": name} for name in findings]}
        return progress.snapshot({"execution": {"checkResults": {"items": checks}, "review": review}}, inputs)

    def repair(self, before, after):
        self.state["repairs"] = self.state.get("repairs", 0) + 1
        return progress.record(self.state, before, after, review=True, at="now")

    def test_same_gate_closed_twice_is_observed_but_only_earns_once(self):
        both, one = self.view("ab"), self.view("b")
        self.assertTrue(self.repair(both, one))
        self.assertFalse(self.repair(one, both))
        self.assertFalse(self.repair(both, one))
        first, second, third = self.state["progressHistory"]
        self.assertEqual(second["reopened"], first["closed"])
        self.assertEqual(second["introduced"], [])
        self.assertEqual(third["closed"], first["closed"])
        self.assertEqual(third["repeatedClosures"], first["closed"])
        self.assertEqual(third["credited"], [])
        self.assertTrue(progress.stalled(self.state))
        self.assertIn("再次出现", progress.stop_reason(self.state))
        self.assertEqual(progress.repair_limit(self.state), 3)
        self.assertFalse(progress.record(self.state, both, one, review=True, at="duplicate"))
        self.assertEqual(len(self.state["progressHistory"]), 3)

    def test_fresh_names_on_secondary_issue_do_not_buy_more_cycles(self):
        both, b, bc = self.view("ab"), self.view("b"), self.view("bc")
        self.assertTrue(self.repair(both, b))
        self.assertFalse(self.repair(b, bc))
        self.assertEqual(len(self.state["progressHistory"][-1]["introduced"]), 1)
        self.assertFalse(self.repair(bc, b))
        self.assertTrue(progress.stalled(self.state))
        self.assertTrue(self.state["progressHistory"][-1]["returnedToPrevious"])
        self.assertEqual(self.state["progressHistory"][-1]["repeatedClosures"], [])
        self.assertIn("此前已有", progress.stop_reason(self.state))

    def test_review_readonly_and_repair_use_one_task_history(self):
        both, b = self.view(findings="ab"), self.view(findings="b")
        self.assertTrue(progress.record_readonly(self.state, both, b, at="one"))
        self.assertFalse(self.repair(b, both))
        self.state.update(continuationBatches=3, generation="new")
        self.assertFalse(progress.record_readonly(self.state, both, b, at="three"))
        self.assertTrue(progress.stalled(self.state))
        self.assertEqual(self.state["noProgressReadOnly"], 1)
        self.assertEqual(self.state["noProgressRepairs"], 1)
        self.assertEqual(self.state["readOnlyProgressHistory"][-1]["credited"], [])

    def test_real_new_closure_earns_credit_even_with_repeated_gate(self):
        abc, bc, c = self.view("abc"), self.view("bc"), self.view("c")
        self.assertTrue(self.repair(abc, bc))
        self.assertFalse(self.repair(bc, abc))
        self.assertTrue(self.repair(abc, c))
        last = self.state["progressHistory"][-1]
        self.assertEqual(len(last["closed"]), 2)
        self.assertEqual(last["credited"], ['["b", "scope"]'])
        self.assertEqual(last["repeatedClosures"], ['["a", "scope"]'])
        self.assertFalse(progress.stalled(self.state))
        self.assertNotIn("noProgressCause", self.state)

    def test_incomplete_review_cannot_close_a_finding(self):
        previous = self.view(findings="a")
        missing = self.view()
        missing["review_verdict"] = "needs_fix"
        self.assertFalse(self.repair(previous, missing))
        self.assertEqual(self.state["progressHistory"][0]["closed"], [])

    def test_legacy_receipts_remain_unmodified_across_read_only_rearm(self):
        both, b = self.view("ab"), self.view("b")
        receipt = {"repair": 1, "before": both, "after": b, "closed": ['["a", "scope"]']}
        saved = copy.deepcopy(receipt)
        self.state.update(progressHistory=[None, {"repair": 0}, receipt], repairs=1, continuationBatches=2)
        execution = {"automaticRecovery": self.state}
        server.arm_automatic_recovery(execution, continuous=False)
        execution["automaticRecovery"]["readOnlyVerification"] = True
        server.arm_automatic_recovery(execution, continuous=True)
        self.state = execution["automaticRecovery"]
        self.assertFalse(self.repair(both, b))
        self.assertEqual(self.state["progressHistory"][2], saved)
        self.assertEqual(self.state["noProgressRepairs"], 1)
        # A new plan is a different scope. Changing input mid-repair is not evidence.
        new_both, new_b = self.view("ab", inputs="new"), self.view("b", inputs="new")
        self.assertEqual(progress.progress(both, new_b), [])
        self.assertTrue(self.repair(new_both, new_b))
        self.assertEqual(self.state["noProgressRepairs"], 0)

    def test_explicit_policy_upgrade_keeps_previous_repairs_without_legacy_limits(self):
        both, b = self.view("ab"), self.view("b")
        self.state = {"repairs": 1, "maxRepairs": 3}
        self.assertTrue(self.repair(both, b))
        execution = {"automaticRecovery": self.state}
        server.arm_automatic_recovery(execution, continuous=True)
        self.state = execution["automaticRecovery"]
        self.assertIsNone(self.state["maxRepairs"])
        self.assertFalse(self.repair(both, b))
        self.assertEqual([r["repair"] for r in self.state["progressHistory"]], [2, 3])


class ContinuationFlowTests(unittest.TestCase):
    for _name in (
        "setUp", "tearDown", "seed_execution_task", "quick_result", "write",
        "seed_log_baseline", "seed_case", "implementation_result", "concrete_review",
        "seed_waiting_review", "services", "drain", "old_log", "own_log", "code_path", "scanner_path",
        "start", "classification",
    ):
        locals()[_name] = getattr(fixtures.ReviewRecoveryTests, _name)
    log_text = staticmethod(fixtures.ReviewRecoveryTests.log_text)

    def test_reappearing_review_stops_after_three_repairs_even_across_restart_and_batches(self):
        task_id, payload = self.seed_waiting_review()
        one = self.concrete_review()
        both = copy.deepcopy(one)
        both["findings"].append({**one["findings"][0], "title": "Missing secondary callback"})
        with server.mutate_task(task_id) as task:
            task["execution"]["review"] = both
            server.arm_automatic_recovery(task["execution"], continuous=True)
            generation = task["execution"]["automaticRecovery"]["generation"]

        reports = iter([one, both, one])
        with mock.patch.object(server.execution_continuation, "BATCH_STEPS", 1), self.services(
                implementation=(payload, None), classification=AssertionError("Unexpected reclassification"),
                review=lambda *_a, **_k: copy.deepcopy(next(reports))) as services:
            for iteration in range(3):
                if iteration:
                    server.TASKS.clear()
                    server.load_tasks()
                    server.execution_continuation.resume(server.DEVICE_CONTROLLER, task_id, generation)
                server.run_automatic_execution_recovery(task_id)
                state = server.get_task_state_copy(task_id)["execution"]["automaticRecovery"]
                self.assertEqual(state["repairs"], iteration + 1)
                if iteration < 2:
                    self.assertEqual(state["status"], "continuation_scheduled")
            self.assertEqual(state["stopReason"], "no_progress")
            self.assertIn("再次出现", state["reason"])
            self.assertIsNone(state["nextRetryAt"])
            self.assertEqual(state["continuationBatches"], 2)
            self.assertNotIn("pendingRepairProgress", state)
            for _ in range(3):
                server.poll_automatic_execution_recovery()
            self.assertEqual(services["standard"].call_count, 3)
            self.assertEqual(services["review"].call_count, 3)
            self.assertEqual(len(services["threads"]), 0)
            with self.assertRaisesRegex(server.WorkflowError, "再次出现"):
                server.prepare_execution_request(task_id, False, feedback="继续")
        task = server.get_task_copy(task_id)
        self.assertEqual(task["execution"]["review"], one)
        self.assertEqual(task["stage"], "execute")
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])

    def test_interruption_is_measured_once_on_same_repair_resume(self):
        task_id, _ = self.seed_waiting_review()
        before = server.automatic_recovery_progress_snapshot(task_id)
        with server.mutate_task(task_id) as task:
            server.arm_automatic_recovery(task["execution"], continuous=True)
            state = task["execution"]["automaticRecovery"]
            generation = state["generation"]
            state.update(status="continuation_scheduled", repairs=1,
                         pendingRepairProgress={"before": before, "repair": 1})
        finish = server.execution_continuation.finish_resumed_repair
        finish(server.DEVICE_CONTROLLER, task_id, generation)
        self.assertFalse(server.TASKS[task_id]["execution"]["automaticRecovery"]["progressHistory"])
        with server.mutate_task(task_id) as task:
            task["execution"]["automaticRecovery"]["status"] = "armed"
        finish(server.DEVICE_CONTROLLER, task_id, "stale")
        self.assertFalse(server.TASKS[task_id]["execution"]["automaticRecovery"]["progressHistory"])
        finish(server.DEVICE_CONTROLLER, task_id, generation)
        finish(server.DEVICE_CONTROLLER, task_id, generation)
        state = server.get_task_state_copy(task_id)["execution"]["automaticRecovery"]
        self.assertEqual(len(state["progressHistory"]), 1)
        self.assertEqual(state["noProgressRepairs"], 1)
        self.assertNotIn("pendingRepairProgress", state)

    def test_budget_topup_before_review_counts_original_repair_once(self):
        task_id, _ = self.seed_waiting_review()
        before = server.automatic_recovery_progress_snapshot(task_id)
        with server.mutate_task(task_id) as task:
            execution = task["execution"]
            server.arm_automatic_recovery(execution, continuous=True)
            execution.update(reviewStatus="budget_wait", previousReview=execution.pop("review"))
            execution["automaticRecovery"].update(
                repairs=2, noProgressRepairs=1, progressHistory=[{"repair": 1, "closed": []}],
                pendingRepairProgress={"before": before, "repair": 2})
            task["knowledgeUsage"] = {"runs": [{"id": "repair", "stage": "execution"}]}
        limits = {"activeMinutes": 0, "additionalWrites": 0}
        for calls in (1, 4):
            server.set_task_token_budget(task_id, {"executionBudget": {**limits, "calls": calls}})
            self.assertEqual(execution["automaticRecovery"]["stopReason"], "execution_budget")
        with self.services(implementation=AssertionError("Duplicate implementation"),
                           classification=AssertionError("Unexpected recheck"),
                           review=self.concrete_review()) as services:
            server.start_ordinary_execution(task_id, {"mode": "fast"})
            self.drain(services)
            services["standard"].assert_not_called()
            services["fast"].assert_not_called()
            services["review"].assert_called_once()
        task = server.get_task_state_copy(task_id)
        state = task["execution"]["automaticRecovery"]
        self.assertEqual([r["repair"] for r in state["progressHistory"]], [1, 2])
        self.assertEqual(state["stopReason"], "no_progress")
        self.assertNotIn("pendingRepairProgress", state)
        self.assertEqual(task["execution"]["review"], self.concrete_review())
        self.assertFalse(task["verification"]["approved"])

    def test_last_budgeted_recheck_does_not_start_or_charge_a_repair(self):
        task_id = self.seed_case()
        server.set_task_token_budget(task_id, {"executionBudget": {
            "calls": 2, "activeMinutes": 0, "additionalWrites": 0}})

        def charge(stage):
            run_id = server.knowledge_run_start(task_id, stage, "fixture", "cli", self.repo)
            server.knowledge_run_status(task_id, run_id, "completed")

        def implement(*args, **kwargs):
            charge("execution")
            return self.implementation_result(finding="callback: Required callback is missing"), None

        def recheck(*args, **kwargs):
            charge("blockerRecheck")
            return self.classification(task_id, status="actionable", next_action="Fix the required callback")

        with self.services(implementation=implement, classification=recheck) as services:
            task = self.start(task_id, services)
            services["standard"].assert_called_once()
            services["model"].assert_called_once()
            services["review"].assert_not_called()
        state = task["execution"]["automaticRecovery"]
        self.assertEqual(state["stopReason"], "execution_budget")
        self.assertEqual(state["repairs"], 0)
        self.assertNotIn("pendingRepairProgress", state)
        self.assertEqual(task["execution"]["blockerRecheck"]["status"], "complete")
        self.assertFalse(task["verification"]["approved"])


if __name__ == "__main__":
    unittest.main()
