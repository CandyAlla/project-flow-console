from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path


APP_PATH = Path(__file__).resolve().parents[1] / "task-manager.js"
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Node.js is required")
class AnalysisUiTests(unittest.TestCase):
    def run_js(self, body: str) -> None:
        script = r"""
const assert=require('node:assert/strict');
const manager=require(process.argv[1]);
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const deferred=()=>{let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});return {promise,resolve,reject};};
function clock(){let next=0;const pending=new Map();return {
 pending,setTimeout(callback){const id=++next;pending.set(id,callback);return id;},clearTimeout(id){pending.delete(id);},
 async fire(){const entries=[...pending];pending.clear();for(const [,fn]of entries)fn();await tick();}
};}
const baseRun=(changes={})=>({runId:'run',projectId:'p',version:'1.18.0',status:'reading',phase:'reading',
 requirements:[{id:'a',version:'1.18.0',title:'需求甲',priority:'P00'},{id:'b',version:'1.18.0',title:'需求乙',priority:'P1'}],
 scope:{requirementIds:['a','b'],sources:[{id:'source',name:'我的需求视图'}],pendingChangesCount:0},
 progress:{completed:1,total:1},coverage:{totalRequirements:2,requirementsWithReadPrd:1,totalDocuments:1,readDocuments:1,missingPrdRequirementIds:['b'],failedDocumentIds:[],partialDocumentIds:[]},
 documents:[{id:'doc',title:'PRD',url:'https://example.com/doc',requirementIds:['a'],readAt:'2026-10-26T06:00:00Z',coverage:'complete'}],
 report:null,error:'',...changes});
(async()=>{
""" + body + r"""
})().then(()=>process.stdout.write(JSON.stringify({ok:true}))).catch(error=>{console.error(error);process.exitCode=1;});
"""
        result = subprocess.run([NODE, "-e", script, str(APP_PATH)], text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"ok": True})

    def test_failed_materials_require_scoped_choice_and_never_start_by_opening(self):
        self.run_js("""
const calls=[],timers=clock(),run=baseRun({status:'waiting_materials'});
const ui=manager.createAnalysisController(async(path,options)=>{
 calls.push({path,options});
 return {analysis:options ? baseRun({runId:'second'}) : run};
},()=>{},timers);
await ui.open('p','1.18.0');
assert.equal(calls.length,1); assert.equal(timers.pending.size,0);
const html=manager.renderAnalysisContent(ui.entry(),run.requirements);
assert.ok(html.includes('data-material-choice="reread"'));assert.ok(html.includes('data-material-choice="table_code"'));
assert.ok(!manager.renderAnalysisContent(ui.entry(),[]).includes('data-material-choice'));
await ui.recoverMaterials('bad');assert.equal(calls.length,1);
await ui.recoverMaterials('table_code');
assert.deepEqual(calls[1],{path:'/api/task-manager/analysis/materials',options:{method:'POST',body:{projectId:'p',version:'1.18.0',runId:'run',choice:'table_code'}}});
assert.equal(ui.entry().run.runId,'second');
""")

    def test_start_polls_and_close_stops_polling_without_cancelling_run(self) -> None:
        self.run_js("""
const timers=clock(),calls=[];let run=null;
const analysis=manager.createAnalysisController(async(path,options)=>{
 calls.push({path,options});
 if(path.endsWith('/start')){run=baseRun();return {analysis:run};}
 return {analysis:run};
},()=>{},timers);
await analysis.open('p','1.18.0');
assert.deepEqual(calls[1],{path:'/api/task-manager/analysis/start',options:{method:'POST',body:{projectId:'p',version:'1.18.0'}}});
assert.equal(timers.pending.size,1);await timers.fire();assert.equal(calls.length,3);
analysis.close();assert.equal(timers.pending.size,0);await timers.fire();assert.equal(calls.length,3);
assert.ok(!calls.some(call=>call.path.endsWith('/cancel')));
await analysis.open('p','1.18.0');assert.equal(calls.length,4);assert.equal(timers.pending.size,1);
analysis.setPageVisible(false);assert.equal(timers.pending.size,0);
await analysis.setPageVisible(true);assert.equal(timers.pending.size,1);
run={...run,status:'partial',phase:'done',report:{summary:'已生成'}};await timers.fire();
assert.equal(analysis.entry().run.status,'partial');assert.equal(timers.pending.size,0);
""")

    def test_scope_changes_isolate_old_results_and_do_not_autostart_old_version(self) -> None:
        self.run_js("""
const old=deferred(),timers=clock(),calls=[];
const analysis=manager.createAnalysisController(async(path,options)=>{
 calls.push({path,options});
 if(path.includes('project=old'))return old.promise;
 return {analysis:baseRun({projectId:'new',version:'2.0',runId:'new-run',status:'completed'})};
},()=>{},timers);
const pending=analysis.open('old','1.18.0');
await analysis.open('new','2.0');
old.resolve({analysis:null});await pending;
assert.equal(analysis.model.projectId,'new');assert.equal(analysis.model.version,'2.0');
assert.equal(analysis.entry().run.runId,'new-run');assert.ok(!calls.some(call=>call.path.endsWith('/start')));
assert.equal(timers.pending.size,0);
analysis.syncScope('new','3.0');assert.equal(analysis.model.visible,false);assert.equal(analysis.entry().run,null);
""")

    def test_cancel_supersedes_stale_read_and_waits_for_server_terminal_status(self) -> None:
        self.run_js("""
const timers=clock(),stale=deferred(),calls=[];let reads=0,cancelled=false;
const analysis=manager.createAnalysisController(async(path,options)=>{
 calls.push({path,options});
 if(path.endsWith('/cancel')){cancelled=true;return {analysis:baseRun({phase:'cancelling'})};}
 reads++;if(reads===2)return stale.promise;
 return {analysis:baseRun(cancelled?{status:'cancelled',phase:'cancelled'}:{})};
},()=>{},timers);
await analysis.open('p','1.18.0');const pending=analysis.refresh();await analysis.cancel();
assert.deepEqual(calls.find(call=>call.path.endsWith('/cancel')).options.body,{projectId:'p',runId:'run'});
assert.equal(analysis.entry().run.phase,'cancelling');assert.equal(timers.pending.size,1);
stale.resolve({analysis:baseRun({phase:'reading'})});await pending;
assert.equal(analysis.entry().run.phase,'cancelling');
await timers.fire();assert.equal(analysis.entry().run.status,'cancelled');assert.equal(timers.pending.size,0);
""")

    def test_failures_and_scope_mismatch_keep_last_report_without_background_retry(self) -> None:
        self.run_js("""
const timers=clock();let mode='ok';
const analysis=manager.createAnalysisController(async()=>{
 if(mode==='fail')throw Error('读取服务离线');
 if(mode==='wrong')return {analysis:baseRun({projectId:'other'})};
 if(mode==='malformed')return {ok:true};
 return {analysis:baseRun({status:'completed',report:{summary:'旧报告'}})};
},()=>{},timers);
await analysis.open('p','1.18.0');
for(const failure of ['fail','wrong','malformed']){
 mode=failure;await analysis.refresh();
 assert.equal(analysis.entry().run.report.summary,'旧报告');assert.ok(analysis.entry().error);assert.equal(timers.pending.size,0);
}
""")

    def test_duplicate_start_is_blocked_and_unassigned_uses_empty_version(self) -> None:
        self.run_js("""
const timers=clock(),starting=deferred(),calls=[];
const analysis=manager.createAnalysisController(async(path,options)=>{
 calls.push({path,options});return path.endsWith('/start')?starting.promise:{analysis:null};
},()=>{},timers);
const opening=analysis.open('p',manager.UNASSIGNED);await tick();
await analysis.start();assert.equal(calls.length,2);assert.equal(analysis.entry().working,true);
assert.ok(calls[0].path.endsWith('&version='));assert.deepEqual(calls[1].options.body,{projectId:'p',version:''});
analysis.close();starting.resolve({analysis:baseRun({version:''})});await opening;
assert.equal(analysis.model.visible,false);assert.equal(timers.pending.size,0);
""")

    def test_staleness_tracks_content_but_not_binding_or_acceptance(self) -> None:
        self.run_js("""
const run=baseRun();
assert.deepEqual(manager.analysisStaleReasons(run,run.requirements.map(item=>({...item,binding:{projectId:'p',taskId:'new'},updatedAt:'later'}))),[]);
assert.equal(manager.analysisStaleReasons(run,[{...run.requirements[0],priority:'P0'},run.requirements[1]]).length,1);
assert.equal(manager.analysisStaleReasons(run,[...run.requirements,{id:'c'}]).length,1);
assert.equal(manager.analysisStaleReasons({...run,stale:true,staleReasons:['PRD已变更'],codeContext:{changedDuringAnalysis:true}},run.requirements).length,2);
""")

    def test_html_report_link_pins_snapshot_and_escapes_content(self) -> None:
        self.run_js("""
assert.equal(manager.analysisReportHref('', '1.0'), '');
assert.equal(manager.analysisReportHref('p',manager.UNASSIGNED),'/manager/analysis?project=p&version=');
const href=manager.analysisReportHref('p & q','1.0?x=2','abc&version=other');
const parsed=new URL(href,'http://localhost');
assert.equal(parsed.pathname,'/manager/analysis');
assert.equal(parsed.searchParams.get('project'),'p & q');
assert.equal(parsed.searchParams.get('version'),'1.0?x=2');
assert.equal(parsed.searchParams.get('runId'),'abc&version=other');
const run=baseRun({status:'partial',report:{summary:'已分析',decisionBrief:{lead:'<img src=x onerror=bad()>需要拍板'}}});
const old=manager.renderAnalysisContent({run,error:''},run.requirements);
assert.ok(!old.includes('打开 HTML 结论'));
const html=manager.renderAnalysisContent({run,error:''},run.requirements,{htmlReports:true});
assert.ok(html.includes('/manager/analysis?project=p&amp;version=1.18.0&amp;runId=run'));
assert.ok(html.includes('打开 HTML 结论'));assert.ok(html.includes('不会重新启动分析'));
assert.ok(html.includes('class="analysis-original"'));assert.ok(html.includes('材料未全部覆盖'));
assert.ok(!html.includes('<img '));assert.ok(html.includes('&lt;img '));
""")

    def test_html_report_prefetch_only_reads_and_never_starts_analysis(self) -> None:
        self.run_js("""
const elements=new Map(),handlers={},calls=[],timers=clock();
const requirements=[{id:'a',projectId:'p',version:'1.18.0',title:'需求甲'},{id:'b',projectId:'p',version:'1.17.0',title:'需求乙'}];
const element=id=>{
 if(!elements.has(id))elements.set(id,{id,value:'',innerHTML:'',textContent:'',hidden:false,open:false,scrollTop:0,disabled:false,handlers:{},classList:{toggle(){}},
 setAttribute(){},querySelector(){return null;},querySelectorAll(){return [];},addEventListener(name,fn){this.handlers[name]=fn;},showModal(){this.open=true;},close(){this.open=false;}});
 return elements.get(id);
};
const doc={hidden:false,getElementById:element,querySelectorAll:()=>[],addEventListener(name,fn){handlers[name]=fn;}};
const win={document:doc,location:{href:'http://localhost/manager?project=p'},history:{replaceState(){}},setInterval:()=>1,clearInterval(){},addEventListener(){},setTimeout:timers.setTimeout,clearTimeout:timers.clearTimeout,
 async fetch(path,options){calls.push({path,options});let result;
 if(path.endsWith('/context'))result={htmlAnalysisReports:true,projects:[{id:'p',name:'项目'}],mode:'single',token:'local-token'};
 else if(path.includes('/state?'))result={sources:[{id:'source'}],requirements};
 else if(path==='/api/tasks')result={tasks:[]};
 else if(path.startsWith('/api/task-manager/analysis?'))result={analysis:path.includes('version=1.18.0')?baseRun({status:'completed',requirements:requirements.slice(0,1),report:{summary:'完整版本报告'}}):null};
 else throw Error('Unexpected '+path);
 return {ok:true,status:200,json:async()=>result};}
};
const controller=manager.mount(win);await tick();await tick();await tick();
controller.model.selectedVersion='1.18.0';controller.emit();await tick();
assert.ok(element('version-header').innerHTML.includes('查看 HTML 结论'));
assert.ok(element('version-header').innerHTML.includes('version=1.18.0&amp;runId=run'));
assert.equal(element('analysis-dialog').open,false);
const reads=calls.filter(c=>c.path.startsWith('/api/task-manager/analysis?')).length;
controller.emit();controller.emit();await tick();
assert.equal(calls.filter(c=>c.path.startsWith('/api/task-manager/analysis?')).length,reads);
controller.model.selectedVersion='1.17.0';controller.emit();await tick();await tick();
assert.ok(!element('version-header').innerHTML.includes('查看 HTML 结论'));
assert.ok(element('version-header').innerHTML.includes('分析当前版本'));
assert.equal(element('analysis-dialog').open,false);
assert.deepEqual(calls.filter(c=>c.options.method==='POST'),[]);
""")

    def test_report_displays_coverage_uncertainty_priorities_and_safe_evidence(self) -> None:
        self.run_js("""
const run=baseRun({status:'partial',phase:'done',stale:true,staleReasons:['需求已变更'],error:'读取 <失败>',
 documents:[{id:'doc',title:'文档 <标题>',url:'javascript:alert(1)',requirementIds:['a'],coverage:'partial',missingSections:['结算规则'],missingAttachments:['截图'],error:'无权限'}],
 codeContext:{repoRoot:'/repo',branch:'develop',commit:'abc',dirty:true},
 report:{summary:'<script>alert(1)</script>',
  requirementReviews:[{requirementId:'a',summary:'待核对',conditions:'iOS新用户',materialSufficiency:'partial',evidence:[]}],
  findings:[{id:'f',kind:'rule_conflict',certainty:'inferred',title:'规则 <冲突>',requirementIds:['a','b'],explanation:'两个条件重叠',impact:'触发顺序不同',recommendation:'确认覆盖顺序',evidence:[
   {kind:'document',sourceId:'doc',quote:'<img src=x onerror=bad()>',lineStart:0,lineEnd:0},
   {kind:'code',sourceId:'Assets/Test.cs',quote:'if(flag)',lineStart:10,lineEnd:13},
   {kind:'requirement',sourceId:'a',quote:'原需求规则',lineStart:0,lineEnd:0}]}],
  dependencies:[{prerequisiteId:'a',dependentId:'b',strength:'hard',certainty:'confirmed',reason:'先建立状态'}],
  priorities:[{requirementId:'a',sourcePriority:'P00',urgency:'high',reason:'阻塞后续'}],
  executionBatches:[['a']],cycleIds:['a'],blockedIds:['b'],questions:[{question:'哪种规则优先？',requirementIds:['a','b']}],limitations:['附件未读']}});
const html=manager.renderAnalysisContent({run,error:''},run.requirements);
for(const label of ['材料未全部覆盖','没有列出冲突不代表不存在冲突','读取后远端是否更新未再次检查','报告已过期','原优先级','建议紧急度','P00','分析推断','循环依赖','代码参考范围','iOS新用户','缺失章节','未读取附件'])assert.ok(html.includes(label),label);
assert.ok(html.includes('Assets/Test.cs：第 10–13 行'));assert.ok(html.includes('data-analysis-requirement="a"'));
assert.ok(!html.includes('<script>'));assert.ok(!html.includes('<img '));assert.ok(!html.includes('href="javascript:'));
assert.ok(!html.includes('href="Assets/Test.cs'));assert.ok(html.includes('&lt;script&gt;'));
assert.ok(html.includes('读取 &lt;失败&gt;'));assert.ok(!html.includes('"requirementReviews"'));
""")

    def test_analyzing_progress_describes_prd_reads_and_errors_are_not_hidden(self) -> None:
        self.run_js("""
const run=baseRun({status:'analyzing',phase:'analyzing',progress:{completed:14,total:14},error:{message:'模型连接已断开'}});
const html=manager.renderAnalysisContent({run,error:''},run.requirements);
assert.ok(html.includes('PRD 读取进度 14 / 14 份，正在分析需求与代码'));
assert.ok(!html.includes('>analyzing<'));assert.ok(!html.includes('当前阶段已处理'));
assert.ok(html.includes('模型连接已断开'));
const unknown=manager.renderAnalysisContent({run:{...run,status:'unexpected',phase:'internal_phase',error:{opaque:true}},error:''},run.requirements);
assert.ok(unknown.includes('状态待核实'));assert.ok(unknown.includes('服务返回了未描述的错误'));assert.ok(!unknown.includes('internal_phase'));
""")

    def test_model_activity_updates_elapsed_counts_and_preserves_material_gaps(self) -> None:
        self.run_js("""
const originalNow=Date.now;
let now=Date.parse('2026-10-26T10:03:05Z');Date.now=()=>now;
try {
 const run=baseRun({status:'analyzing',phase:'analyzing',modelProgress:{startedAt:'2026-10-26T10:00:00Z',lastActivityAt:'2026-10-26T10:03:00Z',commandCount:7,completedCommandCount:6,phase:'reading_code'}});
 let html=manager.renderAnalysisContent({run,error:''},run.requirements);
 for(const label of ['分析运行情况','工具运行','3 分 5 秒','已发起 7 次，已结束 6 次','读取代码','5 秒前','以上仅显示工具运行活动；工具结束不代表报告已经生成。','材料未全部覆盖','缺少 PRD'])assert.ok(html.includes(label),label);
 now+=2000;run.modelProgress={...run.modelProgress,completedCommandCount:7,phase:'generating'};
 html=manager.renderAnalysisContent({run,error:''},run.requirements);
 for(const label of ['3 分 7 秒','已发起 7 次，已结束 7 次','模型正在输出','7 秒前'])assert.ok(html.includes(label),label);
 assert.ok(!html.includes('生成报告'));
 run.modelProgress.phase='thinking';html=manager.renderAnalysisContent({run,error:''},run.requirements);
 assert.ok(html.includes('等待下一步分析活动'));
 assert.ok(!html.includes('CLI'));
 assert.ok(!html.includes('100%'));
} finally {Date.now=originalNow;}
""")

    def test_model_activity_handles_old_records_invalid_metadata_and_finished_reports(self) -> None:
        self.run_js("""
const run=baseRun({status:'analyzing',phase:'analyzing'});
const render=changes=>manager.renderAnalysisContent({run:{...run,...changes},error:''},run.requirements);
assert.ok(!render({}).includes('分析运行情况'));
assert.ok(!render({modelProgress:[]}).includes('分析运行情况'));
const malicious={startedAt:'<script>clock</script>',lastActivityAt:'<img src=x>',commandCount:-1,completedCommandCount:'<svg onload=bad()>',phase:'<script>phase</script>',command:'do-not-render-private-command'};
const html=render({modelProgress:malicious});
for(const label of ['时间未知','尚无活动时间','已发起 未提供 次，已结束 未提供 次','状态待核实'])assert.ok(html.includes(label),label);
for(const hidden of ['<script>','<img','<svg','do-not-render-private-command'])assert.ok(!html.includes(hidden),hidden);
assert.ok(render({modelProgress:{...malicious,phase:'__proto__'}}).includes('状态待核实'));
for(const status of ['reading','queued','error','cancelled','completed','partial'])assert.ok(!render({status,modelProgress:malicious}).includes('分析运行情况'),status);
""")

    def test_priority_sorting_uses_urgency_then_frozen_material_order_and_code_coverage_is_explicit(self) -> None:
        self.run_js("""
const requirements=['a','b','c','d','e'].map(id=>({id,title:'需求'+id,priority:'P00'}));
const priorities=[{requirementId:'e',urgency:'undetermined'}, {requirementId:'d',urgency:'low'}, {requirementId:'c',urgency:'high'}, {requirementId:'b',urgency:'medium'}, {requirementId:'a',urgency:'high'}];
const original=JSON.stringify(priorities);
const run=baseRun({requirements,codeContext:{evidenceFileCount:0},report:{summary:'核对建议',priorities}});
let html=manager.renderAnalysisContent({run,error:''},requirements);
const table=html.split('<table class="analysis-table">')[1].split('</table>')[0];
assert.deepEqual([...table.matchAll(/data-analysis-requirement="([^"]+)"/g)].map(match=>match[1]),['a','c','b','d','e']);
assert.equal(JSON.stringify(priorities),original);
assert.equal((table.match(/P00/g)||[]).length,5);
assert.ok(html.includes('已核对引用：0 个代码文件；代码实现仍需检查'));
assert.ok(html.includes('不代表已逐文件审计整个仓库'));
html=manager.renderAnalysisContent({run:{...run,codeContext:{evidenceFileCount:3}},error:''},requirements);
assert.ok(html.includes('已核对引用：3 个代码文件。'));
assert.ok(!html.includes('代码实现仍需检查'));
""")

    def test_material_link_opens_requested_version_without_posting(self):
        self.run_js("""
const elements=new Map(), calls=[];
function element(id){
 if(!elements.has(id)) elements.set(id,{id,open:false,hidden:false,innerHTML:'',value:'',scrollTop:0,classList:{toggle(){}},
   setAttribute(){},addEventListener(){},querySelector(){return null;},querySelectorAll(){return [];},showModal(){this.open=true;},close(){this.open=false;}});
 return elements.get(id);
}
const doc={hidden:false,getElementById:element,querySelectorAll:()=>[],addEventListener(){}};
const run=baseRun({status:'waiting_materials',phase:'waiting_materials'});
const win={document:doc,location:{href:'http://localhost/manager?project=p&materialsVersion=1.18.0'},history:{replaceState(){}},
 setInterval:()=>1,clearInterval(){},addEventListener(){},setTimeout,clearTimeout,
 async fetch(path,options){
  calls.push({path,options});
  let body = path.endsWith('/context') ? {projects:[{id:'p'}],mode:'single',token:'local'} :
     path.includes('/state?') ? {requirements:[...run.requirements,{id:'new',title:'新版本',version:'3.0'}]} :
     path.includes('/analysis?') ? {analysis:run} : {tasks:[]};
  return {ok:true,status:200,json:async()=>body};
 }};
const controller=manager.mount(win);await tick();await tick();
assert.equal(controller.model.selectedVersion,'1.18.0');
assert.ok(element('analysis-dialog').open);
assert.ok(element('analysis-content').innerHTML.includes('data-material-choice="table_code"'));
assert.equal(element('analysis-start').hidden,true);
assert.ok(!calls.some(c=>c.options.method==='POST'));
""")

    def test_mount_analyzes_full_version_and_preserves_view_navigation_and_busy_state(self) -> None:
        self.run_js("""
const elements=new Map(),handlers={},calls=[],timers=clock(),starting=deferred();
const requirements=[{id:'a',projectId:'p',version:'1.18.0',title:'显示我',owner:'张岚'}, {id:'b',projectId:'p',version:'1.18.0',title:'被搜索隐藏',owner:'张岚'}, {id:'c',projectId:'p',version:'1.17.0',title:'旧版本',owner:'张岚'}];
const element=id=>{
 if(!elements.has(id))elements.set(id,{id,value:'',innerHTML:'',textContent:'',hidden:false,open:false,scrollTop:0,disabled:false,handlers:{},classList:{toggle(){}},
  setAttribute(){},querySelector(){return null;},querySelectorAll(){return [];},addEventListener(name,fn){this.handlers[name]=fn;},showModal(){this.open=true;},close(){this.open=false;this.handlers.close?.();}});
 return elements.get(id);
};
const doc={hidden:false,getElementById:element,querySelectorAll:()=>[],addEventListener(name,fn){handlers[name]=fn;}};
const win={document:doc,location:{href:'http://localhost/manager'},history:{replaceState(){}},setInterval:()=>1,clearInterval(){},addEventListener(){},setTimeout:timers.setTimeout,clearTimeout:timers.clearTimeout,
 async fetch(path,options){
  calls.push({path,options});let result;
  if(path.endsWith('/context'))result={projects:[{id:'p',name:'项目'}],mode:'single',token:'local-token'};
  else if(path.includes('/state?'))result={sources:[{id:'source'}],requirements};
  else if(path==='/api/tasks')result={tasks:[]};
  else if(path.startsWith('/api/task-manager/analysis?'))result={analysis:null};
  else if(path.endsWith('/analysis/start'))result=await starting.promise;
  else throw Error('Unexpected '+path);
  return {ok:true,status:200,json:async()=>result};
 }};
const controller=manager.mount(win);await tick();await tick();
Object.assign(controller.model,{selectedVersion:'1.18.0',search:'显示我',filter:'unlinked',selectedRequirement:'a'});controller.emit();
assert.ok(element('version-header').innerHTML.includes('分析当前版本（2 项）'));
assert.ok(!element('requirement-list').innerHTML.includes('被搜索隐藏'));
const button={disabled:false,id:'',dataset:{},hasAttribute:name=>name==='data-analysis-open'};
const event={target:{closest:selector=>selector==='button'?button:null}};
const opening=handlers.click(event);await tick();
const start=calls.find(call=>call.path.endsWith('/analysis/start'));
assert.deepEqual(JSON.parse(start.options.body),{projectId:'p',version:'1.18.0'});
assert.equal(start.options.headers['X-Requirement-Flow-Token'],'local-token');
assert.equal(controller.model.busy,false);assert.equal(element('analysis-dialog').open,true);
starting.resolve({analysis:baseRun({requirements:requirements.slice(0,2),status:'completed',report:{summary:'完整版本报告'}})});await opening;
assert.equal(controller.model.search,'显示我');assert.equal(controller.model.filter,'unlinked');assert.equal(controller.model.selectedRequirement,'a');
assert.ok(element('analysis-content').innerHTML.includes('完整版本报告'));
button.hasAttribute=()=>false;button.dataset={analysisRequirement:'b'};await handlers.click(event);
assert.equal(element('analysis-dialog').open,false);assert.equal(controller.model.selectedRequirement,'b');
assert.equal(controller.model.search,'显示我');assert.equal(controller.model.filter,'unlinked');assert.equal(controller.model.selectedVersion,'1.18.0');
assert.ok(element('detail-panel').innerHTML.includes('被搜索隐藏'));
assert.deepEqual(calls.filter(call=>call.options.method==='POST').map(call=>call.path),['/api/task-manager/analysis/start']);
""")


if __name__ == "__main__":
    unittest.main()
