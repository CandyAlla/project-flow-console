from __future__ import annotations

import copy
import unittest

import test_blocker_recovery_ui as recovery_ui
from test_baseline_log_ui import project_check_routes


@unittest.skipUnless(recovery_ui.NODE_BIN, "Node.js required")
class CheckResultsUiTests(unittest.TestCase):
    evaluate = recovery_ui.BlockerRecoveryUiTests.evaluate
    task = recovery_ui.BlockerRecoveryUiTests.task

    @classmethod
    def setUpClass(cls):
        recovery_ui.BlockerRecoveryUiTests.setUpClass()
        cls.functions = recovery_ui.BlockerRecoveryUiTests.functions

    def run_ui(self, expression, task=None, setup="", **kwargs):
        return self.evaluate(expression, task, """
health.capabilities.automaticExecutionRecovery = true;
health.capabilities.automaticTransportRecovery = true;
health.capabilities.unifiedCheckResults = true;
""" + setup, **kwargs)

    def transport_task(self, status="retry_scheduled", stage="execute", phase="blocker_recheck"):
        task = self.task(stage=stage)
        task.update(verification={"approved": False, "checks": [False]}, git={"committed": False})
        if stage == "bugfix":
            task["bugfix"] = {"status": "review" if phase == "review" else "running", "description": "原问题保留"}
        task["execution"].update(status="error", phase=phase, flowMode="standard", error="gateway 503 <故障>",
            automaticRecovery={"enabled": True, "generation": "generation-1", "status": status,
                "transportRetries": 2 if status == "retry_scheduled" else 3, "maxTransportRetries": 3,
                "nextRetryAt": 1793160600.0, "reason": "上游服务 503 <故障>", "checks": 1, "repairs": 0},
            recovery={"status": "waiting_for_input", "unchanged": True, "next_action": "补充业务材料后重新核实",
                "issues": [{"id": "real-problem", "status": "open", "finding": "原业务缺陷仍未解决",
                    "evidence": ["复测仍失败"], "next_action": "按原问题修复"}]},
            result={"summary": "已有修改", "verification": [{"check": "真实用例", "status": "failed", "result": "仍失败"}],
                "manual_cases": [{"title": "原必测用例", "required": True, "steps": ["复测"], "expected": "正常"}]})
        return task

    def structured_task(self, stage="execute"):
        task = self.transport_task(stage=stage)
        task["execution"].pop("automaticRecovery")
        task["execution"].update(status="needs_attention", phase="implementation", checkResults={
            "schema_version": 1, "task_id": task["id"], "basis": {"code_digest": "current"},
            "can_continue": False, "counts": {"blocking": 1, "notice": 1, "verification": 1},
            "items": [
                {"record_id": "failure", "check_id": "same-check", "scope": "当前功能", "status": "failed", "source": "reported",
                    "route": "blocking", "reason": "真实功能失败", "next_action": "修复并复跑", "evidence": ["当前失败 <证据>"], "context": {}},
                {"record_id": "baseline", "check_id": "same-check", "scope": "其他任务日志", "status": "failed", "source": "observed",
                    "route": "notice", "reason": "无关维护记录", "next_action": "另行维护", "evidence": ["已对照原版本"], "context": {}},
                {"record_id": "device", "check_id": "device", "scope": "运行效果", "status": "pending", "source": "reported",
                    "route": "verification", "reason": "待设备复验", "next_action": "执行原必测用例", "evidence": [], "context": {}},
            ]})
        return task

    def test_scheduled_connection_failure_explains_next_retry_without_requesting_repeat_input(self):
        for stage in ("execute", "bugfix"):
            with self.subTest(stage=stage):
                task = self.transport_task(stage=stage)
                result = self.run_ui("(() => { const before = JSON.stringify(task); const html = task.stage === 'bugfix' ? renderBugfix() : renderExecute(); return {html, status: statusText(), requests, unchanged: before === JSON.stringify(task)}; })()", task)
                html = result["html"]
                self.assertIn("等待自动重试", result["status"])
                self.assertIn("无需重复操作。下次自动重试：", html)
                self.assertIn("连接重试 2 / 3 次", html)
                self.assertIn("503 &lt;故障&gt;", html)
                self.assertIn("已有问题记录（保留待处理项）", html)
                self.assertIn("原业务缺陷仍未解决", html)
                self.assertNotIn("补充业务材料后重新核实", html)
                for control in ("recheckExecutionBlockers", "refreshExecutionEvidence", "executePlan", "continueBugfix", "retryExecutionTransport", "executionBlockerNote"):
                    self.assertNotIn(f'id="{control}"', html)
                self.assertIn('id="pauseAutomaticRecovery"', html)
                self.assertEqual(result["requests"], [])
                self.assertTrue(result["unchanged"])

    def test_scheduled_old_controls_cannot_send_duplicate_work(self):
        result = self.run_ui("Promise.all([recheckExecutionBlockers(), recheckExecutionBlockers(true), retryExecutionTransport(), executePlan('旧点击')]).then(() => requests)", self.transport_task())
        self.assertEqual(result, [])

    def test_exhausted_retry_posts_only_generation_and_keeps_notes_and_manual_gate(self):
        task = self.transport_task("retry_exhausted")
        result = self.run_ui("(() => { const html = renderExecute(); return retryExecutionTransport().then(() => ({html, requests, ui, approved: task.verification.approved, mode: task.execution.flowMode})); })()", task,
            ui={"executionMode": "fast", "executionBlockerNote": "尚未提交的真实反馈"})
        self.assertIn("本轮自动重试已用完", result["html"])
        self.assertRegex(result["html"], r'<button[^>]*id="retryExecutionTransport"[^>]*>重试连接</button>')
        self.assertNotRegex(result["html"], r'<button[^>]*id="retryExecutionTransport"[^>]*disabled')
        self.assertEqual(result["requests"], [{"url": "/api/tasks/blocked-task/execution/retry-transport", "payload": {"generation": "generation-1"}}])
        self.assertEqual(result["ui"]["executionBlockerNote"], "尚未提交的真实反馈")
        self.assertEqual(result["mode"], "standard")
        self.assertFalse(result["approved"])

    def test_review_transport_failure_keeps_review_findings_without_repair_options(self):
        task = self.transport_task("retry_exhausted", phase="review")
        task["execution"]["review"] = {"verdict": "needs_fix", "summary": "Review 发现原逻辑错误",
            "findings": [{"severity": "P1", "title": "原发现", "file": "app.cs", "line": 10, "detail": "仍需修复"}]}
        html = self.run_ui("renderExecute()", task)
        self.assertIn("Review 发现原逻辑错误", html)
        self.assertIn("原发现", html)
        self.assertIn('id="retryExecutionTransport"', html)
        self.assertNotIn('id="executePlan"', html)
        self.assertNotIn('id="submitExecutionRecoveryChoice"', html)

    def test_retry_guards_stale_accepted_archived_running_and_old_service_states(self):
        for setup in (
            "busy = true;", "task.activeJob = 'execution';", "task.archivedAt = 'now';",
            "task.verification.approved = true;", "task.git.committed = true;", "task.stage = 'verify';",
            "task.stage = 'bugfix'; task.bugfix = {status: 'verify'};",
            "task.execution.status = 'queued';", "task.execution.automaticRecovery.generation = '';",
            "task.execution.automaticRecovery.status = 'retry_scheduled';",
            "health.capabilities.automaticTransportRecovery = false;",
        ):
            with self.subTest(setup=setup):
                result = self.run_ui("retryExecutionTransport().then(() => requests)", self.transport_task("retry_exhausted"), setup)
                self.assertEqual(result, [])

    def test_failed_retry_retains_draft_and_switch_during_request_does_not_change_current_task(self):
        task = self.transport_task("retry_exhausted")
        failed = self.run_ui("retryExecutionTransport().then(() => ({task, ui, toasts}))", task,
            "post = async () => { throw new Error('重试请求已过期'); };", ui={"executionBlockerNote": "原草稿"})
        self.assertEqual(failed["task"], task)
        self.assertEqual(failed["ui"]["executionBlockerNote"], "原草稿")
        self.assertIn("重试请求已过期", failed["toasts"][0])
        switched = self.run_ui("retryExecutionTransport().then(() => ({taskId: task.id, ui, requests}))", task, """
post = async (url, payload) => {
  requests.push({url, payload}); const original = task;
  setTask({...task, id: 'other-task'}, false); ui.executionBlockerNote = '另一任务草稿'; saveUi();
  return {task: {...original, activeJob: 'execution'}};
};
""", ui={"executionBlockerNote": "原草稿"})
        self.assertEqual(switched["taskId"], "other-task")
        self.assertEqual(switched["ui"]["executionBlockerNote"], "另一任务草稿")
        self.assertEqual(len(switched["requests"]), 1)

    def test_pause_cancels_scheduled_transport_without_erasing_business_records(self):
        task = self.transport_task()
        result = self.run_ui("pauseAutomaticRecovery().then(() => ({requests, task}))", task,
            "post = async (url, payload) => { requests.push({url, payload}); return {task}; };")
        self.assertEqual(result["requests"], [{"url": "/api/tasks/blocked-task/cancel", "payload": {}}])
        self.assertEqual(result["task"]["execution"]["result"], task["execution"]["result"])
        self.assertEqual(result["task"]["verification"], task["verification"])

    def test_structured_routes_preserve_same_id_different_scope_failures_and_manual_gate(self):
        for view in ("renderExecute()", "renderVerification()"):
            with self.subTest(view=view):
                task = self.structured_task("verify" if view == "renderVerification()" else "execute")
                result = self.run_ui(f"(() => {{ const before = JSON.stringify(task); const html = {view}; return {{html, requests, unchanged: before === JSON.stringify(task)}}; }})()", task)
                html = result["html"]
                self.assertIn("仍需处理（1）", html)
                self.assertIn("待人工复验（1）", html)
                self.assertIn("提示，不阻塞本任务（1）", html)
                self.assertEqual(html.count("原始结果：failed"), 2)
                self.assertIn("当前失败 &lt;证据&gt;", html)
                self.assertIn("当前功能", html)
                self.assertIn("其他任务日志", html)
                self.assertNotIn("原始结果：passed", html)
                self.assertTrue(result["unchanged"])
                self.assertEqual(result["requests"], [])
                if view == "renderVerification()":
                    self.assertIn("仍失败 · failed", html)
                    self.assertRegex(html, r'<button[^>]*id="approveVerification"[^>]*disabled')

    def test_failed_detail_uses_exact_current_row_and_keeps_other_failures(self):
        task = self.structured_task("verify")
        checks = [
            {"check_id": "maintenance", "scope": "Main", "command": "scan --query first", "check": "历史范围", "status": "failed", "result": "旧扫描退出 1"},
            {"check_id": "maintenance", "scope": "Main:New", "command": "scan --query first", "check": "新范围", "status": "failed", "result": "当前失败"},
            {"check_id": "maintenance", "scope": "Main", "command": "scan --query second", "check": "同范围不同命令", "status": "failed", "result": "新查询失败"},
            {"check_id": "maintenance", "scope": " Main ", "command": "scan --query first", "check": "保留范围空格", "status": "failed", "result": "独立范围失败"},
        ]
        task["execution"]["result"]["verification"] = checks
        # Deliberately stale legacy indexes cannot exempt the three current failures.
        task["execution"]["baselineLogAssessment"] = {"kind": "unrelated_maintenance_log_baseline", "verification_indexes": [0, 1, 2, 3]}
        project_check_routes(task, [0])
        result = self.run_ui("""(() => { const before = JSON.stringify(task); return {
          explanations: task.execution.result.verification.map((item, index) => verificationRouteExplanation(item, index)),
          html: renderVerification(), unchanged: before === JSON.stringify(task), requests,
          approved: task.verification.approved}; })()""", task)
        self.assertIn("提示，不阻塞本任务", result["explanations"][0])
        for explanation in result["explanations"][1:]:
            self.assertIn("仍需处理", explanation)
            self.assertNotIn("不阻塞", explanation)
        self.assertEqual(result["html"].count("当前处理：提示，不阻塞本任务；原失败记录保留。"), 1)
        for check in checks:
            self.assertIn(check["result"] + " · failed", result["html"])
        self.assertRegex(result["html"], r'<button[^>]*id="approveVerification"[^>]*disabled')
        self.assertTrue(result["unchanged"])
        self.assertFalse(result["approved"])
        self.assertEqual(result["requests"], [])

    def test_failed_detail_does_not_guess_mismatched_or_ambiguous_projection(self):
        task = self.structured_task("verify")
        task["execution"]["result"]["verification"] = [{"check_id": "same", "scope": "Main", "command": "scan one", "check": "扫描", "status": "failed", "result": "失败"}]
        project_check_routes(task, [0])
        for setup in (
            "task.execution.result.verification[0].scope = 'Main:New';",
            "task.execution.result.verification[0].scope = ' Main ';",
            "task.execution.result.verification[0].command = 'scan two';",
            "task.execution.checkResults.items[0].check_id = 'other';",
            "task.execution.checkResults.items[0].verification_index = 1;",
            "task.execution.checkResults.items[0].task_id = 'other-task';",
            "task.execution.checkResults.items[0].source = 'reported';",
            "task.execution.checkResults.items.push({...task.execution.checkResults.items[0], route: 'blocking'});",
            "task.execution.checkResults.schema_version = 2;",
            "health.capabilities.unifiedCheckResults = false;",
            "delete task.execution.checkResults;",
        ):
            with self.subTest(setup=setup):
                self.assertEqual(self.run_ui("verificationRouteExplanation(task.execution.result.verification[0], 0)", copy.deepcopy(task), setup), "")

    def test_report_format_retry_preserves_business_findings_and_same_retry_guards(self):
        for stage in ("execute", "bugfix"):
            for status in ("retry_scheduled", "retry_exhausted"):
                with self.subTest(stage=stage, status=status):
                    task = self.transport_task(status, stage=stage)
                    task["execution"]["automaticRecovery"].update(transportCode="structured_output", reason="rule_contract_digest 格式不正确")
                    task["execution"]["error"] = "报告格式校验失败"
                    result = self.run_ui("""(async () => { const before = JSON.stringify(task); const html = renderExecute();
                      const unchanged = before === JSON.stringify(task); await retryExecutionTransport();
                      return {html, unchanged, requests, approved: task.verification.approved, result: task.execution.result}; })()""", task)
                    self.assertIn("报告格式校验失败", result["html"])
                    self.assertIn("报告重试", result["html"])
                    self.assertNotIn("服务连接", result["html"])
                    self.assertNotIn("重试连接", result["html"])
                    self.assertIn("原业务缺陷仍未解决", result["html"])
                    self.assertTrue(result["unchanged"])
                    self.assertFalse(result["approved"])
                    self.assertEqual(result["result"], task["execution"]["result"])
                    self.assertEqual(result["requests"], [] if status == "retry_scheduled" else [
                        {"url": "/api/tasks/blocked-task/execution/retry-transport", "payload": {"generation": "generation-1"}}])

    def test_unknown_missing_or_malformed_contract_does_not_infer_notice_or_pass(self):
        task = self.structured_task("verify")
        for setup in (
            "health.capabilities.unifiedCheckResults = false;", "delete task.execution.checkResults;",
            "task.execution.checkResults.schema_version = 2;", "task.execution.checkResults.task_id = 'other-task';",
            "task.execution.checkResults.items[0].route = 'unknown';",
            "task.execution.checkResults.items[0].route = 'passed';",
            "delete task.execution.checkResults.items[0].source;",
        ):
            with self.subTest(setup=setup):
                html = self.run_ui("renderVerification()", copy.deepcopy(task), setup)
                self.assertNotIn("unified-check-results", html)
                self.assertIn("仍失败 · failed", html)
                self.assertRegex(html, r'<button[^>]*id="approveVerification"[^>]*disabled')

    def test_old_service_retains_original_recovery_controls(self):
        task = self.transport_task("retry_exhausted")
        html = self.evaluate("renderExecute()", task)
        self.assertNotIn('id="retryExecutionTransport"', html)
        self.assertIn('id="recheckExecutionBlockers"', html)
        self.assertIn("补充业务材料后重新核实", html)

    def test_task_lists_and_notifications_distinguish_connection_retry_from_user_work(self):
        for status, label in (("retry_scheduled", "等待自动重试"), ("retrying", "自动重试中"), ("retry_exhausted", "自动重试待处理")):
            with self.subTest(status=status):
                result = self.run_ui("""(() => {
const summary = summaryFromTask(task), current = taskNotificationSnapshot(summary);
const previous = {...current, state: 'running', automaticRecoveryStatus: ''};
return {local: taskStateLabel(summary), hub: hubTaskStateLabel(summary), current,
  notification: taskNotificationMessage(previous, current), repeated: taskNotificationMessage(current, current)};
})()""", self.transport_task(status))
                self.assertEqual(result["local"], label)
                self.assertEqual(result["hub"], label)
                self.assertEqual(result["current"]["automaticRecoveryStatus"], status)
                self.assertIsNone(result["repeated"])
                if status == "retry_exhausted":
                    self.assertEqual(result["notification"]["title"], "自动重试需要处理")
                    self.assertIn("再次重试", result["notification"]["body"])
                else:
                    self.assertIsNone(result["notification"])

    def test_real_business_failure_and_accepted_tasks_do_not_inherit_retry_labels(self):
        real = self.transport_task()
        real["execution"].pop("automaticRecovery")
        result = self.run_ui("""(() => {
const summary = summaryFromTask(task), current = taskNotificationSnapshot(summary);
return {label: taskStateLabel(summary), notification: taskNotificationMessage({...current, state: 'running'}, current)};
})()""", real)
        self.assertEqual(result["label"], "需要处理")
        self.assertEqual(result["notification"]["title"], "任务需要处理")
        for setup in ("task.archivedAt = 'now';", "task.git.committed = true;", "task.verification.approved = true;", "task.stage = 'verify';"):
            with self.subTest(setup=setup):
                result = self.run_ui("(() => { const summary = summaryFromTask(task); return {label: taskStateLabel(summary), hub: hubTaskStateLabel(summary), snapshot: taskNotificationSnapshot(summary)}; })()",
                    self.transport_task("retry_exhausted"), setup)
                self.assertNotIn("自动重试待处理", result["label"])
                self.assertNotIn("自动重试待处理", result["hub"])
                self.assertEqual(result["snapshot"]["automaticRecoveryStatus"], "")


if __name__ == "__main__":
    unittest.main()
