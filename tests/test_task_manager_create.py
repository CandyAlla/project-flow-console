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
class ManagerCreateNavigationTests(unittest.TestCase):
    def run_case(self, body):
        source = (ROOT / "app.js").read_text()
        parts = [re.search(rf"^  const {name} = .*?^  [\}}\]];", source, re.M | re.S).group()
                 for name in ("defaultUi", "taskViewKeys", "stages")]
        parts.extend(re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", source, re.M | re.S).group()
                     for name in (
                         "taskViewSnapshot", "uiStorageKey", "loadUi", "saveUi", "activateTaskView",
                         "parseTaskLink", "readManagerRequirement", "activateManagerRequirementDraft",
                         "findManagerCreatedTask",
                         "openNewRequirementFromManager", "openTaskFromManager", "setupTaskManagerNavigation",
                         "captureVisibleFields", "bootProject", "switchProject", "switchTask", "cancelTaskNavigation", "cancelTaskDetailRefresh", "taskOpenPath", "newTask", "setTask",
                         "renderInput", "escapeHTML",
                     ))
        script = r"""
const assert=require('node:assert/strict');
const UI_KEY_BASE='manager-create-test',HUB_PROJECT_KEY='project',NOTIFICATION_TAB_ID='existing-tab';
const first='b1d56789-1234-4123-8123-123456789abc', second='a1d56789-1234-4123-8123-123456789abc';
let currentProjectId='pawdoku',projectSelectionVersion=0,hubMode=true,hubToken='hub-token',token='worker-token';
let taskSelectionVersion=0,taskNavigation=null;
let taskDetailRefresh=null,taskDetailTimer;
const stageContentEl={setAttribute(){},removeAttribute(){}},stepsEl={},stageTitleEl={},stageDescriptionEl={};
const renderTaskConsole=()=>{};
let hubProjects=[{id:'pawdoku'},{id:'arrows'}],hubView='project',busy=false;
let task={id:'old-task',stage:'discuss'},health={ok:true,project:{id:'pawdoku'},warnings:[]};
let taskSummaries=[],knowledgeCandidates=[],knowledgeLoading=false,knowledgeLoaded=false,knowledgeError='';
let projectBranches=[],branchLoadError='',projectWorktrees=[],worktreeLoadError='';
let selectedFile=null,selectedPlanFile=null,pollTimer=null;
let rendered=0,polls=0,channel,delay=null;
const calls=[],messages=[],errors=[],replaced=[],fields=new Map(),storage=new Map();
const localStorage={getItem:key=>storage.get(key)||null,setItem:(key,value)=>storage.set(key,value)};
const records=new Map(['pawdoku','arrows'].map(project=>[project,[
 {id:first,projectId:project,title:project+' first title',prdUrl:'https://example.feishu.cn/docx/first',sourceUrl:'https://example.feishu.cn/base/table',binding:null},
 {id:second,projectId:project,title:project+' second title',prdUrl:'https://example.feishu.cn/docx/second',binding:null}
]]));
const document={querySelector:selector=>fields.has(selector)?{value:fields.get(selector)}:null,
 getElementById:()=>null,hasFocus:()=>true};
const window={location:{origin:'http://local.test',search:'',pathname:'/'},
 history:{replaceState(a,b,url){replaced.push(url);window.location.search=new URL(url,'http://local.test').search;}},
 clearTimeout(){},focus(){},addEventListener(){},removeEventListener(){},
 BroadcastChannel:class {constructor(){channel=this;} postMessage(data){messages.push(data);} close(){}}};
const render=()=>{rendered++;fields.clear();},schedulePoll=()=>polls++;
const renderShell=()=>{};
const renderProjectRail=()=>{},setServiceState=()=>{},showToast=message=>errors.push(message);
const showTaskLinkError=message=>errors.push(message),upsertTaskSummary=()=>{};
const activeFlowStageId=()=>task?.stage||'input',withAction=async action=>action();
const projectApiPath=path=>hubMode?`/api/projects/${currentProjectId}${path.slice(4)}`:path;
const applyHealth=value=>{health=value;};
const refreshProjectBranches=async()=>{},refreshProjectWorktrees=async()=>{};
let refreshTaskSummaries=async()=>{};
const refreshKnowledgeCenter=async()=>{};
const callout=(value,tone)=>`<aside class="${tone}">${value}</aside>`;
const renderSourceInputOptions=()=>'',renderBaseBranchField=()=>'';
let api=async path=>{calls.push({path,method:'GET'});return {task:{id:path.split('/').at(-1),stage:'discuss'}};};
const fetch=async(path,options={})=>{
 calls.push({path,method:options.method||'GET',token:options.headers?.['X-Requirement-Flow-Token']});
 if(options.method && options.method!=='GET')throw Error('unexpected write');
 if(path.includes('/health'))return {ok:true,json:async()=>({ok:true,project:{id:currentProjectId},warnings:[]})};
 assert.ok(path.startsWith('/api/task-manager/state?project='));
 const project=new URLSearchParams(path.split('?')[1]).get('project');
 if(delay)await delay;
 return {ok:true,json:async()=>({ok:true,projectId:project,requirements:records.get(project)||[]})};
};
""" + "\n".join(parts) + r"""
let ui={...structuredClone(defaultUi),taskId:'old-task',discussionNote:'old task draft',
 taskViews:{__new__:{...structuredClone(defaultUi),title:'ordinary new draft',sourceText:'ordinary unsent body'}}};
saveUi();
storage.set(uiStorageKey('arrows'),JSON.stringify({...structuredClone(defaultUi),taskId:'arrows-old',discussionNote:'arrows unsent note',
 taskViews:{__new__:{...structuredClone(defaultUi),title:'arrows ordinary draft'}}}));
const target=(requirementId=first,projectId='pawdoku')=>({projectId,requirementId});
const snapshot=()=>JSON.stringify({task,ui,storage:[...storage],replaced});
(async()=>{
""" + body + r"""
assert.ok(calls.every(call=>call.method==='GET'),'navigation must never POST or create task');
console.log(JSON.stringify({ok:true}));
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
        result = subprocess.run([NODE, "-e", script], text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"ok": True})

    def test_existing_tab_channel_opens_prefilled_draft_and_saves_visible_task_edits(self):
        self.run_case(r"""
fields.set('#discussionNote','typed but not yet sent');
setupTaskManagerNavigation();
const href='/?project=pawdoku&newRequirement='+first;
await channel.onmessage({data:{type:'discover',requestId:'discover',href}});
assert.equal(messages[0].requirementId,'');
await channel.onmessage({data:{type:'open',requestId:'open',tabId:NOTIFICATION_TAB_ID,href}});
assert.equal(task,null);assert.equal(ui.taskId,'');assert.equal(ui.managerRequirementId,first);
assert.equal(ui.title,'pawdoku first title');assert.equal(ui.sourceType,'link');
assert.equal(ui.workflowMode,'standard');assert.equal(ui.intakeMode,'new');
assert.equal(ui.taskViews['old-task'].discussionNote,'typed but not yet sent');
assert.equal(ui.taskViews.__new__.sourceText,'ordinary unsent body');
assert.equal(messages.find(x=>x.type==='opened').error,undefined);
assert.equal(replaced.at(-1),href);
assert.deepEqual(calls,[{path:'/api/task-manager/state?project=pawdoku',method:'GET',token:'hub-token'}]);
""")

    def test_ordinary_and_per_requirement_drafts_survive_repeated_and_different_open(self):
        self.run_case(r"""
task=null;activateTaskView('__new__');ui.title='editing ordinary new draft';
await openTaskFromManager(target());
ui.title='edited manager title';ui.sourceUrl='https://example.com/custom';ui.sourceText='custom draft';
records.get('pawdoku')[0].title='server changed title';
await openTaskFromManager(target());
assert.equal(ui.title,'edited manager title');assert.equal(ui.sourceUrl,'https://example.com/custom');
await openTaskFromManager(target(second));
ui.title='second edited title';
await openTaskFromManager(target());
assert.equal(ui.title,'edited manager title');assert.equal(ui.sourceText,'custom draft');
assert.equal(ui.taskViews['__manager_new__:'+second].title,'second edited title');
assert.equal(ui.taskViews.__new__.title,'editing ordinary new draft');
newTask();
assert.equal(ui.managerRequirementId,'');assert.equal(ui.taskId,'');assert.equal(ui.title,'');
assert.equal(ui.taskViews['__manager_new__:'+first].title,'edited manager title');
assert.equal(window.location.search,'');
""")

    def test_cross_project_navigation_keeps_both_projects_drafts_isolated(self):
        self.run_case(r"""
fields.set('#discussionNote','pawdoku latest note');
await openTaskFromManager(target(first,'arrows'));
assert.equal(currentProjectId,'arrows');assert.equal(ui.title,'arrows first title');
assert.equal(ui.managerRequirementId,first);assert.equal(ui.taskId,'');
assert.equal(ui.taskViews['arrows-old'].discussionNote,'arrows unsent note');
assert.equal(ui.taskViews.__new__.title,'arrows ordinary draft');
const pawdoku=JSON.parse(storage.get(uiStorageKey('pawdoku')));
assert.equal(pawdoku.taskViews['old-task'].discussionNote,'pawdoku latest note');
assert.equal(pawdoku.taskViews['__manager_new__:'+first],undefined);
assert.ok(calls.filter(call=>call.path.includes('task-manager')).every(call=>call.path==='/api/task-manager/state?project=arrows'));
""")

    def test_pending_task_switch_cannot_replace_a_new_projects_task(self):
        self.run_case(r"""
let release, oldSignal;
api=async(path,options)=>{
 if(path==='/api/tasks/pending'){
  oldSignal=options.signal;
  return new Promise(resolve=>{release=resolve;});
 }
 return {task:{id:path.split('/').at(-1),stage:'discuss'}};
};
const switching=switchTask('pending');
await switchProject('arrows');
assert.equal(oldSignal.aborted,true);
assert.equal(task.id,'arrows-old');
const afterSwitch=snapshot(), afterRender=rendered;
release({task:{id:'pending',stage:'verify'}});
await switching;
assert.equal(snapshot(),afterSwitch);
assert.equal(rendered,afterRender);
assert.equal(busy,false);
assert.equal(stageContentEl.inert,false);
""")

    def test_same_project_navigation_cancels_task_load_and_resumes_polling(self):
        self.run_case(r"""
let release, signal;
api=(path,options)=>{signal=options.signal;return new Promise(resolve=>{release=resolve;});};
const switching=switchTask('pending');
await switchProject('pawdoku');
assert.equal(signal.aborted,true);
assert.equal(polls,1);
assert.equal(stageContentEl.inert,false);
release({task:{id:'pending',stage:'verify'}});
await switching;
assert.equal(task.id,'old-task');
assert.equal(polls,1);
assert.equal(busy,false);
""")

    def test_bound_missing_or_wrong_project_requirement_does_not_change_draft(self):
        for change in (
            "records.get('pawdoku')[0].binding={taskId:'already-created'};",
            "records.set('pawdoku',[]);",
            "records.get('pawdoku')[0].projectId='arrows';",
        ):
            with self.subTest(change=change):
                self.run_case(change + r"""
const before=snapshot();
await assert.rejects(openTaskFromManager(target()));
assert.equal(snapshot(),before);
""")

    def test_request_that_becomes_busy_or_stale_keeps_current_draft(self):
        for change in ("busy=true;", "ui={...ui,title:'user switched view'};", "projectSelectionVersion++;", "task={id:'user-selected-task'};"):
            with self.subTest(change=change):
                self.run_case(r"""
let release;delay=new Promise(resolve=>release=resolve);
const pending=openTaskFromManager(target());
""" + change + r"""
const afterUserAction=snapshot();
release();await assert.rejects(pending);
assert.equal(snapshot(),afterUserAction);
""")

    def test_missing_prd_stays_empty_and_render_explains_how_to_continue(self):
        self.run_case(r"""
records.get('pawdoku')[0].prdUrl='javascript:alert(1)';
await openTaskFromManager(target());
assert.equal(ui.sourceUrl,'');
const html=renderInput();
assert.ok(html.includes('尚无可用的 PRD 链接'));
assert.ok(html.includes('上传文档、粘贴内容'));
assert.ok(!html.includes('https://example.feishu.cn/base/table'));
""")

    def test_project_boot_delayed_summaries_cannot_replace_busy_or_changed_task_view(self):
        for change in ("busy=true;", "task={id:'new-user-selection'};", "ui={...ui,title:'new view'};"):
            with self.subTest(change=change):
                self.run_case(r"""
let release,startedResolve;
const started=new Promise(resolve=>startedResolve=resolve);
const pendingSummaries=new Promise(resolve=>release=resolve);
refreshTaskSummaries=async()=>{startedResolve();await pendingSummaries;};
const scope={projectId:currentProjectId,selectionVersion:projectSelectionVersion};
const pending=bootProject('',currentProjectId,scope,first);
await started;
""" + change + r"""
const afterUserAction=snapshot();release();
assert.equal(await pending,false);
assert.equal(snapshot(),afterUserAction);
if(!busy)assert.equal(scope.cancelled,true);
""")

    def test_successful_task_creation_consumes_manager_link_without_overwriting_other_drafts(self):
        self.run_case(r"""
await openTaskFromManager(target());
ui.title='reviewed title';
setTask({id:second,title:'reviewed title',stage:'discuss'});
assert.equal(ui.managerRequirementId,'');assert.equal(ui.taskId,second);
assert.equal(replaced.at(-1),'/?project=pawdoku&task='+second);
assert.equal(ui.taskViews['__manager_new__:'+first].title,'reviewed title');
assert.equal(ui.taskViews.__new__.title,'ordinary new draft');
assert.equal(parseTaskLink(window.location.search).taskId,second);
""")

    def test_switching_from_manager_draft_to_existing_task_consumes_manager_link(self):
        self.run_case(r"""
await openTaskFromManager(target());
ui.title='in-progress manager draft';
await switchTask(second);
assert.equal(ui.taskId,second);assert.equal(ui.managerRequirementId,'');
assert.equal(replaced.at(-1),'/?project=pawdoku&task='+second);
assert.equal(ui.taskViews['__manager_new__:'+first].title,'in-progress manager draft');
""")

    def test_project_sidebar_navigation_consumes_old_manager_link(self):
        self.run_case(r"""
await openTaskFromManager(target());
ui.title='kept in original project';
await switchProject('arrows',second);
assert.equal(currentProjectId,'arrows');assert.equal(ui.taskId,second);
assert.equal(replaced.at(-1),'/?project=arrows&task='+second);
const pawdoku=JSON.parse(storage.get(uiStorageKey('pawdoku')));
assert.equal(pawdoku.taskViews['__manager_new__:'+first].title,'kept in original project');
""")


if __name__ == "__main__":
    unittest.main()
