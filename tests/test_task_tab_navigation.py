"""Task-manager navigation exercises real sender and receiver code across fake tabs."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


def app_function(name):
    source = (ROOT / "app.js").read_text()
    return re.search(
        rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", source, re.M | re.S
    ).group()


@unittest.skipUnless(NODE, "Node.js required")
class TaskTabNavigationTests(unittest.TestCase):
    def run_case(self, body):
        receiver = "\n".join(app_function(name) for name in (
            "parseTaskLink", "openTaskFromManager", "setupTaskManagerNavigation",
        ))
        script = (
            "const receiverSource=" + json.dumps(receiver) + ";\n"
            + "const {createTaskNavigator}=require("
            + json.dumps(str(ROOT / "task-manager.js")) + ");\n"
            + r"""
const assert=require("node:assert/strict"), vm=require("node:vm");
const target="b1d56789-1234-4123-8123-123456789abc";
const nextTask="a1d56789-1234-4123-8123-123456789abc";
const messages=[], channels=[], windows=[], navigations=[], timers=new Map();
let clock=0, timerId=0;
let nativeFocusEnabled=false, focusFailure="";
const focusRequests=[];
const drain=async()=>{for(let i=0;i<30;i++)await Promise.resolve();};
const advance=async(ms)=>{
  clock+=ms;
  for(const [id,t] of [...timers])if(t.at<=clock){timers.delete(id);t.fn();}
  await drain();
};
class Channel {
  constructor(name){this.name=name;this.closed=false;channels.push(this);}
  postMessage(data){
    messages.push(structuredClone(data));
    for(const channel of channels){
      if(channel!==this&&!channel.closed&&channel.name===this.name){
        queueMicrotask(()=>channel.onmessage?.({data:structuredClone(data)}));
      }
    }
  }
  close(){this.closed=true;}
}
const managerWindow={
  BroadcastChannel:Channel,
  setTimeout(fn,delay){const id=++timerId;timers.set(id,{fn,at:clock+delay});return id;},
  clearTimeout(id){timers.delete(id);},
  open(href,name){
    const child={href,name,closed:false,focusCalls:0,location:{href},focus(){this.focusCalls++;}};
    windows.push(child);return child;
  }
};
function peer(id,options={}){
  const config={id,project:"pawdoku",task:"old-task",hub:true,projects:["pawdoku","arrows"],
    lastActive:10,focused:false,busy:false,...options};
  const realm=vm.createContext({
    URL,URLSearchParams,encodeURIComponent,console,Date:{now:()=>config.lastActive},
    NOTIFICATION_TAB_ID:id,busy:config.busy,hubMode:config.hub,
    currentProjectId:config.project,health:{project:{id:config.project}},
    hubProjects:config.projects.map(id=>({id})),task:{id:config.task},ui:{},
    saved:0,rendered:0,focusCalls:0,uuidCount:0,replaced:[],calls:[],
    document:{getElementById:()=>null,hasFocus:()=>config.focused},
    saveUi(){realm.saved++;},render(){realm.rendered++;},
    findManagerCreatedTask(){return config.createdTaskId||"";},schedulePoll(){},
    async openNewRequirementFromManager(target){
      realm.currentProjectId=target.projectId;realm.task=null;realm.ui.managerRequirementId=target.requirementId;navigations.push(id);
    },
    window:{
      BroadcastChannel:Channel,location:{origin:"http://local.test",href:"http://local.test/"},
      crypto:{randomUUID(){realm.uuidCount++;return "00000000-0000-4000-8000-"+String(realm.uuidCount).padStart(12,"0");}},
      focus(){realm.focusCalls++;},addEventListener(){},removeEventListener(){},
      history:{state:null,replaceState(a,b,url){realm.replaced.push(url);realm.window.location.href=new URL(url,realm.window.location.origin).href;}}
    },
    async switchProject(projectId,taskId){
      realm.calls.push({projectId,taskId});navigations.push(id);
      if(config.failure)throw Error(config.failure);
      realm.currentProjectId=projectId;realm.task={id:taskId,archivedAt:config.archived?"date":""};
    },
    async switchTask(taskId){
      realm.calls.push({taskId});navigations.push(id);
      if(config.failure)throw Error(config.failure);
      realm.task={id:taskId,archivedAt:config.archived?"date":""};
    }
  });
  vm.runInContext(receiverSource+"\nsetupTaskManagerNavigation();",realm);
  return realm;
}
const navigator=createTaskNavigator(managerWindow,()=>{},{
 nativeFocusEnabled:()=>nativeFocusEnabled,
 async focusExisting(projectId,href){focusRequests.push({projectId,href});if(focusFailure)throw Error(focusFailure);return {focused:true};}
});
function startOpen(taskId=target){
  const result={done:false};
  result.promise=navigator.open("pawdoku",taskId).then(
    value=>{result.done=true;result.value=value;},
    error=>{result.done=true;result.error=error.message;});
  return result;
}
"""
            + "\n(async()=>{\n" + body
            + "\nconsole.log(JSON.stringify({ok:true}));"
            + "\n})().catch(error=>{console.error(error);process.exitCode=1;});"
        )
        completed = subprocess.run(
            [NODE, "-e", script], capture_output=True, text=True, timeout=10
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout), {"ok": True})

    def test_exact_task_page_wins_and_only_one_page_navigates(self):
        self.run_case("""
const other=peer("other",{project:"arrows",lastActive:1000});
const recent=peer("recent",{lastActive:900});
const exact=peer("exact",{task:target,lastActive:1});
const result=startOpen();await drain();await advance(500);await result.promise;
assert.deepEqual(navigations,["exact"]);
assert.equal(windows.length,0);
assert.deepEqual(result.value,{reused:true,focused:false});
assert.equal(exact.replaced[0],"/?project=pawdoku&task="+target);
assert.equal(other.calls.length,0);assert.equal(recent.calls.length,0);
""")

    def test_same_project_page_wins_over_more_recent_other_project(self):
        self.run_case("""
peer("other",{project:"arrows",lastActive:1000});
peer("same",{lastActive:1});
const result=startOpen();await drain();await advance(500);await result.promise;
assert.deepEqual(navigations,["same"]);assert.equal(windows.length,0);
""")

    def test_no_receiver_opens_one_fallback_window_and_reuses_it(self):
        self.run_case("""
const first=startOpen();await advance(500);await first.promise;
assert.equal(windows.length,1);
assert.equal(windows[0].location.href,"/?project=pawdoku&task="+target);
const second=startOpen(nextTask);await advance(500);await second.promise;
assert.equal(windows.length,1);
assert.equal(windows[0].location.href,"/?project=pawdoku&task="+nextTask);
assert.equal(second.value.reused,false);
""")

    def test_discovered_page_timeout_does_not_open_a_duplicate(self):
        self.run_case("""
const silent=new Channel("dev-conductor-task-navigation-v1");
silent.onmessage=({data})=>{
  if(data.type==="discover")silent.postMessage({type:"available",
    requestId:data.requestId,tabId:"silent",projectId:"pawdoku",taskId:target});
};
const result=startOpen();await drain();await advance(500);
assert.equal(result.done,false);assert.equal(windows.length,0);
await advance(60000);await result.promise;
assert.match(result.error,/原标签页/);assert.equal(windows.length,0);
assert.equal(messages.filter(x=>x.type==="open").length,1);
""")

    def test_busy_or_failed_receiver_reports_error_without_opening_another_page(self):
        for options, expected in (
            ({"busy": True}, "正在处理"),
            ({"failure": "服务暂不可用"}, "服务暂不可用"),
        ):
            with self.subTest(options=options):
                self.run_case(
                    "const app=peer('busy'," + json.dumps(options) + ");\n"
                    + """
const result=startOpen();await drain();await advance(500);await result.promise;
assert.equal(windows.length,0);
assert.ok(result.error.includes(EXPECTED));
if(app.busy)assert.equal(app.calls.length,0);
""".replace("EXPECTED", json.dumps(expected))
                )

    def test_single_project_receiver_never_claims_another_project(self):
        self.run_case("""
const wrong=peer("wrong",{hub:false,project:"arrows"});
const right=peer("right",{hub:false,project:"pawdoku"});
const result=startOpen();await drain();await advance(500);await result.promise;
assert.deepEqual(navigations,["right"]);
assert.equal(wrong.calls.length,0);assert.equal(windows.length,0);
assert.deepEqual(right.calls[0],{taskId:target});
""")

    def test_receiver_ignores_foreign_origin_bad_ids_and_unselected_open(self):
        self.run_case("""
const app=peer("actual");
const sender=new Channel("dev-conductor-task-navigation-v1");
for(const href of [
  "https://elsewhere.test/?project=pawdoku&task="+target,
  "/manager?project=pawdoku&task="+target,
  "/?project=unknown&task="+target,
  "/?project=pawdoku&task=not-a-uuid",
  "/?project=pawdoku&task="+target+"&task="+nextTask
])sender.postMessage({type:"open",requestId:"invalid",tabId:"actual",href});
sender.postMessage({type:"open",requestId:"other",tabId:"someone-else",
  href:"/?project=pawdoku&task="+target});
await drain();
assert.equal(app.calls.length,0);assert.equal(app.saved,0);
assert.equal(messages.filter(x=>x.type==="opened").length,0);
""")

    def test_repeat_click_while_navigation_pending_does_not_start_another_request(self):
        self.run_case("""
peer("app");
const first=startOpen();const second=startOpen(nextTask);await drain();
assert.match(second.error,/正在定位/);
await advance(500);await first.promise;
assert.deepEqual(navigations,["app"]);assert.equal(windows.length,0);
""")

    def test_receiver_rejects_second_manager_request_while_first_is_opening(self):
        self.run_case("""
const app=peer("app");
let release;
app.switchProject=async(projectId,taskId)=>{
  navigations.push(taskId);
  await new Promise(resolve=>release=resolve);
  app.currentProjectId=projectId;app.task={id:taskId};
};
const sender=new Channel("dev-conductor-task-navigation-v1");
const request=(requestId,taskId)=>sender.postMessage({type:"open",requestId,tabId:"app",
  href:"/?project=pawdoku&task="+taskId});
request("first",target);await drain();
request("second",nextTask);await drain();
assert.deepEqual(navigations,[target]);
assert.match(messages.find(x=>x.type==="opened"&&x.requestId==="second").error,/正在处理/);
release();await drain();
assert.equal(messages.find(x=>x.type==="opened"&&x.requestId==="first").error,undefined);
assert.equal(app.task.id,target);
""")

    def test_native_focus_is_default_off_and_does_not_mark_or_call_local_control(self):
        self.run_case("""
const app=peer('app');const result=startOpen();await drain();await advance(500);await result.promise;
assert.equal(focusRequests.length,0);assert.equal(app.uuidCount,0);
assert.equal(messages.find(x=>x.type==='open').nativeFocus,undefined);
assert.ok(!messages.find(x=>x.type==='opened').focusUrl);
assert.deepEqual(result.value,{reused:true,focused:false});
""")

    def test_native_focus_uses_fresh_marker_on_actual_destination_and_preserves_existing_tab(self):
        self.run_case("""
nativeFocusEnabled=true;const app=peer('app');
const first=startOpen();await drain();await advance(500);await first.promise;
assert.equal(windows.length,0);assert.equal(app.uuidCount,1);
assert.equal(messages.find(x=>x.type==='open').nativeFocus,true);
assert.deepEqual(first.value,{reused:true,focused:true});
assert.equal(focusRequests[0].projectId,'pawdoku');
assert.equal(focusRequests[0].href,app.window.location.href);
assert.ok(focusRequests[0].href.includes('task='+target+'#dc-focus='));
const second=startOpen(nextTask);await drain();await advance(500);await second.promise;
assert.equal(app.uuidCount,2);assert.equal(focusRequests.length,2);
assert.notEqual(new URL(focusRequests[0].href).hash,new URL(focusRequests[1].href).hash);
assert.ok(focusRequests[1].href.includes('task='+nextTask+'#dc-focus='));
assert.deepEqual(navigations,['app','app']);assert.equal(windows.length,0);
""")

    def test_native_focus_follows_actual_task_when_new_requirement_reopens_created_task(self):
        self.run_case("""
nativeFocusEnabled=true;peer('app',{createdTaskId:nextTask});
const opening=navigator.openNew('pawdoku',target);await drain();await advance(500);const result=await opening;
assert.deepEqual(result,{reused:true,focused:true});assert.equal(focusRequests.length,1);
const href=new URL(focusRequests[0].href);
assert.equal(href.searchParams.get('task'),nextTask);assert.equal(href.searchParams.has('newRequirement'),false);
assert.equal(windows.length,0);
""")

    def test_native_focus_new_requirement_and_existing_foreground_do_not_change_navigation(self):
        self.run_case("""
nativeFocusEnabled=true;const app=peer('app');
const opening=navigator.openNew('pawdoku',target);await drain();await advance(500);const result=await opening;
assert.deepEqual(result,{reused:true,focused:true});
assert.equal(new URL(focusRequests[0].href).searchParams.get('newRequirement'),target);
assert.equal(app.ui.managerRequirementId,target);assert.equal(app.task,null);
assert.equal(windows.length,0);
""")
        self.run_case("""
nativeFocusEnabled=true;const app=peer('app',{focused:true});
const result=startOpen();await drain();await advance(500);await result.promise;
assert.deepEqual(result.value,{reused:true,focused:true});assert.equal(app.uuidCount,0);assert.equal(focusRequests.length,0);
""")

    def test_native_focus_failure_preserves_navigation_without_duplicate_or_second_navigation(self):
        self.run_case("""
nativeFocusEnabled=true;focusFailure='macOS未授权控制Google Chrome';const app=peer('app');
const result=startOpen();await drain();await advance(500);await result.promise;
assert.equal(result.error,undefined);assert.equal(result.value.reused,true);assert.equal(result.value.focused,false);
assert.equal(result.value.focusError,focusFailure);assert.equal(app.task.id,target);
assert.equal(windows.length,0);assert.deepEqual(navigations,['app']);assert.equal(focusRequests.length,1);
""")

    def test_native_focus_old_receiver_explains_refresh_and_failed_navigation_never_focuses(self):
        self.run_case("""
nativeFocusEnabled=true;
const old=new Channel('dev-conductor-task-navigation-v1');
old.onmessage=({data})=>{
 if(data.type==='discover')old.postMessage({type:'available',requestId:data.requestId,tabId:'old',projectId:'pawdoku',taskId:target});
 if(data.type==='open')old.postMessage({type:'opened',requestId:data.requestId,tabId:'old',focused:false});
};
const result=startOpen();await drain();await advance(500);await result.promise;
assert.match(result.value.focusError,/刷新原任务页/);assert.equal(result.value.reused,true);
assert.equal(focusRequests.length,0);assert.equal(windows.length,0);
""")
        self.run_case("""
nativeFocusEnabled=true;const app=peer('app',{failure:'读取失败'});
const result=startOpen();await drain();await advance(500);await result.promise;
assert.equal(result.error,'读取失败');assert.equal(focusRequests.length,0);assert.equal(app.uuidCount,0);assert.equal(windows.length,0);
""")

    def test_marker_error_preserves_successful_navigation_without_native_focus_request(self):
        self.run_case("""
nativeFocusEnabled=true;const app=peer('app');app.window.crypto={};
const result=startOpen();await drain();await advance(500);await result.promise;
assert.equal(result.error,undefined);assert.match(result.value.focusError,/无法生成前台切换标识/);
assert.equal(app.task.id,target);assert.equal(focusRequests.length,0);assert.equal(windows.length,0);
""")


if __name__ == "__main__":
    unittest.main()
