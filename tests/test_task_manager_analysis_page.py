from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
NODE_BIN = shutil.which("node")


class Tags(HTMLParser):
    def __init__(self, html: str) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))


@unittest.skipUnless(NODE_BIN, "Node.js is required to execute report page tests")
class TaskManagerAnalysisPageTests(unittest.TestCase):
    def run_js(self, body: str) -> object:
        prefix = r"""
const assert = require('node:assert/strict');
const page = require(process.argv[1]);
const deferred = () => { let resolve; const promise = new Promise(yes => { resolve = yes; }); return {promise, resolve}; };
const tick = () => new Promise(resolve => setImmediate(resolve));
const response = body => ({ok:true,status:200,json:async()=>body});
const context = () => response({ok:true,token:'PRIVATE_ROOT_TOKEN',projects:[{id:'p',name:'示例项目'}]});
const fixture = () => ({
 runId:'run-1',projectId:'p',version:'1.18.0',status:'partial',updatedAt:'2026-10-26T10:00:00Z',
 requirements:[
  {id:'r1',title:'主线计时',priority:'P00',prdUrl:'https://example.test/prd'},
  {id:'r2',title:'生存道具',priority:'P1.5',prdUrl:'',sourceUrl:'https://example.test/source-table'}
 ],
 documents:[{id:'d1',title:'计时说明',url:'https://example.test/prd',requirementIds:['r1'],readAt:'2026-10-26T09:00:00Z',coverage:'complete',missingSections:[],missingAttachments:['道具示意图'],body:'PRIVATE_DOCUMENT_BODY'}],
 coverage:{totalRequirements:2,requirementsWithReadPrd:1,totalDocuments:1,readDocuments:1,missingPrdRequirementIds:['r2'],failedDocumentIds:[],partialDocumentIds:['d1']},
 scope:{pendingChangesCount:1,sources:[{id:'s1',name:'已导入来源',token:'PRIVATE_SOURCE_TOKEN'}]},
 codeContext:{branch:'feature/example',commit:'abc',dirty:true,evidenceFileCount:1},
 modelActivity:'PRIVATE_MODEL_ACTIVITY',token:'PRIVATE_RUN_TOKEN',
 report:{summary:'需先核对共享计时与独立库存的边界。',
  findings:[{id:'f1',kind:'code_overlap',certainty:'inferred',title:'共享计时需要协调',requirementIds:['r1','r2'],explanation:'当前二者使用不同计时入口。',impact:'若合并口径，会误记生存时长。',recommendation:'保持现有口径，新增统计另行命名。',evidence:[{kind:'code',sourceId:'Assets/Game/Timer.cs',quote:'Timer.Start();',lineStart:10,lineEnd:12}]}],
  priorities:[{requirementId:'r1',sourcePriority:'P00',urgency:'medium',reason:'与新统计一起核对。'},{requirementId:'r2',sourcePriority:'P1.5',urgency:'high',reason:'需要先补材料。'}],
  dependencies:[{prerequisiteId:'r1',dependentId:'r2',strength:'suggested',certainty:'inferred',reason:'便于共同验收。',evidence:[]}],
  questions:[{question:'退出后是否保留本局时长？',requirementIds:['r1']},{question:'道具数量规则是什么？',requirementIds:['r2']}],
  requirementReviews:[{requirementId:'r1',summary:'计时范围明确。',conditions:'只记录主线。',materialSufficiency:'partial',evidence:[]}],
  limitations:['仍需核对未读示意图。'],executionBatches:[['r1','r2']],cycleIds:[],blockedIds:[]
 }
});
const withBrief = () => {
 const run=fixture();
 run.report.decisionBrief={lead:'先明确计时口径，再联合验收。',agenda:[{
  id:'agenda-1',title:'共享计时口径',discussionStage:'first',requirementIds:['r1','r2'],findingIds:['f1'],
  reason:'共用入口容易误记。',scenario:'玩家在主线玩十分钟后进入生存模式。',
  knownFacts:[{text:'有效时长只累计主线与 Daily。',evidence:[{kind:'document',sourceId:'d1',quote:'只累计主线与 Daily。',lineStart:0,lineEnd:0}]}],
  decisions:['跨模式是否共享展示入口？'],proposal:'保留独立计时，先确认展示入口。',deliverable:'一张计时口径与触发条件表。'
 }],deliverySteps:[{title:'确认规则后分别实施',description:'已确定部分可并行；共享入口先确认。',agendaIds:['agenda-1']}]};
 return run;
};
(async () => {
"""
        script = prefix + body + """
})().then(result=>process.stdout.write(JSON.stringify(result===undefined?true:result)))
 .catch(error=>{console.error(error);process.exitCode=1;});
"""
        result = subprocess.run(
            [NODE_BIN, "-e", script, str(ROOT / "task-manager-analysis.js")],
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_scope_links_pin_exact_record_and_allow_unassigned_version(self) -> None:
        self.run_js(r"""
const scope=page.parseScope('http://localhost/manager/analysis?project=p%26other%3Dx&version=&runId=r%2F1');
assert.deepEqual(scope,{projectId:'p&other=x',version:'',runId:'r/1'});
assert.equal(page.analysisURL(scope),'/api/task-manager/analysis?project=p%26other%3Dx&version=&runId=r%2F1');
assert.equal(page.managerHref(scope),'/manager?project=p%26other%3Dx&version=');
for(const query of ['?project=p','?version=1','?project=p&project=q&version=1','?project=p&version=1&version=2','?project=p&version=1&runId=','?project=p&version=1&runId=a&runId=b']) assert.throws(()=>page.parseScope(query));
""")

    def test_waiting_snapshot_opens_current_materials_without_exporting_an_action(self):
        self.run_js("""
const run={...fixture(),status:'waiting_materials',report:null};
const html=page.renderReport(run,{interactive:true});
assert.ok(html.includes('/manager?project=p&amp;materialsVersion=1.18.0'));
assert.ok(html.includes('等待恢复 PRD'));
assert.ok(!page.renderReport(run,{interactive:false}).includes('materialsVersion='));
""")

    def test_fixed_report_exposes_the_dispatch_base_and_legacy_reports_do_not(self) -> None:
        self.run_js(r"""
const run=fixture();
assert.ok(!page.renderReport(run,{}).includes('新任务派发基准'));
run.codeContext.dispatchCommit='0123456789abcdef'.repeat(2)+'01234567';
assert.ok(page.renderReport(run,{}).includes('新任务派发基准 <code>0123456789ab</code>'));
""")

    def test_brief_has_decisions_original_values_and_collapsed_evidence(self) -> None:
        html = self.run_js(r"""
const run=withBrief(), html=page.renderReport(run,{projectName:'示例项目'});
for(const value of ['先明确计时口径，再联合验收。','具体场景','有效时长只累计主线与 Daily。','已核对的规则与现状','还需要拍板','建议方案 · 待确认','一张计时口径与触发条件表。','原 P00','原 P1.5','Assets/Game/Timer.cs:10–12','建议协调顺序']) assert.ok(html.includes(value),value);
assert.ok(!html.includes('<p class="subtle">已确认硬依赖'));
assert.ok(!html.includes('已定边界'));
assert.ok(!html.includes('正文读取不完整：'));
assert.ok(html.includes('材料读取不完整：计时说明'));
assert.ok(!html.includes('href="https://example.test/source-table"'));
return html;
""")
        tags = Tags(html).tags
        self.assertTrue(any(tag == "details" for tag, _ in tags))
        self.assertFalse(any(tag == "details" and "open" in attrs for tag, attrs in tags))
        for tag, attrs in tags:
            if tag == "a" and (attrs.get("href") or "").startswith("http"):
                self.assertIn("noopener", attrs["rel"])

    def test_empty_brief_is_valid_and_legacy_fallback_does_not_invent_decisions(self) -> None:
        self.run_js(r"""
const run=fixture();
run.report.findings.push({id:'f2',title:'另一项待确认',requirementIds:['r2'],kind:'decision_needed',certainty:'needs_confirmation',explanation:'原文没有约定。',impact:'尚不能实施。',recommendation:'先询问产品。',evidence:[]});
const html=page.renderReport(run);
assert.ok(html.includes('这个历史报告没有单独的拍板清单'));
assert.ok(html.indexOf('共享计时需要协调')<html.indexOf('另一项待确认'));
assert.ok(html.includes('退出后是否保留本局时长？'));
assert.ok(html.includes('道具数量规则是什么？'));
assert.ok(!html.includes('具体场景'));
assert.ok(!html.includes('已核对的规则与现状'));
assert.ok(!html.includes('建议讨论顺序'));
run.report.decisionBrief={lead:'没有列出需要拍板的事项。',agenda:[],deliverySteps:[]};
const empty=page.renderReport(run);
assert.ok(page.usableBrief(run.report));
assert.ok(!empty.includes('这个历史报告'));
assert.ok(empty.includes('拍板清单之外的原分析发现'));
assert.ok(empty.includes('不能据此认定不存在冲突'));
""")

    def test_errors_gaps_staleness_and_read_progress_remain_visible(self) -> None:
        self.run_js(r"""
const run=fixture();
run.stale=true;run.staleReasons=['需求已有新修订'];run.error='模型读取中断';run.codeContext.evidenceFileCount=0;
run.coverage.failedDocumentIds=['d1'];
const html=page.renderReport(run,{readError:'离线，未能刷新'});
for(const value of ['报告已过期','需求已有新修订','模型读取中断','上次快照','1 项需求缺少 PRD','1 份文档读取失败','1 个附件未读取','缺少 PRD：','道具示意图','没有可核对的代码引用','读取后远端是否更新未再次检查','1 项变化待确认','不代表远端表格的全部需求']) assert.ok(html.includes(value),value);
run.status='analyzing';run.phase='analyzing';run.progress={completed:1,total:1};run.report=null;
const active=page.renderReport(run);
assert.ok(active.includes('PRD 读取进度 1 / 1 份，正在分析需求与代码'));
assert.ok(active.includes('id="requirement-2"'));
assert.ok(active.includes('P00'));
assert.ok(!active.includes('当前阶段已处理'));
assert.ok(!active.includes('analyzing'));
""")

    def test_external_text_is_escaped_and_private_fields_never_serialized(self) -> None:
        html = self.run_js(r"""
const run=withBrief();
run.requirements[0].title='<img src=x onerror=evil()>';
run.requirements[0].prdUrl='javascript:evil()';
run.report.decisionBrief.agenda[0].title='<svg onload=evil()>';
run.report.decisionBrief.agenda[0].scenario='</script><script>evil()</script>';
run.report.decisionBrief.agenda[0].knownFacts[0].evidence[0].quote='<b>rule</b>';
run.documents[0].url='https://user:secret@example.test/doc';
run.report.findings[0].evidence[0].sourceId='javascript:fake-code-url';
const html=page.renderReport(run,{projectName:'<script>project()</script>',token:'PRIVATE_CONTEXT_TOKEN'});
for(const value of ['<img','<svg','<script>','PRIVATE_','href="javascript:','href="https://user:secret']) assert.ok(!html.includes(value),value);
for(const value of ['&lt;img','&lt;svg','&lt;b&gt;rule','<code>javascript:fake-code-url']) assert.ok(html.includes(value),value);
assert.equal(page.safeExternalURL('data:text/html,evil'),'');
assert.equal(page.safeExternalURL('//example.test'),'');
return html;
""")
        self.assertFalse(any(tag in ("script", "img", "svg") for tag, _ in Tags(html).tags))

    def test_controller_reads_context_then_pinned_report_without_writes(self) -> None:
        self.run_js(r"""
const calls=[], scope={projectId:'p',version:'1.18.0',runId:'run-1'};
const controller=page.createPageController(async(path,options)=>{calls.push({path,options});return path.endsWith('/context')?context():response({ok:true,analysis:fixture()});},scope);
await controller.refresh();await controller.refresh();
assert.equal(controller.model.projectName,'示例项目');
assert.equal(controller.model.run.runId,'run-1');
assert.deepEqual(calls.map(x=>x.path),['/api/task-manager/context','/api/task-manager/analysis?project=p&version=1.18.0&runId=run-1','/api/task-manager/director/resolutions?projectId=p&version=1.18.0','/api/task-manager/analysis?project=p&version=1.18.0&runId=run-1','/api/task-manager/director/resolutions?projectId=p&version=1.18.0']);
assert.ok(calls.every(x=>x.options.method==='GET'&&!x.options.body));
assert.equal(calls[1].options.headers['X-Requirement-Flow-Token'],'PRIVATE_ROOT_TOKEN');
assert.ok(!JSON.stringify(controller.model).includes('PRIVATE_ROOT_TOKEN'));
""")

    def test_controller_records_schedule_choice_and_export_has_no_buttons(self) -> None:
        self.run_js(r"""
const calls=[], scope={projectId:'p',version:'1.18.0',runId:'run-1'};
let saved=[];
const controller=page.createPageController(async(path,options)=>{
 calls.push({path,options});
 if(path.endsWith('/context')) return context();
 if(path.endsWith('/director/resolve')){const body=JSON.parse(options.body);saved=[{requirementIds:body.requirementIds,choice:body.choice,orderIds:body.orderIds}];return response({ok:true,resolutions:saved});}
 if(path.includes('/director/resolutions')) return response({ok:true,resolutions:saved});
 return response({ok:true,analysis:fixture()});
},scope);
await controller.refresh();
assert.equal(await controller.resolve(['a','b'],'serial',['b','a']),true);
const post=calls.find(x=>x.path.endsWith('/director/resolve'));
assert.equal(post.options.method,'POST');
assert.equal(post.options.headers['X-Requirement-Flow-Token'],'PRIVATE_ROOT_TOKEN');
assert.deepEqual(JSON.parse(post.options.body),{projectId:'p',version:'1.18.0',runId:'run-1',requirementIds:['a','b'],choice:'serial',orderIds:['b','a']});
assert.deepEqual(controller.model.resolutions.map(x=>x.choice),['serial']);
assert.ok(!JSON.stringify(controller.model).includes('PRIVATE_ROOT_TOKEN'));
const exported=page.downloadHTML(controller.model.run,{projectName:'示例项目'},'');
assert.ok(!exported.includes('data-resolve'));
""")

    def test_unchanged_finding_remains_confirmed_and_new_rule_gets_its_own_action(self) -> None:
        self.run_js(r"""
const run=fixture(), original=run.report.findings[0];
original.certainty='confirmed';
run.report.findings.push({...original,id:'f2',kind:'rule_conflict',title:'新规则互斥'});
run.findingBases={f1:'old-source',f2:'new-source'};
run.decisionDigest='this-report';
const saved={requirementIds:['r1','r2'],choice:'parallel',findings:[{basis:'old-source'}]};
const html=page.renderReport(run,{interactive:true,resolutions:[saved]});
assert.ok(html.includes('本条依据已确认'));
assert.ok(html.includes('请核对本条新增或变更的依据'));
assert.ok(html.includes('data-finding-id="f2"'));
const calls=[], scope={projectId:'p',version:run.version,runId:run.runId};
const controller=page.createPageController(async(path,options)=>{
  if(path.endsWith('/context')) return context();
  if(path.endsWith('/director/resolve')) { calls.push(JSON.parse(options.body)); return response({ok:true,resolutions:[saved]}); }
  if(path.includes('/director/resolutions')) return response({ok:true,resolutions:[saved]});
  return response({ok:true,analysis:run});
},scope);
await controller.refresh();
assert.ok(await controller.resolve(['r1','r2'],'parallel',[],'f2'));
assert.equal(calls[0].findingId,'f2');
assert.equal(calls[0].decisionDigest,'this-report');
""")

    def test_controller_rejects_wrong_scope_and_preserves_last_snapshot_on_failures(self) -> None:
        self.run_js(r"""
let next=response({analysis:fixture()});
const controller=page.createPageController(async path=>path.endsWith('/context')?context():next,{projectId:'p',version:'1.18.0',runId:'run-1'});
await controller.refresh();const previous=controller.model.run;
for(const replacement of [null,{...fixture(),version:'1.19.0'},{...fixture(),projectId:'other'},{...fixture(),runId:'run-2'}]) {
 next=response({analysis:replacement});await controller.refresh();
 assert.equal(controller.model.run,previous);assert.ok(controller.model.error);
}
next={ok:false,status:503,json:async()=>({ok:false,error:'服务暂不可用'})};await controller.refresh();
assert.equal(controller.model.run,previous);assert.equal(controller.model.error,'服务暂不可用');
next={ok:true,status:200,json:async()=>{throw new Error('invalid');}};await controller.refresh();
assert.equal(controller.model.run,previous);assert.ok(controller.model.error.includes('有效数据'));
""")

    def test_duplicate_requests_disposal_and_empty_records_do_not_start_analysis(self) -> None:
        self.run_js(r"""
const pending=deferred(), calls=[];
const controller=page.createPageController(async(path,options)=>{calls.push({path,options});return path.endsWith('/context')?context():pending.promise;},{projectId:'p',version:'1.18.0',runId:''});
const waiting=controller.refresh();await tick();await controller.refresh();
assert.equal(calls.length,2);
controller.dispose();pending.resolve(response({analysis:fixture()}));await waiting;
assert.equal(controller.model.run,null);await controller.refresh();assert.equal(calls.length,2);
const empty=page.createPageController(async path=>path.endsWith('/context')?context():response({analysis:null}),{projectId:'p',version:'',runId:''});
await empty.refresh();assert.equal(empty.model.loaded,true);assert.equal(empty.model.error,'');
const invalidCalls=[];
const unknown=page.createPageController(async path=>{invalidCalls.push(path);return context();},{projectId:'unknown',version:'1.0',runId:''});
await unknown.refresh();assert.equal(invalidCalls.length,1);assert.ok(unknown.model.error.includes('尚未配置'));
""")

    def test_export_is_standalone_script_free_and_contains_only_presentation_fields(self) -> None:
        html = self.run_js(r"""
const run=withBrief();
const html=page.downloadHTML(run,{projectName:'示例项目',token:'PRIVATE_CONTEXT_TOKEN'},'body{color:#123} /* </style><script>attack()</script> */');
for(const value of ['PRIVATE_','<script','/api/task-manager','/task-manager-analysis.js','/task-manager-analysis.css','<link']) assert.ok(!html.includes(value),value);
assert.ok(html.startsWith('<!doctype html>'));
assert.ok(html.includes('body{color:#123}'));
assert.ok(html.includes('有效时长只累计主线与 Daily。'));
assert.ok(!page.downloadFilename(run,'a/b:*?').includes('/'));
return html;
""")
        tags = Tags(html).tags
        self.assertFalse(any(tag in ("script", "link", "iframe", "form") for tag, _ in tags))
        self.assertEqual(sum(tag == "style" for tag, _ in tags), 1)
        for tag, attrs in tags:
            if tag == "a":
                self.assertTrue((attrs["href"] or "").startswith(("#", "https://", "http://")))

    def test_update_reloads_prds_via_server_and_pins_new_run_without_carrying_answers(self) -> None:
        self.run_js(r"""
const calls=[], scope={projectId:'p',version:'1.18.0',runId:'run-1'};
const previous=withBrief(), next={...fixture(),runId:'run-2',status:'reading',report:null};
const saved={runId:'run-1',revision:'r1',answers:{}};
const controller=page.createPageController(async(path,options)=>{
 calls.push({path,options});
 if(path.endsWith('/context')) return context();
 if(path.includes('/director/resolutions')) return response({publication:saved,resolutions:[]});
 return response({analysis:path.endsWith('/start')||path.endsWith('runId=run-2')?next:previous});
},scope);
await controller.refresh();
const draftStorage=new Map(), storage={getItem:k=>draftStorage.get(k),setItem:(k,v)=>draftStorage.set(k,v)};
const drafts=page.createAnswerDrafts(()=>storage), question=page.decisionQuestions(previous)[0];
drafts.save(previous,question.key,'custom','原问题的答案');
assert.equal((await controller.regenerate()).runId,'run-2');
assert.equal(controller.model.run.status,'reading');assert.equal(scope.runId,'run-2');
assert.equal(controller.model.publication,null);assert.deepEqual(controller.model.resolutions,[]);
assert.deepEqual(drafts.read(next),{});assert.equal(drafts.read(previous)[question.key].note,'原问题的答案');
const posts=calls.filter(call=>call.options.method==='POST');assert.equal(posts.length,1);
assert.equal(posts[0].path,'/api/task-manager/analysis/start');
assert.deepEqual(JSON.parse(posts[0].options.body),{projectId:'p',version:'1.18.0'});
assert.equal(posts[0].options.headers['X-Requirement-Flow-Token'],'PRIVATE_ROOT_TOKEN');
await controller.refresh();assert.ok(calls.some(call=>call.path.endsWith('runId=run-2')));
assert.equal(await controller.regenerate(),null);
assert.equal(calls.filter(call=>call.options.method==='POST').length,1);
""")

    def test_update_failure_or_wrong_scope_preserves_snapshot_and_link(self) -> None:
        self.run_js(r"""
let next=response({analysis:null});const scope={projectId:'p',version:'1.18.0',runId:'run-1'};
const controller=page.createPageController(async(path,options)=>path.endsWith('/context')?context():options.method==='POST'?next:response({analysis:fixture()}),scope);
await controller.refresh();const previous=controller.model.run;
for(const invalid of [null,{...fixture(),projectId:'other'},{...fixture(),version:'2.0'},{...fixture(),status:'toString'},{...fixture(),runId:1}]) {
 next=response({analysis:invalid});assert.equal(await controller.regenerate(),null);
 assert.equal(controller.model.run,previous);assert.equal(scope.runId,'run-1');assert.ok(controller.model.error);
}
next={ok:false,status:409,json:async()=>({error:'已有版本分析正在运行'})};
assert.equal(await controller.regenerate(),null);assert.equal(controller.model.run,previous);
assert.equal(controller.model.error,'已有版本分析正在运行');assert.equal(scope.runId,'run-1');
next={ok:true,json:async()=>{throw Error('invalid');}};
assert.equal(await controller.regenerate(),null);assert.ok(controller.model.error.includes('有效数据'));
assert.equal(controller.model.regenerating,false);
""")

    def test_update_deduplicates_requests_and_ignores_disposed_response(self) -> None:
        self.run_js(r"""
const pending=deferred(), calls=[], scope={projectId:'p',version:'1.18.0',runId:'run-1'};
const controller=page.createPageController(async(path,options)=>{
 calls.push({path,options});return path.endsWith('/context')?context():options.method==='POST'?pending.promise:response({analysis:fixture()});
},scope);
assert.equal(await controller.regenerate(),null);assert.equal(calls.length,0);
await controller.refresh();const previous=controller.model.run;
const first=controller.regenerate();assert.equal(controller.model.regenerating,true);
await controller.regenerate();await controller.refresh();
assert.equal(calls.filter(call=>call.options.method==='POST').length,1);
controller.dispose();pending.resolve(response({analysis:{...fixture(),runId:'run-2',status:'reading'}}));
assert.equal(await first,null);assert.equal(controller.model.run,previous);assert.equal(scope.runId,'run-1');
""")

    def test_update_button_pins_new_link_and_polls_until_completed(self) -> None:
        self.run_js(r"""
const elements=new Map(), events={}, documentEvents={}, calls=[], timers=new Map(), links=[];
let timerId=0, next={...withBrief(),runId:'run-2',status:'reading',report:null};
for(const id of ['back-manager','refresh-report','regenerate-report','previous-report','previous-report-note','download-report','print-report','page-error','page-status','report-root']){
 elements.set(id,{innerHTML:'',handlers:{},querySelectorAll(){return [];},setAttribute(){},addEventListener(name,fn){this.handlers[name]=fn;}});
}
const doc={getElementById:id=>elements.get(id),hidden:false,addEventListener(name,fn){documentEvents[name]=fn;}};
const win={document:doc,location:{href:'http://localhost/manager/analysis?project=p&version=1.18.0&runId=run-1'},
 history:{replaceState(a,b,url){links.push(url);}},
 addEventListener(name,fn){events[name]=fn;},setTimeout(fn){timers.set(++timerId,fn);return timerId;},clearTimeout(id){timers.delete(id);},
 fetch:async(path,options)=>{calls.push({path,options});if(path.endsWith('/context'))return context();
  if(path.includes('/director/resolutions'))return response({resolutions:[],publication:null});
  return response({analysis:path.endsWith('/start')||path.endsWith('runId=run-2')?next:withBrief()});}
};
const controller=page.mount(win);await tick();
assert.equal(calls.filter(call=>call.options.method==='POST').length,0);
assert.equal(elements.get('regenerate-report').disabled,false);
await elements.get('regenerate-report').handlers.click();
assert.equal(calls.filter(call=>call.options.method==='POST').length,1);
assert.equal(links.length,1);assert.equal(page.parseScope(links[0]).runId,'run-2');
assert.equal(new URL(links[0]).searchParams.get('previousRunId'),'run-1');
assert.equal(elements.get('previous-report-note').hidden,false);
assert.equal(page.parseScope(elements.get('previous-report').href).runId,'run-1');
assert.equal(elements.get('regenerate-report').disabled,true);
assert.equal(elements.get('download-report').disabled,true);
assert.equal(timers.size,1);
doc.hidden=true;documentEvents.visibilitychange();assert.equal(timers.size,0);
doc.hidden=false;documentEvents.visibilitychange();await tick();assert.equal(timers.size,1);
next={...withBrief(),runId:'run-2',status:'completed'};
const [id,poll]=timers.entries().next().value;timers.delete(id);poll();await tick();
assert.equal(controller.model.run.status,'completed');assert.equal(timers.size,0);
assert.equal(elements.get('regenerate-report').disabled,false);
assert.equal(elements.get('download-report').disabled,false);
events.pagehide();assert.equal(timers.size,0);
""")

    def test_previous_report_choice_response_cannot_overwrite_new_run(self) -> None:
        self.run_js(r"""
const pending=deferred();
const controller=page.createPageController(async(path,options)=>{
 if(path.endsWith('/context'))return context();
 if(path.endsWith('/director/resolve'))return pending.promise;
 if(path.endsWith('/start'))return response({analysis:{...fixture(),runId:'run-2',status:'reading',report:null}});
 return response({analysis:fixture()});
},{projectId:'p',version:'1.18.0',runId:'run-1'});
await controller.refresh();const resolving=controller.resolve(['r1','r2'],'parallel');
await controller.regenerate();pending.resolve(response({resolutions:[{choice:'parallel'}]}));
assert.equal(await resolving,false);assert.deepEqual(controller.model.resolutions,[]);
assert.equal(controller.model.run.runId,'run-2');
""")

    def test_mount_refresh_and_download_clicks_use_only_get_and_export_same_snapshot(self) -> None:
        self.run_js(r"""
const elements=new Map(), events={}, calls=[], downloads=[], blobs=[];
const element=id=>({id,hidden:false,disabled:false,textContent:'',innerHTML:'',href:'',handlers:{},details:[],
 setAttribute(name,value){this[name]=value;},addEventListener(name,fn){this.handlers[name]=fn;},querySelectorAll(){return this.details;}});
for(const id of ['back-manager','refresh-report','regenerate-report','previous-report','previous-report-note','download-report','print-report','page-error','page-status','report-root'])elements.set(id,element(id));
const doc={title:'',getElementById:id=>elements.get(id),body:{appendChild(){}},addEventListener(){},
 createElement(){return {click(){downloads.push({href:this.href,name:this.download});},remove(){}};}};
const cssPending=deferred();let shouldFail=false;
const win={document:doc,location:{href:'http://localhost/manager/analysis?project=p&version=1.18.0&runId=run-1'},
 fetch:async(path,options)=>{calls.push({path,options});if(path.endsWith('.css'))return cssPending.promise;if(path.endsWith('/context'))return context();if(shouldFail)throw new Error('刷新失败');return response({analysis:withBrief()});},
 addEventListener(name,fn){events[name]=fn;},Blob:class {constructor(parts){this.parts=parts;blobs.push(this);}},
 URL:{createObjectURL(){return 'blob:report';},revokeObjectURL(){}},setTimeout(fn){fn();},print(){this.printed=true;}};
const controller=page.mount(win);await tick();await tick();
assert.ok(elements.get('report-root').innerHTML.includes('先明确计时口径'));
assert.equal(elements.get('back-manager').href,'/manager?project=p&version=1.18.0');
assert.equal(elements.get('download-report').disabled,false);
await elements.get('refresh-report').handlers.click();
const downloading=elements.get('download-report').handlers.click();
assert.equal(elements.get('download-report').disabled,true);
await elements.get('download-report').handlers.click();
cssPending.resolve({ok:true,text:async()=>'.decision{color:#123}'});await downloading;
assert.equal(downloads.length,1);assert.equal(blobs.length,1);
assert.ok(blobs[0].parts[0].includes('.decision{color:#123}'));
assert.ok(blobs[0].parts[0].includes('有效时长只累计主线与 Daily。'));
assert.ok(!blobs[0].parts[0].includes('PRIVATE_'));
assert.ok(!blobs[0].parts[0].includes('<script'));
elements.get('print-report').handlers.click();assert.equal(win.printed,true);
shouldFail=true;const oldMarkup=elements.get('report-root').innerHTML;await elements.get('refresh-report').handlers.click();
assert.equal(elements.get('report-root').innerHTML,oldMarkup);assert.ok(elements.get('page-error').textContent.includes('刷新失败'));
assert.ok(calls.every(call=>call.options.method==='GET'&&!call.options.body));
assert.equal(calls.filter(call=>call.path.endsWith('.css')).length,1);
assert.ok(calls.filter(call=>call.path.startsWith('/api/task-manager/analysis')).every(call=>call.path.endsWith('runId=run-1')));
events.pagehide();const count=calls.length;await controller.refresh();assert.equal(calls.length,count);
""")


if __name__ == "__main__":
    unittest.main()
