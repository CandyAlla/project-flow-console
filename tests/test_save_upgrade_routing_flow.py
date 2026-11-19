from __future__ import annotations

import copy
import unittest
from unittest import mock

import check_results
import save_upgrade_checks
import test_controller
import test_save_upgrade_checks as fixtures


server = test_controller.server


class SaveUpgradeRoutingFlowTests(unittest.TestCase):
    setUp = fixtures.SaveUpgradeChecksTests.setUp
    tearDown = fixtures.SaveUpgradeChecksTests.tearDown
    git = fixtures.SaveUpgradeChecksTests.git
    write = fixtures.SaveUpgradeChecksTests.write
    settings = fixtures.SaveUpgradeChecksTests.settings
    classify = fixtures.SaveUpgradeChecksTests.classify

    def test_real_diagnostic_routes_to_required_verification_and_retains_failure(self):
        original = copy.deepcopy(self.result)
        observation = self.classify()
        projection = check_results.build(self.task, self.result, self.context, assessments=[observation])
        row = projection["items"][0]
        self.assertEqual((row["status"], row["route"], row["source"]), ("failed", "verification", "observed"))
        self.assertIn("人工升级", row["reason"])
        self.assertTrue(projection["can_continue"])
        self.assertEqual(self.result, original)
        self.assertTrue(self.result["manual_cases"][0]["required"])
        self.assertFalse(self.task["verification"]["approved"])

    def test_other_failure_and_changed_scope_remain_blocking(self):
        observation = self.classify()
        for change in ({"scope": "different"}, {"evidence": "exit 1; SCAN_ERROR"}):
            result = copy.deepcopy(self.result)
            result["verification"][0].update(change)
            projection = check_results.build(self.task, result, self.context, assessments=[observation])
            self.assertEqual(projection["items"][0]["route"], "blocking")
            self.assertFalse(projection["can_continue"])

    def test_cache_rejects_weakened_or_replaced_manual_case(self):
        observation = self.classify()
        self.task["execution"]["saveUpgradeAssessment"] = observation
        with mock.patch.object(server, "git_status", return_value={}), mock.patch.object(
            server, "execution_recheck_context", return_value=self.context
        ):
            current = lambda: server.current_baseline_assessment(
                self.task, "saveUpgradeAssessment", save_upgrade_checks, "missing_required_upgrade_case")
            self.assertIsNotNone(current())
            self.result["manual_cases"][0]["expected"] += " Changed acceptance requirements."
            self.assertIsNone(current())
            self.result["manual_cases"][0]["required"] = False
            self.assertIsNone(current())

    def test_registered_observer_has_no_acceptance_side_effect(self):
        self.assertIn(("saveUpgradeAssessment", "save_upgrade_assessment", save_upgrade_checks,
                       "missing_required_upgrade_case"), server.BASELINE_CHECK_ASSESSORS)
        observation = self.classify()
        context = {**self.context, "head": "changed"}
        projection = check_results.build(self.task, self.result, context, assessments=[observation])
        self.assertFalse(projection["can_continue"])
        self.assertEqual(projection["items"][0]["route"], "blocking")
        self.assertFalse(self.task["verification"]["approved"])


if __name__ == "__main__":
    unittest.main()
