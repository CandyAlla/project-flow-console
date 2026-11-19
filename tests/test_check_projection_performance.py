from __future__ import annotations

import copy
import unittest
from unittest import mock

import check_results
import scoped_manual_cases
import task_rules


class CheckProjectionPerformanceTests(unittest.TestCase):
    def setUp(self):
        self.task = {"id": "projection-task", "execution": {}}
        self.context = {"worktree": "/private/tmp/projection-task", "head": "head",
                        "code_digest": "code", "plan_digest": "plan", "attachment_digest": ""}
        rule = {"id": "R-old", "statement": "Keep inventory", "applies_to": ["Daily"],
                "excludes": [], "expected_behavior": "Inventory decreases once", "source": "User requirement"}
        checks = [{"check_id": "inventory", "scope": scope, "phase": "implementation",
                   "required": True, "pass_criteria": "Inventory decreases once", "rule_ids": ["R-old"]}
                  for scope in ("Daily", "PVP")]
        task_rules.update_from_discussion(self.task, {"rule_contract": {"rules": [rule], "checks": checks}}, "first")
        task_rules.confirm(self.task, "first approval")
        replacement = {**rule, "id": "R-new", "supersedes": ["R-old"], "source": "User clarification"}
        task_rules.update_from_discussion(self.task, {"rule_contract": {"rules": [replacement], "checks": []}}, "second")
        task_rules.confirm(self.task, "second approval")
        digest = task_rules.current_digest(self.task)
        self.task["plan"] = {"ruleContractDigest": digest}
        self.result = {"rule_contract_digest": digest,
                       "verification": [{"check_id": "inventory", "scope": "Daily", "check": "Inventory",
                                         "status": "failed", "evidence": "Inventory decreased twice"}],
                       "manual_cases": [{"title": "Daily inventory", "required": True, "rule_ids": ["R-old"]}]}

    def test_many_rows_validate_each_rule_revision_only_once(self):
        self.result["verification"] *= 100
        self.result["manual_cases"] *= 100
        with mock.patch.object(task_rules, "_proposal", wraps=task_rules._proposal) as validate:
            projection = check_results.build(self.task, self.result, self.context)
        self.assertEqual(validate.call_count, len(self.task["ruleContract"]["history"]) + 1)
        self.assertEqual(len(projection["items"]), 101)
        self.assertEqual(projection["counts"]["blocking"], 101)
        self.assertEqual(projection["items"][-1]["scope"], "PVP")
        self.assertEqual(projection["traceability"]["rules"][0]["manual_cases"][0]["rule_ids"], ["R-new"])

    def test_snapshot_agrees_with_existing_binding_and_lineage_checks(self):
        snapshot = task_rules.ReadSnapshot(self.task)
        self.assertEqual(snapshot.digest, task_rules.current_digest(self.task))
        self.assertEqual(snapshot.binding_errors(), task_rules.validate_binding(self.task))
        self.assertEqual(snapshot.view(), task_rules.view(self.task))
        for scope in ("Daily", "PVP", " Daily", "missing"):
            self.assertEqual(snapshot.check_binding("inventory", scope),
                             task_rules.check_binding(self.task, "inventory", scope))
        self.assertEqual(snapshot.resolve_rule_ids(["R-old", "R-new"]), ["R-new"])
        with self.assertRaises(ValueError):
            snapshot.resolve_rule_ids(["unknown"])

    def test_new_projection_revalidates_changed_contract_and_plan(self):
        original = copy.deepcopy(self.task)
        for mutate in (
            lambda: self.task["plan"].update(ruleContractDigest="stale"),
            lambda: self.task["ruleContract"]["rules"][0].update(expected_behavior="corrupted"),
            lambda: self.task["ruleContract"]["history"][0].update(digest="corrupted"),
            lambda: self.task["ruleContract"]["history"][0].update(revision=2),
        ):
            with self.subTest(mutation=mutate):
                self.task = copy.deepcopy(original)
                first = task_rules.ReadSnapshot(self.task)
                mutate()
                projection = check_results.build(self.task, self.result, self.context)
                self.assertEqual(first.binding_errors(), [])
                self.assertTrue(projection["traceability"]["contract_errors"])
                self.assertFalse(projection["can_continue"])
                self.assertIsNone(projection["items"][0]["binding"])

    def test_valid_digest_cannot_hide_invalid_lineage(self):
        contract = self.task["ruleContract"]
        contract["rules"][0]["supersedes"] = ["unknown"]
        contract["digest"] = task_rules._content_digest(contract["rules"], contract["checks"])
        self.task["plan"]["ruleContractDigest"] = contract["digest"]
        self.result["rule_contract_digest"] = contract["digest"]
        projection = check_results.build(self.task, self.result, self.context)
        self.assertTrue(projection["traceability"]["contract_errors"])
        self.assertEqual(projection["items"][0]["status"], "failed")
        self.assertIsNone(projection["items"][0]["binding"])
        self.assertFalse(projection["can_continue"])

    def test_manual_case_validation_does_not_rebuild_full_projection(self):
        projection = check_results.build(self.task, self.result, self.context)
        with mock.patch.object(check_results, "build", side_effect=AssertionError("full ledger rebuilt")):
            self.assertIsNotNone(scoped_manual_cases._current_rows(self.task, self.result, self.context, projection))
            omitted = copy.deepcopy(projection)
            omitted["items"].pop()
            self.assertIsNone(scoped_manual_cases._current_rows(self.task, self.result, self.context, omitted))
            forged = copy.deepcopy(projection)
            forged["items"][-1]["route"] = "notice"
            self.assertIsNone(scoped_manual_cases._current_rows(self.task, self.result, self.context, forged))
            self.task["plan"]["ruleContractDigest"] = "changed"
            self.assertIsNone(scoped_manual_cases._current_rows(self.task, self.result, self.context, projection))

    def test_snapshot_outputs_cannot_mutate_validated_rules(self):
        snapshot = task_rules.ReadSnapshot(self.task)
        snapshot.view()["rules"][0]["id"] = "foreign"
        snapshot.check_binding("inventory", "Daily")["rule_ids"].append("foreign")
        self.assertEqual(snapshot.resolve_rule_ids(["R-old"]), ["R-new"])
        self.assertEqual(snapshot.check_binding("inventory", "Daily")["rule_ids"], ["R-new"])


if __name__ == "__main__":
    unittest.main()
