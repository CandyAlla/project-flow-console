from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


APP_PATH = Path(__file__).resolve().parents[1] / "app.js"
NODE_BIN = shutil.which("node")


@unittest.skipUnless(NODE_BIN, "Node.js is required for frontend regression checks")
class KnowledgeUsageUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = APP_PATH.read_text(encoding="utf-8")
        names = (
            "escapeHTML", "formatDateTime", "formatTime", "callout",
            "knowledgeUsageStatusLabel", "knowledgeUsageStageLabel", "knowledgeUsageRunLabel", "renderKnowledgeUsageItem", "renderKnowledgeUsage",
            "renderKnowledgeUsageTasks", "openKnowledgeTask", "openKnowledgeUsageTask",
            "openKnowledgeUsageManual", "confirmKnowledgeUsage", "attachKnowledgeUsageHandlers",
            "knowledgeProjectTarget", "isKnowledgeTargetCurrent", "postKnowledgeToProject",
        )
        functions = []
        for name in names:
            match = re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", cls.source, re.MULTILINE | re.DOTALL)
            if match is None:
                raise AssertionError(f"Missing function {name}")
            functions.append(match.group())
        cls.functions = "\n".join(functions)

    def item(self, **updates):
        return {
            "usageId": "usage-a", "memoryId": "memory-a", "title": "保存原关卡配置", "content": "恢复进度前先核对原始配置。",
            "scope": "project", "versionHash": "sha256:original", "decision": "action", "required": True,
            "action": "读取原配置快照", "reason": "本任务修改恢复逻辑", "status": "declared",
            "providedRounds": [{"stage": "execution", "roundId": "round-2", "mode": "fast", "status": "provided", "providedAt": "2026-10-23T10:00:00+08:00"}],
            "evidence": [{"kind": "file", "reference": "src/save.py:42", "detail": "快照读取", "status": "located"}],
            "reviewer": {"kind": "none", "label": "", "at": "", "verdict": ""}, "history": [],
            "checks": [], "manualCases": [], "evidenceDigest": "evidence-original", "canConfirm": False,
            **updates,
        }

    def task(self, **view_updates):
        return {"id": "task-a", "stage": "execute", "knowledgeUsageView": {
            "availability": "recorded", "summary": {"provided": 1, "adopted": 1, "implemented": 0, "verified": 0, "pending": 1},
            "items": [self.item()], **view_updates,
        }}

    def evaluate(self, expression, task=None, setup=""):
        script = """
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
let task = input.task;
let ui = {knowledgeUsageOpen: false, knowledgeUsageNotes: {}, module: 'flow', viewStage: 'execute', verificationNote: 'preserve draft'};
let currentProjectId = 'project-a', hubMode = false, busy = false;
let health = {project: {id: 'project-a', name: '项目 A'}};
const hubProjects = [{id:'project-a', name:'项目 A'}, {id:'project-b',name:'项目 B'}];
const requests = [], navigation = [], toasts = [], scrolls = [], saved = [];
let response = {ok: true};
let withAction = async action => action();
const post = async (path, payload) => {requests.push({path,payload}); return response;};
const apiForProject = async (projectId, path, options) => {requests.push({projectId,path,payload:JSON.parse(options.body)}); return response;};
const setTask = (value, followStage) => { task = value; navigation.push({kind:'set',followStage}); };
const saveUi = () => saved.push(JSON.parse(JSON.stringify(ui)));
const captureVisibleFields = () => navigation.push({kind:'capture',draft:ui.verificationNote});
const render = () => {};
const showToast = (...args) => toasts.push(args);
const switchTask = async id => { captureVisibleFields(); navigation.push({kind:'task',id}); task = {id}; };
const switchProject = async (id, taskId) => {captureVisibleFields(); navigation.push({kind:'project',id,taskId}); currentProjectId = id; task = {id:taskId};};
const panel = {querySelectorAll:()=>[],scrollIntoView:()=>scrolls.push('panel')};
const document = {querySelector:()=>panel,getElementById:id=>({scrollIntoView:()=>scrolls.push(id),focus:()=>{}})};
""" + self.functions + "\n" + setup + f"\n(async () => {{process.stdout.write(JSON.stringify(await ({expression})));}})().catch(error => {{console.error(error);process.exitCode=1;}});"
        result = subprocess.run([NODE_BIN, "-e", script], input=json.dumps({"task": self.task() if task is None else task}), text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_missing_history_disabled_empty_and_outage_remain_distinct(self):
        legacy = self.evaluate("renderKnowledgeUsage()", {"id": "old-task"})
        self.assertIn("未记录使用明细", legacy)
        self.assertIn("不能据此判断它没有使用过", legacy)
        for status, expected in (("disabled", "共享经验未启用"), ("empty", "本轮未检索到经验"), ("unavailable", "经验服务不可用")):
            with self.subTest(status=status):
                html = self.evaluate("renderKnowledgeUsage()", self.task(availability=status, items=[]))
                self.assertIn(expected, html)
                if status == "empty":
                    self.assertIn("仅本地保存的经验不会参与自动检索", html)
                    self.assertNotIn("未找到适用", html)
        self.assertNotIn('id="knowledgeUsagePanel" open', legacy)

    def test_reference_entry_is_distinct_from_extracting_or_publishing_experience(self):
        html = self.evaluate("renderKnowledgeUsage()")
        self.assertIn("本任务参考的经验", html)
        self.assertIn("本次新产出的经验请看“提炼本次经验”", html)
        self.assertIn("提供给模型和声明采用均不代表已落实", html)
        for mutation in ("data-knowledge-review=", "data-knowledge-publish", "data-knowledge-unpublish", 'id="generateKnowledge"'):
            self.assertNotIn(mutation, html)

    def test_agent_declaration_fast_mode_and_presence_of_files_never_imply_verified(self):
        for status in ("pending", "declared", "implemented", "pending_verification", "needs_fix", "stale"):
            with self.subTest(status=status):
                html = self.evaluate("renderKnowledgeUsageItem(task.knowledgeUsageView.items[0])", self.task(items=[self.item(status=status)]))
                self.assertNotIn('class="callout ok"', html)
                self.assertIn("快速模式", html)
                self.assertIn("尚未独立核对", html)
                self.assertNotIn("独立 Review 通过", html)
        verified = self.evaluate("renderKnowledgeUsageItem(task.knowledgeUsageView.items[0])", self.task(items=[self.item(status="verified")]))
        self.assertIn('class="callout ok"', verified)

    def test_reference_and_not_applicable_are_dispositions_not_action_success(self):
        for decision, label in (("reference", "背景参考"), ("not_applicable", "不适用")):
            html = self.evaluate("renderKnowledgeUsageItem(task.knowledgeUsageView.items[0])", self.task(items=[self.item(decision=decision, status=decision, required=False, evidence=[])]))
            self.assertIn(label, html)
            self.assertNotIn("data-knowledge-usage-confirm", html)
            self.assertNotIn('class="callout ok"', html)

    def test_untrusted_content_metadata_rounds_history_and_notes_are_escaped(self):
        unsafe = '<img src=x onerror="alert(1)">'
        item = self.item(title=unsafe, content=unsafe, reason=unsafe, action=unsafe, versionHash=unsafe, canConfirm=True,
                         evidence=[{"kind": "file", "reference": unsafe, "detail": unsafe, "status": "pending"}],
                         history=[{"at": "2026-10-23", "event": unsafe, "detail": unsafe, "runId": unsafe}],
                         providedRounds=[{"stage": unsafe, "roundId": unsafe, "mode": unsafe, "status": unsafe}])
        html = self.evaluate("renderKnowledgeUsage()", self.task(items=[item]), 'ui.knowledgeUsageNotes["usage-a"]="</textarea><script>bad</script>";')
        self.assertNotIn("<img", html)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;img", html)
        self.assertIn("&lt;/textarea&gt;", html)

    def test_summary_uses_backend_counts_not_agent_assertions(self):
        html = self.evaluate("renderKnowledgeUsage()", self.task(summary={"provided": 4, "adopted": 2, "implemented": 0, "verified": 0, "pending": 2}, items=[self.item(status="declared", action="已经全部完成")]))
        self.assertIn("已提供 4", html)
        self.assertIn("核对完成 0", html)
        self.assertNotIn("核对完成 1", html)
        self.assertIn("声明采用 2", html)

    def test_summary_distinguishes_pending_validation_and_exposes_contract_warnings(self):
        value = self.task(summary={"provided": 3, "adopted": 2, "implemented": 1, "verified": 0, "pending": 2, "pendingReview": 1, "pendingVerification": 1},
                          warnings=[{"detail": "遗漏本轮条目 <usage-2>", "runId": "run-original", "at": "2026-10-23"}])
        html = self.evaluate("renderKnowledgeUsage()", value)
        self.assertIn("已落实 1", html)
        self.assertIn("待核对 1 · 待验证 1", html)
        self.assertIn("记录提示 1", html)
        self.assertIn("遗漏本轮条目 &lt;usage-2&gt;", html)
        self.assertIn("run-original", html)

    def test_failed_check_and_pending_manual_case_keep_real_outcome_visible(self):
        item = self.item(status="needs_fix", checks=[{"checkId": "c1", "check": "恢复检查", "status": "failed", "result": "配置不一致"}],
                         manualCases=[{"caseId": "m1", "index": 2, "title": "真机重启恢复", "status": "pending", "approved": False}])
        html = self.evaluate("renderKnowledgeUsage()", self.task(items=[item]))
        self.assertIn("检查失败", html)
        self.assertIn("配置不一致", html)
        self.assertIn('data-knowledge-usage-manual="2"', html)
        self.assertIn("不会替代操作验证", html)

    def test_confirmation_requires_backend_capability_and_digest(self):
        for item in (self.item(canConfirm=False), self.item(canConfirm=True, evidenceDigest="")):
            requests = self.evaluate('confirmKnowledgeUsage("usage-a").then(()=>requests)', self.task(items=[item]))
            self.assertEqual(requests, [])

    def test_confirmation_submits_only_snapshot_digest_and_note(self):
        result = self.evaluate('confirmKnowledgeUsage("usage-a").then(()=>({requests,navigation,toasts,ui}))', self.task(items=[self.item(canConfirm=True)]), 'ui.knowledgeUsageNotes["usage-a"]="已核对 src/save.py:42";response={ok:true,task:{id:"task-a",knowledgeUsageView:{items:[]}}};')
        self.assertEqual(result["requests"], [{"path": "/api/tasks/task-a/knowledge-usage/usage-a/confirm", "payload": {"evidenceDigest": "evidence-original", "note": "已核对 src/save.py:42"}}])
        self.assertIn({"kind": "set", "followStage": False}, result["navigation"])
        self.assertEqual(result["ui"]["verificationNote"], "preserve draft")
        self.assertIn("关联验收用例", result["toasts"][0][0])

    def test_confirmation_does_not_replace_new_project_or_task_after_switch(self):
        setup = '''hubMode=true;ui.knowledgeUsageNotes["usage-a"]="original note";
withAction=async action=>{currentProjectId="project-b";task={id:"task-b"};ui.knowledgeUsageNotes={"usage-a":"new draft"};await action();};
response={ok:true,task:{id:"task-a"}};'''
        result = self.evaluate('confirmKnowledgeUsage("usage-a").then(()=>({requests,task,ui}))', self.task(items=[self.item(canConfirm=True)]), setup)
        self.assertEqual(result["requests"][0]["projectId"], "project-a")
        self.assertEqual(result["requests"][0]["payload"]["note"], "original note")
        self.assertEqual(result["task"]["id"], "task-b")
        self.assertEqual(result["ui"]["knowledgeUsageNotes"]["usage-a"], "new draft")

    def test_reverse_links_distinguish_provided_adopted_verified_and_escape_fields(self):
        candidate = {"usageTasks": [{"taskId": 'a" onclick="bad', "title": "<script>bad</script>", "projectId": "project-b", "usageId": "u1", "status": "declared", "provided": True, "adopted": False, "verified": False}]}
        html = self.evaluate(f"renderKnowledgeUsageTasks({json.dumps(candidate)})")
        self.assertIn("关联这条经验的任务", html)
        self.assertIn("已提供：是 · 声明采用：否 · 核对完成：否", html)
        self.assertNotIn("<script>", html)
        self.assertNotIn(' onclick="bad', html)
        self.assertIn('data-knowledge-usage-project="project-b"', html)

    def test_reverse_navigation_reuses_task_switch_and_preserves_draft(self):
        local = self.evaluate('openKnowledgeUsageTask("task-b","project-a","usage-b").then(()=>({navigation,ui,scrolls}))')
        self.assertIn({"kind": "task", "id": "task-b"}, local["navigation"])
        self.assertIn({"kind": "capture", "draft": "preserve draft"}, local["navigation"])
        self.assertTrue(local["ui"]["knowledgeUsageOpen"])
        remote = self.evaluate('openKnowledgeUsageTask("task-b","project-b","usage-b").then(()=>({navigation,ui,currentProjectId}))', setup="hubMode=true;")
        self.assertIn({"kind": "project", "id": "project-b", "taskId": "task-b"}, remote["navigation"])
        self.assertEqual(remote["currentProjectId"], "project-b")
        standalone = self.evaluate('openKnowledgeUsageTask("task-b","project-a").then(()=>({navigation,toasts,ui}))', setup='currentProjectId="";')
        self.assertIn({"kind": "task", "id": "task-b"}, standalone["navigation"])
        self.assertEqual(standalone["toasts"], [])

    def test_verified_label_distinguishes_static_automated_and_manual_evidence(self):
        for level, label in (("static", "静态核对通过"), ("automated", "自动检查通过"), ("manual", "人工用例通过"), ("mixed", "自动与人工检查通过")):
            with self.subTest(level=level):
                html = self.evaluate("renderKnowledgeUsageItem(task.knowledgeUsageView.items[0])", self.task(items=[self.item(status="verified", verificationLevel=level)]))
                self.assertIn(label, html)
                self.assertNotIn("<strong>验证通过</strong>", html)

    def test_source_unavailability_and_deprecation_are_visible_with_history(self):
        for status, label in (("unknown", "尚未确认共享来源"), ("unavailable", "无法核对共享来源"), ("deprecated", "共享来源已废弃")):
            html = self.evaluate("renderKnowledgeUsage()", self.task(items=[self.item(sourceStatus=status)]))
            self.assertIn(label, html)
            self.assertIn("src/save.py:42", html)
        html = self.evaluate("renderKnowledgeUsage()", self.task(availability="unavailable"))
        summary = re.search(r"<summary>(.*?)</summary>", html, re.DOTALL).group(1)
        self.assertIn("经验服务不可用", summary)

    def test_manual_case_navigation_preserves_existing_verification_and_bugfix_flow(self):
        value = self.task()
        value.update({"stage": "bugfix", "bugfix": {"status": "verify"}, "verification": {"approved": False}})
        result = self.evaluate('(()=>{openKnowledgeUsageManual(2);return {task,ui,scrolls};})()', value)
        self.assertEqual(result["ui"]["viewStage"], "bugfix")
        self.assertFalse(result["task"]["verification"]["approved"])
        self.assertIn("manual-case-2", result["scrolls"])

    def test_panel_is_outside_stage_renderer_and_preferences_are_task_scoped(self):
        background = re.search(r"const background = `([^\n]+)`;", self.source).group(1)
        self.assertIn("renderAgentMemory()", background)
        self.assertIn("renderKnowledgeUsage()", background)
        self.assertIn("renderTaskTokenUsage()", background)
        self.assertIn('${stageView}${renderCodexAppPanel()}${background}', self.source)
        self.assertIn('${background}${completedNotice}${stageView}', self.source)
        self.assertIn('${referenceLast ? "" : progress}${background}</details>', self.source)
        keys = re.search(r"const taskViewKeys = \[(.*?)\];", self.source, re.DOTALL).group(1)
        self.assertIn('"knowledgeUsageOpen"', keys)
        self.assertIn('"knowledgeUsageNotes"', keys)


if __name__ == "__main__":
    unittest.main()
