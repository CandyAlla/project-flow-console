from __future__ import annotations

import copy
import itertools
from types import SimpleNamespace
import unittest
from unittest import mock

import device_acceptance
import task_rules


class CommitBlockerMessageTests(unittest.TestCase):
    """Check user-visible causes without repositories, tasks, or live services."""

    def task(self) -> dict:
        return {
            "id": "commit-message-fixture",
            "acceptanceMode": device_acceptance.DEVICE,
            "execution": {
                "status": "complete", "flowMode": "standard", "review": {"verdict": "pass"},
                "completionBlockers": [],
                "result": {
                    "blockers": [], "issues": [], "verification": [],
                    "manual_cases": [{"title": "手机上打开首页", "required": True}],
                },
            },
        }

    def controller(self, checks=(), *, project=None):
        def collect(task, result):
            if project is not None:
                task["execution"]["checkResults"] = {"items": copy.deepcopy(project)}
            return list(checks)

        return SimpleNamespace(WorkflowError=RuntimeError, current_review_binding=task_rules.review_binding,
                               blocking_verification_checks=mock.Mock(side_effect=collect))

    def rejection(self, task, controller) -> str:
        with self.assertRaises(RuntimeError) as raised:
            device_acceptance.require_implementation(controller, task)
        return str(raised.exception)

    def test_historical_failure_has_short_cause_and_keeps_full_evidence_in_ledger(self):
        task = self.task()
        check = {
            "check_id": "RSL-LOG-01", "check": "维护日志扫描", "status": "failed",
            "result": "保留全库真实失败；错误属于无关 HEAD 基线",
            "evidence": "退出码 1；20261022-152410-pvp-hud-board-offset100.md 文件名不规范。",
        }
        task["execution"]["result"].update({
            "verification": [check, {"check": "Unity 真机运行", "status": "skipped"}],
            "issues": [{"id": "runtime-pending", "finding": "Firebase 待手机验收",
                        "status": "pending_verification"}],
        })
        before = copy.deepcopy(task)
        message = self.rejection(task, self.controller([check]))
        for expected in ("RSL-LOG-01", "维护日志扫描", "无关 HEAD 基线", "当前版本", "检查列表"):
            self.assertIn(expected, message)
        self.assertNotIn(check["evidence"], message)
        self.assertNotIn("Unity 真机运行", message)
        self.assertNotIn("runtime-pending", message)
        self.assertNotIn("Firebase", message)
        self.assertEqual(task, before)

    def test_fresh_projection_supplies_only_the_matching_blocking_reason_and_action(self):
        task = self.task()
        checks = [
            {"check_id": "compile", "check": "C# 编译", "status": "failed", "result": "CS1002",
             "evidence": "Feature.cs:12 缺少分号"},
            {"check_id": "runtime", "check": "待真机", "status": "skipped"},
        ]
        task["execution"]["result"]["verification"] = checks
        rows = [
            {"verification_index": 1, "route": "verification", "reason": "不是提交阻塞",
             "next_action": "提交后连接手机"},
            {"verification_index": 0, "route": "blocking", "reason": "当前源码存在编译错误",
             "next_action": "修正 Feature.cs 第 12 行后重新执行编译。"},
        ]
        message = self.rejection(task, self.controller([checks[0]], project=rows))
        for expected in ("[compile]", "C# 编译", "当前源码存在编译错误", "检查列表中的处理建议"):
            self.assertIn(expected, message)
        self.assertEqual(task["execution"]["result"]["verification"], checks)
        self.assertEqual(task["execution"]["checkResults"]["items"], rows)
        self.assertNotIn("提交后连接手机", message)
        self.assertNotIn("不是提交阻塞", message)

    def test_old_controller_cannot_reuse_a_stale_projection_as_current_advice(self):
        task = self.task()
        check = {"check": "静态检查", "status": "failed", "result": "本轮错误"}
        task["execution"]["result"]["verification"] = [check]
        task["execution"]["checkResults"] = {"items": [
            {"verification_index": 0, "route": "blocking", "reason": "上次推断原因",
             "next_action": "上次修复动作"},
        ]}
        message = self.rejection(task, self.controller([check]))
        self.assertIn("本轮错误", message)
        self.assertIn("当前版本重跑", message)
        self.assertNotIn("上次推断原因", message)
        self.assertNotIn("上次修复动作", message)

    def test_lists_implementation_blockers_and_open_issues_with_actionable_ids(self):
        task = self.task()
        task["execution"]["completionBlockers"] = ["缺少任务代码归属证据"]
        task["execution"]["result"].update({
            "blockers": ["自检脚本未完成"],
            "issues": [
                {"id": "SAVE-01", "finding": "退出时未保存", "status": "open",
                 "next_action": "补齐退出保存路径后复测。"},
                {"id": "LOAD-02", "finding": "读档路径错误", "status": "actionable"},
                {"id": "PHONE-03", "finding": "手机等待接入", "status": "pending_verification"},
                {"id": "DONE-04", "finding": "已经修复", "status": "resolved"},
            ],
        })
        original = copy.deepcopy(task)
        message = self.rejection(task, self.controller())
        for expected in ("缺少任务代码归属证据", "自检脚本未完成", "SAVE-01", "退出时未保存",
                         "补齐退出保存路径后复测", "另有 1 项阻塞"):
            self.assertIn(expected, message)
        self.assertNotIn("PHONE-03", message)
        self.assertNotIn("DONE-04", message)
        self.assertEqual(task, original)

    def test_pending_runtime_and_skipped_checks_do_not_block_submission(self):
        task = self.task()
        task["execution"]["result"].update({
            "issues": [{"id": "runtime", "finding": "双端生命周期待验证", "status": "pending_verification"}],
            "verification": [{"check": "Unity 真机运行", "status": "skipped"},
                             {"check": "Firebase 收件", "status": "skipped"}],
        })
        controller = self.controller()
        before = copy.deepcopy(task)
        self.assertIsNone(device_acceptance.require_implementation(controller, task))
        controller.blocking_verification_checks.assert_called_once_with(task, task["execution"]["result"])
        self.assertEqual(task, before)

    def test_a_failed_check_classified_as_notice_does_not_become_a_blocker_again(self):
        task = self.task()
        task["execution"]["result"]["verification"] = [
            {"check_id": "historical", "check": "无关历史检查", "status": "failed"},
        ]
        self.assertIsNone(device_acceptance.require_implementation(self.controller(), task))

    def test_unfinished_review_identifies_verdict_and_summary_before_running_checks(self):
        task = self.task()
        task["execution"]["review"] = {"verdict": "fail", "summary": "保存回调缺少空值保护"}
        controller = self.controller()
        message = self.rejection(task, controller)
        for expected in ("Code Review", "fail", "保存回调缺少空值保护", "当前版本的 Code Review"):
            self.assertIn(expected, message)
        controller.blocking_verification_checks.assert_not_called()

    def test_incomplete_execution_keeps_its_specific_cause_visible(self):
        task = self.task()
        task["execution"].update({"status": "needs_attention", "completionBlockers": ["写入顺序自检失败"]})
        controller = self.controller()
        message = self.rejection(task, controller)
        self.assertIn("needs_attention", message)
        self.assertIn("写入顺序自检失败", message)
        controller.blocking_verification_checks.assert_not_called()

    def test_fast_skipped_review_is_allowed_but_standard_skipped_review_is_not(self):
        task = self.task()
        task["execution"]["review"] = {"verdict": "skipped"}
        self.assertIn("Code Review：skipped", self.rejection(task, self.controller()))
        task["execution"]["flowMode"] = "fast"
        self.assertIsNone(device_acceptance.require_implementation(self.controller(), task))

    def test_missing_cases_keeps_existing_gate(self):
        task = self.task()
        task["execution"]["result"]["manual_cases"] = []
        self.assertIn("缺少测试用例", self.rejection(task, self.controller()))

    def test_many_large_failures_fit_a_short_toast_and_indicate_omitted_items(self):
        task = self.task()
        checks = [{"check_id": f"FAIL-{i}", "check": "检查" + "标" * 1000, "status": "failed",
                   "result": "结果" * 1000, "evidence": ["证据" * 1000]} for i in range(30)]
        task["execution"]["result"]["verification"] = checks
        message = self.rejection(task, self.controller(checks))
        original = copy.deepcopy(task["execution"]["result"])
        self.assertLess(len(message), 650)
        self.assertIn("FAIL-0", message)
        self.assertIn("另有 27 项", message)
        self.assertIn("详情见本页检查列表", message)
        self.assertEqual(task["execution"]["result"], original)

    def test_stale_passes_are_grouped_without_hiding_a_real_failed_check(self):
        task = self.task()
        checks = [{"check_id": f"CHECK-{i}", "scope": f"scope-{i}", "check": "业务检查",
                   "status": "passed", "result": "旧检查通过", "evidence": "详细历史证据" * 100}
                  for i in range(13)]
        checks.append({"check_id": "REAL-FAIL", "check": "数值检查", "status": "failed",
                       "result": "非有限数值未拦截", "evidence": "有效反例"})
        task["execution"]["result"]["verification"] = checks
        rows = [{"verification_index": i, "route": "blocking", "reason": "源码版本已变化",
                 "freshness": {"status": "stale", "reasons": ["源码版本已变化"]}}
                for i in range(13)]
        rows.append({"verification_index": 13, "route": "blocking", "reason": "非有限数值未拦截"})
        original = copy.deepcopy(task["execution"]["result"])
        message = self.rejection(task, self.controller(checks, project=rows))
        self.assertLess(len(message), 400)
        self.assertIn("13 项检查证据已过期", message)
        self.assertIn("重新检查业务并 Review", message)
        self.assertIn("通过后再确认人工提交", message)
        self.assertIn("REAL-FAIL", message)
        self.assertIn("非有限数值未拦截", message)
        self.assertNotIn("详细历史证据", message)
        self.assertEqual(task["execution"]["result"], original)

    def test_device_gate_does_not_direct_user_to_precommit_button(self):
        task = self.task()
        check = {"check_id": "CHECK-1", "check": "业务检查", "status": "passed"}
        task["execution"]["result"]["verification"] = [check]
        rows = [{"verification_index": 0, "route": "blocking", "freshness": {"status": "stale"}}]
        with self.assertRaises(RuntimeError) as raised:
            device_acceptance.require_implementation(self.controller([check], project=rows), task, for_device=True)
        message = str(raised.exception)
        self.assertIn("暂不能开始真机验收", message)
        self.assertNotIn("点击", message)
        self.assertNotIn("确认人工提交", message)

    def test_pass_fail_decision_matches_the_existing_gate_for_all_status_combinations(self):
        variants = itertools.product(
            ("complete", "needs_attention"), ("pass", "fail", "skipped", None),
            ("standard", "fast"), (False, True), ("resolved", "pending_verification", "open", "actionable"),
            (False, True), (False, True),
        )
        for status, verdict, flow, failed_check, issue_status, completion_blocked, result_blocked in variants:
            with self.subTest(status=status, verdict=verdict, flow=flow, failed_check=failed_check,
                              issue=issue_status, completion=completion_blocked, result=result_blocked):
                task = self.task()
                execution = task["execution"]
                execution.update({"status": status, "flowMode": flow, "review": {"verdict": verdict},
                                  "completionBlockers": ["完成阻塞"] if completion_blocked else []})
                execution["result"].update({
                    "blockers": ["结果阻塞"] if result_blocked else [],
                    "issues": [{"id": "issue", "finding": "问题", "status": issue_status}],
                })
                controller = self.controller([{"check": "检查", "status": "failed"}] if failed_check else [])
                expected = (status == "complete" and (verdict == "pass" or flow == "fast" and verdict == "skipped")
                            and not completion_blocked and not result_blocked and not failed_check
                            and issue_status not in {"open", "actionable"})
                if expected:
                    self.assertIsNone(device_acceptance.require_implementation(controller, task))
                else:
                    self.rejection(task, controller)


if __name__ == "__main__":
    unittest.main()
