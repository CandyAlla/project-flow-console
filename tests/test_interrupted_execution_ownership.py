from __future__ import annotations

import json
import unittest
from unittest import mock

import test_controller as controller_helpers


server = controller_helpers.server


class InterruptedExecutionOwnershipTests(unittest.TestCase):
    setUp = controller_helpers.ControllerTests.setUp
    tearDown = controller_helpers.ControllerTests.tearDown
    seed_execution_task = controller_helpers.ControllerTests.seed_execution_task
    quick_result = controller_helpers.ControllerTests.quick_result

    def write_receipt(self, task_id, paths):
        server.write_run_start(task_id, "observed-test-write", self.repo)
        server.write_run_event(task_id, "observed-test-write", {"type": "item.completed", "item": {
            "id": "write-1", "type": "file_change", "status": "completed",
            "changes": [{"path": path, "kind": "update"} for path in paths],
        }}, self.repo)

    def interrupt(self, task_id, writes, error=None, process=None):
        error = error or server.WorkflowError("用户已停止当前任务。")

        def implementation(*_args, **_kwargs):
            for name, content in writes.items():
                (self.repo / name).write_text(content, encoding="utf-8")
            self.write_receipt(task_id, writes)
            if process is not None:
                server.ACTIVE_PROCESSES[task_id] = process
            raise error

        with mock.patch.object(server, "run_implementation", side_effect=implementation), mock.patch.object(
            server, "run_review"
        ) as review:
            with self.assertRaises(type(error)) as caught:
                server.execution_job(task_id, "")
        self.assertIs(caught.exception, error)
        review.assert_not_called()
        return server.get_task_copy(task_id)

    def test_cancelled_changes_are_persisted_without_advancing_gates(self):
        task_id = self.seed_execution_task()
        previous = self.quick_result()
        previous.update({"outcome": "partial", "blockers": ["真实待修问题"]})
        server.TASKS[task_id]["execution"]["result"] = previous
        task = self.interrupt(task_id, {"owned.cs": "class Feature {}\n"})

        self.assertEqual(task["execution"]["taskChangedFiles"], ["owned.cs"])
        self.assertEqual(task["execution"]["taskChangedFileFingerprints"], server.worktree_change_snapshot(self.repo))
        self.assertEqual(task["execution"]["result"]["blockers"], ["真实待修问题"])
        self.assertEqual(task["stage"], "execute")
        self.assertNotEqual(task["execution"]["status"], "complete")
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        persisted = json.loads(server.task_file(task_id).read_text(encoding="utf-8"))
        self.assertEqual(persisted["execution"]["taskChangedFileFingerprints"], task["execution"]["taskChangedFileFingerprints"])

    def test_terminal_failure_keeps_preexisting_dirty_changes_mixed(self):
        (self.repo / "foreign.cs").write_text("class Existing {}\n", encoding="utf-8")
        task_id = self.seed_execution_task()
        task = self.interrupt(
            task_id, {"foreign.cs": "class Mixed {}\n", "owned.cs": "class Feature {}\n"},
            error=server.WorkflowError("真实执行失败"), process=mock.Mock(poll=mock.Mock(return_value=1)),
        )

        self.assertEqual(task["execution"]["taskChangedFiles"], ["owned.cs"])
        self.assertEqual(task["execution"]["taskMixedChangedFiles"], ["foreign.cs"])
        self.assertNotIn("foreign.cs", task["execution"]["taskChangedFileFingerprints"])

    def test_retry_without_new_writes_reviews_preserved_delta_and_keeps_manual_gate(self):
        task_id = self.seed_execution_task()
        self.interrupt(task_id, {"owned.cs": "class Feature {}\n"})
        with mock.patch.object(server, "run_implementation", return_value=(self.quick_result(), "execution-thread")), mock.patch.object(
            server, "run_review", return_value={"verdict": "pass", "summary": "Passed", "findings": []}
        ) as review:
            server.execution_job(task_id, "")
        task = server.get_task_copy(task_id)

        self.assertEqual(task["execution"]["roundChangedFiles"], [])
        self.assertEqual(review.call_args.kwargs["changed_files"], ["owned.cs"])
        self.assertEqual(task["stage"], "verify")
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])

    def test_still_running_process_is_not_given_ownership(self):
        task_id = self.seed_execution_task()
        task = self.interrupt(
            task_id, {"owned.cs": "class Unfinished {}\n"}, process=mock.Mock(poll=mock.Mock(return_value=None)),
        )
        self.assertEqual(task["execution"]["taskChangedFiles"], [])
        self.assertFalse(task["execution"].get("taskChangedFileFingerprints"))

    def test_semantically_invalid_result_preserves_writes_without_advancing_gates(self):
        (self.repo / "foreign.cs").write_text("class Existing {}\n", encoding="utf-8")
        task_id = self.seed_execution_task()
        previous = self.quick_result()
        previous.update({"outcome": "partial", "blockers": ["真实待修问题"]})
        server.TASKS[task_id]["execution"]["result"] = previous
        invalid = self.quick_result()
        invalid["issues"] = [{"id": "DEVICE-PENDING", "status": "pending_verification", "finding": "设备验收待执行",
                              "evidence": [], "next_action": "执行必要设备用例"}]

        def implementation(*_args, **_kwargs):
            (self.repo / "owned.cs").write_text("class Feature {}\n", encoding="utf-8")
            (self.repo / "foreign.cs").write_text("class Mixed {}\n", encoding="utf-8")
            self.write_receipt(task_id, ["owned.cs", "foreign.cs"])
            return invalid, "execution-thread"

        with mock.patch.object(server, "run_implementation", side_effect=implementation), mock.patch.object(server, "run_review") as review:
            with self.assertRaisesRegex(server.WorkflowError, "实施问题记录无效"):
                server.execution_job(task_id, "")
        review.assert_not_called()
        task = server.get_task_copy(task_id)
        self.assertEqual(task["execution"]["taskChangedFiles"], ["owned.cs"])
        self.assertEqual(task["execution"]["taskMixedChangedFiles"], ["foreign.cs"])
        self.assertEqual(task["execution"]["taskChangedFileFingerprints"], {"owned.cs": server.worktree_change_snapshot(self.repo)["owned.cs"]})
        self.assertEqual(task["execution"]["result"]["blockers"], ["真实待修问题"])
        self.assertEqual(task["stage"], "execute")
        self.assertNotEqual(task["execution"]["status"], "complete")
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        persisted = json.loads(server.task_file(task_id).read_text(encoding="utf-8"))
        self.assertEqual(persisted["execution"]["taskChangedFileFingerprints"], task["execution"]["taskChangedFileFingerprints"])

    def test_successful_retry_updates_owned_fingerprint_only_once(self):
        task_id = self.seed_execution_task()
        self.interrupt(task_id, {"owned.cs": "class FirstAttempt {}\n"})

        def implementation(*_args, **_kwargs):
            (self.repo / "owned.cs").write_text("class CompletedFeature {}\n", encoding="utf-8")
            self.write_receipt(task_id, ["owned.cs"])
            return self.quick_result(), "execution-thread"

        with mock.patch.object(server, "run_implementation", side_effect=implementation), mock.patch.object(
            server, "run_review", return_value={"verdict": "pass", "summary": "Passed", "findings": []}
        ) as review:
            server.execution_job(task_id, "")
        task = server.get_task_copy(task_id)
        self.assertEqual(task["execution"]["taskChangedFiles"], ["owned.cs"])
        self.assertEqual(task["execution"]["taskMixedChangedFiles"], [])
        self.assertEqual(task["execution"]["taskChangedFileFingerprints"], server.worktree_change_snapshot(self.repo))
        self.assertEqual(review.call_args.kwargs["changed_files"], ["owned.cs"])
        self.assertEqual(task["stage"], "verify")
        self.assertFalse(task["verification"]["approved"])

    def test_changed_worktree_identity_is_not_given_ownership(self):
        task_id = self.seed_execution_task()

        def implementation(*_args, **_kwargs):
            (self.repo / "owned.cs").write_text("class Feature {}\n", encoding="utf-8")
            server.TASKS[task_id]["worktree"]["path"] = str(self.root / "other-worktree")
            raise server.WorkflowError("用户已停止当前任务。")

        with mock.patch.object(server, "run_implementation", side_effect=implementation):
            with self.assertRaisesRegex(server.WorkflowError, "用户已停止"):
                server.execution_job(task_id, "")
        self.assertEqual(server.TASKS[task_id]["execution"]["taskChangedFiles"], [])

    def test_snapshot_error_does_not_mask_the_original_failure(self):
        task_id = self.seed_execution_task()
        original = server.WorkflowError("真实执行失败")
        with mock.patch.object(server, "worktree_change_snapshot", side_effect=[{}, {"owned.cs": "observed-before-snapshot-failure"}, OSError("snapshot unavailable")]):
            task = self.interrupt(task_id, {"owned.cs": "class Feature {}\n"}, error=original)
        self.assertEqual(task["execution"]["taskChangedFiles"], [])
        self.assertTrue(any("文件归属未能保存" in entry["message"] for entry in task["execution"]["logs"]))


if __name__ == "__main__":
    unittest.main()
