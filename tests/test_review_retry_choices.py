"""A retained needs-fix report must not turn malformed Review retry into repair."""
import copy
import unittest
from unittest import mock

import test_review_retry_followup as fixtures
import test_review_recovery_ui as ui_fixtures

server = fixtures.server


class ReviewRetryChoicesTests(unittest.TestCase):
    for _name in ("setUp", "tearDown", "quick_result", "previous", "response",
                  "prepare_panel", "start", "stop_schema_review", "post_execute", "assert_readonly_call"):
        locals()[_name] = getattr(fixtures.ReviewRetryFollowupTests, _name)

    def test_retained_needs_fix_uses_review_entry_and_rejects_obsolete_repair_choice(self):
        execution = self.stop_schema_review()
        execution["previousReview"] = self.previous()
        legacy = copy.deepcopy(self.task)
        legacy["execution"].pop("reviewRetryProgress")
        old_choice = server.recovery_choices.derive(legacy)
        self.assertEqual(old_choice["context"], "review")
        before = copy.deepcopy(self.task)
        self.assertIsNone(server.get_task_copy(self.task_id)["execution"].get("recoveryChoices"))
        with mock.patch.object(server, "launch_job") as launch, self.assertRaises(server.WorkflowError):
            server.start_execution_recovery(self.task_id,
                {"id": "repair", "revision": old_choice["revision"]}, "")
        launch.assert_not_called()
        self.assertEqual(self.task, before)

        def model(*args, **_kwargs):
            self.assert_readonly_call(args, "review")
            return self.response(), "review-only"

        with mock.patch.object(server, "launch_job") as launch:
            self.post_execute("fast")
            with mock.patch.object(server, "run_codex_structured", side_effect=model) as review, \
                    mock.patch.object(server, "run_implementation", side_effect=AssertionError("No implementation")), \
                    mock.patch.object(server, "run_app_server_structured", side_effect=AssertionError("No fast implementation")):
                launch.call_args.args[2]()
        review.assert_called_once()
        self.assertEqual(self.task["stage"], "verify")
        self.assertFalse(self.task["verification"]["approved"])

    def test_valid_needs_fix_keeps_repair_choices(self):
        execution = self.start()
        execution.update(status="needs_attention", review=self.previous(), reviewRetryProgress={"stopped": False})
        view = server.recovery_choices.derive(self.task)
        self.assertEqual(view["context"], "review")
        self.assertIn("repair", [item["id"] for item in view["options"]])


class ReviewRetryChoicesUiTests(unittest.TestCase):
    evaluate = ui_fixtures.ReviewRecoveryUiTests.evaluate
    task = ui_fixtures.ReviewRecoveryUiTests.task
    run_ui = ui_fixtures.ReviewRecoveryUiTests.run_ui

    @classmethod
    def setUpClass(cls):
        ui_fixtures.ReviewRecoveryUiTests.setUpClass()
        cls.functions = ui_fixtures.ReviewRecoveryUiTests.functions

    def test_stopped_old_needs_fix_shows_review_retry_in_execution_and_bugfix(self):
        for stage in ("execute", "bugfix"):
            with self.subTest(stage=stage):
                task = self.task(stage)
                execution = task["execution"]
                execution.update(status="needs_attention", reviewBindingErrors=[],
                    reviewRetryProgress={"stopped": True}, previousReview=execution.pop("review"))
                execution["automaticRecovery"].update(status="waiting_for_change", stopReason="review_no_progress")
                execution["recoveryChoices"] = server.recovery_choices.derive(task)
                self.assertIsNone(execution["recoveryChoices"])
                result = self.run_ui("(() => { const html = task.stage === 'bugfix' ? renderBugfix() : renderExecute(); return executePlan('').then(() => ({html, requests})); })()",
                                     task, ui={"executionMode": "fast"})
                self.assertIn("按当前规则重新审查</button>", result["html"])
                self.assertNotIn('id="submitExecutionRecoveryChoice"', result["html"])
                self.assertIn("首装判断缺失", result["html"])
                self.assertEqual(result["requests"][0]["payload"]["mode"], "standard")


if __name__ == "__main__":
    unittest.main()
