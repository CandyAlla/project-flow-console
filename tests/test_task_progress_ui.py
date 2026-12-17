"""Exercise displayed progress from controller receipts, independent of model logs."""
from pathlib import Path
import re
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Node.js required")
class TaskProgressUiTests(unittest.TestCase):
    def run_case(self, body):
        source = (ROOT / "app.js").read_text()
        names = ("taskProgressView", "renderTaskProgress", "progressElapsed", "escapeHTML", "formatDateTime")
        functions = "\n".join(re.search(
            rf"^  function {name}\([^\n]*\) \{{.*?^  \}}", source, re.M | re.S
        ).group() for name in names)
        script = r"""
const assert = require('node:assert/strict');
const now = Date.parse('2026-12-11T08:00:00Z');
Date.now = () => now;
const firstCheck = JSON.stringify(['CHECK-A','source']);
const secondCheck = JSON.stringify(['CHECK-B','runtime']);
const oldFinding = JSON.stringify(['file.py','unsafe state']);
const at = '2026-12-11T07:30:00Z';
let task = {id:'task',stage:'execute',execution:{status:'needs_attention',phase:'implementation',
  automaticRecovery:{enabled:true,policy:'until_review_v1',status:'waiting_for_change',stopReason:'external_input',reason:'等待 <device> 日志'}}};
const before = {input_digest:'basis-1',contract_valid:true,blocking:[firstCheck,secondCheck],closed:[],review:[],review_valid:true,review_verdict:'pass'};
const after = {...before,blocking:[secondCheck],closed:[firstCheck]};
const receipt = {at,repair:1,closed:[firstCheck],before,after};
""" + functions + "\n" + body
        result = subprocess.run([NODE, "-e", script], text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_wait_has_actual_reason_elapsed_time_and_distinct_stage_statuses(self):
        self.run_case(r"""
task.runtimeObservability = {wait:{reason:'external_input',kind:'external_wait_ms',startedAt:'2026-12-11T07:00:00Z'}};
task.execution.result = {summary:'implementation saved'};
task.execution.review = {verdict:'pass'};
const view = taskProgressView();
assert.equal(view.state,'waiting');
assert.equal(view.action,'等待外部输入');
assert.equal(view.elapsedMs,3600000);
assert.equal(view.stages[0][1],'实施结果已保存');
assert.equal(view.stages[1][1],'独立 Review 通过');
assert.equal(view.stages[2][1],'人工验收尚未通过');
const html = renderTaskProgress();
assert.match(html,/1 小时 0 分/);
assert.match(html,/等待 &lt;device&gt; 日志/);
assert.match(html,/data-progress-state="waiting"/);
assert.match(html,/墙钟经过，包含休眠/);
assert.doesNotMatch(html,/持续执行中|[0-9]+%|<device>/);
""")

    def test_repeated_closure_does_not_move_last_progress(self):
        self.run_case(r"""
task.execution.automaticRecovery.progressHistory = [receipt];
task.execution.automaticRecovery.readOnlyProgressHistory = [
  {...receipt, at:'2026-12-11T07:57:00Z', credited:[]},
  {...receipt, at:'2026-12-11T07:58:00Z', credited:[secondCheck]}];
assert.equal(taskProgressView().lastProgress.at, at);
task.execution.automaticRecovery.stopReason='execution_budget';
assert.equal(taskProgressView().action,'等待核对执行预算');
""")

    def test_logs_report_churn_and_invalid_receipts_never_count_as_closure(self):
        self.run_case(r"""
task.updatedAt = '2026-12-11T07:59:59Z';
task.execution.logs = [{time:task.updatedAt,message:'全部完成，代码修改和检查通过'}];
task.execution.automaticRecovery.progressHistory = [
  {at,closed:[firstCheck]},
  {...receipt,after:{...after,input_digest:'changed'}},
  {...receipt,after:{...after,contract_valid:false}},
  {...receipt,after:{...after,blocking:'not an array'}},
  {...receipt,after:{...after,closed:{}}},
  {...receipt,after:{...after,blocking:[secondCheck,'new blocking failure']}},
  {...receipt,after:{...after,closed:[]}},
  {...receipt,closed:['invented check']},
  {...receipt,at:'unknown'},
  {...receipt,at:'2027-01-01T00:00:00Z'}
];
const view = taskProgressView();
assert.equal(view.lastProgress,null);
assert.equal(view.startedAt,'');
const html = renderTaskProgress();
assert.match(html,/尚无可核实的关闭记录/);
assert.match(html,/开始时间未记录，时长未知/);
assert.doesNotMatch(html,/已关闭 1 项|全部完成/);
""")

    def test_last_effective_progress_combines_repairs_and_read_only_receipts(self):
        self.run_case(r"""
task.execution.automaticRecovery.progressHistory = [receipt];
const reviewBefore = {...before,blocking:[],closed:[firstCheck,secondCheck],review:[oldFinding],review_verdict:'needs_fix'};
task.execution.automaticRecovery.readOnlyProgressHistory = [
  {at:'2026-12-11T07:40:00Z',before:reviewBefore,after:{...reviewBefore,review:[],review_verdict:'pass'},closed:['review:'+oldFinding]},
  {at:'2026-12-11T07:59:00Z',before:reviewBefore,after:reviewBefore,closed:[]}
];
const view = taskProgressView();
assert.equal(view.lastProgress.at,'2026-12-11T07:40:00Z');
assert.deepEqual(view.lastProgress.closed,['Review 问题：file.py · unsafe state']);
assert.match(renderTaskProgress(),/已关闭 1 项/);
task.execution.automaticRecovery.readOnlyProgressHistory[0].after.review_valid=false;
assert.equal(taskProgressView().lastProgress.at,at);
assert.deepEqual(taskProgressView().lastProgress.closed,['检查：CHECK-A · source']);
""")

    def test_review_missing_coverage_or_new_findings_does_not_close_old_findings(self):
        self.run_case(r"""
const baseline = {...before,blocking:[],review:[oldFinding],review_verdict:'needs_fix'};
for(const changed of [
  {...baseline,review:[],review_valid:false},
  {...baseline,review:[],review_verdict:'skipped'},
  {...baseline,review:['new finding']},
  {...baseline,review:[],blocking:[secondCheck]}
]) {
  task.execution.automaticRecovery.readOnlyProgressHistory = [{at,before:baseline,after:changed,closed:['review:'+oldFinding]}];
  assert.equal(taskProgressView().lastProgress,null);
}
""")

    def test_active_review_ignores_stale_wait_and_separates_execution_from_acceptance(self):
        self.run_case(r"""
task.activeJob='execution';task.jobState='running';
task.execution.status='running';task.execution.phase='review';task.execution.result={summary:'saved'};
task.runtimeObservability={wait:{reason:'external_input',startedAt:at},active:{job:'execution',startedAt:'2026-12-11T07:55:00Z',queuedAt:'2026-12-11T07:54:00Z'}};
let view=taskProgressView();
assert.equal(view.state,'running');assert.equal(view.action,'正在独立 Review');
assert.equal(view.waitReason,'');assert.equal(view.elapsedMs,300000);
assert.equal(view.stages[1][1],'独立 Review 中');
assert.equal(view.stages[2][1],'人工验收尚未通过');
task.jobState='queued';view=taskProgressView();
assert.equal(view.state,'queued');assert.equal(view.elapsedMs,360000);
assert.equal(view.action,'排队：独立 Review');
task.runtimeObservability.active.job='plan';
assert.equal(taskProgressView().elapsedMs,null);
""")

    def test_mismatched_ended_or_future_wait_timing_is_unknown(self):
        self.run_case(r"""
for(const wait of [
  {reason:'token_budget',startedAt:at},
  {reason:'external_input',startedAt:at,endedAt:'2026-12-11T07:45:00Z'},
  {reason:'external_input',startedAt:'2027-01-01T00:00:00Z'},
  {reason:'external_input',startedAt:'bad date'}
]) {
  task.runtimeObservability={wait};
  assert.equal(taskProgressView().elapsedMs,null);
}
task.runtimeObservability={wait:{reason:'waiting_for_change',startedAt:at}};
assert.equal(taskProgressView().elapsedMs,null); // A generic historical interval cannot date this specific reason.
delete task.execution.automaticRecovery.stopReason;
assert.equal(taskProgressView().elapsedMs,1800000);
""")

    def test_history_and_dynamic_wait_details_are_escaped_and_closed_task_is_not_running(self):
        self.run_case(r"""
const key=JSON.stringify(['<script>alert(1)</script>','<scope>']);
task.execution.automaticRecovery.progressHistory=[{at,closed:[key],before:{...before,blocking:[key]},after:{...after,blocking:[],closed:[key]}}];
let html=renderTaskProgress();
assert.doesNotMatch(html,/<script>|<scope>|<device>/);
assert.match(html,/&lt;script&gt;/);
task.archivedAt=at;task.activeJob='execution';
assert.equal(taskProgressView().state,'closed');
assert.equal(taskProgressView().action,'已归档');
task.archivedAt=null;task.activeJob=null;task.git={committed:true};task.stage='verify';
assert.equal(taskProgressView().action,'等待人工验收');
task.execution.review={verdict:'pass'};task.execution.reviewBindingErrors=['coverage missing'];
assert.equal(taskProgressView().stages[1][1],'报告待补齐或重审');
""")


if __name__ == "__main__":
    unittest.main()
