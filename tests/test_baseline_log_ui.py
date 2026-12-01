from __future__ import annotations

import hashlib
import json
import unittest

import test_blocker_recovery_ui as recovery_ui


def project_check_routes(task, notice_indexes):
    items = []
    for index, item in enumerate(task["execution"]["result"]["verification"]):
        notice = index in notice_indexes
        items.append({
            "record_id": hashlib.sha256(json.dumps(item, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
            "task_id": task["id"], "verification_index": index,
            "check_id": item["check_id"], "check": item["check"], "scope": item.get("scope", ""),
            "command": item.get("command", ""), "status": item["status"],
            "source": "observed" if notice else "reported", "route": "notice" if notice else "blocking",
            "reason": "服务端已核对其他任务的历史问题" if notice else "当前业务失败仍需处理", "evidence": [],
        })
    task["execution"]["checkResults"] = {"schema_version": 1, "task_id": task["id"], "items": items}


@unittest.skipUnless(recovery_ui.NODE_BIN, "Node.js required")
class BaselineLogUiTests(unittest.TestCase):
    task = recovery_ui.BlockerRecoveryUiTests.task

    def evaluate(self, expression, task=None, setup="", **kwargs):
        return recovery_ui.BlockerRecoveryUiTests.evaluate(
            self, expression, task, "health.capabilities.unifiedCheckResults = true;" + setup, **kwargs)

    @classmethod
    def setUpClass(cls):
        recovery_ui.BlockerRecoveryUiTests.setUpClass()
        cls.functions = recovery_ui.BlockerRecoveryUiTests.functions

    def baseline_task(self, stage="execute"):
        task = self.task(stage=stage)
        task["execution"].update(
            status="complete", phase="complete", completionBlockers=[],
            baselineLogAssessment={
                "kind": "unrelated_maintenance_log_baseline",
                "basis": {"worktree": "/tmp/worktree", "head": "abc", "code_digest": "code", "plan_digest": "plan"},
                "check_ids": ["all_logs"], "verification_indexes": [0],
                "affected_paths": [f"Doc/logs/old-{i}.md" for i in range(5)],
                "task_log_paths": ["Doc/logs/current.md"],
                "errors": ["Doc/logs/old-0.md: <错误>"],
                "evidence": ["原始 HEAD 同样失败；本任务日志校验通过"],
            },
            result={
                "summary": "实现已完成，等待人工验收",
                "verification": [
                    {"check_id": "all_logs", "check": "全库日志扫描", "status": "failed", "result": "退出 1"},
                    {"check_id": "real_failure", "check": "真实逻辑错误", "status": "failed", "result": "待修正"},
                ],
                "manual_cases": [{"title": "D1 冷启动", "required": True, "steps": ["冷启动"], "expected": "仅消费一次"}],
            },
        )
        task["verification"] = {"approved": False, "checks": [False], "revision": 1}
        project_check_routes(task, [0])
        return task

    def test_execution_and_verification_explain_baseline_without_requesting_materials(self):
        for view in ("renderExecute()", "renderVerification()"):
            with self.subTest(view=view):
                result = self.evaluate(
                    f"(() => {{ const before = JSON.stringify(task); const html = {view}; return {{html, unchanged: before === JSON.stringify(task), requests}}; }})()",
                    self.baseline_task(),
                )
                html = result["html"]
                self.assertIn("历史日志维护问题，不阻塞本任务", html)
                self.assertIn("5 份其他任务日志格式待修", html)
                self.assertIn("本任务日志已校验，可继续验收", html)
                self.assertIn("无需为它补交材料或反复核实", html)
                self.assertIn("Doc/logs/old-0.md: &lt;错误&gt;", html)
                self.assertNotIn("Doc/logs/old-0.md: <错误>", html)
                self.assertTrue(result["unchanged"])
                self.assertEqual(result["requests"], [])

    def test_verification_keeps_failed_evidence_and_manual_gate(self):
        html = self.evaluate("renderVerification()", self.baseline_task("verify"))
        self.assertIn("退出 1 · 未通过", html)
        self.assertIn("待修正 · 未通过", html)
        self.assertEqual(html.count("当前处理：提示，不阻塞本任务；原失败记录保留。"), 1)
        self.assertNotIn("退出 1 · 通过", html)
        self.assertRegex(html, r'<button[^>]*id="approveVerification"[^>]*disabled')
        self.assertIn("还有 1 项必测用例等你验证", html)

    def test_missing_or_unknown_assessment_keeps_current_route_authority(self):
        for assessment in (None, {"kind": "model_claim_only"}):
            with self.subTest(assessment=assessment):
                task = self.baseline_task("verify")
                task["execution"]["baselineLogAssessment"] = assessment
                html = self.evaluate("renderVerification()", task)
                self.assertNotIn("历史日志维护问题，不阻塞本任务", html)
                self.assertEqual(html.count("当前处理：提示，不阻塞本任务；原失败记录保留。"), 1)
                self.assertIn("退出 1 · 未通过", html)

    def test_legacy_identifier_is_in_evidence_only_and_actual_open_issue_remains(self):
        task = self.baseline_task()
        task["execution"].update(status="needs_attention", phase="implementation", recovery={
            "status": "blocked", "issues": [
                {"id": "legacy-old", "status": "resolved", "finding": "已核实为无关历史日志", "evidence": []},
                {"id": "active", "status": "open", "finding": "还缺当前广告配置", "next_action": "提供当前广告位"},
            ],
        })
        html = self.evaluate("renderExecute()", task)
        self.assertNotIn("<strong>legacy-old</strong>", html)
        self.assertIn("<summary>技术详情</summary><ul><li>记录编号：legacy-old</li>", html)
        self.assertIn("仍需解决（1）", html)
        self.assertIn("还缺当前广告配置", html)
        self.assertIn("提供当前广告位", html)
        del task["execution"]["baselineLogAssessment"]
        # Record IDs never become the headline; they stay readable in the details.
        plain = self.evaluate("renderExecute()", task)
        self.assertNotIn("<strong>legacy-old</strong>", plain)
        self.assertIn("<li>记录编号：legacy-old</li>", plain)

    def test_running_review_keeps_progress_and_does_not_approve(self):
        task = self.baseline_task()
        task["execution"].update(status="running", phase="review")
        task["activeJob"] = "execution"
        result = self.evaluate("({html: renderExecute(), approved: task.verification.approved, requests})", task)
        self.assertIn("历史日志维护问题，不阻塞本任务", result["html"])
        self.assertIn('id="cancelExecution"', result["html"])
        self.assertFalse(result["approved"])
        self.assertEqual(result["requests"], [])


if __name__ == "__main__":
    unittest.main()
