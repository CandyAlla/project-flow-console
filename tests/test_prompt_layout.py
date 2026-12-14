"""Fixed controller rules precede variable evidence in actual prompt builders."""
import unittest
from unittest import mock

import test_controller as fixtures

server = fixtures.server


class Captured(Exception):
    pass


class PromptLayoutTests(unittest.TestCase):
    setUp = fixtures.ControllerTests.setUp
    tearDown = fixtures.ControllerTests.tearDown
    seed_execution_task = fixtures.ControllerTests.seed_execution_task

    def test_execution_contract_and_old_results_follow_all_output_rules(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task["execution"]["completionBlockers"] = ["DYNAMIC_PRIOR_BLOCKER"]
        with mock.patch.object(server.task_rules, "prompt", return_value="DYNAMIC_RULE_CONTRACT"):
            first = server.execution_completion_instruction(task)
        with mock.patch.object(server.task_rules, "prompt", return_value="DIFFERENT_RULE_CONTRACT"):
            second = server.execution_completion_instruction(task)
        boundary = first.index("DYNAMIC_RULE_CONTRACT")
        for rule in ("按实际下一步输出 issues", "verification 每项填写", "manual_cases使用稳定case_id",
                     "不能靠复用ID删除旧步骤"):
            self.assertLess(first.index(rule), boundary)
        self.assertLess(boundary, first.index("DYNAMIC_PRIOR_BLOCKER"))
        self.assertEqual(first[:boundary], second[:second.index("DIFFERENT_RULE_CONTRACT")])

    def test_initial_discussion_slug_rules_precede_skill_and_materials(self):
        task_id = self.seed_execution_task()
        with mock.patch.object(server, "source_prompt", return_value="DYNAMIC_SOURCE"), \
                mock.patch.object(server, "skill_chain_text", return_value="DYNAMIC_SKILL"), \
                mock.patch.object(server, "shared_memory_context", return_value=""), \
                mock.patch.object(server.discussion_report_controller, "run", side_effect=Captured) as run, \
                self.assertRaises(Captured):
            server.initial_discussion_job(task_id)
        prompt = run.call_args.args[4]
        self.assertLess(prompt.index("同时输出 worktree_slug"), prompt.index("DYNAMIC_SKILL"))
        self.assertLess(prompt.index("每题给 2–3 个互斥短选项"), prompt.index("DYNAMIC_SOURCE"))
        self.assertEqual(prompt.count(server.discussion_audience_rules()), 1)

    def test_plan_html_and_delivery_rules_precede_user_answers_and_paths(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task["plan"]["approved"] = False
        task["discussion"].update(status="ready", threadId="discussion-thread",
                                  result={"ready_for_plan": True, "questions": []})
        with mock.patch.dict(server.PROJECT_PROFILE, {"structuredPlan": False}), \
                mock.patch.object(server, "shared_memory_context", return_value=""), \
                mock.patch.object(server, "source_prompt", return_value="DYNAMIC_SOURCE"), \
                mock.patch.object(server, "run_planning_read", side_effect=Captured) as run, \
                self.assertRaises(Captured):
            server.plan_job(task_id, {"answer": "DYNAMIC_ANSWER"}, "DYNAMIC_NOTE")
        prompt = run.call_args.args[5]
        for rule in ("delivery_kind 描述用户最终", "HTML 必须包含一张", "Content-Security-Policy 禁止脚本"):
            self.assertLess(prompt.index(rule), prompt.index("DYNAMIC_ANSWER"))
        self.assertLess(prompt.index("DYNAMIC_SOURCE"), prompt.index("Markdown 最终目标："))
        self.assertIn(task["paths"]["planRelative"], prompt)

    def test_planning_wrapper_contract_output_rules_precede_dynamic_prompt(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        context = {"cwd": str(self.repo)}
        with mock.patch.object(server, "ensure_dispatch_planning_view"), \
                mock.patch.object(server, "planning_read_command", return_value=["codex", "resume"]) as command, \
                mock.patch.object(server, "run_codex_structured", return_value=({}, None)):
            server.run_planning_read(task, context, "discussion", "discussion.schema.json",
                                     self.root / "out.json", "DYNAMIC_MATERIAL")
        prompt = command.call_args.args[4]
        self.assertLess(prompt.index("讨论结束时输出 rule_contract"), prompt.index("DYNAMIC_MATERIAL"))
        self.assertEqual(prompt.count(server.discussion_audience_rules()), 1)


if __name__ == "__main__":
    unittest.main()
