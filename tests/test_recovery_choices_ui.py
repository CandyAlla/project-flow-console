from __future__ import annotations

import unittest

import test_blocker_recovery_ui as recovery_ui


@unittest.skipUnless(recovery_ui.NODE_BIN, "Node.js required")
class RecoveryChoicesUiTests(unittest.TestCase):
    evaluate = recovery_ui.BlockerRecoveryUiTests.evaluate

    @classmethod
    def setUpClass(cls):
        recovery_ui.BlockerRecoveryUiTests.setUpClass()
        cls.functions = recovery_ui.BlockerRecoveryUiTests.functions

    def task(self, task_id="choice-task", stage="execute", context="implementation"):
        task = recovery_ui.BlockerRecoveryUiTests.task(self, task_id, stage)
        options = [
            {"id": "repair", "label": "继续修复", "description": "按已确认范围处理代码问题 <安全>", "noteRequired": False, "submitLabel": "按当前范围继续修复"},
            {"id": "verify", "label": "已修好，去复测", "description": "先核对修复证据，再准备人工复测", "noteRequired": False, "submitLabel": "核实修复并准备复测"},
            {"id": "supplement", "label": "补充材料或说明", "description": "提交缺少的信息后继续核对", "noteRequired": True, "submitLabel": "提交材料并继续"},
        ]
        if context == "implementation":
            options.append({"id": "scope_check", "label": "这不是当前任务的问题", "description": "核对是否属于正常排除或其他任务", "noteRequired": True, "submitLabel": "核对问题归属"})
        else:
            task["execution"].update(phase="review", review={"verdict": "needs_fix", "summary": "需要修复", "findings": []})
        task["execution"].update(flowMode="standard", recoveryChoices={
            "revision": "revision-1", "context": context, "recommended": "repair", "flowMode": "standard", "options": options,
        })
        task["verification"] = {"approved": False}
        return task

    def run_ui(self, expression, task=None, setup="", fields=None, ui=None):
        return self.evaluate(expression, task or self.task(),
                             "health.capabilities.executionRecoveryChoices = true;\n" + setup,
                             fields=fields, ui=ui)

    def selected_ui(self, choice="repair", **changes):
        return {"executionRecoveryChoice": choice, "executionRecoveryRevision": "revision-1", **changes}

    def test_choices_follow_problem_summary_before_technical_details_and_never_submit_on_render(self):
        result = self.run_ui("(() => { const before = JSON.stringify(task); const html = renderExecute(); return {html, requests, unchanged: before === JSON.stringify(task)}; })()")
        html = result["html"]
        self.assertIn("选择一种处理方式", html)
        self.assertIn('class="question"', html)
        self.assertEqual(html.count('name="executionRecoveryChoice"'), 4)
        self.assertIn('class="recommended">推荐', html)
        self.assertIn("代码问题 &lt;安全&gt;", html)
        self.assertLess(html.index("选择一种处理方式"), html.index("执行目录"))
        self.assertNotRegex(html, r'<input[^>]*name="executionRecoveryChoice"[^>]* checked')
        self.assertRegex(html, r'<button[^>]*id="submitExecutionRecoveryChoice"[^>]*disabled')
        self.assertNotIn('id="recheckExecutionBlockers"', html)
        self.assertNotIn('id="executePlan"', html)
        self.assertIn("标准流程（保留独立 Review）", html)
        self.assertTrue(result["unchanged"])
        self.assertEqual(result["requests"], [])

    def test_review_needs_fix_has_same_form_without_scope_option_and_retains_review(self):
        task = self.task(context="review")
        task["execution"]["flowMode"] = "fast"
        result = self.run_ui("(() => { const html = renderExecute(); return submitExecutionRecoveryChoice().then(() => ({html, requests})); })()",
                             task, ui=self.selected_ui())
        self.assertIn('data-recovery-choice-context="review"', result["html"])
        self.assertEqual(result["html"].count('name="executionRecoveryChoice"'), 3)
        self.assertNotIn('data-recovery-choice="scope_check"', result["html"])
        self.assertNotIn('id="executePlan"', result["html"])
        self.assertIn("保留独立 Review", result["html"])
        self.assertEqual(result["requests"][0]["payload"]["mode"], "standard")

    def test_bugfix_review_and_implementation_use_same_choices_in_current_module(self):
        for context in ("implementation", "review"):
            with self.subTest(context=context):
                task = self.task(stage="bugfix", context=context)
                task["git"] = {"committed": False}
                task["bugfix"] = {"status": "review" if context == "review" else "running"}
                html = self.run_ui("renderBugfix()", task)
                self.assertIn('id="submitExecutionRecoveryChoice"', html)
                self.assertNotIn('id="continueBugfix"', html)
                self.assertIn("当前阶段始终保持在 Bug 修复模块", html)

    def test_selection_changes_label_and_note_requirement_without_submitting(self):
        result = self.run_ui("(() => { selectExecutionRecoveryChoice('supplement', 'revision-1'); const first = renderExecutionRecoveryChoices(); selectExecutionRecoveryChoice('repair', 'revision-1'); return {first, second: renderExecutionRecoveryChoices(), requests}; })()")
        self.assertIn("补充说明（必填）", result["first"])
        self.assertIn('required aria-required="true"', result["first"])
        self.assertIn("提交材料并继续", result["first"])
        self.assertRegex(result["first"], r'<button[^>]*id="submitExecutionRecoveryChoice"[^>]*disabled')
        self.assertIn("补充说明（选填）", result["second"])
        self.assertIn("按当前范围继续修复", result["second"])
        self.assertNotRegex(result["second"], r'<button[^>]*id="submitExecutionRecoveryChoice"[^>]*disabled')
        self.assertEqual(result["requests"], [])

    def test_required_note_blocks_submission_and_typing_enables_it(self):
        empty = self.run_ui("submitExecutionRecoveryChoice().then(() => ({requests, toasts}))", ui=self.selected_ui("supplement"))
        self.assertEqual(empty["requests"], [])
        self.assertIn("补充", empty["toasts"][0][0])
        filled = self.run_ui("(() => { updateExecutionRecoveryInput(); return {button: fields.submitExecutionRecoveryChoice, requests, ui}; })()",
                             ui=self.selected_ui("supplement"),
                             fields={"executionBlockerNote": {"value": "已经补充配置"}, "submitExecutionRecoveryChoice": {"disabled": True}})
        self.assertFalse(filled["button"]["disabled"])
        self.assertEqual(filled["button"]["textContent"], "提交材料并继续")
        self.assertEqual(filled["requests"], [])

    def test_one_submission_sends_original_note_and_server_revision_and_original_flow(self):
        note = "  已补齐材料\n请核对这条记录  "
        result = self.run_ui("submitExecutionRecoveryChoice().then(() => ({requests, ui, approved: task.verification.approved}))",
                             ui=self.selected_ui("supplement", executionBlockerNote=note, executionMode="fast"))
        self.assertEqual(result["requests"], [{"url": "/api/tasks/choice-task/execute", "payload": {
            "feedback": note, "recoveryChoice": {"id": "supplement", "revision": "revision-1"}, "mode": "standard",
        }}])
        self.assertEqual(result["ui"]["executionBlockerNote"], "")
        self.assertFalse(result["approved"])

    def test_fast_source_mode_is_retained_for_implementation_without_review_findings(self):
        task = self.task()
        task["execution"].update(flowMode="fast")
        task["execution"]["recoveryChoices"]["flowMode"] = "fast"
        result = self.run_ui("submitExecutionRecoveryChoice().then(() => requests)", task,
                             ui=self.selected_ui("repair", executionMode="standard"))
        self.assertEqual(result[0]["payload"]["mode"], "fast")

    def test_stale_revision_clears_choice_preserves_note_and_requires_another_selection(self):
        task = self.task()
        task["execution"]["recoveryChoices"]["revision"] = "revision-2"
        result = self.run_ui("(() => { const html = renderExecute(); return submitExecutionRecoveryChoice().then(() => ({html, requests, ui})); })()",
                             task, ui=self.selected_ui("verify", executionBlockerNote="原始补充保留"))
        self.assertIn("旧选择已清除", result["html"])
        self.assertEqual(result["ui"]["executionRecoveryChoice"], "")
        self.assertEqual(result["ui"]["executionRecoveryRevision"], "revision-2")
        self.assertEqual(result["ui"]["executionBlockerNote"], "原始补充保留")
        self.assertEqual(result["requests"], [])
        before_render = self.run_ui("submitExecutionRecoveryChoice().then(() => ({requests, ui, toasts}))",
                                    task, ui=self.selected_ui())
        self.assertEqual(before_render["requests"], [])
        self.assertIn("重新选择", before_render["toasts"][0][0])

    def test_polling_same_revision_and_switching_tasks_preserve_individual_choice_drafts(self):
        result = self.run_ui("(() => { const original = structuredClone(task); saveUi(); setTask(structuredClone(task), false); const polled = {...ui}; const other = structuredClone(task); other.id = 'task-b'; other.execution.recoveryChoices.revision = 'revision-b'; setTask(other, false); selectExecutionRecoveryChoice('supplement', 'revision-b'); ui.executionBlockerNote = 'B 的备注'; saveUi(); setTask(original, false); renderExecutionRecoveryChoices(); return {polled, current: ui, other: ui.taskViews['task-b'], requests}; })()",
                             ui=self.selected_ui("scope_check", executionBlockerNote="A 的备注"))
        self.assertEqual(result["polled"]["executionRecoveryChoice"], "scope_check")
        self.assertEqual(result["current"]["executionRecoveryChoice"], "scope_check")
        self.assertEqual(result["current"]["executionBlockerNote"], "A 的备注")
        self.assertEqual(result["other"]["executionRecoveryChoice"], "supplement")
        self.assertEqual(result["other"]["executionBlockerNote"], "B 的备注")
        self.assertEqual(result["requests"], [])

    def test_switching_tasks_during_request_preserves_both_drafts_and_current_navigation(self):
        setup = """
post = async (url, payload) => {
  requests.push({url, payload});
  const responseTask = structuredClone(task);
  const other = structuredClone(task); other.id = 'task-b'; other.execution.recoveryChoices.revision = 'revision-b';
  setTask(other, false); ui.executionBlockerNote = 'B 的草稿'; saveUi();
  return {task: {...responseTask, activeJob: 'execution', execution: {...responseTask.execution, status: 'running'}}};
};
"""
        result = self.run_ui("submitExecutionRecoveryChoice().then(() => ({requests, currentTask: task.id, ui}))",
                             setup=setup, ui=self.selected_ui("repair", executionBlockerNote="A 的草稿"))
        self.assertEqual(len(result["requests"]), 1)
        self.assertEqual(result["currentTask"], "task-b")
        self.assertEqual(result["ui"]["executionBlockerNote"], "B 的草稿")
        self.assertEqual(result["ui"]["taskViews"]["choice-task"]["executionBlockerNote"], "A 的草稿")
        self.assertEqual(result["ui"]["taskViews"]["choice-task"]["executionRecoveryChoice"], "repair")

    def test_failed_submission_preserves_choice_revision_and_note(self):
        result = self.run_ui("submitExecutionRecoveryChoice().then(() => ({ui, toasts}))",
                             setup='post = async () => { throw new Error("请求失败"); };',
                             ui=self.selected_ui("scope_check", executionBlockerNote="这是正常排除"))
        self.assertEqual(result["ui"]["executionRecoveryChoice"], "scope_check")
        self.assertEqual(result["ui"]["executionRecoveryRevision"], "revision-1")
        self.assertEqual(result["ui"]["executionBlockerNote"], "这是正常排除")
        self.assertIn("请求失败", result["toasts"][0])

    def test_busy_running_and_archived_tasks_cannot_submit_or_change_choice(self):
        for state in ("busy", "active", "running", "archived"):
            with self.subTest(state=state):
                task = self.task()
                if state == "active":
                    task["activeJob"] = "execution"
                elif state == "running":
                    task["execution"]["status"] = "running"
                elif state == "archived":
                    task["archivedAt"] = "2026-10-27T12:00:00+08:00"
                result = self.run_ui("(() => { const html = renderExecutionRecoveryChoices(); selectExecutionRecoveryChoice('verify', 'revision-1'); return submitExecutionRecoveryChoice().then(() => ({html, requests, ui})); })()",
                                     task, setup="busy = true;" if state == "busy" else "", ui=self.selected_ui())
                self.assertRegex(result["html"], r'<fieldset[^>]*disabled')
                self.assertRegex(result["html"], r'<button[^>]*id="submitExecutionRecoveryChoice"[^>]*disabled')
                self.assertEqual(result["ui"]["executionRecoveryChoice"], "repair")
                self.assertEqual(result["requests"], [])

    def test_regular_execute_and_verification_pages_do_not_show_choice_form(self):
        for stage, status in (("execute", "idle"), ("execute", "complete"), ("verify", "complete")):
            with self.subTest(stage=stage, status=status):
                task = self.task(stage=stage)
                task["execution"]["status"] = status
                self.assertEqual(self.run_ui("renderExecutionRecoveryChoices()", task), "")

    def test_older_server_and_missing_contract_keep_legacy_controls(self):
        old_server = self.evaluate("renderExecute()", self.task())
        self.assertIn('id="recheckExecutionBlockers"', old_server)
        self.assertNotIn('id="submitExecutionRecoveryChoice"', old_server)
        task = self.task()
        del task["execution"]["recoveryChoices"]
        html = self.run_ui("renderExecute()", task)
        self.assertIn('id="recheckExecutionBlockers"', html)
        self.assertNotIn('name="executionRecoveryChoice"', html)

    def test_legacy_blocked_and_failed_statuses_show_problem_and_current_options(self):
        for status in ("blocked", "failed"):
            with self.subTest(status=status):
                task = self.task()
                task["execution"]["status"] = status
                html = self.run_ui("renderExecute()", task)
                self.assertIn("仍需解决", html)
                self.assertIn("依赖 &lt;未接入&gt;", html)
                self.assertIn('id="submitExecutionRecoveryChoice"', html)


if __name__ == "__main__":
    unittest.main()
