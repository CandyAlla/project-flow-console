"""Exercise the actual form and event handlers in an isolated Node DOM double."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest


class ReleaseFormsTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node required")
    def test_form_import_save_review_revoke(self):
        source = Path(__file__).resolve().parents[1] / "release-evidence.js"
        script = r"""
const assert = require("node:assert/strict");
class El {
  constructor(t) { this.tag = t; this.children=[]; this.events={}; this.value=""; this.textContent=""; this.isConnected=true; }
  setAttribute(k,v) {this[k]=v}
  addEventListener(k,f) {this.events[k]=f}
  append(...children) {
    if(this.tag==="select" && !this.children.length) this.value = children[0].value;
    this.children.push(...children);
  }
  replaceChildren(...items) {this.children.forEach(c=>c.isConnected=false);this.children=items}
  get valueAsNumber() {return Number(this.value)}
  get all() {return [this,...this.children.flatMap(c=>c.all)]}
  querySelectorAll(q) {return this.all.filter(c=>q.split(",").includes(c.tag))}
  find(key,value) {return this.all.find(c=>c[key]===value)}
  fire(name) {return this.events[name]({preventDefault(){}})}
}
global.Option=class extends El {constructor(t,v){super("option");this.value=v;this.textContent=t}};
global.document={createElement:t=>new El(t)};
global.window={prompt:()=>"重复"};
require(process.argv[1]);
const container=new El("main");
const panel=p=>({platform:p,issues:[],active:[],comparisons:[],device:{cases:[],failures:[]}});
const initial={projectId:"demo",taskId:"a",platforms:[panel("android"),panel("ios")],history:[],knowledge:[],basis:"start"};
const calls=[];
const submit=async payload=>{
  calls.push(payload);
  const item={...payload,state:"当前",id:"row",recordedAt:"2026-01-02T01:00Z"};
  const next=structuredClone(initial);
  next.basis="updated";
  next.history.push(item);
  if(payload.kind!=="revoke") next.platforms[1].active.push(item);
  return next;
};
(async()=>{
 window.ReleaseEvidence.render(container,initial,submit);
 const type=container.find("aria-label","记录类别");
 const platform=container.find("aria-label","记录平台");
 platform.value="ios";
 platform.fire("change");
 for (const option of type.children) {
   type.value=option.value; type.fire("change");
   assert(container.find("tag","form").find("name","source"));
 }
 type.value="applicability";type.fire("change");
 const area=container.find("aria-label","本地汇总 JSON");
 const load=container.find("textContent","填入并核对");
 const raw={area:"backend",reason:"<img src=x>",source:"PRD-42"};
 area.value=JSON.stringify({...raw,verified:true});load.fire("click");
 assert.equal(container.find("name","source").value,"");
 area.value=JSON.stringify(raw);load.fire("click");
 assert.equal(container.find("name","source").value,"PRD-42");
 assert.equal(calls.length,0);
 const form=container.find("tag","form");
 form.fire("submit");form.fire("submit");
 await new Promise(resolve=>setImmediate(resolve));
 assert.equal(calls.length,1);
 assert.deepEqual(calls[0],{platform:"ios",kind:"applicability",basis:"start",data:raw});
 assert.equal(container.find("tag","img"),undefined);
 assert(container.find("textContent","<img src=x>"));
 container.find("textContent","撤销").fire("click");
 await new Promise(resolve=>setImmediate(resolve));
 assert.deepEqual(calls[1],{platform:"ios",kind:"revoke",basis:"updated",data:{eventId:"row",reason:"重复"}});
 console.log(JSON.stringify(calls.length));
})().catch(error=>{console.error(error);process.exitCode=1});
"""
        result = subprocess.run(["node", "-e", script, str(source)], capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), 2)
