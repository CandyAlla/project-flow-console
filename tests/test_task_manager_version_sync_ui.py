from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import unittest


APP_PATH = Path(__file__).resolve().parents[1] / "task-manager.js"
NODE_BIN = shutil.which("node")


@unittest.skipUnless(NODE_BIN, "Node.js is required to execute task manager UI tests")
class TaskManagerVersionSyncUiTests(unittest.TestCase):
    def run_js(self, body: str) -> object:
        script = """
const assert = require('node:assert/strict');
const manager = require(process.argv[1]);
async function sync(updateSummary, requirements, initialRequirements = []) {
 const sources = [{id:'source', name:'个人需求'}];
 const state = {revision:1,sources,requirements:initialRequirements};
 const controller = manager.createController(async path => {
  if(path.endsWith('/context'))return {projects:[{id:'p'}],mode:'single'};
  if(path.includes('/state?'))return state;
  if(path==='/api/tasks')return {tasks:[]};
  if(path.endsWith('/source/update'))return {
   state:{...state,revision:2,requirements},updateSummary
  };
  throw Error('Unexpected '+path);
 });
 await controller.initialize();
 controller.model.selectedVersion = initialRequirements[0]?.version || '';
 await controller.updateSources();
 return controller.model;
}
(async () => {
""" + body + """
})().then(result => process.stdout.write(JSON.stringify(result === undefined ? true : result)))
  .catch(error => { console.error(error); process.exitCode = 1; });
"""
        result = subprocess.run(
            [NODE_BIN, "-e", script, str(APP_PATH)], text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_discovery_reports_latest_imported_version_not_unused_schema_option(self) -> None:
        self.run_js(r"""
const requirements = ['1.18.0','1.19.0','1.20.0'].map((version,i)=>({id:'r'+i,version}));
const model = await sync({added:1,updated:0,retained:0,pending:0,
 versions:['1.18.0','1.20.0','1.19.0'],
 versionSync:{mode:'newer_versions',addedVersions:['1.20.0','2.1.0']}
},requirements);
assert.match(model.notice,/已检查 1 个来源的新版本/);
assert.match(model.notice,/本次同步的最新版本为 1\.20\.0/);
assert.ok(!model.notice.includes('2.1.0'));
assert.equal(model.selectedVersion,'1.20.0');
assert.equal(model.error,'');
""")

    def test_zero_changes_still_reports_the_actual_synced_version(self) -> None:
        self.run_js(r"""
const requirements = [{id:'r',version:'1.19.0'}];
const model = await sync({added:0,updated:0,retained:0,pending:0,
 versions:['1.19.0'],versionSync:{mode:'newer_versions',addedVersions:[]}
},requirements,requirements);
assert.match(model.notice,/新增 0 条，更新 0 条/);
assert.match(model.notice,/本次同步的最新版本为 1\.19\.0/);
""")

    def test_empty_source_does_not_claim_retained_or_schema_versions_were_synced(self) -> None:
        self.run_js("""
const requirements = [{id:'old',version:'1.19.0'}];
const model = await sync({added:0,updated:0,retained:1,pending:0,
 versions:[],versionSync:{mode:'newer_versions',addedVersions:['1.20.0','2.1.0']}
},requirements,requirements);
assert.match(model.notice,/已检查 1 个来源的新版本/);
assert.match(model.notice,/当前没有符合条件的需求/);
assert.ok(!model.notice.includes('本次同步的最新版本'));
assert.ok(!model.notice.includes('1.20.0'));
assert.ok(!model.notice.includes('2.1.0'));
assert.equal(model.selectedVersion,'1.19.0');
""")

    def test_old_server_or_unknown_mode_does_not_claim_automatic_discovery(self) -> None:
        self.run_js("""
for(const versionSync of [undefined,{mode:'view_only'},{mode:'unknown'}]){
 const model = await sync({added:1,updated:0,retained:0,pending:0,
  versions:['1.19.0'],versionSync
 },[{id:'r',version:'1.19.0'}]);
 assert.match(model.notice,/更新完成/);
 assert.ok(!model.notice.includes('已检查'));
 assert.ok(!model.notice.includes('本次同步的最新版本'));
}
""")


if __name__ == "__main__":
    unittest.main()
