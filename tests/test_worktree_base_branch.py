from __future__ import annotations

import copy
import subprocess
import unittest
from unittest import mock

import test_controller as helpers


server = helpers.server


class WorktreeBaseBranchTests(unittest.TestCase):
    setUp = helpers.ControllerTests.setUp
    tearDown = helpers.ControllerTests.tearDown
    seed_execution_task = helpers.ControllerTests.seed_execution_task

    def prepare_task(self) -> str:
        task_id = self.seed_execution_task()
        draft = self.root / "draft.md"
        draft.write_text("# Approved plan\n", encoding="utf-8")
        task = server.TASKS[task_id]
        task.update(stage="worktree", maxStageIndex=server.STAGE_INDEX["worktree"])
        task["plan"].update(draftPath=str(draft), finalPath=str(draft))
        task["worktree"].update({
            "name": "base-selection",
            "branch": "worktree/base-selection",
            "path": str(self.root / "worktrees" / "base-selection"),
            "base": "main",
            "status": "validated",
            "imported": False,
            "preview": "old preview",
            "error": "old error",
            "output": "old output",
            "logs": [{"message": "old log"}],
        })
        for name, value in (
            ("REPO_ROOT", self.repo),
            ("WORKTREES_ROOT", self.root / "worktrees"),
            ("INITIALIZE_SUBMODULES", False),
        ):
            patch = mock.patch.object(server, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        return task_id

    def git(self, *args: str) -> str:
        result = subprocess.run(["git", *args], cwd=self.repo, text=True, capture_output=True, check=True)
        return result.stdout.strip()

    def create_distinct_base(self) -> str:
        self.git("switch", "-c", "feature/selected-base")
        (self.repo / "base-only.txt").write_text("from selected branch\n", encoding="utf-8")
        self.git("add", "base-only.txt")
        self.git("commit", "-m", "selected branch content")
        selected_head = self.git("rev-parse", "HEAD")
        self.git("switch", "main")
        return selected_head

    def test_selected_branch_is_persisted_preflighted_and_used_to_create_worktree(self) -> None:
        task_id = self.prepare_task()
        expected_head = self.create_distinct_base()
        (self.repo / "README.md").write_text("keep unrelated local work\n", encoding="utf-8")
        original_status = self.git("status", "--porcelain")

        selected = server.update_worktree_base_branch(task_id, "feature/selected-base")

        self.assertEqual(selected["worktree"]["base"], "feature/selected-base")
        self.assertEqual(selected["worktree"]["status"], "validated")
        self.assertIn("Base: feature/selected-base", selected["worktree"]["preview"])
        self.assertEqual(selected["worktree"]["error"], "")
        self.assertEqual(selected["worktree"]["output"], "")
        self.assertEqual(selected["worktree"]["logs"], [])
        self.assertFalse((self.root / "worktrees" / "base-selection").exists())
        self.assertIn('"base": "feature/selected-base"', server.task_file(task_id).read_text(encoding="utf-8"))

        server._worktree_job(task_id)

        created = server.get_task_copy(task_id)
        self.assertEqual(created["stage"], "execute")
        self.assertEqual(created["git"]["head"], expected_head)
        self.assertEqual((self.root / "worktrees" / "base-selection" / "base-only.txt").read_text(), "from selected branch\n")
        self.assertEqual(self.git("branch", "--show-current"), "main")
        self.assertEqual(self.git("status", "--porcelain"), original_status)

    def test_remote_tracking_branch_is_accepted_without_fetch(self) -> None:
        task_id = self.prepare_task()
        expected_head = self.create_distinct_base()
        self.git("update-ref", "refs/remotes/origin/release", expected_head)
        # No remote is configured, so fetching cannot be needed for selection.
        self.assertEqual(self.git("remote"), "")

        selected = server.update_worktree_base_branch(task_id, "origin/release")
        self.assertIn("Base: origin/release", selected["worktree"]["preview"])
        server._worktree_job(task_id)

        self.assertEqual(server.get_task_copy(task_id)["git"]["head"], expected_head)

    def test_invalid_base_refs_preserve_the_previous_selection(self) -> None:
        task_id = self.prepare_task()
        self.git("tag", "tag-only")
        before = copy.deepcopy(server.TASKS[task_id])
        for value in ("", "missing", "HEAD", "main~1", "--all", "tag-only"):
            with self.subTest(value=value), mock.patch.object(server, "worktree_preview") as preview:
                with self.assertRaisesRegex(server.WorkflowError, "请选择"):
                    server.update_worktree_base_branch(task_id, value)
                preview.assert_not_called()
                self.assertEqual(server.TASKS[task_id], before)

    def test_api_route_saves_the_requested_branch(self) -> None:
        task_id = self.prepare_task()
        self.git("branch", "develop")
        handler = mock.Mock(spec=server.WorkflowHandler)
        handler.path = f"/api/tasks/{task_id}/worktree/base-branch"
        handler.host_allowed.return_value = True
        handler.token_allowed.return_value = True
        handler.read_json.return_value = {"baseBranch": "develop"}

        server.WorkflowHandler.do_POST(handler)

        handler.send_error_json.assert_not_called()
        response = handler.send_json.call_args.args[0]
        self.assertTrue(response["ok"])
        self.assertEqual(response["task"]["worktree"]["base"], "develop")
        self.assertIn("Base: develop", response["task"]["worktree"]["preview"])

    def test_failed_preview_keeps_previous_base_and_diagnostics(self) -> None:
        task_id = self.prepare_task()
        self.git("branch", "develop")
        before = copy.deepcopy(server.TASKS[task_id])
        with mock.patch.object(server, "worktree_preview", side_effect=server.WorkflowError("dry-run failed")):
            with self.assertRaisesRegex(server.WorkflowError, "dry-run failed"):
                server.update_worktree_base_branch(task_id, "develop")
        self.assertEqual(server.TASKS[task_id], before)

    def test_ineligible_tasks_cannot_change_base(self) -> None:
        task_id = self.prepare_task()
        original = copy.deepcopy(server.TASKS[task_id])
        changes = [
            {"stage": "execute"},
            {"archivedAt": "2026-10-08"},
            {"activeJob": "worktree"},
            {"plan": {**original["plan"], "approved": False}},
            {"plan": {**original["plan"], "result": {"blocking_issues": ["Missing contract"]}}},
            {"worktree": {**original["worktree"], "imported": True}},
            *({"worktree": {**original["worktree"], "status": status}} for status in ("partial", "ready", "running", "queued")),
            {"worktree": {**original["worktree"], "path": str(self.repo)}},
        ]
        for changeset in changes:
            with self.subTest(changeset=changeset):
                server.TASKS[task_id] = copy.deepcopy({**original, **changeset})
                before = copy.deepcopy(server.TASKS[task_id])
                with mock.patch.object(server, "worktree_preview") as preview:
                    with self.assertRaises(server.WorkflowError):
                        server.update_worktree_base_branch(task_id, "main")
                    preview.assert_not_called()
                self.assertEqual(server.TASKS[task_id], before)

    def test_existing_target_branch_cannot_silently_ignore_selected_base(self) -> None:
        task_id = self.prepare_task()
        self.git("branch", "worktree/base-selection")
        before = copy.deepcopy(server.TASKS[task_id])
        with self.assertRaisesRegex(server.WorkflowError, "目标分支已存在"):
            server.update_worktree_base_branch(task_id, "main")
        self.assertEqual(server.TASKS[task_id], before)

    def test_task_changed_during_preview_is_not_overwritten(self) -> None:
        task_id = self.prepare_task()
        self.git("branch", "develop")

        def change_selection(task):
            server.TASKS[task_id]["worktree"]["base"] = "develop"
            server.TASKS[task_id]["worktree"]["preview"] = "concurrent preview"
            return "stale preview"

        with mock.patch.object(server, "worktree_preview", side_effect=change_selection):
            with self.assertRaisesRegex(server.WorkflowError, "配置已变化"):
                server.update_worktree_base_branch(task_id, "main")
        self.assertEqual(server.TASKS[task_id]["worktree"]["base"], "develop")
        self.assertEqual(server.TASKS[task_id]["worktree"]["preview"], "concurrent preview")

    def test_job_queued_during_preview_prevents_saving(self) -> None:
        task_id = self.prepare_task()
        self.git("branch", "develop")

        def queue_creation(task):
            server.TASKS[task_id]["activeJob"] = "worktree"
            return "new preview"

        with mock.patch.object(server, "worktree_preview", side_effect=queue_creation):
            with self.assertRaisesRegex(server.WorkflowError, "正在执行"):
                server.update_worktree_base_branch(task_id, "develop")
        self.assertEqual(server.TASKS[task_id]["worktree"]["base"], "main")
        self.assertEqual(server.TASKS[task_id]["worktree"]["preview"], "old preview")


if __name__ == "__main__":
    unittest.main()
