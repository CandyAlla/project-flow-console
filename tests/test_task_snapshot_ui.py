"""Exercise saved-content navigation and delayed live checks with controlled I/O."""

from pathlib import Path
import re
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Node.js required")
class TaskSnapshotUiTests(unittest.TestCase):
    def run_case(self, body):
        source = (ROOT / "app.js").read_text()
        names = (
            "switchTask", "cancelTaskNavigation", "taskOpenPath", "cancelTaskDetailRefresh",
            "isTaskDetailCurrent", "taskDetailNotice", "updateTaskDetailNotice",
            "scheduleTaskDetailRefresh", "refreshTaskDetails", "applyTaskDetailResult",
            "assertTaskWriteReady", "withAction", "post", "cancelActiveJob", "manageTask",
            "effectiveManualCases", "renderPendingTaskContent", "escapeHTML", "multilineHTML", "textItems",
            "deviceAcceptanceDraft", "deviceDiscoveryState", "bootProject", "commitOperationActive", "pollCommitOperation", "schedulePoll",
        )
        implementation = "\n".join(re.search(
            rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", source, re.M | re.S
        ).group().replace("function schedulePoll(", "function schedulePollActual(") for name in names)
        script = r"""
const assert=require('node:assert/strict');
let currentProjectId='project',projectSelectionVersion=0,taskSelectionVersion=0;
let taskNavigation=null,taskDetailRefresh=null,taskDetailTimer=null,pollTimer=null,busy=false;
let selectedFile=null,selectedPlanFile=null,hubView='project',deviceDiscovery=null;
let hubMode=false,workspaceRefreshPending=false,knowledgeLoading=false,knowledgeCandidates=[],knowledgeLoaded=false;
const token='token';
let health={capabilities:{taskDetailSnapshot:true}};
let task={id:'old',stage:'verify',execution:{result:{manual_cases:[]}},detailState:{status:'ready'}};
let ui={module:'flow',viewStage:'verify',checks:[],verificationCaseKeys:[],verificationNote:'saved draft',deviceAcceptanceDraft:{}};
let editorFocused=false,typedNote=null,renderCount=0,pollCount=0,captureCount=0;
const requests=[],toasts=[],timers=new Map(),handlers=new Map();let sequence=0;
const notice={innerHTML:''},stageTitleEl={},stageDescriptionEl={},stepsEl={};
let beforeCases=[],afterCases=[];
const stageContentEl={inert:false,setAttribute(){},removeAttribute(){},
 querySelectorAll(selector){
  if(selector.startsWith('[id^='))return task.detailState.status==='pending'?beforeCases:afterCases;
  return [];
 }};
const document={getElementById(id){
 if(id==='taskDetailNotice')return notice;
 if(id.startsWith('manual-case-'))return afterCases.find(x=>x.id===id)||null;
 return null;
}};
const window={scrollX:0,scrollY:500,innerHeight:800,
 setTimeout(fn,delay){const id=++sequence;timers.set(id,{fn,delay});return id;},
 clearTimeout(id){timers.delete(id);},scrollTo(x,y){this.scrollX=x;this.scrollY=y;},
 scrollBy(x,y){this.scrollX+=x;this.scrollY+=y;}};
const advance=async(delay)=>{
 const ready=[...timers].filter(([id,t])=>t.delay<=delay);
 for(const [id,t] of ready){timers.delete(id);t.fn();}
 for(let i=0;i<20;i++)await Promise.resolve();
};
const on=(id,event,handler)=>handlers.set(id,handler);
let taskSummaries=[];
let refreshProjectBranches=async()=>{},refreshProjectWorktrees=async()=>{},refreshTaskSummaries=async()=>{};
const refreshKnowledgeCenter=async()=>{},renderShell=()=>{},setServiceState=()=>{};
const projectApiPath=path=>path,applyHealth=value=>{health=value;},activateTaskView=id=>{ui.taskId=id;};
const fetch=async()=>({ok:true,json:async()=>({project:{id:'project'},capabilities:{taskDetailSnapshot:true}})});
const renderTaskConsole=()=>{},saveUi=()=>{};
const captureVisibleFields=()=>{captureCount++;if(typedNote!==null)ui.verificationNote=typedNote;};
const stageEditorFocused=()=>editorFocused;
const render=()=>{renderCount++;updateTaskDetailNotice();scheduleTaskDetailRefresh();};
let schedulePoll=()=>{pollCount++;};
const setTask=(next,followStage)=>{task=next;if(followStage){ui.module='flow';ui.viewStage=task.stage;}render();schedulePoll();};
const showToast=(...args)=>toasts.push(args);
const renderAcceptanceLogs=()=>'',eventLogDetails=()=>'';
const deviceRequiredPlatforms=()=>['android','ios'];
const makeTask=(id,status='pending',stage='verify')=>({id,stage,updatedAt:'same-second',
 detailState:{status},execution:{result:{summary:'saved execution',manual_cases:[]}}});
let respond=async path=>({task:makeTask(path.split('/')[3])});
let api=async(path,options={})=>{requests.push({path,method:options.method||'GET',signal:options.signal});return respond(path,options);};
""" + implementation + "\n(async()=>{\n" + body + r"""
console.log('ok');
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
        result = subprocess.run([NODE, "-e", script], text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "ok")

    def test_saved_content_is_rendered_before_any_expensive_request(self):
        self.run_case(r"""
let complete;
respond=async path=>path.endsWith('/snapshot')?{task:makeTask('next')}:new Promise(resolve=>{complete=resolve;});
await switchTask('next');
assert.equal(task.id,'next');assert.equal(renderCount,1);assert.equal(busy,false);
assert.deepEqual(requests.map(x=>x.path),['/api/tasks/next/snapshot']);
assert.match(notice.innerHTML,/内容已加载/);
await advance(100);assert.equal(requests.length,1);
await advance(180);assert.equal(requests.length,2);
complete({task:makeTask('next','ready')});await advance(0);
assert.equal(task.detailState.status,'ready');assert.equal(renderCount,2);
""")

    def test_legacy_service_uses_one_full_request(self):
        self.run_case(r"""
health.capabilities={};respond=async()=>({task:makeTask('next','ready')});
await switchTask('next');await advance(180);
assert.deepEqual(requests.map(x=>x.path),['/api/tasks/next']);
assert.equal(renderCount,1);assert.equal(taskDetailRefresh,null);
""")

    def test_fast_reselection_cancels_the_unstarted_check(self):
        self.run_case(r"""
respond=async path=>({task:makeTask(path.split('/')[3],path.endsWith('/snapshot')?'pending':'ready')});
await switchTask('first');await switchTask('second');await advance(180);
assert.equal(task.id,'second');
assert.deepEqual(requests.map(x=>x.path),['/api/tasks/first/snapshot','/api/tasks/second/snapshot','/api/tasks/second']);
""")

    def test_ready_result_waits_for_input_and_preserves_draft_scroll_and_case_identity(self):
        self.run_case(r"""
const one={title:'one',steps:['tap'],expected:'one'},two={title:'two',steps:['tap'],expected:'two'};
let complete;
const snapshot=makeTask('next');snapshot.execution.result.manual_cases=[one,two];
respond=async path=>path.endsWith('/snapshot')?{task:snapshot}:new Promise(resolve=>{complete=resolve;});
await switchTask('next');ui.checks=[true,false];ui.verificationCaseKeys=[JSON.stringify(one),JSON.stringify(two)];
beforeCases=[
 {id:'manual-case-0',getBoundingClientRect:()=>({top:-400,bottom:110})},
 {id:'manual-case-1',getBoundingClientRect:()=>({top:120,bottom:400})}
];
afterCases=[{id:'manual-case-0',getBoundingClientRect:()=>({top:320,bottom:600})}];
editorFocused=true;typedNote='typed while checking';await advance(180);
const fresh=makeTask('next','ready');fresh.execution.result.manual_cases=[two,one];
complete({task:fresh});await advance(0);
assert.equal(task.detailState.status,'pending');assert.equal(renderCount,1);
assert.equal(window.scrollY,500);assert.match(notice.innerHTML,/结束当前输入/);
assert.throws(()=>assertTaskWriteReady('/api/tasks/next/verification',{method:'POST'}),/未就绪/);
editorFocused=false;assert.equal(applyTaskDetailResult(),true);
assert.equal(task.detailState.status,'ready');assert.equal(ui.verificationNote,'typed while checking');
assert.deepEqual(ui.checks,[false,true]);assert.equal(window.scrollY,700);
""")

    def test_background_failure_keeps_content_and_exposes_retry(self):
        self.run_case(r"""
let fail=true;
respond=async path=>{if(path.endsWith('/snapshot'))return {task:makeTask('next')};if(fail)throw Error('offline');return {task:makeTask('next','ready')};};
await switchTask('next');await advance(180);
assert.equal(task.id,'next');assert.equal(task.detailState.status,'pending');
assert.match(notice.innerHTML,/offline/);assert.match(notice.innerHTML,/重试检查/);
fail=false;handlers.get('retryTaskDetails')();await advance(180);
assert.equal(task.detailState.status,'ready');assert.equal(ui.verificationNote,'saved draft');
""")

    def test_old_background_result_cannot_overwrite_new_selection(self):
        self.run_case(r"""
let firstResult,firstSignal;
respond=async(path,options)=>{
 if(path==='/api/tasks/first'){firstSignal=options.signal;return new Promise(resolve=>{firstResult=resolve;});}
 return {task:makeTask(path.split('/')[3],path.endsWith('/snapshot')?'pending':'ready')};
};
await switchTask('first');await advance(180);await switchTask('second');
assert.equal(firstSignal.aborted,true);
firstResult({task:makeTask('first','ready')});await advance(0);
assert.equal(task.id,'second');assert.equal(task.detailState.status,'pending');
await advance(180);assert.equal(task.id,'second');assert.equal(task.detailState.status,'ready');
""")

    def test_cancel_remains_available_and_invalidates_old_checks(self):
        self.run_case(r"""
let oldResult,oldSignal;
respond=async(path,options)=>{
 if(path.endsWith('/snapshot'))return {task:{...makeTask('next'),activeJob:'execution'}};
 if(path.endsWith('/cancel'))return {task:makeTask('next','ready','execute')};
 oldSignal=options.signal;return new Promise(resolve=>{oldResult=resolve;});
};
await switchTask('next');await advance(180);
let writes=0;await withAction(async()=>{writes++;});assert.equal(writes,0);
await cancelActiveJob('执行');assert.equal(oldSignal.aborted,true);
assert.equal(task.stage,'execute');assert.equal(task.detailState.status,'ready');
oldResult({task:makeTask('next','ready','verify')});await advance(0);
assert.equal(task.stage,'execute');assert.equal(busy,false);
assert.equal(requests.filter(x=>x.method==='POST').length,1);
""")

    def test_archive_pending_selection_cancels_only_its_check_and_ignores_late_results(self):
        self.run_case(r"""
let finish;
respond=async(path,options)=>{
 if(options.method==='POST')return {task:{id:'next',archivedAt:'now'}};
 if(path.endsWith('/snapshot'))return {task:makeTask('next')};
 return new Promise(resolve=>{finish=resolve;});
};
taskSummaries=[{id:'next',stage:'verify',verificationApproved:false}];
await switchTask('next');await advance(180);
const signal=requests[1].signal;
await manageTask('next','archive');
assert.deepEqual(requests.filter(x=>x.method==='POST').map(x=>x.path),['/api/tasks/next/archive']);
assert.equal(signal.aborted,true);assert.equal(task,null);
finish({task:makeTask('next','ready')});await advance(180);
assert.equal(task,null);assert.equal(busy,false);
""")

    def test_archive_other_idle_task_preserves_background_check_and_rejects_double_click(self):
        self.run_case(r"""
let finish,archived;
respond=async(path,options)=>{
 if(options.method==='POST')return new Promise(resolve=>{archived=resolve;});
 if(path.endsWith('/snapshot'))return {task:makeTask('current')};
 return new Promise(resolve=>{finish=resolve;});
};
taskSummaries=[{id:'current',activeJob:'execution'},{id:'other'}];
await switchTask('current');await advance(180);
const signal=requests[1].signal;
const saving=manageTask('other','archive');
await manageTask('other','archive');
assert.deepEqual(requests.filter(x=>x.method==='POST').map(x=>x.path),['/api/tasks/other/archive']);
assert.equal(signal.aborted,false);
finish({task:makeTask('current','ready')});await advance(0);
archived({task:{id:'other',archivedAt:'now'}});await saving;await advance(0);
assert.equal(task.id,'current');assert.equal(task.detailState.status,'ready');
assert.equal(requests.length,3);assert.equal(ui.verificationNote,'saved draft');
""")

    def test_archive_exception_excludes_running_targets_and_other_writes(self):
        self.run_case(r"""
task=makeTask('next');
taskSummaries=[{id:'next'},{id:'running',activeJob:'execution'}];
await manageTask('running','archive');assert.match(toasts.at(-1)[0],/正在执行/);
await manageTask('next','restore');await manageTask('next','reopen');
for(const action of ['delete','restore','verification','commit','archive/extra']){
 await assert.rejects(()=>post('/api/tasks/next/'+action),/未就绪/);
}
assert.equal(requests.length,0);
assert.doesNotThrow(()=>assertTaskWriteReady('/api/projects/project/tasks/next/archive',{method:'POST'}));
assert.throws(()=>assertTaskWriteReady('/api/tasks/next/archive',{method:'DELETE'}),/未就绪/);
""")

    def test_archive_rejection_keeps_selection_and_resumes_checks(self):
        self.run_case(r"""
task=makeTask('next');taskSummaries=[{id:'next'}];render();
respond=async(path,options)=>{
 if(options.method==='POST')throw Error('任务正在执行');
 return {task:makeTask('next','ready')};
};
await manageTask('next','archive');assert.match(toasts.at(-1)[0],/正在执行/);
await advance(180);
assert.equal(task.id,'next');assert.equal(task.detailState.status,'ready');
assert.equal(requests.filter(x=>x.method==='POST').length,1);
""")

    def test_archived_task_stays_removed_when_an_older_poll_finishes_last(self):
        self.run_case(r"""
taskSummaries=[{id:'old'}];schedulePoll=schedulePollActual;
let finish;
refreshTaskSummaries=async({notify,isCurrent})=>{
 if(notify)await new Promise(resolve=>{finish=resolve;});
 if(isCurrent())taskSummaries=[{id:'old',archivedAt:notify?'':'now'}];
};
respond=async()=>({task:{id:'old',archivedAt:'now'}});
schedulePoll();await advance(3200);
await manageTask('old','archive');
finish();await advance(0);
assert.equal(taskSummaries[0].archivedAt,'now');assert.equal(task,null);
assert.deepEqual(toasts,[['任务已归档。']]);
""")

    def test_archive_response_cannot_clear_a_new_project_selection(self):
        self.run_case(r"""
taskSummaries=[{id:'old'}];
let finish;
respond=async()=>new Promise(resolve=>{finish=resolve;});
const saving=manageTask('old','archive');
cancelTaskNavigation();projectSelectionVersion++;currentProjectId='other';
task=makeTask('new','ready');taskSummaries=[{id:'new'}];
finish({task:{id:'old',archivedAt:'now'}});await saving;
assert.equal(task.id,'new');assert.deepEqual(taskSummaries,[{id:'new'}]);assert.equal(toasts.length,0);
""")

    def test_archive_success_is_retained_when_list_refresh_fails(self):
        self.run_case(r"""
taskSummaries=[{id:'old'}];
respond=async()=>({task:{id:'old',archivedAt:'now'}});
refreshTaskSummaries=async()=>{throw Error('offline');};
await manageTask('old','archive');
assert.equal(task,null);assert.equal(taskSummaries[0].archivedAt,'now');
assert.equal(requests.length,1);assert.match(toasts.at(-1)[0],/已归档.*刷新失败/);
""")

    def test_background_update_follows_current_stage_but_preserves_history_view(self):
        for view in ("execute", "plan"):
            self.run_case(r"""
respond=async path=>({task:makeTask('next',path.endsWith('/snapshot')?'pending':'ready',path.endsWith('/snapshot')?'execute':'verify')});
await switchTask('next');ui.viewStage=VIEW;await advance(180);
assert.equal(task.stage,'verify');assert.equal(ui.viewStage,EXPECTED);
""".replace("VIEW", repr(view)).replace("EXPECTED", repr("verify" if view == "execute" else "plan")))

    def test_home_actions_are_not_locked_by_an_unselected_pending_task(self):
        self.run_case(r"""
await switchTask('next');cancelTaskNavigation();hubView='home';
let globalActions=0;await withAction(async()=>{globalActions++;});
assert.equal(globalActions,1);
assert.throws(()=>assertTaskWriteReady('/api/tasks/next/commit',{method:'POST'}),/未就绪/);
""")

    def test_pending_content_has_history_labels_and_the_correct_draft_field(self):
        self.run_case(r"""
task=makeTask('next');task.execution.result.verification=[{check:'old check',result:'old pass',status:'passed'}];
task.verification={approved:true};task.bugfix={status:'verify'};
let html=renderPendingTaskContent('bugfix');
assert.match(html,/历史自动检查记录/);assert.match(html,/原记录 passed/);
assert.match(html,/id="verificationNote"/);assert.doesNotMatch(html,/当前验收状态|检查通过|✓/);
task.bugfix.status='commit';html=renderPendingTaskContent('bugfix');assert.match(html,/id="commitMessage"/);
task.acceptanceMode='device_after_commit';html=renderPendingTaskContent('verify');assert.doesNotMatch(html,/textarea/);
""")

    def test_pending_device_snapshot_never_normalizes_missing_digest(self):
        self.run_case(r"""
task=makeTask('next');task.acceptanceMode='device_after_commit';
ui.deviceAcceptanceDraft={boundCaseDigest:'real-digest',caseScope:'subset',caseIndexes:[2],installedBuildConfirmed:true};
deviceDiscovery={context:'real-context',prepared:{appId:'game'}};
const before=JSON.stringify(ui.deviceAcceptanceDraft),prepared=deviceDiscovery;
assert.equal(deviceAcceptanceDraft(),ui.deviceAcceptanceDraft);
assert.equal(JSON.stringify(ui.deviceAcceptanceDraft),before);
assert.equal(deviceDiscoveryState(),prepared);
""")

    def test_deep_link_snapshot_does_not_wait_for_project_metadata(self):
        self.run_case(r"""
let releaseMetadata;
refreshProjectBranches=()=>new Promise(resolve=>{releaseMetadata=resolve;});
respond=async path=>({task:makeTask('next',path.endsWith('/snapshot')?'pending':'ready')});
const loaded=await bootProject('next','project');
assert.equal(loaded,true);assert.equal(task.id,'next');assert.equal(task.detailState.status,'pending');
assert.deepEqual(requests.map(x=>x.path),['/api/tasks/next/snapshot']);
assert.equal(renderCount,0);assert.equal(taskDetailRefresh,null);
render();assert.equal(renderCount,1);await advance(180);
assert.equal(task.detailState.status,'ready');
releaseMetadata();await advance(0);
""")

    def test_same_second_stage_change_cancels_old_background_result(self):
        self.run_case(r"""
let oldResult,oldSignal,snapshots=0;
respond=async(path,options)=>{
 if(path.endsWith('/snapshot'))return {task:makeTask('next','pending',snapshots++?'verify':'execute')};
 oldSignal=options.signal;return new Promise(resolve=>{oldResult=resolve;});
};
await switchTask('next');await advance(180);
taskSummaries=[{id:'next',updatedAt:'same-second',stage:'verify',jobState:'idle'}];
schedulePollActual();await advance(3200);
assert.equal(oldSignal.aborted,true);assert.equal(task.stage,'verify');
oldResult({task:makeTask('next','ready','execute')});await advance(0);
assert.equal(task.stage,'verify');assert.equal(task.detailState.status,'pending');
assert.equal(requests.filter(x=>x.path.endsWith('/snapshot')).length,2);
""")

    def test_unchanged_poll_never_duplicates_a_running_detail_check(self):
        self.run_case(r"""
respond=async path=>path.endsWith('/snapshot')?{task:makeTask('next')}:new Promise(()=>{});
await switchTask('next');await advance(180);
taskSummaries=[{id:'next',updatedAt:'same-second',stage:'verify',jobState:'idle'}];
schedulePollActual();await advance(3200);
assert.deepEqual(requests.map(x=>x.path),['/api/tasks/next/snapshot','/api/tasks/next']);
assert.equal(task.detailState.status,'pending');
await assert.rejects(()=>post('/api/tasks/next/commit',{}),/未就绪/);
assert.equal(requests.length,2);
""")


if __name__ == "__main__":
    unittest.main()
