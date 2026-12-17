"""Exercise real Git, approval, continuation and adoption with only the model replaced."""
import copy
import json
import unittest
from unittest import mock

import implementation_checkpoint as checkpoint
import test_review_recovery as fixtures

server = fixtures.server


class ImplementationCheckpointTests(unittest.TestCase):
    for _key in ("setUp", "tearDown", "seed_waiting_review", "seed_case", "seed_log_baseline",
                 "seed_execution_task", "quick_result", "write", "log_text", "implementation_result",
                 "concrete_review", "old_log", "own_log", "code_path", "scanner_path", "services", "drain"):
        locals()[_key] = vars(fixtures.ReviewRecoveryTests)[_key]

    def waiting(self, count):
        identity, report = self.seed_waiting_review()
        e = server.TASKS[identity]["execution"]
        finding = self.concrete_review()["findings"][0]
        e["review"]["findings"] = [{**finding, "title": f"Independent issue {n}"} for n in range(count)]
        server.arm_automatic_recovery(e, continuous=True)
        e["automaticRecovery"]["repairKind"] = "review"
        return identity, e, report

    def issue_timeout(self, identity, *, quick=False, changes=True, owned=True):
        def timeout(*_a, **_kw):
            if changes:
                server.write_run_start(identity, "real-attempt", self.repo)
                self.write(self.code_path, "class Feature { public int Saved => 1; }\n")
                if owned:
                    server.write_run_event(identity, "real-attempt", {"type": "item.completed", "item": {
                        "id": "saved", "type": "file_change", "changes": [{"path": self.code_path}]}}, self.repo)
            raise server.ExecutionServiceError("Execution time limit", code="timeout")

        worker = server.quick_execution_job if quick else server.execution_job
        method = "run_app_server_structured" if quick else "run_implementation"
        expected = server.PartialWorkflowError if quick and changes else server.ExecutionServiceError
        with mock.patch.object(server, method, side_effect=timeout), self.assertRaises(expected) as error:
            worker(identity, "")
        with server.mutate_task(identity) as live:
            self.assertTrue(server.execution_continuation.recover_interrupted_implementation(
                server.DEVICE_CONTROLLER, live, error.exception))
            return live["execution"]["automaticRecovery"]["generation"]

    def resume(self, identity, generation):
        server.execution_continuation.resume(server.DEVICE_CONTROLLER, identity, generation)

    @staticmethod
    def plan(prompt):
        encoded = prompt.split("<implementation-batch>\n")[1].split("\n</implementation-batch>")[0]
        return json.loads(encoded.splitlines()[-1])

    def test_large_repair_splits_once_saves_across_reload_then_reviews_all_issues(self):
        identity, e, report = self.waiting(8)
        original = copy.deepcopy(e["review"])
        generation = e["automaticRecovery"]["generation"]
        def first(*_args, **_kwargs):
            self.write(self.code_path, "class Feature { public int First => 1; }\n")
            # The agent claiming completion for one batch must not publish it.
            return copy.deepcopy(report), "writer"
        with mock.patch.object(server, "run_implementation", side_effect=first) as writer, \
                mock.patch.object(server, "run_review") as review:
            server.execution_job(identity, "")
            plan = self.plan(writer.call_args.args[1])
            self.assertEqual(len(plan["first"]), 4)
            self.assertEqual(len(plan["remaining"]), 4)
            review.assert_not_called()
        self.assertEqual(e["result"]["outcome"], "partial")
        self.assertEqual(e["automaticRecovery"]["status"], "continuation_scheduled")
        self.assertEqual(e["review"], original)
        self.assertIn(self.code_path, e["implementationCheckpoint"]["files"])
        server.TASKS.clear()
        server.load_tasks()
        with mock.patch.object(server, "run_implementation", return_value=(report, "writer")) as writer, \
                mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}) as review:
            self.resume(identity, generation)
            writer.assert_called_once()
            finish = self.plan(writer.call_args.args[1])
            self.assertEqual(finish["first"], [])
            self.assertEqual(finish["remaining"], plan["remaining"])
            self.assertEqual(review.call_args.args[1], original)
            self.assertIn(self.code_path, review.call_args.kwargs["changed_files"])
        final = server.get_task_copy(identity)
        self.assertEqual(final["stage"], "verify")
        self.assertFalse(final["verification"]["approved"])
        self.assertNotIn("implementationCheckpoint", final["execution"])

    def test_timeout_on_smaller_repair_reduces_next_scope(self):
        identity, e, report = self.waiting(3)
        generation = self.issue_timeout(identity, changes=False)
        with mock.patch.object(server, "run_implementation", return_value=({**report, "outcome": "partial"}, None)) as writer, \
                mock.patch.object(server, "run_review") as review:
            self.resume(identity, generation)
            plan = self.plan(writer.call_args.args[1])
            self.assertEqual(len(plan["first"]), 2)
            self.assertEqual(len(plan["remaining"]), 1)
            review.assert_not_called()
        self.assertEqual(e["automaticRecovery"]["resumeKind"], "review_repair")

    def test_unattributed_quick_write_cannot_be_resumed_as_task_owned(self):
        identity = self.seed_case(mode="fast")
        e = server.TASKS[identity]["execution"]
        server.arm_automatic_recovery(e, continuous=True)
        generation = self.issue_timeout(identity, quick=True, owned=False)
        with mock.patch.object(server, "run_app_server_structured") as writer:
            self.resume(identity, generation)
            writer.assert_not_called()
        self.assertEqual(e["automaticRecovery"]["stopReason"], "implementation_checkpoint_changed")
        self.assertIn(self.code_path, e["taskMixedChangedFiles"])

    def test_quick_timeout_data_survives_until_closeout_and_independent_review(self):
        identity = self.seed_case(mode="fast")
        e = server.TASKS[identity]["execution"]
        server.arm_automatic_recovery(e, continuous=True)
        generation = self.issue_timeout(identity, quick=True)
        report = self.implementation_result(finding="", outcome="completed")
        with mock.patch.object(server, "run_app_server_structured", return_value=(report, "writer")) as writer, \
                mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}) as review:
            self.resume(identity, generation)
            self.assertIn(self.code_path, self.plan(writer.call_args.args[2])["saved_files"])
            review.assert_called_once()
        self.assertEqual(server.get_task_copy(identity)["stage"], "verify")

    def test_plan_drift_after_timeout_stops_before_next_write(self):
        identity, e, _ = self.waiting(1)
        generation = self.issue_timeout(identity)
        self.write("plan.md", "# Updated outside the interrupted implementation\n")
        with mock.patch.object(server, "run_implementation") as writer, mock.patch.object(server, "run_review") as review:
            self.resume(identity, generation)
            writer.assert_not_called()
            review.assert_not_called()
        self.assertEqual(e["automaticRecovery"]["stopReason"], "implementation_checkpoint_changed")
        self.assertEqual(e["review"]["verdict"], "needs_fix")

    def test_manual_and_independent_checks_are_never_batch_targets(self):
        identity, e, _ = self.waiting(1)
        e["review"] = None
        checks = [{"check_id": executor, "phase": "implementation", "executor": executor, "scope": "feature", "required": True}
                  for executor in ("local_check", "independent_review", "manual")]
        with mock.patch.object(checkpoint.execution_checkpoint.task_rules, "view", return_value={"checks": checks}):
            self.assertEqual(checkpoint.inventory(server.TASKS[identity]), [{"check_id": "local_check", "scope": "feature"}])

    def test_blocked_first_slice_keeps_original_failure_out_of_closeout(self):
        identity, e, report = self.waiting(8)
        report = {**report, "outcome": "blocked", "blockers": ["waiting for actual fixture"]}
        with mock.patch.object(server, "run_implementation", return_value=(report, None)), \
                mock.patch.object(server, "run_review") as review:
            server.execution_job(identity, "")
            review.assert_not_called()
        self.assertEqual(e["result"]["outcome"], "blocked")
        self.assertNotIn("implementationCheckpoint", e)
        self.assertNotEqual(e["automaticRecovery"]["status"], "continuation_scheduled")

    def test_scheduler_rejection_cannot_publish_partial_even_with_passing_report(self):
        identity, e, report = self.waiting(8)
        with mock.patch.object(server, "run_implementation", return_value=(report, None)), \
                mock.patch.object(server.execution_continuation, "schedule", return_value=False), \
                mock.patch.object(server, "run_review") as review:
            server.execution_job(identity, "")
            review.assert_not_called()
        self.assertEqual(e["result"]["outcome"], "partial")
        self.assertEqual(e["automaticRecovery"]["status"], "paused")
        self.assertEqual(e["review"]["verdict"], "needs_fix")
        self.assertEqual(server.get_task_copy(identity)["stage"], "execute")

    def test_checkpoint_is_not_reused_after_explicit_fresh_generation(self):
        identity = self.seed_case(mode="fast")
        task = server.TASKS[identity]
        e = task["execution"]
        server.arm_automatic_recovery(e, continuous=True)
        generation = self.issue_timeout(identity, quick=True)
        snapshot = server.worktree_change_snapshot(self.repo)
        self.assertIn(self.code_path, server.quick_resume_files(task, snapshot))
        server.arm_automatic_recovery(e, "new instructions", continuous=True)
        self.assertNotEqual(e["automaticRecovery"]["generation"], generation)
        self.assertEqual(server.quick_resume_files(task, snapshot), [])
        self.assertFalse(checkpoint.current(task))
        with mock.patch.object(server, "run_app_server_structured") as writer:
            self.resume(identity, generation)
            writer.assert_not_called()

    def test_quick_first_slice_deferred_real_issues_are_still_present(self):
        identity = self.seed_case(mode="fast")
        e = server.TASKS[identity]["execution"]
        server.arm_automatic_recovery(e, continuous=True)
        issues = [{"id": f"item-{i}", "status": "actionable", "finding": f"problem-{i}",
                   "next_action": "fix", "evidence": ["fixture"]} for i in range(8)]
        e["result"] = {**self.implementation_result(finding="", outcome="partial"), "issues": issues}
        prior_failure = {"status": "failed", "check_id": "old-check", "check": "Failed before the split",
                         "scope": "deferred", "result": "still open"}
        e["result"]["verification"].append(prior_failure)
        report = {**self.implementation_result(finding="", outcome="partial"),
                  "issues": [{**issue, "status": "resolved"} for issue in issues[:4]]}
        with mock.patch.object(server, "run_app_server_structured", return_value=(report, "first")) as writer, \
                mock.patch.object(server, "run_review") as review:
            server.quick_execution_job(identity, "")
            self.assertEqual(len(self.plan(writer.call_args.args[2])["first"]), 4)
            review.assert_not_called()
        self.assertEqual(e["automaticRecovery"]["status"], "continuation_scheduled")
        self.assertEqual({row["id"] for row in e["result"]["issues"] if row["status"] == "actionable"},
                         {"item-4", "item-5", "item-6", "item-7"})
        self.assertIn(prior_failure, e["result"]["verification"])

    def test_late_quick_closeout_cannot_overwrite_concurrent_failed_check(self):
        identity = self.seed_case(mode="fast")
        e = server.TASKS[identity]["execution"]
        server.arm_automatic_recovery(e, continuous=True)
        generation = self.issue_timeout(identity, quick=True)
        failure = {"status": "failed", "check_id": "late", "check": "Independent failure",
                   "scope": "current source", "result": "not fixed"}

        def stale(*_args, **_kwargs):
            with server.mutate_task(identity) as live:
                live["execution"]["result"].setdefault("verification", []).append(failure)
            return self.implementation_result(finding="", outcome="completed"), "writer"

        with mock.patch.object(server, "run_app_server_structured", side_effect=stale), \
                mock.patch.object(server, "run_review") as review, self.assertRaisesRegex(server.WorkflowError, "保留新证据"):
            self.resume(identity, generation)
        review.assert_not_called()
        self.assertIn(failure, server.get_task_copy(identity)["execution"]["result"]["verification"])

    def cap(self, identity, calls):
        server.set_task_token_budget(identity, {"executionBudget": {
            "calls": calls, "activeMinutes": 0, "additionalWrites": 0}})

    def test_first_slice_cannot_be_accepted_as_a_completed_acceptance_repair(self):
        identity, e, _ = self.waiting(8)
        server.TASKS[identity]["acceptanceMode"] = "manual"
        e.update(status="partial", mode="acceptance_fix", result={"manual_cases": ["first slice"]},
                 implementationCheckpoint={"status": "slice_saved",
                                           "generation": e["automaticRecovery"]["generation"]})
        with self.assertRaisesRegex(server.WorkflowError, "分段实施"):
            server.accept_partial_acceptance_fix(identity)
        self.assertFalse(server.TASKS[identity]["verification"]["approved"])

    def test_two_budget_stops_finish_one_repair_and_one_independent_review(self):
        identity, e, report = self.waiting(8)
        original = copy.deepcopy(e["review"])
        plans = []

        def write(*args, **_kwargs):
            plans.append(self.plan(args[1]))
            run = server.knowledge_run_start(identity, "execution", args[1], "cli", self.repo)
            server.knowledge_run_status(identity, run, "completed")
            self.write(self.code_path, f"class Feature {{ public int Step => {len(plans)}; }}\n")
            return copy.deepcopy(report), None

        with self.services(implementation=write, classification=AssertionError("Unexpected recheck")) as calls:
            self.cap(identity, 1)
            server.poll_automatic_execution_recovery()
            self.drain(calls)
            self.assertEqual(len(plans[0]["first"]), 4)
            old = e["automaticRecovery"]["generation"]
            for limit in (2, 3):
                self.assertEqual(e["automaticRecovery"]["stopReason"], "execution_budget")
                self.cap(identity, limit)
                view = server.get_task_copy(identity)
                if limit == 2:
                    self.assertTrue(view["tokenUsageView"]["executionBudget"]["resumeCheckpoint"])
                    self.assertFalse(view["execution"].get("recoveryChoices"))
                server.poll_automatic_execution_recovery()
                self.drain(calls)
                self.assertEqual(len(plans), limit - 1)
                calls["review"].assert_not_called()
                server.start_ordinary_execution(identity, {"mode": "standard"})
                self.drain(calls)
            self.assertNotEqual(e["automaticRecovery"]["generation"], old)
            self.assertEqual([len(plan["first"]) for plan in plans], [4, 0])
            self.assertEqual(plans[1]["remaining"], plans[0]["remaining"])
            calls["review"].assert_called_once()
            self.assertEqual(calls["review"].call_args.args[1], original)
            self.assertEqual(e["status"], "complete")
            self.assertFalse(server.TASKS[identity]["verification"]["approved"])

    def test_budget_continue_on_quick_timeout_rechecks_source_and_explicit_new_input(self):
        identity = self.seed_case(mode="fast")
        e = server.TASKS[identity]["execution"]
        server.arm_automatic_recovery(e, continuous=True)
        old = self.issue_timeout(identity, quick=True)
        server.knowledge_run_start(identity, "execution", "writer", "app-server", self.repo)
        self.cap(identity, 1)
        self.cap(identity, 3)
        self.assertEqual(e["automaticRecovery"]["stopReason"], "execution_budget")
        with mock.patch.object(server, "launch_job") as launch:
            self.write("plan.md", "# Edited plan\n")
            with self.assertRaisesRegex(server.WorkflowError, "原断点"):
                server.start_ordinary_execution(identity, {"mode": "fast"})
            launch.assert_not_called()
            self.assertEqual(server.TASKS[identity]["execution"]["automaticRecovery"]["generation"], old)
            server.start_ordinary_execution(identity, {"mode": "fast", "feedback": "Use the updated plan"})
            launch.assert_called_once()
            self.assertFalse(checkpoint.current(server.TASKS[identity]))
