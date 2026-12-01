"""Real findings remain repairable; changed source can recover a stopped Review.

Uses isolated task persistence and Git with actual Review validation, continuous
recovery, observers and workers. Only external model responses are replaced.
"""
import copy
import unittest
from unittest import mock

import test_review_obligations_flow as fixtures


server = fixtures.server


class ReviewRetryRecoveryTests(unittest.TestCase):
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

    def change_owned_feature(self, source):
        before = server.worktree_change_snapshot(self.repo)
        (self.repo / "feature.cs").write_text(source)
        server.record_task_change_delta(self.task, before, server.worktree_change_snapshot(self.repo),
                                        reported_files=["feature.cs"])

    def publish_review(self, previous):
        report = server.run_review(self.task_id, previous, changed_files=["feature.cs", "panel.cs"])
        with server.mutate_task(self.task_id) as task:
            task["execution"].update(review=report, status="needs_attention", phase="review",
                reviewStatus="complete", reviewBindingErrors=server.task_rules.review_binding(task, report))
        return report

    def assert_readonly_review(self, args):
        self.assertEqual(args[5], "review", "Only the independent reviewer may be called")
        command = args[2]
        self.assertEqual(command[command.index("--sandbox") + 1], "read-only")

    def drain(self):
        with server.LOCK:
            threads = list(server.ACTIVE_THREADS.values())
        for thread in threads:
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive(), "The isolated Review recovery did not finish")
        self.assertFalse(server.ACTIVE_THREADS)

    def assert_pending_acceptance(self):
        task = server.get_task_copy(self.task_id)
        self.assertEqual(task["stage"], "verify")
        self.assertEqual(task["execution"]["status"], "complete")
        self.assertEqual(task["execution"]["review"]["verdict"], "pass")
        self.assertEqual(server.task_rules.review_binding(task, task["execution"]["review"]), [])
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(any(task["verification"].get("checks") or []))
        self.assertFalse(task["git"]["committed"])
        self.assertFalse(task["execution"]["reviewRetryProgress"]["stopped"])
        self.assertNotEqual(task["execution"]["automaticRecovery"].get("stopReason"), "review_no_progress")
        return task

    def test_complete_needs_fix_reports_allow_one_targeted_repair_and_independent_review(self):
        execution = self.start()
        self.change_owned_feature("class Feature { public bool Eligible => false; }\n")
        previous = self.previous()
        defect = {"severity": "P1", "title": "Eligible input is rejected", "file": "feature.cs", "line": 1,
                  "detail": "The predicate returns false for eligible input."}
        previous["findings"].append(copy.deepcopy(defect))

        def valid_negative(*args, **_kwargs):
            self.assert_readonly_review(args)
            report = self.response()
            request = execution["reviewObligationRequest"]
            report.update(verdict="needs_fix", summary="Panel is read-only; the eligible predicate still rejects input",
                          findings=[copy.deepcopy(defect)])
            for item, resolution in zip(request["obligations"], report["finding_resolutions"]):
                remaining = item["finding"]["file"] == "feature.cs"
                resolution.update(status="needs_fix" if remaining else "resolved",
                    detail="The current predicate still returns false." if remaining else "The panel getter has no state mutation.",
                    evidence_refs=[item["finding"]["file"] + ":1"])
            return report, "valid-negative-review"

        with mock.patch.object(server, "run_codex_structured", side_effect=valid_negative) as review:
            for _ in range(2):
                report = self.publish_review(previous)
                self.assertEqual(execution["reviewBindingErrors"], [])
                self.assertFalse(execution["reviewRetryProgress"]["stopped"])
                self.assertEqual(execution["reviewRetryProgress"]["unchangedAttempts"], 0)
                self.assertFalse(server.hold_stalled_review(self.task_id))
            self.assertEqual(review.call_count, 2)
        self.assertTrue(server.automatic_review_recovery_eligible(self.task))

        def implement(*_args, **_kwargs):
            (self.repo / "feature.cs").write_text("class Feature { public bool Eligible => true; }\n")
            result = self.quick_result()
            result["summary"] = "Eligible predicate repaired; source check passed"
            return result, "one-targeted-repair"

        def valid_positive(*args, **_kwargs):
            self.assert_readonly_review(args)
            report = self.response()
            for item in report["finding_resolutions"]:
                item.update(detail="The eligible predicate now returns true.", evidence_refs=["feature.cs:1"])
            return report, "independent-repair-review"

        with mock.patch.object(server, "run_implementation", side_effect=implement) as implementation, \
                mock.patch.object(server, "run_app_server_structured", side_effect=AssertionError("No fast implementation")) as fast, \
                mock.patch.object(server, "run_codex_structured", side_effect=valid_positive) as review:
            server.execution_continuation.run(server.DEVICE_CONTROLLER, self.task_id)
        implementation.assert_called_once()
        fast.assert_not_called()
        review.assert_called_once()
        task = self.assert_pending_acceptance()
        self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], 1)
        self.assertEqual(task["execution"]["reviewRepairHistory"][0]["review"], report)

    def test_stable_owned_source_change_recovers_stopped_review_without_reimplementation(self):
        execution = self.start()
        previous = self.previous()
        original_cases = copy.deepcopy(execution["result"]["manual_cases"])

        def incomplete(*args, **_kwargs):
            self.assert_readonly_review(args)
            return self.response("needs_review"), "incomplete-review"

        with mock.patch.object(server, "run_codex_structured", side_effect=incomplete) as review, \
                mock.patch.object(server, "run_implementation", side_effect=AssertionError("Report completion cannot implement")) as implementation:
            self.publish_review(previous)
            server.execution_continuation.run(server.DEVICE_CONTROLLER, self.task_id)
        self.assertEqual(review.call_count, 2)
        implementation.assert_not_called()
        self.assertEqual(execution["automaticRecovery"]["status"], "waiting_for_change")
        self.assertEqual(execution["automaticRecovery"]["stopReason"], "review_no_progress")
        self.assertTrue(execution["reviewRetryProgress"]["stopped"])
        self.assertTrue(execution["reviewBindingErrors"])
        stopped_reports = copy.deepcopy(execution["reviewObligationsHistory"])
        self.assertEqual(len(stopped_reports), 2)
        original_inputs = copy.deepcopy(self.task.get("userInputHistory"))

        self.change_owned_feature("class Feature { public bool Eligible => 1 == 1; }\n")
        source_after_change = server.worktree_change_snapshot(self.repo)

        def resolved(*args, **_kwargs):
            self.assert_readonly_review(args)
            return self.response(), "resolved-review"

        with mock.patch.object(server, "run_codex_structured", side_effect=resolved) as review, \
                mock.patch.object(server, "run_implementation", side_effect=AssertionError("Only Review may recover")) as implementation, \
                mock.patch.object(server, "run_app_server_structured", side_effect=AssertionError("Only Review may recover")) as fast, \
                mock.patch.object(server, "launch_job", wraps=server.launch_job) as launch, \
                mock.patch.object(server.traceback, "print_exc"):
            try:
                server.poll_automatic_execution_recovery()
                launch.assert_not_called()
                server.poll_automatic_execution_recovery()
                launch.assert_called_once()
            finally:
                self.drain()
            for _ in range(2):
                server.poll_automatic_execution_recovery()
            launch.assert_called_once()
        review.assert_called_once()
        implementation.assert_not_called()
        fast.assert_not_called()
        task = self.assert_pending_acceptance()
        self.assertIsNone(task["activeJob"])
        self.assertEqual(task.get("userInputHistory"), original_inputs)
        self.assertEqual(task["execution"]["reviewObligationsHistory"][:2], stopped_reports)
        self.assertEqual(task["execution"]["result"]["manual_cases"], original_cases)
        self.assertEqual(server.worktree_change_snapshot(self.repo), source_after_change)


if __name__ == "__main__":
    unittest.main()
