"""No-progress handling must stop repeated reports, never invent a passing Review."""
import copy
import unittest
from unittest import mock

import review_retry_progress as progress
import test_review_obligations_flow as fixtures

server = fixtures.server


class ReviewRetryProgressTests(unittest.TestCase):
    def record(self, execution, attempt, covered=(), **kwargs):
        kwargs.setdefault("obligation_ids", ["one", "two"])
        return progress.record(execution, attempt=attempt, generation="user-request", basis="same-inputs",
                               errors=["Missing coverage"], covered=covered, **kwargs)

    def test_unchanged_errors_stop_but_summary_text_and_duplicates_do_not_buy_attempts(self):
        execution = {}
        first = self.record(execution, "first")
        self.assertFalse(first["stopped"])
        self.assertEqual(self.record(execution, "first"), first)
        second = self.record(execution, "second")
        self.assertTrue(second["stopped"])
        self.assertEqual(second["unchangedAttempts"], 2)

    def test_verified_progress_buys_one_retry_but_oscillation_does_not(self):
        execution = {}
        self.record(execution, "first", ["one"])
        self.assertFalse(self.record(execution, "second", ["one", "two"])["stopped"])
        self.assertTrue(self.record(execution, "third", ["two"])["stopped"])
        self.assertTrue(self.record(execution, "fourth", ["one", "two"])["stopped"])

    def test_newly_discovered_findings_cannot_extend_the_original_retry_scope(self):
        execution = {}
        basis = {"head": "same-source"}
        original = {"severity": "P2", "title": "Original", "detail": "Uncovered original",
                    "file": "panel.cs", "line": 1}
        request = progress.review_obligations.request({"findings": [original]}, basis)
        first_ids = [row["finding_id"] for row in request["obligations"]]
        for index in range(5):
            report = {"verdict": "needs_fix", "findings": [{**original, "title": "New " + str(index)}],
                      "finding_resolution_digest": request["request_digest"],
                      "finding_resolutions": [{"finding_id": row["finding_id"],
                          "status": "needs_review" if row["finding_id"] in first_ids else "resolved",
                          "detail": "Checked current source", "evidence_refs": ["panel.cs:1"]}
                          for row in request["obligations"]]}
            errors = progress.review_obligations.validate(report, request, basis)
            result = progress.record(execution, attempt=str(index), generation="same", basis="same",
                errors=errors, covered=progress.coverage(report, request, basis),
                obligation_ids=[row["finding_id"] for row in request["obligations"]])
            self.assertEqual(result["stopped"], index > 0)
            self.assertEqual(set(result["progressScope"]), {"structured_report", "current_rules", *first_ids})
            request = progress.review_obligations.request(report, basis, pending_request=request)

    def test_source_record_damage_stops_without_repeating_and_valid_report_clears_guard(self):
        execution = {}
        self.assertTrue(self.record(execution, "first", source_errors=["Missing original location"])["stopped"])
        result = progress.record(execution, attempt="fixed", generation="user-request", basis="same-inputs", errors=[])
        self.assertFalse(result["stopped"])

    def test_changed_inputs_or_explicit_new_request_start_a_new_cycle(self):
        for field in ("basis", "generation"):
            execution = {}
            self.record(execution, "first")
            self.record(execution, "second")
            args = {"attempt": "third", "generation": "user-request", "basis": "same-inputs", "errors": ["Missing coverage"]}
            args[field] = "new"
            self.assertFalse(progress.record(execution, **args)["stopped"])


class ReviewRetryFlowTests(unittest.TestCase):
    setUp = fixtures.ReviewObligationsFlowTests.setUp
    tearDown = fixtures.ReviewObligationsFlowTests.tearDown
    quick_result = fixtures.ReviewObligationsFlowTests.quick_result
    previous = fixtures.ReviewObligationsFlowTests.previous
    response = fixtures.ReviewObligationsFlowTests.response
    prepare_panel = fixtures.ReviewObligationsFlowTests.prepare_panel

    def start(self):
        self.prepare_panel()
        execution = self.task["execution"]
        server.arm_automatic_recovery(execution, continuous=True)
        execution.update(status="running", phase="review", reviewStatus="running", flowMode="standard")
        return execution

    def review(self, *, malformed=False, respond=None):
        previous = self.previous()
        if malformed:
            previous["findings"][0].pop("detail")
        with mock.patch.object(server, "run_codex_structured", side_effect=lambda *_a, **_k:
                               ((respond() if respond else self.response("needs_review")), "test-review")):
            report = server.run_review(self.task_id, previous, changed_files=["feature.cs"])
        self.task["execution"].update(review=report, status="needs_attention", phase="review", reviewStatus="complete",
                                      reviewBindingErrors=server.task_rules.review_binding(self.task, report))
        return report

    def test_continuation_stops_repeating_incomplete_review_without_reimplementing(self):
        execution = self.start()
        self.review()
        before = copy.deepcopy(execution["result"])
        calls = []
        def model(*args, **kwargs):
            calls.append(args[5])
            return self.response("needs_review"), "independent-review"
        with mock.patch.object(server, "run_codex_structured", side_effect=model), \
                mock.patch.object(server, "run_implementation", side_effect=AssertionError("No repeated implementation")):
            server.execution_continuation.run(server.DEVICE_CONTROLLER, self.task_id)
        self.assertEqual(calls, ["review"])
        self.assertEqual(execution["automaticRecovery"]["stopReason"], "review_no_progress")
        self.assertEqual(execution["automaticRecovery"]["status"], "waiting_for_change")
        self.assertEqual({key: execution["result"][key] for key in before}, before)
        self.assertEqual(execution["result"].get("manual_cases_history"), [])
        self.assertTrue(execution["reviewBindingErrors"])
        self.assertFalse(self.task["verification"]["approved"])
        with mock.patch.object(server, "launch_job") as launch:
            for _ in range(3):
                server.poll_automatic_execution_recovery()
        launch.assert_not_called()

    def test_malformed_source_record_requires_correction_without_another_model_call(self):
        execution = self.start()
        self.review(malformed=True)
        with mock.patch.object(server, "run_codex_structured", side_effect=AssertionError("Cannot repair missing source by repetition")):
            server.execution_continuation.run(server.DEVICE_CONTROLLER, self.task_id)
        self.assertEqual(execution["automaticRecovery"]["status"], "waiting_for_change")
        self.assertIn("原审查记录", execution["error"])
        self.assertTrue(execution["reviewObligationRequest"]["source_records"])

    def test_new_source_stably_wakes_only_review_and_pause_remains_effective(self):
        execution = self.start()
        self.review()
        self.review()
        self.assertTrue(server.hold_stalled_review(self.task_id))
        (self.repo / "feature.cs").write_text("class Feature { public bool Eligible => 1 == 1; }\n")
        with mock.patch.object(server, "launch_job") as launch:
            server.poll_automatic_execution_recovery()
            launch.assert_not_called()
            server.poll_automatic_execution_recovery()
            launch.assert_called_once()
            with mock.patch.object(server, "execution_job") as review:
                launch.call_args.args[2]()
            self.assertTrue(review.call_args.kwargs["retry_review_only"])
        self.assertFalse(self.task["verification"]["approved"])
        execution["automaticRecovery"].update(status="paused", reason="User paused")
        with mock.patch.object(server, "launch_job") as launch:
            server.poll_automatic_execution_recovery()
            server.poll_automatic_execution_recovery()
        launch.assert_not_called()

    def test_repeated_invalid_json_is_bounded_and_transient_disconnect_is_not_counted(self):
        execution = self.start()
        for number in range(2):
            error = server.ExecutionServiceError("Invalid report " + str(number), code="structured_output")
            with mock.patch.object(server, "run_codex_structured", side_effect=error), self.assertRaises(server.ExecutionServiceError):
                server.run_review(self.task_id, self.previous(), changed_files=["feature.cs"])
            self.assertTrue(server.schedule_execution_transport_retry(self.task, error))
        self.assertEqual(execution["automaticRecovery"]["status"], "waiting_for_change")
        self.assertIsNone(execution["automaticRecovery"]["nextRetryAt"])
        server.arm_automatic_recovery(execution, continuous=True)
        before = copy.deepcopy(execution["reviewRetryProgress"])
        error = server.ExecutionServiceError("disconnected", code="disconnected")
        with mock.patch.object(server, "run_codex_structured", side_effect=error), self.assertRaises(server.ExecutionServiceError):
            server.run_review(self.task_id, self.previous(), changed_files=["feature.cs"])
        self.assertTrue(server.schedule_execution_transport_retry(self.task, error))
        self.assertEqual(execution["automaticRecovery"]["status"], "retry_scheduled")
        self.assertEqual(execution["reviewRetryProgress"], before)

    def test_changed_report_summary_or_new_claimed_finding_does_not_reset_inputs(self):
        self.start()
        self.review()
        before = server.review_retry_basis(self.task)
        request = self.task["execution"]["reviewObligationRequest"]
        request["obligations"].append({"finding_id": "fake", "finding": {**self.previous()["findings"][0], "file": "different.cs"}})
        self.assertEqual(server.review_retry_basis(self.task), before)

    def test_result_bookkeeping_does_not_reset_inputs_but_new_check_evidence_does(self):
        execution = self.start()
        before = server.review_retry_basis(self.task)
        execution["result"].update(manual_cases_history=[], summary="Reworded summary")
        self.assertEqual(server.review_retry_basis(self.task), before)
        execution["result"]["verification"].append({"check": "Fresh receipt", "status": "passed", "result": "New evidence"})
        self.assertNotEqual(server.review_retry_basis(self.task), before)

    def test_closure_on_a_changed_ignored_source_is_not_valid_progress(self):
        execution = self.start()
        (self.repo / ".gitignore").write_text("panel.cs\n")
        self.review()
        initial = copy.deepcopy(execution["reviewRetryProgress"])
        def changed_during_review():
            report = self.response("resolved")
            (self.repo / "panel.cs").write_text("class Panel { public bool ReadOnly => false; }\n")
            return report
        self.review(respond=changed_during_review)
        self.assertTrue(execution["reviewBindingErrors"])
        # The observed file changed during Review: reject the stale closure
        # without treating it as another attempt on the old input.
        self.assertEqual(execution["reviewRetryProgress"], initial)
        self.assertNotEqual(server.review_retry_basis(self.task), initial["basis"])
        self.review()
        self.assertFalse(execution["reviewRetryProgress"]["stopped"])
        self.review()
        self.assertTrue(execution["reviewRetryProgress"]["stopped"])

    def test_stopping_invalid_output_retains_new_negative_findings_for_recheck(self):
        execution = self.start()
        negative = {"findings": [{"title": "New negative", "file": "panel.cs", "line": 1}]}
        for number in range(2):
            error = server.ExecutionServiceError("Invalid report", code="structured_output")
            error.candidate_reports = [{"source": "test", "report": negative}] if number else []
            with mock.patch.object(server, "run_codex_structured", side_effect=error), self.assertRaises(server.ExecutionServiceError):
                server.run_review(self.task_id, self.previous(), changed_files=["feature.cs"])
            self.assertTrue(server.schedule_execution_transport_retry(self.task, error))
        self.assertEqual(execution["automaticRecovery"]["status"], "waiting_for_change")
        self.assertEqual(execution["rejectedReviewHistory"][-1]["raw"], negative)
        self.assertIn("New negative", server.recheck_rejections.pending_checks(execution)[0]["finding"])
        self.assertFalse(execution["serviceFailure"]["retryable"])
        (self.repo / "feature.cs").write_text("class Feature { public bool Eligible => 1 == 1; }\n")
        with mock.patch.object(server, "launch_job") as launch:
            server.poll_automatic_execution_recovery()
            server.poll_automatic_execution_recovery()
            launch.assert_called_once()
            with mock.patch.object(server, "execution_job") as review, \
                    mock.patch.object(server, "run_automatic_execution_recovery") as recheck:
                launch.call_args.args[2]()
            review.assert_not_called()
            recheck.assert_called_once_with(self.task_id)
        self.assertTrue(execution["recheckBlockers"])
        self.assertTrue(execution["forceBlockerRecheck"])
        self.assertIn("New negative", " ".join(execution["completionBlockers"]))
        self.assertFalse(self.task["verification"]["approved"])

    def test_late_report_cannot_overwrite_a_new_generation_or_user_pause(self):
        for change in ("generation", "pause", "cancel"):
            with self.subTest(change=change):
                execution = self.start()
                old = copy.deepcopy(execution.get("reviewRetryProgress"))
                def reply():
                    if change == "generation":
                        server.arm_automatic_recovery(execution, continuous=True)
                    elif change == "pause":
                        execution["automaticRecovery"]["status"] = "paused"
                    else:
                        server.CANCEL_REQUESTED.add(self.task_id)
                    return self.response("needs_review")
                self.review(respond=reply)
                self.assertEqual(execution.get("reviewRetryProgress"), old)
                server.CANCEL_REQUESTED.clear()


if __name__ == "__main__":
    unittest.main()
