from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_controller as helpers
import workflow_gates


server = helpers.server


class WorkflowGateTests(unittest.TestCase):
    setUp = helpers.ControllerTests.setUp
    tearDown = helpers.ControllerTests.tearDown
    seed_execution_task = helpers.ControllerTests.seed_execution_task

    def test_plan_and_direct_execution_require_resolved_discussion(self):
        ready = {"status": "ready", "result": {"ready_for_plan": True, "questions": []}}
        for update in (
            {"status": "running"},
            {"result": {"ready_for_plan": False, "questions": []}},
            {"result": {"ready_for_plan": True, "questions": [{"id": "D08"}]}},
            {"result": {"ready_for_plan": True, "questions": [], "blocking_issues": ["D08"]}},
        ):
            for action in ("plan", "plan/direct"):
                with self.subTest(update=update, action=action):
                    task = {"stage": "discuss", "discussion": {**ready, **update}}
                    with self.assertRaisesRegex(server.WorkflowError, "需求澄清尚未完成"):
                        server.ensure_flow_action_allowed(task, action)
        for action in ("plan", "plan/direct"):
            server.ensure_flow_action_allowed({"stage": "discuss", "discussion": ready}, action)

    def test_plan_worker_rechecks_discussion_before_any_transition_or_model_call(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task["stage"] = "discuss"
        task["discussion"]["result"] = {"ready_for_plan": False, "questions": [{"id": "D08"}]}
        before = copy.deepcopy(task)
        with mock.patch.object(server, "run_codex_structured") as run:
            with self.assertRaisesRegex(server.WorkflowError, "需求澄清尚未完成"):
                server.plan_job(task_id, {"D08": "selected"}, "已填写回答但尚未讨论")
        run.assert_not_called()
        self.assertEqual(task, before)

    def blocked_plan(self):
        # Minimal reproduction of the 2026-09-17 offline task: discussion was
        # ready, then Plan analysis discovered three new implementation blockers.
        return {
            "status": "ready", "approved": False,
            "markdown": "---\nstatus: proposed\nboundary_gate: BLOCKED\n---\n# 断网处理\n| Boundary Gate | BLOCKED |\n",
            "result": {"risks": ["BLOCKING：D08 计数重置未确认", "BLOCKING：D09 Check 完成时点未确认", "BLOCKING：D10 统计契约未确认"]},
        }

    def test_legacy_blocked_plan_cannot_approve_bind_or_execute(self):
        for stage, action in (("plan", "plan/approve"), ("worktree", "worktree"), ("worktree", "worktree/select-existing"), ("execute", "execute")):
            with self.subTest(action=action):
                plan = self.blocked_plan()
                plan["approved"] = stage != "plan"
                task = {"stage": stage, "plan": plan, "discussion": {"status": "ready", "result": {"ready_for_plan": True, "questions": []}}}
                with self.assertRaisesRegex(server.WorkflowError, "Plan 仍有实施阻塞"):
                    server.ensure_flow_action_allowed(task, action)

    def test_structured_blockers_cannot_be_overridden_by_pass_in_markdown(self):
        plan = {"result": {"blocking_issues": ["D08 尚未确认"]}, "markdown": "---\nboundary_gate: PASS\n---\n"}
        self.assertEqual(workflow_gates.plan_blocking_issues(plan), ["D08 尚未确认"])

    def test_returning_blocked_plan_invalidates_old_ready_discussion(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task.update({"stage": "plan", "plan": self.blocked_plan()})
        task["discussion"].update({"status": "ready", "threadId": "discussion-thread", "result": {"ready_for_plan": True, "questions": []}})
        returned = server.return_plan_to_discussion(task_id)
        self.assertFalse(returned["discussion"]["result"]["ready_for_plan"])
        self.assertTrue(returned["discussion"]["result"]["blocking_issues"])
        for action in ("plan", "plan/direct"):
            with self.subTest(action=action), self.assertRaisesRegex(server.WorkflowError, "需求澄清尚未完成"):
                server.ensure_flow_action_allowed(returned, action)

    def test_explicit_gate_text_and_decision_table_are_legacy_blockers(self):
        for markdown in ("Boundary Gate: BLOCKED", "| BD-04 | 实现边界 | BLOCKING |", "| D08 | 待产品确认 | **BLOCKING** |"):
            with self.subTest(markdown=markdown):
                self.assertTrue(workflow_gates.plan_blocking_issues({"markdown": markdown}))

    def test_current_explicitly_closed_contract_supersedes_old_blocked_snapshot(self):
        plan = self.blocked_plan()
        final_path = self.repo / "plan.md"
        plan.update({"approved": True, "finalPath": str(final_path)})
        final_path.write_text("---\nboundary_gate: PASS\n---\nD08-D10 已按用户结论关闭。\n")
        task = {"stage": "execute", "plan": plan}
        server.ensure_flow_action_allowed(task, "execute")
        final_path.write_text("# Implementation notes\n")
        with self.assertRaisesRegex(server.WorkflowError, "Plan 仍有实施阻塞"):
            server.ensure_flow_action_allowed(task, "execute")
        final_path.write_text("---\nboundary_gate: PASS\n---\n| D08 | 待确认 | BLOCKING |\n")
        with self.assertRaisesRegex(server.WorkflowError, "D08"):
            server.ensure_flow_action_allowed(task, "execute")

    def test_current_contract_new_blocker_cannot_use_old_cached_pass(self):
        final_path = self.repo / "plan.md"
        final_path.write_text("Boundary Gate: BLOCKED\n")
        task = {"stage": "execute", "plan": {"approved": True, "finalPath": str(final_path), "markdown": "Boundary Gate: PASS"}}
        with self.assertRaisesRegex(server.WorkflowError, "Plan 仍有实施阻塞"):
            server.ensure_flow_action_allowed(task, "execute")

    def test_pass_and_zero_blockers_do_not_match_historical_marker_examples(self):
        plan = {"result": {"blocking_issues": [], "risks": ["0 BLOCKING", "若验收失败则 BLOCKED", "原 BLOCKING：D08 已关闭"]}, "markdown": "---\nboundary_gate: PASS\n---\n| Boundary Gate | PASS |\n失败信号：BLOCKED\n"}
        self.assertEqual(workflow_gates.plan_blocking_issues(plan), [])

    def test_worker_entrypoints_reject_blocked_plan_without_writing(self):
        task_id = self.seed_execution_task()
        server.TASKS[task_id]["plan"] = self.blocked_plan()
        for job in (server._worktree_job, lambda task_id: server.execution_job(task_id, ""), lambda task_id: server.quick_execution_job(task_id, "")):
            before = copy.deepcopy(server.TASKS[task_id])
            with self.subTest(job=job), self.assertRaisesRegex(server.WorkflowError, "Plan 仍有实施阻塞"):
                job(task_id)
            self.assertEqual(server.TASKS[task_id], before)

    def test_response_exposes_legacy_blockers_without_rewriting_task(self):
        task_id = self.seed_execution_task()
        server.TASKS[task_id]["plan"] = self.blocked_plan()
        task = server.get_task_copy(task_id)
        self.assertIn("D08", task["plan"]["blockingIssues"][0])
        self.assertNotIn("blockingIssues", server.TASKS[task_id]["plan"])

    def test_quick_documentation_delivery_is_explicit_and_frozen(self):
        with mock.patch.object(server, "worktree_preview", return_value="ok"):
            task = server.create_task({"title": "更新 README", "workflowMode": "quick", "sourceType": "paste", "sourceText": "更新 README 安装说明。", "deliveryKind": "documentation"})
        self.assertEqual(task["plan"]["result"]["delivery_kind"], "documentation")
        self.assertEqual(task["intake"]["deliveryKind"], "documentation")

    def test_invalid_delivery_kind_is_rejected_before_task_creation(self):
        with self.assertRaisesRegex(server.WorkflowError, "交付目标"):
            server.create_task({"deliveryKind": "anything"})
        self.assertFalse(server.TASKS)


if __name__ == "__main__":
    unittest.main()
