from __future__ import annotations

import copy
import unittest

import blocker_recovery
import workflow_review_gate as gate


class WorkflowReviewGateTests(unittest.TestCase):
    def setUp(self):
        self.task = {
            "stage": "execute", "plan": {"approved": True},
            "execution": {"flowMode": "standard", "review": None},
            "verification": {"approved": False}, "git": {"committed": False},
        }
        self.issue = {
            "id": "standard_independent_review", "status": "actionable",
            "finding": "索引阻塞已解除，可以进入标准独立 Review；本轮本身不是 Review 通过。",
            "evidence": [
                "用户最新决定为“已修复，检查后恢复验收”。",
                "当前无 open 状态阻塞项；静态预填检查通过，范围外 failed 已完成适用性区分。",
                "本轮未提交、合并、编译、运行 Unity 或自动批准人工验收。",
            ],
            "next_action": "按标准独立 Review 门禁复核当前源码、检查证据和剩余 pending_verification，再进入人工验收。",
        }

    def normalize(self, issues=None, **kwargs):
        return gate.normalize(self.task, [self.issue] if issues is None else issues, **kwargs)

    def test_actual_handoff_is_not_an_implementation_defect_or_review_pass(self):
        before = copy.deepcopy((self.task, self.issue))
        result = self.normalize(blocking_checks=[])
        self.assertTrue(result["requires_standard_review"])
        self.assertEqual(result["issues"][0]["status"], "resolved")
        self.assertIn("Review 尚未执行或通过", result["issues"][0]["finding"])
        self.assertEqual(result["observations"][0]["original"], self.issue)
        self.assertEqual(blocker_recovery.execution_issue_errors(result["issues"]), [])
        self.assertEqual((self.task, self.issue), before)
        self.assertIsNone(self.task["execution"]["review"])
        self.assertFalse(self.task["verification"]["approved"])

    def test_no_current_server_checks_or_any_business_failure_never_grants_exception(self):
        for checks in (None, (), False, {}, [{"status": "failed", "check_id": "compile", "result": "compile failed"}],
                       [{"status": "unknown"}], [{"status": "skipped"}]):
            with self.subTest(checks=checks):
                result = self.normalize(blocking_checks=checks)
                self.assertFalse(result["requires_standard_review"])
                self.assertEqual(result["issues"], [self.issue])
        self.assertFalse(self.normalize()["requires_standard_review"])

    def test_fast_mode_also_requires_real_standard_review(self):
        self.task["execution"]["flowMode"] = "fast"
        result = self.normalize(blocking_checks=[])
        self.assertTrue(result["requires_standard_review"])
        self.assertEqual(self.task["execution"]["flowMode"], "fast")
        self.assertIsNone(self.task["execution"]["review"])

    def test_needs_fix_and_every_existing_review_finding_stay_in_repair(self):
        for field in ("review", "previousReview"):
            for review in ({"verdict": "needs_fix", "findings": []},
                           {"verdict": "needs_fix", "findings": [{"priority": "P2", "body": "Fix save migration"}]},
                           {"verdict": "pass", "findings": [{"priority": "P2", "body": "Still a defect"}]}):
                with self.subTest(field=field, review=review):
                    task = copy.deepcopy(self.task)
                    task["execution"][field] = review
                    before = copy.deepcopy(task)
                    result = gate.normalize(task, [self.issue], blocking_checks=[])
                    self.assertFalse(result["requires_standard_review"])
                    self.assertEqual(result["issues"], [self.issue])
                    self.assertEqual(task, before)

    def test_same_id_does_not_hide_code_fixes_or_new_assertions(self):
        for change in (
            {"finding": "Review 发现存档迁移丢失，需要修复后再 Review。"},
            {"finding": self.issue["finding"] + "还必须修复首装入组。"},
            {"next_action": "先修复 AB 入组，再执行标准独立 Review。"},
            {"evidence": ["P2: 修复 SaveStore.cs:24 的空引用"]},
            {"evidence": ["仍有业务失败，需先修复"]},
            {"evidence": ["AssertionError: first-install enrollment"]},
            {"evidence": ["保存后丢失进度，需人工复现"]},
            {"evidence": ["Error: build broke; must fix before review"]},
            {"evidence": ["首装玩家全部进错组"]},
            {"evidence": [*self.issue["evidence"], "发现新的问题，内容待确认"]},
            {"priority": "P2"}, {"code_location": {"file": "AB.cs", "line": 9}},
            {"id": "business_review_fix"}, {"status": "needs_fix"},
        ):
            with self.subTest(change=change):
                issue = {**self.issue, **change}
                result = self.normalize([issue], blocking_checks=[])
                self.assertFalse(result["requires_standard_review"])
                self.assertEqual(result["issues"], [issue])

    def test_missing_evidence_or_ambiguous_duplicate_is_not_normalized(self):
        for evidence in (None, [], [""], [" "], [None], "review pending"):
            with self.subTest(evidence=evidence):
                issue = {**self.issue, "evidence": evidence}
                self.assertFalse(self.normalize([issue], blocking_checks=[])["requires_standard_review"])
        for issues in ([self.issue, self.issue], [self.issue, None], "invalid", [self.issue, {}]):
            with self.subTest(issues=issues):
                result = self.normalize(issues, blocking_checks=[])
                self.assertEqual(result["issues"], issues)
                self.assertFalse(result["requires_standard_review"])

    def test_terminal_or_unapproved_tasks_are_unchanged(self):
        for field, value in (("stage", "verify"), ("stage", "commit"), ("archived", True),
                             ("archivedAt", "2026-10-28T10:00:00Z"),
                             ("verification", {"approved": True}), ("git", {"committed": True}),
                             ("plan", {"approved": False})):
            task = {**self.task, field: value}
            self.assertFalse(gate.normalize(task, [self.issue], blocking_checks=[])["requires_standard_review"])
        self.task["stage"] = "bugfix"
        self.assertTrue(self.normalize(blocking_checks=[])["requires_standard_review"])

    def test_workflow_step_never_becomes_a_user_manual_review_case(self):
        runtime = {"id": "device", "status": "pending_verification", "finding": "设备尚待复测",
                   "evidence": ["未运行真机"], "next_action": "设备上重现原操作并核对存档"}
        existing = [{"title": "原玩法用例", "required": True}]
        for status in ("open", "actionable", "pending_verification"):
            issues = [{**self.issue, "status": status}, runtime]
            result = self.normalize(issues, blocking_checks=[])
            cases = blocker_recovery.pending_manual_cases(result["issues"], existing)
            self.assertEqual(len(cases), 2)
            self.assertEqual(cases[0], existing[0])
            self.assertEqual(cases[1]["issue_id"], "device")
            self.assertFalse(any(case.get("issue_id") == gate.ISSUE_ID for case in cases))

    def test_original_ledger_history_and_unrelated_actionable_failure_survive_routing(self):
        real = {"id": "save-fix", "status": "actionable", "finding": "缺少升级字段修复",
                "evidence": ["SaveStore.cs:24"], "next_action": "补齐已批准的升级处理"}
        raw = [self.issue, real]
        self.task["execution"].update({"blockerRecheck": {"result": {"checks": copy.deepcopy(raw)}},
                                       "recoveryHistory": [{"checks": copy.deepcopy(raw)}],
                                       "result": {"verification": [{"status": "failed", "check_id": "old-baseline"}]}})
        before = copy.deepcopy(self.task)
        result = self.normalize(raw, blocking_checks=[])
        self.assertEqual(result["issues"][1], real)
        self.assertEqual([issue["id"] for issue in result["issues"] if issue["status"] in {"open", "actionable"}], ["save-fix"])
        self.assertEqual(self.task, before)
        result["observations"][0]["original"]["evidence"].append("isolated mutation")
        self.assertEqual(self.task, before)

    def test_whitespace_formatting_is_compatible_but_unknown_prose_is_not(self):
        issue = {**self.issue, "finding": self.issue["finding"].replace("Review", " REVIEW ").replace("，", ",")}
        self.assertTrue(self.normalize([issue], blocking_checks=[])["requires_standard_review"])
        for phrase in ("Review 已通过。", "Review 不需要执行。", "请跳过 Review，直接人工验收。", "可能可以继续 Review。"):
            issue = {**self.issue, "finding": phrase}
            self.assertFalse(self.normalize([issue], blocking_checks=[])["requires_standard_review"])

    def test_reused_id_cannot_hide_a_different_original_defect(self):
        for source in ("completion", "result_blockers", "result_issues", "recheck"):
            with self.subTest(source=source):
                task = copy.deepcopy(self.task)
                defect = {**self.issue, "finding": "首装玩家进入错误分组，必须修复"}
                if source == "completion":
                    task["execution"]["completionBlockers"] = [gate.ISSUE_ID + ": " + defect["finding"]]
                elif source == "result_blockers":
                    task["execution"]["result"] = {"blockers": [gate.ISSUE_ID + ": " + defect["finding"]]}
                elif source == "result_issues":
                    task["execution"]["result"] = {"issues": [defect, self.issue]}
                else:
                    task["execution"]["blockerRecheck"] = {"blockers": [defect]}
                result = gate.normalize(task, [self.issue], blocking_checks=[])
                self.assertFalse(result["requires_standard_review"])
                self.assertEqual(result["issues"], [self.issue])
        self.task["execution"]["result"] = {"issues": [copy.deepcopy(self.issue)]}
        self.task["execution"]["completionBlockers"] = [gate.ISSUE_ID + ": " + self.issue["finding"]]
        self.assertTrue(self.normalize(blocking_checks=[])["requires_standard_review"])
        for change in ({"next_action": "先修复SaveStore空引用，再进行Review"},
                       {"status": "needs_fix"}, {"priority": "P2"}):
            with self.subTest(original_change=change):
                self.task["execution"]["result"]["issues"] = [{**self.issue, **change}]
                self.assertFalse(self.normalize(blocking_checks=[])["requires_standard_review"])


if __name__ == "__main__":
    unittest.main()
