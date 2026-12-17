"""Cumulative costs apply to every task run independently of recovery batches."""
import copy
import threading
import unittest
from unittest import mock

import task_usage
import test_knowledge_usage_integration as knowledge
import test_codex_execution_recovery as recovery
import test_recovery_end_to_end as journey
import test_review_recovery as review_fixture


server = knowledge.server


def limits(calls=0, minutes=0, writes=0):
    return {"calls": calls, "activeMinutes": minutes, "additionalWrites": writes}


class ExecutionBudgetTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            {"id": "1", "stage": "discussion", "timing": {"wallMs": 999999}},
            {"id": "2", "stage": "execution", "status": "failed", "transportCode": "timeout",
             "timing": {"netSegments": {"active_call_ms": 50000, "queue_wait_ms": 400000}}},
            {"id": "3", "stage": "blocker-recheck", "status": "cancelled",
             "timing": {"netSegments": {"active_call_ms": 9999}}},
            {"id": "4", "stage": "review"},
            {"id": "5", "stage": "acceptance-fix", "error": "30 分钟绝对上限", "status": "failed"},
        ]
        self.task = {"knowledgeUsage": {"runs": self.rows}}

    def test_old_receipts_remain_unchanged_and_untimed_attempts_still_count(self):
        self.rows.extend([dict(self.rows[1]), {}, None])
        before = copy.deepcopy(self.task)
        stats = task_usage.view(self.task)["executionBudget"]
        self.assertEqual(self.task, before)
        self.assertEqual(stats["limits"], limits(32, 360, 8))
        self.assertEqual(stats["calls"], 5)
        self.assertEqual(stats["missingTiming"], 3)
        self.assertEqual(stats["activeMs"], 59999)
        self.assertEqual(stats["additionalWrites"], 1)
        self.assertEqual(stats["timeouts"], 2)
        self.assertEqual(stats["failedOrStopped"], 3)
        self.assertEqual(stats["rechecks"], 1)
        self.assertFalse(task_usage.blocked(self.task))

    def test_each_threshold_is_inclusive_and_zero_only_disables_that_dimension(self):
        for caps in (limits(5), limits(writes=1)):
            task_usage.set_execution_limits(self.task, caps)
            self.assertRaisesRegex(task_usage.BudgetExceeded, "任务上限", task_usage.require_budget, self.task)
        task_usage.set_execution_limits(self.task, limits(minutes=1))
        task_usage.require_budget(self.task)
        self.rows.append({"id": "6", "timing": {"netSegments": {"active_call_ms": 1}}})
        self.assertTrue(task_usage.blocked(self.task))
        self.assertIn("2 次超时", task_usage.execution_budget(self.task)["reason"])
        task_usage.set_execution_limits(self.task, limits())
        self.assertFalse(task_usage.blocked(self.task))

    def test_pacing_hint_never_replaces_independent_review(self):
        task_usage.set_execution_limits(self.task, limits(calls=7))
        self.assertFalse(task_usage.pacing_instruction(self.task, "execution"))
        self.rows.append({"id": "6", "stage": "plan"})
        self.assertIn("独立审查", task_usage.pacing_instruction(self.task, "execution"))
        self.assertFalse(task_usage.pacing_instruction(self.task, "review"))
        task_usage.set_budget(self.task, 5)
        self.rows[-1]["reportedTokens"] = {"input_tokens": 5}
        task_usage.set_execution_limits(self.task, limits())
        self.assertRaisesRegex(task_usage.BudgetExceeded, "tokens", task_usage.require_budget, self.task)

    def test_invalid_input_is_atomic(self):
        for invalid in (None, [], {}, limits(True), limits(-1), limits(minutes=2.2), limits(writes="1"),
                        limits(2**53), {**limits(), "continue": True}):
            with self.assertRaises(ValueError):
                task_usage.set_execution_limits(self.task, invalid)
            self.assertNotIn("executionBudget", self.task)


class BudgetIntegrationTests(unittest.TestCase):
    setUp = knowledge.KnowledgeUsageIntegrationTests.setUp
    tearDown = knowledge.KnowledgeUsageIntegrationTests.tearDown
    seed_execution_task = knowledge.KnowledgeUsageIntegrationTests.seed_execution_task
    run_cli = knowledge.KnowledgeUsageIntegrationTests.run_cli
    run_app = knowledge.KnowledgeUsageIntegrationTests.run_app
    quick_result = knowledge.KnowledgeUsageIntegrationTests.quick_result

    def test_cli_and_app_share_limit_even_without_receipts_and_no_force_bypass(self):
        task_id = self.seed_execution_task()
        server.set_task_token_budget(task_id, {"executionBudget": limits(1)})
        payload = recovery.CodexExecutionRecoveryTests.payload(self)
        self.run_app(task_id, "use existing work", payload)
        with self.assertRaisesRegex(server.WorkflowError, "任务上限"):
            self.run_cli(task_id, "never launched", payload)
        self.assertIsNone(self.last_cli_command)
        with mock.patch.object(server, "AppServerClient") as client:
            with self.assertRaisesRegex(server.WorkflowError, "任务上限"):
                self.run_app(task_id, "never launched", payload)
            client.assert_not_called()
        with self.assertRaisesRegex(server.WorkflowError, "任务上限"):
            server.prepare_execution_request(task_id, False, force_recheck=True)
        task = server.get_task_state_copy(task_id)
        self.assertEqual(len(task["knowledgeUsage"]["runs"]), 1)
        self.assertEqual(task["execution"]["automaticRecovery"]["stopReason"], "execution_budget")
        self.assertNotIn("tokenUsageView", task)
        self.assertFalse(task["verification"]["approved"])

    def test_supplement_is_charged_for_observed_review_before_final_receipt(self):
        task_id = self.seed_execution_task()
        server.set_task_token_budget(task_id, {"executionBudget": limits(minutes=1)})
        with mock.patch.object(server.knowledge_usage, "_now", return_value="2026-12-14T00:00:00+00:00"):
            run_id = server.knowledge_run_start(task_id, "review", "only review", "cli", ".")
            server.knowledge_run_status(task_id, run_id, "started")
        with mock.patch.object(server.knowledge_usage, "_now", return_value="2026-12-14T00:01:30+00:00"):
            server.knowledge_run_call_finished(task_id, run_id)
        with self.assertRaisesRegex(server.WorkflowError, "活跃时长"):
            server.knowledge_run_start(task_id, "readOnlyReportRepair", "fill gaps", "cli", ".")
        server.knowledge_run_status(task_id, run_id, "completed", at="2026-12-14T00:02:00+00:00")
        usage = task_usage.execution_budget(server.TASKS[task_id])
        self.assertEqual((usage["calls"], usage["activeMs"]), (1, 90000))

    def test_readmit_is_atomic_under_concurrent_calls(self):
        task_id = self.seed_execution_task()
        server.set_task_token_budget(task_id, {"executionBudget": limits(1)})
        gate, results = threading.Barrier(2), []
        def start():
            gate.wait(timeout=10)
            try:
                results.append(server.knowledge_run_start(task_id, "review", "review prompt", "cli", self.repo))
            except server.WorkflowError:
                results.append(None)
        workers = [threading.Thread(target=start) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=15)
        self.assertEqual(results.count(None), 1)
        self.assertEqual(len(server.TASKS[task_id]["knowledgeUsage"]["runs"]), 1)

    def test_due_retries_survive_restart_as_budget_wait_and_never_restart_on_save(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task["execution"].update(status="needs_attention", phase="implementation")
        server.arm_automatic_recovery(task["execution"], continuous=True)
        state = task["execution"]["automaticRecovery"]
        state.update(status="continuation_scheduled", nextRetryAt=1)
        task["knowledgeUsage"] = {"runs": [{"id": "one", "stage": "review"}]}
        server.set_task_token_budget(task_id, {"executionBudget": limits(1)})
        self.assertEqual(state["stopReason"], "execution_budget")
        self.assertEqual(server.delivery_status.for_task(task, observe=False)["category"], "mine")
        self.assertIsNone(state["nextRetryAt"])
        server.TASKS.clear()
        server.load_tasks()
        with mock.patch.object(server, "launch_job") as launch:
            server.poll_automatic_execution_recovery()
            self.assertEqual(server.workflow_decision.decide(server.TASKS[task_id])["action"], "stop")
            fresh = server.set_task_token_budget(task_id, {"executionBudget": limits(5)})
            self.assertEqual(fresh["tokenUsageView"]["executionBudget"]["calls"], 1)
            server.poll_automatic_execution_recovery()
            server.poll_automatic_execution_recovery()
            launch.assert_not_called()
        self.assertEqual(server.TASKS[task_id]["execution"]["automaticRecovery"]["status"], "waiting_for_change")

    def test_legacy_topup_before_first_poll_does_not_release_a_due_job(self):
        for token_limit in (False, True):
            with self.subTest(token=token_limit):
                identity = self.seed_execution_task()
                with server.mutate_task(identity) as task:
                    e = task["execution"]
                    e.update(status="needs_attention", phase="implementation")
                    server.arm_automatic_recovery(e, continuous=True)
                    e["automaticRecovery"].update(status="continuation_scheduled", nextRetryAt=1)
                    task["knowledgeUsage"] = {"runs": [
                        {"id": str(i), "stage": "review", "reportedTokens": {"input_tokens": 1}}
                        for i in range(5 if token_limit else 54)]}
                    if token_limit:
                        task_usage.set_budget(task, 5)
                server.TASKS.clear()
                with mock.patch.object(server, "launch_job") as launch:
                    server.load_tasks()
                    before = copy.deepcopy(server.TASKS[identity])
                    self.assertTrue(task_usage.blocked(before))
                    with self.assertRaises(server.WorkflowError):
                        server.set_task_token_budget(identity, {"executionBudget": limits(-1)})
                    self.assertEqual(server.TASKS[identity], before)
                    payload = {"budgetTokens": 100} if token_limit else {"executionBudget": limits(60)}
                    server.set_task_token_budget(identity, payload)
                    server.poll_automatic_execution_recovery()
                    state = server.TASKS[identity]["execution"]["automaticRecovery"]
                    self.assertEqual(state["status"], "waiting_for_change")
                    self.assertTrue(state["budgetReady"])
                    self.assertIsNone(state["nextRetryAt"])
                    launch.assert_not_called()

    def test_no_mutation_of_unrelated_gate_or_approval_and_no_nested_grant(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task["knowledgeUsage"] = {"runs": [{"id":"one","stage":"review"}]}
        for wait in ({"status": "paused"}, {"status": "retry_exhausted", "transportRetries": 3},
                     {"status": "waiting_for_change", "stopReason": "no_progress"}):
            state = {"enabled": True, "reason": "preserve", **wait}
            task["execution"]["automaticRecovery"] = copy.deepcopy(state)
            server.set_task_token_budget(task_id, {"executionBudget":limits(1)})
            with self.assertRaises(server.WorkflowError):
                server.require_task_token_budget(task_id)
            self.assertEqual(task["execution"]["automaticRecovery"], state)
        with self.assertRaises(server.WorkflowError):
            server.set_task_token_budget(task_id, {"executionBudget": limits(2), "budgetTokens": 0})
        task["archivedAt"] = server.now_iso()
        with self.assertRaises(server.WorkflowError):
            server.set_task_token_budget(task_id, {"executionBudget": limits(10)})
        self.assertEqual(task["executionBudget"], limits(1))

    def test_restart_after_topup_does_not_restart_an_interrupted_writer_or_review(self):
        for phase in ("implementation", "review"):
            task_id = self.seed_execution_task()
            task = server.TASKS[task_id]
            e = task["execution"]
            e.update(status="interrupted", phase=phase, result=self.quick_result(),
                     review={"verdict": "needs_fix", "findings": []})
            server.arm_automatic_recovery(e, continuous=True)
            e["automaticRecovery"].update(status="continuation_scheduled", nextRetryAt=1)
            task["knowledgeUsage"] = {"runs":[{"id":"one","stage":"execution"}]}
            server.set_task_token_budget(task_id, {"executionBudget": limits(1)})
            server.set_task_token_budget(task_id, {"executionBudget": limits(3)})
            server.TASKS.clear()
            with mock.patch.object(server, "launch_job") as launch:
                server.load_tasks()
                live = server.TASKS[task_id]
                auto = live["execution"]["automaticRecovery"]
                self.assertEqual(auto["status"], "waiting_for_change")
                self.assertEqual(auto["stopReason"], "execution_budget")
                self.assertEqual(live["execution"]["review"], e["review"])
                self.assertFalse(server.automatic_recovery_authorized(live))
                server.poll_automatic_execution_recovery()
                launch.assert_not_called()


class BudgetJourneyTests(unittest.TestCase):
    for name in ("setUp", "tearDown", "seed_execution_task", "quick_result", "write",
                 "seed_log_baseline", "seed_case", "implementation_result", "services", "drain",
                 "start", "assert_pending_acceptance", "old_log", "own_log", "code_path", "scanner_path"):
        locals()[name] = getattr(journey.RecoveryEndToEndTests, name)
    log_text = staticmethod(journey.RecoveryEndToEndTests.log_text)
    concrete_review = review_fixture.ReviewRecoveryTests.concrete_review
    seed_waiting_review = review_fixture.ReviewRecoveryTests.seed_waiting_review

    def test_fast_request_after_two_topups_keeps_original_findings_at_both_handoffs(self):
        task_id, result = self.seed_waiting_review()
        task = server.TASKS[task_id]
        original = copy.deepcopy(task["execution"]["review"])
        server.arm_automatic_recovery(task["execution"], continuous=True)
        task["knowledgeUsage"] = {"runs": [{"id": "previous", "stage": "review"}]}
        server.set_task_token_budget(task_id, {"executionBudget": limits(1)})

        def write(*args, **kw):
            key = server.knowledge_run_start(task_id, "execution", args[1], "cli", self.repo)
            server.knowledge_run_status(task_id, key, "completed")
            self.write(self.code_path, "class Feature { public bool Fixed => true; }\n")
            return copy.deepcopy(result), None

        with self.services(implementation=write, classification=AssertionError("unexpected recheck")) as calls:
            for n in (2, 3):
                server.set_task_token_budget(task_id, {"executionBudget": limits(n)})
                server.start_ordinary_execution(task_id, {"mode": "fast"})
                self.drain(calls)
                if n == 2:
                    self.assertEqual(task["execution"].get("reviewStatus"), "budget_wait")
                    self.assertFalse(server.get_task_copy(task_id)["execution"].get("recoveryChoices"))
                    calls["review"].assert_not_called()
            calls["fast"].assert_not_called()
            calls["standard"].assert_called_once()
            calls["review"].assert_called_once()
            self.assertEqual(calls["review"].call_args.args[1], original)
            self.assert_pending_acceptance(task, result["manual_cases"])

    def test_last_allowed_implementation_kept_topup_resumes_only_review(self):
        task_id = self.seed_case()
        server.set_task_token_budget(task_id, {"executionBudget": limits(1)})
        result = self.implementation_result(finding="", outcome="completed")

        def implement(*args, **kwargs):
            run = server.knowledge_run_start(task_id, "execution", "implement", "cli", self.repo)
            server.knowledge_run_status(task_id, run, "completed")
            return copy.deepcopy(result), None

        with self.services(implementation=implement, classification=AssertionError("unexpected model")) as calls:
            stopped = self.start(task_id, calls)
            self.assertEqual(stopped["execution"]["automaticRecovery"]["stopReason"], "execution_budget")
            self.assertEqual(stopped["execution"]["reviewStatus"], "budget_wait")
            self.assertEqual(stopped["execution"]["result"]["manual_cases"], result["manual_cases"])
            calls["review"].assert_not_called()
            self.assertFalse(stopped["verification"]["approved"])
            server.set_task_token_budget(task_id, {"executionBudget": limits(3)})
            server.poll_automatic_execution_recovery()
            calls["review"].assert_not_called()
            server.start_ordinary_execution(task_id, {"mode": "fast"})
            self.drain(calls)
            self.assertEqual(calls["standard"].call_count, 1)
            calls["fast"].assert_not_called()
            calls["review"].assert_called_once()
            self.assert_pending_acceptance(server.get_task_copy(task_id), result["manual_cases"])
