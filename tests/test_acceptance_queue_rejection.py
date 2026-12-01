"""Rejected scheduling must not turn an acceptance repair into full execution.

The real HTTP handler, task persistence and worker lifecycle run against an
isolated Git fixture. Only model replies and the global process lease are mocked.
"""
import contextlib
import copy
import json
from pathlib import Path
import unittest
from unittest import mock

import test_continuous_acceptance_fix as acceptance
import test_recovery_choices_flow as http_fixture


server = acceptance.server


class AcceptanceQueueRejectionTests(unittest.TestCase):
    for _name in (
        "setUp", "tearDown", "seed_execution_task", "quick_result", "write",
        "seed_log_baseline", "failed_log_result", "paired_failed_result",
        "assert_failed_unchanged", "seed_case", "implementation_result",
        "classification", "services", "drain", "old_log", "own_log",
        "code_path", "scanner_path", "feedback_image_payload", "seed_acceptance",
        "repair_result", "feedback",
    ):
        locals()[_name] = getattr(acceptance.ContinuousAcceptanceFixTests, _name)
    log_text = staticmethod(acceptance.ContinuousAcceptanceFixTests.log_text)
    post = http_fixture.RecoveryChoicesFlowTests.post

    def reject_once(self, mode, reason):
        task_id, original, _ = self.seed_acceptance(mode)
        with server.mutate_task(task_id) as task:
            server.blocker_recovery.record_user_input(
                task, source="execution", note="Previously confirmed scope",
                created_at="2026-11-20T10:00:00+08:00")
        payload = {"feedback": self.feedback, "mode": mode, "checks": [False, True],
                   "images": [self.feedback_image_payload()]}
        before = copy.deepcopy(server.TASKS[task_id])
        persisted = server.task_file(task_id).read_bytes()
        owner_id = "00000000-0000-0000-0000-000000000099"
        if reason == "checkout":
            owner = copy.deepcopy(before)
            owner.update(id=owner_id, activeJob="execution")
            server.TASKS[owner_id] = owner
        elif reason == "shutdown":
            server.SERVER_SHUTTING_DOWN.set()
        prepare = server.prepare_execution_request

        def stop_after_prepare(*args, **kwargs):
            result = prepare(*args, **kwargs)
            server.SERVER_SHUTTING_DOWN.set()
            return result

        race = (mock.patch.object(server, "prepare_execution_request", side_effect=stop_after_prepare)
                if reason == "late_shutdown" else contextlib.nullcontext())
        try:
            with self.services(implementation=AssertionError("Rejected request cannot implement"),
                    classification=AssertionError("Rejected request cannot classify"),
                    review=AssertionError("Rejected request cannot review")) as calls, race:
                response = self.post(task_id, payload)
            response.send_json.assert_not_called()
            response.send_error_json.assert_called_once()
            self.assertIn("同一个 Worktree" if reason == "checkout" else "服务正在停止",
                          response.send_error_json.call_args.args[0])
            for key in ("standard", "fast", "model", "review"):
                calls[key].assert_not_called()
        finally:
            server.SERVER_SHUTTING_DOWN.clear()
            server.TASKS.pop(owner_id, None)
        # Includes stage, original report, old Review, checked cases, user-input
        # history, feedback and automatic-recovery generation, not just status.
        if reason == "late_shutdown":
            # A rollback may update its save time; all business state must be
            # restored in memory and on disk before accepting another request.
            business = lambda task: {key: value for key, value in task.items() if key != "updatedAt"}
            self.assertEqual(business(server.TASKS[task_id]), business(before))
            self.assertEqual(business(json.loads(server.task_file(task_id).read_bytes())),
                             business(json.loads(persisted)))
        else:
            self.assertEqual(server.TASKS[task_id], before)
            self.assertEqual(server.task_file(task_id).read_bytes(), persisted)
        return task_id, original, payload, before

    def assert_retry_stays_targeted(self, mode, reason):
        task_id, original, payload, before = self.reject_once(mode, reason)
        phases, attachments = [], []

        def implement(*args, **kwargs):
            live = server.get_task_copy(task_id)
            self.assertEqual(live["stage"], "execute")
            self.assertEqual(live["execution"]["mode"], "acceptance_fix")
            self.assertEqual(live["verification"]["checks"], [False, True])
            prompt = args[2] if mode == "fast" else args[1]
            self.assertIn("这是人工验收后的定向返修", prompt)
            self.assertIn(self.feedback, prompt)
            attachments.extend(copy.deepcopy(kwargs["attachments"]))
            self.assertEqual(len(attachments), 1)
            self.assertEqual(attachments[0]["name"], payload["images"][0]["name"])
            self.assertTrue(Path(attachments[0]["path"]).is_file())
            phases.append("implementation")
            self.write(self.code_path, "class Feature { public bool TimerResumed => true; }\n")
            return self.repair_result(original), "targeted-acceptance-repair"

        def review(*_args, **_kwargs):
            phases.append("review")
            self.assertFalse(server.get_task_copy(task_id)["verification"]["approved"])
            return {"verdict": "pass", "findings": []}

        with self.services(implementation=implement,
                classification=AssertionError("Completed repair needs no unrelated recheck"), review=review) as calls:
            response = self.post(task_id, payload)
            response.send_error_json.assert_not_called()
            response.send_json.assert_called_once()
            self.drain(calls)
        self.assertEqual(phases, ["implementation", "review"])
        calls["fast" if mode == "fast" else "standard"].assert_called_once()
        calls["standard" if mode == "fast" else "fast"].assert_not_called()
        calls["review"].assert_called_once()
        live = server.get_task_copy(task_id)
        self.assertEqual(live["stage"], "verify")
        self.assertEqual(live["execution"]["status"], "complete")
        self.assertEqual(live["execution"]["review"]["verdict"], "pass")
        self.assertEqual(live["execution"]["attachments"], attachments)
        self.assertEqual(live["execution"]["feedback"], self.feedback)
        self.assertEqual(live["verification"]["checks"], [False, True])
        self.assertFalse(live["verification"]["approved"])
        self.assertFalse(live["git"]["committed"])
        self.assertEqual(live["execution"]["result"]["manual_cases"][1], original["manual_cases"][1])
        inputs = live["userInputHistory"]
        self.assertEqual(inputs[:-1], before["userInputHistory"])
        self.assertEqual(inputs[-1]["note"], self.feedback)

    def test_worktree_conflict_preserves_acceptance_then_retries_in_both_modes(self):
        for mode in ("standard", "fast"):
            with self.subTest(mode=mode):
                self.assert_retry_stays_targeted(mode, "checkout")

    def test_shutdown_rejection_preserves_acceptance_then_retries_in_both_modes(self):
        for mode in ("standard", "fast"):
            with self.subTest(mode=mode):
                self.assert_retry_stays_targeted(mode, "shutdown")

    def test_shutdown_after_prepare_rolls_back_acceptance_before_retry(self):
        for mode in ("standard", "fast"):
            with self.subTest(mode=mode):
                self.assert_retry_stays_targeted(mode, "late_shutdown")

    def test_retry_can_still_be_cancelled_before_worker_start(self):
        for mode in ("standard", "fast"):
            with self.subTest(mode=mode):
                server.CANCEL_REQUESTED.clear()
                task_id, original, payload, _ = self.reject_once(mode, "checkout")

                def cancel_before_slot(*_args):
                    server.cancel_task(task_id)
                    return contextlib.nullcontext()

                with self.services(implementation=AssertionError("Cancelled repair cannot implement"),
                        classification=AssertionError("Cancelled repair cannot classify"),
                        review=AssertionError("Cancelled repair cannot review")) as calls, \
                        mock.patch.object(server, "global_job_slot", side_effect=cancel_before_slot):
                    response = self.post(task_id, payload)
                    response.send_error_json.assert_not_called()
                    self.drain(calls)
                for key in ("standard", "fast", "model", "review"):
                    calls[key].assert_not_called()
                live = server.get_task_copy(task_id)
                self.assertEqual(live["execution"]["result"], original)
                self.assertEqual(live["execution"]["mode"], "acceptance_fix")
                self.assertEqual(live["execution"]["feedback"], self.feedback)
                self.assertEqual(len(live["execution"]["attachments"]), 1)
                self.assertEqual(live["verification"]["checks"], [False, True])
                self.assertEqual(live["execution"]["automaticRecovery"]["status"], "paused")
                self.assertFalse(live["verification"]["approved"])
                self.assertFalse(live["git"]["committed"])


if __name__ == "__main__":
    unittest.main()
