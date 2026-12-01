from __future__ import annotations

import unittest

import test_blocker_recovery_ui as recovery_ui
import test_recovery_choices_ui as choices_ui


@unittest.skipUnless(recovery_ui.NODE_BIN, "Node.js required")
class ReviewRecoveryUiTests(unittest.TestCase):
    evaluate = recovery_ui.BlockerRecoveryUiTests.evaluate

    @classmethod
    def setUpClass(cls):
        recovery_ui.BlockerRecoveryUiTests.setUpClass()
        cls.functions = recovery_ui.BlockerRecoveryUiTests.functions

    def task(self, stage="execute"):
        task = choices_ui.RecoveryChoicesUiTests.task(self, task_id="review-task", stage=stage, context="review")
        task["git"] = {"committed": False}
        if stage == "bugfix":
            task["bugfix"] = {"status": "review", "description": "原问题保留"}
        task["execution"].update(
            completionBlockers=[], error="",
            review={"verdict": "needs_fix", "summary": "发现 3 项 P2 问题", "findings": [
                {"severity": "P2", "title": title, "file": "Feature.cs", "line": i + 1, "detail": "按批准范围修复 <证据>"}
                for i, title in enumerate(("首装判断缺失", "合法题池回退遗漏", "损坏库存回退错误"))
            ], "verification_gaps": ["编译和真机用例尚未执行，待复验"]},
            automaticRecovery={"enabled": True, "status": "armed", "generation": "review-generation", "checks": 0, "repairs": 0,
                "reason": "本轮遇到实施阻塞时将自动核实并续接。"},
            result={"summary": "实现已提交审查", "manual_cases": [{"title": "编译和真机复验", "steps": ["运行原操作"], "expected": "流程正常", "required": True}],
                "verification": [{"check": "编译", "status": "skipped", "result": "待人工执行"}]})
        task["verification"] = {"approved": False, "checks": [False], "revision": 1}
        return task

    def run_ui(self, expression, task=None, setup="", **kwargs):
        return self.evaluate(expression, task or self.task(), """
health.capabilities.executionRecoveryChoices = true;
health.capabilities.automaticExecutionRecovery = true;
health.capabilities.automaticReviewRecovery = true;
""" + setup, **kwargs)

    def test_idle_review_armed_explains_pending_repair_without_claiming_work_has_started(self):
        for stage in ("execute", "bugfix"):
            with self.subTest(stage=stage):
                result = self.run_ui("(() => { const before = JSON.stringify(task); const html = task.stage === 'bugfix' ? renderBugfix() : renderExecute(); return {html, status: statusText(), requests, unchanged: before === JSON.stringify(task)}; })()", self.task(stage))
                self.assertIn("Review 待返修 · 3 项问题", result["html"])
                self.assertEqual(result["status"], "Review 待返修 · 3 项问题")
                self.assertIn("当前尚未开始返修", result["html"])
                self.assertNotIn("正在自动返修", result["html"])
                self.assertNotIn("已启用自动恢复", result["html"])
                self.assertNotIn("点击后 Codex 才会获得 Worktree 写权限", result["html"])
                self.assertIn("首装判断缺失", result["html"])
                self.assertIn("合法题池回退遗漏", result["html"])
                self.assertIn("损坏库存回退错误", result["html"])
                self.assertIn("&lt;证据&gt;", result["html"])
                self.assertIn('id="submitExecutionRecoveryChoice"', result["html"])
                self.assertTrue(result["unchanged"])
                self.assertEqual(result["requests"], [])

    def test_continuation_wait_keeps_findings_without_asking_to_restart(self):
        for stage in ("execute", "bugfix"):
            with self.subTest(stage=stage):
                task = self.task(stage)
                task["execution"]["automaticRecovery"].update(
                    policy="until_review_v1", status="continuation_scheduled", repairs=3,
                    nextRetryAt=1805472000, reason="继续处理当前审查问题 <保留证据>")
                result = self.run_ui("(() => { const before = JSON.stringify(task); return {html: task.stage === 'bugfix' ? renderBugfix() : renderExecute(), status: statusText(), summary: taskStateLabel(summaryFromTask(task)), unchanged: before === JSON.stringify(task), requests}; })()", task)
                self.assertIn("等待后台继续处理", result["html"])
                self.assertEqual(result["status"], "等待后台继续处理")
                self.assertEqual(result["summary"], "等待后台继续处理")
                self.assertIn("下次自动续接", result["html"])
                self.assertIn("无需重复点击继续", result["html"])
                self.assertIn("首装判断缺失", result["html"])
                self.assertIn("&lt;保留证据&gt;", result["html"])
                self.assertIn('id="pauseAutomaticRecovery"', result["html"])
                for text in ('id="executePlan"', 'id="submitExecutionRecoveryChoice"', "最多", "本轮自动返修已结束"):
                    self.assertNotIn(text, result["html"])
                self.assertEqual(result["requests"], [])
                self.assertTrue(result["unchanged"])

    def test_continuation_schedule_can_pause_and_does_not_notify_as_failure(self):
        task = self.task()
        task["execution"]["automaticRecovery"].update(
            policy="until_review_v1", status="continuation_scheduled")
        result = self.run_ui("(() => { const current = taskNotificationSnapshot(summaryFromTask(task)); const notification = taskNotificationMessage({...current, state:'running', automaticRecoveryStatus:'repairing'}, current); return pauseAutomaticRecovery().then(() => ({requests, notification, approved:task.verification.approved})); })()", task,
            "post = async (url, payload) => { requests.push({url, payload}); return {task}; };")
        self.assertEqual(result["requests"], [{"url": "/api/tasks/review-task/cancel", "payload": {}}])
        self.assertIsNone(result["notification"])
        self.assertFalse(result["approved"])

    def test_old_tasks_do_not_claim_continuous_execution_without_policy(self):
        task = self.task()
        task["execution"]["automaticRecovery"].update(
            status="waiting_for_change", repairKind="review", repairs=1)
        html = self.run_ui("renderAutomaticRecovery()", task)
        self.assertIn("本轮自动返修已结束", html)
        self.assertNotIn("全部通过后自动进入", html)
        task["execution"]["automaticRecovery"]["status"] = "continuation_scheduled"
        self.assertIsNone(self.run_ui("automaticRecoveryState()", task))

    def test_summary_cards_distinguish_ready_running_queued_and_remaining_review_problems(self):
        cases = (
            ("attention", "review", "armed", 0, False, "Review 待返修 · 3 项问题"),
            ("attention", "review", "armed", 0, True, "Review 待自动返修 · 3 项问题"),
            ("attention", "review", "waiting_for_change", 0, True, "Review 待返修 · 3 项问题"),
            ("queued", "implementation", "repairing", 1, False, "Review 返修排队中"),
            ("running", "implementation", "repairing", 1, False, "正在自动返修 Review 问题"),
            ("running", "review", "repairing", 1, False, "正在复审返修结果"),
            ("attention", "review", "waiting_for_change", 1, False, "返修后仍有 3 项问题"),
        )
        for state, phase, automatic, attempts, eligible, label in cases:
            with self.subTest(state=state, phase=phase, automatic=automatic):
                setup = f"const summary = {{...summaryFromTask(task), state: '{state}', executionPhase: '{phase}', automaticRecoveryStatus: '{automatic}', reviewRepairAttempts: {attempts}, automaticReviewRecoveryEligible: {str(eligible).lower()}}};"
                result = self.run_ui("({local: taskStateLabel(summary), hub: hubTaskStateLabel(summary)})", setup=setup)
                self.assertEqual(result, {"local": label, "hub": label})

    def test_actual_running_repair_retains_original_findings_and_prevents_repeat_submit(self):
        for stage in ("execute", "bugfix"):
            with self.subTest(stage=stage):
                task = self.task(stage)
                task.update(activeJob="execution", jobState="running")
                execution = task["execution"]
                execution.update(status="running", phase="implementation", previousReview=execution.pop("review"))
                execution["automaticRecovery"].update(status="repairing", repairKind="review", repairs=1)
                result = self.run_ui("(() => { const before = JSON.stringify(task); const html = task.stage === 'bugfix' ? renderBugfix() : renderExecute(); return submitExecutionRecoveryChoice().then(() => ({html, requests, unchanged: before === JSON.stringify(task)})); })()", task)
                self.assertIn("正在自动返修 Review 问题", result["html"])
                self.assertIn("本轮自动返修 1 次；最多 1 次", result["html"])
                self.assertIn("首装判断缺失", result["html"])
                self.assertIn("编译和真机用例尚未执行，待复验", result["html"])
                self.assertIn('id="cancelExecution"', result["html"])
                self.assertNotIn('id="submitExecutionRecoveryChoice"', result["html"])
                self.assertTrue(result["unchanged"])
                self.assertEqual(result["requests"], [])

    def test_repairing_flag_without_active_job_does_not_claim_an_active_repair(self):
        task = self.task()
        task["execution"]["automaticRecovery"].update(status="repairing", repairKind="review", repairs=1)
        html = self.run_ui("renderAutomaticRecovery()", task)
        self.assertIn("当前尚未开始返修", html)
        self.assertNotIn("正在自动返修", html)

    def test_exhausted_review_repair_shows_specific_unresolved_reason_and_keeps_gate(self):
        task = self.task()
        task["execution"]["automaticRecovery"].update(status="waiting_for_change", repairKind="review", repairs=1,
            reviewRepairBlockedReason="仍有 3 项审查问题：首装、题池、损坏库存 <待修>")
        result = self.run_ui("(() => { const before = JSON.stringify(task); return {html: renderExecute(), taskUnchanged: before === JSON.stringify(task), requests}; })()", task)
        self.assertIn("返修后仍有 3 项问题", result["html"])
        self.assertIn("本轮自动返修已结束", result["html"])
        self.assertIn("&lt;待修&gt;", result["html"])
        self.assertNotIn("等待新证据</strong>", result["html"])
        self.assertIn("保留独立 Review", result["html"])
        self.assertNotIn('id="approveVerification"', result["html"])
        self.assertTrue(result["taskUnchanged"])
        self.assertEqual(result["requests"], [])

    def test_existing_repair_choice_requires_no_note_and_preserves_standard_review(self):
        result = self.run_ui("submitExecutionRecoveryChoice().then(() => ({requests, approved: task.verification.approved}))",
            ui={"executionRecoveryChoice": "repair", "executionRecoveryRevision": "revision-1", "executionBlockerNote": "", "executionMode": "fast"})
        self.assertEqual(result["requests"], [{"url": "/api/tasks/review-task/execute", "payload": {
            "feedback": "", "recoveryChoice": {"id": "repair", "revision": "revision-1"}, "mode": "standard"}}])
        self.assertFalse(result["approved"])

    def test_specific_scope_gap_is_not_presented_as_an_automatic_repair_wait(self):
        task = self.task()
        task["execution"]["automaticRecovery"].update(status="waiting_for_change", repairKind="review", repairs=0,
            reviewRepairBlockedReason="Review 涉及尚未确认归属的文件：Other.cs")
        html = self.run_ui("renderExecute()", task)
        self.assertIn("尚未确认归属的文件：Other.cs", html)
        self.assertIn("请先核对上方列出的具体缺口", html)
        self.assertNotIn("后台会先核对自动续接条件", html)
        self.assertNotIn("返修后仍有", html)

    def test_old_server_review_state_is_actionable_without_promising_automatic_repair(self):
        result = self.run_ui("({html: renderExecute(), requests})", setup="health.capabilities.automaticReviewRecovery = false;")
        self.assertIn("当前尚未开始返修", result["html"])
        self.assertIn("按建议修复并继续", result["html"])
        self.assertNotIn("后台会先核对自动续接条件", result["html"])
        self.assertNotIn('id="pauseAutomaticRecovery"', result["html"])
        self.assertEqual(result["requests"], [])

    def test_idle_armed_review_can_pause_only_when_supported_and_keeps_findings(self):
        task = self.task()
        result = self.run_ui("pauseAutomaticRecovery().then(() => ({requests, task}))", task,
            "post = async (url, payload) => { requests.push({url, payload}); return {task}; };")
        self.assertEqual(result["requests"], [{"url": "/api/tasks/review-task/cancel", "payload": {}}])
        self.assertEqual(result["task"]["execution"]["review"], task["execution"]["review"])
        self.assertEqual(result["task"]["verification"], task["verification"])

    def test_pending_runtime_checks_after_review_pass_are_not_presented_as_new_review_failures(self):
        task = self.task()
        task["stage"] = "verify"
        task["execution"].update(status="complete", phase="complete", review={"verdict": "pass", "findings": [], "verification_gaps": ["编译尚未执行"]})
        task["execution"]["automaticRecovery"].update(status="ready_for_verification", repairKind="review", repairs=1)
        result = self.run_ui("(() => { const before = JSON.stringify(task); return {html: renderVerification(), summary: taskStateLabel(summaryFromTask(task)), unchanged: before === JSON.stringify(task)}; })()", task)
        self.assertIn("待人工执行 · 未运行", result["html"])
        self.assertNotIn("返修后仍有", result["html"])
        self.assertNotIn("Review 待返修", result["summary"])
        self.assertRegex(result["html"], r'<button[^>]*id="approveVerification"[^>]*disabled')
        self.assertTrue(result["unchanged"])

    def test_stale_rule_review_retains_report_without_green_pass_and_offers_current_rule_review(self):
        for stage in ("execute", "bugfix"):
            with self.subTest(stage=stage):
                task = self.task(stage)
                task['execution']['review']['verdict'] = 'pass'
                task['execution']['review']['summary'] = 'Original report retained'
                task['execution']['reviewBindingErrors'] = ['Review 规则版本 <已过期>']
                task['execution']['error'] = '需按当前规则重新审查'
                result = self.run_ui("(() => { const before=JSON.stringify(task); return {panel:reviewPanel(task.execution.review),html:task.stage==='bugfix'?renderBugfix():renderExecute(),unchanged:before===JSON.stringify(task),requests}; })()", task, ui={'executionMode': 'fast'})
                self.assertIn('原报告保留 · 待当前规则重审', result['panel'])
                self.assertIn('Original report retained', result['panel'])
                self.assertIn('首装判断缺失', result['panel'])
                self.assertIn('&lt;已过期&gt;', result['panel'])
                self.assertNotIn('callout ok', result['panel'])
                self.assertIn('按当前规则重新审查</button>', result['html'])
                self.assertNotIn('快速处理 Review 发现</button>', result['html'])
                self.assertNotIn('id="approveVerification"', result['html'])
                self.assertTrue(result['unchanged'])
                self.assertEqual(result['requests'], [])

    def test_stale_review_retry_forces_standard_without_reset_or_fabricated_feedback(self):
        for stage in ('execute', 'bugfix'):
            for stale in (True, False):
                with self.subTest(stage=stage, stale=stale):
                    task = self.task(stage)
                    task['execution']['review'].update(verdict='pass', findings=[])
                    task['execution']['reviewBindingErrors'] = ['Current rule review required'] if stale else []
                    result = self.run_ui("executePlan('').then(() => ({requests,review:task.execution.review,verification:task.verification,mode:ui.executionMode}))", task, ui={'executionMode': 'fast'})
                    self.assertEqual(result['requests'], [{'url': '/api/tasks/review-task/execute', 'payload': {
                        'feedback': '', 'resetSession': False, 'images': [],
                    'mode': 'standard' if stale else 'fast', 'reviewMethod': 'standard', 'checks': []}}])
                    self.assertEqual(result['review'], task['execution']['review'])
                    self.assertEqual(result['verification'], task['verification'])
                    self.assertEqual(result['mode'], 'fast')

    def test_stopped_format_retry_offers_review_and_sends_standard_from_fast_ui(self):
        for stage in ('execute', 'bugfix'):
            with self.subTest(stage=stage):
                task = self.task(stage)
                execution = task['execution']
                execution.update(status='needs_attention', phase='review', review=None,
                    reviewBindingErrors=[], reviewRetryProgress={'stopped': True}, recoveryChoices=None)
                execution['automaticRecovery'].update(status='waiting_for_change',
                    stopReason='review_no_progress', reason='Review report format remained invalid')
                result = self.run_ui("(() => { const html = task.stage === 'bugfix' ? renderBugfix() : renderExecute(); return executePlan('').then(() => ({html,requests,verification:task.verification})); })()",
                                     task, ui={'executionMode': 'fast'})
                self.assertIn('按当前规则重新审查</button>', result['html'])
                self.assertNotIn('快速处理 Review 发现</button>', result['html'])
                self.assertEqual(result['requests'], [{'url': '/api/tasks/review-task/execute', 'payload': {
                    'feedback': '', 'resetSession': False, 'images': [], 'mode': 'standard',
                    'reviewMethod': 'standard', 'checks': []}}])
                self.assertEqual(result['verification'], task['verification'])


if __name__ == "__main__":
    unittest.main()
