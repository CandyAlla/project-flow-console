from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_controller as controller

server = controller.server


class PlanningCodeContextTests(unittest.TestCase):
    def setUp(self):
        controller.ControllerTests.setUp(self)
        patcher = mock.patch.object(server, "REPO_ROOT", self.repo)
        patcher.start()
        self.addCleanup(patcher.stop)
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task

    def selected_branch_task(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task.update(stage="discuss", source={"type": "paste", "text": "只换广告 ID，保留现行规则"})
        task["discussion"].update(threadId="legacy-develop", result={"summary": "旧分支需 DOWN 映射", "ready_for_plan": False})
        task["worktree"].update(status="idle", path=str(self.root / "future"), base="release")
        controller.run(["git", "checkout", "-b", "release"], self.repo)
        (self.repo / "README.md").write_text("DOWN is disabled\n")
        controller.run(["git", "commit", "-am", "disable DOWN"], self.repo)
        controller.run(["git", "checkout", "main"], self.repo)
        return task_id, task

    def test_precreation_reads_selected_commit_not_incidental_main_checkout(self):
        _, task = self.selected_branch_task()
        with mock.patch.object(server, "REPO_ROOT", self.repo):
            context = server.planning_code_context(task)
        main = server.command_ok(["git", "rev-parse", "main"], self.repo)
        release = server.command_ok(["git", "rev-parse", "release"], self.repo)
        self.assertNotEqual(main, release)
        self.assertEqual(context["head"], release)
        self.assertEqual(context["mode"], "base_commit")
        prompt = server.planning_code_context_prompt(context)
        self.assertIn(f"git show {release}", prompt)
        self.assertIn("AGENTS.md", prompt)
        self.assertEqual((self.repo / "README.md").read_text(), "baseline\n")

    def test_invalid_base_never_falls_back_to_main(self):
        _, task = self.selected_branch_task()
        task["worktree"]["base"] = "missing-branch"
        with mock.patch.object(server, "REPO_ROOT", self.repo), self.assertRaisesRegex(server.WorkflowError, "不能使用主仓库"):
            server.planning_code_context(task)

    def test_legacy_followup_starts_fresh_with_user_evidence_and_pinned_baseline(self):
        task_id, task = self.selected_branch_task()
        task["discussion"]["messages"] = [{"note": "保留现行规则，仅调整 ID", "answers": {}}]
        result = {"summary": "基线已关闭 DOWN", "worktree_slug": "ad-id-only", "questions": [], "blocking_issues": [],
                  "technical_checks": [], "ready_for_plan": True}
        with mock.patch.object(server, "REPO_ROOT", self.repo), \
                mock.patch.object(server, "shared_memory_context", return_value=""), \
                mock.patch.object(server, "run_codex_structured", return_value=(result, "correct-base")) as run:
            server.continue_discussion_job(task_id, {}, "重新核实", user_note="")
        command = run.call_args.args[2]
        self.assertNotIn("resume", command)
        self.assertIn("read-only", command)
        self.assertIn("保留现行规则，仅调整 ID", command[-1])
        self.assertIn("只换广告 ID", command[-1])
        self.assertIn("release", command[-1])
        stored = server.get_task_copy(task_id)
        self.assertEqual(stored["discussion"]["threadId"], "correct-base")
        self.assertEqual(len(stored["discussion"]["messages"]), 1)
        self.assertEqual(stored["discussion"]["codeContext"]["ref"], "release")
        self.assertFalse(stored.get("userInputHistory"))

    def test_only_same_code_context_may_resume(self):
        _, task = self.selected_branch_task()
        with mock.patch.object(server, "REPO_ROOT", self.repo):
            context = server.planning_code_context(task)
        task["discussion"]["codeContext"] = copy.deepcopy(context)
        output = self.root / "result.json"
        for schema in ("discussion.schema.json", "plan.schema.json"):
            command = server.planning_read_command(task, context, schema, output, "prompt")
            self.assertIn("resume", command)
            changed = {**context, "head": "changed"}
            command = server.planning_read_command(task, changed, schema, output, "prompt")
            self.assertNotIn("resume", command)

    def test_manually_created_device_task_receives_selected_platform_in_discussion_and_plan(self):
        task_id, task = self.selected_branch_task()
        self.assertNotIn("directorRequirementId", task)
        server.set_acceptance_mode(task_id, "device_after_commit", ["android"], return_task=False)
        context = server.planning_code_context(task)
        policy = {"directorAcceptanceMode": "device_after_commit", "directorUnitTests": True}
        with mock.patch.dict(server.PROJECT_PROFILE, {"verification": policy}), \
                mock.patch.object(server, "run_codex_structured", return_value=({}, None)) as run:
            for stage in ("discussion", "plan"):
                with self.subTest(stage=stage):
                    server.run_planning_read(task, context, stage, f"{stage}.schema.json", self.root / "result.json", "")
                    prompt = run.call_args.args[2][-1]
                    self.assertIn("为 Android 写出必测用例的操作、预期结果及取证方式", prompt)
                    self.assertNotIn("为 Android、iOS", prompt)
                    self.assertNotIn("[自动测试:", prompt)

    def test_device_planning_policy_preserves_existing_unittest_eligibility(self):
        import director_acceptance
        policy = {"directorAcceptanceMode": "device_after_commit", "directorUnitTests": True}
        self.assertEqual(director_acceptance.planning_instruction({"acceptanceMode": "manual_before_commit"}, policy), "")
        device_task = {"acceptanceMode": "device_after_commit", "acceptancePlatforms": ["ios"]}
        self.assertEqual(director_acceptance.planning_instruction(device_task, {"directorUnitTests": True}), "")
        director_task = {"directorRequirementId": "requirement", "acceptanceMode": "manual_before_commit"}
        self.assertIn("[自动测试:", director_acceptance.planning_instruction(director_task, policy))
        self.assertEqual(director_acceptance.planning_instruction(director_task, {"directorUnitTests": False}), "")

    def test_ready_worktree_is_used_and_dirty_changes_invalidate_resume_context(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        before = server.planning_code_context(task)
        (self.repo / "README.md").write_text("new uncommitted behavior\n")
        after = server.planning_code_context(task)
        self.assertEqual(before["head"], after["head"])
        self.assertNotEqual(before["changesDigest"], after["changesDigest"])
        self.assertEqual(after["cwd"], str(self.repo.resolve()))
        task["worktree"]["path"] = str(self.root / "absent")
        with self.assertRaisesRegex(server.WorkflowError, "不会回退"):
            server.planning_code_context(task)

    def test_nested_directory_or_changed_worktree_branch_is_rejected(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        nested = self.repo / "nested"
        nested.mkdir()
        task["worktree"]["path"] = str(nested)
        with self.assertRaisesRegex(server.WorkflowError, "Git 根目录"):
            server.planning_code_context(task)
        task["worktree"]["path"] = str(self.repo)
        task["worktree"]["branch"] = "other"
        with self.assertRaisesRegex(server.WorkflowError, "分支已变化"):
            server.planning_code_context(task)

    def test_another_repository_with_same_branch_is_rejected(self):
        task_id = self.seed_execution_task()
        other = self.root / "other"
        other.mkdir()
        controller.run(["git", "init", "-b", "main"], other)
        server.TASKS[task_id]["worktree"]["path"] = str(other)
        with self.assertRaisesRegex(server.WorkflowError, "不属于当前项目"):
            server.planning_code_context(server.TASKS[task_id])

    def test_failed_new_session_cannot_resume_with_old_context(self):
        task_id, task = self.selected_branch_task()
        context_a = server.planning_code_context(task)
        task["discussion"]["codeContext"] = context_a
        context_b = {**context_a, "head": "another-commit"}
        def failed(*args, **kwargs):
            server.TASKS[task_id]["discussion"]["threadId"] = "new-session-b"
            raise server.WorkflowError("model failed after thread.started")
        with mock.patch.object(server, "run_codex_structured", side_effect=failed), self.assertRaises(server.WorkflowError):
            server.run_planning_read(task, context_b, "discussion", "discussion.schema.json", self.root / "result.json", "prompt")
        stored = server.get_task_copy(task_id)
        self.assertIsNone(stored["discussion"]["codeContext"])
        command = server.planning_read_command(stored, context_a, "discussion.schema.json", self.root / "result.json", "prompt")
        self.assertNotIn("resume", command)

    def test_retry_retains_prior_answers_in_initial_prompt(self):
        task_id, task = self.selected_branch_task()
        task["discussion"].update(status="error", messages=[{"note": "保留现行规则，仅调整 ID", "answers": {}}])
        server.prepare_discussion_retry(task_id)
        result = {"summary": "已核实", "worktree_slug": "advertisement-id-experiment", "questions": [],
                  "blocking_issues": [], "technical_checks": [], "ready_for_plan": True}
        with mock.patch.object(server, "shared_memory_context", return_value=""), \
                mock.patch.object(server, "apply_semantic_worktree_slug"), \
                mock.patch.object(server, "apply_semantic_document_paths"), \
                mock.patch.object(server, "run_codex_structured", return_value=(result, "new-session")) as run:
            server.initial_discussion_job(task_id)
        self.assertIn("保留现行规则，仅调整 ID", run.call_args.args[2][-1])
        self.assertNotIn("resume", run.call_args.args[2])


if __name__ == "__main__":
    unittest.main()
