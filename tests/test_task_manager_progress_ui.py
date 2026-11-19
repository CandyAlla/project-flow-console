from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


HARNESS = r"""
const elements = new Map(), docHandlers = {}, winHandlers = {}, calls = [];
const element = id => {
  if (!elements.has(id)) elements.set(id, {
    id, value:'', innerHTML:'', textContent:'', hidden:false, disabled:false, open:false,
    handlers:{}, classList:{toggle(){}}, setAttribute(){}, querySelector(){return null;},
    querySelectorAll(){return [];}, addEventListener(name, handler){this.handlers[name]=handler;},
    showModal(){this.open=true;}, close(){this.open=false;this.handlers.close?.();},
    insertAdjacentHTML(position, html){this.innerHTML += html;},
  });
  return elements.get(id);
};
let savedState = {revision:7,sources:[{id:'source'}],pendingChanges:[],requirements:[{
  id:'r',title:'版本需求',version:'1.18.0',binding:null,
  progress:{status:'partial',note:'原说明',evidence:'feature/1.18.0',updatedAt:'2026-10-28T08:00:00Z'},
}]};
let progressSupported = true, onSave = null;
const doc = {hidden:false,getElementById:element,querySelectorAll:()=>[],
  addEventListener(name,handler){docHandlers[name]=handler;}};
const win = {document:doc,location:{href:'http://127.0.0.1:4318/manager'},history:{replaceState(){}},
  setInterval:()=>1,clearInterval(){},setTimeout,clearTimeout,
  addEventListener(name,handler){winHandlers[name]=handler;},
  async fetch(path, options){
    const body = options.body ? JSON.parse(options.body) : null;
    calls.push({path,body});
    let result;
    if(path.endsWith('/context')) result={projects:[{id:'p'}],mode:'single',token:'test',requirementProgress:progressSupported};
    else if(path.includes('/state?')) result=savedState;
    else if(path==='/api/tasks') result={tasks:[]};
    else if(path==='/api/task-manager/progress') {
      if(onSave) return onSave(body);
      assert.equal(body.revision,savedState.revision);
      savedState={...savedState,revision:savedState.revision+1,requirements:savedState.requirements.map(r=>r.id!==body.requirementId?r:{...r,
        progress:body.status?{status:body.status,note:body.note,evidence:body.evidence,updatedAt:'2026-10-28T09:00:00Z'}:null})};
      result=savedState;
    } else throw Error('Unexpected '+path);
    return {ok:true,status:200,json:async()=>result};
  },
};
const clickButton = attributes => docHandlers.click({button:0,preventDefault(){},target:{
  closest(selector){return selector==='button'?{dataset:attributes,hasAttribute(){return false;}}:null;}
}});
const submitProgress = () => element('progress-form').handlers.submit({preventDefault(){}});
"""


@unittest.skipUnless(NODE, "Node.js is required for task manager UI tests")
class TaskManagerProgressUiTests(unittest.TestCase):
    def run_js(self, body: str, *, harness: bool = False):
        script = """
const assert = require('node:assert/strict');
const manager = require(process.argv[1]);
const tick = () => new Promise(resolve=>setImmediate(resolve));
(async()=>{
""" + (HARNESS if harness else "") + body + """
})().then(result=>process.stdout.write(JSON.stringify(result??true)))
  .catch(error=>{console.error(error);process.exitCode=1;});
"""
        result = subprocess.run([NODE, "-e", script, str(ROOT / "task-manager.js")], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_release_assessment_keeps_distinct_implemented_and_activation_states(self):
        self.run_js(r"""
const cases = [
 ['merged','已合入待验证'],['merged_inactive','已合入未启用'],
 ['partially_merged','部分合入'],['pending_merge','待合入版本'],
 ['not_found','未发现实现'],['partial','部分实现'],['needs_check','待核实'],
];
for(const [key,label] of cases){
 const req={id:key,progress:{status:key,note:'只读代码核对'}};
 const status=manager.requirementStatus(req,new Map(),'p');
 assert.equal(status.progress,label);assert.equal(status.taskProgress,'未关联');
 assert.equal(status.accepted,false);assert.equal(status.unlinked,true);
}
for(const status of ['unknown','toString','__proto__']){
 assert.equal(manager.requirementStatus({progress:{status}},new Map(),'p').progress,'未关联');
}
""")

    def test_manual_completed_never_claims_acceptance_or_suppresses_execution_blocker(self):
        self.run_js(r"""
const req={id:'r',title:'需求',version:'1.18.0',binding:{projectId:'p',taskId:'t'},
 progress:{status:'completed',note:'已合入',evidence:'abc123',updatedAt:'2026-10-28T08:00:00Z'}};
const entries=new Map([['t',{task:{stage:'execute',execution:{status:'blocked',error:'索引写入受阻'},verification:{approved:false}}}]]);
const status=manager.requirementStatus(req,entries,'p');
assert.equal(status.progress,'已完成');assert.equal(status.accepted,false);
assert.equal(status.acceptance,'未验收');assert.equal(status.blocked,true);assert.equal(status.attention,true);
assert.equal(status.reason,'索引写入受阻');
const html=manager.renderRows([{requirement:req,status}],'','p',false);
assert.ok(html.includes('执行任务：需要处理'));assert.ok(html.includes('任务仍需：查看并处理阻塞'));
const state=manager.normalizeState({requirements:[req]},'p');
assert.equal(manager.deriveView(state,entries,'p','1.18.0','accepted','').visible.length,0);
assert.equal(manager.deriveView(state,entries,'p','1.18.0','all','').counts.accepted,0);
assert.equal(manager.deriveView(state,entries,'p','1.18.0','attention','').visible.length,1);
""")

    def test_running_missing_and_stale_task_details_survive_manual_progress(self):
        self.run_js(r"""
const req={id:'r',title:'需求',binding:{projectId:'p',taskId:'t'},progress:{status:'merged',note:'待回归'}};
for(const [entry,expected] of [
 [{task:{stage:'execute',activeJob:'execution',execution:{status:'running'}}},'开发中'],
 [{missing:true,error:'task missing'},'执行任务未找到'],
 [{task:{stage:'commit',git:{committed:true}},error:'暂时不可用'},'已提交']
]){
 const status=manager.requirementStatus(req,new Map([['t',entry]]),'p');
 assert.equal(status.progress,'已合入待验证');assert.equal(status.taskProgress,expected);
 const html=manager.renderRows([{requirement:req,status}],'','p',false);
 assert.ok(html.includes('执行任务：'+expected));
 if(entry.missing){assert.equal(status.repair,true);assert.ok(html.includes('修复关联'));assert.ok(!html.includes('data-open-task'));}
 else if(entry.error){assert.equal(status.stale,true);assert.ok(html.includes('状态更新失败'))}
}
""")

    def test_progress_filter_search_and_acceptance_counts_use_separate_meanings(self):
        self.run_js(r"""
const state=manager.normalizeState({requirements:[
 {id:'merged',version:'1.18.0',progress:{status:'merged',note:'待 iOS 验证'}},
 {id:'inactive',version:'1.18.0',progress:{status:'merged_inactive',note:'入组已关闭'}},
 {id:'accepted',version:'1.18.0',binding:{projectId:'p',taskId:'t'},progress:{status:'partially_merged'}},
 {id:'other',version:'1.17.0',progress:{status:'merged'}}
]},'p');
const entries=new Map([['t',{task:{stage:'commit',verification:{approved:true},git:{committed:true}}}]]);
assert.deepEqual(manager.deriveView(state,entries,'p','1.18.0','progress:已合入待验证','').visible.map(r=>r.requirement.id),['merged']);
assert.deepEqual(manager.deriveView(state,entries,'p','1.18.0','all','入组').visible.map(r=>r.requirement.id),['inactive']);
assert.deepEqual(manager.deriveView(state,entries,'p','1.18.0','accepted','').visible.map(r=>r.requirement.id),['accepted']);
assert.equal(manager.deriveView(state,entries,'p','1.18.0','all','').counts.accepted,1);
""")

    def test_progress_note_evidence_and_attribute_values_are_escaped(self):
        self.run_js(r"""
const req={id:'r" onclick="evil()',title:'需求',progress:{status:'partial',note:'<img src=x onerror=evil()>"',evidence:'<script>evil()</script>',updatedAt:'bad'}};
const status=manager.requirementStatus(req,new Map(),'p');
const html=manager.renderRows([{requirement:req,status}],'','p',false)+manager.renderDetail(req,status,null,'p',null,false);
assert.ok(!html.includes('<img'));assert.ok(!html.includes('<script>'));assert.ok(!html.includes('onclick="evil()'));
assert.ok(html.includes('&lt;img'));assert.ok(html.includes('&lt;script&gt;'));assert.ok(html.includes('时间未知'));
""")

    def test_editor_draft_survives_poll_and_save_uses_open_revision_then_keeps_conflict(self):
        self.run_js(r"""
const controller=manager.mount(win);await tick();await tick();
await clickButton({progress:'r'});
assert.equal(element('progress-dialog').open,true);
element('progress-status').value='pending_merge';element('progress-status').handlers.change();
element('progress-note').value='我的未保存说明';element('progress-evidence').value='my-branch';
savedState={...savedState,revision:8,requirements:[{...savedState.requirements[0],progress:{status:'merged',note:'另一页新记录'}}]};
await controller.refreshState(true);
assert.equal(element('progress-note').value,'我的未保存说明');
assert.equal(element('progress-status').value,'pending_merge');
onSave=async body=>{assert.equal(body.revision,7);return {ok:false,status:409,json:async()=>({error:'修订冲突'})}};
await submitProgress();
assert.equal(element('progress-dialog').open,true);assert.equal(element('progress-note').value,'我的未保存说明');
assert.equal(element('progress-evidence').value,'my-branch');assert.equal(element('progress-save').disabled,false);
assert.equal(controller.model.state.requirements[0].progress.status,'merged');
assert.ok(element('progress-error').textContent.includes('数据已变化'));
assert.equal(calls.filter(c=>c.path.endsWith('/progress')).length,1);
""", harness=True)

    def test_editor_save_and_reset_roundtrip_keep_independent_task_binding(self):
        self.run_js(r"""
const controller=manager.mount(win);await tick();await tick();
await clickButton({progress:'r'});
element('progress-status').value='merged_inactive';element('progress-status').handlers.change();
element('progress-note').value='TimeCap入组关闭';element('progress-evidence').value='ABTest.cs:42';
await submitProgress();
assert.equal(element('progress-dialog').open,false);
assert.equal(controller.model.state.requirements[0].progress.status,'merged_inactive');
assert.deepEqual(calls.find(c=>c.path.endsWith('/progress')).body,{projectId:'p',requirementId:'r',revision:7,status:'merged_inactive',note:'TimeCap入组关闭',evidence:'ABTest.cs:42'});
await clickButton({progress:'r'});
element('progress-status').value='';element('progress-status').handlers.change();
assert.equal(element('progress-note').disabled,true);
await submitProgress();
assert.equal(controller.model.state.requirements[0].progress,null);
assert.equal(controller.model.state.requirements[0].binding,null);
assert.equal(manager.requirementStatus(controller.model.state.requirements[0],new Map(),'p').progress,'未关联');
assert.ok(!calls.some(c=>c.path.includes('/source/')||c.path.endsWith('/bind')));
""", harness=True)

    def test_old_backend_blocks_editor_without_attempting_write(self):
        self.run_js(r"""
progressSupported=false;
const controller=manager.mount(win);await tick();await tick();
await clickButton({progress:'r'});
assert.equal(element('progress-dialog').open,false);
assert.ok(controller.model.error.includes('重启服务'));
assert.ok(!calls.some(c=>c.path.endsWith('/progress')));
""", harness=True)


if __name__ == "__main__":
    unittest.main()
