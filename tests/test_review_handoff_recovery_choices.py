"""A past required-check handoff must not reclassify new Review defects."""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_recovery_choices_flow as flow


server = flow.server


class ReviewHandoffRecoveryChoicesTests(unittest.TestCase):
    def setUp(self):
        self.fixture = flow.RecoveryChoicesFlowTests(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.addCleanup(self.fixture.tearDown)

    def seed(self, *, passed=False):
        identity = self.fixture.seed(phase="implementation" if passed else "review")
        execution = server.TASKS[identity]["execution"]
        execution.update(status="needs_attention", reviewStatus="complete", review={
            "verdict": "pass" if passed else "needs_fix", "summary": "Current independent Review",
            "findings": [] if passed else [{"severity": "P1", "title": "Failure page handoff aborts",
                "file": "feature.cs", "line": 1, "detail": "Storage rejection interrupts failure settlement."}],
            "verification_gaps": ["Required upgrade evidence remains missing"],
        })
        execution["reviewBeforeRequiredCheck"] = {
            "startedAt": "2026-12-10T21:37:59+08:00", "finishedAt": "2026-12-10T21:46:50+08:00",
            "passed": passed, "verdict": "pass" if passed else "needs_fix",
            "requiredChecks": [{"id": "upgrade.review", "scope": "Legacy saves", "status": "skipped"}],
            "priorReview": {"verdict": "needs_fix", "findings": [{"title": "Older finding"}]},
        }
        return identity

    def test_current_defect_ignores_old_missing_check_handoff_and_reaches_repair(self):
        identity = self.seed()
        before = copy.deepcopy(server.TASKS[identity])
        choices = server.get_task_copy(identity)["execution"]["recoveryChoices"]
        self.assertEqual(choices["context"], "review")
        response = self.fixture.post(identity, {"recoveryChoice": {
            "id": "repair", "revision": choices["revision"]}, "feedback": "Repair the current defect."})
        response.send_error_json.assert_not_called()
        execution = server.TASKS[identity]["execution"]
        self.assertFalse(execution["recheckBlockers"])
        self.assertEqual(execution["review"], before["execution"]["review"])
        self.assertEqual(execution["reviewBeforeRequiredCheck"], before["execution"]["reviewBeforeRequiredCheck"])
        self.fixture.assert_failed_and_unapproved(identity, before)
        with mock.patch.object(server, "run_tracked_implementation",
                               side_effect=RuntimeError("Reached real repair boundary")) as implementation, \
                mock.patch.object(server, "run_review") as review:
            with self.assertRaisesRegex(RuntimeError, "Reached real repair boundary"):
                self.fixture.launch.call_args.args[2]()
        implementation.assert_called_once()
        self.assertTrue(implementation.call_args.kwargs["review_repair"])
        review.assert_not_called()
        self.fixture.assert_failed_and_unapproved(identity, before)

    def test_verify_of_current_defect_remains_read_only(self):
        identity = self.seed()
        before = copy.deepcopy(server.TASKS[identity])
        response = self.fixture.post(identity, {"recoveryChoice": self.fixture.choice(identity, "verify")})
        response.send_error_json.assert_not_called()
        execution = server.TASKS[identity]["execution"]
        self.assertEqual(execution["phase"], "blocker_recheck")
        self.assertTrue(execution["recheckBlockers"])
        self.assertTrue(server.blocker_recovery.readonly_verification(execution))
        with mock.patch.object(server, "recheck_execution_blockers", return_value=False), \
                mock.patch.object(server, "run_tracked_implementation") as implementation, \
                mock.patch.object(server, "run_review") as review:
            self.fixture.launch.call_args.args[2]()
        implementation.assert_not_called()
        review.assert_not_called()
        self.fixture.assert_failed_and_unapproved(identity, before)
        self.assertEqual(server.TASKS[identity]["execution"]["review"], before["execution"]["review"])

    def test_passed_review_with_required_check_gap_keeps_implementation_recheck(self):
        identity = self.seed(passed=True)
        before = copy.deepcopy(server.TASKS[identity])
        choices = server.get_task_copy(identity)["execution"]["recoveryChoices"]
        self.assertEqual(choices["context"], "implementation")
        response = self.fixture.post(identity, {"recoveryChoice": {
            "id": "repair", "revision": choices["revision"]}})
        response.send_error_json.assert_not_called()
        self.assertTrue(server.TASKS[identity]["execution"]["recheckBlockers"])
        self.assertEqual(server.TASKS[identity]["execution"]["review"], before["execution"]["review"])
        self.fixture.assert_failed_and_unapproved(identity, before)

    def test_ordinary_standard_execute_can_resume_current_defect_before_reload(self):
        identity = self.seed()
        before = copy.deepcopy(server.TASKS[identity])
        response = self.fixture.post(identity, {"mode": "standard", "feedback": "Repair the current defect."})
        response.send_error_json.assert_not_called()
        execution = server.TASKS[identity]["execution"]
        self.assertFalse(execution["recheckBlockers"])
        self.assertEqual(execution["review"], before["execution"]["review"])
        self.fixture.assert_failed_and_unapproved(identity, before)
        with mock.patch.object(server, "run_tracked_implementation",
                               side_effect=RuntimeError("Reached real repair boundary")) as implementation:
            with self.assertRaisesRegex(RuntimeError, "Reached real repair boundary"):
                self.fixture.launch.call_args.args[2]()
        self.assertTrue(implementation.call_args.kwargs["review_repair"])


if __name__ == "__main__":
    unittest.main()
