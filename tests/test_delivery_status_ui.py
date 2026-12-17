"""Run the production UI functions against isolated, synthetic task transitions."""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Node.js required")
class DeliveryStatusUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = (ROOT / "app.js").read_text()
        names = (
            "escapeHTML", "formatDateTime", "queueStateFor", "summaryFromTask",
            "taskStateLabel", "hubTaskStateLabel", "deliveryStatusHTML", "deliveryInboxHTML",
            "renderOutcomeSummary", "renderDeliveryHandoffs", "statusText", "taskProgressView",
            "taskNotificationKey", "taskNotificationSnapshot", "taskNotificationMessage",
            "handoffReviewScope", "renderHandoffReview", "inspectHandoffReview", "submitHandoffReview",
            "renderDecisionImpact", "refreshDeliveryStatus", "refreshDeliveryIfChanged", "startDeviceAcceptance",
        )
        cls.functions = "\n".join(re.search(
            rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", source, re.M | re.S
        ).group() for name in names)
        cls.delivery = (ROOT / "delivery.js").read_text().split("  async function start()")[0]

    def run_js(self, test, *, delivery=False):
        script = r"""
const assert = require("node:assert/strict");
let taskSelectionVersion=1, projectSelectionVersion=1, currentProjectId="project", busy=false;
const health={ok:true,capabilities:{deviceAcceptance:true,handoffReview:true},project:{id:currentProjectId}};
const ui={module:"flow"},stages=[],canPauseAutomaticRecovery=()=>false;
const before="1".repeat(40), head="2".repeat(40), digest="a".repeat(64);
const status={progress:"提交已合入 · 待出包",category:"mine",next:"先复核原提交",owner:"开发",
  action:"preflight",queueState:"attention",observed:true,hold:true,
  preflight:{ready:false,blockers:["补审缺失","需核对 <HEAD>"]},risks:["补审缺失","历史中断"]};
let task={id:"example",title:"示例",stage:"verify",acceptanceMode:"device_after_commit",
  worktree:{branch:"feature/a"},git:{committed:true,commitId:head,head},
  plan:{approved:true},execution:{result:{manual_cases:[{}]},status:"interrupted",automaticRecovery:{enabled:false,status:"paused"}},
  deviceAcceptance:{status:"waiting_build"},nextActionView:{owner:"旧字段",reason:"陈旧动作"},
  verification:{approved:false},deliveryStatus:status};
const candidate={base:before,head,digest,retainedPlan:"draft<1>.md",branch:"feature/a",paths:["<new.cs>"],unconfirmedPaths:["<new.cs>"],
  commits:[{sha:head,paths:["<new.cs>"]}],registered:true,canRegister:false,reviewRunId:""};
let handoffReviewPreview=null,checked=true,hubInbox,handoffView;
let workspaceRefreshPending=false,focused=false;
const lastDeliveryReads=new WeakMap(),stageEditorFocused=()=>focused;
const hubDataLoading=false,inboxCategory="mine",handoffFields={};
const location={search:""};
const element={innerHTML:"",textContent:""},document={querySelector:()=>element,
  getElementById:id=>id==="confirmHandoffRange"?{checked}:element};
const toasts=[],requests=[],updates=[];
let api=async path=>{requests.push(path);return {candidate}};
let post=async (path,payload,options)=>{requests.push({path,payload,options});return {task}};
const showToast=(...args)=>toasts.push(args),setTask=value=>updates.push(value),
  withAction=async fn=>{busy=true;try{await fn()}finally{busy=false}},captureVisibleFields=()=>{};
const event={currentTarget:{dataset:{digest}}},window={confirm:()=>true};
""" + (self.delivery + "\n" + test + "\n})();" if delivery else
       self.functions + "\n(async()=>{\n" + test + "\n})().catch(e=>{console.error(e);process.exitCode=1;});")
        result = subprocess.run([NODE], input=script, text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_old_service_and_business_decision_confirmation(self):
        self.run_js(r"""
delete health.capabilities.handoffReview;
delete task.deliveryStatus;
assert.equal(handoffReviewScope(),"");
assert.equal(renderHandoffReview(),"");
assert.doesNotMatch(renderOutcomeSummary(task),/refreshDeliveryStatus/);
task.directorDecisionImpact={status:"interrupted",id:"job",deliveryHold:true,error:"新规则 <确认>"};
task.directorDecisionPending={};
assert.match(renderDecisionImpact(),/确认以当前提交重新澄清/);
assert.match(renderDecisionImpact(),/&lt;确认&gt;/);
delete task.directorDecisionImpact.deliveryHold;
assert.match(renderDecisionImpact(),/重新核对业务决定/);
assert.equal(requests.length,0);
""")

    def test_main_views_consume_one_progress_and_next_step(self):
        self.run_js(r"""
const original=JSON.stringify(task);
const summary=summaryFromTask(task);
assert.equal(queueStateFor(summary),"attention");
assert.equal(taskStateLabel(summary),status.progress);
assert.equal(hubTaskStateLabel(summary),status.progress);
assert.equal(statusText(),status.progress);
assert.equal(taskProgressView().action,status.progress);
hubInbox={groups:[{...summary,category:"mine",members:[summary],projectId:"project"}]};
handoffView={rows:[{...summary,platforms:["android"],schedule:{},commit:head,build:true}]};
renderDeliveryHandoffs();
assert.match(element.innerHTML,/验收前需先核对/);
for (const html of [renderOutcomeSummary(task),deliveryInboxHTML(),element.innerHTML]) {
  assert.ok(html.includes(status.progress));
  assert.ok(html.includes(status.next));
  assert.match(html,/补审缺失/);
  assert.doesNotMatch(html,/<HEAD>|陈旧动作/);
}
assert.equal(JSON.stringify(task),original);
assert.equal(requests.length,0);
""")

    def test_preflight_stops_device_start_and_build_reminder_but_keeps_resolution(self):
        self.run_js(r"""
const summary={...summaryFromTask(task),handoffSchedule:{buildWindowAt:"2020-01-01"}};
assert.equal(taskNotificationSnapshot(summary).buildDue,"");
assert.match(renderHandoffReview(),/只读核对任务分支/);
await startDeviceAcceptance();
assert.equal(requests.length,0);
assert.match(toasts[0][0],/补审缺失/);
summary.deliveryStatus={category:"external",hold:false,preflight:{ready:true,blockers:[]}};
assert.equal(taskNotificationSnapshot(summary).buildDue,"2020-01-01");
""")

    def test_notifications_use_current_action_over_historical_error_or_retry(self):
        self.run_js(r"""
const summary=summaryFromTask(task);
const previous={state:"running",stage:task.stage};
const held=taskNotificationSnapshot({...summary,state:"error",committed:false,stage:"execute",
  automaticRecoveryStatus:"retry_exhausted"});
assert.equal(taskNotificationMessage(previous,held).error,false);
assert.equal(taskNotificationMessage(previous,held).title,status.progress);
const external=taskNotificationSnapshot({...summary,state:"error",
  deliveryStatus:{...status,category:"external",hold:false,action:"device",preflight:{ready:true}}});
assert.equal(taskNotificationMessage(previous,external).error,false);
assert.equal(taskNotificationMessage(external,external),null);
const failure=taskNotificationSnapshot({...summary,state:"attention",
  deliveryStatus:{...status,category:"exception",action:"repair_device",progress:"验收失败"}});
assert.equal(taskNotificationMessage(external,failure).error,true);
assert.equal(taskNotificationMessage(external,failure).title,"验收失败");
""")

    def test_preview_then_explicit_review_and_independent_registration(self):
        self.run_js(r"""
await inspectHandoffReview();
assert.deepEqual(requests,["/api/tasks/example/handoff-review"]);
assert.match(renderHandoffReview(),/1 个混合或未确认路径/);
assert.match(renderHandoffReview(),/draft&lt;1&gt;.md/);
assert.doesNotMatch(renderHandoffReview(),/<new\.cs>/);
checked=false;
await submitHandoffReview(event);
checked=true;
window.confirm=()=>false;
await submitHandoffReview(event);
assert.equal(requests.length,1);
window.confirm=()=>true;
await submitHandoffReview(event);
assert.deepEqual(requests[1].payload,{action:"review",head,digest});
assert.equal(requests[1].options.retryToken,false);
await submitHandoffReview(event);
assert.equal(requests.length,2);
candidate.canRegister=true;candidate.reviewRunId="run";
await inspectHandoffReview();
assert.match(renderHandoffReview(),/更新受审提交关联/);
await submitHandoffReview(event);
assert.deepEqual(requests[3].payload,{action:"register",head,digest,reviewRunId:"run"});
assert.equal(updates.length,2);
""")

    def test_manual_review_registers_without_accepting_or_using_a_device(self):
        self.run_js(r"""
Object.assign(task,{stage:"execute",acceptanceMode:"manual_before_commit",deviceAcceptance:undefined,
  git:{committed:false},deliveryStatus:{...status,action:"reconcile"}});
candidate.registered=false;
for (const stage of ["execute","verify"]) {
  task.stage=stage;
  assert.match(renderHandoffReview(),/人工验收仍需单独完成/);
}
task.stage="execute";
await inspectHandoffReview();
await submitHandoffReview(event);
assert.equal(requests[1].payload.action,"review");
candidate.canRegister=true;candidate.reviewRunId="manual-review";
await inspectHandoffReview();
assert.match(renderHandoffReview(),/登记已补审的提交/);
const prompts=[];
window.confirm=s=>{prompts.push(s);return true};
ui.checks=[true];ui.verificationNote="保留备注";
post=async(path,payload)=>{requests.push({path,payload});return {task:{...task,
  stage:"verify",verification:{approved:false},git:{committed:true,commitId:head,commitSource:"manual"}}}};
await submitHandoffReview(event);
assert.match(prompts[0],/人工验收仍需单独完成/);
assert.doesNotMatch(prompts[0],/真机/);
assert.equal(requests.length,4);
assert.equal(requests[3].payload.action,"register");
assert.ok(requests.every(r=>(r.path||r)==="/api/tasks/example/handoff-review"));
assert.equal(updates[1].stage,"verify");
assert.equal(updates[1].verification.approved,false);
assert.equal(updates[1].acceptanceMode,"manual_before_commit");
assert.deepEqual(ui.checks,[]);
assert.equal(ui.verificationNote,"保留备注");
""")

    def test_handoff_scope_rejects_changed_mode_and_manual_approval(self):
        self.run_js(r"""
await inspectHandoffReview();
task.git.commitSource="manual";
delete task.acceptanceMode;
assert.ok(handoffReviewScope());
await submitHandoffReview(event);
assert.equal(requests.length,1);
task.git.commitSource="auto";
assert.equal(handoffReviewScope(),"");
task.git.commitSource="manual";
task.verification.approved=true;
assert.equal(handoffReviewScope(),"");
task.verification.approved=false;
task.acceptanceMode="device_after_commit";
task.git.committed=false;
assert.equal(handoffReviewScope(),"");
""")

    def test_unregistered_commit_and_existing_failures(self):
        self.run_js(r"""
task={...task,stage:"execute",deviceAcceptance:{status:"waiting_commit"},git:{committed:false},deliveryStatus:{...status,action:"reconcile"},
      execution:{...task.execution,commitBusinessRecheck:{mode:"handoff",status:"needs_attention",error:"<未通过>"}}};
candidate.registered=false;
await inspectHandoffReview();
assert.match(renderHandoffReview(),/&lt;未通过&gt;/);
assert.match(renderHandoffReview(),/发起业务检查与独立补审/);
assert.doesNotMatch(renderHandoffReview(),/登记已补审的提交/);
post=async()=>{throw new Error("依据已变化")};
await submitHandoffReview(event);
assert.match(renderHandoffReview(),/依据已变化/);
assert.equal(updates.length,0);
assert.equal(handoffReviewPreview.candidate,undefined);
""")

    def test_stale_or_invalid_preview_never_grants_a_write(self):
        self.run_js(r"""
await inspectHandoffReview();
taskSelectionVersion++;
await submitHandoffReview(event);
assert.equal(requests.length,1);
api=async()=>{projectSelectionVersion++;return {candidate}};
await inspectHandoffReview();
assert.equal(handoffReviewPreview,null);
api=async()=>({candidate:{...candidate,canRegister:true}});
await inspectHandoffReview();
assert.match(renderHandoffReview(),/回执不完整/);
await submitHandoffReview(event);
assert.equal(requests.length,1);
for (const extra of [{archivedAt:"now"},{manualCompletion:{at:"now"}},{verification:{approved:true}},
     {activeJob:"execution"},{deviceAcceptance:{runs:[{}]}},{detailState:{status:"pending"}}]){
  const previous=task;
  task={...task,...extra};
  assert.equal(handoffReviewScope(),"");
  task=previous;
}
""")

    def test_detail_read_does_not_replace_a_later_selection(self):
        self.run_js(r"""
api=async path=>{assert.equal(path,"/api/tasks/example");taskSelectionVersion++;return {task}};
await refreshDeliveryStatus();
assert.equal(updates.length,0);
api=async()=>({task});
await refreshDeliveryStatus();
assert.deepEqual(updates,[task]);
assert.deepEqual(requests,[]);
""")

    def test_background_refresh_once_for_missing_projection_or_external_ref_change(self):
        self.run_js(r"""
const summary=summaryFromTask(task);
const refresh=()=>refreshDeliveryIfChanged(summary,()=>true);
api=async path=>{requests.push(path);return {task:{...task,deliveryStatus:status}}};
await refresh();
assert.equal(requests.length,0);
task={...task,deliveryStatus:undefined};
focused=true;
await refresh();
assert.equal(requests.length,0);
focused=false;
await refresh();
assert.equal(task.deliveryStatus,status);
assert.equal(requests.length,1);
assert.equal(workspaceRefreshPending,true);
summary.deliveryStatus={...status,taskHead:head};
await refresh();
await refresh();
assert.equal(requests.length,2);
summary.deliveryStatus={...status,taskHead:before};
api=async path=>{requests.push(path);throw new Error("核对未完成")};
await refresh();
await refresh();
assert.equal(requests.length,3);
assert.deepEqual(toasts,[["核对未完成",true]]);
api=async()=>({task:{...task,deliveryStatus:summary.deliveryStatus}});
await refreshDeliveryStatus();
assert.equal(updates.length,1);
""")

    def test_delayed_observation_keeps_editor_and_switched_task_untouched(self):
        self.run_js(r"""
const original=task, summary={...task,deliveryStatus:{...status,checkoutHead:head}};
const refresh=()=>refreshDeliveryIfChanged(summary,()=>true);
api=async()=>{focused=true;return {task:{...task,deliveryStatus:summary.deliveryStatus}}};
await refresh();
assert.equal(task,original);
focused=false;
api=async()=>{task={id:"other"};return {task:original}};
await refresh();
assert.equal(task.id,"other");
assert.equal(workspaceRefreshPending,false);
""")

    def test_delivery_page_uses_task_risks_even_with_an_older_queue_bucket(self):
        self.run_js(r"""
const row={id:"example",queueState:"attention",deliveryStatus:status,
  acceptanceMode:"device_after_commit",candidate:{issues:[],included:true},
  release:{platforms:[{device:{},platform:"ios"}]}};
assert.equal(next(row),status.next);
assert.match(statusDetail(row,true),/验收前有阻塞/);
assert.match(statusDetail(row),/需核对 &lt;HEAD&gt;/);
assert.match(packList([row]),/验收前有阻塞/);
assert.doesNotMatch(packList([row]),/出包负责人待补回执/);
""", delivery=True)
