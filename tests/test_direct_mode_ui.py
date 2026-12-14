import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest

import test_source_read_ui as discussion_helpers


@unittest.skipUnless(shutil.which("node"), "Node.js is required")
class DirectModeUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = (Path(__file__).resolve().parents[1] / "app.js").read_text()
        cls.functions = "\n".join(
            re.search(rf"^  (?:async )?function {name}\(.*?^  \}}", source, re.M | re.S).group()
            for name in ("escapeHTML", "renderInput", "startDiscussion", "renderManualContinuation", "changeManualContinuation")
        )

    def evaluate(self, expression, setup=""):
        script = """
let task = {id:'task',stage:'discuss',intake:{mode:'new'},source:{type:'paste'}};
let busy=false,currentProjectId='project',projectSelectionVersion=1;
const ui={intakeMode:'new',workflowMode:'direct',sourceType:'paste',sourceUrl:'',sourceText:'Adjust timer',title:'Timer',baseBranch:'main',autoDraftAtIntake:true,planReviewLocal:'2026-12-10T12:00',existingWorktreePath:''};
const health={ok:true,features:{directExecutionMode:true,manualContinuation:true,deliveryHandoffs:true}};
const selectedFile=null,selectedPlanFile=null,projectWorktrees=[];
const worktreeLoadError='';
const callout=text=>text,renderSourceInputOptions=()=>'',renderBaseBranchField=()=>'<select id="baseBranch"></select>';
const captureVisibleFields=()=>{},setTask=next=>{task=next;},withAction=fn=>fn();
const posts=[],toasts=[];
const showToast=(...args)=>toasts.push(args);
const post=async(url,payload)=>{posts.push({url,payload});return {task};};
const document={querySelector:()=>null};
let offer;
let api=async()=>({offer});
""" + self.functions + "\n" + setup + "\n(async()=>{process.stdout.write(JSON.stringify(await (" + expression + ")));})().catch(e=>{console.error(e);process.exitCode=1;});"
        result = subprocess.run([shutil.which("node"), "-e", script], text=True, capture_output=True, timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_direct_selection_explains_authorization_and_keeps_sources(self):
        html = self.evaluate("renderInput()")
        self.assertRegex(html, r'data-workflow-mode="direct" checked')
        self.assertNotRegex(html, r'data-workflow-mode="standard" checked')
        self.assertIn("创建并开启直接执行", html)
        self.assertIn("ask-first", html)
        self.assertIn("有问题等待回答", html)
        self.assertIn("提交仍需单独授权", html)
        for source in ("link", "file", "paste"):
            self.assertIn(f'data-source-type="{source}"', html)
        self.assertNotIn('id="autoDraftAtIntake"', html)
        self.assertNotIn('id="planReviewLocal"', html)

    def test_old_service_normalizes_saved_direct_mode_and_blocks_stale_submission(self):
        result = self.evaluate("({html:renderInput(),mode:ui.workflowMode})", "health.features.directExecutionMode=false;")
        self.assertEqual(result["mode"], "standard")
        self.assertNotIn('data-workflow-mode="direct"', result["html"])
        result = self.evaluate("(async()=>{await startDiscussion();return {posts,toasts};})()", "health.features.directExecutionMode=false;")
        self.assertEqual(result["posts"], [])
        self.assertIn("重启", result["toasts"][0][0])

    def test_submission_does_not_inherit_standard_draft_or_review_settings(self):
        result = self.evaluate("(async()=>{await startDiscussion();return posts;})()")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["payload"]["workflowMode"], "direct")
        self.assertNotIn("autoDraft", result[0]["payload"])
        self.assertNotIn("planReviewAt", result[0]["payload"])
        self.assertEqual(result[0]["payload"]["sourceText"], "Adjust timer")

    def test_pending_direct_grant_can_only_be_revoked(self):
        setup = """
task.manualContinuation={direct:{id:'grant',status:'armed'}};
offer={id:'grant',status:'armed',enabled:true,revision:'revision',canArm:false};
"""
        html = self.evaluate("renderManualContinuation()", setup)
        self.assertIn('data-kind="direct" data-enabled="false"', html)
        self.assertIn("取消自动开始执行", html)
        self.assertNotIn("核对并授权", html)
        posts = self.evaluate("(async()=>{await changeManualContinuation({currentTarget:{dataset:{kind:'direct',enabled:'false'}}});return posts;})()", setup)
        self.assertEqual(posts[0]["payload"]["kind"], "direct")
        self.assertIs(posts[0]["payload"]["enabled"], False)
        self.assertEqual(posts[0]["payload"]["revision"], "revision")

    def test_paused_direct_grant_shows_error_without_rearming(self):
        html = self.evaluate("renderManualContinuation()", "task.manualContinuation={direct:{status:'attention',error:'基准 <已变化>'}};")
        self.assertIn("基准 &lt;已变化&gt;", html)
        self.assertNotIn('id="manualContinuationGrant"', html)

    def test_handoff_can_revoke_execution_before_it_starts(self):
        html = self.evaluate("renderManualContinuation()", """
task.stage='worktree';
task.manualContinuation={direct:{status:'handed_off'},execute:{origin:'direct',status:'preparing'}};
""")
        self.assertIn('data-kind="execute" data-enabled="false"', html)
        self.assertIn("澄清已完成", html)


@unittest.skipUnless(discussion_helpers.NODE_BIN, "Node.js is required")
class DirectModeDiscussionUiTests(unittest.TestCase):
    evaluate = discussion_helpers.SourceReadUiTests.evaluate

    @classmethod
    def setUpClass(cls):
        discussion_helpers.SourceReadUiTests.setUpClass()
        cls.functions = discussion_helpers.SourceReadUiTests.functions

    def test_pending_automatic_handoff_keeps_answer_path_and_disables_competing_actions(self):
        task = {"id": "task", "stage": "discuss", "source": {"type": "paste"},
                "discussion": {"status": "ready", "result": {"ready_for_plan": True, "questions": []}},
                "manualContinuation": {"direct": {"status": "armed"}}}
        html = self.evaluate("renderDiscussionContent()", task)
        self.assertIn("已开启直接执行", html)
        for button in ("directExecute", "generatePlan"):
            self.assertRegex(html, rf'<button[^>]*id="{button}"[^>]*disabled')
        self.assertNotRegex(html, r'<button[^>]*id="sendDiscussionNote"[^>]*disabled')
        task["manualContinuation"]["direct"]["status"] = "revoked"
        html = self.evaluate("renderDiscussionContent()", task)
        self.assertNotRegex(html, r'<button[^>]*id="(?:directExecute|generatePlan)"[^>]*disabled')
