from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Node.js required")
class GlobalSettingsUiTests(unittest.TestCase):
    def run_case(self, body: str) -> None:
        script = r'''
const assert = require('node:assert/strict');
const {createController, connectionsHTML} = require('./global-settings.js');
const response = (body, status=200) => ({ok: status>=200&&status<300,status,json:async()=>body});
const sample = (revision='r1') => ({
  revision, backgroundConnection:'api',
  defaults:{workflowMode:'standard',executionMode:'fast'},
  connections:[
    {id:'default',label:'默认 Codex 环境',model:'',reasoningEffort:'',effectiveModel:'gpt-6.2-sol'},
    {id:'api',label:'API 登录版',model:'',reasoningEffort:'',inheritedModel:'gpt-6.2-astra',effectiveModel:'gpt-6.2-astra',effectiveReasoningEffort:'ultra'},
  ]
});
(async()=>{
''' + body + r'''
console.log(JSON.stringify({ok:true}));
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result = subprocess.run([NODE, "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"ok": True})

    def test_hub_load_and_save_only_editable_fields_without_autosave(self):
        self.run_case(r'''
const calls=[], base=sample();
const c=createController(async(path, options)=>{
 calls.push({path,options});
 if(path==='/api/hub/projects')return response({token:'hub-token'});
 assert.equal(path,'/api/settings');
 assert.equal(options.headers['X-Requirement-Flow-Token'],'hub-token');
 if(options.method==='POST'){
   const payload=JSON.parse(options.body);
   assert.deepEqual(Object.keys(payload).sort(),['connections','defaults','revision']);
   assert.equal(payload.revision,'r1');
   assert.deepEqual(payload.defaults,{workflowMode:'direct',executionMode:'standard'});
   assert.equal(payload.connections.find(x=>x.id==='api').model,'gpt-6.2-sol');
   assert.equal(payload.connections.find(x=>x.id==='api').reasoningEffort,'high');
   assert.equal(payload.connections[0].model,'');
   assert.deepEqual(Object.keys(payload.connections[1]).sort(),['id','model','reasoningEffort']);
   return response({...base,...payload,revision:'r2'});
 }
 return response(base);
});
assert.equal(await c.load(),true);
assert.equal(c.state.dirty,false);
assert.equal(await c.save(),false);
c.setDefault('workflowMode','direct');c.setDefault('executionMode','standard');
c.setConnection('api','model','gpt-6.2-sol');c.setConnection('api','reasoningEffort','high');
assert.equal(c.state.dirty,true);assert.equal(calls.length,2);
assert.equal(await c.save(),true);assert.equal(calls.length,3);
assert.equal(c.state.dirty,false);assert.equal(c.state.current.revision,'r2');
assert.equal(c.state.error,'');
''')

    def test_standalone_fallback_and_expired_token_retry(self):
        self.run_case(r'''
let auth=0,reads=0;const calls=[];
const c=createController(async(path,options)=>{
 calls.push(path);
 if(path==='/api/hub/projects')return response({},403);
 if(path==='/api/health')return response({ok:false,token:'token-'+(++auth)});
 if(++reads===1)return response({error:'expired'},403);
 assert.equal(options.headers['X-Requirement-Flow-Token'],'token-2');
 return response(sample());
});
assert.equal(await c.load(),true);
assert.deepEqual(calls,['/api/hub/projects','/api/health','/api/settings','/api/hub/projects','/api/health','/api/settings']);
assert.equal(c.state.error,'');
''')

    def test_conflict_keeps_draft_and_blocks_overwrite_until_reload(self):
        self.run_case(r'''
let posts=0;const c=createController(async(path,options)=>{
 if(path==='/api/hub/projects')return response({token:'token'});
 if(options.method==='POST'){posts++;return response({error:'stale'},409);}
 return response(sample(posts?'r2':'r1'));
});
await c.load();c.setDefault('workflowMode','quick');
assert.equal(await c.save(),false);assert.equal(c.state.stale,true);
assert.equal(c.state.draft.defaults.workflowMode,'quick');assert.equal(c.state.dirty,true);
assert.equal(await c.save(),false);assert.equal(posts,1);
assert.equal(await c.load(),true);assert.equal(c.state.stale,false);assert.equal(c.state.dirty,false);
c.setDefault('executionMode','standard');assert.equal(c.state.dirty,true);
''')

    def test_pending_save_freezes_editing_and_rejects_duplicate_submission(self):
        self.run_case(r'''
let release,posts=0;const c=createController(async(path,options)=>{
 if(path==='/api/hub/projects')return response({token:'token'});
 if(options.method==='POST'){posts++;await new Promise(resolve=>release=resolve);return response({...sample('r2'),...JSON.parse(options.body),revision:'r2'});}
 return response(sample());
});
await c.load();c.setDefault('workflowMode','direct');
const saving=c.save();assert.equal(c.state.pending,'save');
c.setDefault('workflowMode','quick');assert.equal(c.state.draft.defaults.workflowMode,'direct');
assert.equal(await c.save(),false);assert.equal(posts,1);
release();assert.equal(await saving,true);assert.equal(c.state.dirty,false);
''')

    def test_failed_load_and_failed_save_do_not_discard_existing_draft(self):
        self.run_case(r'''
let fail=false;const c=createController(async(path,options)=>{
 if(fail)throw Error('离线');
 if(path==='/api/hub/projects')return response({token:'token'});
 if(options.method==='POST')return response({error:'模型名称无效'},400);
 return response(sample());
});
await c.load();c.setConnection('api','model','unknown model');
assert.equal(await c.save(),false);assert.equal(c.state.error,'模型名称无效');
assert.equal(c.state.draft.connections[1].model,'unknown model');
fail=true;assert.equal(await c.load(),false);assert.equal(c.state.error,'离线');
assert.equal(c.state.dirty,true);assert.equal(c.state.current.revision,'r1');
''')

    def test_malformed_settings_do_not_enable_form_and_model_text_is_escaped(self):
        self.run_case(r'''
const c=createController(async path=>response(path==='/api/hub/projects'?{token:'token'}:{...sample(),connections:[]}));
assert.equal(await c.load(),false);assert.equal(c.state.current,null);assert.match(c.state.error,/不完整/);
const data=sample();data.connections[1].label='<img src=x onerror=alert(1)>';
data.connections[1].model='" autofocus onfocus=alert(1)';
data.connections[1].effectiveModel='<script>alert(1)</script>';
const html=connectionsHTML(data);
assert.ok(html.startsWith('<div class="connection" data-connection="api"'));
assert.match(html,/默认后台连接/);assert.match(html,/其他连接/);
assert.doesNotMatch(html,/<img|<script/);assert.match(html,/&lt;img/);
assert.match(html,/value="&quot; autofocus/);
''')


if __name__ == "__main__":
    unittest.main()
