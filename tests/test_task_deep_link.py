from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


SOURCE = (Path(__file__).resolve().parents[1] / "app.js").read_text()
NODE = shutil.which("node")


def function(name):
    return re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}",
                     SOURCE, re.M | re.S).group()


def constant(name):
    return re.search(rf"^  const {name} = .*?^  [\}}\]];", SOURCE, re.M | re.S).group()


@unittest.skipUnless(NODE, "Node.js required")
class DeepLinkTests(unittest.TestCase):
    def run_js(self, script):
        completed = subprocess.run([NODE, "-e", script], capture_output=True, text=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout)

    def test_parse_explicit_unique_project_and_uuid_only(self):
        result = self.run_js(function("parseTaskLink") + """
const valid = "?project=pawdoku&task=b1d56789-1234-4123-8123-123456789abc";
const invalid = ["?project=pawdoku", "?task=123", valid+"&project=other",
 valid+"&task=b1d56789-1234-4123-8123-123456789abc",
 "?project=../x&task=b1d56789-1234-4123-8123-123456789abc",
 valid+"&newRequirement=b1d56789-1234-4123-8123-123456789abc",
 "?newRequirement=b1d56789-1234-4123-8123-123456789abc",
 "?project=pawdoku&newRequirement=invalid",
 "?project=pawdoku&newRequirement=b1d56789-1234-4123-8123-123456789abc&newRequirement=b1d56789-1234-4123-8123-123456789abc"];
process.stdout.write(JSON.stringify({
 none: parseTaskLink(""), unrelated: parseTaskLink("?unrelated=1"),
 valid: parseTaskLink(valid), newRequirement:parseTaskLink(valid.replace("task=","newRequirement=")),
 rejected: invalid.map(x => {try {parseTaskLink(x);return false;}catch{return true;}})
}));
""")
        self.assertIsNone(result["none"])
        self.assertIsNone(result["unrelated"])
        self.assertEqual(result["valid"]["projectId"], "pawdoku")
        self.assertEqual(result["newRequirement"], {
            "projectId": "pawdoku", "requirementId": "b1d56789-1234-4123-8123-123456789abc",
        })
        self.assertTrue(all(result["rejected"]))

    def boot_case(self, health_id="sample", task_exists=True, archived=False):
        return self.run_js(function("taskOpenPath") + function("bootProject") + """
let task=null, health=null, taskSelectionVersion=0;
let ui={taskId:"old", discussionNote:"unsent draft", module:"knowledge-center"};
const stored=JSON.stringify(ui), calls=[], toasts=[];
let saves=0, activations=0;
const projectApiPath=x=>x;
const fetch=async()=>({ok:true,json:async()=>({project:{id:HEALTH}})});
const applyHealth=x=>{health=x;};
const refreshProjectBranches=async()=>{};
const refreshProjectWorktrees=async()=>{};
const refreshTaskSummaries=async()=>{};
const refreshKnowledgeCenter=async()=>{};
const api=async path=>{calls.push(path); if(!EXISTS) throw Error("missing");
 return {task:{id:"target",stage:"verify",archivedAt:ARCHIVED?"date":""}};};
const showToast=(...args)=>toasts.push(args);
const renderShell=()=>{};
const setServiceState=()=>{};
const activateTaskView=()=>{activations++;};
const saveUi=()=>{saves++;};
(async()=>{
const ready=await bootProject("target","sample");
process.stdout.write(JSON.stringify({ready,task,ui,saves,activations,calls,toasts,
 unchanged:JSON.stringify(ui)===stored}));
})();
""".replace("HEALTH", json.dumps(health_id)).replace("EXISTS", json.dumps(task_exists)).replace("ARCHIVED", json.dumps(archived)))

    def test_missing_target_keeps_original_draft_and_does_not_select_other_task(self):
        result = self.boot_case(task_exists=False)
        self.assertFalse(result["ready"])
        self.assertTrue(result["unchanged"])
        self.assertEqual(result["saves"], 0)
        self.assertEqual(result["activations"], 0)
        self.assertIsNone(result["task"])

    def test_wrong_single_project_never_requests_target_task(self):
        result = self.boot_case(health_id="other")
        self.assertFalse(result["ready"])
        self.assertEqual(result["calls"], [])
        self.assertTrue(result["unchanged"])

    def test_archived_target_opens_without_restore_or_any_task_post(self):
        result = self.boot_case(archived=True)
        self.assertTrue(result["ready"])
        self.assertTrue(result["ui"]["showArchived"])
        self.assertEqual(result["task"]["archivedAt"], "date")
        self.assertEqual(result["calls"], ["/api/tasks/target"])
        self.assertEqual(result["ui"]["viewStage"], "verify")

    def navigation_case(self, **config):
        """Execute real boot/render/save code with only DOM and transport faked."""
        target = "b1d56789-1234-4123-8123-123456789abc"
        options = {"target": target, "search": f"?project=pawdoku&task={target}", **config}
        implementation = "\n".join([
            *(constant(name) for name in ("defaultUi", "taskViewKeys", "stages")),
            *(function(name) for name in (
                "taskViewSnapshot", "uiStorageKey", "loadUi", "saveUi", "activateTaskView",
                "readManagerRequirement", "activateManagerRequirementDraft", "findManagerCreatedTask",
                "parseTaskLink", "showTaskLinkError", "refreshProjectBranches",
                "refreshProjectWorktrees", "refreshTaskSummaries", "bootProject", "boot",
                "render", "renderTaskRuleContract", "renderShell", "switchProject", "cancelTaskNavigation", "cancelTaskDetailRefresh", "taskOpenPath", "flowStages", "renderAcceptanceModeControl",
                "renderCommitAuthorization", "reviewedExternalScope", "renderReviewedExternalCommit",
                "worktreeAdoptionScope", "renderWorktreeAdoption", "renderDecisionImpact", "renderTaskTokenUsage",
                "taskProgressView", "renderTaskProgress", "progressElapsed", "formatDateTime",
            )),
        ])
        return self.run_js("const config=" + json.dumps(options) + ";\n" + r"""
const UI_KEY_BASE="deep-link-ui", HUB_PROJECT_KEY="active-project";
let currentProjectId="pawdoku", projectSelectionVersion=0, hubMode=false, hubToken="hub-token", token="";
let taskSelectionVersion=0,taskNavigation=null;
let taskDetailRefresh=null,taskDetailTimer;
let hubProjects=[], hubView="project", health=null, task=null, taskSummaries=[];
let projectBranches=[], branchLoadError="", projectWorktrees=[], worktreeLoadError="";
let knowledgeCandidates=[], knowledgeLoading=false, knowledgeError="", knowledgeLoaded=false;
let selectedFile=null, selectedPlanFile=null, workspaceRefreshPending=false, pollTimer=null, scheduler={};
let renderCount=0, polls=0, captures=0, busy=false;
let deviceArtifactScope="";
const deviceArtifactUrls=new Set(),deviceArtifactCache=new Map();
const calls=[], toasts=[], panels=[], storage=new Map();
const localStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v)};
const element=()=>({hidden:false,textContent:"",innerHTML:"",style:{},classList:{toggle(){}},
  setAttribute(){},querySelector(){return null;},closest(){return null;},remove(){}});
const appShellEl=element(), stageTitleEl=element(), stageDescriptionEl=element(), stageContentEl=element();
const globalStatusEl=element();
const document={title:"",getElementById:()=>null,createElement:element,
  querySelector:()=>appShellEl,body:{append:panel=>panels.push(panel)}};
const window={location:{pathname:"/",search:config.search},clearTimeout(){},history:{replaceState(){}}};
const escapeHTML=value=>String(value).replaceAll("&","&amp;").replaceAll("<","&lt;")
 .replaceAll(">","&gt;").replaceAll('"',"&quot;");
const destroySectionNavigator=()=>{};
const renderServiceControls=()=>{}, renderProjectRail=()=>{}, renderHubWorkspace=()=>{};
const renderTaskConsole=()=>{},renderSteps=()=>{},renderTaskWorktreeBanner=()=>{};
const statusText=()=>"ready", currentStageId=()=>task?.stage||"input";
const activeFlowStageId=()=>task?.stage||"input",isCompletedStageView=()=>false,isReadOnlyStageView=()=>false;
const hasSourceReadStep=()=>false,sourceReadyForDiscussion=()=>true;
const renderInput=()=>"",renderDiscuss=()=>"",renderPlan=()=>"",renderWorktree=()=>"",renderExecute=()=>"";
const renderVerify=()=>"",renderCommit=()=>"",renderBugfix=()=>"",renderKnowledge=()=>"",renderKnowledgeCenter=()=>"";
const renderAsk=()=>"",renderCodexAppPanel=()=>"",renderAgentMemory=()=>"",renderKnowledgeUsage=()=>"",callout=x=>x;
const renderProjectSkillSources=()=>"",renderRequirementEvidence=()=>"",renderCollaborationEvidence=()=>"";
const taskDetailNotice=()=>"",updateTaskDetailNotice=()=>{},lockPendingTaskActions=()=>{},scheduleTaskDetailRefresh=()=>{};
const attachHandlers=()=>{},setupSectionNavigator=()=>{},lockCompletedStageView=()=>{},lockArchivedTaskControls=()=>{};
const knowledgeCenterModule={title:"Knowledge"},askModule={title:"Ask"};
const observeTaskSummaryChanges=()=>{},refreshKnowledgeCenter=async()=>{};
const setServiceState=()=>{},showToast=(...args)=>toasts.push(args),schedulePoll=()=>polls++;
const captureVisibleFields=()=>captures++;
const newTask=()=>{throw Error("unexpected newTask")};
const applyHealth=next=>{health=next;token="token";};
const projectApiPath=(path,projectId=currentProjectId)=>hubMode?`/api/projects/${projectId}${path.slice(4)}`:path;
let release, startedResolve;
const started=new Promise(resolve=>startedResolve=resolve);
const delayed=new Promise((resolve,reject)=>release=config.rejectLate?()=>reject(Error("late failure")):resolve);
const waitForSource=async(kind,value,project)=>{
 if(config.delay===kind && project==="pawdoku"){startedResolve();await delayed;}
 return value;
};
const refreshHubProjects=async(options)=>{
 calls.push({kind:"discover",preserveSelection:options.preserveSelection});
 if(config.single)return false;
 hubMode=true;hubProjects=[{id:"pawdoku"},{id:"arrows"}];return true;
};
const fetch=async (path,options={})=>{
 if(path.startsWith("/api/task-manager/state?")){
   const project=new URLSearchParams(path.split("?")[1]).get("project");
   calls.push({kind:"manager-state",path,project,method:options.method||"GET"});
   if(config.managerFailure)throw Error("source unavailable");
   const payload={ok:true,projectId:config.managerProject||project,requirements:config.managerMissing?[]:[{
     id:config.target,projectId:config.requirementProject||project,title:"From manager",
     prdUrl:config.prdUrl===undefined?"https://example.feishu.cn/docx/prd":config.prdUrl,
     sourceUrl:"https://example.feishu.cn/base/table",binding:config.bound?{taskId:"existing-task"}:null
   }]};
   return waitForSource("requirement",{ok:true,json:async()=>payload},project);
 }
 const project=hubMode?path.split("/")[3]:(config.healthId||"pawdoku");
 calls.push({kind:"health",project});
 return waitForSource("health",{ok:true,json:async()=>({ok:true,project:{id:config.healthId||project}})},project);
};
const api=async path=>{
 const project=currentProjectId||"pawdoku";
 calls.push({kind:path,project});
 if(path==="/api/branches")return {branches:[{name:"main",default:true}]};
 if(path==="/api/worktrees")return waitForSource("worktrees",{worktrees:[{name:project}]},project);
 if(path==="/api/tasks")return waitForSource("summaries",{tasks:[{id:project}]},project);
 if(path.startsWith("/api/tasks/")){
   if(config.missing&&project==="pawdoku")throw Error("missing target");
   const id=config.wrongTask?"different-task":path.slice("/api/tasks/".length);
   return waitForSource("task",{task:{id,stage:"verify",archivedAt:config.archived?"date":""}},project);
 }
 throw Error("unexpected API "+path);
};
""" + implementation + r"""
function savedUi(project){
 return {...structuredClone(defaultUi),taskId:project+"-old-task",sourceText:project+" OLD BODY",
 discussionNote:project+" OLD NOTE",taskViews:{
  __new__:{...structuredClone(defaultUi),sourceText:project+" UNSENT NEW DRAFT",title:"new"},
  [project+"-old-task"]:{...structuredClone(defaultUi),discussionNote:project+" OLD NOTE"},
  [config.target]:{...structuredClone(defaultUi),discussionNote:"target note"}
 }};
}
storage.set(HUB_PROJECT_KEY,"pawdoku");
storage.set(uiStorageKey("pawdoku"),JSON.stringify(savedUi("pawdoku")));
storage.set(uiStorageKey("arrows"),JSON.stringify(savedUi("arrows")));
storage.set(UI_KEY_BASE,JSON.stringify(savedUi("single")));
let ui=loadUi();
const before=JSON.stringify([...storage]);
const realRender=render;
render=()=>{renderCount++;return realRender();};
(async()=>{
 const pending=boot();
 let afterSwitch=null;
 if(config.delay){
   await started;
   await switchProject("arrows");
   afterSwitch=JSON.stringify([...storage]);
   release();
 }
 await pending;
 process.stdout.write(JSON.stringify({
  task,ui,health,currentProjectId,calls,toasts,renderCount,polls,
  errorPanels:panels.map(x=>x.innerHTML),hidden:appShellEl.hidden,
  unchanged:before===JSON.stringify([...storage]),
  afterSwitchUnchanged:afterSwitch===JSON.stringify([...storage]),
  storedPawdoku:JSON.parse(storage.get(uiStorageKey("pawdoku"))),
  storedArrows:JSON.parse(storage.get(uiStorageKey("arrows"))),
  taskSummaries,projectWorktrees,
 }));
})().catch(error=>{console.error(error);process.exitCode=1;});
""")

    def test_full_boot_failures_preserve_every_draft_without_rendering_workspace(self):
        for config in (
            {"missing": True},
            {"wrongTask": True},
            {"single": True, "healthId": "other"},
            {"search": "?project=unknown&task=b1d56789-1234-4123-8123-123456789abc"},
            {"search": "?project=pawdoku"},
        ):
            with self.subTest(config=config):
                result = self.navigation_case(**config)
                self.assertTrue(result["unchanged"])
                self.assertEqual(result["renderCount"], 0)
                self.assertIsNone(result["task"])
                self.assertTrue(result["hidden"])
                self.assertEqual(len(result["errorPanels"]), 1)
                self.assertIn('href="/"', result["errorPanels"][0])
                self.assertIn("重试此链接", result["errorPanels"][0])
                self.assertEqual(result["storedPawdoku"]["taskViews"]["__new__"]["sourceText"],
                                 "pawdoku UNSENT NEW DRAFT")

    def test_success_uses_real_render_and_preserves_the_other_drafts(self):
        result = self.navigation_case(archived=True)
        self.assertEqual(result["renderCount"], 1)
        self.assertEqual(result["errorPanels"], [])
        self.assertEqual(result["ui"]["discussionNote"], "target note")
        self.assertTrue(result["ui"]["showArchived"])
        self.assertEqual(result["storedPawdoku"]["taskViews"]["__new__"]["sourceText"],
                         "pawdoku UNSENT NEW DRAFT")
        self.assertEqual(result["storedPawdoku"]["taskViews"]["pawdoku-old-task"]["discussionNote"],
                         "pawdoku OLD NOTE")

    def test_manager_requirement_cold_boot_prefills_only_its_own_draft_with_get(self):
        target = "b1d56789-1234-4123-8123-123456789abc"
        result = self.navigation_case(search=f"?project=pawdoku&newRequirement={target}")
        self.assertIsNone(result["task"])
        self.assertEqual(result["ui"]["taskId"], "")
        self.assertEqual(result["ui"]["managerRequirementId"], target)
        self.assertEqual(result["ui"]["title"], "From manager")
        self.assertEqual(result["ui"]["sourceUrl"], "https://example.feishu.cn/docx/prd")
        self.assertEqual(result["ui"]["workflowMode"], "standard")
        self.assertEqual(result["ui"]["intakeMode"], "new")
        self.assertEqual(result["ui"]["sourceType"], "link")
        self.assertEqual(result["storedPawdoku"]["taskViews"]["__new__"]["sourceText"], "pawdoku UNSENT NEW DRAFT")
        self.assertEqual(result["storedPawdoku"]["taskViews"]["pawdoku-old-task"]["discussionNote"], "pawdoku OLD NOTE")
        self.assertIn(f"__manager_new__:{target}", result["storedPawdoku"]["taskViews"])
        requests = [call for call in result["calls"] if call["kind"] == "manager-state"]
        self.assertEqual(requests, [{"kind": "manager-state", "path": "/api/task-manager/state?project=pawdoku",
                                     "project": "pawdoku", "method": "GET"}])
        self.assertFalse(any(call["kind"].startswith("/api/tasks/") for call in result["calls"]))
        self.assertEqual(result["renderCount"], 1)

    def test_manager_requirement_boot_failures_preserve_all_stored_drafts(self):
        search = "?project=pawdoku&newRequirement=b1d56789-1234-4123-8123-123456789abc"
        for config in ({"managerMissing": True}, {"bound": True}, {"managerFailure": True},
                       {"managerProject": "arrows"}, {"requirementProject": "arrows"},
                       {"single": True, "healthId": "other"}):
            with self.subTest(config=config):
                result = self.navigation_case(search=search, **config)
                self.assertTrue(result["unchanged"])
                self.assertEqual(result["renderCount"], 0)
                self.assertIsNone(result["task"])
                self.assertEqual(len(result["errorPanels"]), 1)

    def test_missing_or_unsafe_prd_never_falls_back_to_source_table(self):
        search = "?project=pawdoku&newRequirement=b1d56789-1234-4123-8123-123456789abc"
        for url in ("", "javascript:alert(1)", "data:text/html,evil", "/relative", "https://user:secret@example.com/doc"):
            with self.subTest(url=url):
                result = self.navigation_case(search=search, prdUrl=url)
                self.assertEqual(result["ui"]["sourceUrl"], "")
                self.assertEqual(result["ui"]["sourceType"], "link")
                self.assertEqual(result["errorPanels"], [])

    def test_manager_requirement_late_read_cannot_override_another_project(self):
        search = "?project=pawdoku&newRequirement=b1d56789-1234-4123-8123-123456789abc"
        for reject in (False, True):
            with self.subTest(reject=reject):
                result = self.navigation_case(search=search, delay="requirement", rejectLate=reject)
                self.assertEqual(result["currentProjectId"], "arrows")
                self.assertTrue(result["afterSwitchUnchanged"])
                self.assertEqual(result["ui"]["managerRequirementId"], "")
                self.assertEqual(result["errorPanels"], [])

    def test_late_success_and_failure_never_override_new_project_or_its_storage(self):
        for phase in ("health", "worktrees", "summaries", "task"):
            for rejected in (False, True):
                with self.subTest(phase=phase, rejected=rejected):
                    result = self.navigation_case(delay=phase, rejectLate=rejected)
                    self.assertEqual(result["currentProjectId"], "arrows")
                    self.assertEqual(result["task"]["id"], "arrows-old-task")
                    self.assertEqual(result["health"]["project"]["id"], "arrows")
                    self.assertEqual(result["errorPanels"], [])
                    self.assertFalse(result["hidden"])
                    self.assertTrue(result["afterSwitchUnchanged"])
                    self.assertEqual(result["renderCount"], 1)
                    self.assertEqual(result["taskSummaries"], [{"id": "arrows"}])
                    self.assertEqual(result["projectWorktrees"], [{"name": "arrows"}])
                    self.assertEqual(result["storedPawdoku"]["taskViews"]["__new__"]["sourceText"],
                                     "pawdoku UNSENT NEW DRAFT")


if __name__ == "__main__":
    unittest.main()
