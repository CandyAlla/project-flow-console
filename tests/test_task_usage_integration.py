"""Exercise task accounting at the actual controller/runner boundaries."""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_controller as controller
import test_codex_execution_recovery as recovery
import test_knowledge_usage_integration as knowledge

server = controller.server


class TaskUsageIntegrationTests(unittest.TestCase):
    setUp = knowledge.KnowledgeUsageIntegrationTests.setUp
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task
    quick_result = controller.ControllerTests.quick_result
    run_cli = knowledge.KnowledgeUsageIntegrationTests.run_cli
    run_app = knowledge.KnowledgeUsageIntegrationTests.run_app

    def test_cli_receipt_is_visible_and_budget_blocks_next_process_before_spawn(self):
        task_id = self.seed_execution_task()
        payload = recovery.CodexExecutionRecoveryTests.payload(self)
        self.run_cli(task_id, "本轮只验证已提供范围。", payload)
        first = server.get_task_copy(task_id)
        self.assertEqual(first["tokenUsageView"]["totalTokens"], 28)
        original = copy.deepcopy(first["execution"]["result"])
        server.set_task_token_budget(task_id, {"budgetTokens": 28})
        with self.assertRaisesRegex(server.WorkflowError, "达到预算"):
            self.run_cli(task_id, "下一轮应被预算挡住。", payload)
        self.assertIsNone(self.last_cli_command)
        stopped = server.get_task_copy(task_id)
        self.assertEqual(len(stopped["knowledgeUsage"]["runs"]), 1)
        self.assertEqual(stopped["execution"]["automaticRecovery"]["stopReason"], "token_budget")
        self.assertEqual(stopped["execution"]["result"], original)
        self.assertFalse(stopped["verification"]["approved"])

    def test_budget_update_preserves_results_and_validates_values(self):
        task_id = self.seed_execution_task()
        baseline = copy.deepcopy(server.TASKS[task_id]["verification"])
        for invalid in ({}, {"budgetTokens": True}, {"budgetTokens": -1}, {"budgetTokens": 5, "resume": True}):
            with self.subTest(invalid=invalid), self.assertRaises(server.WorkflowError):
                server.set_task_token_budget(task_id, invalid)
        result = server.set_task_token_budget(task_id, {"budgetTokens": 500})
        self.assertEqual(result["tokenUsageView"]["budgetTokens"], 500)
        self.assertEqual(result["verification"], baseline)
        server.TASKS[task_id]["archivedAt"] = "now"
        with self.assertRaises(server.WorkflowError):
            server.set_task_token_budget(task_id, {"budgetTokens": None})

    def test_cli_turn_crossing_budget_returns_report_then_blocks_following_call(self):
        task_id = self.seed_execution_task()
        server.set_task_token_budget(task_id, {"budgetTokens": 1})
        payload = recovery.CodexExecutionRecoveryTests.payload(self)
        result, _ = self.run_cli(task_id, "当前调用应完成并返回已验证结构的报告。", payload)
        self.assertEqual(result["summary"], payload["summary"])
        usage = server.get_task_copy(task_id)["tokenUsageView"]
        self.assertEqual(usage["totalTokens"], 28)
        self.assertTrue(usage["hasBudgetReached"])
        with self.assertRaisesRegex(server.WorkflowError, "达到预算"):
            self.run_cli(task_id, "下一调用不应启动。", payload)
        self.assertIsNone(self.last_cli_command)

    def test_reaching_budget_keeps_current_result_authorized_but_denies_next_run(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task["activeJob"] = "execution"
        task["execution"]["automaticRecovery"] = {"enabled": True, "status": "checking", "generation": "one"}
        task["knowledgeUsage"] = {"runs": [{"id": "one", "stage": "execution", "transport": "cli",
            "reportedTokens": {"input_tokens": 100, "output_tokens": 20}}]}
        server.set_task_token_budget(task_id, {"budgetTokens": 100})
        with mock.patch.object(server, "checkout_execution_owner", return_value=None), \
                mock.patch.object(server, "task_plan_blocking_issues", return_value=[]):
            self.assertTrue(server.automatic_recovery_authorized(task, active=True),
                            "The running result must still be accepted after its usage crosses the budget")
            task["activeJob"] = None
            self.assertFalse(server.automatic_recovery_authorized(task),
                             "The next automatic invocation must not start")

    def test_idle_budget_stop_clears_due_job_and_raising_budget_requires_continue(self):
        for pending in ("continuation_scheduled", "retry_scheduled", "armed"):
            with self.subTest(pending=pending):
                task_id = self.seed_execution_task()
                task = server.TASKS[task_id]
                task["execution"].update(status="needs_attention", phase="implementation",
                    automaticRecovery={"enabled": True, "generation": "one", "policy": "until_review_v1",
                                       "status": pending, "nextRetryAt": 1})
                task["knowledgeUsage"] = {"runs": [{"id": "one", "stage": "execution", "transport": "cli",
                    "reportedTokens": {"input_tokens": 100, "output_tokens": 20}}]}
                # Simulate persisted usage crossing a previously set budget.
                server.task_usage.set_budget(task, 100)
                with mock.patch.object(server, "launch_job") as launch:
                    server.poll_automatic_execution_recovery()
                    automatic = server.get_task_state_copy(task_id)["execution"]["automaticRecovery"]
                    self.assertEqual(automatic["status"], "waiting_for_change")
                    self.assertEqual(automatic["stopReason"], "token_budget")
                    self.assertIsNone(automatic["nextRetryAt"])
                    server.set_task_token_budget(task_id, {"budgetTokens": 1000})
                    server.poll_automatic_execution_recovery()
                    server.poll_automatic_execution_recovery()
                launch.assert_not_called()
                self.assertEqual(server.get_task_state_copy(task_id)["execution"]["automaticRecovery"]["stopReason"],
                                 "token_budget")

    def test_app_notification_records_current_turn_then_uses_delta_on_resume(self):
        task_id = self.seed_execution_task()
        payload = recovery.CodexExecutionRecoveryTests.payload(self)
        events = []
        real_client = knowledge.FakeAppClient

        def usage_event(inputs, outputs):
            return {"method": "thread/tokenUsage/updated", "params": {
                "threadId": "current-thread", "turnId": "current-turn", "tokenUsage": {
                    "total": {"inputTokens": inputs, "cachedInputTokens": inputs // 2, "outputTokens": outputs},
                    "last": {"inputTokens": 3, "cachedInputTokens": 1, "outputTokens": 1}}}}

        def client_factory(values, **kwargs):
            values[0:0] = copy.deepcopy(events)
            client = real_client(values, **kwargs)
            client.created_thread_id = "current-thread" if len(server.TASKS[task_id].get("knowledgeUsage", {}).get("runs", [])) == 0 else None
            return client

        with mock.patch.object(knowledge, "FakeAppClient", side_effect=client_factory):
            events[:] = [usage_event(100, 20), usage_event(100, 20)]
            self.run_app(task_id, "核对此轮事实", payload)
            self.assertEqual(server.get_task_copy(task_id)["tokenUsageView"]["totalTokens"], 120)
            events[:] = [usage_event(150, 30)]
            self.run_app(task_id, "核对剩余事实", payload)
        current = server.get_task_copy(task_id)
        self.assertEqual(current["tokenUsageView"]["totalTokens"], 180)
        self.assertEqual(current["knowledgeUsage"]["runs"][-1]["reportedTokens"], {
            "input_tokens": 50, "cached_input_tokens": 25, "output_tokens": 10})


if __name__ == "__main__":
    unittest.main()
