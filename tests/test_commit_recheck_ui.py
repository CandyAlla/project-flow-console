from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Node.js required")
class CommitRecheckUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = (ROOT / "app.js").read_text()
        names = ("escapeHTML", "callout", "textItems", "renderUnifiedCheckResults", "commitPathEntries",
                 "renderCommit", "commitWorkingTreeSelection", "commitIncludesReviewedRepairs", "reviewedCommitSelection", "commitBusinessRecheckState", "commitBusinessRepairState", "renderCommitBusinessRecheck", "captureVisibleFields", "withAction", "recheckCommitChecks",
                 "manualCommitCheckItems", "manualCommitExecutionReady", "manualCommitProgressText",
                 "startManualCommitProgress", "stopManualCommitProgress", "manualCommitRequest",
                 "manualCommitCommunicationFailed", "recoverManualCommitConfirmation", "confirmManualCommit",
                 "commitOperationActive", "renderCommitOperation", "pollCommitOperation", "reconcileCommitOperation")
        cls.functions = "\n".join(re.search(
            rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", cls.source, re.M | re.S
        ).group() for name in names)

    def task(self):
        return {"id": "commit-task", "stage": "commit", "activeJob": None, "jobState": "idle",
                "verification": {"approved": False}, "worktree": {"name": "test", "path": "/tmp/worktree"},
                "git": {"committed": False, "digest": "digest-before", "entries": [],
                        "taskEntries": [{"path": "feature.cs", "code": " M"}], "taskChangeOwnershipKnown": True},
                "execution": {"checkResults": {"schema_version": 1, "task_id": "commit-task", "items": [
                    {"record_id": "block", "check_id": "maintenance", "scope": "当前功能", "check": "当前日志检查",
                     "status": "failed", "source": "reported", "route": "blocking", "reason": "日志缺少任务记录 <证据>",
                     "next_action": "补齐当前任务记录后重新扫描", "evidence": ["missing.log:20"]},
                    {"record_id": "notice", "check_id": "maintenance", "scope": "其他任务", "check": "历史日志检查",
                     "status": "failed", "source": "observed", "route": "notice", "reason": "服务端已确认属于历史维护",
                     "next_action": "单独维护旧记录", "evidence": ["对照 HEAD 后与本任务无关"]},
                    {"record_id": "runtime", "check_id": "runtime", "scope": "运行验收", "check": "包运行效果",
                     "status": "skipped", "source": "reported", "route": "verification", "reason": "仍需手机复验",
                     "next_action": "执行原必测用例", "evidence": []},
                ]}}}

    def run_ui(self, expression, task=None, setup="", fields=None):
        script = """
const data=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
let task=data.task,busy=false,currentProjectId='pawdoku',manualCommitProgress=null;
const health={capabilities:{unifiedCheckResults:true,commitCheckRecheck:true},paths:{docs:'/tmp/docs'}};
const ui={commitMessage:'old message',commitSelectedPaths:['feature.cs'],commitConfirmed:true,verificationNote:'manual draft'};
const requests=[],toasts=[],updates=[],events=[],saved=[],renders=[];
const confirmations=[];
const window={setTimeout,clearTimeout,setInterval,clearInterval,confirm:message=>{confirmations.push(message);return true;}};
const document={querySelector:selector=>data.fields[selector.slice(1)]};
const saveUi=()=>{events.push('save');saved.push(structuredClone(ui));};
const render=()=>renders.push(structuredClone(ui)),eventLogDetails=()=>'';
const showToast=(...args)=>toasts.push(args),setTask=(next,follow)=>{updates.push({id:next.id,follow});task=next;};
let post=async(url,payload)=>{events.push('post');requests.push({url,payload});return {ok:true,task:{...task,git:{...task.git,digest:'digest-after'}}};};
""" + self.functions + "\n" + setup + f"\n(async()=>{{process.stdout.write(JSON.stringify(await ({expression})));}})().catch(e=>{{console.error(e);process.exitCode=1;}});"
        result = subprocess.run([NODE, "-e", script], input=json.dumps({"task": task or self.task(), "fields": fields or {}}), text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_commit_page_shows_specific_failures_and_next_steps_once(self):
        html = self.run_ui("renderCommit()")
        self.assertEqual(html.count('class="section unified-check-results"'), 1)
        self.assertIn("仍需处理（1）", html)
        self.assertIn("日志缺少任务记录 &lt;证据&gt;", html)
        self.assertIn("补齐当前任务记录后重新扫描", html)
        self.assertIn("missing.log:20", html)
        self.assertIn("提示，不阻塞本任务（1）", html)
        self.assertIn("待人工复验（1）", html)
        self.assertEqual(html.count("原始结果：failed"), 2)
        self.assertLess(html.index("检查结果与下一步"), html.index("当前任务实际修改"))
        self.assertRegex(html, r'id="recheckCommitChecks" >重新核实维护检查')
        self.assertIn('on("recheckCommitChecks", "click", recheckCommitChecks)', self.source)

    def test_success_posts_current_digest_preserves_drafts_and_requires_new_confirmation(self):
        result = self.run_ui("recheckCommitChecks().then(()=>({requests,updates,task,ui,events,saved,toasts,busy}))", fields={"commitMessage": {"value": "my new draft"}})
        self.assertEqual(result["requests"], [{"url": "/api/tasks/commit-task/commit/recheck", "payload": {"digest": "digest-before"}}])
        self.assertEqual(result["updates"], [{"id": "commit-task", "follow": False}])
        self.assertEqual(result["task"]["git"]["digest"], "digest-after")
        self.assertEqual(result["ui"]["commitMessage"], "my new draft")
        self.assertEqual(result["ui"]["commitSelectedPaths"], ["feature.cs"])
        self.assertFalse(result["ui"]["commitConfirmed"])
        self.assertFalse(result["task"]["git"]["committed"])
        self.assertFalse(result["task"]["verification"]["approved"])
        self.assertLess(result["events"].index("save"), result["events"].index("post"))
        self.assertEqual(result["saved"][0]["commitMessage"], "my new draft")
        self.assertIn("当前版本的检查已重新核实；运行验收仍待完成。", result["toasts"][0])
        self.assertFalse(result["busy"])

    def test_failed_request_retains_visible_input_selection_confirmation_and_task(self):
        result = self.run_ui("recheckCommitChecks().then(()=>({task,ui,saved,toasts,updates,busy}))",
                             setup="post=async()=>{throw Error('当前版本已变化，请刷新后重试');};",
                             fields={"commitMessage": {"value": "unsent commit message"}, "verificationNote": {"value": "unsent evidence"}})
        self.assertEqual(result["task"], self.task())
        self.assertEqual(result["ui"]["commitMessage"], "unsent commit message")
        self.assertEqual(result["ui"]["verificationNote"], "unsent evidence")
        self.assertEqual(result["ui"]["commitSelectedPaths"], ["feature.cs"])
        self.assertTrue(result["ui"]["commitConfirmed"])
        self.assertEqual(result["saved"][-1], result["ui"])
        self.assertIn("当前版本已变化", result["toasts"][0][0])
        self.assertEqual(result["updates"], [])
        self.assertFalse(result["busy"])

    def test_old_backend_disables_button_explains_update_and_never_posts(self):
        result = self.run_ui("recheckCommitChecks().then(()=>({requests,html:renderCommit(),toasts}))", setup="health.capabilities.commitCheckRecheck=false;")
        self.assertEqual(result["requests"], [])
        self.assertRegex(result["html"], r'id="recheckCommitChecks" disabled')
        self.assertIn("服务需空闲后更新并重启", result["html"])
        self.assertIn("服务需空闲后更新并重启", result["toasts"][0][0])

    def test_busy_running_queued_archived_and_committed_states_cannot_submit(self):
        for setup in ("busy=true;", "task.activeJob='execution';", "task.jobState='queued';", "task.archivedAt='today';", "task.git.committed=true;"):
            with self.subTest(setup=setup):
                result = self.run_ui("recheckCommitChecks().then(()=>({requests,html:renderCommit()}))", setup=setup)
                self.assertEqual(result["requests"], [])
                if "committed" in setup:
                    self.assertNotIn('id="recheckCommitChecks"', result["html"])
                else:
                    self.assertRegex(result["html"], r'id="recheckCommitChecks" disabled')

    def test_late_response_cannot_replace_another_task_or_project(self):
        for switch in ("task={...task,id:'another-task'};", "currentProjectId='another-project';"):
            with self.subTest(switch=switch):
                result = self.run_ui("recheckCommitChecks().then(()=>({task,ui,updates,toasts}))", setup="post=async()=>{const original=task;"+switch+"ui.commitMessage='other draft';return {task:{...original,git:{...original.git,digest:'new'}}};};")
                self.assertEqual(result["updates"], [])
                self.assertEqual(result["toasts"], [])
                self.assertEqual(result["ui"]["commitMessage"], "other draft")

    def manual_task(self, kind="maintenance_log_scan"):
        task = self.task()
        task["acceptanceMode"] = "device_after_commit"
        task["git"]["head"] = "1855686b-current-head"
        task["execution"].update(status="complete", flowMode="standard", review={"verdict": "pass"},
            result={"verification": [{"check_id": "maintenance", "status": "failed", "result": "原始失败保留"}],
                    "manual_cases": [{"title": "当前包运行验收", "required": True}]})
        task["execution"]["checkResults"]["items"][0]["spec"] = {
            "type": kind, "args": {"scope": "task"} if kind == "maintenance_log_scan" else {"strict": True}}
        task["execution"]["checkResults"]["can_continue"] = False
        return task

    MANUAL_SUCCESS = """
post=async(url,payload)=>{
  requests.push({url,payload}); events.push(url);
  const next=structuredClone(task);
  if(url.endsWith('/commit/recheck')){
    for(const item of next.execution.checkResults.items){
      if(item.route==='blocking'){item.route='notice';item.source='observed';item.reason='已核实为其他任务的维护记录';}
    }
    next.execution.checkResults.can_continue=true;
    return {task:next};
  }
  next.git.committed=true;
  return {task:next,commitId:next.git.head};
};
"""

    def test_manual_confirmation_rechecks_known_maintenance_then_confirms_same_version(self):
        for kind in ("maintenance_log_scan", "skill_health"):
            with self.subTest(kind=kind):
                original = self.manual_task(kind)
                result = self.run_ui("confirmManualCommit().then(()=>({requests,task,ui,events,toasts,confirmations}))", original,
                    setup=self.MANUAL_SUCCESS, fields={"verificationNote": {"value": "尚待手机验证"}, "commitMessage": {"value": "my draft"}})
                self.assertEqual(result["requests"], [
                    {"url": "/api/tasks/commit-task/commit/recheck", "payload": {"digest": "digest-before"}},
                    {"url": "/api/tasks/commit-task/commit/confirm-manual", "payload": {"digest": "digest-before"}},
                ])
                self.assertEqual(len(result["confirmations"]), 1)
                self.assertEqual(result["task"]["execution"]["result"], original["execution"]["result"])
                self.assertEqual(result["task"]["execution"]["checkResults"]["items"][0]["status"], "failed")
                self.assertFalse(result["task"]["verification"]["approved"])
                self.assertEqual(result["ui"]["verificationNote"], "尚待手机验证")
                self.assertEqual(result["ui"]["commitMessage"], "my draft")
                self.assertEqual(result["ui"]["commitSelectedPaths"], ["feature.cs"])
                self.assertFalse(result["ui"]["commitConfirmed"])

    def test_manual_fast_review_skipped_can_recheck_without_claiming_review_passed(self):
        task = self.manual_task()
        task["execution"].update(flowMode="fast", review={"verdict": "skipped"})
        result = self.run_ui("confirmManualCommit().then(()=>({requests,task}))", task, setup=self.MANUAL_SUCCESS)
        self.assertEqual(len(result["requests"]), 2)
        self.assertEqual(result["task"]["execution"]["review"]["verdict"], "skipped")

    def test_manual_recheck_remaining_failure_shows_specific_result_without_confirmation(self):
        result = self.run_ui("confirmManualCommit().then(()=>({requests,task,ui,toasts,html:renderCommit()}))", self.manual_task(), setup="""
post=async(url,payload)=>{
  requests.push({url,payload});
  const next=structuredClone(task);
  next.execution.checkResults.items[0].reason='当前任务日志缺少必要字段';
  next.execution.checkResults.items[0].next_action='补齐该任务日志后重跑';
  return {task:next};
};
""")
        self.assertEqual(len(result["requests"]), 1)
        self.assertIn("当前任务日志缺少必要字段", result["html"])
        self.assertIn("补齐该任务日志后重跑", result["html"])
        self.assertIn("原始结果：failed", result["html"])
        self.assertFalse(result["task"]["git"]["committed"])
        self.assertFalse(result["ui"]["commitConfirmed"])
        self.assertIn("尚未确认人工提交", result["toasts"][0][0])

    def test_new_service_and_unrecognized_or_business_failures_do_not_trigger_bridge(self):
        cases = (
            "health.capabilities.automaticCommitMaintenanceRecheck=true;",
            "health.capabilities.commitCheckRecheck=false;",
            "delete task.execution.checkResults.items[0].spec;",
            "task.execution.checkResults.items[0].spec={type:'business_validator'};",
            "task.execution.checkResults.items.push({...task.execution.checkResults.items[0],record_id:'real-defect',spec:null});",
            "task.execution.status='needs_attention';",
            "task.execution.review.verdict='needs_fix';",
            "task.execution.review.verdict='skipped';",
        )
        for setup in cases:
            with self.subTest(setup=setup):
                result = self.run_ui("confirmManualCommit().then(()=>({requests,task,toasts}))", self.manual_task(), setup=setup+"""
post=async(url,payload)=>{requests.push({url,payload});throw Error('服务端仍执行实际提交门禁');};
""")
                self.assertEqual(result["requests"], [{"url": "/api/tasks/commit-task/commit/confirm-manual", "payload": {"digest": "digest-before"}}])
                self.assertFalse(result["task"]["git"]["committed"])

    def test_manual_recheck_rejects_missing_projection_false_can_continue_and_new_work(self):
        for change in (
            "delete next.execution.checkResults;",
            "next.execution.checkResults.can_continue=false;",
            "next.execution.checkResults.items[0].route='unknown';",
            "next.execution.checkResults.items[0].route='blocking';",
            "next.execution.checkResults.items[0].route='passed';",
            "delete next.execution.checkResults.items[0].record_id;",
            "next.execution.review.verdict='needs_fix';",
            "next.execution.status='needs_attention';",
            "next.activeJob='execution';",
            "next.stage='execute';",
        ):
            with self.subTest(change=change):
                setup = self.MANUAL_SUCCESS.replace("return {task:next};", change+"return {task:next};")
                result = self.run_ui("confirmManualCommit().then(()=>({requests,task,ui}))", self.manual_task(), setup=setup)
                self.assertEqual(len(result["requests"]), 1)
                self.assertFalse(result["task"]["git"]["committed"])
                self.assertFalse(result["ui"]["commitConfirmed"])

    def test_manual_recheck_request_failure_retains_drafts_and_never_confirms(self):
        original = self.manual_task()
        result = self.run_ui("confirmManualCommit().then(()=>({requests,task,ui,toasts}))", original, setup="""
post=async(url,payload)=>{requests.push({url,payload});throw Error('日志复核未完成');};
""", fields={"verificationNote": {"value": "未提交的复测记录"}})
        self.assertEqual(len(result["requests"]), 1)
        self.assertEqual(result["task"], original)
        self.assertEqual(result["ui"]["verificationNote"], "未提交的复测记录")
        self.assertEqual(result["ui"]["commitSelectedPaths"], ["feature.cs"])
        self.assertIn("日志复核未完成", result["toasts"][0][0])

    def test_manual_recheck_task_project_or_git_change_never_confirms_stale_target(self):
        for change in (
            "task={...task,id:'another-task'};ui.verificationNote='另一任务的草稿';",
            "currentProjectId='another-project';ui.verificationNote='另一项目的草稿';",
            "task.git.digest='digest-new';",
            "task.git.head='new-head';",
        ):
            with self.subTest(change=change):
                setup = self.MANUAL_SUCCESS.replace("return {task:next};", change+"return {task:next};")
                result = self.run_ui("confirmManualCommit().then(()=>({requests,task,ui,updates}))", self.manual_task(), setup=setup)
                self.assertEqual(len(result["requests"]), 1)
                self.assertEqual(result["updates"], [])
                self.assertFalse(result["task"]["git"]["committed"])
                if "另一" in change:
                    self.assertIn("另一", result["ui"]["verificationNote"])

    def test_manual_recheck_response_different_head_or_digest_requires_new_confirmation(self):
        for change in ("next.git.digest='digest-new';", "next.git.head='new-head';"):
            with self.subTest(change=change):
                setup = self.MANUAL_SUCCESS.replace("return {task:next};", change+"return {task:next};")
                result = self.run_ui("confirmManualCommit().then(()=>({requests,task,ui,toasts}))", self.manual_task(), setup=setup)
                self.assertEqual(len(result["requests"]), 1)
                self.assertFalse(result["ui"]["commitConfirmed"])
                self.assertFalse(result["task"]["git"]["committed"])
                self.assertIn("Git 状态已变化", result["toasts"][0][0])

    def test_manual_recheck_wrong_task_response_is_not_applied(self):
        setup = self.MANUAL_SUCCESS.replace("return {task:next};", "next.id='wrong-task';return {task:next};")
        result = self.run_ui("confirmManualCommit().then(()=>({requests,updates,task,toasts}))", self.manual_task(), setup=setup)
        self.assertEqual(len(result["requests"]), 1)
        self.assertEqual(result["updates"], [])
        self.assertEqual(result["task"]["id"], "commit-task")
        self.assertIn("服务返回的任务与当前任务不一致", result["toasts"][0][0])

    def test_manual_final_response_does_not_replace_switched_task(self):
        setup = self.MANUAL_SUCCESS.replace("next.git.committed=true;", "next.git.committed=true;task={...task,id:'another-task'};ui.verificationNote='另一任务草稿';")
        result = self.run_ui("confirmManualCommit().then(()=>({requests,updates,task,ui,toasts}))", self.manual_task(), setup=setup)
        self.assertEqual(len(result["requests"]), 2)
        self.assertEqual(result["updates"], [{"id": "commit-task", "follow": False}])
        self.assertEqual(result["task"]["id"], "another-task")
        self.assertEqual(result["ui"]["verificationNote"], "另一任务草稿")
        self.assertEqual(result["toasts"], [])


if __name__ == "__main__":
    unittest.main()
