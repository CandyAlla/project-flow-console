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
class ManagerAutoBindingTests(unittest.TestCase):
    def run_case(self, body):
        source = (ROOT / "app.js").read_text()
        parts = [re.search(rf"^  const {name} = .*?^  [\}}\]];", source, re.M | re.S).group()
                 for name in ("defaultUi", "taskViewKeys", "stages")]
        parts.extend(re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", source, re.M | re.S).group()
                     for name in (
                         "taskViewSnapshot", "uiStorageKey", "loadUi", "saveUi", "activateTaskView", "setTask",
                         "findManagerCreatedTask", "renderManagerBindingNotice", "persistManagerBinding",
                         "managerBindingRequest", "managerBindingState", "attemptManagerBinding",
                         "completeManagerTaskCreation", "verifyManagerCreationSource", "retryManagerBinding", "startDiscussion", "withAction", "escapeHTML",
                     ))
        script = r"""
const assert=require('node:assert/strict');
const UI_KEY_BASE='manager-auto-bind-test',HUB_PROJECT_KEY='project';
const requirementId='b1d56789-1234-4123-8123-123456789abc';
const createdId='a1d56789-1234-4123-8123-123456789abc',otherId='c1d56789-1234-4123-8123-123456789abc';
let currentProjectId='pawdoku',projectSelectionVersion=0,hubMode=true,hubToken='root-token',token='worker-token';
let task=null,health={ok:true,project:{id:'pawdoku',defaultBaseBranch:'main'}},busy=false;
let selectedFile=null,selectedPlanFile=null,createDelay=null,bindDelay=null,createStarted=null,bindStarted=null,stateDelay=null,stateStarted=null;
let scenario='',createCount=0,bindCount=0,renderCount=0;
const calls=[],messages=[],toasts=[],opened=[],replaced=[],storage=new Map();
const localStorage={getItem:key=>storage.get(key)||null,setItem:(key,value)=>storage.set(key,value)};
const window={history:{replaceState(a,b,url){replaced.push(url);}},
 BroadcastChannel:class {postMessage(data){messages.push(data);} close(){}}};
const render=()=>{renderCount++;saveUi();},schedulePoll=()=>{},upsertTaskSummary=()=>{};
const activeFlowStageId=()=>task?.stage||'input',captureVisibleFields=()=>saveUi();
const showToast=(...args)=>toasts.push(args),callout=(html,tone)=>`<aside class="${tone}">${html}</aside>`;
const parseSourceUrls=value=>{if(!value)throw Error('empty link');return value.split('\n');};
const newSourceReadingOptions=()=>({reader:'manual_import',attachmentPolicy:'optional'});
const fileBase64=async()=>Buffer.from('synthetic contents').toString('base64');
const openTaskFromManager=async target=>{opened.push(target);};
const makeState=project=>({ok:true,projectId:project,revision:10,requirements:[{
 id:requirementId,projectId:project,binding:null
}]});
const states=new Map(['pawdoku','arrows'].map(project=>[project,makeState(project)]));
const reply=(status,payload)=>({ok:status>=200&&status<300,status,json:async()=>structuredClone(payload)});
const create=async(projectId,path,body)=>{
 createCount++;calls.push({kind:'create',projectId,path,body});
 createStarted?.();if(createDelay)await createDelay;
 if(scenario==='create-fails')throw Error('create failed');
 return {task:{id:createdId,title:body.title,stage:'discuss',source:{reader:'manual_import'}}};
};
const apiForProject=async(projectId,path,options)=>create(projectId,path,JSON.parse(options.body));
const post=async(path,body)=>create(currentProjectId||health.project.id,path,body);
const fetch=async(path,options)=>{
 const method=options.method||'GET';
 const body=options.body?JSON.parse(options.body):null;
 const projectId=body?.projectId||new URLSearchParams(path.split('?')[1]).get('project');
 calls.push({kind:method==='GET'?'state':'bind',path,method,projectId,body,token:options.headers['X-Requirement-Flow-Token']});
 const state=states.get(projectId);
 if(method==='GET'){
   stateStarted?.();if(stateDelay)await stateDelay;
   if(scenario==='read-fails')return reply(503,{ok:false,error:'read unavailable'});
   return reply(200,state);
 }
 assert.equal(path,'/api/task-manager/bind');bindCount++;
 const stored=JSON.parse(storage.get(uiStorageKey(hubMode?projectId:'')));
 assert.equal(stored.taskViews[createdId].managerBindingPending.taskId,createdId,'persist before sending bind');
 assert.ok(Number.isInteger(body.revision));
 bindStarted?.();if(bindDelay)await bindDelay;
 if(scenario==='bind-fails')return reply(503,{ok:false,error:'bind unavailable'});
 if(scenario==='stale-once'&&bindCount===1){state.revision++;return reply(409,{ok:false,error:'revision changed'});}
 if(scenario==='always-stale'){state.revision++;return reply(409,{ok:false,error:'revision changed again'});}
 if(scenario==='conflict-once'&&bindCount===1){state.requirements[0].binding={projectId,taskId:otherId};state.revision++;return reply(409,{ok:false,error:'someone linked another task'});}
 assert.equal(body.revision,state.revision);
 assert.equal(state.requirements[0].binding,null,'must never overwrite binding');
 state.requirements[0].binding={projectId,taskId:body.taskId};state.revision++;
 if(scenario==='lost-response')throw Error('connection lost after committed bind');
 return reply(200,state);
};
""" + "\n".join(parts) + r"""
let ui={...structuredClone(defaultUi),managerRequirementId:requirementId,title:'manager requirement',
 sourceUrl:'https://example.feishu.cn/docx/prd',taskViews:{__new__:{...structuredClone(defaultUi),title:'ordinary untouched'}}};
saveUi();
const target=()=>({projectId:'pawdoku',requirementId});
const persisted=()=>JSON.parse(storage.get(uiStorageKey('pawdoku')));
(async()=>{
""" + body + r"""
console.log(JSON.stringify({ok:true}));
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
        completed = subprocess.run([NODE, "-e", script], text=True, capture_output=True, timeout=10)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout), {"ok": True})

    def test_actual_creation_branches_bind_real_created_id_and_preserve_drafts(self):
        setups = [
            "", "ui.workflowMode='quick';ui.sourceType='paste';ui.sourceText='change one value';",
            "ui.sourceType='paste';ui.sourceText='full requirement';",
            "ui.sourceType='file';selectedFile={name:'prd.md',size:40};",
            "ui.intakeMode='existing_requirement';ui.existingDocumentPath='/safe/req.md';ui.existingWorktreePath='/safe/worktree';",
            "ui.intakeMode='existing_requirement';ui.existingRequirementSource='paste';ui.existingDocumentText='full doc';ui.existingWorktreePath='/safe/worktree';",
            "ui.intakeMode='existing_plan';selectedPlanFile={name:'plan.md',size:40};ui.existingWorktreePath='/safe/worktree';",
        ]
        for setup in setups:
            with self.subTest(setup=setup):
                self.run_case(setup + r"""
await startDiscussion();
assert.equal(createCount,1);assert.equal(bindCount,1);assert.equal(task.id,createdId);
assert.equal(ui.managerBindingPending,null);assert.equal(ui.managerRequirementId,'');
assert.equal(states.get('pawdoku').requirements[0].binding.taskId,createdId);
assert.equal(persisted().taskViews.__new__.title,'ordinary untouched');
assert.equal(findManagerCreatedTask(target()),'');
assert.equal(messages.length,1);assert.deepEqual(messages[0],{type:'binding-updated',projectId:'pawdoku',requirementId,taskId:createdId});
assert.deepEqual(calls.map(call=>call.kind),['state','create','state','bind']);
assert.equal(calls[3].body.revision,10);assert.equal(calls[3].body.requirementId,requirementId);
assert.equal(calls[3].token,'root-token');
""")

    def test_create_failure_and_ordinary_new_never_touch_manager(self):
        self.run_case(r"""
scenario='create-fails';await startDiscussion();
assert.equal(task,null);assert.equal(createCount,1);assert.equal(bindCount,0);
assert.deepEqual(calls.map(call=>call.kind),['state','create']);assert.equal(ui.managerBindingPending,null);
scenario='';ui.managerRequirementId='';await startDiscussion();
assert.equal(task.id,createdId);assert.equal(createCount,2);assert.equal(bindCount,0);
assert.equal(calls.filter(call=>call.kind==='state').length,1);
""")

    def test_failed_bind_is_persistent_and_refresh_retry_does_not_recreate_task(self):
        self.run_case(r"""
scenario='bind-fails';await startDiscussion();
assert.equal(createCount,1);assert.equal(task.id,createdId);
assert.match(ui.managerBindingPending.error,/bind unavailable/);
assert.ok(renderManagerBindingNotice().includes('id="retryManagerBinding"'));
assert.equal(findManagerCreatedTask(target()),createdId);
setTask({id:otherId,stage:'discuss'});
setTask({id:createdId,stage:'discuss'});
assert.match(ui.managerBindingPending.error,/bind unavailable/);
ui=loadUi();assert.equal(ui.managerBindingPending.taskId,createdId);
scenario='';await retryManagerBinding();
assert.equal(createCount,1);assert.equal(bindCount,2);assert.equal(ui.managerBindingPending,null);
assert.equal(persisted().taskViews[createdId].managerBindingPending,null);
assert.equal(persisted().taskViews['__manager_new__:'+requirementId].managerBindingPending,null);
""")

    def test_stale_revision_gets_one_checked_retry(self):
        self.run_case(r"""
scenario='stale-once';await startDiscussion();
assert.equal(bindCount,2);assert.equal(createCount,1);assert.equal(ui.managerBindingPending,null);
assert.deepEqual(calls.filter(x=>x.kind==='bind').map(x=>x.body.revision),[10,11]);
assert.deepEqual(calls.map(x=>x.kind),['state','create','state','bind','state','bind']);
""")

    def test_repeated_conflicts_stop_after_two_bind_attempts(self):
        self.run_case(r"""
scenario='always-stale';await startDiscussion();
assert.equal(bindCount,2);assert.equal(createCount,1);
assert.match(ui.managerBindingPending.error,/revision changed again/);
assert.equal(messages.length,0);
""")

    def test_conflicting_binding_before_or_after_first_post_is_never_overwritten(self):
        self.run_case(r"""
states.get('pawdoku').requirements[0].binding={projectId:'pawdoku',taskId:otherId};
await startDiscussion();assert.equal(createCount,0);assert.equal(bindCount,0);
assert.equal(task,null);assert.equal(ui.managerBindingPending,null);
assert.match(toasts.at(-1)[0],/其他任务/);
""")
        self.run_case(r"""
scenario='conflict-once';
await startDiscussion();
assert.equal(bindCount,1);
assert.equal(states.get('pawdoku').requirements[0].binding.taskId,otherId);
assert.match(ui.managerBindingPending.error,/其他任务/);assert.equal(task.id,createdId);
assert.equal(messages.length,0);
""")

    def test_lost_response_is_success_only_after_readback_matches_created_task(self):
        self.run_case(r"""
scenario='lost-response';await startDiscussion();
assert.equal(bindCount,1);assert.equal(createCount,1);assert.equal(ui.managerBindingPending,null);
assert.deepEqual(calls.map(x=>x.kind),['state','create','state','bind','state']);
assert.equal(messages.length,1);
""")

    def test_already_correct_binding_needs_no_post(self):
        self.run_case(r"""
states.get('pawdoku').requirements[0].binding={projectId:'pawdoku',taskId:createdId};
task={id:createdId,stage:'discuss'};ui.taskId=createdId;ui.managerRequirementId='';
await attemptManagerBinding({projectId:'pawdoku',requirementId,taskId:createdId,controlToken:hubToken});
assert.equal(bindCount,0);assert.equal(ui.managerBindingPending,null);
assert.equal(messages.length,1);
""")

    def test_bad_revision_or_project_is_rejected_without_bind_post(self):
        for change in ("state.revision='10';", "state.revision=-1;", "state.revision=NaN;", "state.revision=true;",
                       "state.projectId='arrows';", "state.requirements[0].projectId='arrows';", "state.requirements=[];"):
            with self.subTest(change=change):
                self.run_case("const state=states.get('pawdoku');" + change + r"""
await startDiscussion();assert.equal(createCount,0);assert.equal(bindCount,0);
assert.equal(task,null);assert.equal(ui.managerBindingPending,null);assert.equal(messages.length,0);
assert.ok(toasts.at(-1)[0]);
""")

    def test_reopening_a_failed_manager_draft_uses_already_created_task(self):
        self.run_case(r"""
scenario='bind-fails';await startDiscussion();assert.equal(createCount,1);
task=null;activateTaskView('__manager_new__:'+requirementId);
await startDiscussion();
assert.equal(createCount,1);assert.equal(bindCount,1);
assert.deepEqual(opened,[{projectId:'pawdoku',taskId:createdId}]);
""")

    def test_success_clears_old_task_memo_and_explicit_unbind_allows_a_new_creation(self):
        self.run_case(r"""
await startDiscussion();assert.equal(createCount,1);assert.equal(findManagerCreatedTask(target()),'');
task=null;activateTaskView('__manager_new__:'+requirementId);
await startDiscussion();assert.equal(createCount,1);assert.match(toasts.at(-1)[0],/其他任务/);
states.get('pawdoku').requirements[0].binding=null;states.get('pawdoku').revision++;
await startDiscussion();assert.equal(createCount,2);assert.equal(bindCount,2);
assert.equal(ui.managerBindingPending,null);assert.equal(findManagerCreatedTask(target()),'');
""")

    def test_single_project_creation_uses_its_root_token_and_base_storage(self):
        self.run_case(r"""
currentProjectId='';hubMode=false;saveUi();
await startDiscussion();assert.equal(createCount,1);assert.equal(bindCount,1);
assert.equal(task.id,createdId);assert.equal(ui.managerBindingPending,null);
assert.ok(calls.filter(x=>x.kind!=='create').every(x=>x.token==='worker-token'&&x.projectId==='pawdoku'));
assert.equal(JSON.parse(storage.get(UI_KEY_BASE)).taskViews[createdId].managerBindingPending,null);
""")

    def test_delayed_preflight_keeps_original_submission_fields_and_project(self):
        self.run_case(r"""
let release,startedResolve;const started=new Promise(resolve=>startedResolve=resolve);
stateStarted=startedResolve;stateDelay=new Promise(resolve=>release=resolve);
const pending=startDiscussion();await started;
saveUi();currentProjectId='arrows';ui={...structuredClone(defaultUi),title:'different new page',sourceUrl:'https://elsewhere.test/doc'};task=null;saveUi();
const before=JSON.stringify(ui);release();await pending;
assert.equal(JSON.stringify(ui),before);assert.equal(createCount,1);
const creation=calls.find(x=>x.kind==='create');
assert.equal(creation.projectId,'pawdoku');assert.equal(creation.body.title,'manager requirement');
assert.equal(creation.body.sourceUrl,'https://example.feishu.cn/docx/prd');
assert.ok(calls.every(x=>x.projectId==='pawdoku'));
""")

    def test_delayed_creation_uses_frozen_project_and_does_not_replace_new_project_ui(self):
        self.run_case(r"""
let release,startedResolve;const started=new Promise(resolve=>startedResolve=resolve);
createStarted=startedResolve;createDelay=new Promise(resolve=>release=resolve);
const pending=startDiscussion();await started;
saveUi();currentProjectId='arrows';ui={...structuredClone(defaultUi),title:'arrows live draft',discussionNote:'keep this'};task=null;saveUi();
const before=JSON.stringify(ui),beforeStorage=localStorage.getItem(uiStorageKey('arrows'));
release();await pending;
assert.equal(JSON.stringify(ui),before);assert.equal(localStorage.getItem(uiStorageKey('arrows')),beforeStorage);
assert.equal(task,null);assert.ok(calls.every(x=>x.projectId==='pawdoku'));
assert.equal(states.get('arrows').requirements[0].binding,null);
assert.equal(states.get('pawdoku').requirements[0].binding.taskId,createdId);
assert.equal(persisted().taskViews['__manager_new__:'+requirementId].managerCreatedTaskId,'');
""")

    def test_delayed_binding_result_updates_only_origin_task_after_user_switch(self):
        self.run_case(r"""
scenario='bind-fails';let release,startedResolve;const started=new Promise(resolve=>startedResolve=resolve);
bindStarted=startedResolve;bindDelay=new Promise(resolve=>release=resolve);
const pending=startDiscussion();await started;
setTask({id:otherId,stage:'discuss'});ui.discussionNote='other task live draft';saveUi();
const before=JSON.stringify({task,view:taskViewSnapshot(ui)});
release();await pending;
assert.equal(JSON.stringify({task,view:taskViewSnapshot(ui)}),before);
assert.match(ui.taskViews[createdId].managerBindingPending.error,/bind unavailable/);
assert.equal(ui.managerBindingPending,null);assert.equal(task.id,otherId);
""")


if __name__ == "__main__":
    unittest.main()
