"""Regressions for manual retry routing and otherwise hidden finding inputs.

Run the real HTTP execute branch, worker and observer against isolated Git/task
fixtures. Model output and the asynchronous queue boundary are the only doubles.
"""
import copy
import unittest
from unittest import mock

import test_controller as controller
import test_review_retry_progress as fixtures


server = fixtures.server


class ReviewRetryFollowupTests(unittest.TestCase):
    tearDown = fixtures.ReviewRetryFlowTests.tearDown
    quick_result = fixtures.ReviewRetryFlowTests.quick_result
    previous = fixtures.ReviewRetryFlowTests.previous
    response = fixtures.ReviewRetryFlowTests.response
    prepare_panel = fixtures.ReviewRetryFlowTests.prepare_panel
    start = fixtures.ReviewRetryFlowTests.start

    def setUp(self):
        fixtures.ReviewRetryFlowTests.setUp(self)
        server.AUTO_RECOVERY_OBSERVATIONS.clear()
        self.addCleanup(server.AUTO_RECOVERY_OBSERVATIONS.clear)

    def stop_schema_review(self, *, negative=False):
        execution = self.start()
        for attempt in range(2):
            error = server.ExecutionServiceError("Invalid Review JSON", code="structured_output")
            error.candidate_reports = ([{"source": "rejected-review", "report": {
                "findings": [{"title": "New negative in rejected report", "file": "panel.cs", "line": 1}]
            }}] if negative and attempt == 1 else [])
            with mock.patch.object(server, "run_codex_structured", side_effect=error), \
                    self.assertRaises(server.ExecutionServiceError):
                server.run_review(self.task_id, self.previous(), changed_files=["feature.cs"])
            self.assertTrue(server.schedule_execution_transport_retry(self.task, error))
        self.assertTrue(execution["reviewRetryProgress"]["stopped"])
        self.assertEqual(execution["automaticRecovery"]["status"], "waiting_for_change")
        self.assertEqual(execution["phase"], "review")
        return execution

    def post_execute(self, mode):
        handler = server.WorkflowHandler.__new__(server.WorkflowHandler)
        handler.host_allowed = lambda: True
        handler.token_allowed = lambda: True
        handler.path = f"/api/tasks/{self.task_id}/execute"
        handler.read_json = lambda: {"feedback": "", "resetSession": False, "mode": mode}
        handler.send_json = mock.Mock()
        handler.send_error_json = mock.Mock()
        handler.do_POST()
        handler.send_error_json.assert_not_called()
        handler.send_json.assert_called_once()
        return handler

    def assert_readonly_call(self, args, expected):
        self.assertEqual(args[5], expected)
        command = args[2]
        self.assertEqual(command[command.index("--sandbox") + 1], "read-only")

    def manual_retry(self, mode):
        execution = self.stop_schema_review()
        result = copy.deepcopy(execution["result"])
        source = server.worktree_change_snapshot(self.repo)

        def model(*args, **_kwargs):
            self.assert_readonly_call(args, "review")
            return self.response(), "independent-review-only"

        with mock.patch.object(server, "launch_job") as launch:
            self.post_execute(mode)
            launch.assert_called_once()
            with mock.patch.object(server, "run_codex_structured", side_effect=model) as review, \
                    mock.patch.object(server, "run_implementation", side_effect=AssertionError("Completed code must not be implemented again")) as implementation, \
                    mock.patch.object(server, "run_app_server_structured", side_effect=AssertionError("Fast selection must not replay implementation")) as fast:
                launch.call_args.args[2]()
        review.assert_called_once()
        implementation.assert_not_called()
        fast.assert_not_called()
        self.assertEqual(self.task["stage"], "verify")
        self.assertEqual(execution["review"]["verdict"], "pass")
        self.assertFalse(execution["reviewRetryProgress"]["stopped"])
        self.assertFalse(self.task["verification"]["approved"])
        self.assertFalse(self.task["git"]["committed"])
        self.assertEqual(server.worktree_change_snapshot(self.repo), source)
        self.assertEqual({key: execution["result"][key] for key in result}, result)

    def test_standard_http_retry_after_schema_stop_runs_only_review(self):
        self.manual_retry("standard")

    def test_fast_http_retry_after_schema_stop_runs_only_review(self):
        self.manual_retry("fast")

    def manual_negative_retry(self, mode):
        execution = self.stop_schema_review(negative=True)
        pending = server.recheck_rejections.pending_checks(execution)
        self.assertTrue(pending)
        prior_result = copy.deepcopy(execution["result"])

        def model(*args, **_kwargs):
            self.assert_readonly_call(args, "blockerRecheck")
            self.assertIn("New negative in rejected report", args[2][-1])
            report = {"can_continue": False, "summary": "Candidate negative needs current evidence",
                "verification": None,
                "checks": [{"id": item["id"], "status": "open", "finding": item["finding"],
                    "evidence": ["panel.cs:1 current source inspected; original observation remains unresolved"],
                    "next_action": "Obtain the missing original reproduction evidence"}
                    for item in execution["blockerRecheck"]["blockers"]]}
            if server.task_rules.current_digest(self.task):
                report["rule_contract_digest"] = server.task_rules.current_digest(self.task)
            return report, "readonly-negative-recheck"

        with mock.patch.object(server, "launch_job") as launch:
            self.post_execute(mode)
            launch.assert_called_once()
            with mock.patch.object(server, "run_codex_structured", side_effect=model) as recheck, \
                    mock.patch.object(server, "run_implementation", side_effect=AssertionError("Unverified negative cannot start implementation")) as implementation, \
                    mock.patch.object(server, "run_app_server_structured", side_effect=AssertionError("Unverified negative cannot start fast implementation")) as fast:
                launch.call_args.args[2]()
        recheck.assert_called_once()
        implementation.assert_not_called()
        fast.assert_not_called()
        self.assertEqual(execution["status"], "needs_attention")
        self.assertIn("New negative in rejected report", " ".join(
            item["finding"] for item in execution["recovery"]["issues"] if item["status"] == "open"))
        self.assertEqual(execution["result"], prior_result)
        self.assertFalse(self.task["verification"]["approved"])
        self.assertNotEqual(self.task["stage"], "verify")

    def test_standard_http_retry_rechecks_rejected_negatives_before_review(self):
        self.manual_negative_retry("standard")

    def test_fast_http_retry_rechecks_rejected_negatives_before_review(self):
        self.manual_negative_retry("fast")

    def publish_incomplete(self, *, previous=None, new_finding=None):
        def reply(*_args, **_kwargs):
            report = self.response("needs_review")
            if new_finding:
                report.update(verdict="needs_fix", findings=[copy.deepcopy(new_finding)])
            return report, "incomplete-review"
        with mock.patch.object(server, "run_codex_structured", side_effect=reply):
            report = server.run_review(self.task_id, previous if previous is not None else self.previous(),
                                       changed_files=["feature.cs"])
        self.task["execution"].update(review=report, status="needs_attention", phase="review",
            reviewStatus="complete", reviewBindingErrors=server.task_rules.review_binding(self.task, report))
        return report

    def hidden_finding_source(self, kind):
        self.start()
        if kind == "ignored":
            (self.repo / ".gitignore").write_text("panel.cs\n")
        else:
            controller.run(["git", "add", "panel.cs"], self.repo)
            controller.run(["git", "commit", "-m", "Fixture original finding file"], self.repo)
            controller.run(["git", "update-index", "--assume-unchanged", "panel.cs"], self.repo)
        self.publish_incomplete()
        self.publish_incomplete()
        self.assertTrue(server.hold_stalled_review(self.task_id))
        before = server.git_status(self.repo)["digest"]
        (self.repo / "panel.cs").write_text("class Panel { public bool ReadOnly => false; }\n")
        self.assertEqual(server.git_status(self.repo)["digest"], before,
                         "This regression requires a source edit hidden from Git status/diff")

    def assert_hidden_source_wakes_review(self, kind):
        self.hidden_finding_source(kind)
        with mock.patch.object(server, "launch_job") as launch:
            server.poll_automatic_execution_recovery()
            launch.assert_not_called()
            server.poll_automatic_execution_recovery()
            launch.assert_called_once()
            with mock.patch.object(server, "execution_job") as review:
                launch.call_args.args[2]()
            review.assert_called_once()
            self.assertTrue(review.call_args.kwargs["retry_review_only"])
        self.assertFalse(self.task["verification"]["approved"])
        self.assertFalse(self.task["git"]["committed"])

    def test_ignored_original_finding_edit_wakes_after_two_observations(self):
        self.assert_hidden_source_wakes_review("ignored")

    def test_assume_unchanged_original_finding_edit_wakes_after_two_observations(self):
        self.assert_hidden_source_wakes_review("assume_unchanged")

    def test_newly_reported_finding_paths_do_not_reset_the_retry_cycle(self):
        execution = self.start()
        (self.repo / ".gitignore").write_text("late*.cs\n")
        (self.repo / "late.cs").write_text("class Late {}\n")
        new = {**self.previous()["findings"][0], "title": "New report finding", "file": "late.cs"}
        first = self.publish_incomplete(new_finding=new)
        initial = copy.deepcopy(execution["reviewRetryProgress"])
        second = self.publish_incomplete(previous=first, new_finding={**new, "file": "late2.cs"})
        self.assertTrue(execution["reviewRetryProgress"]["stopped"])
        self.assertEqual(execution["reviewRetryProgress"]["basis"], initial["basis"])
        self.assertEqual(execution["reviewRetryProgress"]["progressScope"], initial["progressScope"])
        self.assertTrue(server.hold_stalled_review(self.task_id))
        self.assertEqual(execution["review"]["findings"], second["findings"])
        self.assertFalse(self.task["verification"]["approved"])

    def test_hidden_finding_edit_does_not_resume_paused_or_finished_tasks(self):
        self.hidden_finding_source("ignored")
        baseline = copy.deepcopy(self.task)
        for state in ("paused", "cancelled", "archived", "approved", "committed"):
            with self.subTest(state=state):
                server.CANCEL_REQUESTED.clear()
                server.AUTO_RECOVERY_OBSERVATIONS.clear()
                self.task = copy.deepcopy(baseline)
                server.TASKS[self.task_id] = self.task
                if state == "paused":
                    self.task["execution"]["automaticRecovery"]["status"] = "paused"
                elif state == "cancelled":
                    server.CANCEL_REQUESTED.add(self.task_id)
                elif state == "archived":
                    self.task["archivedAt"] = server.now_iso()
                elif state == "approved":
                    self.task["verification"]["approved"] = True
                else:
                    self.task["git"]["committed"] = True
                with mock.patch.object(server, "launch_job") as launch:
                    server.poll_automatic_execution_recovery()
                    server.poll_automatic_execution_recovery()
                launch.assert_not_called()
        server.CANCEL_REQUESTED.clear()

    def test_new_finding_content_wakes_stopped_review_without_extending_retry_budget(self):
        execution = self.start()
        (self.repo / ".gitignore").write_text("late*.cs\n")
        (self.repo / "late.cs").write_text("class Late { bool Ready => false; }\n")
        (self.repo / "late2.cs").write_text("class Late2 { bool Ready => false; }\n")
        new = {**self.previous()["findings"][0], "title": "New report finding", "file": "late.cs"}
        first = self.publish_incomplete(new_finding=new)
        self.publish_incomplete(previous=first, new_finding={**new, "file": "late2.cs"})
        self.assertTrue(execution["reviewRetryProgress"]["stopped"])
        self.assertTrue(server.hold_stalled_review(self.task_id))
        stopped = copy.deepcopy(self.task)
        for path in ("late.cs", "late2.cs"):
            with self.subTest(path=path):
                self.task = copy.deepcopy(stopped)
                server.TASKS[self.task_id] = self.task
                server.AUTO_RECOVERY_OBSERVATIONS.clear()
                before = server.git_status(self.repo)["digest"]
                initial = server.automatic_recovery_fingerprint(self.task)
                source = (self.repo / path).read_text()
                (self.repo / path).write_text(source.replace("false", "true"))
                self.assertEqual(server.git_status(self.repo)["digest"], before)
                self.assertNotEqual(server.automatic_recovery_fingerprint(self.task), initial)
                with mock.patch.object(server, "launch_job") as launch:
                    server.poll_automatic_execution_recovery()
                    launch.assert_not_called()
                    server.poll_automatic_execution_recovery()
                    launch.assert_called_once()
                    with mock.patch.object(server, "execution_job") as review:
                        launch.call_args.args[2]()
                    self.assertTrue(review.call_args.kwargs["retry_review_only"])
                (self.repo / path).write_text(source)
                self.assertFalse(self.task["verification"]["approved"])


if __name__ == "__main__":
    unittest.main()
