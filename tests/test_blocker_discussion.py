from __future__ import annotations

import unittest
from unittest import mock

import test_controller as controller

server = controller.server


class BlockerDiscussionTests(unittest.TestCase):
    def setUp(self):
        controller.ControllerTests.setUp(self)
        patcher = mock.patch.object(server, "REPO_ROOT", self.repo)
        patcher.start()
        self.addCleanup(patcher.stop)
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task

    def test_recheck_preserves_raw_user_evidence_without_recording_generated_instruction(self):
        for explicit_note in (True, False):
            with self.subTest(explicit_note=explicit_note):
                task_id = self.seed_execution_task()
                task = server.TASKS[task_id]
                task["stage"] = "discuss"
                task["discussion"]["threadId"] = "discussion-session"
                task["discussion"]["messages"] = [{
                    "role": "user", "answers": {}, "note": "已有规则保持有效",
                    "time": "2026-01-01T00:00:00Z",
                }]
                note = "没有配置底价的，就不走了"
                answers = {"missing_floor": "跳过"}
                sent_note = "只读核实所有旧阻塞。\n本次补充：" + note if explicit_note else note
                result = {"summary": "规则更新，尚待检查代码", "questions": [], "worktree_slug": "missing-floor-rule",
                          "blocking_issues": ["仍待检查当前候选过滤"], "technical_checks": [],
                          "ready_for_plan": False}
                with mock.patch.object(server, "run_codex_structured", return_value=(result, "discussion-session")) as model, \
                        mock.patch.object(server, "shared_memory_context", return_value=""):
                    server.continue_discussion_job(
                        task_id, answers, sent_note, **({"user_note": note} if explicit_note else {}),
                    )
                stored = server.get_task_copy(task_id)
                self.assertEqual(stored["userInputHistory"][-1]["note"], note)
                self.assertEqual(stored["userInputHistory"][-1]["answers"], answers)
                self.assertEqual(stored["discussion"]["messages"][-1]["note"], note)
                self.assertNotIn("只读核实所有旧阻塞", str(stored["agentMemory"]["decisions"]))
                prompt = model.call_args.args[2][-1]
                self.assertIn(sent_note, prompt)
                self.assertIn("已有规则保持有效", prompt)
                self.assertFalse(stored["discussion"]["result"]["ready_for_plan"])


if __name__ == "__main__":
    unittest.main()
