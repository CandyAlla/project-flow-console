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
class GlobalDefaultsUiTests(unittest.TestCase):
    def run_case(self, body: str) -> None:
        source = (ROOT / "app.js").read_text()
        parts = [re.search(rf"^  const {name} = .*?^  [\}}\]];", source, re.M | re.S).group()
                 for name in ("defaultUi", "taskViewKeys", "stages")]
        parts.extend(re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", source, re.M | re.S).group()
                     for name in ("taskViewSnapshot", "uiStorageKey", "loadUi", "saveUi", "activateTaskView",
                                  "applyHealth", "newTask", "setTask", "activateManagerRequirementDraft",
                                  "openNewRequirementFromManager"))
        script = r'''
const assert = require('node:assert/strict');
const UI_KEY_BASE='defaults-ui-test',storage=new Map(),calls=[],toasts=[];
const localStorage={getItem:key=>storage.get(key)||null,setItem:(key,value)=>storage.set(key,value)};
let currentProjectId='project-a',hubMode=true,hubToken='hub-token',token='';
let projectSelectionVersion=0,busy=false;
const readManagerRequirement=async target=>({id:target.requirementId,title:'New requirement',prdUrl:'https://example.com/prd'});
let scheduler={},health=null,task=null,selectedFile=null,selectedPlanFile=null;
let renders=0,polls=0,captures=0;
const document={querySelector:()=>null};
const window={location:{search:''},history:{replaceState(a,b,url){window.location.search=new URL(url,'http://local.test').search;}}};
const setServiceState=()=>{},cancelTaskNavigation=()=>{},captureVisibleFields=()=>{captures++;};
const render=()=>{renders++;},schedulePoll=()=>{polls++;},upsertTaskSummary=()=>{};
const activeFlowStageId=()=>task?.stage||'input',flowStages=()=>stages;
const showToast=(message,error)=>toasts.push({message,error});
let nextSettings={defaults:{workflowMode:'standard',executionMode:'fast'}};
let api=async(path)=>{calls.push(path);return structuredClone(nextSettings);};
const nextHealth=(workflow='direct',execution='standard')=>({ok:true,token:'token',project:{id:currentProjectId,name:'Project'},
  features:{globalSettings:true},taskDefaults:{workflowMode:workflow,executionMode:execution}});
''' + "\n".join(parts) + r'''
let ui=loadUi();
(async()=>{
''' + body + r'''
console.log(JSON.stringify({ok:true}));
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result = subprocess.run([NODE, "-e", script], cwd=ROOT, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"ok": True})

    def test_first_visit_uses_current_global_defaults_once(self):
        self.run_case(r'''
applyHealth(nextHealth('direct','standard'));
assert.equal(ui.workflowMode,'direct');assert.equal(ui.executionMode,'standard');
ui.workflowMode='quick';ui.executionMode='fast';ui.sourceText='unsent new requirement';
applyHealth(nextHealth('standard','standard'));
assert.equal(ui.workflowMode,'quick');assert.equal(ui.executionMode,'fast');
assert.equal(ui.sourceText,'unsent new requirement');
assert.equal(defaultUi.workflowMode,'standard');
''')

    def test_restored_draft_preserves_choices_and_unsubmitted_content(self):
        self.run_case(r'''
ui.workflowMode='quick';ui.executionMode='fast';ui.title='draft';ui.sourceText='not submitted';
saveUi();ui=loadUi();
applyHealth(nextHealth('direct','standard'));
assert.equal(ui.workflowMode,'quick');assert.equal(ui.executionMode,'fast');
assert.equal(ui.title,'draft');assert.equal(ui.sourceText,'not submitted');
assert.equal(ui.taskViews.__new__.title,'draft');
''')

    def test_new_task_refreshes_defaults_and_keeps_old_task_view(self):
        self.run_case(r'''
applyHealth(nextHealth());
task={id:'old-task',stage:'execute',execution:{defaultMode:'fast'}};
ui.taskId=task.id;ui.executionMode='fast';ui.discussionNote='old task note';
nextSettings={defaults:{workflowMode:'quick',executionMode:'standard'}};
await newTask();
assert.deepEqual(calls,['/api/settings']);assert.equal(task,null);
assert.equal(ui.workflowMode,'quick');assert.equal(ui.executionMode,'standard');
assert.equal(ui.taskId,'');assert.equal(ui.title,'');
assert.equal(ui.taskViews['old-task'].executionMode,'fast');
assert.equal(ui.taskViews['old-task'].discussionNote,'old task note');
assert.equal(captures,1);assert.equal(renders,1);assert.equal(polls,1);
''')

    def test_new_task_settings_failure_preserves_active_task_and_draft(self):
        self.run_case(r'''
applyHealth(nextHealth());task={id:'old-task',stage:'execute'};ui.taskId=task.id;ui.discussionNote='do not lose';
const before=JSON.stringify({task,ui});
api=async()=>{throw new Error('settings unavailable');};
await newTask();
assert.equal(JSON.stringify({task,ui}),before);
assert.equal(captures,0);assert.equal(renders,0);
assert.equal(toasts.length,1);assert.match(toasts[0].message,/settings unavailable/);
''')

    def test_pending_new_task_cannot_replace_later_navigation(self):
        self.run_case(r'''
applyHealth(nextHealth());
let release;api=()=>new Promise(resolve=>{release=resolve;});
const pending=newTask();
task={id:'later-task',stage:'plan'};ui={...ui,taskId:task.id,title:'later task'};
const before=JSON.stringify({task,ui});
release({defaults:{workflowMode:'quick',executionMode:'fast'}});await pending;
assert.equal(JSON.stringify({task,ui}),before);assert.equal(renders,0);
''')

    def test_legacy_task_does_not_adopt_new_global_defaults(self):
        self.run_case(r'''
applyHealth(nextHealth('direct','standard'));
setTask({id:'legacy-task',stage:'execute',execution:{}});
assert.equal(ui.workflowMode,'standard');assert.equal(ui.executionMode,'fast');
assert.equal(ui.taskViews['legacy-task'].executionMode,'fast');
''')

    def test_task_snapshot_then_actual_mode_override_global_defaults(self):
        self.run_case(r'''
applyHealth(nextHealth('quick','fast'));
setTask({id:'snapshotted-task',stage:'execute',intake:{workflowMode:'direct'},execution:{defaultMode:'standard'}});
assert.equal(ui.workflowMode,'direct');assert.equal(ui.executionMode,'standard');
setTask({id:'executed-task',stage:'execute',intake:{workflowMode:'standard'},execution:{defaultMode:'standard',flowMode:'fast'}});
assert.equal(ui.workflowMode,'standard');assert.equal(ui.executionMode,'fast');
''')

    def test_stored_task_view_keeps_explicit_selection(self):
        self.run_case(r'''
applyHealth(nextHealth('direct','standard'));
ui.taskViews['existing-task']={...structuredClone(defaultUi),workflowMode:'quick',executionMode:'fast',discussionNote:'saved note'};
setTask({id:'existing-task',stage:'execute',intake:{workflowMode:'standard'},execution:{defaultMode:'standard'}});
assert.equal(ui.workflowMode,'quick');assert.equal(ui.executionMode,'fast');
assert.equal(ui.discussionNote,'saved note');
''')

    def test_manager_prd_link_uses_standard_with_quick_global_and_keeps_draft(self):
        self.run_case(r'''
applyHealth(nextHealth('quick','standard'));
const requirement={id:'req-link',title:'Requirement',prdUrl:'https://example.com/prd'};
activateManagerRequirementDraft(requirement);
assert.equal(ui.workflowMode,'standard');assert.equal(ui.executionMode,'standard');
assert.equal(ui.sourceType,'link');assert.equal(ui.sourceUrl,requirement.prdUrl);
ui.workflowMode='direct';ui.executionMode='fast';ui.title='edited requirement';ui.sourceUrl='https://example.com/edited';
activateManagerRequirementDraft({...requirement,title:'new server title'});
assert.equal(ui.workflowMode,'direct');assert.equal(ui.executionMode,'fast');
assert.equal(ui.title,'edited requirement');assert.equal(ui.sourceUrl,'https://example.com/edited');
activateManagerRequirementDraft({id:'req-no-link',title:'Paste requirement',prdUrl:''});
assert.equal(ui.workflowMode,'quick');assert.equal(ui.executionMode,'standard');
assert.equal(ui.taskViews['__manager_new__:req-link'].title,'edited requirement');
''')

    def test_single_project_manager_refreshes_new_defaults(self):
        self.run_case(r'''
hubMode=false;currentProjectId='';
applyHealth({...nextHealth('standard','fast'),project:{id:'project-a'}});
nextSettings={defaults:{workflowMode:'direct',executionMode:'standard'}};
await openNewRequirementFromManager({projectId:'project-a',requirementId:'req-1'});
assert.deepEqual(calls,['/api/settings']);
assert.equal(ui.workflowMode,'direct');assert.equal(ui.executionMode,'standard');
assert.equal(ui.sourceUrl,'https://example.com/prd');
''')


if __name__ == "__main__":
    unittest.main()
