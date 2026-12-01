"""A repaired rejected-candidate file wakes classification, never a blind pass."""
import copy
import unittest
from unittest import mock

import test_review_retry_followup as fixture

server = fixture.server


class RejectedReviewWakeupTests(unittest.TestCase):
    for _name in ("setUp", "tearDown", "quick_result", "previous", "response", "prepare_panel", "start"):
        locals()[_name] = getattr(fixture.ReviewRetryFollowupTests, _name)

    def stop(self):
        execution = self.start()
        (self.repo / ".gitignore").write_text("late.cs\n")
        (self.repo / "late.cs").write_text("class Late { bool Ready => false; }\n")
        for attempt in range(2):
            error = server.ExecutionServiceError("Invalid Review JSON", code="structured_output")
            error.candidate_reports = ([{"source": "model", "report": {
                "findings": [{"title": "Late defect", "file": "late.cs", "line": 1}]}}] if attempt else [])
            with mock.patch.object(server, "run_codex_structured", side_effect=error), \
                    self.assertRaises(server.ExecutionServiceError):
                server.run_review(self.task_id, self.previous(), changed_files=["feature.cs"])
            server.schedule_execution_transport_retry(self.task, error)
        self.assertTrue(server.review_retry_progress.stopped(execution))
        self.assertEqual(server.recheck_rejections.pending_review_files(execution), ["late.cs"])
        return execution

    def test_ignored_candidate_edit_wakes_readonly_classification_after_two_samples(self):
        execution = self.stop()
        before = server.automatic_recovery_fingerprint(self.task)
        retry = server.review_retry_basis(self.task)
        (self.repo / "late.cs").write_text("class Late { bool Ready => true; }\n")
        self.assertNotEqual(server.automatic_recovery_fingerprint(self.task), before)
        self.assertEqual(server.review_retry_basis(self.task), retry, "Candidate churn cannot renew the retry budget")
        with mock.patch.object(server, "launch_job") as launch:
            server.poll_automatic_execution_recovery()
            launch.assert_not_called()
            server.poll_automatic_execution_recovery()
            launch.assert_called_once()
            with mock.patch.object(server, "run_automatic_execution_recovery") as classify, \
                    mock.patch.object(server, "execution_job") as review:
                launch.call_args.args[2]()
            classify.assert_called_once_with(self.task_id)
            review.assert_not_called()
        self.assertTrue(execution["recheckBlockers"])
        self.assertTrue(server.recheck_rejections.pending_checks(execution))
        self.assertFalse(self.task["verification"]["approved"])

    def test_pause_and_superseded_diagnostics_do_not_wake(self):
        execution = self.stop()
        baseline = copy.deepcopy(self.task)
        for variant in ("paused", "superseded"):
            with self.subTest(variant=variant):
                self.task = copy.deepcopy(baseline)
                server.TASKS[self.task_id] = self.task
                execution = self.task["execution"]
                (self.repo / "late.cs").write_text("before\n")
                if variant == "paused":
                    execution["automaticRecovery"].update(enabled=False, status="paused")
                else:
                    server.recheck_rejections.supersede(execution, at="now", run={"runId": "classification"})
                    self.assertEqual(server.recheck_rejections.pending_review_files(execution), [])
                execution["automaticRecovery"]["fingerprint"] = server.automatic_recovery_fingerprint(self.task)
                (self.repo / "late.cs").write_text("after\n")
                with mock.patch.object(server, "launch_job") as launch:
                    server.poll_automatic_execution_recovery()
                    server.poll_automatic_execution_recovery()
                launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
