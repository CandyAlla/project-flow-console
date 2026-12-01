from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path


APP_PATH = Path(__file__).resolve().parents[1] / "task-manager.js"
NODE_BIN = shutil.which("node")


@unittest.skipUnless(NODE_BIN, "Node.js is required to execute task manager UI tests")
class TaskManagerPeopleUiTests(unittest.TestCase):
    def run_js(self, body: str) -> object:
        script = """
const assert = require('node:assert/strict');
const manager = require(process.argv[1]);
const memoryStorage = () => {
  const data = new Map();
  return {
    data, writes: 0,
    getItem(key) { return data.get(key) ?? null; },
    setItem(key, value) { this.writes++; data.set(key, value); },
  };
};
(async () => {
""" + body + """
})().then(result => process.stdout.write(JSON.stringify(result === undefined ? true : result)))
  .catch(error => { console.error(error); process.exitCode = 1; });
"""
        result = subprocess.run(
            [NODE_BIN, "-e", script, str(APP_PATH)],
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_added_people_and_selection_survive_reload_and_stay_in_their_project(self):
        self.run_js(r"""
const storage = memoryStorage();
const store = manager.createPeopleStore(() => storage);
assert.deepEqual(store.load('pawdoku'), {names:['张岚'], selected:'张岚'});
assert.deepEqual(store.add('pawdoku', '  @ 宁雯婷  '), {names:['张岚','宁雯婷'], selected:'宁雯婷'});
const reopened = manager.createPeopleStore(() => storage);
assert.deepEqual(reopened.load('pawdoku'), {names:['张岚','宁雯婷'], selected:'宁雯婷'});
assert.deepEqual(reopened.load('other-project'), {names:['张岚'], selected:'张岚'});
assert.deepEqual(reopened.select('pawdoku', '张岚'), {names:['张岚','宁雯婷'], selected:'张岚'});
assert.equal(manager.createPeopleStore(() => storage).load('pawdoku').selected, '张岚');
reopened.add('other-project', '王敏');
assert.deepEqual(reopened.load('pawdoku'), {names:['张岚','宁雯婷'], selected:'张岚'});
assert.deepEqual(reopened.load('other-project'), {names:['张岚','王敏'], selected:'王敏'});
""")

    def test_empty_duplicate_and_multiple_people_are_rejected_without_writes(self):
        self.run_js(r"""
const storage = memoryStorage();
const store = manager.createPeopleStore(() => storage);
store.add('pawdoku', 'Alice Chen');
const before = [...storage.data];
const writes = storage.writes;
for (const name of ['', '   ', '@', '张岚', ' @张岚 ', 'alice chen',
                    '甲,乙', '甲，乙', '甲、乙', '甲;乙', '甲；乙', '甲/乙', '甲|乙', '甲\n乙']) {
  assert.throws(() => store.add('pawdoku', name), /[\u4e00-\u9fff]/, name);
  assert.equal(storage.writes, writes, name);
  assert.deepEqual([...storage.data], before, name);
}
assert.throws(() => store.select('pawdoku', '尚未添加'), /[\u4e00-\u9fff]/);
assert.equal(storage.writes, writes);
assert.deepEqual(store.load('pawdoku'), {names:['张岚','Alice Chen'], selected:'Alice Chen'});
""")

    def test_all_people_selection_is_persistent_and_does_not_create_a_person(self):
        self.run_js(r"""
const storage = memoryStorage();
const store = manager.createPeopleStore(() => storage);
store.add('pawdoku', '宁雯婷');
assert.deepEqual(store.select('pawdoku', ''), {names:['张岚','宁雯婷'], selected:''});
assert.deepEqual(manager.createPeopleStore(() => storage).load('pawdoku'),
                 {names:['张岚','宁雯婷'], selected:''});
""")

    def test_storage_failure_is_reported_and_preserves_saved_people_and_selection(self):
        self.run_js(r"""
const storage = memoryStorage();
const store = manager.createPeopleStore(() => storage);
store.add('pawdoku', '宁雯婷');
const before = [...storage.data];
storage.setItem = () => { throw Error('QuotaExceededError'); };
assert.throws(() => store.add('pawdoku', '王敏'), /[\u4e00-\u9fff]/);
assert.throws(() => store.select('pawdoku', '张岚'), /[\u4e00-\u9fff]/);
assert.deepEqual([...storage.data], before);
assert.deepEqual(store.load('pawdoku'), {names:['张岚','宁雯婷'], selected:'宁雯婷'});
""")

    def test_owner_match_uses_whole_names_and_all_supported_coowner_separators(self):
        self.run_js(r"""
assert.equal(manager.ownerMatches('张岚', '张岚'), true);
for (const separator of [',','，','、',';','；','/','|','\r','\n']) {
  assert.equal(manager.ownerMatches('宁雯婷' + separator + ' @张岚 ', '张岚'), true, separator);
}
assert.equal(manager.ownerMatches('Alice Chen、Bob', 'alice chen'), true);
assert.equal(manager.ownerMatches('张岚岚', '张岚'), false);
assert.equal(manager.ownerMatches('张岚', '张'), false);
assert.equal(manager.ownerMatches('张兰', '张岚'), false);
assert.equal(manager.ownerMatches('', '张岚'), false);
assert.equal(manager.ownerMatches('', ''), true);
assert.equal(manager.ownerMatches('任何负责人', ''), true);
""")

    def test_person_scope_filters_list_summary_sidebar_but_preserves_full_version_for_analysis(self):
        self.run_js(r"""
const state = manager.normalizeState({requirements:[
  {id:'zhang', title:'张岚独立需求', version:'2.2.0', owner:'张岚', binding:{projectId:'pawdoku',taskId:'accepted'}},
  {id:'shared', title:'共同负责需求', version:'2.2.0', owner:'宁雯婷、@张岚', progress:{status:'blocked'}},
  {id:'ning', title:'宁雯婷独立需求', version:'2.2.0', owner:'宁雯婷'},
  {id:'similar', title:'姓名相似需求', version:'2.2.0', owner:'张岚岚'},
  {id:'unknown', title:'未指定负责人', version:'2.2.0', owner:''},
  {id:'next', title:'后续版本需求', version:'2.3.0', owner:'宁雯婷'}
], versionPrefs:{'2.2.0':'current','2.3.0':'planned','2.1.0':'archived'}}, 'pawdoku');
const entries = new Map([['accepted',{task:{stage:'verify',verification:{approved:true}}}]]);
const view = manager.deriveView(state, entries, 'pawdoku', '2.2.0', 'all', '', '张岚');
assert.deepEqual(view.rows.map(row=>row.requirement.id), ['zhang','shared']);
assert.deepEqual(view.visible.map(row=>row.requirement.id), ['zhang','shared']);
assert.deepEqual(view.counts, {total:2,accepted:1,attention:1,unlinked:1});
assert.deepEqual(view.groups.current.map(item=>[item.key,item.total,item.accepted]), [['2.2.0',2,1]]);
assert.deepEqual(view.groups.planned.map(item=>[item.key,item.total,item.accepted]), [['2.3.0',0,0]]);
assert.deepEqual(view.groups.archived.map(item=>[item.key,item.total]), [['2.1.0',0]]);
assert.deepEqual(view.versionRows.map(row=>row.requirement.id), ['zhang','shared','ning','similar','unknown']);
const narrowed = manager.deriveView(state, entries, 'pawdoku', '2.2.0', 'unlinked', '共同', '张岚');
assert.deepEqual(narrowed.visible.map(row=>row.requirement.id), ['shared']);
assert.equal(narrowed.counts.total, 2);
assert.equal(narrowed.versionRows.length, 5);
const empty = manager.deriveView(state, entries, 'pawdoku', '2.3.0', 'all', '', '张岚');
assert.equal(empty.selected, '2.3.0');
assert.equal(empty.rows.length, 0);
assert.deepEqual(empty.versionRows.map(row=>row.requirement.id), ['next']);
const all = manager.deriveView(state, entries, 'pawdoku', '2.2.0', 'all', '', '');
assert.equal(all.counts.total, 5);
assert.equal(all.visible.length, 5);
assert.equal(state.requirements.length, 6);
""")

    def test_mounted_page_adds_persists_switches_and_renders_the_person_scope(self):
        self.run_js(r"""
const storage = memoryStorage();
const tick = () => new Promise(resolve => setImmediate(resolve));
const states = {
  pawdoku: {sources:[{id:'s'}], versionPrefs:{'2.2.0':'current','2.3.0':'planned'}, requirements:[
    {id:'zhang', title:'张岚独立需求', version:'2.2.0', owner:'张岚'},
    {id:'li', title:'李明独立需求', version:'2.2.0', owner:'李明', progress:{status:'blocked'}},
    {id:'shared', title:'共同需求', version:'2.2.0', owner:'张岚、李明'},
    {id:'unassigned', title:'未分配需求', version:'2.2.0', owner:''},
    {id:'future', title:'李明下版需求', version:'2.3.0', owner:'李明'},
  ]},
  other: {sources:[{id:'other-s'}], versionPrefs:{'1.0':'current'}, requirements:[
    {id:'other-zhang', title:'另一项目需求', version:'1.0', owner:'张岚'},
  ]},
};
async function mountPage() {
  const elements = new Map(), handlers = {}, windowHandlers = {}, calls = [];
  const doc = {hidden:false, activeElement:null, getElementById:element,
    querySelectorAll:()=>[], addEventListener(name, fn) {handlers[name] = fn;}};
  function element(id) {
    if (!elements.has(id)) elements.set(id, {
      id, value:'', innerHTML:'', textContent:'', open:false, hidden:false, disabled:false,
      handlers:{}, dataset:{}, classList:{toggle(){}}, setAttribute(){},
      querySelector(){return null;}, querySelectorAll(){return [];}, contains(){return false;},
      addEventListener(name, fn){this.handlers[name] = fn;},
      showModal(){this.open = true;}, close(){this.open = false; this.handlers.close?.();},
      focus(){doc.activeElement = this;},
    });
    return elements.get(id);
  }
  const win = {document:doc, localStorage:storage, location:{href:'http://local/manager?project=pawdoku'},
    history:{replaceState(){}}, setInterval:()=>1, clearInterval(){}, addEventListener(name, fn){windowHandlers[name] = fn;},
    setTimeout, clearTimeout,
    async fetch(path, options) {
      calls.push({path, method:options.method});
      let payload;
      if (path.endsWith('/context')) payload = {projects:[{id:'pawdoku'},{id:'other'}], mode:'single'};
      else if (path.includes('/state?')) payload = states[new URL(path, 'http://local').searchParams.get('project')];
      else if (path === '/api/tasks') payload = {tasks:[]};
      else throw Error('Unexpected request ' + path);
      return {ok:true, status:200, json:async()=>payload};
    },
  };
  const controller = manager.mount(win);
  await tick(); await tick();
  return {controller, element, handlers, windowHandlers, calls};
}
const rowIds = page => [...page.element('requirement-list').innerHTML.matchAll(/data-select="([^"]+)"/g)].map(match=>match[1]);
const summary = page => [...page.element('summary').innerHTML.matchAll(/<strong>(\d+)<\/strong>/g)].map(match=>Number(match[1]));
const sidebarCount = (page, version) => {
  const chunk = page.element('versions').innerHTML.split('data-version="'+version+'"')[1]?.split('</button>')[0];
  return chunk?.match(/title="已验收 \/ 总需求">([^<]+)</)?.[1];
};
const selectPerson = (page, name) => page.element('person-select').handlers.change({target:{value:name}});

const initial = await mountPage();
assert.equal(initial.element('person-select').value, '张岚');
assert.deepEqual(rowIds(initial), ['zhang','shared']);
assert.deepEqual(summary(initial), [2,0,0,2]);
assert.equal(sidebarCount(initial, '2.3.0'), '0/0');
assert.match(initial.element('version-header').innerHTML, /分析当前版本（4 项）/);
initial.element('add-person').handlers.click();
assert.equal(initial.element('person-dialog').open, true);
initial.element('person-name').value = '李明';
initial.element('person-form').handlers.submit({preventDefault(){}});
assert.equal(initial.element('person-dialog').open, false);
assert.equal(initial.element('person-select').value, '李明');
assert.deepEqual(rowIds(initial), ['li','shared']);
assert.deepEqual(summary(initial), [2,0,1,2]);
assert.equal(sidebarCount(initial, '2.2.0'), '0/2');
assert.equal(sidebarCount(initial, '2.3.0'), '0/1');
assert.match(initial.element('version-header').innerHTML, /分析当前版本（4 项）/);

const reloaded = await mountPage();
assert.equal(reloaded.element('person-select').value, '李明');
assert.deepEqual(rowIds(reloaded), ['li','shared']);
const button = {dataset:{select:'li'}, hasAttribute(){return false;}};
await reloaded.handlers.click({target:{closest:selector=>selector==='button'?button:null}});
assert.equal(reloaded.controller.model.selectedRequirement, 'li');
assert.equal(reloaded.element('detail-panel').hidden, false);
selectPerson(reloaded, '张岚');
assert.equal(reloaded.controller.model.selectedRequirement, '');
assert.equal(reloaded.element('detail-panel').hidden, true);
assert.deepEqual(rowIds(reloaded), ['zhang','shared']);
assert.deepEqual(summary(reloaded), [2,0,0,2]);
selectPerson(reloaded, '');
assert.deepEqual(rowIds(reloaded), ['zhang','li','shared','unassigned']);
assert.deepEqual(summary(reloaded), [4,0,1,4]);
assert.equal(sidebarCount(reloaded, '2.2.0'), '0/4');
assert.match(reloaded.element('version-header').innerHTML, /分析当前版本（4 项）/);

await reloaded.element('project-select').handlers.change({target:{value:'other'}});
assert.equal(reloaded.element('person-select').value, '张岚');
assert.doesNotMatch(reloaded.element('person-select').innerHTML, /李明/);
assert.deepEqual(rowIds(reloaded), ['other-zhang']);
await reloaded.element('project-select').handlers.change({target:{value:'pawdoku'}});
assert.equal(reloaded.element('person-select').value, '');
assert.match(reloaded.element('person-select').innerHTML, /李明/);
assert.deepEqual(rowIds(reloaded), ['zhang','li','shared','unassigned']);
reloaded.element('progress-dialog').open = true;
reloaded.element('progress-note').value = '尚未保存的进度说明';
selectPerson(initial, '李明');
reloaded.windowHandlers.storage({key:[...storage.data.keys()][0]});
assert.equal(reloaded.element('progress-dialog').open, true);
assert.equal(reloaded.element('progress-note').value, '尚未保存的进度说明');
assert.equal(reloaded.element('person-select').value, '李明');
assert.deepEqual(rowIds(reloaded), ['li','shared']);
assert.ok([...initial.calls, ...reloaded.calls].every(call=>call.method === 'GET'));
""")


if __name__ == "__main__":
    unittest.main()
