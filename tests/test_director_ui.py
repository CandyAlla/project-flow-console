from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
HARNESS = r"""
const assert = require('node:assert/strict');
const manager = require(process.argv[1]);
const tick = () => new Promise(resolve => setImmediate(resolve));
const elements = new Map(), docHandlers = {}, writes = [], snapshots = new Map();
const element = id => {
  if (!elements.has(id)) elements.set(id, {
    id, value: '', innerHTML: '', open: false, handlers: {}, classList: {toggle() {}},
    setAttribute() {}, querySelector() {return null}, querySelectorAll() {return []},
    addEventListener(name, fn) {this.handlers[name] = fn},
    showModal() {this.open = true}, close() {this.open = false; this.handlers.close?.()},
  });
  return elements.get(id);
};
let readOverride, writeOverride, analysisRead, poll;
const analysisReads = [], capabilities = {};
const analysisReason = '正在核对版本需求的依赖与代码交叉。';
const req = (version, id) => ({id, version, title: '需求 '+id, owner:'张岚'});
const requirements = [req('1', 'first'), req('1', 'other'), req('2', 'later')];
for (const version of ['1','2']) {
  snapshots.set(version, {projectId:'p', version, enabled:false, autoEnroll:false, owner:'',
    items: requirements.filter(r => r.version === version).map(r => ({
      requirementId:r.id, selected:false, status:'', reason:'', taskId:'', canDeselect:true,
    }))});
}
const reply = (value, status = 200) => ({ok:status === 200, status, json: async () => structuredClone(value)});
const doc = {getElementById:element, hidden:false, querySelectorAll() {return []},
  addEventListener(name, fn) {docHandlers[name] = fn}};
const win = {document:doc, location:{href:'http://localhost/manager'}, history:{replaceState() {}},
  setInterval(fn) {poll = fn; return 1}, clearInterval() {}, setTimeout, clearTimeout, addEventListener() {},
  async fetch(path, options) {
    const url = new URL(path, win.location.href);
    if (path.endsWith('/context')) return reply({versionDirector:true, projects:[{id:'p'}], mode:'single', token:'my-token', ...capabilities});
    if (path.includes('/state?')) return reply({revision:1, sources:[{id:'s'}], requirements});
    if (path === '/api/tasks') return reply({tasks:[]});
    assert.equal(options.headers['X-Requirement-Flow-Token'], 'my-token');
    if (options.method === 'GET') {
      if (url.pathname === '/api/task-manager/analysis') {
        assert.equal(url.searchParams.get('project'), 'p');
        const version = url.searchParams.get('version');
        analysisReads.push(version);
        return analysisRead ? analysisRead(version) : reply({analysis:null});
      }
      assert.equal(url.pathname, '/api/task-manager/director');
      assert.equal(url.searchParams.get('projectId'), 'p');
      const version = url.searchParams.get('version');
      return readOverride ? readOverride(version) : reply(snapshots.get(version));
    }
    const body = JSON.parse(options.body), snapshot = snapshots.get(body.version);
    writes.push({path, body});
    if (writeOverride) return writeOverride(path, body);
    if (path.endsWith('/settings')) Object.assign(snapshot, body);
    else if (path.endsWith('/select')) Object.assign(snapshot.items.find(i=>i.requirementId === body.requirementId),
      {selected:body.selected, status:body.selected ? 'queued' : ''});
    else if (path.endsWith('/queue')) for (const {requirementId, selected} of body.changes)
      Object.assign(snapshot.items.find(i => i.requirementId === requirementId), {selected, status:selected ? 'queued' : ''});
    else throw Error(path);
    return reply(snapshot);
  },
};
const click = (id, dataset = {}) => docHandlers.click({target:{
  closest:selector=>selector === 'button' ? {id, dataset, hasAttribute:()=>false} : null,
}});
const choose = (id, checked) => docHandlers.change({target:{dataset:{directorSelect:id}, checked}});
const list = () => element('requirement-list').innerHTML;
const panel = () => element('director-overview').innerHTML + element('director-activity').innerHTML;
const boot = async () => {manager.mount(win); await tick(); await tick()};
"""


@unittest.skipUnless(NODE, "Node.js is required for director UI tests")
class DirectorUiTests(unittest.TestCase):
    def js(self, source):
        script = HARNESS + "\n(async () => {\n" + source + "\n})().catch(e => {console.error(e); process.exitCode=1});"
        result = subprocess.run([NODE, "-e", script, str(ROOT / "task-manager.js")], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_queue_and_automatic_owner_rule_while_paused(self):
        self.js(r"""
await boot();
assert.match(list(), /data-director-select="first"/);
assert.match(panel(), /开启托管/);
await choose('first', true);
assert.deepEqual(writes.at(-1), {path:'/api/task-manager/director/select',
  body:{projectId:'p', version:'1', requirementId:'first', selected:true}});
assert.match(list(), /总监 · 排队中/);
await click('', {filter:'director'});
assert.match(list(), /需求 first/);
assert.doesNotMatch(list(), /需求 other/);
await click('director-rule');
element('director-auto').checked = true;
await element('director-rule-form').handlers.submit({preventDefault() {}});
assert.match(element('director-rule-error').textContent, /填写/);
assert.equal(writes.length,1);
element('director-owner').value = ' 小陈 ';
await element('director-rule-form').handlers.submit({preventDefault() {}});
assert.deepEqual(writes.at(-1).body, {projectId:'p', version:'1', owner:'小陈', autoEnroll:true});
assert.equal(element('director-rule-dialog').open, false);
assert.match(panel(), /自动入队 · 小陈/);
await click('director-toggle');
assert.deepEqual(writes.at(-1).body, {projectId:'p', version:'1', enabled:true});
assert.match(panel(), /暂停托管/);
await choose('first', false);
assert.match(list(), /待移出队列/);
assert.equal(writes.at(-1).path, '/api/task-manager/director/settings');
await click('director-update');
assert.deepEqual(writes.at(-1).body, {projectId:'p', version:'1', requirementId:'first', selected:false});
assert.doesNotMatch(list(), /需求 first/);
""")

    def test_running_batch_submits_only_pending_edits_across_search_poll_and_version(self):
        self.js(r"""
capabilities.directorQueueUpdate = true;
const s = snapshots.get('1');
s.enabled = true;
requirements.push(req('1','running'));
s.items.push({requirementId:'running', selected:true, status:'running', taskId:'active', canDeselect:false});
Object.assign(s.items[1], {selected:true, status:'waiting'});
await boot();
await choose('first', true); await choose('other', false); await choose('running', false);
assert.match(panel(), /2 项勾选变更/);
element('search').handlers.input({target:{value:'first'}});
assert.doesNotMatch(list(), /需求 running/);
await element('refresh-tasks').handlers.click();
assert.match(list(), /待加入队列/);
await click('', {version:'2'}); await tick();
assert.doesNotMatch(panel(), /勾选变更|id="director-update"/);
await click('', {version:'1'}); await tick();
assert.match(panel(), /2 项勾选变更/);
assert.equal(writes.length,0);
await click('director-update');
assert.deepEqual(writes, [{path:'/api/task-manager/director/queue', body:{projectId:'p', version:'1', changes:[
  {requirementId:'first', selected:true}, {requirementId:'other', selected:false},
]}}]);
assert.match(panel(), /队列已更新/);
assert.doesNotMatch(list(), /待加入队列/);
element('search').handlers.input({target:{value:''}});
assert.match(list(), /总监 · 执行中/);
assert.match(list(), /data-open-task="active"/);
await click('director-update');
assert.equal(writes.length,1);
assert.match(panel(), /已同步当前队列/);
""")

    def test_archived_evidence_gap_counts_separately_and_keeps_its_task_link(self):
        self.js(r"""
const s = snapshots.get('1');
s.enabled = true;
Object.assign(s.items[0], {selected:true, status:'archived_unverified', taskId:'archived-task', canDeselect:false});
Object.assign(s.items[1], {selected:true, status:'blocked', reason:'需要产品决定'});
await boot();
assert.match(panel(), /已归档未验收 1/);
assert.match(panel(), /受阻 1/);
assert.match(list(), /总监 · 已归档 · 验收依据未齐/);
assert.match(list(), /data-open-task="archived-task"/);
""")

    def test_failing_batch_reconciles_newly_locked_row_and_preserves_other_drafts_while_paused(self):
        self.js(r"""
capabilities.directorQueueUpdate = true;
const s = snapshots.get('1');
s.enabled = true;
Object.assign(s.items[0], {selected:true, status:'waiting'});
await boot();
await choose('first',false); await choose('other',true);
let fail;
writeOverride = () => new Promise(resolve => {fail = () => resolve(reply({error:'已有需求开始执行'}, 409));});
const applying = click('director-update'); await tick();
assert.match(panel(), /id="director-update"[^>]*disabled[^>]*>正在更新/);
await click('director-update');
assert.equal(writes.length,1);
Object.assign(s.items[0], {canDeselect:false, status:'running'});
fail(); await applying; writeOverride = null;
assert.match(list(), /data-director-select="first"[^>]*checked disabled/);
assert.match(panel(), /1 项勾选变更/);
assert.match(panel(), /已有需求开始执行/);
await click('director-toggle');
assert.equal(s.enabled,false);
assert.match(panel(), /1 项勾选变更/);
await click('director-update');
assert.deepEqual(writes.at(-1).body.changes,[{requirementId:'other',selected:true}]);
assert.match(panel(), /托管已暂停/);
assert.equal(s.items[0].status,'running');
""")

    def test_legacy_partial_failure_retries_only_unconfirmed_edits(self):
        self.js(r"""
const s = snapshots.get('1');
s.enabled = true;
await boot();
await choose('first',true); await choose('other',true);
writeOverride = (path, body) => {
  assert.equal(path, '/api/task-manager/director/select');
  if (body.requirementId === 'other') return reply({error:'服务繁忙'}, 503);
  Object.assign(s.items[0], {selected:true,status:'queued'}); return reply(s);
};
await click('director-update');
assert.match(panel(), /已确认更新 1 项/);
assert.match(panel(), /1 项勾选变更/);
assert.match(panel(), /服务繁忙/);
writeOverride = null;
await click('director-update');
assert.deepEqual(writes.map(w => w.body.requirementId), ['first','other','other']);
assert.match(panel(), /队列已更新/);
""")

    def test_dropped_response_is_confirmed_from_saved_choices_in_the_same_version(self):
        self.js(r"""
capabilities.directorQueueUpdate = true;
const s = snapshots.get('1');
s.enabled = true;
await boot();
await choose('first',true); await choose('other',true);
writeOverride = () => {
  for (const item of s.items) Object.assign(item, {selected:true, status:'queued'});
  throw new Error('连接断开');
};
await click('director-update');
assert.match(panel(), /已确认队列与本次勾选一致/);
assert.doesNotMatch(panel(), /连接断开|勾选变更/);
await click('director-update');
assert.equal(writes.length,1);
""")

    def test_active_work_displays_evidence_links_and_rejects_removal(self):
        self.js(r"""
Object.assign(snapshots.get('1').items[0], {selected:true, status:'waiting', reason:'设备 <暂不可用>', taskId:'t1', canDeselect:false});
Object.assign(snapshots.get('1').items[1], {selected:true, status:'waiting', reason:'前置需求未完成', canDeselect:true});
await boot();
assert.match(list(), /总监 · 等待中/);
assert.match(list(), /设备 &lt;暂不可用&gt;/);
assert.match(list(), /data-open-task="t1"/);
await choose('first', false);
assert.equal(writes.length, 0);
await choose('other', false);
assert.equal(writes.at(-1).body.requirementId, 'other');
""")

    def test_late_responses_do_not_overwrite_new_selection_or_another_version(self):
        self.js(r"""
await boot();
let finishRead;
readOverride = version => {
  const old = structuredClone(snapshots.get(version));
  return new Promise(resolve => { finishRead = () => resolve(reply(old)); });
};
const refresh = element('refresh-tasks').handlers.click(); await tick();
await choose('first', true);
finishRead(); await refresh;
assert.match(list(), /总监 · 排队中/);
readOverride = null;
let finishPost;
writeOverride = () => new Promise(resolve => {finishPost = () => resolve(reply({error:'旧版本保存失败'},409));});
const pending = choose('first', false); await tick();
assert.match(list(), /正在保存/);
await click('', {version:'2'}); await tick();
finishPost(); await pending;
assert.match(list(), /需求 later/);
assert.doesNotMatch(panel(), /旧版本保存失败/);
assert.doesNotMatch(list(), /总监 · 排队中/);
""")

    def test_failed_removal_keeps_membership_and_exposes_server_reason(self):
        self.js(r"""
Object.assign(snapshots.get('1').items[0], {selected:true, status:'queued'});
await boot();
writeOverride = async () => reply({error:'此项已开始执行'}, 409);
await choose('first', false);
assert.match(panel(), /此项已开始执行/);
assert.match(list(), /data-director-select="first"[^>]* checked/);
""")

    def test_analysis_stages_counts_and_real_waits(self):
        self.js(r"""
capabilities.directorAnalysisProgress = true;
const s = snapshots.get('1');
s.enabled = true;
Object.assign(s.items[0], {selected:true, status:'waiting', analysisRunId:'r/1', reason:analysisReason});
Object.assign(s.items[1], {selected:true, status:'blocked', reason:'需要核对 <现场>'});
const run = s.analysisProgress = {runId:'r/1', status:'reading', phase:'checking_code',
  total:19, completed:0, requirementCount:21, failedDocuments:0, updatedAt:'2026-11-25T07:22:37Z'};
await boot();
assert.match(panel(), /等待版本分析 1/);
assert.match(panel(), /受阻 1/);
assert.match(panel(), /需要核对 &lt;现场&gt;/);
assert.match(panel(), /正在核对工作区/);
assert.doesNotMatch(panel(), /<progress/);
const refresh = () => element('refresh-tasks').handlers.click();
Object.assign(run, {phase:'reading', completed:7, failedDocuments:1});
await refresh();
assert.match(panel(), /分析范围 21 项需求 · 已处理 7 \/ 19 份 PRD · 1 份读取失败/);
assert.match(panel(), /<progress [^>]*max="19" value="7"/);
assert.match(panel(), /\/manager\/analysis\?project=p&amp;version=1&amp;runId=r%2F1/);
Object.assign(run, {status:'analyzing', phase:'analyzing', completed:19, modelActivity:{
 phase:'reading_code', startedAt:'2026-11-25T07:22:37Z', lastActivityAt:'2026-11-25T07:23:42Z',
 commandCount:3, completedCommandCount:2}});
await refresh();
assert.match(panel(), /正在核对需求依赖与代码交叉/);
assert.match(panel(), /正在读取代码 · 工具已发起 3 次，已结束 2 次 · 模型最近活动/);
assert.match(panel(), /23:42/);
assert.doesNotMatch(panel(), /<progress|% 完成/);
run.phase = 'retry_wait'; await refresh();
assert.match(panel(), /模型服务繁忙，等待自动重试/);
run.phase = 'validating'; await refresh();
assert.match(panel(), /正在复核分析结果/);
assert.doesNotMatch(panel(), /正在读取代码/);
Object.assign(run, {status:'error', phase:'interrupted', error:'执行 <中断>'}); await refresh();
assert.match(panel(), /分析已停止 1/);
assert.match(panel(), /版本分析失败，相关需求暂停派发/);
assert.doesNotMatch(panel(), /现有队列会继续派发/);
assert.match(panel(), /分析已中断/);
assert.match(panel(), /执行 &lt;中断&gt;/);
assert.match(panel(), /可重新分析/);
assert.deepEqual(analysisReads, []);
s.analysisProgress = null; await refresh();
assert.match(panel(), /等待本次分析的进度记录/);
assert.doesNotMatch(panel(), /中断|查看本次分析/);
assert.deepEqual(analysisReads, []);
s.analysisProgress = {...run, runId:'unrelated'};
Object.assign(s.items[1], {status:'waiting', reason:'等待前置需求验收'});
await refresh();
assert.match(panel(), /等待条件 1/);
assert.match(panel(), /等待前置需求验收/);
assert.doesNotMatch(panel(), /查看本次分析|中断/);
""")

    def test_live_legacy_service_read_only_scoped_poll_and_sync_failure(self):
        self.js(r"""
const s = snapshots.get('1');
s.enabled = true;
Object.assign(s.items[0], {selected:true, status:'waiting', reason:analysisReason});
const record = {runId:'old', projectId:'p', version:'1', status:'reading', phase:'reading',
  progress:{completed:3,total:19}, coverage:{totalRequirements:21}, updatedAt:'2026-11-25T07:29:34Z'};
analysisRead = () => reply({analysis:record});
await boot();
assert.match(panel(), /已处理 3 \/ 19/);
assert.deepEqual(analysisReads, ['1']);
const advance = async () => { poll(); await tick(); await tick() };
record.progress.completed = 5;
await advance();
assert.match(panel(), /已处理 5 \/ 19/);
assert.deepEqual(analysisReads, ['1','1']);
doc.hidden = true; await advance(); doc.hidden = false;
assert.deepEqual(analysisReads, ['1','1']);
analysisRead = () => reply({error:'连接暂不可用'}, 500);
await advance();
assert.match(panel(), /上次记录/);
assert.match(panel(), /分析进度同步失败/);
assert.match(panel(), /最近更新 .*29:34/);
let finish;
analysisRead = () => new Promise(resolve => {finish = () => resolve(reply({analysis:record}))});
await advance();
await click('', {version:'2'}); await tick();
finish(); await tick();
assert.doesNotMatch(panel(), /已处理|同步失败|查看本次分析/);
const before = analysisReads.length; await advance();
assert.equal(analysisReads.length,before);
assert.equal(writes.length,0);
""")

    def test_legacy_report_does_not_label_a_different_wait_or_finished_run_as_active(self):
        self.js(r"""
const s = snapshots.get('1');
s.enabled = true;
Object.assign(s.items[0], {selected:true, status:'waiting', reason:'等待前置需求验收'});
await boot();
assert.deepEqual(analysisReads, []);
s.items[0].reason = analysisReason;
analysisRead = () => reply({analysis:{runId:'past', projectId:'p', version:'1', status:'completed', phase:'done'}});
await element('refresh-tasks').handlers.click(); await tick();
assert.deepEqual(analysisReads,['1']);
assert.doesNotMatch(panel(), /查看本次分析|分析完成/);
s.enabled = false;
await element('refresh-tasks').handlers.click(); await tick();
assert.deepEqual(analysisReads,['1']);
assert.match(panel(), /托管已暂停/);
""")

    def test_waiting_rows_and_alert_follow_same_version_ids_across_filters_and_release(self):
        self.js(r"""
const now = Date.parse("2026-12-21T14:30:00+08:00");
Date.now = () => now;
const s = snapshots.get('1');
s.enabled = true;
const title = 'Paul <3+1>';
requirements[0].title = '新用户 D0';
requirements[1].title = title;
requirements.push({...req('1','cooldown'), title:'激励冷却'}, {...req('1','same'), title});
const [waiter, peer] = s.items;
const reason = '等待涉及同一段代码的需求「'+title+'」结束当前开发。';
Object.assign(waiter,{selected:true,status:'waiting',reason,waitForRequirementId:'other',
    waitSince:'2026-12-21T14:01:00+08:00',updatedAt:'2026-12-21T14:25:00+08:00'});
Object.assign(peer,{selected:true,status:'preparing',taskId:'paul/t1',reason:'澄清需求'});
s.items.push({...waiter,requirementId:'cooldown',waitSince:'2026-12-21T06:29:30Z'},
    {...peer,requirementId:'same',taskId:'unrelated'});
await boot();
assert.match(list(),/2 项直接等待此需求/);
assert.match(list(),/已等 29 分钟/);
assert.match(list(),/已等 不足 1 分钟/);
assert.doesNotMatch(panel(),/前置任务需关注/);
element('search').handlers.input({target:{value:'D0'}});
const activeCell = () => list().split('<td class="title-cell">')[1].split('</td>')[0];
assert.match(activeCell(), /等待涉及同一段代码的需求「Paul &lt;3\+1&gt;」结束当前开发。/);
assert.match(activeCell(), /前置任务 · 准备执行/);
assert.match(activeCell(), /href="\/\?project=p&amp;task=paul%2Ft1" data-open-task="paul\/t1">打开前置任务/);
assert.doesNotMatch(list(), /<3\+1>|unrelated|激励冷却/);
const refresh = () => element('refresh-tasks').handlers.click();
Object.assign(peer,{status:'blocked', reason:'规则校验失败'});
await refresh();
assert.match(activeCell(),/前置任务 · 受阻/);
assert.match(panel(),/Paul &lt;3\+1&gt;<\/strong> · 受阻 · 2 项直接等待，最长已等 29 分钟/);
assert.match(panel(),/data-open-task="paul\/t1"/);
Object.assign(peer,{status:'running',reason:''});
Date.now = () => now+60000;
await refresh();
assert.match(activeCell(),/已等 30 分钟/);
assert.match(panel(),/执行中 · 2 项直接等待，最长已等 30 分钟/);
assert.match(panel(),/不改变派发顺序/);
Object.assign(waiter,{status:'running'});
s.items[2].status='queued';
await refresh();
assert.doesNotMatch(panel()+list(), /前置任务需关注|直接等待|打开前置任务|已等 /);
assert.deepEqual(writes,[]);
""")

    def test_waits_suppress_unrelated_targets_and_keep_legacy_explanations(self):
        self.js(r"""
const s = snapshots.get('1');
s.enabled = true;
const [waiter,peer] = s.items;
Object.assign(waiter,{selected:true,status:'waiting',reason:'等待前置需求「需求 other」完成验收。'});
Object.assign(peer,{selected:true,status:'blocked',taskId:'upstream',reason:'fatal: user password=private-value'});
await boot();
const refresh = () => element('refresh-tasks').handlers.click();
const first = () => list().split('<td class="title-cell">')[1].split('</td>')[0];
assert.match(first(), /等待前置需求「需求 other」完成验收。/);
assert.doesNotMatch(panel()+list(), /private-value|打开前置任务|前置任务需关注/);
for(const id of ['later','first','not-here']){
  waiter.waitForRequirementId=id;
  await refresh();
  assert.doesNotMatch(panel()+list(),/打开前置任务|前置任务需关注/);
}
Object.assign(waiter,{waitForRequirementId:'other', waitSince:'not a time'});
Object.assign(peer,{taskId:''});
await refresh();
assert.match(first(),/\/manager\?project=p&amp;version=1&amp;requirement=other/);
assert.doesNotMatch(first(),/NaN|已等 |打开前置任务/);
s.enabled=false;
await refresh();
assert.doesNotMatch(panel(),/前置任务需关注/);
s.enabled=true;
Object.assign(waiter,{analysisRunId:'new-analysis',reason:analysisReason});
await refresh();
assert.match(first(), /总监 · 等待版本分析/);
assert.match(first(), /正在核对版本需求的依赖与代码交叉/);
assert.doesNotMatch(panel()+list(),/查看前置需求|打开前置任务|前置任务需关注/);
Object.assign(waiter,{analysisRunId:'',reason:'核对交付',deliveryStatus:{hold:true}});
await refresh();
assert.doesNotMatch(panel()+list(),/查看前置需求|打开前置任务|前置任务需关注/);
assert.deepEqual(writes,[]);
""")

    def test_external_prerequisite_and_failed_refresh_cannot_invent_active_waits(self):
        self.js(r"""
const s = snapshots.get('1');
s.enabled = true;
Object.assign(s.items[0],{selected:true,status:'waiting',reason:'等待前置需求「需求 other」的代码成果。',
    waitForRequirementId:'other',waitSince:'2026-12-21T06:00:00Z'});
Date.now = () => Date.parse("2026-12-21T14:08:30+08:00");
await boot();
assert.match(panel(),/未入队 · 1 项直接等待/);
assert.match(list(),/查看前置需求/);
assert.match(list(),/已等 8 分钟/);
const refresh = () => element('refresh-tasks').handlers.click();
readOverride = () => reply({error:'连接暂不可用'},503);
await refresh();
assert.match(list(),/上次队列记录/);
assert.doesNotMatch(panel()+list(),/前置任务需关注|打开前置任务|查看前置需求|已等 8 分钟/);
readOverride = null;
Object.assign(s.items[1],{selected:true,status:'running',taskId:'new-task'});
await refresh();
assert.match(list(),/data-open-task="new-task">打开前置任务/);
assert.doesNotMatch(panel()+list(),/前置任务需关注|上次队列记录/);
assert.deepEqual(writes,[]);
""")
