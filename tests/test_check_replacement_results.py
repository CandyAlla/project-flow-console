"""Approved replacements retire gates without changing the original ledger."""
from __future__ import annotations

import copy
import unittest

import check_results
import task_rules


class CheckReplacementResultsTests(unittest.TestCase):
    def setUp(self):
        self.task = {"id": "replacement-evidence"}
        self.rule = {"id": "R-price", "statement": "核对广告价格", "applies_to": ["广告"],
                     "excludes": [], "expected_behavior": "遵循批准价格口径", "source": "用户批准价格规则"}
        self.old = {"check_id": "price.original", "scope": "原价格口径", "rule_ids": ["R-price"],
                    "phase": "implementation", "required": True, "pass_criteria": "核对原价格口径"}
        self.new = {**self.old, "check_id": "price.current", "scope": "当前价格口径",
                    "pass_criteria": "核对当前价格口径",
                    "supersedes": [{"check_id": self.old["check_id"], "scope": self.old["scope"]}],
                    "change_reason": "用户确认价格口径已替换"}
        self.context = {"worktree": "/private/tmp/replacement-checks", "head": "head",
                        "code_digest": "code", "plan_digest": "plan", "attachment_digest": ""}
        self.verification_context = {"worktree": self.context["worktree"], "source_revision": "current",
                                     "reuse_context_revision": "current-materials-and-approval"}
        self.approve([self.old])
        self.approve([self.new])

    def approve(self, checks):
        task_rules.update_from_discussion(
            self.task, {"rule_contract": {"rules": [self.rule], "checks": checks}}, "updated")
        self.task["plan"] = {"ruleContractDigest": task_rules.plan_binding(self.task)}
        task_rules.confirm(self.task, "approved")

    def receipt(self, check, status="passed", **changes):
        return {"check_id": check["check_id"], "scope": check["scope"], "check": "价格检查",
                "status": status, "command": "python3 price_check.py", "evidence": "实际检查结果：通过",
                "result": "original execution outcome", "verification_context": {
                    **self.verification_context, "run_id": "real-current-run",
                    "rule_contract_digest": task_rules.current_digest(self.task)}, **changes}

    def result(self, new=None, old=None):
        return {"verification": [old or self.receipt(self.old, "failed", evidence="原价格断言失败"),
                                  new or self.receipt(self.new)], "manual_cases": [],
                "rule_contract_digest": task_rules.current_digest(self.task),
                "verification_history": [{"item": {"status": "failed", "result": "prior failure"}}]}

    def build(self, result):
        before = copy.deepcopy((self.task, result, self.context, self.verification_context))
        projection = check_results.build(self.task, result, self.context,
                                          verification_context=self.verification_context)
        self.assertEqual((self.task, result, self.context, self.verification_context), before)
        return projection

    def assert_old_blocks(self, result):
        projection = self.build(result)
        self.assertEqual(projection["items"][0]["route"], "blocking")
        self.assertNotIn("superseded_by", projection["items"][0])
        self.assertFalse(projection["can_continue"])

    def test_current_approved_replacement_retires_only_gate_and_links_real_evidence(self):
        result = self.result()
        projection = self.build(result)
        old, new = projection["items"]
        self.assertEqual((old["status"], old["route"], old["source"]), ("failed", "notice", "reported"))
        self.assertEqual((new["status"], new["route"]), ("passed", "passed"))
        self.assertEqual(old["evidence"], ["原价格断言失败"])
        self.assertEqual(old["record_id"], check_results._digest(result["verification"][0]))
        self.assertEqual(old["verification_index"], 0)
        self.assertEqual(old["superseded_by"], {
            "check_id": self.new["check_id"], "scope": self.new["scope"], "record_id": new["record_id"],
            "verification_index": 1, "rule_contract_digest": task_rules.current_digest(self.task),
            "evidence": ["实际检查结果：通过"],
            "approval_chain": [{
                "from": {"check_id": self.old["check_id"], "scope": self.old["scope"]},
                "to": {"check_id": self.new["check_id"], "scope": self.new["scope"]},
                "source_revision": 1, "source_digest": self.task["ruleContract"]["history"][0]["digest"],
                "approved_revision": 2, "approved_digest": self.task["ruleContract"]["digest"],
                "confirmed_at": "approved", "change_reason": self.new["change_reason"],
            }]})
        self.assertIn("当前批准契约", old["reason"])
        self.assertIn("原状态与失败记录保留", old["reason"])
        self.assertEqual(projection["counts"]["blocking"], 0)
        self.assertTrue(projection["can_continue"])

    def test_contract_draft_invalid_or_unbound_does_not_retire(self):
        approved = copy.deepcopy(self.task)
        result = self.result()
        mutations = [lambda: self.task["ruleContract"].update(status="draft"),
                     lambda: self.task["ruleContract"].update(digest="broken"),
                     lambda: self.task["plan"].update(ruleContractDigest="old")]
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                self.task = copy.deepcopy(approved)
                mutation()
                self.assert_old_blocks(result)

    def test_top_level_result_must_bind_current_rules(self):
        for digest in (None, "previous"):
            with self.subTest(digest=digest):
                result = self.result()
                result["rule_contract_digest"] = digest
                self.assert_old_blocks(result)

    def test_stale_unknown_and_missing_run_cannot_retire(self):
        for changes in ({"source_revision": "old"}, {"source_revision": ""}, {"run_id": ""},
                        {"rule_contract_digest": "previous"}, {"rule_contract_digest": ""},
                        {"worktree": "/different"}):
            with self.subTest(changes=changes):
                new = self.receipt(self.new)
                new["verification_context"].update(changes)
                self.assert_old_blocks(self.result(new=new))
        self.assert_old_blocks(self.result(new=self.receipt(self.new, verification_context=None)))

    def test_missing_evidence_or_nonpassing_result_cannot_retire(self):
        for evidence in ("", " \n", None, ["pass"], {"result": "pass"}):
            with self.subTest(evidence=evidence):
                self.assert_old_blocks(self.result(new=self.receipt(self.new, evidence=evidence)))
        for status in ("failed", "skipped", "unknown"):
            with self.subTest(status=status):
                self.assert_old_blocks(self.result(new=self.receipt(self.new, status)))

    def test_changed_or_unobserved_external_materials_cannot_retire(self):
        for revision in (None, "", "previous-materials"):
            with self.subTest(recorded_revision=revision):
                new = self.receipt(self.new)
                new["verification_context"]["reuse_context_revision"] = revision
                self.assert_old_blocks(self.result(new=new))
        result = self.result()
        for revision in (None, "", "changed-materials"):
            with self.subTest(current_revision=revision):
                self.verification_context["reuse_context_revision"] = revision
                self.assert_old_blocks(result)

    def test_absent_or_ambiguous_replacement_cannot_retire(self):
        result = self.result()
        result["verification"].pop()
        self.assert_old_blocks(result)
        for status in ("passed", "failed"):
            with self.subTest(duplicate_status=status):
                result = self.result()
                result["verification"].append(self.receipt(self.new, status))
                self.assert_old_blocks(result)

    def test_replacement_receipt_requires_exact_current_pair(self):
        for changes in ({"scope": "其他价格口径"}, {"scope": self.new["scope"] + " "},
                        {"check_id": "price.other"}):
            with self.subTest(changes=changes):
                self.assert_old_blocks(self.result(new=self.receipt(self.new, **changes)))

    def test_old_pair_does_not_match_other_scope_or_trimmed_scope(self):
        for scope in ("其他价格口径", self.old["scope"] + " "):
            with self.subTest(scope=scope):
                self.assert_old_blocks(self.result(old=self.receipt(self.old, "failed", scope=scope)))

    def test_model_supersedes_and_route_claims_cannot_replace_approval(self):
        self.task = {"id": "model-only-replacement"}
        self.approve([self.old, {key: value for key, value in self.new.items()
                                 if key not in {"supersedes", "change_reason"}}])
        new = self.receipt(self.new, supersedes=self.new["supersedes"], route="passed", source="observed")
        old = self.receipt(self.old, "failed", route="notice", superseded_by=new)
        self.assert_old_blocks(self.result(new=new, old=old))

    def test_same_check_id_with_explicit_approved_scope_replacement_is_supported(self):
        self.task = {"id": "same-id-scope-correction"}
        self.approve([self.old])
        self.new["check_id"] = self.old["check_id"]
        self.approve([self.new])
        projection = self.build(self.result())
        self.assertEqual([row["route"] for row in projection["items"]], ["notice", "passed"])

    def test_optional_replacement_still_requires_current_actual_evidence(self):
        self.task = {"id": "optional-replacement"}
        self.old["required"] = self.new["required"] = False
        self.approve([self.old])
        self.approve([self.new])
        new = self.receipt(self.new, evidence="")
        # Optional passes normally stay route=passed; retirement needs stronger proof.
        self.assertEqual(self.build(self.result(new=new))["items"][1]["route"], "passed")
        self.assert_old_blocks(self.result(new=new))
        self.assertEqual(self.build(self.result())["items"][0]["route"], "notice")

    def test_complete_approved_history_supports_transitive_replacement(self):
        latest = {**self.new, "check_id": "price.latest", "scope": "最新口径",
                  "supersedes": [{"check_id": self.new["check_id"], "scope": self.new["scope"]}]}
        self.approve([latest])
        result = self.result(new=self.receipt(latest))
        result["verification"].append(self.receipt(self.new, "failed"))
        projection = self.build(result)
        self.assertEqual([row["route"] for row in projection["items"]], ["notice", "passed", "notice"])
        self.assertTrue(projection["can_continue"])
        self.assertEqual(len(projection["items"][0]["superseded_by"]["approval_chain"]), 2)

    def test_malformed_original_status_remains_blocking(self):
        self.assert_old_blocks(self.result(old=self.receipt(self.old, status=[])))


if __name__ == "__main__":
    unittest.main()
