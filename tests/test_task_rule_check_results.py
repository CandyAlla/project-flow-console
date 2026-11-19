"""Independent gate tests: rule intent cannot manufacture execution evidence."""
from __future__ import annotations

import copy
import unittest

import check_results
import task_rules
import verification_results


class TaskRuleCheckResultsTests(unittest.TestCase):
    def setUp(self):
        self.task = {"id": "isolated-rule-checks"}
        self.rule = {"id": "R-count", "statement": "只统计主线实验次数",
                     "applies_to": ["主线"], "excludes": ["Daily", "PVP"],
                     "expected_behavior": "Daily/PVP实验次数不增加，实际道具库存照常扣除",
                     "source": "用户：PVP和Daily不计入，库存照常扣。"}
        self.check = {"check_id": "counter.behavior", "rule_ids": ["R-count"], "scope": "主线",
                      "phase": "implementation", "required": True, "pass_criteria": "主线开局计数加一"}
        self.context = {"worktree": "/private/tmp/rule-checks", "head": "head", "code_digest": "source",
                        "plan_digest": "plan", "attachment_digest": ""}
        self.verification_context = {"worktree": "/private/tmp/rule-checks", "source_revision": "source"}
        self.approve([self.check])

    def approve(self, checks):
        task_rules.update_from_discussion(self.task, {"rule_contract": {"rules": [self.rule], "checks": checks}}, "now")
        self.task["plan"] = {"ruleContractDigest": task_rules.plan_binding(self.task)}
        task_rules.confirm(self.task, "approved")

    def row(self, status="passed", **changes):
        return {"check_id": "counter.behavior", "scope": "主线", "check": "计数行为检查",
                "command": "python3 Tools/check_counter.py", "evidence": "exit 0: counter assertions",
                "status": status, "result": "original recorded outcome",
                "verification_context": {"run_id": "original", "source_revision": "source",
                    "worktree": "/private/tmp/rule-checks",
                    "rule_contract_digest": task_rules.current_digest(self.task)}, **changes}

    def result(self, rows):
        return {"verification": copy.deepcopy(rows), "manual_cases": [],
                "rule_contract_digest": task_rules.current_digest(self.task),
                "verification_history": [{"item": {"status": "failed", "result": "prior failure"}}]}

    def build(self, result):
        before = copy.deepcopy((self.task, result, self.context))
        value = check_results.build(self.task, result, self.context,
                                    verification_context=self.verification_context)
        self.assertEqual((self.task, result, self.context), before)
        return value

    def test_failed_never_becomes_nonblocking_from_exclusion_phase_or_optional_intent(self):
        for phase in ("implementation", "acceptance"):
            for required in (True, False):
                with self.subTest(phase=phase, required=required):
                    self.approve([{**self.check, "phase": phase, "required": required, "scope": "Daily"}])
                    result = self.result([self.row("failed", scope="Daily", route="notice", source="observed")])
                    contract = self.build(result)
                    row = contract["items"][0]
                    self.assertEqual((row["status"], row["route"], row["source"]), ("failed", "blocking", "reported"))
                    self.assertFalse(contract["can_continue"])

    def test_required_implementation_skipped_is_blocking(self):
        result = self.result([self.row("skipped", command="", evidence="")])
        row = self.build(result)["items"][0]
        self.assertEqual((row["status"], row["route"]), ("skipped", "blocking"))
        self.assertIn("主线开局计数加一", row["next_action"])

    def test_recovery_reasons_distinguish_work_without_altering_routes(self):
        examples = [
            (self.row("failed"), "failed", "blocking"),
            (self.row("skipped", command="", evidence=""), "missing_result", "blocking"),
            (self.row(evidence=""), "missing_evidence", "blocking"),
            (self.row(verification_context={**self.row()["verification_context"], "source_revision": "old"}),
             "stale_evidence", "blocking"),
            (self.row(), "passed", "passed"),
        ]
        for check, category, route in examples:
            with self.subTest(category=category):
                row = self.build(self.result([check]))["items"][0]
                self.assertEqual((row["reason_category"], row["route"]), (category, route))
                self.assertTrue(row["recovery_issue_id"].startswith("check-gap-"))
        missing = self.build(self.result([]))["items"][0]
        self.assertEqual(missing["reason_category"], "missing_result")
        self.approve([{**self.check, "phase": "acceptance"}])
        waiting = self.build(self.result([]))["items"][0]
        self.assertEqual((waiting["reason_category"], waiting["route"]), ("pending_acceptance", "verification"))

    def test_projection_preserves_exact_scope_whitespace(self):
        scope = " 主线 "
        self.approve([{**self.check, "scope": scope}])
        row = self.build(self.result([self.row(scope=scope)]))["items"][0]
        self.assertEqual(row["scope"], scope)
        self.assertEqual(row["route"], "passed")

    def test_missing_required_implementation_creates_synthetic_row_not_raw_failure(self):
        result = self.result([])
        contract = self.build(result)
        self.assertEqual(contract["counts"]["blocking"], 1)
        row = contract["items"][0]
        self.assertIsNone(row["verification_index"])
        self.assertEqual((row["source"], row["status"]), ("required_contract", "skipped"))
        self.assertEqual(row["binding"]["rule_ids"], ["R-count"])
        self.assertEqual(result["verification"], [])

    def test_missing_acceptance_stays_verification_not_implementation_block(self):
        self.approve([{**self.check, "phase": "acceptance"}])
        contract = self.build(self.result([]))
        self.assertEqual(contract["counts"]["blocking"], 0)
        self.assertEqual(contract["counts"]["verification"], 1)
        self.assertEqual(contract["items"][0]["source"], "required_contract")
        self.assertTrue(contract["can_continue"])
        self.assertNotIn("verification", self.task)

    def test_unknown_or_malformed_manual_rule_refs_block(self):
        for refs in (["invented"], ["R-count", "invented"], "R-count", None, [False]):
            with self.subTest(refs=refs):
                result = self.result([self.row()])
                result["manual_cases"] = [{"title": "case", "rule_ids": refs, "required": True}]
                contract = self.build(result)
                synthetic = [item for item in contract["items"] if item["verification_index"] is None]
                self.assertTrue(any(item["route"] == "blocking" and item["source"] == "required_contract" for item in synthetic))
                self.assertFalse(contract["can_continue"])

    def test_known_historical_manual_refs_survive_replacement_without_case_mutation(self):
        original_case = {"title": "已批准的实际库存行为", "rule_ids": ["R-count"],
                         "required": True, "expected": "实际库存照常扣除"}
        for identity, previous in (("R-new", "R-count"), ("R-latest", "R-new")):
            replacement = {**self.rule, "id": identity, "supersedes": [previous], "source": "明确替换 " + previous}
            task_rules.update_from_discussion(self.task, {"rule_contract": {"rules": [replacement], "checks": []}}, "later")
        self.task["plan"]["ruleContractDigest"] = task_rules.plan_binding(self.task)
        task_rules.confirm(self.task, "approved")
        result = self.result([self.row()])
        result["manual_cases"] = [copy.deepcopy(original_case)]
        projection = self.build(result)
        self.assertTrue(projection["can_continue"])
        self.assertEqual(result["manual_cases"], [original_case])
        self.assertTrue(result["manual_cases"][0]["required"])
        self.assertEqual(projection["items"][0]["binding"]["rule_ids"], ["R-latest"])

    def test_missing_or_wrong_top_level_digest_remains_blocking(self):
        for digest in (None, "wrong-version"):
            with self.subTest(digest=digest):
                result = self.result([self.row()])
                if digest is None:
                    result.pop("rule_contract_digest")
                else:
                    result["rule_contract_digest"] = digest
                contract = self.build(result)
                self.assertFalse(contract["can_continue"])
                self.assertTrue(any(row["source"] == "required_contract" and row["route"] == "blocking"
                                    for row in contract["items"]))

    def test_malformed_contract_fails_closed_without_typeerror(self):
        good = copy.deepcopy(self.task["ruleContract"])
        for contract in (None, "not a dict", ["bad"], {}, {**good, "rules": None},
                         {**good, "rules": "text"}, {**good, "rules": [None]},
                         {**good, "checks": None}, {**good, "status": []}):
            with self.subTest(contract=contract):
                self.task["ruleContract"] = contract
                result = {"verification": [self.row("failed")], "manual_cases": []}
                value = self.build(result)
                self.assertFalse(value["can_continue"])
                self.assertEqual(value["items"][0]["route"], "blocking")
                self.assertTrue(any(row["source"] == "required_contract" for row in value["items"]))

    def test_exact_scope_binding_and_required_presence_do_not_collapse_same_id(self):
        self.approve([self.check, {**self.check, "scope": "Daily", "phase": "acceptance"}])
        contract = self.build(self.result([self.row("skipped", scope="Daily")]))
        self.assertEqual(contract["items"][0]["binding"]["phase"], "acceptance")
        self.assertEqual(contract["items"][0]["route"], "verification")
        self.assertTrue(any(item["scope"] == "主线" and item["verification_index"] is None and item["route"] == "blocking"
                            for item in contract["items"]))
        padded = self.build(self.result([self.row("passed", scope="主线 ")]))
        self.assertIsNone(padded["items"][0]["binding"])
        self.assertTrue(any(item["scope"] == "主线" and item["verification_index"] is None for item in padded["items"]))
        self.assertFalse(padded["can_continue"])

    def test_stale_required_pass_preserves_status_and_routes_by_phase(self):
        for phase in ("implementation", "acceptance"):
            for recorded in ({}, {"rule_contract_digest": "old-version"}):
                with self.subTest(phase=phase, recorded=recorded):
                    self.approve([{**self.check, "phase": phase}])
                    row = self.build(self.result([self.row(verification_context=recorded)]))["items"][0]
                    self.assertEqual(row["status"], "passed")
                    self.assertEqual(row["source"], "reported")
                    self.assertEqual(row["route"], "blocking" if phase == "implementation" else "verification")
                    self.assertIn("当前需求规则版本", row["reason"])

    def test_required_pass_needs_string_evidence_in_both_phases(self):
        for phase in ("implementation", "acceptance"):
            self.approve([{**self.check, "phase": phase}])
            for evidence in ("", " \n\t ", None, False, 1, [], ["exit 0"], {"result": "exit 0"}):
                for command in ("", "python3 Tools/check_counter.py"):
                    with self.subTest(phase=phase, evidence=evidence, command=command):
                        result = self.result([self.row(evidence=evidence, command=command)])
                        projection = self.build(result)
                        row = projection["items"][0]
                        self.assertEqual((row["status"], row["source"]), ("passed", "reported"))
                        self.assertEqual(row["route"], "blocking" if phase == "implementation" else "verification")
                        self.assertEqual(projection["can_continue"], phase == "acceptance")
                        self.assertIn("执行证据", row["reason"])
                        self.assertIn(self.check["pass_criteria"], row["next_action"])
            missing = self.row()
            missing.pop("evidence")
            self.assertNotEqual(self.build(self.result([missing]))["items"][0]["route"], "passed")

    def test_required_manual_or_source_check_can_pass_without_shell_command(self):
        for phase in ("implementation", "acceptance"):
            with self.subTest(phase=phase):
                self.approve([{**self.check, "phase": phase}])
                result = self.result([self.row(command="", evidence="主线入口源码核对：仅主线会增加计数；Daily/PvP 提前返回。")])
                self.assertEqual(self.build(result)["items"][0]["route"], "passed")

    def test_evidence_check_preserves_failure_and_stale_rule_priority(self):
        failed = self.build(self.result([self.row("failed", evidence="")]))["items"][0]
        self.assertEqual((failed["status"], failed["route"]), ("failed", "blocking"))
        self.assertIn("检查仍有失败", failed["reason"])
        stale = self.row(evidence="", verification_context={"rule_contract_digest": "old-version"})
        row = self.build(self.result([stale]))["items"][0]
        self.assertEqual(row["route"], "blocking")
        self.assertIn("当前需求规则版本", row["reason"])

    def test_optional_or_legacy_pass_keeps_compatible_routing_without_evidence(self):
        self.approve([{**self.check, "required": False}])
        self.assertEqual(self.build(self.result([self.row(evidence="")]))["items"][0]["route"], "passed")
        self.task.pop("ruleContract")
        self.assertEqual(self.build(self.result([self.row(evidence="")]))["items"][0]["route"], "passed")

    def test_new_global_digest_does_not_relabel_inherited_old_pass(self):
        old_digest = task_rules.current_digest(self.task)
        old_row = self.row()
        self.approve([{**self.check, "pass_criteria": "开局加一且跨进程恢复后仍只累计一次"}])
        digest = task_rules.current_digest(self.task)
        self.assertNotEqual(digest, old_digest)
        context = {"run_id": "new-run", "source_revision": "new-source", "rule_contract_digest": digest,
                   "worktree": "/private/tmp/rule-checks"}
        merged, history = verification_results.merge_verification([old_row], [], context=context)
        self.assertEqual(merged[0]["verification_context"]["rule_contract_digest"], old_digest)
        result = self.result(merged)
        result["verification_history"] = history
        self.assertFalse(self.build(result)["can_continue"])
        current, history = verification_results.merge_verification(merged, [self.row()], context=context, history=history)
        self.assertEqual(current[0]["verification_context"]["rule_contract_digest"], digest)
        self.verification_context["source_revision"] = "new-source"
        self.assertTrue(self.build(self.result(current))["can_continue"])
        self.assertEqual(history[0]["item"]["verification_context"]["rule_contract_digest"], old_digest)

    def test_model_row_context_is_never_adopted_as_new_version_provenance(self):
        forged = self.row(verification_context={"rule_contract_digest": task_rules.current_digest(self.task), "run_id": "fake"})
        for context in (None, {"run_id": "actual-run", "source_revision": "actual-source", "rule_contract_digest": "old-version"}):
            with self.subTest(context=context):
                merged, _ = verification_results.merge_verification([], [forged], context=context)
                self.assertFalse(self.build(self.result(merged))["can_continue"])
                self.assertNotEqual(merged[0].get("verification_context", {}).get("run_id"), "fake")

    def test_legacy_tasks_without_contract_keep_existing_routes(self):
        self.task.pop("ruleContract")
        rows = [self.row("passed"), self.row("skipped"), self.row("failed")]
        contract = self.build({"verification": rows})
        self.assertEqual([item["route"] for item in contract["items"]], ["passed", "verification", "blocking"])
        self.assertTrue(all(item["verification_index"] is not None for item in contract["items"]))


if __name__ == "__main__":
    unittest.main()
