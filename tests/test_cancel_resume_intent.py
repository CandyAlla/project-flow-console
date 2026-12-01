"""Cancellation preserves the next explicit retry's scope across HTTP/worker hops."""
import contextlib
import copy
import unittest
from unittest import mock

import test_continuous_acceptance_fix as acceptance
import test_review_retry_followup as review
import test_review_recovery_ui as ui_fixture

server = review.server


def post_execute(task_id, mode):
    handler = server.WorkflowHandler.__new__(server.WorkflowHandler)
    handler.host_allowed = lambda: True
    handler.token_allowed = lambda: True
    handler.path = f"/api/tasks/{task_id}/execute"
    handler.read_json = lambda: {"feedback": "", "resetSession": False, "mode": mode}
    handler.send_json = mock.Mock()
    handler.send_error_json = mock.Mock()
    handler.do_POST()
    handler.send_error_json.assert_not_called()
    handler.send_json.assert_called_once()


class CancelReviewTests(unittest.TestCase):
    for _name in ("setUp", "tearDown", "quick_result", "previous", "response",
                  "prepare_panel", "start", "stop_schema_review"):
        locals()[_name] = getattr(review.ReviewRetryFollowupTests, _name)

    def drain(self):
        for thread in list(server.ACTIVE_THREADS.values()):
            thread.join(30)
            self.assertFalse(thread.is_alive())

    def check_cancelled_review(self, mode):
        with self.subTest(mode=mode):
            execution = self.stop_schema_review()
            execution["previousReview"] = self.previous()

            def cancelled(*_args, **_kwargs):
                server.cancel_task(self.task_id)
                server.cancel_task(self.task_id)  # repeated stop must not replace the saved phase
                raise server.WorkflowError("Cancelled model call")

            with mock.patch.object(server, "global_job_slot", side_effect=lambda *_a: contextlib.nullcontext()), \
                    mock.patch.object(server, "run_codex_structured", side_effect=cancelled), \
                    mock.patch.object(server, "run_implementation", side_effect=AssertionError("Review must not edit")), \
                    mock.patch.object(server.traceback, "print_exc"):
                post_execute(self.task_id, mode)
                self.drain()
            self.assertEqual(execution["phase"], "stopping")
            self.assertEqual(execution["cancelledFromPhase"], "review")
            self.assertEqual(execution["automaticRecovery"]["status"], "paused")
            self.assertIsNone(server.recovery_choices.derive(self.task))
            with mock.patch.object(server, "launch_job") as launch:
                server.poll_automatic_execution_recovery()
                server.run_automatic_execution_recovery(self.task_id)
            launch.assert_not_called()

            def resumed(*args, **_kwargs):
                self.assertEqual(args[5], "review")
                return self.response(), "resumed-independent-review"

            with mock.patch.object(server, "global_job_slot", side_effect=lambda *_a: contextlib.nullcontext()), \
                    mock.patch.object(server, "run_codex_structured", side_effect=resumed) as model, \
                    mock.patch.object(server, "run_implementation", side_effect=AssertionError("No repeat implementation")), \
                    mock.patch.object(server, "run_app_server_structured", side_effect=AssertionError("No fast edit")):
                post_execute(self.task_id, mode)
                self.drain()
            model.assert_called_once()
            self.assertEqual(execution["status"], "complete")
            self.assertEqual(self.task["stage"], "verify")
            self.assertNotIn("cancelledFromPhase", execution)
            self.assertFalse(self.task["verification"]["approved"])

    def test_cancelled_review_stays_review_only_for_standard_continue(self):
        self.check_cancelled_review("standard")

    def test_cancelled_review_stays_review_only_for_fast_continue(self):
        self.check_cancelled_review("fast")

    def test_unknown_legacy_stop_is_not_invented_as_a_review_receipt(self):
        execution = self.start()
        execution.update(status="interrupted", phase="stopping")
        self.assertFalse(server.should_retry_review_only(self.task, "", False))
        execution["cancelledFromPhase"] = "implementation"
        self.assertFalse(server.should_retry_review_only(self.task, "", False))

    def test_old_stopping_acceptance_task_keeps_its_explicit_repair_scope(self):
        execution = {"phase": "stopping", "status": "interrupted", "mode": "acceptance_fix"}
        self.assertTrue(server.should_continue_acceptance_fix(execution))
        self.assertFalse(server.should_continue_acceptance_fix(execution, reset_session=True))
        self.assertFalse(server.should_continue_acceptance_fix({**execution, "mode": "standard"}))

    def test_queued_feedback_repair_does_not_inherit_previous_review_phase(self):
        execution = self.stop_schema_review()
        server.prepare_execution_request(self.task_id, False, feedback="Repair the additional reported behavior")

        def cancelled_before_start(*_args):
            server.cancel_task(self.task_id)
            return contextlib.nullcontext()

        with mock.patch.object(server, "global_job_slot", side_effect=cancelled_before_start), \
                mock.patch.object(server.traceback, "print_exc"):
            server.launch_job(self.task_id, "execution", lambda: self.fail("Cancelled queue must not run"))
            self.drain()
        self.assertEqual(execution["cancelledFromPhase"], "implementation")
        self.assertNotIn("queuedExecutionPhase", execution)
        self.assertFalse(server.should_retry_review_only(self.task, "", False))


class CancelAcceptanceRepairTests(unittest.TestCase):
    for _name in ("setUp", "tearDown", "seed_execution_task", "quick_result", "write",
                  "seed_log_baseline", "failed_log_result", "paired_failed_result",
                  "assert_failed_unchanged", "seed_case", "implementation_result",
                  "classification", "services", "drain", "old_log", "own_log",
                  "code_path", "scanner_path", "feedback_image_payload", "feedback",
                  "seed_acceptance", "prepare_repair", "launch_repair", "repair_result"):
        locals()[_name] = getattr(acceptance.ContinuousAcceptanceFixTests, _name)
    log_text = staticmethod(acceptance.ContinuousAcceptanceFixTests.log_text)

    def test_cancelled_acceptance_repair_keeps_feedback_images_and_manual_checks(self):
        for mode in ("standard", "fast"):
            for phase in ("queued", "implementation", "review"):
                with self.subTest(mode=mode, phase=phase):
                    task_id, original, attachments = self.seed_acceptance(mode)
                    result = self.repair_result(original)
                    self.prepare_repair(task_id, mode, attachments)

                    def stop():
                        server.cancel_task(task_id)
                        raise server.WorkflowError("Cancelled fixture call")

                    def implement(*_args, **_kwargs):
                        if phase == "implementation":
                            stop()
                        return copy.deepcopy(result), "repair-before-cancel"

                    def queued_stop(*_args):
                        server.cancel_task(task_id)
                        return contextlib.nullcontext()

                    queued = (mock.patch.object(server, "global_job_slot", side_effect=queued_stop)
                              if phase == "queued" else contextlib.nullcontext())

                    with self.services(implementation=implement, classification=AssertionError("No classification"),
                                       review=lambda *_a, **_kw: stop()) as calls, queued:
                        self.launch_repair(task_id, mode, attachments, calls)
                    task = server.get_task_copy(task_id)
                    self.assertEqual(task["execution"]["phase"], "stopping")
                    self.assertEqual(task["execution"]["cancelledFromPhase"], "implementation" if phase == "queued" else phase)
                    self.assertEqual(task["verification"]["checks"], [False, True])

                    def resume_implementation(*args, **kwargs):
                        prompt = args[2] if mode == "fast" else args[1]
                        self.assertIn(self.feedback, prompt)
                        self.assertEqual(kwargs["attachments"], attachments)
                        current = server.get_task_copy(task_id)
                        self.assertEqual(current["execution"]["mode"], "acceptance_fix")
                        self.assertEqual(current["verification"]["checks"], [False, True])
                        return copy.deepcopy(result), "resumed-repair"

                    def resume_review(*_args, **kwargs):
                        self.assertEqual(kwargs["acceptance_feedback"], self.feedback)
                        return {"verdict": "pass", "findings": []}

                    with self.services(implementation=resume_implementation,
                                       classification=AssertionError("No classification"), review=resume_review) as calls:
                        post_execute(task_id, mode)
                        self.drain(calls)
                    self.assertEqual(calls["standard"].call_count + calls["fast"].call_count, int(phase != "review"))
                    calls["review"].assert_called_once()
                    task = server.get_task_copy(task_id)
                    self.assertEqual(task["execution"]["status"], "complete", task["execution"].get("error"))
                    self.assertEqual(task["execution"]["feedback"], self.feedback)
                    self.assertEqual(task["execution"]["attachments"], attachments)
                    self.assertEqual(task["verification"]["checks"], [False, True])
                    self.assertFalse(task["verification"]["approved"])


class CancelReviewUiTests(unittest.TestCase):
    evaluate = ui_fixture.ReviewRecoveryUiTests.evaluate
    task = ui_fixture.ReviewRecoveryUiTests.task
    run_ui = ui_fixture.ReviewRecoveryUiTests.run_ui

    @classmethod
    def setUpClass(cls):
        ui_fixture.ReviewRecoveryUiTests.setUpClass()
        cls.functions = ui_fixture.ReviewRecoveryUiTests.functions

    def test_cancelled_review_keeps_review_button_and_standard_dispatch(self):
        for stage in ("execute", "bugfix"):
            task = self.task(stage)
            execution = task["execution"]
            execution.update(status="interrupted", phase="stopping", cancelledFromPhase="review",
                             reviewBindingErrors=[], reviewRetryProgress={"stopped": False})
            execution["automaticRecovery"].update(enabled=False, status="paused")
            execution["recoveryChoices"] = server.recovery_choices.derive(task)
            self.assertIsNone(execution["recoveryChoices"])
            result = self.run_ui("(() => { const html = task.stage === 'bugfix' ? renderBugfix() : renderExecute(); return executePlan('').then(() => ({html, requests})); })()",
                                 task, ui={"executionMode": "fast"})
            self.assertIn("重试", result["html"])
            self.assertEqual(result["requests"][0]["payload"]["mode"], "standard")


if __name__ == "__main__":
    unittest.main()
