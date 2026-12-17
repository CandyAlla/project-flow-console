"""Render actual UI functions and exercise budget validation without a server."""
from pathlib import Path
import re
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Node.js required")
class TaskUsageUiTests(unittest.TestCase):
    def run_case(self, body):
        source = (ROOT / "app.js").read_text()
        names = ("renderTaskTokenUsage", "saveTaskTokenBudget", "saveExecutionBudget", "knowledgeUsageStageLabel", "escapeHTML",
                 "automaticRecoveryState", "automaticRecoveryLabel", "renderAutomaticRecovery",
                 "restartBoundedRecovery")
        functions = "\n".join(re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", source, re.M | re.S).group() for name in names)
        script = """
const assert = require('node:assert/strict');
let task={id:'test',tokenUsageView:{totalTokens:120,input_tokens:100,cached_input_tokens:70,output_tokens:20,runs:1,missingRuns:0,partialRuns:0,cachedUnknownRuns:0,coverage:'complete',budgetTokens:null,hasBudgetReached:false,stages:[]}};
let ui={executionBlockerNote:''},busy=false,currentProjectId='project',input='';
const health={capabilities:{automaticExecutionRecovery:true,automaticTransportRecovery:true}};
const requests=[],toasts=[],navigation=[];
const document={getElementById:()=>({value:input})};
const callout=(text)=>'<p>'+text+'</p>';
const showToast=(...args)=>toasts.push(args);
const withAction=async fn=>fn();
const post=async(path,payload)=>{requests.push({path,payload});return {task:{...task,tokenUsageView:{...task.tokenUsageView,budgetTokens:payload.budgetTokens}}};};
const setTask=(next,follow)=>{navigation.push(follow);task=next;};
""" + functions + "\n(async()=>{\n" + body + "\n})().catch(e=>{console.error(e);process.exitCode=1;});"
        result = subprocess.run([NODE, "-e", script], text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_usage_displays_known_totals_unknown_coverage_and_budget_semantics(self):
        self.run_case("""
let html=renderTaskTokenUsage();
assert.match(html,/120 已报告/);
assert.match(html,/其中缓存输入/);
assert.match(html,/缓存输入已包含在输入中/);
assert.match(html,/当前调用可能在结束时才上报/);
task.tokenUsageView={...task.tokenUsageView,coverage:'partial',missingRuns:2,partialRuns:1,cachedUnknownRuns:2,budgetTokens:100,hasBudgetReached:true,stages:[{stage:'review',runs:1,input_tokens:100,cached_input_tokens:70,output_tokens:20,totalTokens:120}]};
html=renderTaskTokenUsage();
assert.match(html,/2 轮未上报，1 轮仅有部分回执/);
assert.match(html,/已达到任务预算/);
assert.match(html,/独立 Review/);
task.archivedAt='now';assert.match(renderTaskTokenUsage(),/id="saveTaskTokenBudget" disabled/);
""")

    def test_execution_limits_survive_refresh_and_never_authorize_work(self):
        self.run_case("""
assert.doesNotMatch(renderTaskTokenUsage(),/saveExecutionBudget/);
const limits = {calls:32, activeMinutes:360, additionalWrites:8};
task.tokenUsageView.executionBudget={limits, calls:28, activeMs:22200000, additionalWrites:7,
  missingTiming:2, rechecks:9, failedOrStopped:1, timeouts:1, reached:['活跃时长'], reason:'暂停 <unsafe>'};
ui.executionBudgetDraft={calls:'36'};
const html=renderTaskTokenUsage();
assert.match(html,/id="taskTokenUsagePanel" open/);
assert.match(html,/活跃时间已用 370 分钟/);
assert.match(html,/value="36"/);
assert.match(html,/暂停 &lt;unsafe&gt;/);
assert.match(html,/2 次缺少完整计时/);
assert.doesNotMatch(html,/<unsafe>/);
const values={calls:'36',activeMinutes:'420',additionalWrites:'0'};
document.getElementById=id=>({value:values[id.replace('executionBudget-','')]});
await saveExecutionBudget();
assert.deepEqual(requests,[{path:'/api/tasks/test/token-budget',
  payload:{executionBudget:{calls:36,activeMinutes:420,additionalWrites:0}}}]);
assert.deepEqual(navigation,[false]);
assert.equal(ui.executionBudgetDraft,null);
for (const raw of ['', '-1', '2.5', 'NaN', '9007199254740992']) {
  values.calls=raw; await saveExecutionBudget();
}
assert.equal(requests.length,1);
task.archivedAt='archived';values.calls='99';await saveExecutionBudget();
assert.equal(requests.length,1);
assert.match(renderTaskTokenUsage(),/id="saveExecutionBudget" disabled/);
""")

    def test_budget_uses_validated_integer_and_preserves_current_stage(self):
        self.run_case("""
input='2500000';await saveTaskTokenBudget();
assert.deepEqual(requests,[{path:'/api/tasks/test/token-budget',payload:{budgetTokens:2500000}}]);
assert.equal(ui.tokenBudgetDraft,null);
assert.deepEqual(navigation,[false]);
input='0';await saveTaskTokenBudget();assert.equal(requests.at(-1).payload.budgetTokens,null);
input='';await saveTaskTokenBudget();assert.equal(requests.at(-1).payload.budgetTokens,null);
const count=requests.length;
for(const raw of ['1.5','-1','1e6','9007199254740992','<script>']){input=raw;await saveTaskTokenBudget();}
assert.equal(requests.length,count);assert.equal(toasts.at(-1)[1],true);
""")

    def test_usage_must_be_available_and_dynamic_stage_is_escaped(self):
        self.run_case("""
task.tokenUsageView.stages=[{stage:'<script>alert(1)</script>',runs:1,input_tokens:0,cached_input_tokens:0,output_tokens:0,totalTokens:0}];
assert.doesNotMatch(renderTaskTokenUsage(),/<script>/);
delete task.tokenUsageView;assert.equal(renderTaskTokenUsage(),'');
""")

    def test_stopped_round_requires_explicit_retry_and_shows_other_wait_reasons(self):
        self.run_case("""
task.stage='execute';
task.execution={phase:'implementation',completionBlockers:['Still failing'],reviewMethod:'standard',automaticRecovery:{enabled:true,status:'waiting_for_change',policy:'until_review_v1',stopReason:'no_progress',reason:'No checks closed'}};
assert.match(renderAutomaticRecovery(),/连续两轮无进展/);
assert.match(renderAutomaticRecovery(),/id="restartBoundedRecovery"/);
assert.equal(requests.length,0);
await restartBoundedRecovery();
assert.deepEqual(requests[0],{path:'/api/tasks/test/execute',payload:{feedback:'',forceRecheck:true,recheckBlockers:true,mode:'standard',reviewMethod:'standard'}});
assert.deepEqual(navigation,[true]);
task.execution.phase='review';await restartBoundedRecovery();
assert.equal(requests.at(-1).payload.recheckBlockers,false);
busy=true;await restartBoundedRecovery();assert.equal(requests.length,2);busy=false;
for(const [reason,label] of [['external_input','等待外部输入'],['token_budget','已达到任务 Token 预算']]){
  task.execution.automaticRecovery.stopReason=reason;
  assert.match(renderAutomaticRecovery(),new RegExp(label));
  assert.doesNotMatch(renderAutomaticRecovery(),/id="restartBoundedRecovery"/);
  await restartBoundedRecovery();
}
assert.equal(requests.length,2);
task.execution.phase='implementation';task.execution.completionBlockers=[];
task.execution.automaticRecovery.stopReason='transport_exhausted';
await restartBoundedRecovery();
assert.equal(requests.at(-1).payload.recheckBlockers,false);
""")


if __name__ == "__main__":
    unittest.main()
