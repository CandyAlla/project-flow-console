from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_controller as controller


server = controller.server


class AcceptanceFixResumeTests(unittest.TestCase):
    setUp = controller.ControllerTests.setUp
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task
    quick_result = controller.ControllerTests.quick_result

    def seed_unfinished_repair(self, status: str = "error") -> str:
        task_id = self.seed_execution_task()
        previous = self.quick_result()
        previous["manual_cases"] = [{"title": "问题复验"}, {"title": "已通过的其他功能"}]
        with server.mutate_task(task_id) as task:
            task["sessions"]["execution"] = "interrupted-repair-thread"
            task["execution"].update({
                "status": status, "phase": "implementation", "mode": "acceptance_fix",
                "feedback": "67关老用户在 DebugPanel 没有分组",
                "threadId": "interrupted-repair-thread", "completionBlockers": [],
                # A first timeout can retain the pre-repair implementation result.
                "result": previous, "review": None,
                "error": "人工验收返修超过 8 分钟，已自动停止",
            })
            task["verification"] = {"approved": False, "checks": [False, True], "note": "", "revision": 3}
        return task_id

    def run_partial_worker(self, task_id: str, mode: str, feedback: str = ""):
        payload = self.quick_result()
        payload.update({
            "outcome": "partial", "blockers": ["仍需原存档诊断"],
            "changed_files": [], "manual_cases": [{"title": "问题复验"}],
        })
        with mock.patch.object(server, "run_implementation", return_value=(copy.deepcopy(payload), None)) as standard, \
                mock.patch.object(server, "run_app_server_structured", return_value=(copy.deepcopy(payload), "quick-thread")) as quick, \
                mock.patch.object(server, "run_review") as review:
            (server.execution_job if mode == "standard" else server.quick_execution_job)(task_id, feedback)
        review.assert_not_called()
        task = server.get_task_copy(task_id)
        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["status"], "needs_attention")
        self.assertIn("仍需原存档诊断", task["execution"]["completionBlockers"])
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        worker = standard if mode == "standard" else quick
        worker.assert_called_once()
        return task, worker.call_args

    def test_first_timeout_and_interruption_keep_repair_scope_after_queueing(self) -> None:
        for mode in ("standard", "fast"):
            for status in ("error", "interrupted", "partial"):
                with self.subTest(mode=mode, status=status):
                    task_id = self.seed_unfinished_repair(status)
                    server.prepare_execution_request(task_id, False, flow_mode=mode)
                    prepared = server.get_task_copy(task_id)
                    self.assertEqual(prepared["verification"]["checks"], [False, True])
                    self.assertEqual(prepared["execution"]["completionBlockers"], [])
                    # Match launch_job: the worker never sees the original error status.
                    server.TASKS[task_id]["execution"]["status"] = "queued"

                    task, call = self.run_partial_worker(task_id, mode)

                    self.assertEqual(task["execution"]["mode"], "acceptance_fix")
                    self.assertEqual(task["execution"]["feedback"], "67关老用户在 DebugPanel 没有分组")
                    prompt = call.args[1] if mode == "standard" else call.args[2]
                    self.assertIn("这是人工验收后的定向返修", prompt)
                    self.assertIn("67关老用户在 DebugPanel 没有分组", prompt)
                    self.assertIn("只处理本轮反馈及其直接回归", prompt)
                    self.assertEqual(task["verification"]["checks"], [False, True])
                    if mode == "standard":
                        self.assertIsNone(call.args[2])
                        self.assertEqual(call.kwargs["output_schema"], server.SCHEMA_ROOT / "acceptance-fix.schema.json")
                    else:
                        self.assertEqual(call.args[4], server.SCHEMA_ROOT / "acceptance-fix.schema.json")

    def test_interrupted_review_keeps_repair_scope_when_restarting_implementation(self) -> None:
        for mode, feedback in (
            ("standard", "继续修复分组显示，新增日志已确认"),
            ("fast", ""),
            ("fast", "继续修复分组显示，新增日志已确认"),
        ):
            for status in ("error", "interrupted"):
                with self.subTest(mode=mode, status=status, feedback=feedback):
                    task_id = self.seed_unfinished_repair(status)
                    server.TASKS[task_id]["execution"]["phase"] = "review"
                    # These API paths restart the targeted repair; only an empty
                    # standard retry would select the review-only branch.
                    retry_review_only = mode == "standard" and server.should_retry_review_only(
                        server.get_task_copy(task_id), feedback, False,
                    )
                    self.assertFalse(retry_review_only)
                    server.prepare_execution_request(task_id, False, feedback=feedback, flow_mode=mode)
                    self.assertEqual(server.get_task_copy(task_id)["verification"]["checks"], [False, True])
                    server.TASKS[task_id]["execution"]["status"] = "queued"

                    task, call = self.run_partial_worker(task_id, mode, feedback)

                    expected_feedback = feedback or "67关老用户在 DebugPanel 没有分组"
                    self.assertEqual(task["execution"]["mode"], "acceptance_fix")
                    self.assertEqual(task["execution"]["feedback"], expected_feedback)
                    self.assertEqual(task["verification"]["checks"], [False, True])
                    prompt = call.args[1] if mode == "standard" else call.args[2]
                    self.assertIn("这是人工验收后的定向返修", prompt)
                    self.assertIn(expected_feedback, prompt)
                    if mode == "standard":
                        self.assertIsNone(call.args[2])
                        self.assertEqual(call.kwargs["output_schema"], server.SCHEMA_ROOT / "acceptance-fix.schema.json")
                    else:
                        self.assertEqual(call.args[4], server.SCHEMA_ROOT / "acceptance-fix.schema.json")

    def test_completed_and_explicitly_reset_repairs_do_not_inherit_old_scope(self) -> None:
        for mode in ("standard", "fast"):
            for reset in (False, True):
                with self.subTest(mode=mode, reset=reset):
                    task_id = self.seed_unfinished_repair()
                    if not reset:
                        server.TASKS[task_id]["execution"].update({"status": "complete", "phase": "complete"})
                    server.prepare_execution_request(task_id, reset, flow_mode=mode)
                    server.TASKS[task_id]["execution"]["status"] = "queued"

                    task, call = self.run_partial_worker(task_id, mode)

                    self.assertEqual(task["execution"]["mode"], "standard")
                    prompt = call.args[1] if mode == "standard" else call.args[2]
                    self.assertNotIn("这是人工验收后的定向返修", prompt)
                    if mode == "standard":
                        self.assertNotIn("output_schema", call.kwargs)
                    else:
                        self.assertEqual(call.args[4], server.SCHEMA_ROOT / "execution.schema.json")

    def test_continuation_requires_unfinished_repair_intent(self) -> None:
        base = {"mode": "acceptance_fix", "status": "error", "phase": "implementation", "completionBlockers": []}
        self.assertTrue(server.should_continue_acceptance_fix(base))
        for changes in (
            {"mode": "standard"}, {"mode": "bugfix"}, {"phase": "complete"}, {"status": "idle"},
            {"status": "complete", "completionBlockers": ["stale"], "review": {"verdict": "needs_fix"}},
        ):
            with self.subTest(changes=changes):
                self.assertFalse(server.should_continue_acceptance_fix({**base, **changes}))
        self.assertFalse(server.should_continue_acceptance_fix(base, reset_session=True))


if __name__ == "__main__":
    unittest.main()
