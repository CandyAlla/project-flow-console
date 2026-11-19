"""Recovery guidance must retain exact identities without manufacturing evidence."""
from __future__ import annotations

import copy
import json
import unittest

import check_results
import task_rules


class CheckBindingRecoveryPromptTests(unittest.TestCase):
    def setUp(self):
        self.first = {
            "check_id": "CHK-BOUNDARY", "scope": " iOS；首次请求 × ATT/NOATT ",
            "source": "required_contract", "status": "skipped", "route": "blocking",
            "reason": "该精确范围缺少结果", "next_action": "分别核对首次请求和两种授权状态",
            "binding": {"phase": "implementation", "required": True,
                        "pass_criteria": "独立核对允许和禁止请求集合", "rule_ids": ["R-ADMISSION"]},
        }
        self.second = {
            "check_id": "CHK-BOUNDARY", "scope": "Android；重试与前后台恢复",
            "source": "required_contract", "status": "skipped", "route": "blocking",
            "reason": "第二个批准范围也缺少结果", "next_action": "核对重试和恢复调用链",
            "binding": {"phase": "implementation", "required": True,
                        "pass_criteria": "原生调用不绕过准入", "rule_ids": ["R-ADMISSION"]},
        }
        self.failed = {
            "check_id": "CHECK-SAVE", "check": "存档检查", "scope": "旧版本升级",
            "source": "reported", "status": "failed", "route": "blocking",
            "reason": "仍有实际失败", "next_action": "核对首个失败并实际重跑", "binding": None,
        }
        self.task = {"execution": {
            "checkResults": {"items": [self.first, self.second, self.failed,
                                      {"check_id": "WAIT-DEVICE", "route": "verification"},
                                      {"check_id": "OLD-LOG", "route": "notice"}]},
            "result": {"verification": [copy.deepcopy(self.failed)],
                       "verification_history": [{"status": "failed", "result": "原始失败"}]},
        }, "verification": {"approved": False}}

    def test_complete_projection_keeps_same_id_scopes_and_original_failures(self):
        before = copy.deepcopy(self.task)
        text = check_results.recovery_prompt(self.task)
        projected = json.loads(text[text.index("\n[") + 1:])
        self.assertEqual([row.pop("recovery_issue_id") for row in projected], [
            "check-gap-6882f8785edd52eff0f01c91b7ad7f86643a711c266419a88c213c2f23071d2c",
            "check-gap-2c1f69b7488aee8ad5b9025beb177493ac08a7c45ad5b085c022ecae4b527de3",
            "check-gap-5bc9d31dbafc16285bfe0f09ac5e97feec5d0d07d282fc07fdaa188ae656a18f",
        ])
        self.assertEqual(projected, [
            {"check_id": "CHK-BOUNDARY", "scope": " iOS；首次请求 × ATT/NOATT ",
             "source": "required_contract", "status": "skipped", "reason": "该精确范围缺少结果",
             "next_action": "分别核对首次请求和两种授权状态",
             "binding": {"phase": "implementation", "required": True,
                         "pass_criteria": "独立核对允许和禁止请求集合"}},
            {"check_id": "CHK-BOUNDARY", "scope": "Android；重试与前后台恢复",
             "source": "required_contract", "status": "skipped", "reason": "第二个批准范围也缺少结果",
             "next_action": "核对重试和恢复调用链",
             "binding": {"phase": "implementation", "required": True,
                         "pass_criteria": "原生调用不绕过准入"}},
            {"check_id": "CHECK-SAVE", "scope": "旧版本升级", "source": "reported", "status": "failed",
             "reason": "仍有实际失败", "next_action": "核对首个失败并实际重跑", "binding": None},
        ])
        self.assertIn("保持 actionable", text)
        self.assertIn("resolved 不能替代账本", text)
        self.assertIn("禁止复制通过结论", text)
        self.assertEqual(self.task, before)

    def test_recovery_issue_ids_preserve_full_identity_and_survive_row_reordering(self):
        def projection():
            text = check_results.recovery_prompt(self.task)
            return json.loads(text[text.index("\n[") + 1:])

        initial = {(row["check_id"], row["scope"]): row["recovery_issue_id"] for row in projection()}
        rows = self.task["execution"]["checkResults"]["items"]
        rows.reverse()
        self.first["reason"] = "同一检查的新观察说明"
        reordered = {(row["check_id"], row["scope"]): row["recovery_issue_id"] for row in projection()}
        self.assertEqual(reordered, initial)
        self.assertEqual(len(set(initial.values())), 3)
        rows.append({**self.first, "scope": self.first["scope"].strip()})
        rows.extend([{**self.first, "check_id": "AB", "scope": "C"},
                     {**self.first, "check_id": "A", "scope": "BC"}])
        expanded = projection()
        self.assertEqual(len({row["recovery_issue_id"] for row in expanded}), 6)
        self.assertEqual(expanded[-3]["scope"], "iOS；首次请求 × ATT/NOATT")

    def test_repeated_nonfailed_identity_is_one_recovery_obligation_with_all_ledger_rows(self):
        self.task["execution"]["checkResults"]["items"] = [
            {**self.first, "record_id": "first-record"},
            {**self.first, "record_id": "second-record", "reason": "第二条独立记录"},
            {**self.first, "record_id": "first-record"},
        ]
        before = copy.deepcopy(self.task)
        text = check_results.recovery_prompt(self.task)
        projected = json.loads(text[text.index("\n[") + 1:])
        self.assertEqual(len(projected), 1)
        self.assertEqual(len(projected[0]["ledger_records"]), 3)
        self.assertEqual({record["record_id"] for record in projected[0]["ledger_records"]},
                         {"first-record", "second-record"})
        self.assertTrue(all(row["scope"] == self.first["scope"] for row in projected))
        self.assertEqual(self.task, before)
        self.task["execution"]["checkResults"]["items"].reverse()
        changed = check_results.recovery_prompt(self.task)
        reordered = json.loads(changed[changed.index("\n[") + 1:])
        self.assertEqual({row["recovery_issue_id"] for row in reordered},
                         {row["recovery_issue_id"] for row in projected})

    def test_independent_failed_records_of_one_scope_keep_separate_recovery_ids(self):
        self.task["execution"]["checkResults"]["items"] = [
            {**self.failed, "record_id": "failure-one"},
            {**self.failed, "record_id": "failure-two"},
        ]
        text = check_results.recovery_prompt(self.task)
        projected = json.loads(text[text.index("\n[") + 1:])
        self.assertEqual(len(projected), 2)
        self.assertEqual(len({row["recovery_issue_id"] for row in projected}), 2)
        self.assertTrue(all(row["status"] == "failed" for row in projected))

    def test_guidance_preserves_old_blocker_ids_and_distinguishes_output_schemas(self):
        self.task["execution"]["blockerRecheck"] = {"blockers": [
            {"id": "CHK-BOUNDARY", "finding": "此前缺少全部范围"},
            {"id": "check-gap-6882f8785edd52eff0f01c91b7ad7f86643a711c266419a88c213c2f23071d2c",
             "finding": "已用完整身份生成的问题"},
        ]}
        before = copy.deepcopy(self.task)
        text = check_results.recovery_prompt(self.task)
        self.assertIn("新增缺口的 checks[].id 必须逐字使用下列 recovery_issue_id", text)
        self.assertIn("旧阻塞清单中的所有原 id 仍须原样输出，每个 id 仅出现一次", text)
        self.assertIn("则复用该 id 一次", text)
        self.assertIn("服务端已归一的别名不得再次新增", text)
        self.assertIn("未由服务端确认归属的旧 id 仍保留", text)
        self.assertIn("checks[].id 不得重复", text)
        self.assertIn("不得把 recovery_issue_id 写入 verification.check_id", text)
        self.assertEqual(self.task, before)

    def test_all_blocking_scopes_are_present_without_display_length_limit(self):
        rows = self.task["execution"]["checkResults"]["items"]
        for number in range(30):
            rows.append({**self.first, "scope": f"批准范围 {number}：" + "独立场景、" * 100})
        before = copy.deepcopy(self.task)
        text = check_results.recovery_prompt(self.task)
        projected = json.loads(text[text.index("\n[") + 1:])
        self.assertEqual(len(projected), 33)
        self.assertEqual(projected[-1]["scope"], "批准范围 29：" + "独立场景、" * 100)
        self.assertEqual(self.task, before)

    def test_messages_distinguish_missing_evidence_and_failure_without_collapsing_scopes(self):
        first = check_results.blocker_message(self.first)
        second = check_results.blocker_message(self.second)
        failed = check_results.blocker_message(self.failed)
        self.assertTrue(first.startswith("必需检查缺少对应结果：CHK-BOUNDARY"))
        self.assertIn("；范围： iOS；首次请求 × ATT/NOATT ", first)
        self.assertIn("；范围：Android；重试与前后台恢复", second)
        self.assertNotEqual(first, second)
        self.assertTrue(failed.startswith("自动检查未通过：存档检查"))
        self.assertIn("仍有实际失败", failed)
        contract_error = {**self.first, "binding": None, "reason": "规则版本未绑定"}
        self.assertTrue(check_results.blocker_message(contract_error).startswith("检查契约尚未满足"))
        stale_pass = {**self.failed, "status": "passed", "reason": "旧通过记录已过期"}
        self.assertTrue(check_results.blocker_message(stale_pass).startswith("检查证据尚未满足要求"))

    def test_no_blocking_projection_does_not_invent_work_or_acceptance(self):
        for task in ({}, {"execution": {"checkResults": {"items": []}}},
                     {"execution": {"checkResults": {"items": [{"route": "verification"}]}}}):
            before = copy.deepcopy(task)
            self.assertEqual(check_results.recovery_prompt(task), "")
            self.assertEqual(task, before)

    def test_rule_prompt_requires_exact_approved_pairs_and_independent_evidence(self):
        task = {"id": "isolated-binding-prompt"}
        task_rules.update_from_discussion(task, {"rule_contract": {
            "rules": [{"id": "R-ADMISSION", "statement": "首次请求与恢复分别检查",
                       "applies_to": ["iOS", "Android"], "excludes": [],
                       "expected_behavior": "仅允许批准的请求", "source": "固定测试需求"}],
            "checks": [{"check_id": "CHK-BOUNDARY", "scope": "iOS；首次请求",
                        "rule_ids": ["R-ADMISSION"], "phase": "implementation", "required": True,
                        "pass_criteria": "确认首轮允许集合"},
                       {"check_id": "CHK-BOUNDARY", "scope": "Android；恢复",
                        "rule_ids": ["R-ADMISSION"], "phase": "implementation", "required": True,
                        "pass_criteria": "确认恢复请求集合"}],
        }}, "now")
        task_rules.confirm(task, "approved")
        before = copy.deepcopy(task)
        text = task_rules.prompt(task)
        self.assertIn("两个字段必须逐字原样填写", text)
        self.assertIn("分别核对对应 pass_criteria 后报告", text)
        self.assertIn("不得仅因 ID 相同就复制 passed", text)
        self.assertIn("不得改写旧账本或删除已批准检查", text)
        self.assertIn('"scope": "iOS；首次请求"', text)
        self.assertIn('"scope": "Android；恢复"', text)
        self.assertEqual(task, before)


if __name__ == "__main__":
    unittest.main()
