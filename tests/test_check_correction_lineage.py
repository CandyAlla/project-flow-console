"""Approved correction and later discussion share the same replacement lineage."""
import copy
import unittest

import check_scope_correction
import task_rules
import test_check_scope_correction as fixtures


class CheckCorrectionLineageTests(unittest.TestCase):
    def test_corrected_old_scope_cannot_return_in_later_cumulative_proposal(self):
        task, request = fixtures.fixture()
        corrected, audit = check_scope_correction.prepare(task, request, "corrected")
        replacement = next(row for row in corrected["ruleContract"]["checks"]
                           if row["scope"] == request["replacement"]["scope"])
        self.assertEqual(replacement["supersedes"],
                         [{key: request["previous"][key] for key in ("check_id", "scope")}])
        self.assertEqual(replacement["change_reason"], request["decision_quote"])
        self.assertEqual(audit["binding_after"], replacement)
        old = next(row for row in task["ruleContract"]["checks"] if row["scope"] == request["previous"]["scope"])
        before = copy.deepcopy(corrected)
        with self.assertRaisesRegex(ValueError, "已替代的检查不得重新启用"):
            task_rules.update_from_discussion(corrected, {"rule_contract": {"rules": [], "checks": [old]}}, "later")
        self.assertEqual(corrected, before)
        self.assertEqual(audit["original_failure"]["status"], "failed")

    def test_omitting_lineage_from_a_later_unchanged_proposal_preserves_it(self):
        task, request = fixtures.fixture()
        corrected, _ = check_scope_correction.prepare(task, request, "corrected")
        before = copy.deepcopy(corrected)
        proposal = copy.deepcopy(next(row for row in corrected["ruleContract"]["checks"]
                                      if row["scope"] == request["replacement"]["scope"]))
        proposal.pop("supersedes")
        proposal.pop("change_reason")
        task_rules.update_from_discussion(corrected, {"rule_contract": {"rules": [], "checks": [proposal]}}, "later")
        self.assertEqual(corrected, before)

    def test_legacy_helper_call_records_lineage_without_inventing_a_user_quote(self):
        task, request = fixtures.fixture()
        contract = task["ruleContract"]
        old = next(row for row in contract["checks"] if row["scope"] == request["previous"]["scope"])
        new = next(row for row in contract["checks"] if row["scope"] == request["replacement"]["scope"])
        previous_revision = contract["revision"]
        task_rules.supersede_approved_check(task, old, new, "Corrected criterion", "later")
        replacement = next(row for row in task["ruleContract"]["checks"] if row["scope"] == new["scope"])
        self.assertIn(str(previous_revision), replacement["change_reason"])
        self.assertNotIn("用户", replacement["change_reason"])
        self.assertEqual(task_rules.validate_binding(task), [])


if __name__ == "__main__":
    unittest.main()
