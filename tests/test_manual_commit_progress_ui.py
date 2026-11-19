"""Run manual confirmation against isolated HTTP promises and a fake clock.

The expected receipt and pending states are specified here; no live task or
service is read, confirmed, or restarted by these tests.
"""
from __future__ import annotations

import json
import re
import subprocess
import unittest

import test_commit_recheck_ui as existing


@unittest.skipUnless(existing.NODE, "Node.js required")
class ManualCommitProgressUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        existing.CommitRecheckUiTests.setUpClass.__func__(cls)

    def task(self):
        return existing.CommitRecheckUiTests.task(self)

    def run_ui(self, expression, setup=""):
        task = existing.CommitRecheckUiTests.manual_task(self)
        return existing.CommitRecheckUiTests.run_ui(self, expression, task, setup=self.CLOCK + setup,
            fields={"commitActionStatus": {"innerHTML": ""}})

    CLOCK = """
health.capabilities.automaticCommitMaintenanceRecheck=true;
let hubView='project',now=100000,timerSequence=0;
const timers=new Map(),readRequests=[],signals=[];
Date.now=()=>now;
window.setTimeout=(fn,ms)=>{const id=++timerSequence;timers.set(id,{fn,at:now+ms});return id;};
window.clearTimeout=id=>timers.delete(id);
window.setInterval=(fn,ms)=>{const id=++timerSequence;timers.set(id,{fn,at:now+ms,interval:ms});return id;};
window.clearInterval=window.clearTimeout;
const advance=ms=>{now+=ms;for(const [id,timer] of [...timers]){
  if(timer.at>now)continue;
  if(timer.interval)timer.at=now+timer.interval;else timers.delete(id);
  timer.fn();
}};
const flush=async()=>{for(let i=0;i<16;i++)await Promise.resolve();};
const receipt=structuredClone(task);
Object.assign(receipt.git,{committed:true,commitId:receipt.git.head,commitSource:'manual',confirmedAt:'2026-11-09T15:34:32'});
receipt.detailState={status:'pending'};
delete receipt.execution.checkResults;
const unconfirmed=structuredClone(task);
unconfirmed.detailState={status:'pending'};
delete unconfirmed.execution.checkResults;
let api=async(url,options)=>{readRequests.push(url);signals.push(options.signal);return {task:receipt};};
let releasePost;
post=(url,payload,options)=>{requests.push({url,payload});signals.push(options.signal);
  return new Promise(resolve=>{releasePost=resolve;});};
"""

    def test_hanging_confirmation_shows_elapsed_then_success_clears_every_timer(self):
        result = self.run_ui("""(async()=>{
  const operation=confirmManualCommit();await flush();
  const initial={busy,html:renderCommit(),count:requests.length};
  advance(7000);await flush();
  const status=data.fields.commitActionStatus.innerHTML;
  releasePost({task:receipt,commitId:receipt.git.head});await operation;
  return {initial,status,busy,timerCount:timers.size,progress:manualCommitProgress,task,ui,requests,readRequests,toasts};
})()""")
        self.assertTrue(result["initial"]["busy"])
        self.assertIn("正在核对当前 HEAD 和提交门禁", result["initial"]["html"])
        self.assertIn("已等待 0 秒", result["initial"]["html"])
        self.assertIn("已等待 7 秒", result["status"])
        self.assertEqual(result["initial"]["count"], 1)
        self.assertEqual(len(result["requests"]), 1)
        self.assertEqual(result["readRequests"], [])
        self.assertFalse(result["busy"])
        self.assertEqual(result["timerCount"], 0)
        self.assertIsNone(result["progress"])
        self.assertTrue(result["task"]["git"]["committed"])
        self.assertEqual(result["task"]["detailState"], {"status": "pending"})
        self.assertNotIn("checkResults", result["task"]["execution"])
        self.assertFalse(result["task"]["verification"]["approved"])
        self.assertFalse(result["ui"]["commitConfirmed"])

    def test_business_rejection_clears_timer_without_query_or_second_post(self):
        result = self.run_ui("confirmManualCommit().then(()=>({busy,timers:timers.size,progress:manualCommitProgress,requests,readRequests,toasts,task}))", """
post=async(url,payload)=>{requests.push({url,payload});throw Object.assign(Error('本轮 Review 未通过'),{httpStatus:400});};
""")
        self.assertFalse(result["busy"])
        self.assertEqual(result["timers"], 0)
        self.assertIsNone(result["progress"])
        self.assertEqual(len(result["requests"]), 1)
        self.assertEqual(result["readRequests"], [])
        self.assertIn("本轮 Review 未通过", result["toasts"][0][0])
        self.assertFalse(result["task"]["git"]["committed"])

    def test_timeout_queries_saved_snapshot_and_never_reposts_confirmation(self):
        result = self.run_ui("""(async()=>{
  const operation=confirmManualCommit();await flush();advance(45000);await operation;
  const after={busy,timers:timers.size,progress:manualCommitProgress,task,requests,readRequests,toasts,updates,aborted:signals[0].aborted};
  releasePost({task:unconfirmed,commitId:receipt.git.head});await flush();
  return {...after,lateTask:task};
})()""")
        self.assertFalse(result["busy"])
        self.assertEqual(result["timers"], 0)
        self.assertIsNone(result["progress"])
        self.assertTrue(result["aborted"])
        self.assertEqual(len(result["requests"]), 1)
        self.assertEqual(result["readRequests"], ["/api/tasks/commit-task/snapshot"])
        self.assertTrue(result["task"]["git"]["committed"])
        self.assertTrue(result["lateTask"]["git"]["committed"])
        self.assertEqual(len(result["updates"]), 1)
        self.assertIn("已核实人工 Commit 已登记", result["toasts"][0][0])
        self.assertFalse(result["task"]["verification"]["approved"])

    def test_network_error_recovers_only_verified_same_head_manual_receipt(self):
        result = self.run_ui("confirmManualCommit().then(()=>({task,requests,readRequests,toasts,timers:timers.size}))", """
post=async(url,payload)=>{requests.push({url,payload});throw new TypeError('Failed to fetch');};
""")
        self.assertEqual(len(result["requests"]), 1)
        self.assertEqual(len(result["readRequests"]), 1)
        self.assertTrue(result["task"]["git"]["committed"])
        self.assertIn("未重复发起确认", result["toasts"][0][0])
        self.assertEqual(result["timers"], 0)

    def test_unregistered_snapshot_stays_pending_and_blocks_new_commit_actions(self):
        result = self.run_ui("""(async()=>{
  const operation=confirmManualCommit();await flush();advance(45000);await operation;
  ui.commitConfirmed=true;
  const html=renderCommit();await confirmManualCommit();
  return {html,task,requests,readRequests,toasts,timers:timers.size,busy};
})()""", "api=async url=>{readRequests.push(url);return {task:unconfirmed};};")
        self.assertFalse(result["task"]["git"]["committed"])
        self.assertFalse(result["task"]["verification"]["approved"])
        self.assertEqual(result["task"]["detailState"], {"status": "pending"})
        self.assertEqual(len(result["requests"]), 1)
        self.assertEqual(len(result["readRequests"]), 1)
        self.assertIn("尚未读取到当前 HEAD", result["toasts"][0][0])
        for button in ("confirmManualCommit", "stageChanges", "commitChanges", "recheckCommitChecks"):
            self.assertRegex(result["html"], rf'id="{button}"[^>]*disabled')
        self.assertIn("最新检查结果尚未就绪", result["html"])
        self.assertFalse(result["busy"])
        self.assertEqual(result["timers"], 0)

    def test_unverified_receipts_cannot_be_applied_as_confirmed(self):
        for change in ("receipt.git.head='other-head';", "receipt.git.digest='other-digest';",
                       "receipt.git.commitId='other-head';", "receipt.git.commitSource='controller';",
                       "delete receipt.git.confirmedAt;", "receipt.id='other-task';"):
            with self.subTest(change=change):
                result = self.run_ui("confirmManualCommit().then(()=>({task,updates,requests,toasts,timers:timers.size}))", change + """
post=async(url,payload)=>{requests.push({url,payload});throw new TypeError('Failed to fetch');};
""")
                self.assertFalse(result["task"]["git"]["committed"])
                self.assertEqual(result["updates"], [])
                self.assertEqual(len(result["requests"]), 1)
                self.assertTrue(result["toasts"][0][1])
                self.assertEqual(result["timers"], 0)

    def test_snapshot_timeout_releases_busy_and_keeps_result_uncertain(self):
        result = self.run_ui("""(async()=>{
  const operation=confirmManualCommit();await flush();advance(45000);await flush();
  const lookup={busy,html:renderCommit()};
  advance(10000);await operation;
  return {lookup,busy,timers:timers.size,progress:manualCommitProgress,task,ui,requests,readRequests,toasts};
})()""", "api=url=>{readRequests.push(url);return new Promise(()=>{});};")
        self.assertTrue(result["lookup"]["busy"])
        self.assertIn("正在只读核实", result["lookup"]["html"])
        self.assertFalse(result["busy"])
        self.assertEqual(result["timers"], 0)
        self.assertIsNone(result["progress"])
        self.assertFalse(result["task"]["git"]["committed"])
        self.assertFalse(result["ui"]["commitConfirmed"])
        self.assertEqual(len(result["requests"]), 1)
        self.assertEqual(len(result["readRequests"]), 1)
        self.assertIn("结果尚不确定", result["toasts"][0][0])

    def test_changed_target_or_version_during_lookup_cannot_overwrite_current_page(self):
        for change in ("task={...task,id:'another-task'};", "currentProjectId='another-project';",
                       "task.git.digest='new-digest';", "task.git.head='new-head';"):
            with self.subTest(change=change):
                result = self.run_ui("""(async()=>{
  const operation=confirmManualCommit();await flush();advance(45000);await flush();
  CHANGE
  ui.commitMessage='另一页面草稿';
  releaseRead({task:receipt});await operation;
  return {task,ui,updates,requests,toasts,busy,timers:timers.size};
})()""".replace("CHANGE", change), "let releaseRead;api=()=>new Promise(resolve=>{releaseRead=resolve;});")
                self.assertEqual(result["updates"], [])
                self.assertFalse(result["task"]["git"]["committed"])
                self.assertEqual(result["ui"]["commitMessage"], "另一页面草稿")
                self.assertEqual(len(result["requests"]), 1)
                self.assertFalse(result["busy"])
                self.assertEqual(result["timers"], 0)
                if "another" in change:
                    self.assertEqual(result["toasts"], [])

    def test_target_switch_while_post_pending_stops_progress_without_snapshot_lookup(self):
        result = self.run_ui("""(async()=>{
  const operation=confirmManualCommit();await flush();task={...task,id:'another-task'};
  advance(1000);await flush();const progress=manualCommitProgress;
  releasePost({task:receipt,commitId:receipt.git.head});await operation;
  return {progress,updates,requests,readRequests,toasts,busy,timers:timers.size};
})()""")
        self.assertIsNone(result["progress"])
        self.assertEqual(result["updates"], [])
        self.assertEqual(result["readRequests"], [])
        self.assertEqual(result["toasts"], [])
        self.assertFalse(result["busy"])
        self.assertEqual(result["timers"], 0)

    def test_manual_post_opts_out_of_token_retry_without_changing_other_posts(self):
        functions = "\n".join(re.search(
            rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", self.source, re.M | re.S
        ).group() for name in ("api", "post"))
        script = """
let calls=[],refreshes=0,token='fixture';
const projectApiPath=path=>path,assertTaskWriteReady=()=>{};
const refreshSessionToken=async()=>{refreshes++;return true;};
const fetch=async(path,options)=>{calls.push({path,method:options.method});return {status:403,ok:false,json:async()=>({error:'token expired'})};};
""" + functions + """
(async()=>{
  let status;
  try{await post('/api/tasks/test/commit/confirm-manual',{digest:'d'},{retryToken:false});}catch(error){status=error.httpStatus;}
  const manual={calls:structuredClone(calls),refreshes,status};calls=[];
  try{await post('/api/tasks/test/other',{});}catch(_){}
  process.stdout.write(JSON.stringify({manual,other:{calls,refreshes}}));
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
        result = subprocess.run([existing.NODE, "-e", script], text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual(len(value["manual"]["calls"]), 1)
        self.assertEqual(value["manual"]["refreshes"], 0)
        self.assertEqual(value["manual"]["status"], 403)
        self.assertEqual(len(value["other"]["calls"]), 2)
        self.assertEqual(value["other"]["refreshes"], 1)


if __name__ == "__main__":
    unittest.main()
