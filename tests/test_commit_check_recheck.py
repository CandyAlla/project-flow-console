from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_controller as controller
from test_baseline_log_flow import BaselineLogFlowTests


server = controller.server


class CommitCheckRecheckTests(unittest.TestCase):
    setUp = controller.ControllerTests.setUp
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task
    quick_result = controller.ControllerTests.quick_result
    write = BaselineLogFlowTests.write
    log_text = staticmethod(BaselineLogFlowTests.log_text)
    seed_log_baseline = BaselineLogFlowTests.seed_log_baseline
    failed_log_result = BaselineLogFlowTests.failed_log_result
    old_log = BaselineLogFlowTests.old_log
    own_log = BaselineLogFlowTests.own_log
    code_path = BaselineLogFlowTests.code_path
    scanner_path = BaselineLogFlowTests.scanner_path

    def ready(self):
        task_id = self.seed_log_baseline()
        task = server.TASKS[task_id]
        task.update({"stage": "commit", "acceptanceMode": "device_after_commit"})
        task["execution"].update({"status": "complete", "flowMode": "fast",
                                  "result": self.failed_log_result(), "review": {"verdict": "skipped"}})
        # A user edits the task after its last execution and commits it outside
        # the controller. Old provenance stays intact and cannot authorize add.
        self.write(self.code_path, "class Feature { public bool Enabled => true; /* external review */ }\n")
        self.write(self.own_log, self.log_text("CurrentExperiment owned log, reviewed after execution"))
        controller.run(["git", "add", self.code_path, self.own_log], self.repo)
        controller.run(["git", "commit", "-m", "externally reviewed task implementation"], self.repo)
        return task_id

    def refresh(self, task_id):
        return server.commit_check_recheck.refresh(server.DEVICE_CONTROLLER, task_id, server.git_status(self.repo)["digest"])

    def assert_blocked(self, task_id):
        with self.assertRaises(server.WorkflowError):
            server.require_commit_readiness(server.get_task_copy(task_id))

    def test_current_commit_can_be_confirmed_without_rewriting_ownership_or_failed_ledger(self):
        task_id = self.ready()
        before = copy.deepcopy(server.TASKS[task_id])
        head = server.git_status(self.repo)["head"]
        # Current log observations may independently establish scope for
        # clean committed files; an old ownership hash need not block them.
        current = server.get_task_copy(task_id)
        server.require_commit_readiness(current)
        self.assertEqual(current["execution"]["checkResults"]["counts"]["notice"], 1)
        result = self.refresh(task_id)
        self.assertEqual(result["execution"]["taskChangedFileFingerprints"], before["execution"]["taskChangedFileFingerprints"])
        self.assertEqual(result["execution"]["result"], before["execution"]["result"])
        self.assertEqual(result["execution"]["checkResults"]["counts"]["blocking"], 0)
        self.assertEqual(result["execution"]["checkResults"]["counts"]["notice"], 1)
        self.assertFalse(result["verification"]["approved"])
        self.assertFalse(result["git"]["committed"])
        server.require_commit_readiness(result)
        confirmed = server.confirm_manual_commit(task_id, server.git_status(self.repo)["digest"])
        self.assertEqual(confirmed, head)
        self.assertEqual(server.git_status(self.repo)["head"], head)
        self.assertEqual(server.TASKS[task_id]["stage"], "verify")
        self.assertFalse(server.TASKS[task_id]["verification"]["approved"])

    def test_unrelated_dirty_files_survive_recheck_and_manual_confirmation(self):
        task_id = self.ready()
        self.write("foreign-font.asset", "user draft\n")
        snapshot = server.worktree_change_snapshot(self.repo)
        self.refresh(task_id)
        server.confirm_manual_commit(task_id, server.git_status(self.repo)["digest"])
        self.assertEqual(server.worktree_change_snapshot(self.repo), snapshot)

    def test_dirty_task_file_cannot_be_adopted(self):
        task_id = self.ready()
        self.write(self.code_path, "class Broken {}\n")
        before = copy.deepcopy(server.TASKS[task_id])
        with self.assertRaisesRegex(server.WorkflowError, "未提交改动"):
            self.refresh(task_id)
        self.assertEqual(server.TASKS[task_id], before)

    def test_staged_task_file_cannot_be_adopted_even_when_worktree_matches_head(self):
        task_id = self.ready()
        original = (self.repo / self.code_path).read_text()
        self.write(self.code_path, "class Staged {}\n")
        controller.run(["git", "add", self.code_path], self.repo)
        self.write(self.code_path, original)
        with self.assertRaisesRegex(server.WorkflowError, "未提交改动"):
            self.refresh(task_id)

    def test_real_failed_check_still_blocks_after_recheck(self):
        task_id = self.ready()
        server.TASKS[task_id]["execution"]["result"]["verification"].append({
            "check_id": "CODE-01", "check": "Compilation", "status": "failed", "result": "CS0103", "scope": "Feature.cs"})
        result = self.refresh(task_id)
        self.assertEqual(result["execution"]["checkResults"]["counts"]["blocking"], 1)
        self.assert_blocked(task_id)

    def test_staged_rename_with_ignored_original_file_is_rejected(self):
        task_id = self.ready()
        original = (self.repo / self.code_path).read_text()
        controller.run(["git", "mv", self.code_path, "Assets/MovedFeature.cs"], self.repo)
        self.write(".gitignore", self.code_path + "\n")
        self.write(self.code_path, original)
        with self.assertRaisesRegex(server.WorkflowError, "暂存区"):
            self.refresh(task_id)

    def test_own_log_error_still_blocks(self):
        task_id = self.ready()
        self.write(self.own_log, self.log_text("CurrentExperiment owned log", invalid=True))
        controller.run(["git", "add", self.own_log], self.repo)
        controller.run(["git", "commit", "-m", "invalid task log"], self.repo)
        self.refresh(task_id)
        self.assert_blocked(task_id)

    def test_receipt_expires_when_head_changes(self):
        task_id = self.ready()
        self.refresh(task_id)
        controller.run(["git", "commit", "--allow-empty", "-m", "new version"], self.repo)
        task = server.get_task_state_copy(task_id)
        basis = server.execution_recheck_context(task, server.git_status(self.repo))
        self.assertIs(server.commit_check_recheck.candidate(task, basis), task)
        self.assertNotEqual(task["execution"]["commitCheckRecheck"]["basis"]["head"], basis["head"])

    def test_receipt_expires_when_plan_changes(self):
        task_id = self.ready()
        self.refresh(task_id)
        self.write("plan.md", "# Plan changed\n")
        task = server.get_task_state_copy(task_id)
        basis = server.execution_recheck_context(task, server.git_status(self.repo))
        self.assertIs(server.commit_check_recheck.candidate(task, basis), task)
        self.assertNotEqual(task["execution"]["commitCheckRecheck"]["basis"]["plan_digest"], basis["plan_digest"])

    def test_receipt_expires_when_original_ownership_changes(self):
        task_id = self.ready()
        self.refresh(task_id)
        server.TASKS[task_id]["execution"]["taskChangedFileFingerprints"][self.code_path] = "changed"
        self.assert_blocked(task_id)

    def test_missing_original_ownership_cannot_be_recreated(self):
        task_id = self.ready()
        server.TASKS[task_id]["execution"]["taskChangedFileFingerprints"].pop(self.code_path)
        with self.assertRaisesRegex(server.WorkflowError, "原执行阶段"):
            self.refresh(task_id)

    def test_corrupt_original_ownership_cannot_be_recreated(self):
        task_id = self.ready()
        for fingerprint in ("", "x" * 64, None, 1):
            with self.subTest(fingerprint=fingerprint):
                server.TASKS[task_id]["execution"]["taskChangedFileFingerprints"][self.code_path] = fingerprint
                with self.assertRaisesRegex(server.WorkflowError, "原执行阶段"):
                    self.refresh(task_id)

    def test_archive_during_scanning_does_not_save_receipt(self):
        task_id = self.ready()
        original = server.blocking_verification_checks

        def archive(task, result):
            value = original(task, result)
            server.archive_task(task_id)
            return value

        with mock.patch.object(server, "blocking_verification_checks", side_effect=archive):
            with self.assertRaisesRegex(server.WorkflowError, "任务状态发生变化"):
                self.refresh(task_id)
        self.assertNotIn("commitCheckRecheck", server.TASKS[task_id]["execution"])
        self.assertTrue(server.TASKS[task_id]["archivedAt"])

    def test_changed_digest_is_rejected_without_receipt(self):
        task_id = self.ready()
        with self.assertRaisesRegex(server.WorkflowError, "Git 状态已变化"):
            server.commit_check_recheck.refresh(server.DEVICE_CONTROLLER, task_id, "stale")
        self.assertNotIn("commitCheckRecheck", server.TASKS[task_id]["execution"])

    def test_edit_during_scanning_is_rejected_without_adopting_receipt(self):
        task_id = self.ready()
        original = server.blocking_verification_checks

        def change(task, result):
            value = original(task, result)
            self.write(self.code_path, "class ChangedDuringScan {}\n")
            return value

        with mock.patch.object(server, "blocking_verification_checks", side_effect=change):
            with self.assertRaisesRegex(server.WorkflowError, "核实期间"):
                self.refresh(task_id)
        self.assertNotIn("commitCheckRecheck", server.TASKS[task_id]["execution"])

    def test_pending_or_archived_task_cannot_recheck(self):
        task_id = self.ready()
        for state in ({"activeJob": "ask"}, {"archivedAt": "2026-10-28"}):
            with self.subTest(state=state):
                server.TASKS[task_id].update(state)
                with self.assertRaises(server.WorkflowError):
                    self.refresh(task_id)
                for key in state:
                    server.TASKS[task_id].pop(key)


if __name__ == "__main__":
    unittest.main()
