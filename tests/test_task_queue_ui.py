"""Exercise queue filters and project counts through the production renderers."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Node.js required")
class TaskQueueUiTests(unittest.TestCase):
    def run_js(self, body):
        source = (ROOT / "app.js").read_text()
        names = ("queueStateFor", "summaryFromTask", "taskStateLabel", "hubTaskStateLabel",
                 "renderTaskConsole", "renderHubWorkspace", "decisionInboxHTML", "escapeHTML", "formatDateTime")
        functions = "\n".join(re.search(
            rf"^  function {name}\([^\n]*\) \{{.*?^  \}}", source, re.M | re.S
        ).group() for name in names)
        script = r"""
const assert = require('node:assert/strict');
const element = () => ({innerHTML:'',classList:{toggle(){}},setAttribute(){}});
const filters = ['all','running','attention','pendingTesting','done'].map(id => ({...element(),dataset:{taskFilter:id}}));
const inbox=element();
const document = {querySelectorAll:()=>filters,querySelector:key=>key==='#decisionInbox'?inbox:null};
const taskFiltersEl=element(),taskQueueTitleEl=element(),knowledgeCenterButtonEl=element(),
 archiveViewButtonEl=element(),createTaskButtonEl=element(),taskCountEl=element(),
 schedulerNoteEl=element(),taskListEl=element(),hubDashboardEl=element();
let task=null,taskNavigation=null,taskSummaries=[],hubProjects=[];
let ui={taskFilter:'all',showArchived:false},health={features:{knowledge:true}};
let hubMode=true,hubView='home',hubSection='projects',hubTasks=[],hubErrors=[],hubKnowledge=[];
let hubDataLoading=false,busy=false,currentProjectId='pawdoku',scheduler={},hubScheduler={};
const stages=[],renderTaskNotificationButton=()=>{},taskManagementReady=()=>true,
 attachKnowledgeHandlers=()=>{},jobLabel=()=> '执行';
const ready = id => ({id,title:id,stage:'verify',acceptanceMode:'device_after_commit',
 git:{committed:true},verification:{approved:false},execution:{status:'complete',phase:'complete',review:{verdict:'pass'}}});
""" + functions + "\n" + body
        result = subprocess.run([NODE, "-e", script], text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_inbox_on_reopen_and_after_decision(self):
        self.run_js(r"""
const question={...ready('manual'),stage:'discuss',git:{},pendingDecision:{stage:'discuss',questions:['Which <version>?']}};
const approval={...ready('managed'),stage:'plan',git:{},pendingDecision:{stage:'plan',questions:[]}};
taskSummaries=[question,approval].map(summaryFromTask);
renderTaskConsole();
assert.match(inbox.innerHTML,/等你决定 · 2 个任务/);
assert.match(inbox.innerHTML,/data-decision-task="manual"/);
assert.match(inbox.innerHTML,/Which &lt;version&gt;\?/);
hubTasks=taskSummaries.map(item=>({...item,projectId:'pawdoku',projectName:'Pawdoku'}));
renderHubWorkspace();
assert.match(hubDashboardEl.innerHTML,/data-hub-task="managed" data-project-id="pawdoku"/);
taskSummaries=[{...taskSummaries[0],pendingDecision:null},{...taskSummaries[1],archivedAt:'now'}];
renderTaskConsole();
assert.equal(inbox.hidden,true);
""")

    def test_project_and_task_filters_separate_twelve_tests_from_one_blocker(self):
        self.run_js(r"""
const tasks=Array.from({length:12},(_,i)=>ready('test-'+i));
tasks.push({...ready('blocked'),stage:'execute',git:{committed:false},execution:{status:'needs_attention',review:{verdict:'pass'},completionBlockers:['审查登记未接通']}});
const before=JSON.stringify(tasks);
taskSummaries=tasks.map(summaryFromTask);
hubProjects=[{id:'pawdoku',name:'Pawdoku',counts:{active:13,attention:1,pendingTesting:12,done:0}}];
renderHubWorkspace();
assert.match(hubDashboardEl.innerHTML,/<strong>1<\/strong><span>待处理<\/span>/);
assert.match(hubDashboardEl.innerHTML,/<strong>12<\/strong><span>待测试<\/span>/);
ui.taskFilter='pendingTesting';renderTaskConsole();
assert.equal(filters.find(x=>x.dataset.taskFilter==='attention').textContent,'待处理 1');
assert.equal(filters.find(x=>x.dataset.taskFilter==='pendingTesting').textContent,'待测试 12');
assert.equal((taskListEl.innerHTML.match(/data-task-open=/g)||[]).length,12);
assert.doesNotMatch(taskListEl.innerHTML,/data-task-open="blocked"/);
ui.taskFilter='attention';renderTaskConsole();
assert.equal((taskListEl.innerHTML.match(/data-task-open=/g)||[]).length,1);
assert.match(taskListEl.innerHTML,/data-task-open="blocked"/);
assert.match(taskListEl.innerHTML,/需要处理/);
assert.equal(JSON.stringify(tasks),before);
""")

    def test_manual_test_handoff_and_repairs_are_distinct(self):
        self.run_js(r"""
const manual={...ready('manual'),acceptanceMode:'manual_before_commit',git:{committed:false}};
assert.equal(summaryFromTask(manual).queueState,'pendingTesting');
const bug={...manual,stage:'bugfix',bugfix:{status:'verify'}};
assert.equal(summaryFromTask(bug).queueState,'pendingTesting');
assert.equal(summaryFromTask({...manual,stage:'commit',verification:{approved:true}}).queueState,'attention');
for (const status of ['error','interrupted','needs_attention','partial']) {
 const repair={...ready('repair'),stage:'bugfix',bugfix:{status:'running'},execution:{status}};
 const summary=summaryFromTask(repair);
 assert.equal(summary.queueState,'attention');
 assert.equal(taskStateLabel(summary),'需要处理');
 assert.equal(hubTaskStateLabel(summary),'需要处理');
}
""")

    def test_running_queued_archived_and_manual_completion_take_precedence(self):
        self.run_js(r"""
for (const [fields,expected] of [
 [{activeJob:'execution',jobState:'queued'},'queued'],
 [{deviceAcceptance:{status:'running'}},'running'],
 [{manualCompletion:{at:'now'}},'done'],
 [{archivedAt:'now'},'archived']
]) assert.equal(summaryFromTask({...ready('task'),...fields}).queueState,expected);
assert.equal(queueStateFor({state:'running',queueState:'pendingTesting'}),'running');
assert.equal(summaryFromTask({...ready('active-snapshot'),queueState:'running',detailState:{status:'pending'}}).queueState,'running');
assert.equal(queueStateFor({state:'error',stage:'verify',committed:true}),'attention');
assert.equal(queueStateFor({state:'attention',stage:'execute',reviewVerdict:'needs_fix',committed:true}),'attention');
""")

    def test_snapshot_and_detail_preserve_blocking_classification(self):
        self.run_js(r"""
const detail=ready('blocked');
detail.execution.checkResults={items:[{route:'blocking'}]};
assert.equal(summaryFromTask(detail).queueState,'attention');
const snapshot=structuredClone(detail);delete snapshot.execution.checkResults;
snapshot.detailState={status:'pending'};snapshot.queueState='attention';snapshot.hasExecutionBlockers=true;
assert.equal(summaryFromTask(snapshot).queueState,'attention');
detail.execution.checkResults={items:[{route:'verification'}]};
assert.equal(summaryFromTask(detail).queueState,'pendingTesting');
""")

    def test_external_commit_uses_server_bound_diagnostics(self):
        self.run_js(r"""
const detail=ready('external'); detail.git.commitSource='reviewed_external';
detail.execution.status='needs_attention'; detail.execution.completionBlockers=['原始失败'];
detail.hasExecutionBlockers=false; detail.queueState='pendingTesting';
assert.equal(summaryFromTask(detail).hasExecutionBlockers,false);
assert.equal(summaryFromTask(detail).queueState,'pendingTesting');
detail.queueState='attention'; detail.hasExecutionBlockers=true;
assert.equal(summaryFromTask(detail).queueState,'attention');
delete detail.queueState;delete detail.hasExecutionBlockers;
assert.equal(summaryFromTask(detail).queueState,'attention');
""")


if __name__ == "__main__":
    unittest.main()
