import re
import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "requires Node.js")
class KnowledgeVersionSelectorUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = (Path(__file__).resolve().parents[1] / "app.js").read_text()
        names = ("openVersionSelection", "renderVersionChoice", "saveVersionSelection",
                 "versionDialogCurrent", "knowledgeProjectTarget", "isKnowledgeTargetCurrent",
                 "postKnowledgeToProject", "escapeHTML")
        cls.script = "\n".join(re.search(
            rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}",
            source, re.M | re.S,
        ).group() for name in names)

    def check_ui(self, scenario):
        script = """
const assert = require("node:assert/strict");
const elements = new Map();
const document = {querySelector(id) {
  if (!elements.has(id)) elements.set(id, {});
  return elements.get(id);
}};
const versionDialog = {open:false,close(){this.open=false;},showModal(){this.open=true;}};
const versionSelect = {}, versionError = {}, retryVersionButton = {}, saveVersionButton = {}, cancelVersionButton = {};
const hubProjects = [{id:"a",name:"Alpha"},{id:"b",name:"Beta"}];
let currentProjectId="a",hubMode=true,hubView="home",projectSelectionVersion=0,versionSelection=null;
const health={project:{id:"a"},knowledgeRepository:{}},ui={module:"knowledge-center"};
const event={preventDefault(){}}, writes=[],toasts=[],refreshed=[];
const showToast=message=>toasts.push(message),refreshKnowledgeCenter=async()=>refreshed.push(true);
const data = {enabled:true,currentVersion:"2.2.0",versions:[
  {version:"2.2.0",worktree:"/a/22",available:true},{version:"2.3.0",worktree:"/a/23",available:true},
  {version:"3.0.0",available:false,reason:"多个工作树"}]};
let read=async()=>data,write=async(project,version)=>({...data,currentVersion:version});
const apiForProject=async(project,path,options)=>{
  assert.equal(path,"/api/knowledge/versions");
  if (!options) return read(project);
  const {version}=JSON.parse(options.body);
  writes.push([project,version]);
  return write(project,version);
};
const api=path=>apiForProject("single",path);
const post=(path,payload)=>apiForProject("single",path,{body:JSON.stringify(payload)});
function choose(version){versionSelect.value=version;renderVersionChoice();}
""" + self.script + "\n(async()=>{\n" + scenario + "\n})().catch(e=>{console.error(e);process.exitCode=1;});"
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_hub_saves_only_user_confirmed_listed_version_to_target_project(self):
        self.check_ui("""
await openVersionSelection("b");
assert.equal(versionSelect.value,"2.2.0"); assert.equal(saveVersionButton.disabled,true);
choose("arbitrary"); await saveVersionSelection(event); assert.deepEqual(writes,[]);
choose("2.3.0"); assert.equal(saveVersionButton.disabled,false);
versionDialog.close(); await saveVersionSelection(event); assert.deepEqual(writes,[]);
await openVersionSelection("b"); choose("2.3.0");
let finish;write=()=>new Promise(resolve=>finish=resolve);
const saving=saveVersionSelection(event); await saveVersionSelection(event);
assert.deepEqual(writes,[["b","2.3.0"]]);
finish({...data,currentVersion:"2.3.0"});await saving;
assert.equal(versionDialog.open,false); assert.equal(toasts.length,1); assert.deepEqual(refreshed,[]);
""")

    def test_old_response_cannot_replace_another_project_or_commit_after_navigation(self):
        self.check_ui("""
let finish; read=id=>id==="a"?new Promise(resolve=>finish=resolve):data;
const old=openVersionSelection("a"); versionDialog.close(); await openVersionSelection("b");
choose("2.3.0"); finish({...data,currentVersion:"3.0.0"});await old;
assert.equal(versionSelect.value,"2.3.0");
projectSelectionVersion++;await saveVersionSelection(event);
assert.deepEqual(writes,[]);assert.equal(versionDialog.open,false);
""")

    def test_known_version_with_unavailable_checkout_can_be_set_current(self):
        self.check_ui("""
await openVersionSelection("b");
choose("3.0.0"); assert.equal(saveVersionButton.disabled,false);
const detail = document.querySelector("#versionWorktree").textContent;
assert.ok(detail.includes("多个工作树")); assert.ok(detail.includes("仍可设为当前版本"));
await saveVersionSelection(event); assert.deepEqual(writes,[["b","3.0.0"]]);
assert.equal(toasts.length,1);
""")

    def test_missing_current_or_failed_save_preserves_choice_for_recovery(self):
        self.check_ui("""
hubMode=false;hubView="project";currentProjectId="";
read=async()=>({...data,currentVersion:"1.0.0"});
await openVersionSelection();assert.equal(versionSelect.value,"");
assert.ok(document.querySelector("#versionProject").textContent.includes("1.0.0"));
assert.equal(saveVersionButton.disabled,true);
choose("2.3.0");write=async()=>{throw new Error("工作树发生变化");};
await saveVersionSelection(event);
assert.equal(versionDialog.open,true); assert.equal(retryVersionButton.hidden,false);
assert.equal(versionError.textContent,"工作树发生变化");assert.deepEqual(writes,[["single","2.3.0"]]);
assert.deepEqual(refreshed,[]);assert.deepEqual(toasts,[]);
""")
