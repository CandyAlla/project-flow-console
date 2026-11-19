from __future__ import annotations

import copy
import unittest

import check_results
import task_rules
import verification_results


class EvidenceTraceabilityTests(unittest.TestCase):
    def setUp(self):
        self.task = {"id": "evidence-task"}
        self.rule = {"id": "R-inventory", "statement": "扣库存但不增加实验次数", "applies_to": ["Daily"],
                     "excludes": [], "expected_behavior": "道具库存减一，实验次数不变", "source": "用户确认的规则"}
        self.check = {"check_id": "inventory.behavior", "scope": "Daily", "rule_ids": ["R-inventory"],
                      "phase": "implementation", "required": True, "pass_criteria": "库存减一，次数不变"}
        self.approve()
        self.current = {"worktree": "/tmp/evidence-repo", "source_revision": "content-v1:current", "plan_revision": "plan-current"}
        self.case = {"title": "Daily 道具", "steps": ["使用一次道具"], "expected": "库存减一，次数不变",
                     "required": True, "rule_ids": ["R-inventory"]}
        self.row = {"check_id": self.check["check_id"], "scope": "Daily", "check": "库存测试", "status": "passed",
                    "command": "python3 verify_inventory.py", "result": "1 passed", "evidence": "exit 0; inventory=9, count=0",
                    "verification_context": {**self.current, "run_id": "actual-run", "rule_contract_digest": self.digest}}
        self.result = {"verification": [self.row], "manual_cases": [self.case], "rule_contract_digest": self.digest,
                       "verification_history": [{"item": {"status": "failed", "evidence": "original failure"}}]}

    @property
    def digest(self):
        return task_rules.current_digest(self.task)

    def approve(self):
        task_rules.update_from_discussion(self.task, {"rule_contract": {"rules": [self.rule], "checks": [self.check]}}, "now")
        task_rules.confirm(self.task, "approved")
        self.task["plan"] = {"ruleContractDigest": self.digest}

    def build(self, current=True):
        before = copy.deepcopy((self.task, self.result, self.current))
        result = check_results.build(self.task, self.result, {"worktree": self.current["worktree"]},
                                     verification_context=self.current if current else None)
        self.assertEqual((self.task, self.result, self.current), before)
        return result

    def test_exact_rule_check_scope_links_keep_reported_evidence_and_pending_manual_case(self):
        view = self.build()
        trace = view["traceability"]["rules"][0]
        self.assertEqual(trace["rule_id"], "R-inventory")
        self.assertEqual(trace["expected_behavior"], "道具库存减一，实验次数不变")
        self.assertEqual(trace["state"], "pending")
        row = trace["checks"][0]["rows"][0]
        self.assertEqual((row["route"], row["source"], row["freshness"]["status"]), ("passed", "reported", "current"))
        self.assertEqual(trace["manual_cases"][0]["status"], "pending")
        self.assertTrue(trace["gaps"])
        self.assertTrue(view["can_continue"])

    def test_dirty_source_or_changed_plan_invalidates_pass_without_changing_ledger(self):
        for field in ("source_revision", "plan_revision", "worktree"):
            for phase in ("implementation", "acceptance"):
                with self.subTest(field=field, phase=phase):
                    self.check["phase"] = phase
                    self.approve()
                    self.result["rule_contract_digest"] = self.digest
                    self.row["verification_context"] = {**self.current, "run_id": "actual-run", "rule_contract_digest": self.digest,
                                                         field: "stale-value"}
                    row = self.build()["items"][0]
                    self.assertEqual(row["status"], "passed")
                    self.assertEqual(row["freshness"]["status"], "stale")
                    self.assertEqual(row["route"], "blocking" if phase == "implementation" else "verification")

    def test_missing_current_context_and_old_missing_provenance_fail_closed(self):
        self.assertEqual(self.build(current=False)["items"][0]["route"], "blocking")
        for field in ("run_id", "source_revision", "worktree", "plan_revision"):
            with self.subTest(field=field):
                recorded = self.row["verification_context"].copy()
                self.row["verification_context"].pop(field)
                self.assertEqual(self.build()["items"][0]["route"], "blocking")
                self.row["verification_context"] = recorded

    def test_real_failed_result_is_never_weakened_by_staleness(self):
        self.row.update(status="failed", evidence="actual failure")
        self.row["verification_context"]["source_revision"] = "old"
        view = self.build()
        self.assertEqual(view["items"][0]["route"], "blocking")
        self.assertEqual(view["traceability"]["rules"][0]["state"], "blocked")
        self.assertIn("检查仍有失败", view["items"][0]["reason"])

    def test_old_rule_evidence_is_not_labeled_current_when_source_is_unchanged(self):
        self.row["verification_context"]["rule_contract_digest"] = "old-rule-version"
        row = self.build()["items"][0]
        self.assertEqual((row["route"], row["freshness"]["status"]), ("blocking", "stale"))

    def test_wrong_scope_cannot_cover_required_rule(self):
        self.row["scope"] = "PVP"
        view = self.build()
        self.assertFalse(view["can_continue"])
        trace = view["traceability"]["rules"][0]
        self.assertEqual(trace["checks"][0]["rows"][0]["source"], "required_contract")
        self.assertEqual(view["traceability"]["unmapped_check_ids"], [view["items"][0]["record_id"]])

    def test_unmapped_rule_has_visible_gap_not_manufactured_success(self):
        extra = {**self.rule, "id": "R-restart", "expected_behavior": "重启后不重复扣除"}
        task_rules.update_from_discussion(self.task, {"rule_contract": {"rules": [extra], "checks": []}}, "later")
        task_rules.confirm(self.task, "approved")
        self.task["plan"]["ruleContractDigest"] = self.digest
        self.result["rule_contract_digest"] = self.digest
        self.row["verification_context"]["rule_contract_digest"] = self.digest
        trace = self.build()["traceability"]["rules"][1]
        self.assertEqual(trace["state"], "unmapped")
        self.assertTrue(trace["gaps"])

    def test_manual_approval_requires_same_cases_source_and_rules_for_current_display(self):
        self.task["verification"] = {"approved": True, "checks": [True], "ruleContractDigest": self.digest,
                                     "note": "实测库存 10→9，次数仍为 0", "verification_context": self.current.copy(),
                                     "case_digest": verification_results.manual_cases_digest([self.case], self.digest)}
        case = self.build()["traceability"]["rules"][0]["manual_cases"][0]
        self.assertEqual((case["status"], case["freshness"]["status"]), ("approved", "current"))
        self.case["expected"] = "补充后的不同预期"
        case = self.build()["traceability"]["rules"][0]["manual_cases"][0]
        self.assertEqual(case["status"], "stale")
        self.assertTrue(self.task["verification"]["approved"])

    def test_old_manual_approval_is_historical_not_retroactively_revoked(self):
        self.task["verification"] = {"approved": True, "checks": [True], "ruleContractDigest": self.digest}
        case = self.build()["traceability"]["rules"][0]["manual_cases"][0]
        self.assertTrue(case["approval_recorded"])
        self.assertEqual((case["status"], case["freshness"]["status"]), ("unverified", "unknown"))
        self.assertTrue(self.task["verification"]["approved"])

    def test_optional_and_legacy_pass_routing_stays_compatible(self):
        self.check["required"] = False
        self.approve()
        self.result["rule_contract_digest"] = self.digest
        self.row["verification_context"] = {}
        self.assertEqual(self.build()["items"][0]["route"], "passed")
        self.task.pop("ruleContract")
        self.result["manual_cases"] = []
        self.assertEqual(self.build()["items"][0]["route"], "passed")
        self.assertEqual(self.build()["traceability"]["status"], "legacy")


if __name__ == "__main__":
    unittest.main()
