import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node.js is required")
class ManualContinuationUiTests(unittest.TestCase):
    def test_published_scope_explicit_modes_and_stale_response(self):
        source = (Path(__file__).resolve().parents[1] / "app.js").read_text()
        handlers = []
        for name in ("renderManualContinuation", "changeManualContinuation"):
            handlers.append(re.search(rf"^  (?:async )?function {name}\(.*?^  \}}", source, re.M | re.S).group())
        script = """
const posts = [], dialogs = [];
let mode = "", currentProjectId = "A", projectSelectionVersion = 1;
const target = {base:"main",branch:"task",head:"1".repeat(40),path:"/isolated/task",existing:false};
let task = {id:"task",stage:"plan",plan:{status:"ready"},execution:{status:"idle"},manualContinuationBasis:{execute:"frozen"}};
let offer = {id:null,status:null,revision:"r1",enabled:false,canArm:true,basis:"frozen",target};
const window = {confirm(text){dialogs.push(text);return true;}};
const document = {querySelector:()=>({value:mode})};
const escapeHTML = value => String(value), showToast=()=>{};
const withAction = fn => fn();
const post = async (url,body) => {posts.push(body);return {task}};
let api = async () => ({offer});
const setTask = ()=>{};
const event = {currentTarget:{dataset:{kind:"execute",enabled:"true"}}};
""" + "\n".join(handlers) + """
(async () => {
  const first = renderManualContinuation();
  await changeManualContinuation(event);
  if(posts.length) throw new Error("missing mode accepted");
  mode = "challenge";
  await changeManualContinuation(event);
  offer = {...offer,basis:"replaced"};
  let stale=false;
  try {await changeManualContinuation(event);} catch (e) {stale=true;}
  api = async () => {currentProjectId="B";return {offer};};
  await changeManualContinuation(event);
  process.stdout.write(JSON.stringify({first,posts,dialogs,stale}));
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
        result = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=8, check=True)
        ui = json.loads(result.stdout)
        self.assertIn("请选择", ui["first"])
        self.assertTrue(ui["stale"])
        self.assertEqual(len(ui["posts"]), 1)
        sent = ui["posts"][0]
        self.assertEqual((sent["kind"], sent["mode"], sent["reviewMethod"], sent["revision"]),
                         ("execute", "standard", "challenge", "r1"))
        self.assertIn(sent["target"]["head"], ui["dialogs"][0])
        self.assertIn("/isolated/task", ui["dialogs"][0])
