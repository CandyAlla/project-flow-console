from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path


APP_PATH = Path(__file__).resolve().parents[1] / "task-manager.js"
NODE_BIN = shutil.which("node")


@unittest.skipUnless(NODE_BIN, "Node.js is required to execute task manager UI tests")
class TaskManagerUiTests(unittest.TestCase):
    def run_js(self, body: str) -> object:
        script = """
const assert = require('node:assert/strict');
const manager = require(process.argv[1]);
const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return {promise, resolve, reject}; };
const tick = () => new Promise(resolve => setImmediate(resolve));
(async () => {
""" + body + """
})().then(result => process.stdout.write(JSON.stringify(result === undefined ? true : result)))
  .catch(error => { console.error(error); process.exitCode = 1; });
"""
        result = subprocess.run([NODE_BIN, "-e", script, str(APP_PATH)], text=True, capture_output=True, check=True)
        return json.loads(result.stdout)

    def test_commit_or_summary_done_does_not_imply_human_acceptance(self) -> None:
        self.run_js("""
const committed = manager.taskStatus({stage:'bugfix', git:{committed:true}, state:'done'});
assert.equal(committed.progress, '已提交');
assert.equal(committed.accepted, false);
assert.equal(committed.acceptance, '验收未记录');
const accepted = manager.taskStatus({stage:'commit', verification:{approved:true}, git:{committed:false}});
assert.equal(accepted.accepted, true);
assert.equal(accepted.progress, '待提交');
const active = manager.taskStatus({stage:'bugfix', activeJob:'execution', execution:{status:'running'}, git:{committed:true}, verification:{approved:false}});
assert.equal(active.progress, '问题修复');
assert.equal(active.accepted, false);
""")

    def test_total_contains_unlinked_and_unknown_and_source_health_is_independent(self) -> None:
        self.run_js("""
const state = manager.normalizeState({requirements:[
 {id:'a',title:'甲',version:'1.0',binding:{projectId:'p',taskId:'done'}},
 {id:'b',title:'乙',version:'1.0',binding:null},
 {id:'c',title:'丙',version:'1.0',sourceState:'missing',binding:{projectId:'p',taskId:'running'}},
 {id:'d',title:'丁',version:'1.0',binding:{projectId:'p',taskId:'unknown'}},
 {id:'e',title:'戊',version:'2.0',binding:null},
 {id:'foreign',projectId:'other',version:'1.0'}
], versionPrefs:{'2.0':'planned'}}, 'p');
const entries = new Map([
 ['done',{task:{stage:'commit',verification:{approved:true},git:{committed:true}}}],
 ['running',{task:{stage:'execute',activeJob:'execution',verification:{approved:false}}}]
]);
const view = manager.deriveView(state,entries,'p','1.0','all','');
assert.deepEqual(view.counts,{total:4,accepted:1,attention:0,unlinked:1});
assert.deepEqual(view.visible.map(row=>row.requirement.id),['a','b','c','d']);
assert.equal(view.rows[2].status.blocked,false);
assert.deepEqual(view.groups.planned.map(item=>item.name),['1.0','2.0']);
assert.deepEqual(view.groups.current,[]);
assert.deepEqual(manager.deriveView(state,entries,'p','1.0','unlinked','').visible.map(row=>row.requirement.id),['b']);
assert.equal(manager.deriveView(state,entries,'p','1.0','all','丙').visible[0].requirement.id,'c');
""")

    def test_unconfigured_version_can_be_set_current_in_one_change(self) -> None:
        self.run_js("""
for(const oldVersion of ['', '2.1.0']) {
 const elements=new Map(), handlers={}, writes=[];
 const element=id=>{
  if(!elements.has(id))elements.set(id,{classList:{toggle(){}},setAttribute(){},addEventListener(){},querySelector(){return null;},querySelectorAll(){return [];}});
  return elements.get(id);
 };
 const state={sources:[{id:'s'}],requirements:['2.1.0','2.2.0','2.3.0'].map(version=>({version,id:version})),versionPrefs:oldVersion?{[oldVersion]:'current'}:{}};
 const doc={getElementById:element,querySelectorAll:()=>[],addEventListener(name,fn){handlers[name]=fn;}};
 const win={document:doc,location:{href:'http://local/manager'},history:{replaceState(){}},setInterval:()=>1,clearInterval(){},addEventListener(){},
  async fetch(path,options){
   let payload;
   if(path.endsWith('/context'))payload={projects:[{id:'p'}],mode:'single'};
   else if(path.includes('/state?'))payload=state;
   else if(path==='/api/tasks')payload={tasks:[]};
   else if(path==='/api/task-manager/version'){
    writes.push(JSON.parse(options.body));
    state.versionPrefs={'2.2.0':'current',...(oldVersion?{[oldVersion]:'planned'}:{})};payload=state;
   }else throw Error('Unexpected '+path);
   return {ok:true,status:200,json:async()=>payload};
  }};
 const controller=manager.mount(win);await tick();await tick();
 const button={dataset:{version:'2.2.0'},hasAttribute(){return false;}};
 await handlers.click({target:{closest:selector=>selector==='button'?button:null}});
 const header=()=>element('version-header').innerHTML;
 assert.match(header(),/<select id="version-status"/);
 assert.match(header(),/<option value="planned" selected>后续版本/);
 assert.match(header(),/<option value="current" *>设为当前版本/);
 handlers.change({target:{id:'version-status',value:'current'}});await tick();
 assert.deepEqual(writes,[{projectId:'p',version:'2.2.0',status:'current'}]);
 assert.match(header(),/<option value="current" selected>当前版本/);
 const {groups}=manager.deriveView(controller.model.state,{},'p','','all','');
 assert.deepEqual(groups.current.map(item=>item.key),['2.2.0']);
 assert.deepEqual(groups.planned.map(item=>item.key),['2.1.0','2.3.0']);
}
""")

    def test_sidebar_picker_cancels_saves_and_discards_other_project_responses(self) -> None:
        html = APP_PATH.with_suffix(".html").read_text(encoding="utf-8")
        sidebar = html.split('<aside class="version-sidebar"', 1)[1].split("</aside>", 1)[0]
        self.assertRegex(sidebar, r'<button\b[^>]*id="choose-current-version"[^>]*>选择版本</button>')
        self.assertRegex(html, r'id="current-version-cancel"[^>]*data-close-dialog="current-version-dialog"')
        self.run_js("""
const elements = new Map(), listeners = {}, reads = [], writes = [];
function element(id) {
  if (!elements.has(id)) elements.set(id, {
    id, value:'', innerHTML:'', handlers:{}, dataset:{}, classList:{toggle(){}},
    addEventListener(type, fn){ this.handlers[type] = fn; }, setAttribute(){},
    closest(selector){ return selector === 'button' ? this : null; }, hasAttribute(){return false;},
    querySelector(){return null;}, querySelectorAll(){return [];},
    showModal(){this.open = true;}, close(){this.open = false; this.handlers.close?.({target:this});}
  });
  return elements.get(id);
}
const doc = {getElementById:element, querySelectorAll:()=>[], addEventListener(type,fn){listeners[type]=fn;}};
const states = {a:{sources:[], requirements:[],versionPrefs:{'2.2.0':'current'}},
                b:{sources:[], requirements:[],versionPrefs:{'3.0.0':'current'}}};
let pendingRead;
const win = {document:doc,location:{href:'http://local/manager'},history:{replaceState(){}},
  setInterval:()=>1,clearInterval(){},addEventListener(){},
  async fetch(path, options) {
    let data;
    if(path.endsWith('/context')) data={projects:[{id:'a'},{id:'b'}],mode:'hub'};
    else if(path.includes('/state?')) data=states[new URL(path,win.location.href).searchParams.get('project')];
    else if(path.endsWith('/tasks')) data={tasks:[]};
    else if(path.endsWith('/knowledge/versions')) {
      reads.push(path);
      const version=path.includes('/a/')?'2.2.0':'3.0.0';
      data={enabled:true,currentVersion:version,versions:[
        {version,available:true,worktree:'/fixture/current'},
        {version:'2.3.0',available:false,worktree:'',reason:'工作树尚未检出'}]};
      if(pendingRead) {const gate=pendingRead; pendingRead=null; await gate.promise;}
    } else if(path==='/api/task-manager/version') {
      const body=JSON.parse(options.body); writes.push(body);
      data=states[body.projectId]; data.versionPrefs={'2.2.0':'planned',[body.version]:'current'};
    } else throw Error('Unexpected route '+path);
    return {ok:true,status:200,json:async()=>data};
  }};
async function fire(id, type) {
  const target=element(id), event={target,preventDefault(){}};
  await target.handlers[type]?.(event);
  if(type!=='submit') await listeners[type]?.(event);
  await tick();
}
const controller=manager.mount(win); await tick(); await tick();
const dialog=element('current-version-dialog'), select=element('current-version-select');
const open=()=>fire('choose-current-version','click');
await open();
assert.equal(dialog.open,true); assert.equal(select.value,'2.2.0');
select.value='2.3.0'; await fire(select.id,'change');
assert.match(element('current-version-detail').textContent,/工作树/);
assert.equal(element('current-version-save').disabled,false);
element('current-version-cancel').dataset.closeDialog='current-version-dialog';
await fire('current-version-cancel','click'); assert.equal(dialog.open,false); assert.deepEqual(writes,[]);
await open(); assert.equal(select.value,'2.2.0');
select.value='2.3.0'; await fire(select.id,'change'); await fire('current-version-form','submit');
assert.deepEqual(writes,[{projectId:'a',version:'2.3.0',status:'current'}]);
assert.equal(controller.model.state.versionPrefs['2.3.0'],'current'); assert.equal(dialog.open,false);
const delayed=deferred(); pendingRead=delayed; const readA=open(); await tick();
element('project-select').value='b'; await fire('project-select','change'); await open();
assert.equal(select.value,'3.0.0'); delayed.resolve(); await readA;
assert.equal(select.value,'3.0.0'); assert.equal(dialog.open,true);
assert.equal(reads.at(-1),'/api/projects/b/knowledge/versions'); assert.equal(writes.length,1);
""")

    def test_wrong_project_and_missing_task_require_repair_without_clearing_binding(self) -> None:
        self.run_js("""
const wrong = {id:'a',binding:{projectId:'other',taskId:'x'}};
assert.equal(manager.requirementStatus(wrong, new Map(), 'p').repair,true);
assert.equal(wrong.binding.taskId,'x');
const missing = {id:'b',binding:{projectId:'p',taskId:'gone'}};
const status = manager.requirementStatus(missing, new Map([['gone',{missing:true,error:'404'}]]),'p');
assert.equal(status.repair,true);
assert.equal(status.attention,true);
assert.equal(status.unlinked,false);
const html = manager.renderRows([{requirement:wrong,status:manager.requirementStatus(wrong,new Map(),'p')}],'','p',false);
assert.ok(html.includes('修复关联'));
assert.ok(!html.includes('href='));
""")

    def test_external_content_is_escaped_and_urls_are_restricted(self) -> None:
        self.run_js("""
assert.equal(manager.safeExternalURL('javascript:alert(1)'), '');
assert.equal(manager.safeExternalURL('data:text/html,evil'), '');
assert.equal(manager.safeExternalURL('//evil.example'), '');
assert.equal(manager.safeExternalURL('https://user:secret@example.com'), '');
assert.equal(manager.safeExternalURL('[PRD](https://example.com/doc?q=1)'), 'https://example.com/doc?q=1');
assert.equal(manager.safeExternalURL('[PRD](javascript:alert(1))'), '');
const req = {id:'x\" onclick=\"evil()', title:'<img src=x onerror=evil()>', description:'<script>evil()</script>', sourceUrl:'javascript:alert(1)', prdUrl:'https://example.com/doc', binding:null};
const status = manager.requirementStatus(req,new Map(),'p');
const html = manager.renderRows([{requirement:req,status}],'','p',false)+manager.renderDetail(req,status,null,'p',null,false);
assert.ok(!html.includes('<img'));
assert.ok(!html.includes('<script>'));
assert.ok(!html.includes('href="javascript:'));
assert.ok(html.includes('&lt;img'));
assert.ok(html.includes('rel="noopener noreferrer"'));
assert.equal(manager.taskHref('a&evil=1','<x>'),'/?project=a%26evil%3D1&task=%3Cx%3E');
assert.equal(manager.taskAPI('hub','x/y','../task'),'/api/projects/x%2Fy/tasks/..%2Ftask');
""")

    def test_mapping_uses_names_instead_of_field_ids(self) -> None:
        self.run_js("""
assert.deepEqual(manager.suggestMapping([
 {key:'random1',name:'文本'}, {key:'random2',name:'所属版本'},
 {key:'random3',name:'对应同学'}, {key:'random4',name:'优先级'},
 {key:'random5',name:'PRD'}, {key:'random6',name:'需求说明'}
]), {title:'random1',version:'random2',priority:'random4',owner:'random3',description:'random6',prdUrl:'random5'});
assert.equal(manager.suggestMapping([{key:'not-title',name:'完成状态'}]).title,'');
""")

    def test_prd_column_and_detail_use_document_name_with_safe_fallback(self) -> None:
        self.run_js("""
const requirement={id:'r',title:'需求名称不应作为文档名',prdUrl:'https://example.com/prd',prdTitle:'原始文档 <说明> "完整标题"',binding:null};
const status=manager.requirementStatus(requirement,new Map(),'p');
const rows=item=>manager.renderRows([{requirement:item,status}],'','p',false);
const column=html=>html.match(/<td class="prd-cell">([\\s\\S]*?)<\\/td>/)[1];
const named=column(rows(requirement));
assert.ok(named.includes('原始文档 &lt;说明&gt; &quot;完整标题&quot; ↗'));
assert.ok(named.includes('title="原始文档 &lt;说明&gt; &quot;完整标题&quot;"'));
assert.ok(named.includes('target="_blank" rel="noopener noreferrer"'));
const detail=manager.renderDetail(requirement,status,null,'p',null,false);
assert.ok(detail.includes('原始文档 &lt;说明&gt; &quot;完整标题&quot; ↗'));
const fallback=column(rows({...requirement,prdTitle:'  '}));
assert.ok(fallback.includes('查看文档 ↗'));
assert.ok(!fallback.includes(requirement.title));
for(const prdUrl of ['', 'javascript:alert(1)']){
 const empty=column(rows({...requirement,prdUrl}));
 assert.ok(empty.includes('—'));
 assert.ok(!empty.includes('<a'));
}
""")

    def test_http_sends_token_only_after_bootstrap_and_preserves_error_status(self) -> None:
        self.run_js("""
const calls=[];
const request=manager.createHTTP(async(path,options)=>{calls.push({path,options});return {ok:true,status:200,json:async()=>({ok:true})};},()=> 'local-token');
await request('/api/task-manager/context',{unauthenticated:true});
await request('/api/task-manager/bind',{method:'POST',body:{taskId:'abc'}});
assert.equal(calls[0].options.headers['X-Requirement-Flow-Token'],undefined);
assert.equal(calls[1].options.headers['X-Requirement-Flow-Token'],'local-token');
assert.equal(calls[1].options.credentials,'same-origin');
assert.equal(JSON.parse(calls[1].options.body).taskId,'abc');
const bad=manager.createHTTP(async()=>({ok:false,status:409,json:async()=>({ok:false,error:'数据已变化'})}),()=> 'token');
await assert.rejects(bad('/state'),error=>error.status===409&&error.message==='数据已变化');
""")

    def test_late_project_state_cannot_overwrite_current_project(self) -> None:
        self.run_js("""
const first=deferred(), calls=[];
const controller=manager.createController(async path=>{
 calls.push(path);
 if(path.endsWith('context'))return {projects:[{id:'a'},{id:'b'}],mode:'hub',token:'x'};
 if(path.includes('state?project=a'))return first.promise;
 if(path.includes('state?project=b'))return {requirements:[{id:'b-row',projectId:'b',title:'B'}],revision:2};
 if(path==='/api/projects/b/tasks')return {tasks:[]};
 throw Error('Unexpected '+path);
});
const opening=controller.initialize('a');
await tick();
await controller.selectProject('b');
first.resolve({requirements:[{id:'a-row',projectId:'a',title:'A'}],revision:1});
await opening;
assert.equal(controller.model.projectId,'b');
assert.equal(controller.model.state.revision,2);
assert.deepEqual(controller.model.state.requirements.map(x=>x.id),['b-row']);
assert.ok(!calls.includes('/api/projects/a/tasks'));
""")

    def test_late_task_details_cannot_cross_project_boundaries(self) -> None:
        self.run_js("""
const detail=deferred();
const controller=manager.createController(async path=>{
 if(path.endsWith('context'))return {projects:[{id:'a'},{id:'b'}],mode:'hub',token:'x'};
 if(path.includes('state?project=a'))return {requirements:[{id:'a-row',binding:{projectId:'a',taskId:'task-a'}}]};
 if(path.includes('state?project=b'))return {requirements:[]};
 if(path==='/api/projects/a/tasks')return {tasks:[{id:'task-a',updatedAt:'now'}]};
 if(path==='/api/projects/a/tasks/task-a')return detail.promise;
 if(path==='/api/projects/b/tasks')return {tasks:[{id:'task-b'}]};
 throw Error('Unexpected '+path);
});
const opening=controller.initialize('a');
await tick();
await controller.selectProject('b');
detail.resolve({task:{id:'task-a',stage:'verify',verification:{approved:true}}});
await opening;
assert.equal(controller.model.projectId,'b');
assert.equal(controller.model.entries.size,0);
assert.deepEqual(controller.model.taskSummaries.map(x=>x.id),['task-b']);
assert.equal(controller.model.refreshingTasks,false);
""")

    def test_task_polling_is_read_only_bounded_and_caches_unchanged_details(self) -> None:
        self.run_js("""
let active=0,maximum=0,details=0;
const calls=[];
const requirements=Array.from({length:11},(_,i)=>({id:'r'+i,binding:{projectId:'p',taskId:'t'+i}}));
const controller=manager.createController(async(path,options)=>{
 calls.push({path,options});
 if(path.endsWith('context'))return {projects:[{id:'p'}],mode:'single',token:'x'};
 if(path.includes('state?'))return {requirements};
 if(path==='/api/tasks')return {tasks:requirements.map(r=>({id:r.binding.taskId,updatedAt:'fixed'}))};
 if(path.startsWith('/api/tasks/')){details++;active++;maximum=Math.max(maximum,active);await tick();active--;return {task:{id:path.split('/').pop(),stage:'verify',verification:{approved:false}}};}
 throw Error('Unexpected '+path);
},()=>{},()=> '2026-10-20T10:00:00Z');
await controller.initialize();
await controller.refreshTasks();
assert.equal(details,11);
assert.ok(maximum<=4);
assert.ok(maximum>1);
assert.ok(calls.every(call=>!call.options?.method||call.options.method==='GET'));
assert.ok(calls.every(call=>!call.path.includes('git-status')&&!call.path.includes('source/refresh')));
await controller.refreshTasks(true);
assert.equal(details,22);
""")

    def test_refresh_failure_keeps_binding_and_cached_acceptance_with_stale_indicator(self) -> None:
        self.run_js("""
let fail=false;
const controller=manager.createController(async path=>{
 if(path.endsWith('context'))return {projects:[{id:'p'}],mode:'single',token:'x'};
 if(path.includes('state?'))return {requirements:[{id:'r',binding:{projectId:'p',taskId:'t'}}]};
 if(path==='/api/tasks'){if(fail)throw Error('离线');return {tasks:[{id:'t'}]};}
 if(path==='/api/tasks/t')return {task:{id:'t',stage:'commit',verification:{approved:true}}};
 throw Error('Unexpected '+path);
});
await controller.initialize();
fail=true;await controller.refreshTasks(true);
const requirement=controller.model.state.requirements[0];
const status=manager.requirementStatus(requirement,controller.model.entries,'p');
assert.equal(requirement.binding.taskId,'t');
assert.equal(status.accepted,true);
assert.equal(status.stale,true);
assert.equal(status.blocked,false);
assert.equal(controller.model.taskError,'离线');
""")

    def test_bind_rejects_other_projects_and_preserves_state_on_failure(self) -> None:
        self.run_js("""
const calls=[];
const controller=manager.createController(async(path,options)=>{
 calls.push({path,options});
 if(path.endsWith('context'))return {projects:[{id:'p'}],mode:'single',token:'x'};
 if(path.includes('state?'))return {revision:4,requirements:[{id:'r',binding:null}]};
 if(path==='/api/tasks')return {tasks:[{id:'valid'}]};
 if(path.endsWith('/bind'))throw Error('暂时无法保存');
 throw Error('Unexpected '+path);
});
await controller.initialize();
await assert.rejects(controller.bind('r','foreign'),/当前项目/);
assert.ok(!calls.some(call=>call.path.endsWith('/bind')));
await assert.rejects(controller.bind('r','valid'),/无法保存/);
const bind=calls.find(call=>call.path.endsWith('/bind'));
assert.deepEqual(bind.options.body,{projectId:'p',requirementId:'r',taskId:'valid',revision:4});
assert.equal(controller.model.state.requirements[0].binding,null);
assert.equal(controller.model.busy,false);
assert.equal(controller.model.error,'暂时无法保存');
""")

    def test_missing_source_offers_keep_without_delete_or_unbind(self) -> None:
        self.run_js("""
const html=manager.renderChanges({requirements:[{id:'r',title:'仍在开发',binding:{projectId:'p',taskId:'t'}}],pendingChanges:[{id:'c',kind:'missing',requirementId:'r',incoming:null}]},false);
assert.ok(html.includes('保留本地需求'));
assert.ok(html.includes('data-action="ignore"'));
assert.ok(!html.includes('data-action="delete"'));
assert.ok(!html.includes('data-action="update"'));
assert.ok(!html.includes('data-action="new"'));
""")

    def test_successful_full_list_detects_deleted_task_even_when_detail_api_uses_400(self) -> None:
        self.run_js("""
let deleted=false,detailCalls=0;
const controller=manager.createController(async path=>{
 if(path.endsWith('context'))return {projects:[{id:'p'}],mode:'single',token:'x'};
 if(path.includes('state?'))return {requirements:[{id:'r',binding:{projectId:'p',taskId:'t'}}]};
 if(path==='/api/tasks')return {tasks:deleted?[]:[{id:'t'}]};
 if(path==='/api/tasks/t'){
   detailCalls++;
   if(deleted){const error=Error('任务不存在');error.status=400;throw error;}
   return {task:{id:'t',title:'原执行任务',stage:'commit',verification:{approved:true}}};
 }
 throw Error('Unexpected '+path);
});
await controller.initialize();
deleted=true;await controller.refreshTasks(true);
const requirement=controller.model.state.requirements[0];
const entry=controller.model.entries.get('t');
const status=manager.requirementStatus(requirement,controller.model.entries,'p');
assert.equal(status.repair,true);
assert.equal(status.progress,'执行任务未找到');
assert.equal(status.accepted,false);
assert.equal(requirement.binding.taskId,'t');
assert.equal(entry.task.title,'原执行任务');
assert.equal(detailCalls,1);
""")

    def test_malformed_task_list_does_not_mark_existing_tasks_as_deleted(self) -> None:
        self.run_js("""
let broken=false;
const controller=manager.createController(async path=>{
 if(path.endsWith('context'))return {projects:[{id:'p'}],mode:'single',token:'x'};
 if(path.includes('state?'))return {requirements:[{id:'r',binding:{projectId:'p',taskId:'t'}}]};
 if(path==='/api/tasks')return broken?{ok:true}:{tasks:[{id:'t'}]};
 if(path==='/api/tasks/t')return {task:{id:'t',stage:'execute',verification:{approved:false}}};
 throw Error('Unexpected '+path);
});
await controller.initialize();broken=true;await controller.refreshTasks(true);
const status=manager.requirementStatus(controller.model.state.requirements[0],controller.model.entries,'p');
assert.equal(status.repair,false);
assert.equal(status.stale,true);
assert.ok(controller.model.taskError.includes('返回不完整'));
""")

    def test_same_second_stage_and_active_job_changes_invalidate_detail_cache(self) -> None:
        self.run_js("""
let stage='commit',activeJob=null,detailCalls=0;
const controller=manager.createController(async path=>{
 if(path.endsWith('context'))return {projects:[{id:'p'}],mode:'single',token:'x'};
 if(path.includes('state?'))return {requirements:[{id:'r',binding:{projectId:'p',taskId:'t'}}]};
 if(path==='/api/tasks')return {tasks:[{id:'t',updatedAt:'2026-10-20T10:00:00Z',stage,activeJob}]};
 if(path==='/api/tasks/t'){detailCalls++;return {task:{id:'t',stage,activeJob,verification:{approved:stage==='commit'}}};}
 throw Error('Unexpected '+path);
},()=>{},()=> '2026-10-20T10:00:00Z');
await controller.initialize();
assert.equal(detailCalls,1);
stage='execute';await controller.refreshTasks();
assert.equal(detailCalls,2);
assert.equal(controller.model.entries.get('t').task.verification.approved,false);
activeJob='execution';await controller.refreshTasks();
assert.equal(detailCalls,3);
assert.equal(controller.model.entries.get('t').task.activeJob,'execution');
await controller.refreshTasks();assert.equal(detailCalls,3);
""")

    def test_same_second_bugfix_acceptance_refreshes_even_with_identical_summary(self) -> None:
        self.run_js("""
let bugfixStatus='verify',approved=false,detailCalls=0;
const summary={id:'t',updatedAt:'2026-10-20T10:00:00Z',stage:'bugfix',activeJob:null,executionPhase:'complete',committed:false,state:'attention'};
const controller=manager.createController(async path=>{
 if(path.endsWith('context'))return {projects:[{id:'p'}],mode:'single',token:'x'};
 if(path.includes('state?'))return {requirements:[{id:'r',binding:{projectId:'p',taskId:'t'}}]};
 if(path==='/api/tasks')return {tasks:[summary]};
 if(path==='/api/tasks/t'){detailCalls++;return {task:{id:'t',stage:'bugfix',bugfix:{status:bugfixStatus},verification:{approved},git:{committed:false}}};}
 throw Error('Unexpected '+path);
},()=>{},()=> '2026-10-20T10:00:00Z');
await controller.initialize();
const requirement=controller.model.state.requirements[0];
assert.equal(manager.requirementStatus(requirement,controller.model.entries,'p').progress,'待验收');
bugfixStatus='commit';approved=true;
await controller.refreshTasks();
const status=manager.requirementStatus(requirement,controller.model.entries,'p');
assert.equal(detailCalls,2);
assert.equal(status.progress,'待提交');
assert.equal(status.accepted,true);
assert.equal(status.attention,true);
""")

    def test_empty_version_is_valid_and_shown_in_unassigned(self) -> None:
        self.run_js("""
assert.equal(manager.sourceSettingsError({title:'name',version:''},{ownerFilter:'',defaultVersion:''}),'');
assert.ok(manager.sourceSettingsError({title:'',version:''},{ownerFilter:'',defaultVersion:''}));
assert.ok(manager.sourceSettingsError({title:'name',owner:''},{ownerFilter:'某人',defaultVersion:''}));
const state=manager.normalizeState({requirements:[{id:'r',title:'未排期需求',version:''}]},'p');
const view=manager.deriveView(state,new Map(),'p','','all','');
assert.equal(view.selected,manager.UNASSIGNED);
assert.equal(view.groups.unassigned[0].name,'未归属版本');
assert.equal(view.counts.total,1);
""")

    def test_recreated_source_record_can_match_original_requirement(self) -> None:
        self.run_js("""
const state={requirements:[{id:'old',title:'已有需求',binding:{projectId:'p',taskId:'t'}}],pendingChanges:[{id:'new-record',kind:'new',requirementId:'',incoming:{title:'已有需求'},candidates:[{id:'old',title:'已有需求'}]}]};
const html=manager.renderChanges(state,false);
assert.ok(html.includes('data-change-target="new-record"'));
assert.ok(html.includes('value="old"'));
assert.ok(html.includes('data-action="update"'));
assert.ok(html.includes('匹配原需求'));
assert.ok(html.includes('data-action="new"'));
const noCandidate=manager.renderChanges({...state,pendingChanges:[{...state.pendingChanges[0],candidates:[]}]},false);
assert.ok(!noCandidate.includes('data-action="update"'));
""")

    def test_unbinding_only_changes_local_relationship_and_keeps_task(self) -> None:
        self.run_js("""
let binding={projectId:'p',taskId:'t'};const mutations=[];
const controller=manager.createController(async(path,options)=>{
 if(options?.method==='POST')mutations.push({path,body:options.body});
 if(path.endsWith('context'))return {projects:[{id:'p'}],mode:'single',token:'x'};
 if(path.includes('state?'))return {revision:1,requirements:[{id:'r',binding}]};
 if(path==='/api/tasks')return {tasks:[{id:'t',title:'保留执行任务'}]};
 if(path==='/api/tasks/t')return {task:{id:'t',stage:'execute'}};
 if(path.endsWith('/bind')){binding=null;return {revision:2,requirements:[{id:'r',binding}]};}
 throw Error('Unexpected '+path);
});
await controller.initialize();
await controller.bind('r','');
assert.deepEqual(mutations,[{path:'/api/task-manager/bind',body:{projectId:'p',requirementId:'r',taskId:'',revision:1}}]);
assert.equal(controller.model.state.requirements[0].binding,null);
assert.equal(controller.model.taskSummaries[0].id,'t');
const status=manager.taskStatus({stage:'bugfix',bugfix:{status:'commit'},verification:{approved:true},git:{committed:false}});
assert.equal(status.progress,'待提交');
assert.equal(status.attention,true);
assert.equal(status.accepted,true);
assert.equal(status.next,'检查并提交修复');
""")

    def test_one_click_mount_updates_sources_and_tasks_with_busy_guard(self) -> None:
        self.run_js("""
const elements = new Map();
const element = id => {
 if (!elements.has(id)) elements.set(id, {id, value:'', innerHTML:'', textContent:'', hidden:false, disabled:false, open:false, handlers:{}, classes:new Set(),
  classList:{toggle(name,enabled){const classes=elements.get(id).classes;enabled?classes.add(name):classes.delete(name);}},
  setAttribute(name,value){this[name]=value;}, querySelector(){return null;}, querySelectorAll(){return [];},
  addEventListener(name,handler){this.handlers[name]=handler;}, showModal(){this.open=true;},close(){this.open=false;}});
 return elements.get(id);
};
const doc={hidden:false,getElementById:element,querySelectorAll:()=>[],addEventListener:()=>{}};
const sourceRead=deferred(), taskRead=deferred(), calls=[];
const old={id:'bound',projectId:'p',title:'原需求',version:'1.17.0',binding:{projectId:'p',taskId:'t'}};
const initial={revision:1,sources:[{id:'source',name:'飞书'}],requirements:[old],versionPrefs:{'1.17.0':'planned'},pendingChanges:[]};
const after={...initial,revision:2,requirements:[{...old,version:'1.18.0',title:'新需求'},...Array.from({length:14},(_,i)=>({id:'new-'+i,version:'1.18.0',title:'新增'+i}))],pendingChanges:[{id:'ambiguous',kind:'ambiguous',incoming:{title:'对应关系待定'}}]};
let taskCalls=0;
const win={document:doc, location:{href:'http://localhost/manager?project=p'},history:{replaceState:()=>{}},
 setInterval:()=>1,clearInterval:()=>{},addEventListener:()=>{},
 fetch:async(path,options)=>{
  const body=options.body&&JSON.parse(options.body);calls.push({path,body});let payload;
  if(path.endsWith('/context'))payload={projects:[{id:'p'},{id:'other'}],mode:'single',token:'local'};
  else if(path.includes('/state?'))payload=initial;
  else if(path==='/api/task-manager/source/update'){assert.deepEqual(body,{projectId:'p',sourceId:'source',revision:1});payload=await sourceRead.promise;}
  else if(path==='/api/tasks'){taskCalls++;payload=taskCalls===1?{tasks:[{id:'t'}]}:await taskRead.promise;}
  else if(path==='/api/tasks/t')payload={task:{id:'t',stage:'verify',verification:{approved:taskCalls>1}}};
  else throw Error('Unexpected '+path);
  return {ok:true,status:200,json:async()=>payload};
 }};
const controller=manager.mount(win);await tick();await tick();
assert.equal(controller.model.loading,false);assert.equal(element('refresh-sources').textContent,'一键更新飞书需求');
controller.model.filter='accepted';controller.model.search='旧筛选';controller.emit();
const clicking=element('refresh-sources').handlers.click();
assert.equal(controller.model.busy,true);assert.equal(element('refresh-sources').disabled,true);
assert.equal(element('project-select').disabled,true);assert.equal(element('refresh-sources').textContent,'正在更新飞书需求…');
await element('refresh-sources').handlers.click();
await controller.selectProject('other');
assert.equal(controller.model.projectId,'p');
await assert.rejects(controller.mutate('/api/task-manager/version',{version:'1.17.0',status:'archived'}),/仍在处理/);
sourceRead.resolve({state:after,updateSummary:{added:14,updated:1,retained:10,pending:1,versions:['1.18.0']}});
await tick();
assert.equal(controller.model.busy,true);assert.equal(controller.model.refreshingTasks,true);
assert.equal(element('refresh-tasks').disabled,true);
taskRead.resolve({tasks:[{id:'t'}]});await clicking;
assert.equal(controller.model.busy,false);assert.equal(controller.model.selectedVersion,'1.18.0');
assert.deepEqual(controller.model.state.versionPrefs,{'1.17.0':'planned'});
assert.equal(controller.model.state.requirements[0].binding.taskId,'t');
assert.equal(controller.model.entries.get('t').task.verification.approved,true);
assert.equal(controller.model.filter,'all');assert.equal(element('search').value,'');
assert.equal(element('notice').hidden,false);assert.equal(element('notice').classes.has('error'),false);
assert.match(element('notice').textContent,/新增 14 条，更新 1 条，保留 10 条，待确认 1 条/);
assert.equal(element('source-changes').hidden,false);assert.ok(element('source-changes').innerHTML.includes('加入为新需求'));
assert.equal(element('refresh-sources').disabled,false);assert.equal(element('refresh-sources').textContent,'一键更新飞书需求');
assert.equal(calls.filter(call=>call.path==='/api/task-manager/source/update').length,1);
assert.ok(!calls.some(call=>call.path.includes('source/refresh')||call.path.endsWith('/version')));
""")

    def test_one_click_partial_failure_continues_and_retry_uses_latest_revision(self) -> None:
        self.run_js("""
const calls=[], sources=[{id:'a',name:'来源 A'},{id:'b',name:'来源 B'},{id:'c',name:'来源 C'}];
let state={revision:1,sources,requirements:[{id:'old',version:'1.17.0'}],pendingChanges:[],versionPrefs:{'1.17.0':'archived'}}, retry=false;
const controller=manager.createController(async(path,options)=>{
 if(path.endsWith('/context'))return {projects:[{id:'p'}],mode:'single'};
 if(path.includes('/state?'))return state;
 if(path==='/api/tasks')return {tasks:[]};
 if(path==='/api/task-manager/source/update'){
  const {sourceId,revision}=options.body;calls.push({sourceId,revision});assert.equal(revision,state.revision);
  if(sourceId==='b'&&!retry)throw Error('没有读取权限');
  const existing=state.requirements.some(item=>item.id===sourceId);
  state={...state,revision:state.revision+1,requirements:existing?state.requirements:[...state.requirements,{id:sourceId,version:sourceId==='c'?'1.18.0':'1.9.0'}]};
  return {state,updateSummary:{added:existing?0:1,updated:0,retained:0,pending:0,versions:[sourceId==='c'?'1.18.0':'1.9.0']}};
 }
 throw Error('Unexpected '+path);
});
await controller.initialize();const first=await controller.updateSources();
assert.equal(first.succeeded,2);assert.equal(first.failures.length,1);assert.equal(first.added,2);
assert.match(controller.model.error,/2 个来源成功，1 个来源失败/);assert.match(controller.model.error,/来源 B：没有读取权限/);
assert.deepEqual(calls,[{sourceId:'a',revision:1},{sourceId:'b',revision:2},{sourceId:'c',revision:2}]);
assert.equal(controller.model.selectedVersion,'1.18.0');assert.equal(controller.model.busy,false);
retry=true;const second=await controller.updateSources();
assert.equal(second.added,1);assert.equal(second.failures.length,0);assert.equal(controller.model.error,'');
assert.match(controller.model.notice,/更新完成/);assert.deepEqual(state.requirements.map(x=>x.id),['old','a','c','b']);
assert.deepEqual(state.versionPrefs,{'1.17.0':'archived'});
""")

    def test_one_click_conflict_reads_latest_state_before_next_source(self) -> None:
        self.run_js("""
let stateReads=0, taskReads=0;const revisions=[];
const sources=[{id:'a'},{id:'b'}], requirements=[{id:'old',version:'1.17.0'}];
const controller=manager.createController(async(path,options)=>{
 if(path.endsWith('/context'))return {projects:[{id:'p'}]};
 if(path.includes('/state?')){stateReads++;return {revision:stateReads===1?1:9,sources,requirements};}
 if(path==='/api/tasks'){taskReads++;return {tasks:[]};}
 if(path.endsWith('/source/update')){
  revisions.push(options.body.revision);
  if(options.body.sourceId==='a'){const error=Error('数据已变化');error.status=409;throw error;}
  return {state:{revision:10,sources,requirements},updateSummary:{added:0,updated:0,retained:0,pending:0,versions:['1.17.0']}};
 }
 throw Error('Unexpected '+path);
});
await controller.initialize();const result=await controller.updateSources();
assert.deepEqual(revisions,[1,9]);assert.equal(result.succeeded,1);assert.equal(result.failures.length,1);
assert.equal(controller.model.state.revision,10);assert.equal(taskReads,2);
""")

    def test_one_click_old_server_explains_required_reload_and_keeps_local_data(self) -> None:
        self.run_js("""
const original={revision:1,sources:[{id:'a'}],requirements:[{id:'old',version:'1.17.0',binding:{projectId:'p',taskId:'t'}}]};
let sourceMissing=false;
const controller=manager.createController(async path=>{
 if(path.endsWith('/context'))return {projects:[{id:'p'}]};
 if(path.includes('/state?'))return original;
 if(path==='/api/tasks')return {tasks:[{id:'t'}]};
 if(path==='/api/tasks/t')return {task:{id:'t'}};
 if(path.endsWith('/source/update')){const error=Error(sourceMissing?'来源不存在。':'未知管理器接口');error.status=sourceMissing?404:400;throw error;}
 throw Error('Unexpected '+path);
});
await controller.initialize();await controller.updateSources();
assert.match(controller.model.error,/后台任务结束后重启本机服务/);
assert.deepEqual(controller.model.state.requirements,original.requirements);
assert.equal(controller.model.busy,false);
sourceMissing=true;await controller.updateSources();
assert.match(controller.model.error,/来源不存在/);assert.ok(!controller.model.error.includes('重启本机服务'));
""")

    def test_version_selection_compares_numeric_segments_and_preserves_named_versions(self) -> None:
        self.run_js("""
const requirements=['1.9.0','1.18.0','2.0','2.0.0','春季','秋季'].map(version=>({version}));
assert.equal(manager.updatedVersion(['1.9.0','1.18.0'],'1.9.0',requirements),'1.18.0');
assert.equal(manager.updatedVersion(['2.0','2.0.0'],'2.0.0',requirements),'2.0.0');
assert.equal(manager.updatedVersion(['春季','秋季'],'春季',requirements),'春季');
assert.equal(manager.updatedVersion(['春季','秋季'],'1.18.0',requirements),'1.18.0');
assert.equal(manager.updatedVersion(['秋季'],'1.18.0',requirements),'秋季');
assert.equal(manager.updatedVersion(['99.0'],'1.18.0',requirements),'1.18.0');
assert.equal(manager.updatedVersion([],'1.18.0',requirements),'1.18.0');
""")

    def test_new_task_links_only_identify_unbound_requirements_and_escape_content(self) -> None:
        self.run_js("""
assert.equal(manager.newTaskHref('', 'req'),'');assert.equal(manager.newTaskHref('p',''),'');
assert.equal(manager.newTaskHref('p&other=1','id/<script>'),'/?project=p%26other%3D1&newRequirement=id%2F%3Cscript%3E');
const requirement={id:'r" onclick="bad()',title:'<script>private title</script>',version:'1.18.0',prdUrl:'https://doc.example/private',sourceUrl:'https://table.example/base',binding:null};
const status=manager.requirementStatus(requirement,new Map(),'p');
const rows=manager.renderRows([{requirement,status}],'','p',false);
const detail=manager.renderDetail(requirement,status,null,'p',null,false);
for(const html of [rows,detail]){
 assert.ok(html.includes('>新建任务</a>'));assert.ok(html.includes('关联已有任务'));
 assert.ok(html.includes('data-new-task="r&quot; onclick=&quot;bad()"'));
 assert.ok(!html.includes('<script>'));
 const href=html.match(/href="([^\"]+)" data-new-task=/)[1];
 assert.ok(href.includes('newRequirement='));assert.ok(!href.includes('private'));assert.ok(!href.includes('table.example'));
}
const disabled=manager.renderRows([{requirement,status}],'','p',true)+manager.renderDetail(requirement,status,null,'p',null,true);
assert.ok(disabled.includes('aria-disabled="true">新建任务</span>'));
assert.ok(!disabled.includes('data-new-task='));assert.ok(!disabled.includes('newRequirement='));
const bound={...requirement,binding:{projectId:'p',taskId:'missing'}};
const repair=manager.requirementStatus(bound,new Map([['missing',{missing:true}]]),'p');
for(const html of [manager.renderRows([{requirement:bound,status:repair}],'','p',false),manager.renderDetail(bound,repair,null,'p',null,false)]){
 assert.ok(!html.includes('data-new-task='));assert.ok(!html.includes('>新建任务'));
}
const missingId={...requirement,id:''};
assert.ok(!manager.renderRows([{requirement:missingId,status}],'','p',false).includes('data-new-task='));
""")

    def test_new_task_navigator_prefers_requirement_draft_then_project_and_reuses_fallback(self) -> None:
        self.run_js("""
const opened=[],messages=[];let channel,peers=[
 {tabId:'legacy',projectId:'p',taskId:'r',lastActive:9999},
 {tabId:'other',projectId:'other',requirementId:'r',lastActive:1000},
 {tabId:'same',projectId:'p',requirementId:'',lastActive:100},
 {tabId:'exact',projectId:'p',requirementId:'r',lastActive:1}
];
class Channel {
 constructor(){channel=this;}
 postMessage(data){
  messages.push(data);
  if(data.type==='discover')for(const peer of peers)queueMicrotask(()=>this.onmessage({data:{...peer,type:'available',requestId:data.requestId}}));
  if(data.type==='open')queueMicrotask(()=>this.onmessage({data:{type:'opened',requestId:data.requestId,tabId:data.tabId,focused:true}}));
 }
 close(){}
}
const win={BroadcastChannel:Channel,setTimeout:(fn,delay)=>setTimeout(fn,delay===350?0:delay),clearTimeout,
 open(href,name){const result={location:{href},closed:false,focus(){}};opened.push({result,name});return result;}};
const navigator=manager.createTaskNavigator(win);
await assert.rejects(navigator.openNew('p',''),/需求链接不完整/);
assert.equal(messages.length,0);
const first=navigator.openNew('p','r');await assert.rejects(navigator.openNew('p','another'),/正在定位/);await first;
assert.equal(messages.filter(x=>x.type==='open')[0].tabId,'exact');assert.equal(opened.length,0);
peers=peers.filter(peer=>peer.tabId!=='exact');await navigator.openNew('p','next');
assert.equal(messages.filter(x=>x.type==='open')[1].tabId,'same');
peers=[peers[0]];await navigator.openNew('p','new');
assert.equal(opened.length,1);assert.equal(opened[0].result.location.href,'/?project=p&newRequirement=new');
peers=[];await navigator.openNew('p','another');
assert.equal(opened.length,1);assert.equal(opened[0].result.location.href,'/?project=p&newRequirement=another');
await navigator.open('p','existing');assert.equal(opened.length,1);
assert.equal(opened[0].result.location.href,'/?project=p&task=existing');
navigator.close();
""")

    def test_new_task_click_uses_navigation_keeps_modifier_links_and_blocks_stale_or_busy_actions(self) -> None:
        self.run_js("""
const elements=new Map(),handlers={},windows=[],calls=[];
const element=id=>{
 if(!elements.has(id))elements.set(id,{id,value:'',innerHTML:'',textContent:'',hidden:false,open:false,handlers:{},classList:{toggle(){}},
  setAttribute(){},querySelector(){return null;},querySelectorAll(){return [];},addEventListener(name,fn){this.handlers[name]=fn;}});
 return elements.get(id);
};
const doc={hidden:false,getElementById:element,querySelectorAll:()=>[],addEventListener(name,fn){handlers[name]=fn;}};
const win={document:doc,location:{href:'http://local/manager'},history:{replaceState(){}},setInterval:()=>1,clearInterval(){},addEventListener(){},
 open(href,name){const child={location:{href},closed:false,focus(){}};windows.push(child);return child;},
 async fetch(path,options){
  calls.push({path,options});let result;
  if(path.endsWith('/context'))result={projects:[{id:'p'}],mode:'single'};
  else if(path.includes('/state?'))result={sources:[{id:'s'}],requirements:[{id:'req',version:'1.18.0',title:'只在接收页读取',binding:null}]};
  else if(path==='/api/tasks')result={tasks:[]};
  else throw Error('Unexpected '+path);
  return {ok:true,status:200,json:async()=>result};
 }};
const controller=manager.mount(win);await tick();await tick();
const link={dataset:{newTask:'req'}};
const event=(overrides={})=>({target:{closest:selector=>selector==='a[data-new-task]'?link:null},button:0,prevented:false,preventDefault(){this.prevented=true;},...overrides});
const modified=event({metaKey:true});await handlers.click(modified);
assert.equal(modified.prevented,false);assert.equal(windows.length,0);
controller.model.busy=true;const busy=event();await handlers.click(busy);
assert.equal(busy.prevented,true);assert.equal(windows.length,0);controller.model.busy=false;
const plain=event();await handlers.click(plain);
assert.equal(plain.prevented,true);assert.equal(windows.length,1);assert.equal(windows[0].location.href,'/?project=p&newRequirement=req');
await handlers.click(event());assert.equal(windows.length,1);
controller.model.state.requirements[0].binding={projectId:'p',taskId:'task'};
const stale=event();await handlers.click(stale);assert.equal(stale.prevented,true);assert.equal(windows.length,1);
assert.match(controller.model.error,/重新选择未关联/);
assert.ok(calls.every(call=>call.options.method==='GET'));
""")

    def test_binding_notification_reads_authoritative_state_and_focus_recovers_missed_events(self) -> None:
        self.run_js("""
const elements=new Map(),docHandlers={},winHandlers={},calls=[];let channel,poll;
const element=id=>{
 if(!elements.has(id))elements.set(id,{id,value:'',innerHTML:'',textContent:'',hidden:false,open:false,handlers:{},classList:{toggle(){}},
  setAttribute(){},querySelector(){return null;},querySelectorAll(){return [];},addEventListener(name,fn){this.handlers[name]=fn;}});
 return elements.get(id);
};
let state={revision:1,sources:[{id:'s'}],requirements:[{id:'req',version:'1.18.0',title:'我的需求',owner:'张岚',binding:null}],pendingChanges:[]};
const doc={hidden:false,getElementById:element,querySelectorAll:()=>[],addEventListener(name,fn){docHandlers[name]=fn;}};
const win={document:doc,location:{href:'http://local/manager'},history:{replaceState(){}},setInterval(fn){poll=fn;return 1;},clearInterval(){},addEventListener(name,fn){winHandlers[name]=fn;},
 BroadcastChannel:class {constructor(){channel=this;}postMessage(){}close(){}},
 async fetch(path,options){
  calls.push({path,options});let result;
  if(path.endsWith('/context'))result={projects:[{id:'p'}],mode:'single'};
  else if(path.includes('/state?'))result=state;
  else if(path==='/api/tasks')result={tasks:state.requirements[0].binding?[{id:state.requirements[0].binding.taskId}]:[]};
  else if(path.startsWith('/api/tasks/'))result={task:{id:path.split('/').pop(),stage:'input'}};
  else throw Error('Unexpected '+path);
  return {ok:true,status:200,json:async()=>result};
 }};
const controller=manager.mount(win);await tick();await tick();
controller.model.search='我的';controller.model.selectedRequirement='req';controller.emit();
const before=calls.length;
channel.onmessage({data:{type:'binding-updated',projectId:'other',requirementId:'req',taskId:'untrusted'}});
await tick();assert.equal(calls.length,before);
state={...state,revision:2,requirements:[{...state.requirements[0],binding:{projectId:'p',taskId:'server-task'}}]};
channel.onmessage({data:{type:'binding-updated',projectId:'p',requirementId:'forged',taskId:'untrusted'}});
await tick();await tick();
assert.equal(controller.model.state.requirements[0].binding.taskId,'server-task');
assert.ok(element('requirement-list').innerHTML.includes('data-open-task="server-task"'));
assert.ok(!element('requirement-list').innerHTML.includes('data-new-task='));
assert.ok(element('detail-panel').innerHTML.includes('data-open-task="server-task"'));
assert.equal(controller.model.search,'我的');assert.equal(controller.model.selectedVersion,'1.18.0');assert.equal(controller.model.selectedRequirement,'req');
const stateReads=()=>calls.filter(call=>call.path.includes('/state?')).length;
const readCount=stateReads();controller.model.busy=true;
state={...state,revision:3,requirements:[{...state.requirements[0],title:'我的需求已更新'}]};
channel.onmessage({data:{type:'binding-updated',projectId:'p'}});await tick();
assert.equal(stateReads(),readCount);
controller.model.busy=false;winHandlers.focus();await tick();await tick();
assert.equal(controller.model.state.revision,3);assert.ok(element('requirement-list').innerHTML.includes('我的需求已更新'));
doc.hidden=true;poll();winHandlers.focus();docHandlers.visibilitychange();await tick();
assert.equal(stateReads(),readCount+1);
doc.hidden=false;docHandlers.visibilitychange();await tick();await tick();
assert.equal(stateReads(),readCount+2);
poll();await tick();await tick();assert.equal(stateReads(),readCount+3);
assert.ok(calls.every(call=>call.options.method==='GET'));
assert.ok(!calls.some(call=>call.path.includes('/source/')));
""")

    def test_local_state_refresh_preserves_view_and_cached_data_on_failure(self) -> None:
        self.run_js("""
let fail='',taskReads=0;
const initial={revision:1,sources:[{id:'s'}],requirements:[{id:'r',version:'1.18.0',title:'需求',binding:{projectId:'p',taskId:'t'}}],pendingChanges:[]};
const calls=[];
const controller=manager.createController(async(path,options)=>{
 calls.push({path,options});
 if(path.endsWith('/context'))return {projects:[{id:'p'}]};
 if(path.includes('/state?')){if(fail==='offline')throw Error('离线');if(fail==='malformed')return {};return initial;}
 if(path==='/api/tasks'){taskReads++;return {tasks:[{id:'t'}]};}
 if(path==='/api/tasks/t')return {task:{id:'t',stage:'input'}};
 throw Error('Unexpected '+path);
});
await controller.initialize();
Object.assign(controller.model,{selectedVersion:'1.18.0',selectedRequirement:'r',search:'需求',filter:'unlinked'});
for(const mode of ['offline','malformed']){
 fail=mode;await controller.refreshState();
 assert.deepEqual(controller.model.state.requirements,initial.requirements);assert.ok(controller.model.stateError);
 assert.equal(controller.model.search,'需求');assert.equal(controller.model.filter,'unlinked');
 assert.equal(controller.model.selectedVersion,'1.18.0');assert.equal(controller.model.selectedRequirement,'r');
}
fail='';await controller.refreshState();assert.equal(controller.model.stateError,'');assert.equal(taskReads,4);
assert.ok(calls.every(call=>!call.options?.method||call.options.method==='GET'));
""")

    def test_local_state_refresh_cannot_overwrite_mutation_and_coalesces_same_read(self) -> None:
        self.run_js("""
const read=deferred(),write=deferred();let stateReads=0;
const state={revision:1,sources:[{id:'s'}],requirements:[{id:'r',version:'1.18.0',binding:null}]};
const changed={...state,revision:3,requirements:[{...state.requirements[0],binding:{projectId:'p',taskId:'new'}}]};
const controller=manager.createController(async(path,options)=>{
 if(path.endsWith('/context'))return {projects:[{id:'p'}]};
 if(path.includes('/state?')){stateReads++;return stateReads===1?state:read.promise;}
 if(path==='/api/tasks')return {tasks:[]};
 if(path.endsWith('/version'))return write.promise;
 throw Error('Unexpected '+path);
});
await controller.initialize();
const first=controller.refreshState(),duplicate=controller.refreshState();assert.equal(stateReads,2);
const mutation=controller.mutate('/api/task-manager/version',{version:'1.18.0',status:'current'});
await controller.refreshState();assert.equal(stateReads,2);
read.resolve({...state,revision:2});await first;await duplicate;
assert.equal(controller.model.state.revision,1);assert.equal(controller.model.refreshingState,false);
write.resolve(changed);await mutation;
assert.equal(controller.model.state.revision,3);assert.equal(controller.model.state.requirements[0].binding.taskId,'new');
""")

    def test_late_local_state_refresh_cannot_cross_projects(self) -> None:
        self.run_js("""
const oldRead=deferred();let reads=0;
const controller=manager.createController(async path=>{
 if(path.endsWith('/context'))return {projects:[{id:'a'},{id:'b'}],mode:'hub'};
 if(path.includes('state?project=a')){reads++;return reads===1?{revision:1,sources:[],requirements:[{id:'a'}]}:oldRead.promise;}
 if(path.includes('state?project=b'))return {revision:9,sources:[],requirements:[{id:'b'}]};
 if(path.endsWith('/tasks'))return {tasks:[]};
 throw Error('Unexpected '+path);
});
await controller.initialize('a');const pending=controller.refreshState();await controller.selectProject('b');
oldRead.resolve({revision:2,sources:[],requirements:[{id:'old-a'}]});await pending;
assert.equal(controller.model.projectId,'b');assert.equal(controller.model.state.revision,9);
assert.deepEqual(controller.model.state.requirements.map(item=>item.id),['b']);assert.equal(controller.model.refreshingState,false);
""")

    def test_binding_refresh_supersedes_task_poll_started_before_new_binding(self) -> None:
        self.run_js("""
const oldTasks=deferred();let stateReads=0,taskReads=0;
const old={revision:1,sources:[],requirements:[{id:'r',binding:null}]};
const controller=manager.createController(async path=>{
 if(path.endsWith('/context'))return {projects:[{id:'p'}]};
 if(path.includes('/state?')){stateReads++;return stateReads===1?old:{...old,revision:2,requirements:[{id:'r',binding:{projectId:'p',taskId:'t'}}]};}
 if(path==='/api/tasks'){taskReads++;return taskReads===1?{tasks:[]}:taskReads===2?oldTasks.promise:{tasks:[{id:'t'}]};}
 if(path==='/api/tasks/t')return {task:{id:'t',stage:'input'}};
 throw Error('Unexpected '+path);
});
await controller.initialize();const older=controller.refreshTasks();await controller.refreshState();
assert.equal(controller.model.entries.get('t').task.id,'t');
oldTasks.resolve({tasks:[]});await older;
assert.equal(controller.model.entries.get('t').missing,false);assert.equal(controller.model.refreshingTasks,false);
""")

    def test_binding_notification_refresh_can_supersede_an_older_state_read(self) -> None:
        self.run_js("""
const older=deferred();let reads=0;
const base={revision:1,sources:[],requirements:[{id:'r',binding:null}]};
const controller=manager.createController(async path=>{
 if(path.endsWith('/context'))return {projects:[{id:'p'}]};
 if(path.includes('/state?')){reads++;return reads===1?base:reads===2?older.promise:{...base,revision:3,requirements:[{id:'r',binding:{projectId:'p',taskId:'t'}}]};}
 if(path==='/api/tasks')return {tasks:[{id:'t'}]};
 if(path==='/api/tasks/t')return {task:{id:'t',stage:'input'}};
 throw Error('Unexpected '+path);
});
await controller.initialize();const pending=controller.refreshState();await controller.refreshState(true);
assert.equal(reads,3);assert.equal(controller.model.state.requirements[0].binding.taskId,'t');
older.resolve({...base,revision:2});await pending;
assert.equal(controller.model.state.revision,3);assert.equal(controller.model.state.requirements[0].binding.taskId,'t');
assert.equal(controller.model.refreshingState,false);
""")

    def test_native_focus_mount_is_opt_in_and_posts_exact_url_with_root_token(self) -> None:
        self.run_js("""
for(const enabled of [false,true]){
 const elements=new Map(),handlers={},calls=[],messages=[];
 const requirementId='a1d56789-1234-4123-8123-123456789abc';
 const focusUrl='http://127.0.0.1:4318/?project=p&newRequirement='+requirementId+'#dc-focus=00000000-0000-4000-8000-000000000001';
 let denied=false;
 const element=id=>{
  if(!elements.has(id))elements.set(id,{id,value:'',innerHTML:'',textContent:'',hidden:false,open:false,handlers:{},classList:{toggle(){}},
   setAttribute(){},querySelector(){return null;},querySelectorAll(){return [];},addEventListener(name,fn){this.handlers[name]=fn;}});
  return elements.get(id);
 };
 const doc={hidden:false,getElementById:element,querySelectorAll:()=>[],addEventListener(name,fn){handlers[name]=fn;}};
 const win={document:doc,location:{href:'http://127.0.0.1:4318/manager'},history:{replaceState(){}},setInterval:()=>1,clearInterval(){},addEventListener(){},
  setTimeout:(fn,delay)=>setTimeout(fn,delay===350?0:delay),clearTimeout,
  open(){throw Error('Existing page must not be duplicated');},
  BroadcastChannel:class {
   postMessage(data){messages.push(data);queueMicrotask(()=>{
    if(data.type==='discover')this.onmessage({data:{type:'available',requestId:data.requestId,tabId:'existing',projectId:'p',requirementId}});
    if(data.type==='open')this.onmessage({data:{type:'opened',requestId:data.requestId,tabId:'existing',focused:false,focusUrl}});
   });}
   close(){}
  },
  async fetch(path,options){
   calls.push({path,options});let result;
   if(path.endsWith('/context'))result={projects:[{id:'p'}],mode:'single',token:'root-control-token',nativeBrowserFocus:enabled};
   else if(path.includes('/state?'))result={sources:[{id:'s'}],requirements:[{id:requirementId,version:'1.18.0',title:'需求',binding:null}]};
   else if(path==='/api/tasks')result={tasks:[]};
   else if(path==='/api/task-manager/browser/focus'){
    if(denied)return {ok:false,status:403,json:async()=>({error:'macOS未授权控制Google Chrome'})};
    result={ok:true,focused:true};
   }else throw Error('Unexpected '+path);
   return {ok:true,status:200,json:async()=>result};
  }};
 const controller=manager.mount(win);await tick();await tick();
 const link={dataset:{newTask:requirementId}};
 const click=()=>handlers.click({target:{closest:selector=>selector==='a[data-new-task]'?link:null},button:0,preventDefault(){}});
 await click();
 const focusCalls=calls.filter(call=>call.path==='/api/task-manager/browser/focus');
 assert.equal(focusCalls.length,enabled?1:0);
 assert.equal(messages.find(message=>message.type==='open').nativeFocus,enabled?true:undefined);
 if(enabled){
  assert.equal(focusCalls[0].options.method,'POST');assert.equal(focusCalls[0].options.headers['X-Requirement-Flow-Token'],'root-control-token');
  assert.deepEqual(JSON.parse(focusCalls[0].options.body),{projectId:'p',href:focusUrl});
  assert.equal(controller.model.error,'');assert.equal(controller.model.notice,'');
  denied=true;await click();
  assert.match(controller.model.error,/新建任务已在原标签页打开，但未能切到前台：macOS未授权/);
  assert.equal(messages.filter(message=>message.type==='open').length,2);
 }else assert.match(controller.model.notice,/已在原标签页打开/);
 assert.ok(calls.filter(call=>call.options.method==='POST').every(call=>call.path==='/api/task-manager/browser/focus'));
}
""")


if __name__ == "__main__":
    unittest.main()
