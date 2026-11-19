"""Current ledger proof must remain visible beside stale recovery claims."""
from __future__ import annotations

import copy
import json
import unittest

import check_results
import task_rules


class RecheckCurrentEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.task = {"id": "current-evidence-fixture", "plan": {"approved": True},
                     "execution": {"recovery": {"issues": [
                         {"id": "old-missing", "status": "actionable", "finding": "历史缺少完整范围"}]}},
                     "verification": {"approved": False}}
        self.scopes = ["iOS；首次请求 × ATT/NOATT", "Android；重试、恢复及非参与路径"]
        self.bindings = [{"check_id": "CHK-SAME", "scope": scope, "rule_ids": ["R-SCOPE"],
                          "phase": "implementation", "required": True,
                          "pass_criteria": criteria} for scope, criteria in zip(self.scopes, [
                              "独立核对两种授权状态的首次原生请求集合", "重试与恢复不绕过准入；排除路径保持"])]
        task_rules.update_from_discussion(self.task, {"rule_contract": {
            "rules": [{"id": "R-SCOPE", "statement": "各范围分别验证请求准入",
                       "applies_to": ["首轮", "恢复"], "excludes": [],
                       "expected_behavior": "原生请求只在符合准入时派发", "source": "独立固定需求"}],
            "checks": self.bindings}}, "proposed")
        task_rules.confirm(self.task, "approved")
        self.digest = task_rules.current_digest(self.task)
        self.task["plan"]["ruleContractDigest"] = self.digest
        self.context = {"worktree": "/private/tmp/current-evidence", "head": "current-head",
                        "code_digest": "current-code", "plan_digest": "current-plan",
                        "attachment_digest": "attachments"}
        self.verification_context = {"worktree": self.context["worktree"],
                                     "source_revision": "content-v1:current", "plan_revision": "current-plan"}
        self.records = [self.record(scope, index) for index, scope in enumerate(self.scopes)]
        self.result = {"rule_contract_digest": self.digest, "verification": self.records,
                       "manual_cases": [], "verification_history": [{"status": "failed", "result": "first failure"}]}
        self.task["execution"]["result"] = self.result
        self.rebuild()

    def record(self, scope, index):
        return {"check_id": "CHK-SAME", "scope": scope, "check": "准入检查",
                "status": "passed", "command": "python3 -B Tools/check_admission.py",
                "evidence": ["exit 0; CHK-SAME PASS; first request assertions",
                             "exit 0; CHK-SAME PASS; retry and resume assertions"][index],
                "result": ["首次请求集合已逐项核对，设备仍待验收", "恢复调用链已核对，实际 SDK 时序仍待验收"][index],
                "verification_context": {**self.verification_context, "run_id": "actual-round-2",
                                         "recorded_at": "2026-11-03T17:25:24+08:00",
                                         "rule_contract_digest": self.digest}}

    def rebuild(self):
        self.task["execution"]["checkResults"] = check_results.build(
            self.task, self.result, self.context, verification_context=self.verification_context)

    def projection(self):
        text = check_results.recheck_evidence_prompt(self.task)
        return text, json.loads(text[text.index("\n{") + 1:])

    def test_zero_blocking_still_exposes_exact_current_records_and_original_evidence(self):
        self.assertEqual(self.task["execution"]["checkResults"]["counts"]["blocking"], 0)
        self.assertEqual(check_results.recovery_prompt(self.task), "")
        before = copy.deepcopy(self.task)
        text, payload = self.projection()
        rows = payload["required_implementation_checks"]
        self.assertEqual([row["scope"] for row in rows], self.scopes)
        self.assertEqual([row["ledger_match"] for row in rows], ["exact", "exact"])
        for index, row in enumerate(rows):
            self.assertEqual((row["status"], row["source"], row["route"], row["freshness"]["status"]),
                             ("passed", "reported", "passed", "current"))
            self.assertEqual(row["verification_record"], self.records[index])
            self.assertEqual(row["binding"]["pass_criteria"], self.bindings[index]["pass_criteria"])
        self.assertNotIn(self.scopes[0], self.records[0]["evidence"])
        self.assertIn("脚本 stdout 是否打印 scope", text)
        self.assertIn("不能无视已补齐记录而继续判定缺项", text)
        self.assertIn("这些状态本身不能代替证据", text)
        self.assertIn("不直接关闭任何 issue", text)
        self.assertEqual(payload["basis"], self.context)
        self.assertEqual(self.task, before)

    def test_stale_passed_failed_and_missing_records_keep_their_gate_and_evidence(self):
        variants = ["stale", "unknown", "failed", "missing", "empty_evidence"]
        original = copy.deepcopy(self.records)
        for variant in variants:
            with self.subTest(variant=variant):
                self.records[:] = copy.deepcopy(original)
                if variant == "stale":
                    self.records[0]["verification_context"]["source_revision"] = "content-v1:old"
                elif variant == "unknown":
                    self.records[0]["verification_context"].pop("run_id")
                elif variant == "failed":
                    self.records[0].update(status="failed", evidence="exit 1; forbidden request observed")
                elif variant == "missing":
                    self.records.pop(0)
                else:
                    self.records[0]["evidence"] = ""
                self.rebuild()
                before = copy.deepcopy(self.task)
                _, payload = self.projection()
                row = next(row for row in payload["required_implementation_checks"] if row["scope"] == self.scopes[0])
                self.assertEqual(row["route"], "blocking")
                if variant == "missing":
                    self.assertEqual((row["status"], row["freshness"]["status"], row["ledger_match"]),
                                     ("skipped", "missing", "missing"))
                    self.assertIsNone(row["verification_record"])
                else:
                    self.assertEqual(row["ledger_match"], "exact")
                    self.assertEqual(row["verification_record"], self.records[0])
                    if variant == "stale":
                        self.assertEqual(row["freshness"]["status"], "stale")
                    if variant == "unknown":
                        self.assertEqual(row["freshness"]["status"], "unknown")
                    if variant == "failed":
                        self.assertEqual(row["status"], "failed")
                self.assertEqual(self.task, before)

    def test_wrong_index_changed_evidence_or_mismatched_binding_cannot_supply_proof(self):
        initial_task = copy.deepcopy(self.task)
        for variant in ("index", "negative_index", "boolean_index", "evidence", "scope", "binding"):
            with self.subTest(variant=variant):
                self.task = copy.deepcopy(initial_task)
                row = self.task["execution"]["checkResults"]["items"][0]
                record = self.task["execution"]["result"]["verification"][0]
                if variant in ("index", "negative_index", "boolean_index"):
                    row["verification_index"] = {"index": 1, "negative_index": -1, "boolean_index": True}[variant]
                elif variant == "binding":
                    row["binding"]["scope"] = "另一批准范围"
                else:
                    record[variant] = "changed after projection"
                before = copy.deepcopy(self.task)
                _, payload = self.projection()
                selected = payload["required_implementation_checks"][0]
                self.assertEqual(selected["ledger_match"], "mismatch")
                self.assertIsNone(selected["verification_record"])
                self.assertEqual(self.task, before)

    def test_only_required_implementation_rows_are_selected_without_truncating_proof(self):
        self.records[1]["evidence"] = "scope-specific independent observation;" * 1000
        self.rebuild()
        rows = self.task["execution"]["checkResults"]["items"]
        rows.append({**copy.deepcopy(rows[0]), "binding": {**self.bindings[0], "required": False}})
        rows.append({**copy.deepcopy(rows[0]), "binding": {**self.bindings[0], "phase": "acceptance"}})
        rows.append({**copy.deepcopy(rows[0]), "binding": None})
        before = copy.deepcopy(self.task)
        _, payload = self.projection()
        selected = payload["required_implementation_checks"]
        self.assertEqual(len(selected), 2)
        self.assertEqual(selected[1]["verification_record"]["evidence"], self.records[1]["evidence"])
        self.assertEqual(self.task, before)

    def test_contract_errors_remain_visible_alongside_current_rows(self):
        self.result["rule_contract_digest"] = "previous-rules"
        self.rebuild()
        before = copy.deepcopy(self.task)
        _, payload = self.projection()
        self.assertGreater(payload["counts"]["blocking"], 0)
        self.assertTrue(payload["contract_errors"])
        self.assertEqual(len(payload["required_implementation_checks"]), 2)
        self.assertEqual(self.task, before)

    def test_absent_or_unbound_projection_does_not_invent_evidence(self):
        for task in ({}, {"execution": {"checkResults": {"items": []}}},
                     {"execution": {"checkResults": {"items": [{"binding": None}]}}}):
            before = copy.deepcopy(task)
            self.assertEqual(check_results.recheck_evidence_prompt(task), "")
            self.assertEqual(task, before)


if __name__ == "__main__":
    unittest.main()
