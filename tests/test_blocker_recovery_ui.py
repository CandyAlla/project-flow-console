from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


APP_PATH = Path(__file__).resolve().parents[1] / "app.js"
NODE_BIN = shutil.which("node")


@unittest.skipUnless(NODE_BIN, "Node.js required")
class BlockerRecoveryUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = APP_PATH.read_text(encoding="utf-8")
        parts = []
        for name in ("defaultUi", "taskViewKeys"):
            parts.append(re.search(rf"^  const {name} = .*?^  [\}}\]];", source, re.MULTILINE | re.DOTALL).group())
        for name in (
            "taskViewSnapshot", "uiStorageKey", "saveUi", "activateTaskView", "setTask",
            "clearSubmittedTaskDraft", "captureVisibleFields", "withAction", "collectAnswers", "visibleDiscussionQuestions",
            "discussionBlockingIssues", "verifyBlockers", "executionCompletionBlockers",
            "executionRecoveryState", "executionAttentionLabel", "executionRecoveryAction",
            "automaticRecoveryState", "automaticRecoveryLabel", "renderAutomaticRecovery",
            "transportRecoveryState", "canRetryExecutionTransport", "retryExecutionTransport", "renderUnifiedCheckResults",
            "taskStateLabel", "hubTaskStateLabel", "summaryFromTask", "queueStateFor", "taskNotificationKey", "taskNotificationSnapshot", "taskNotificationMessage",
            "canPauseAutomaticRecovery", "pauseAutomaticRecovery",
            "executionRecoverySubmitDisabled", "updateExecutionRecoveryInput",
            "executionRecoveryChoices", "syncExecutionRecoveryChoice", "executionRecoveryChoiceLocked",
            "selectedExecutionRecoveryChoice", "executionRecoveryChoiceDisabled", "selectExecutionRecoveryChoice",
            "renderExecutionRecoveryChoices", "submitExecutionRecoveryChoice",
            "renderExecutionRecovery", "renderExecutionRecoveryInput", "renderExecutionRecoveryButton", "renderExecutionEvidenceRefresh", "canRefreshExecutionEvidence",
            "recheckExecutionBlockers", "executePlan", "textItems", "renderExecute", "renderRecheckDiagnostics", "reviewPanel",
            "challengeReviewDetails", "renderCollaborationEvidence",
            "renderProgress", "escapeHTML", "callout", "formatTime", "formatDateTime",
            "renderBugfix", "statusText", "jobLabel", "renderVerification", "verificationStatusText", "verificationRouteExplanation", "renderMinimumVerification",
            "renderManualCase", "renderCaseSteps", "materialCaseHistory", "renderMaterialCaseHistory", "renderManualCaseNavigation", "renderAcceptanceLogs", "logFilterToken",
            "isRequiredManualCase", "requiredManualIndexes", "allManualCasesAreGate", "effectiveManualCases",
            "memoryBlock", "renderAgentMemory",
        ):
            match = re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", source, re.MULTILINE | re.DOTALL)
            if match is None:
                raise AssertionError(f"Missing app function: {name}")
            parts.append(match.group())
        cls.functions = "\n".join(parts)
        cls.manual_check_handler = source.split('    document.querySelectorAll("[data-check-index]")', 1)[1].split('    document.querySelectorAll("[data-manual-case-jump]")', 1)[0]
        cls.manual_check_handler = 'document.querySelectorAll("[data-check-index]")' + cls.manual_check_handler

    def evaluate(self, expression, task=None, setup="", fields=None, ui=None):
        script = """
const input = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
let task = input.task, currentProjectId = "project-a", busy = false;
const UI_KEY_BASE = "blocker-test", storage = new Map(), requests = [], toasts = [];
const fields = input.fields;
const document = {querySelector: selector => fields[selector.slice(1)]};
const localStorage = {getItem: key => storage.get(key) || null, setItem: (key, value) => storage.set(key, value)};
let health = {ok: true, capabilities: {executionBlockerRecheck: true}};
const stages = ["discuss", "plan", "execute", "verify"].map(id => ({id}));
const render = () => {}, schedulePoll = () => {}, upsertTaskSummary = () => {};
const activeFlowStageId = () => task.stage;
const showToast = (...args) => toasts.push(args);
const hasSourceReadStep = () => false, sourceReadyForDiscussion = () => true;
const codexAppConnections = () => [], renderExecutionModeSelector = () => "", eventLogDetails = () => "";
const estimateProgress = () => ({value: 50, label: "执行中"});
const feedbackImagesPayload = () => [], clearFeedbackImages = () => {};
const renderFeedbackImageInput = () => "", feedbackImageItems = () => [], isCompletedStageView = () => false;
let post = async (url, payload) => { requests.push({url, payload}); return {task: {...task, activeJob: "execution", execution: {...task.execution, status: "running"}}}; };
""" + self.functions + "\nlet ui = {...structuredClone(defaultUi), taskId: task?.id || '', ...input.ui};\n" + setup + f"\n(async () => {{ process.stdout.write(JSON.stringify(await ({expression}))); }})().catch(error => {{ console.error(error); process.exitCode = 1; }});\n"
        result = subprocess.run(
            [NODE_BIN, "-e", script], text=True, capture_output=True, check=True,
            input=json.dumps({"task": task or self.task(), "fields": fields or {}, "ui": ui or {}}),
        )
        return json.loads(result.stdout)

    def task(self, task_id="blocked-task", stage="execute"):
        return {
            "id": task_id, "stage": stage, "source": {"type": "paste"},
            "plan": {"approved": True, "finalPath": "Plan.md"}, "worktree": {"path": "/tmp/worktree"},
            "discussion": {"status": "ready", "result": {"questions": [], "blocking_issues": ["依赖未接入"], "technical_checks": []}},
            "execution": {"status": "needs_attention", "phase": "implementation", "completionBlockers": ["依赖 <未接入>", "依赖 <未接入>", "尚未验证", " "]},
        }

    def test_budgeted_slice_requires_topup_then_offers_ordinary_continue(self):
        task = self.task()
        task["tokenUsageView"] = {"executionBudget": {"resumeCheckpoint": True}}
        task["execution"].update(status="partial", mode="acceptance_fix", result={"manual_cases": ["check"]})
        for ready in (False, True):
            task["execution"]["automaticRecovery"] = dict(status="waiting_for_change",
                stopReason="execution_budget", budgetReady=ready, enabled=True)
            html = self.evaluate("renderExecute()", task)
            self.assertIn('id="executePlan"', html)
            self.assertEqual('id="executePlan" disabled' in html, not ready)
            self.assertNotIn('id="recheckExecutionBlockers"', html)
            self.assertNotIn('id="acceptPartialExecution"', html)

    def test_execution_blockers_have_distinct_escaped_deduplicated_recovery_controls(self):
        html = self.evaluate("renderExecute()", ui={"executionBlockerNote": "已经处理 <依赖>"})
        self.assertEqual(html.count("<li>依赖 &lt;未接入&gt;</li>"), 1)
        self.assertIn("<li>尚未验证</li>", html)
        self.assertIn("本次变化/处理说明", html)
        self.assertIn("已经处理 &lt;依赖&gt;", html)
        self.assertIn('id="recheckExecutionBlockers"', html)
        self.assertNotRegex(html, r'<button[^>]*id="recheckExecutionBlockers"[^>]*disabled')
        self.assertIn("重新核实并继续", html)
        self.assertNotIn('id="executePlan"', html)
        self.assertNotIn("处理 Review 发现", html)

    def test_rejected_report_findings_visible_escaped_without_starting_work(self):
        for status in ("running", "error", "needs_attention"):
            with self.subTest(status=status):
                task = self.task()
                task["execution"].update(status=status, phase="blocker_recheck", recheckDiagnostics={
                    "status": "pending", "summary": "版本 <变化>，自动重新核实",
                    "negative_findings": [{"check_id": "CHK-UPGRADE", "result": "实际180，文档90<script>",
                                           "evidence": ["git show <commit>:file"]}],
                })
                result = self.evaluate("({html: renderExecute(), requests})", task)
                self.assertIn("复核记录待确认", result["html"])
                self.assertIn("实际180，文档90&lt;script&gt;", result["html"])
                self.assertIn("原失败和人工验收要求继续保留", result["html"])
                self.assertNotIn("<script>", result["html"])
                self.assertEqual(result["requests"], [])

    def test_superseded_rejection_hidden_but_row_diagnostics_still_visible(self):
        task = self.task()
        task["execution"]["recheckDiagnostics"] = {"status": "superseded", "summary": "旧轮次已重新核实"}
        task["execution"]["blockerRecheck"] = {"verificationAdoptionDiagnostics": [
            {"check_id": "CHK-A", "scope": "<运行>", "reason": "缺本轮工具回执 <不能通过>"},
        ]}
        result = self.evaluate("({html: renderExecute(), requests})", task)
        self.assertNotIn("旧轮次已重新核实", result["html"])
        self.assertIn("检查记录采纳说明", result["html"])
        self.assertIn("缺本轮工具回执 &lt;不能通过&gt;", result["html"])
        self.assertIn("其他有效记录已独立处理", result["html"])
        self.assertEqual(result["requests"], [])

    def test_review_repair_and_normal_execution_keep_original_button(self):
        for status, phase, expected in (("idle", "implementation", "快速执行 Plan"), ("needs_attention", "review", "快速处理 Review 发现")):
            with self.subTest(status=status):
                task = self.task()
                task["execution"].update(status=status, phase=phase)
                html = self.evaluate("renderExecute()", task)
                self.assertIn('id="executePlan"', html)
                self.assertIn(expected, html)
                self.assertNotIn('id="recheckExecutionBlockers"', html)
                self.assertNotIn('id="executionBlockerNote"', html)

    def test_issue_shows_plain_headline_and_folds_id_and_full_finding_into_details(self):
        task = self.task()
        full = "USFB-X-HOST-PROJECTION；完整 scope 说明。原检查仍真实失败。"
        task["execution"]["blockerRecheck"] = {"status": "complete", "result": {"can_continue": False, "checks": [
            {"id": "check-gap-44dc", "status": "open", "title": "控制台还没确认这项检查归谁处理",
             "plain_finding": "检查仍然失败 <未解决>，要等控制台维护后才能继续。", "finding": full,
             "evidence": ["hub.py:10"], "next_action": "你无需操作，等待控制台维护。"},
            {"id": "old", "status": "open", "finding": "还缺广告配置。其余说明很长", "next_action": "提供广告位"},
        ]}}
        html = self.evaluate("renderExecute()", task)
        self.assertIn("<strong>控制台还没确认这项检查归谁处理</strong><br>检查仍然失败 &lt;未解决&gt;，要等控制台维护后才能继续。", html)
        self.assertNotIn("<strong>check-gap-44dc</strong>", html)
        self.assertIn(f"<summary>技术详情</summary><ul><li>记录编号：check-gap-44dc</li><li>完整说明：{full}</li><li>hub.py:10</li>", html)
        # Reports written before the display fields existed fall back to the first sentence.
        self.assertIn("<li>还缺广告配置<p>下一步：提供广告位</p>", html)
        self.assertIn("<li>完整说明：还缺广告配置。其余说明很长</li>", html)

    def test_latest_recheck_groups_all_outcomes_without_repeating_old_blockers(self):
        task = self.task()
        task["execution"]["blockerRecheck"] = {"status": "complete", "result": {"can_continue": False, "checks": [
            {"id": "fixed", "status": "resolved", "finding": "依赖已经接入", "next_action": "无需处理"},
            {"id": "open", "status": "open", "finding": "还缺 <配置>", "next_action": "补齐 <国家> 映射"},
            {"id": "device", "status": "pending_verification", "finding": "真机待验收", "next_action": "人工验收"},
            {"id": "fix", "status": "actionable", "finding": "已找到修复位置", "evidence": ["Assets/Fix.cs:10 <证据>"], "next_action": "继续修改"},
        ]}}
        html = self.evaluate("renderExecute()", task)
        self.assertIn("还缺 &lt;配置&gt;", html)
        self.assertIn("下一步：补齐 &lt;国家&gt; 映射", html)
        self.assertNotIn("依赖 &lt;未接入&gt;", html)
        self.assertIn("依赖已经接入", html)
        self.assertIn('class="recovery-resolved"><summary>已核实解决（1）', html)
        self.assertNotIn('class="recovery-resolved" open', html)
        self.assertIn("真机待验收", html)
        self.assertIn("已找到修复位置", html)
        self.assertIn("Assets/Fix.cs:10 &lt;证据&gt;", html)
        for status in ("open", "actionable", "pending_verification"):
            self.assertIn(f'data-recovery-status="{status}"', html)
        self.assertIn('id="recheckExecutionBlockers"', html)

    def test_recheck_error_is_visible_and_can_be_retried(self):
        for status, phase in (("needs_attention", "implementation"), ("error", "blocker_recheck"), ("failed", "blocker_recheck"), ("interrupted", "blocker_recheck")):
            with self.subTest(status=status):
                task = self.task()
                task["execution"].update(status=status, phase=phase, error="复核连接 <中断>", blockerRecheck={"status": "error", "error": "连接中断"})
                task["agentMemory"] = {"sessions": {"app": "old-thread"}}
                html = self.evaluate("renderExecute()", task)
                self.assertIn("本次核实未完成", html)
                self.assertIn("复核连接 &lt;中断&gt;", html)
                self.assertIn('id="recheckExecutionBlockers"', html)
                self.assertIn("依赖 &lt;未接入&gt;", html)
                self.assertNotIn('id="executePlan"', html)
                self.assertNotIn('id="resetExecutionSession"', html)
                requests = self.evaluate("recheckExecutionBlockers().then(() => requests)", task)
                self.assertTrue(requests[0]["payload"]["recheckBlockers"])

    def test_recovery_status_drives_specific_action_without_clearing_server_gates(self):
        variants = (
            ("waiting_for_input", "open", "提交补充并重新核实"),
            ("actionable", "actionable", "核实并继续实施"),
            ("ready_for_verification", "pending_verification", "核实并进入人工复验"),
            ("blocked", "open", "重新核实并继续"),
        )
        for status, issue_status, button in variants:
            with self.subTest(status=status):
                task = self.task()
                task["verification"] = {"approved": False, "checks": [False]}
                task["execution"]["recovery"] = {"status": status, "next_action": "处理 <当前证据>", "issues": [
                    {"id": "current", "status": issue_status, "finding": "当前 <待办>", "next_action": "核对原始记录"},
                ]}
                result = self.evaluate("(() => { const before = JSON.stringify(task); const html = renderExecute(); return {html, unchanged: before === JSON.stringify(task)}; })()", task)
                self.assertIn(button, result["html"])
                self.assertIn("处理 &lt;当前证据&gt;", result["html"])
                self.assertNotIn("依赖 &lt;未接入&gt;", result["html"])
                self.assertNotIn('id="acceptPartialExecution"', result["html"])
                self.assertNotIn('id="executePlan"', result["html"])
                self.assertTrue(result["unchanged"])

    def test_ready_recovery_without_legacy_blockers_still_uses_server_recheck(self):
        task = self.task()
        task["execution"].update(completionBlockers=[], recovery={"status": "ready_for_verification", "issues": [], "next_action": "复验首胜入口"})
        result = self.evaluate("recheckExecutionBlockers().then(() => ({requests, html: renderExecutionRecovery({...task.execution, status: 'needs_attention'})}))", task)
        self.assertEqual(result["requests"][0]["payload"], {"feedback": "", "images": [], "recheckBlockers": True, "mode": "fast"})
        self.assertIn("复验首胜入口", result["html"])
        self.assertNotIn("依赖 &lt;未接入&gt;", result["html"])

    def test_pending_and_resolved_checks_do_not_resurrect_old_open_text_or_skip_server(self):
        for status, label in (("pending_verification", "核实并准备人工复验"), ("resolved", "核实并继续后续流程")):
            with self.subTest(status=status):
                task = self.task()
                task["execution"]["blockerRecheck"] = {"status": "complete", "result": {"can_continue": True, "checks": [{"id": "old", "status": status, "finding": "已有修复待确认"}]}}
                html = self.evaluate("renderExecute()", task)
                self.assertIn(label, html)
                self.assertNotIn("依赖 &lt;未接入&gt;", html)
                self.assertNotIn('id="executePlan"', html)
                self.assertNotIn('id="acceptPartialExecution"', html)

    def test_open_or_unknown_issue_still_requires_resolution_despite_ready_hint(self):
        task = self.task()
        task["execution"]["recovery"] = {"status": "ready_for_verification", "issues": [{"id": "failure", "status": "unknown", "finding": "有效检查失败"}]}
        html = self.evaluate("renderExecute()", task)
        self.assertIn("仍需解决（1）", html)
        self.assertIn("有效检查失败", html)
        self.assertNotIn("核实并进入人工复验", html)
        self.assertIn("重新核实并继续", html)

    def test_unchanged_waiting_state_keeps_draft_submission_available(self):
        task = self.task()
        task["execution"]["recovery"] = {"status": "waiting_for_input", "unchanged": True, "issues": [{"status": "open", "finding": "缺原始配置"}], "next_action": "提供国家映射导出"}
        result = self.evaluate("(() => { const html = renderExecute(); return recheckExecutionBlockers().then(() => ({html, requests})); })()", task, ui={"executionBlockerNote": "已补充配置"})
        self.assertIn("本次未发现新增材料或工作区变化", result["html"])
        self.assertIn("提供国家映射导出", result["html"])
        self.assertNotRegex(result["html"], r'<button[^>]*id="recheckExecutionBlockers"[^>]*disabled')
        self.assertEqual(result["requests"][0]["payload"]["feedback"], "已补充配置")

    def test_attention_labels_do_not_call_implementation_blockers_review_findings(self):
        task = self.task()
        self.assertEqual(self.evaluate("statusText()", task), "实施有待解决项")
        task["execution"].update(completionBlockers=[])
        self.assertEqual(self.evaluate("statusText()", task), "执行有待处理项")
        self.assertIn("继续处理执行待办", self.evaluate("renderExecute()", task))
        task["execution"]["phase"] = "review"
        self.assertEqual(self.evaluate("statusText()", task), "Review 仍有发现")

    def test_automatic_recovery_renders_status_budget_and_reason_without_starting_work(self):
        labels = {
            "armed": "已启用自动恢复", "checking": "正在自动核实", "repairing": "正在自动续修",
            "waiting_for_change": "等待新证据", "paused": "自动恢复已暂停", "ready_for_verification": "自动处理已结束，等待人工复验",
        }
        for status, label in labels.items():
            with self.subTest(status=status):
                task = self.task()
                task["execution"]["automaticRecovery"] = {"enabled": True, "generation": 1, "status": status, "checks": 1, "repairs": 0, "reason": "仍缺 <后台配置>"}
                result = self.evaluate("(() => { const before = JSON.stringify(task); const html = renderExecute(); return {html, requests, unchanged: before === JSON.stringify(task)}; })()", task, setup="health.capabilities.automaticExecutionRecovery = true;")
                self.assertIn(label, result["html"])
                self.assertIn("本轮已自动核实 1 次，续修 0 次；最多续修 1 次", result["html"])
                self.assertIn("仍缺 &lt;后台配置&gt;", result["html"])
                self.assertIn("依赖 &lt;未接入&gt;", result["html"])
                self.assertEqual(result["requests"], [])
                self.assertTrue(result["unchanged"])
                if status == "waiting_for_change":
                    self.assertIn("连续两次扫描确认稳定", result["html"])
                    self.assertIn("扫描间隔约 30 秒", result["html"])

    def test_automatic_recovery_empty_note_does_not_offer_or_send_a_repeat_request(self):
        task = self.task()
        task["execution"]["automaticRecovery"] = {"enabled": True, "status": "waiting_for_change", "checks": 1, "repairs": 0}
        result = self.evaluate("(() => { const html = renderExecute(); return recheckExecutionBlockers().then(() => ({html, requests, toasts})); })()", task, setup="health.capabilities.automaticExecutionRecovery = true;", ui={"executionBlockerNote": "  "})
        self.assertIn("提交说明并继续", result["html"])
        self.assertRegex(result["html"], r'<button[^>]*id="recheckExecutionBlockers"[^>]*disabled')
        self.assertNotRegex(result["html"], r'<button[^>]*class="primary"[^>]*id="recheckExecutionBlockers"')
        self.assertEqual(result["requests"], [])
        self.assertIn("等待新证据", result["toasts"][0][0])

    def test_automatic_recovery_note_enables_one_submit_and_preserves_failure_draft(self):
        task = self.task()
        task["execution"]["automaticRecovery"] = {"enabled": True, "status": "waiting_for_change", "checks": 1, "repairs": 0}
        setup = """
health.capabilities.automaticExecutionRecovery = true;
fields.recheckExecutionBlockers = {disabled: true, classList: {toggle: (name, value) => {fields.recheckExecutionBlockers.primary = value;}}};
"""
        result = self.evaluate("(() => { updateExecutionRecoveryInput(); const button = {...fields.recheckExecutionBlockers, classList: undefined}; return recheckExecutionBlockers().then(() => ({button, requests, ui})); })()", task, setup, fields={"executionBlockerNote": {"value": "已更新关联工作树"}})
        self.assertFalse(result["button"]["disabled"])
        self.assertTrue(result["button"]["primary"])
        self.assertEqual(len(result["requests"]), 1)
        self.assertEqual(result["requests"][0]["payload"], {"feedback": "已更新关联工作树", "images": [], "recheckBlockers": True, "mode": "fast"})
        self.assertEqual(result["ui"]["executionBlockerNote"], "")
        result = self.evaluate("recheckExecutionBlockers().then(() => ({ui, toasts}))", task, setup + 'post = async () => {throw new Error("提交失败");};', fields={"executionBlockerNote": {"value": "新证据说明"}})
        self.assertEqual(result["ui"]["executionBlockerNote"], "新证据说明")
        self.assertIn("提交失败", result["toasts"][0])

    def test_automatic_recovery_allows_external_refresh_after_first_open_without_unchanged(self):
        task = self.task()
        task["execution"].update(automaticRecovery={"enabled": True, "status": "waiting_for_change", "checks": 1, "repairs": 0}, recovery={"status": "waiting_for_input", "unchanged": False, "issues": [{"status": "open", "finding": "外部配置尚缺"}]})
        result = self.evaluate("(() => { const html = renderExecute(); return recheckExecutionBlockers(true).then(() => ({html, requests})); })()", task, setup="health.capabilities.automaticExecutionRecovery = true;")
        self.assertNotRegex(result["html"], r'<button[^>]*id="refreshExecutionEvidence"[^>]*disabled')
        self.assertEqual(result["requests"][0]["payload"]["forceRecheck"], True)
        self.assertEqual(result["requests"][0]["payload"]["feedback"], "")
        legacy = self.evaluate("(() => { const html = renderExecute(); return recheckExecutionBlockers(true).then(() => ({html, requests})); })()", task)
        self.assertNotIn('id="refreshExecutionEvidence"', legacy["html"])
        self.assertEqual(legacy["requests"], [])

    def test_automatic_recovery_running_states_show_progress_and_prevent_duplicate_submission(self):
        for stage, status, phase, label in (("execute", "checking", "blocker_recheck", "正在自动核实"), ("bugfix", "repairing", "implementation", "正在自动续修")):
            with self.subTest(stage=stage):
                task = self.task(stage=stage)
                task.update(git={"committed": False}, bugfix={"status": "running"}, activeJob="execution")
                task["execution"].update(status="running", phase=phase, flowMode="fast", automaticRecovery={"enabled": True, "status": status, "checks": 1, "repairs": 1})
                result = self.evaluate("(() => { const html = task.stage === 'bugfix' ? renderBugfix() : renderExecute(); return recheckExecutionBlockers().then(() => ({html, requests})); })()", task, setup="health.capabilities.automaticExecutionRecovery = true;", ui={"executionBlockerNote": "新说明"})
                self.assertIn(label, result["html"])
                self.assertIn('id="cancelExecution"', result["html"])
                self.assertNotIn('id="recheckExecutionBlockers"', result["html"])
                self.assertEqual(result["requests"], [])

    def test_automatic_capability_and_enabled_state_never_activate_legacy_tasks(self):
        setups = (
            "health.capabilities.automaticExecutionRecovery = false;", "health.capabilities.automaticExecutionRecovery = 'true';",
            "health.capabilities.automaticExecutionRecovery = true; delete task.execution.automaticRecovery;",
            "health.capabilities.automaticExecutionRecovery = true; task.execution.automaticRecovery.enabled = false;",
        )
        for setup in setups:
            with self.subTest(setup=setup):
                task = self.task()
                task["execution"]["automaticRecovery"] = {"enabled": True, "status": "waiting_for_change", "checks": 1, "repairs": 0}
                result = self.evaluate("(() => { const html = renderExecute(); return recheckExecutionBlockers().then(() => ({html, requests})); })()", task, setup)
                self.assertNotIn('class="section automatic-recovery"', result["html"])
                self.assertIn("重新核实并继续", result["html"])
                self.assertNotRegex(result["html"], r'<button[^>]*id="recheckExecutionBlockers"[^>]*disabled')
                self.assertEqual(len(result["requests"]), 1)

    def test_historical_automatic_state_is_not_presented_as_active_after_approval_or_commit(self):
        for field in ("verification", "git"):
            task = self.task()
            task[field] = {"approved": True} if field == "verification" else {"committed": True}
            task["execution"]["automaticRecovery"] = {"enabled": True, "status": "waiting_for_change", "checks": 2, "repairs": 1}
            html = self.evaluate("renderAutomaticRecovery()", task, setup="health.capabilities.automaticExecutionRecovery = true;")
            self.assertEqual(html, "")

    def test_idle_automatic_wait_can_pause_via_cancel_without_changing_results_or_draft(self):
        for stage in ("execute", "bugfix"):
            with self.subTest(stage=stage):
                task = self.task(stage=stage)
                task["verification"] = {"approved": False, "checks": [False]}
                task["execution"].update(result={"summary": "已有修改", "manual_cases": [{"title": "需复验"}]}, automaticRecovery={"enabled": True, "status": "waiting_for_change", "checks": 1, "repairs": 0})
                setup = """
health.capabilities.automaticExecutionRecovery = true;
post = async (url, payload) => {
  requests.push({url, payload});
  return {task: {...task, execution: {...task.execution, automaticRecovery: {...task.execution.automaticRecovery, enabled: false, status: 'paused', reason: '用户暂停 <观察>'}}}};
};
"""
                result = self.evaluate("(() => { const html = renderAutomaticRecovery(); return pauseAutomaticRecovery().then(() => ({html, requests, task, ui, paused: renderAutomaticRecovery(), button: renderExecutionRecoveryButton(executionRecoveryState())})); })()", task, setup, ui={"executionBlockerNote": "待提交的新说明"})
                self.assertIn('id="pauseAutomaticRecovery"', result["html"])
                self.assertEqual(result["requests"], [{"url": "/api/tasks/blocked-task/cancel", "payload": {}}])
                self.assertEqual(result["task"]["stage"], stage)
                self.assertEqual(result["task"]["execution"]["result"], task["execution"]["result"])
                self.assertEqual(result["task"]["verification"], task["verification"])
                self.assertEqual(result["ui"]["executionBlockerNote"], "待提交的新说明")
                self.assertIn("自动恢复已暂停", result["paused"])
                self.assertIn("用户暂停 &lt;观察&gt;", result["paused"])
                self.assertIn("后台观察与自动续接已暂停", result["paused"])
                self.assertNotIn('id="pauseAutomaticRecovery"', result["paused"])
                self.assertNotRegex(result["button"], r'<button[^>]*id="recheckExecutionBlockers"[^>]*disabled')

    def test_paused_automatic_recovery_allows_explicit_manual_resume(self):
        task = self.task()
        task["execution"]["automaticRecovery"] = {"enabled": False, "status": "paused", "checks": 1, "repairs": 0, "reason": "用户已暂停"}
        result = self.evaluate("(() => { const html = renderExecute(); return recheckExecutionBlockers().then(() => ({html, requests})); })()", task, setup="health.capabilities.automaticExecutionRecovery = true;", ui={"executionBlockerNote": "继续处理已补充的配置"})
        self.assertIn("自动恢复已暂停", result["html"])
        self.assertNotRegex(result["html"], r'<button[^>]*id="recheckExecutionBlockers"[^>]*disabled')
        self.assertEqual(result["requests"][0]["payload"]["feedback"], "继续处理已补充的配置")
        self.assertTrue(result["requests"][0]["payload"]["recheckBlockers"])

    def test_pause_requires_idle_enabled_waiting_state_and_current_supported_task(self):
        setups = (
            "task.activeJob = 'execution';", "task.archivedAt = 'now';", "health.capabilities.automaticExecutionRecovery = false;",
            "task.execution.automaticRecovery.enabled = false;", "task.execution.automaticRecovery.status = 'checking';",
            "task.execution.automaticRecovery.status = 'repairing';", "task.execution.automaticRecovery.status = 'paused';",
            "task.stage = 'verify';", "task.stage = 'bugfix'; task.bugfix = {status: 'verify'};", "task.git = {committed: true};",
        )
        for setup in setups:
            with self.subTest(setup=setup):
                task = self.task()
                task["execution"]["automaticRecovery"] = {"enabled": True, "status": "waiting_for_change", "checks": 1, "repairs": 0}
                result = self.evaluate("pauseAutomaticRecovery().then(() => ({requests, html: renderAutomaticRecovery()}))", task, "health.capabilities.automaticExecutionRecovery = true;" + setup)
                self.assertEqual(result["requests"], [])
                self.assertNotIn('id="pauseAutomaticRecovery"', result["html"])

    def test_pause_failure_preserves_state_and_response_cannot_switch_selected_task(self):
        task = self.task()
        task["execution"]["automaticRecovery"] = {"enabled": True, "status": "waiting_for_change", "checks": 1, "repairs": 0}
        setup = "health.capabilities.automaticExecutionRecovery = true;"
        failed = self.evaluate("pauseAutomaticRecovery().then(() => ({task, ui, toasts}))", task, setup + "post = async () => {throw new Error('暂停失败');};", ui={"executionBlockerNote": "未提交草稿"})
        self.assertTrue(failed["task"]["execution"]["automaticRecovery"]["enabled"])
        self.assertEqual(failed["ui"]["executionBlockerNote"], "未提交草稿")
        self.assertIn("暂停失败", failed["toasts"][0])
        switched = self.evaluate("pauseAutomaticRecovery().then(() => ({task, ui}))", task, setup + "post = async () => {const original = task; setTask({...task, id: 'other-task'}); ui.executionBlockerNote = '另一任务草稿'; return {task: original};};")
        self.assertEqual(switched["task"]["id"], "other-task")
        self.assertEqual(switched["ui"]["executionBlockerNote"], "另一任务草稿")

    def test_external_evidence_refresh_is_explicit_and_does_not_change_gates_locally(self):
        task = self.task()
        task["verification"] = {"approved": False}
        task["execution"]["recovery"] = {"status": "waiting_for_input", "unchanged": True, "issues": [{"status": "open", "finding": "等外部配置"}]}
        result = self.evaluate("(() => { const before = JSON.stringify(task); const html = renderExecute(); return recheckExecutionBlockers(true).then(() => ({html, requests, unchanged: before === JSON.stringify(task)})); })()", task, setup="post = async (url, payload) => {requests.push({url, payload}); return {task};};")
        self.assertIn('id="refreshExecutionEvidence"', result["html"])
        self.assertIn("重新读取外部证据", result["html"])
        self.assertEqual(result["requests"][0]["payload"], {"feedback": "", "images": [], "recheckBlockers": True, "mode": "fast", "forceRecheck": True})
        self.assertTrue(result["unchanged"])

    def test_primary_mouse_event_or_truthy_values_never_force_evidence_refresh(self):
        task = self.task()
        task["execution"]["recovery"] = {"status": "waiting_for_input", "unchanged": True, "issues": [{"status": "open", "finding": "等外部配置"}]}
        for argument in ("{type: 'click', isTrusted: true}", "'true'", "1", "undefined"):
            with self.subTest(argument=argument):
                requests = self.evaluate(f"recheckExecutionBlockers({argument}).then(() => requests)", task)
                self.assertEqual(len(requests), 1)
                self.assertNotIn("forceRecheck", requests[0]["payload"])

    def test_external_refresh_is_only_available_for_unchanged_waiting_and_supported_backend(self):
        for status, unchanged in (("waiting_for_input", False), ("actionable", True), ("ready_for_verification", True), ("blocked", True)):
            with self.subTest(status=status, unchanged=unchanged):
                task = self.task()
                task["execution"]["recovery"] = {"status": status, "unchanged": unchanged, "issues": []}
                result = self.evaluate("recheckExecutionBlockers(true).then(() => ({requests, html: renderExecute()}))", task)
                self.assertEqual(result["requests"], [])
                self.assertNotIn('id="refreshExecutionEvidence"', result["html"])
        task = self.task(stage="bugfix")
        task.update(git={"committed": False}, bugfix={"status": "review"})
        task["execution"]["recovery"] = {"status": "waiting_for_input", "unchanged": True, "issues": []}
        result = self.evaluate("recheckExecutionBlockers(true).then(() => ({requests, html: renderBugfix()}))", task, setup="health.capabilities.executionBlockerRecheck = false;")
        self.assertEqual(result["requests"], [])
        self.assertRegex(result["html"], r'<button[^>]*id="refreshExecutionEvidence"[^>]*disabled')

    def test_uncommitted_bugfix_uses_recovery_action_and_does_not_run_plain_execution(self):
        task = self.task(stage="bugfix")
        task.update(git={"committed": False}, bugfix={"status": "review", "description": "首胜反馈"})
        result = self.evaluate("(() => { const html = renderBugfix(); return recheckExecutionBlockers().then(() => ({html, requests})); })()", task)
        self.assertIn('id="recheckExecutionBlockers"', result["html"])
        self.assertNotIn('id="continueBugfix"', result["html"])
        self.assertNotIn("Review 仍有发现", result["html"])
        self.assertTrue(result["requests"][0]["payload"]["recheckBlockers"])

    def test_completed_accepted_and_bugfix_verification_views_cannot_recover_stale_issues(self):
        for setup in ('task.execution.status = "complete";', 'task.stage = "bugfix"; task.git = {committed: true};', 'task.stage = "bugfix"; task.bugfix = {status: "verify"};', 'task.stage = "bugfix"; task.bugfix = {status: "commit"};'):
            with self.subTest(setup=setup):
                self.assertEqual(self.evaluate("recheckExecutionBlockers().then(() => requests)", setup=setup), [])

    def test_verification_unchecked_means_pending_and_approval_still_requires_manual_checks(self):
        task = self.task(stage="verify")
        task["execution"].update(status="complete", result={"summary": "修复完成，尚未复验", "manual_cases": [{"title": "首胜回首页", "required": True, "steps": ["完成一局"], "expected": "可以继续"}]})
        task["verification"] = {"approved": False, "revision": 1, "checks": [False]}
        result = self.evaluate("(() => { const before = JSON.stringify(task); const html = renderVerification(); return {html, taskUnchanged: before === JSON.stringify(task)}; })()", task)
        self.assertIn("还有 1 项必测用例等你验证", result["html"])
        self.assertIn("还没验证", result["html"])
        self.assertIn("没勾选只表示还没验，不代表有问题", result["html"])
        self.assertRegex(result["html"], r'<button[^>]*id="approveVerification"[^>]*disabled')
        self.assertTrue(result["taskUnchanged"])
        task["verification"]["checks"] = [True]
        html = self.evaluate("renderVerification()", task)
        self.assertIn("必测用例已全部勾选，还差最后一步：点底部按钮确认通过", html)
        self.assertNotRegex(html, r'<button[^>]*id="approveVerification"[^>]*disabled')

    def test_recorded_approval_is_distinct_from_historical_summary_without_rewriting_evidence(self):
        task = self.task(stage="verify")
        task["execution"].update(status="complete", result={"summary": "当时尚未复验 approved=false", "manual_cases": [{"title": "主流程", "required": True}]})
        task["verification"] = {"approved": True, "approvedAt": "2026-10-20T11:48:59Z", "revision": 2, "checks": [True]}
        task["agentMemory"] = {"summary": "旧记录：未实现", "nextAction": "补材料"}
        result = self.evaluate("(() => { const before = JSON.stringify(task); const html = renderVerification() + renderAgentMemory(); return {html, taskUnchanged: before === JSON.stringify(task)}; })()", task)
        for phrase in ("人工验收已通过", "执行摘要（执行当时记录）", "当时尚未复验 approved=false", "旧记录：未实现", "历史摘要中的待办不代表当前仍未完成", "记忆记录的下一步"):
            self.assertIn(phrase, result["html"])
        self.assertTrue(result["taskUnchanged"])

    def test_material_history_keeps_case_indexes_and_displays_no_checkbox(self):
        task = self.task(stage="verify")
        old = {"title": "旧编号要求", "required": True, "steps": ["催交编号"]}
        current = {"title": "实际播放和奖励", "required": True, "steps": ["验证真实回调"]}
        cases = [old, current]
        task["execution"]["result"] = {"manual_cases": cases}
        task["execution"]["manualCaseRouting"] = {
            "source_cases": cases, "manual_cases": [{**old, "required": False}, current],
            "supersededMaterialCases": [{"index": 0, "original": old, "sourceRevision": 152,
                                        "sourceFile": "source.json", "configFile": "config.json",
                                        "sourceSha256": "source-digest", "configSha256": "config-digest"}]}
        task["verification"] = {"approved": False, "checks": [False, False]}
        html = self.evaluate("renderVerification()", task)
        self.assertIn("已由新版材料替代的验收要求（1）", html)
        self.assertIn("原用例 1 · 旧编号要求", html)
        self.assertNotIn('data-check-index="0"', html)
        self.assertNotIn('data-manual-case-jump="0"', html)
        self.assertIn('data-check-index="1"', html)
        self.assertIn('data-manual-case-jump="1"', html)
        self.assertIn("实际播放和奖励", html)
        self.assertIn("source-digest", html)

    def test_check_changes_update_pending_labels_without_approving_the_task(self):
        task = self.task(stage="verify")
        task["execution"]["result"] = {"manual_cases": [{"title": "主流程", "required": True}]}
        task["verification"] = {"approved": False}
        setup = """
const elements = {'#approveVerification': {}, '[data-manual-case-state="0"]': {}, '[data-verification-status]': {}};
let change;
const checkbox = {dataset: {checkIndex: '0'}, checked: true, addEventListener: (name, callback) => {change = callback;}};
document.querySelectorAll = () => [checkbox];
document.querySelector = selector => elements[selector];
""" + self.manual_check_handler
        result = self.evaluate("(() => { change(); const checked = structuredClone(elements); checkbox.checked = false; change(); return {checked, unchecked: elements, task}; })()", task, setup)
        self.assertEqual(result["checked"]['[data-manual-case-state="0"]']["textContent"], "已验证通过")
        self.assertIn("必测用例已全部勾选，还差最后一步：点底部按钮确认通过", result["checked"]["[data-verification-status]"]["textContent"])
        self.assertFalse(result["checked"]["#approveVerification"]["disabled"])
        self.assertEqual(result["unchecked"]['[data-manual-case-state="0"]']["textContent"], "还没验证")
        self.assertIn("还有 1 项必测用例等你验证", result["unchecked"]["[data-verification-status]"]["textContent"])
        self.assertTrue(result["unchecked"]["#approveVerification"]["disabled"])
        self.assertFalse(result["task"]["verification"]["approved"])

    def test_running_recheck_shows_current_action_without_old_blocker_warning(self):
        task = self.task()
        task["execution"].update(status="running", phase="blocker_recheck", error="旧错误", flowMode="fast")
        html = self.evaluate("renderExecute()", task)
        self.assertIn("核实变化与阻塞", html)
        self.assertNotIn("blocker_recheck", html)
        self.assertNotIn("旧错误", html)
        self.assertNotIn("依赖 &lt;未接入&gt;", html)
        self.assertNotIn('id="recheckExecutionBlockers"', html)

    def test_running_bugfix_distinguishes_implementation_review_and_recheck(self):
        variants = (
            ("implementation", "Bug 快速修改 · implementation", "停止当前修改", "Bug 定向修改正在运行"),
            ("review", "Bug 修改已完成 · 正在 Code Review", "停止 Code Review", "Bug 修改已完成 · Code Review 中"),
            ("blocker_recheck", "核实变化与阻塞", "停止当前修改", "核实变化与阻塞"),
        )
        for phase, title, stop, status in variants:
            with self.subTest(phase=phase):
                task = self.task(stage="bugfix")
                task.update(git={"committed": False}, bugfix={"status": "running"}, activeJob="execution")
                task["execution"].update(status="running", phase=phase, flowMode="fast")
                result = self.evaluate("({html: renderBugfix(), status: statusText()})", task)
                self.assertIn(title, result["html"])
                self.assertIn(f'id="cancelExecution">{stop}</button>', result["html"])
                self.assertEqual(result["status"], status)
                self.assertNotIn("依赖 &lt;未接入&gt;", result["html"])
                if phase != "review":
                    self.assertNotIn("Bug 修改已完成 · 正在 Code Review", result["html"])

    def test_original_execute_payload_does_not_gain_blocker_recheck_flag(self):
        result = self.evaluate("executePlan('').then(() => requests)", setup="delete health.capabilities;")
        self.assertEqual(result[0]["payload"], {"feedback": "", "resetSession": False, "images": [], "mode": "fast", "reviewMethod": "standard", "checks": []})

    def test_old_or_unknown_backend_disables_recheck_and_rejects_direct_handler_calls(self):
        for setup in ("health = null;", "health = {};", "health.capabilities = {};", "health.capabilities.executionBlockerRecheck = false;", "health.capabilities.executionBlockerRecheck = 'true';", "health.capabilities.executionBlockerRecheck = 1;"):
            with self.subTest(setup=setup):
                result = self.evaluate("recheckExecutionBlockers().then(() => ({requests, ui, toasts, html: renderExecute()}))", setup=setup, ui={"executionBlockerNote": "等待更新后发送"})
                self.assertEqual(result["requests"], [])
                self.assertEqual(result["ui"]["executionBlockerNote"], "等待更新后发送")
                self.assertIn("后台服务待更新", result["html"])
                self.assertIn("当前运行任务结束后重启服务", result["html"])
                self.assertRegex(result["html"], r'<button[^>]*id="recheckExecutionBlockers"[^>]*disabled')
                self.assertIn("后台服务待更新", result["toasts"][0][0])

    def test_recheck_captures_current_field_and_clears_only_after_success(self):
        result = self.evaluate("recheckExecutionBlockers().then(() => ({requests, ui, task}))", fields={"executionBlockerNote": {"value": "  已补齐依赖  "}})
        self.assertEqual(result["requests"], [{"url": "/api/tasks/blocked-task/execute", "payload": {"feedback": "已补齐依赖", "images": [], "recheckBlockers": True, "mode": "fast"}}])
        self.assertEqual(result["ui"]["executionBlockerNote"], "")
        self.assertEqual(result["ui"]["taskViews"]["blocked-task"]["executionBlockerNote"], "")
        self.assertEqual(result["task"]["execution"]["status"], "running")

    def test_recheck_failure_preserves_draft_and_blockers(self):
        result = self.evaluate("recheckExecutionBlockers().then(() => ({ui, task, toasts}))", setup='post = async () => { throw new Error("网络失败"); };', fields={"executionBlockerNote": {"value": "已处理，待核实"}})
        self.assertEqual(result["ui"]["executionBlockerNote"], "已处理，待核实")
        self.assertEqual(result["ui"]["taskViews"]["blocked-task"]["executionBlockerNote"], "已处理，待核实")
        self.assertEqual(result["task"]["execution"]["status"], "needs_attention")
        self.assertIn("网络失败", result["toasts"][0])

    def test_execution_response_does_not_switch_task_or_clear_another_draft(self):
        setup = """
post = async (url, payload) => {
  requests.push({url, payload});
  const original = {...task, activeJob: "execution"};
  setTask({...task, id: "other-task"});
  ui.executionBlockerNote = "另一个任务的草稿";
  saveUi();
  return {task: original};
};
"""
        result = self.evaluate("recheckExecutionBlockers().then(() => ({ui, task, requests}))", setup=setup, ui={"executionBlockerNote": "原任务说明"})
        self.assertEqual(result["task"]["id"], "other-task")
        self.assertEqual(result["ui"]["executionBlockerNote"], "另一个任务的草稿")
        self.assertEqual(result["ui"]["taskViews"]["blocked-task"]["executionBlockerNote"], "")
        self.assertEqual(result["requests"][0]["payload"]["feedback"], "原任务说明")

    def test_newer_note_typed_during_request_survives_success(self):
        result = self.evaluate("recheckExecutionBlockers().then(() => ui.executionBlockerNote)", setup='post = async () => { ui.executionBlockerNote = "新增说明"; return {task}; };', ui={"executionBlockerNote": "已发送说明"})
        self.assertEqual(result, "新增说明")

    def test_project_switch_does_not_write_response_or_draft_into_new_project(self):
        setup = """
post = async () => {
  const original = task;
  currentProjectId = "project-b";
  task = {...task, id: "other-task"};
  ui = {...structuredClone(defaultUi), taskId: task.id, executionBlockerNote: "新项目草稿"};
  saveUi();
  return {task: original};
};
"""
        result = self.evaluate("recheckExecutionBlockers().then(() => ({task, ui, original: JSON.parse(storage.get(uiStorageKey('project-a'))), other: JSON.parse(storage.get(uiStorageKey('project-b')))}))", setup=setup, ui={"executionBlockerNote": "原项目说明"})
        self.assertEqual(result["task"]["id"], "other-task")
        self.assertEqual(result["ui"]["executionBlockerNote"], "新项目草稿")
        self.assertEqual(result["other"]["executionBlockerNote"], "新项目草稿")
        self.assertEqual(result["original"]["executionBlockerNote"], "")
        self.assertEqual(result["original"]["taskViews"]["blocked-task"]["executionBlockerNote"], "")

    def test_blocker_drafts_restore_independently_on_task_switch(self):
        result = self.evaluate("(() => { captureVisibleFields(); const original = task; setTask({...task, id: 'other-task'}); ui.executionBlockerNote = '另一个任务'; saveUi(); setTask(original); return {ui, stored: JSON.parse(storage.get(uiStorageKey()))}; })()", fields={"executionBlockerNote": {"value": "当前任务输入"}})
        self.assertEqual(result["ui"]["executionBlockerNote"], "当前任务输入")
        self.assertEqual(result["stored"]["taskViews"]["other-task"]["executionBlockerNote"], "另一个任务")

    def test_recheck_ignores_busy_active_archived_or_unrelated_stages(self):
        for setup in ("busy = true;", 'task.activeJob = "execution";', 'task.archivedAt = "now";', 'task.stage = "verify";', 'task.execution.phase = "review";', 'task.execution.completionBlockers = [];'):
            with self.subTest(setup=setup):
                self.assertEqual(self.evaluate("recheckExecutionBlockers().then(() => requests)", setup=setup), [])

    def test_discussion_verification_submits_answers_and_raw_user_note(self):
        task = self.task(stage="discuss")
        task["discussion"]["result"]["questions"] = [
            {"id": "choice", "options": [{"value": "skip", "label": "没有底价则跳过"}]},
            {"id": "custom", "options": []},
        ]
        result = self.evaluate("verifyBlockers().then(() => ({requests, ui}))", task, fields={"discussionNote": {"value": "  已确认按此规则  "}}, ui={"answers": {"choice": "skip", "custom": "__custom__"}, "customAnswers": {"custom": "  保留无底价兜底  "}})
        payload = result["requests"][0]["payload"]
        self.assertEqual(payload["answers"], {"choice": "没有底价则跳过", "custom": "保留无底价兜底"})
        self.assertEqual(payload["userNote"], "  已确认按此规则  ")
        self.assertIn("已确认按此规则", payload["note"])
        self.assertIn("不要改产品范围", payload["note"])
        self.assertEqual(result["ui"]["discussionNote"], "")
        self.assertEqual(result["ui"]["answers"], {})
        self.assertEqual(result["ui"]["customAnswers"], {})

    def test_discussion_failure_and_incomplete_answers_keep_all_drafts(self):
        for failure in ("network", "answer"):
            with self.subTest(failure=failure):
                task = self.task(stage="discuss")
                if failure == "answer":
                    task["discussion"]["result"]["questions"] = [{"id": "q1", "options": []}]
                result = self.evaluate("verifyBlockers().then(() => ({requests, ui, toasts}))", task, setup='post = async () => { throw new Error("网络失败"); };', ui={"discussionNote": "未发送说明", "customAnswers": {"q1": "保留草稿"}})
                self.assertEqual(result["ui"]["discussionNote"], "未发送说明")
                self.assertEqual(result["ui"]["customAnswers"], {"q1": "保留草稿"})
                self.assertTrue(result["toasts"])
                self.assertEqual(result["requests"], [])

    def test_plan_return_keeps_note_and_answers_for_following_request(self):
        task = self.task(stage="plan")
        task["plan"].update(approved=False, blockingIssues=["缺少数据"])
        task["discussion"]["result"]["questions"] = [{"id": "q1", "options": [{"value": "rule", "label": "明确规则"}]}]
        task["discussion"]["questionPublication"] = "original"
        setup = """
post = async (url, payload) => {
  requests.push({url, payload, noteBeforeResponse: ui.discussionNote});
  if (url.endsWith("/plan/return-discussion")) return {task: {...task, stage: "discuss", discussion: {result: {questions: []}}}};
  return {task: {...task, activeJob: "discussion"}};
};
"""
        result = self.evaluate("verifyBlockers().then(() => ({requests, ui}))", task, setup,
                               ui={"discussionNote": "已补材料", "answers": {"q1": "rule"}, "answerPublication": "original"})
        self.assertEqual(len(result["requests"]), 2)
        self.assertEqual(result["requests"][1]["payload"]["answers"], {"q1": "明确规则"})
        self.assertEqual(result["requests"][1]["payload"]["questionChoices"], {"q1": "rule"})
        self.assertEqual(result["requests"][1]["payload"]["questionPublication"], "original")
        self.assertEqual(result["requests"][1]["payload"]["userNote"], "已补材料")
        self.assertEqual(result["requests"][1]["noteBeforeResponse"], "已补材料")

    def test_task_switch_during_plan_return_stops_followup_and_keeps_original_input(self):
        task = self.task(stage="plan")
        task["plan"].update(approved=False, blockingIssues=["缺少数据"])
        setup = """
post = async (url, payload) => {
  requests.push({url, payload});
  const returned = {...task, stage: "discuss"};
  setTask({...task, id: "other-task"});
  ui.discussionNote = "另一任务草稿";
  saveUi();
  return {task: returned};
};
"""
        result = self.evaluate("verifyBlockers().then(() => ({requests, task, ui}))", task, setup, ui={"discussionNote": "原任务输入"})
        self.assertEqual(len(result["requests"]), 1)
        self.assertEqual(result["task"]["id"], "other-task")
        self.assertEqual(result["ui"]["discussionNote"], "另一任务草稿")
        self.assertEqual(result["ui"]["taskViews"]["blocked-task"]["discussionNote"], "原任务输入")

    def test_plan_return_success_then_discussion_failure_keeps_input(self):
        task = self.task(stage="plan")
        task["plan"].update(approved=False, blockingIssues=["缺少数据"])
        setup = """
post = async (url, payload) => {
  requests.push({url, payload});
  if (url.endsWith("/plan/return-discussion")) return {task: {...task, stage: "discuss"}};
  throw new Error("讨论启动失败");
};
"""
        result = self.evaluate("verifyBlockers().then(() => ({task, ui, toasts}))", task, setup, ui={"discussionNote": "补充规则"})
        self.assertEqual(result["task"]["stage"], "discuss")
        self.assertEqual(result["ui"]["discussionNote"], "补充规则")
        self.assertIn("讨论启动失败", result["toasts"][0])

    def test_long_progress_log_marks_the_last_visible_item_as_running(self):
        html = self.evaluate("renderProgress({status: 'running', logs: Array.from({length: 20}, (_, i) => ({message: `步骤 ${i}`, time: '2026-10-14T00:00:00Z'}))}, '正在核实')")
        self.assertEqual(html.count('class="run-step '), 12)
        self.assertEqual(html.count('class="run-step running"'), 1)
        self.assertNotIn("<strong>步骤 7</strong>", html)
        self.assertRegex(html, r'<div class="run-step running">.*?<strong>步骤 19</strong>.*?<small>进行中</small>')


if __name__ == "__main__":
    unittest.main()
