"""A changed check intent must retire only an explicitly named obligation."""
import copy
import json
import unittest

import check_results
import director_check_recovery
import task_rules
from codex_output import parse_structured_output


class CheckReplacementTests(unittest.TestCase):
    def setUp(self):
        self.old = {"check_id": "price", "scope": "display and cache maximum", "rule_ids": ["R-price"],
                    "phase": "implementation", "required": True, "pass_criteria": "Use the maximum"}
        self.task = {"id": "rules", "plan": {}, "execution": {"result": {"verification": [
            {"check_id": "price", "scope": self.old["scope"], "status": "failed", "evidence": "Old condition failed"}]}}}
        task_rules.update_from_discussion(self.task, {"rule_contract": {"rules": [{"id": "R-price",
            "statement": "Select three tiers", "source": "Original decision", "expected_behavior": "Approved price anchor",
            "applies_to": ["iOS"], "excludes": []}], "checks": [self.old]}}, "before")
        task_rules.confirm(self.task, "approved")
        self.task["plan"]["ruleContractDigest"] = task_rules.current_digest(self.task)
        self.new = {**self.old, "scope": "latest display only", "pass_criteria": "Use only latest display price",
                    "supersedes": [{"check_id": "price", "scope": self.old["scope"]}],
                    "change_reason": "User clarified the display anchor in the original requirement."}

    def propose(self, *checks):
        return task_rules.update_from_discussion(self.task, {"rule_contract": {"rules": [], "checks": list(checks)}}, "next")

    def test_explicit_replacement_is_a_draft_and_does_not_rewrite_failed_evidence(self):
        before = copy.deepcopy(self.task)
        revised = self.propose(self.new)
        self.assertEqual(revised["status"], "draft")
        self.assertEqual(revised["checks"], [self.new])
        self.assertEqual(revised["history"][-1]["checks"], [self.old])
        self.assertEqual(self.task["execution"], before["execution"])
        self.assertTrue(task_rules.validate_binding(self.task))
        self.assertIsNone(task_rules.check_binding(self.task, "price", self.new["scope"]))

    def test_omission_keeps_prior_check_and_explicit_replacement_cannot_revive(self):
        self.propose({**self.new, "supersedes": []})
        self.assertEqual(len(self.task["ruleContract"]["checks"]), 2)
        self.propose(self.new)
        self.assertEqual(len(self.task["ruleContract"]["checks"]), 1)
        before = copy.deepcopy(self.task)
        with self.assertRaisesRegex(ValueError, "重新启用"):
            self.propose(self.old)
        self.assertEqual(self.task, before)

    def test_cumulative_proposal_cannot_drop_replacement_lineage(self):
        self.propose(self.new)
        before = copy.deepcopy(self.task)
        repeat = {key: value for key, value in self.new.items() if key not in {"supersedes", "change_reason"}}
        self.propose(repeat)
        self.assertEqual(self.task, before)

    def test_unknown_ambiguous_or_weakened_replacement_is_rejected_atomically(self):
        for changes in ({"change_reason": " "}, {"supersedes": [{"check_id": "unknown", "scope": "scope"}]},
                        {"required": False}, {"phase": "acceptance"}, {"rule_ids": ["missing"]},
                        {"supersedes": [{"check_id": "price", "scope": self.new["scope"]}]}):
            with self.subTest(changes=changes):
                before = copy.deepcopy(self.task)
                with self.assertRaises(ValueError):
                    self.propose({**self.new, **changes})
                self.assertEqual(self.task, before)
        with self.assertRaises(ValueError):
            self.propose(self.new, self.old)

    def test_new_empty_optional_fields_preserve_existing_digest(self):
        digest = task_rules.current_digest(self.task)
        self.propose({**self.old, "executor": None, "supersedes": [], "change_reason": None})
        self.assertEqual(task_rules.current_digest(self.task), digest)
        self.assertEqual(self.task["ruleContract"]["status"], "confirmed")

    def test_executor_is_approved_and_cannot_move_manual_work_into_implementation(self):
        with self.assertRaises(ValueError):
            self.propose({**self.old, "executor": "manual_acceptance"})
        self.propose({**self.old, "executor": "independent_review", "pass_criteria": "Audit current scoped candidate"})
        self.assertTrue(task_rules.validate_binding(self.task))
        task_rules.confirm(self.task, "approved-again")
        self.task["plan"]["ruleContractDigest"] = task_rules.current_digest(self.task)
        binding = task_rules.check_binding(self.task, "price", self.old["scope"])
        row = {"check_id": "price", "scope": self.old["scope"], "binding": binding, "status": "skipped",
               "route": "blocking", "reason_category": "missing_result"}
        self.assertTrue(director_check_recovery.bound_review_check(self.task, row))
        self.assertEqual(check_results.recovery_step(row), "independent_review")
        self.assertEqual(check_results.recovery_step({**row, "status": "failed"}), "repair")
        self.assertEqual(check_results.recovery_step({**row, "route": "verification"}), "acceptance")

    def test_request_schema_uses_the_same_owner_as_stored_proposals(self):
        source = {"type": "object", "properties": {"rule_contract": {}}, "required": [], "additionalProperties": False}
        schema = task_rules.schema_for_rules(source, enabled=True, discussion=True)
        fields = schema["properties"]["rule_contract"]["properties"]["checks"]["items"]
        self.assertIn("executor", fields["required"])
        self.assertIn("supersedes", fields["required"])
        self.assertEqual(fields["properties"], task_rules.proposal_schema()["properties"]["checks"]["items"]["properties"])
        parsed, _ = parse_structured_output(json.dumps({"rules": [], "checks": [self.new]}), task_rules.proposal_schema())
        self.assertEqual(parsed["checks"], [self.new])


if __name__ == "__main__":
    unittest.main()
