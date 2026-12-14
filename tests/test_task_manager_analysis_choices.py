from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
NODE_BIN = shutil.which("node")


class ReportTags(HTMLParser):
    def __init__(self, html: str) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))


@unittest.skipUnless(NODE_BIN, "Node.js is required to execute answer draft tests")
class AnalysisChoiceTests(unittest.TestCase):
    def run_js(self, body: str) -> object:
        prefix = r"""
const assert = require('node:assert/strict');
const page = require(process.argv[1]);
const clone = value => JSON.parse(JSON.stringify(value));
const storage = () => {
 const values = new Map();
 return {values, getItem:key=>values.get(key) || null, setItem:(key,value)=>values.set(key,value)};
};
const fixture = () => ({
 projectId:'project-a',version:'2.2.0',runId:'analysis-1',status:'completed',
 token:'PRIVATE_RUN_TOKEN',modelActivity:'PRIVATE_MODEL_ACTIVITY',
 requirements:[{id:'r1',title:'主线统计',priority:'P1'},{id:'r2',title:'生存统计',priority:'P2'}],
 documents:[{id:'d1',title:'计时说明',body:'PRIVATE_DOCUMENT_BODY',url:'https://example.test/prd'}],
 coverage:{totalRequirements:2,requirementsWithReadPrd:2,totalDocuments:1,readDocuments:1},
 report:{summary:'确认两个模式是否共享入口。',findings:[],questions:[],priorities:[],dependencies:[],
  decisionBrief:{lead:'先确定入口。',agenda:[{
   id:'timing',title:'计时入口是否共用',discussionStage:'first',requirementIds:['r1','r2'],findingIds:[],
   reason:'会影响入口验收。',scenario:'玩家从主线进入生存模式。',
   knownFacts:[{text:'两个模式分别计时。',evidence:[]}],
   decisions:['两个模式是否使用同一个展示入口？','退出后展示什么？'],
   decisionOptions:[{decisionIndex:0,options:[
    {label:'共享展示入口',consequence:'需要同时展示模式名称。'},
    {label:'分别展示',consequence:'两个模式各保留一个入口。'}
   ],recommendedIndex:1}],
   proposal:'先保留两个入口。',deliverable:'更新入口验收说明。'
  }],deliverySteps:[]}
 }
});
const emptyPublication = () => ({runId:'',revision:'',answers:{}});
const syncPage = async (run, snapshot, post) => {
 const calls=[], state={snapshot};
 const fetcher=async(path,options)=>{
  calls.push({path,options});
  const reply=body=>({ok:true,status:200,json:async()=>body});
  if(path.endsWith('/context')) return reply({token:'local-token',projects:[{id:run.projectId,name:'示例'}]});
  if(path.includes('/director/resolutions')) return reply({ok:true,resolutions:[],publication:state.snapshot});
  if(path.endsWith('/director/decisions')) return post(JSON.parse(options.body),reply);
  return reply({ok:true,analysis:run});
 };
 const controller=page.createPageController(fetcher, {projectId:run.projectId,version:run.version,runId:run.runId});
 await controller.refresh();
 return {controller,state,calls};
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

    def test_options_are_actual_answers_and_recommendation_is_not_a_selection(self) -> None:
        html = self.run_js(r"""
const run=fixture(), questions=page.decisionQuestions(run);
assert.equal(questions.length,2);
assert.equal(questions[0].question,'两个模式是否使用同一个展示入口？');
const html=page.renderReport(run,{interactive:true});
for(const value of ['共享展示入口','需要同时展示模式名称。','分别展示','两个模式各保留一个入口。','补充答案','暂不决定','<em>建议</em>']) assert.ok(html.includes(value),value);
assert.ok(html.indexOf('两个模式是否使用同一个展示入口？')<html.indexOf('共享展示入口'));
assert.ok(html.indexOf('共享展示入口')<html.indexOf('查看已核对的规则与现状、建议方案'));
return html;
""")
        tags = ReportTags(html).tags
        radios = [attrs for tag, attrs in tags if tag == "input" and attrs.get("type") == "radio"]
        self.assertEqual(len(radios), 6)
        self.assertFalse(any("checked" in attrs for attrs in radios))
        self.assertEqual(sum("open" in attrs for tag, attrs in tags if tag == "details"), 1)

    def test_legacy_report_without_options_keeps_original_question_and_free_answer(self) -> None:
        html = self.run_js(r"""
const run=fixture();
delete run.report.decisionBrief;
run.report.findings=[{id:'finding-1',title:'退出状态待确定',requirementIds:['r1'],kind:'decision_needed',certainty:'needs_confirmation',explanation:'当前材料没有退出规则。',recommendation:'确认退出后的展示状态。'}];
run.report.questions=[{question:'退出后是否保留本局时长？',requirementIds:['r1']}];
const questions=page.decisionQuestions(run);
assert.equal(questions.length,1);
assert.equal(questions[0].question,'退出后是否保留本局时长？');
assert.equal(questions[0].spec,undefined);
const drafts=page.createAnswerDrafts(()=>storage());
const answers=drafts.save(run,questions[0].key,'custom','退出后只保留累计时长。');
const html=page.renderReport(run,{interactive:true,answers});
assert.ok(html.includes('退出后是否保留本局时长？'));
assert.ok(html.includes('这份报告尚未提供可选方案'));
assert.ok(html.includes('补充答案：退出后只保留累计时长。'));
assert.ok(!html.includes('value="option-'));
return html;
""")
        checked = [attrs for tag, attrs in ReportTags(html).tags if tag == "input" and "checked" in attrs]
        self.assertEqual([attrs["value"] for attrs in checked], ["custom"])

    def test_drafts_restore_across_instances_and_are_isolated_by_project_version_run(self) -> None:
        self.run_js(r"""
const run=fixture(), saved=storage(), key=page.decisionQuestions(run)[0].key;
let drafts=page.createAnswerDrafts(()=>saved);
drafts.save(run,key,'option-1');
drafts=page.createAnswerDrafts(()=>saved);
assert.equal(drafts.read(run)[key].choice,'option-1');
assert.ok(page.renderReport(run,{interactive:true,answers:drafts.read(run)}).includes('value="option-1" checked'));
for(const patch of [{projectId:'project-b'},{version:'2.3.0'},{version:''},{runId:'analysis-2'}]) {
 assert.deepEqual(drafts.read({...run,...patch}),{});
}
assert.equal(drafts.read(run)[key].choice,'option-1');
assert.ok(drafts.message.includes('草稿'));
""")

    def test_changed_questions_rules_or_options_do_not_reuse_stale_answers(self) -> None:
        self.run_js(r"""
const run=fixture(), saved=storage(), drafts=page.createAnswerDrafts(()=>saved), key=page.decisionQuestions(run)[0].key;
drafts.save(run,key,'option-0');
const mutations=[
 item=>item.decisions[0]='是否只有主线展示入口？',
 item=>item.decisionOptions[0].options[0].label='隐藏入口',
 item=>item.decisionOptions[0].options[0].consequence='玩家不能再查看时长。',
 item=>item.scenario='只针对新玩家。',
 item=>item.knownFacts[0].text='两个模式不再分别计时。',
 item=>item.proposal='仅保留主线入口。',
 item=>item.requirementIds=['r1'],
];
for(const mutate of mutations){
 const changed=clone(run);mutate(changed.report.decisionBrief.agenda[0]);
 assert.deepEqual(drafts.read(changed),{});
 const html=page.renderReport(changed,{interactive:true,answers:drafts.read(run)});
 assert.ok(!html.includes('value="option-0" checked'));
}
assert.equal(drafts.read(run)[key].choice,'option-0');
""")

    def test_reordering_agenda_keeps_answer_attached_to_its_question(self) -> None:
        self.run_js(r"""
const run=fixture(), second=clone(run.report.decisionBrief.agenda[0]);
second.id='exit';second.title='退出展示';second.decisions=['退出后是否清空时长？'];second.decisionOptions=[];
run.report.decisionBrief.agenda.push(second);
const saved=storage(), drafts=page.createAnswerDrafts(()=>saved), questions=page.decisionQuestions(run);
drafts.save(run,questions[0].key,'option-1');drafts.save(run,questions[2].key,'defer');
run.report.decisionBrief.agenda.reverse();
const answers=drafts.read(run);
assert.equal(answers[questions[0].key].choice,'option-1');
assert.equal(answers[questions[2].key].choice,'defer');
const html=page.renderReport(run,{interactive:true,answers});
assert.ok(html.includes('讨论草稿：分别展示'));
assert.ok(html.includes('讨论草稿：暂不决定'));
""")

    def test_clear_and_invalid_choice_cannot_overwrite_other_answers(self) -> None:
        self.run_js(r"""
const run=fixture(), saved=storage(), drafts=page.createAnswerDrafts(()=>saved), [first,second]=page.decisionQuestions(run);
drafts.save(run,first.key,'option-0');drafts.save(run,second.key,'custom','保留累计时长');
for(const invalid of ['option-2','option--1','true','option-0 trailing']) {
 drafts.save(run,first.key,invalid);
 assert.equal(drafts.read(run)[first.key].choice,'option-0');
}
drafts.save(run,'unknown:0','defer');
assert.equal(Object.keys(drafts.read(run)).length,2);
drafts.save(run,first.key,'');
const restored=page.createAnswerDrafts(()=>saved).read(run);
assert.equal(restored[first.key],undefined);
assert.equal(restored[second.key].note,'保留累计时长');
""")

    def test_storage_failure_retains_current_page_answer_and_reports_unsaved_status(self) -> None:
        self.run_js(r"""
const run=fixture(), key=page.decisionQuestions(run)[0].key;
for(const provider of [()=>{throw new Error('denied');},()=>({getItem(){return null;},setItem(){throw new Error('quota');}})]) {
 const drafts=page.createAnswerDrafts(provider);
 drafts.save(run,key,'option-0');
 assert.equal(drafts.read(run)[key].choice,'option-0');
 assert.ok(drafts.message.includes('仅本页保留'));
 assert.ok(!drafts.message.includes('草稿已保存'));
 const html=page.downloadHTML(run,{answers:drafts.read(run)});
 assert.ok(html.includes('讨论草稿：共享展示入口'));
}
const malformed=page.createAnswerDrafts(()=>({getItem:()=>'{broken json'}));
assert.deepEqual(malformed.read(run),{});
assert.ok(malformed.message.includes('无法读取'));
""")

    def test_export_forces_static_answers_and_escapes_user_text(self) -> None:
        html = self.run_js(r"""
const run=fixture(), saved=storage(), drafts=page.createAnswerDrafts(()=>saved), questions=page.decisionQuestions(run);
drafts.save(run,questions[0].key,'option-1');
const note='<img src=x onerror="evil()"> & </textarea><script>evil()</script>';
drafts.save(run,questions[1].key,'custom',note);
const html=page.downloadHTML(run,{interactive:true,answers:drafts.read(run),token:'PRIVATE_CONTEXT_TOKEN'},'body{color:#123}');
assert.ok(html.includes('讨论草稿：分别展示'));
assert.ok(html.includes('补充答案：&lt;img'));
assert.ok(html.includes('&lt;/textarea&gt;&lt;script&gt;'));
for(const unsafe of ['PRIVATE_','<script','<img','<input','<textarea','data-resolve','/api/task-manager']) assert.ok(!html.includes(unsafe),unsafe);
return html;
""")
        tags = ReportTags(html).tags
        self.assertFalse(any(tag in {"script", "input", "textarea", "button", "form"} for tag, _ in tags))
        self.assertTrue(all("open" in attrs for tag, attrs in tags if tag == "details"))

    def test_unanswered_and_deferred_are_distinct_in_export(self) -> None:
        self.run_js(r"""
const run=fixture(), saved=storage(), drafts=page.createAnswerDrafts(()=>saved), questions=page.decisionQuestions(run);
drafts.save(run,questions[0].key,'defer');
const html=page.downloadHTML(run,{answers:drafts.read(run)});
assert.ok(html.includes('讨论草稿：暂不决定'));
assert.ok(html.includes('讨论草稿：尚未选择'));
drafts.save(run,questions[1].key,'custom','   ');
assert.ok(page.downloadHTML(run,{answers:drafts.read(run)}).includes('补充答案尚未填写'));
""")

    def test_explicit_sync_sends_only_chosen_answers_and_displays_director_receipt(self) -> None:
        self.run_js(r"""
const run=fixture(), drafts=page.createAnswerDrafts(()=>storage()), [q1,q2]=page.decisionQuestions(run);
run.decisionDigest='reviewed-report-digest';
const publication={runId:run.runId,revision:'receipt-1',answers:{
 [q1.key]:{title:q1.item.title,scenario:q1.item.scenario,choice:'option-0',note:'',question:q1.question,answer:'共享展示入口',consequence:'需要同时展示模式名称。',requirementIds:['r1','r2']},
 [q2.key]:{title:q2.item.title,scenario:q2.item.scenario,choice:'defer',note:'',question:q2.question,answer:'暂不决定',consequence:'',requirementIds:['r1','r2']},
}};
const {controller,calls}=await syncPage(run,emptyPublication(),(payload,reply)=>reply({ok:true,publication}));
drafts.save(run,q1.key,'custom','曾经输入的草稿');
drafts.save(run,q1.key,'option-0','曾经输入的草稿');
drafts.save(run,q2.key,'defer');
assert.ok(calls.every(call=>call.options.method==='GET'));
assert.equal(await controller.publish(drafts.read(run)),true);
const bodies=calls.filter(call=>call.options.method==='POST');
assert.equal(bodies.length,1);
assert.equal(bodies[0].options.headers['X-Requirement-Flow-Token'],'local-token');
assert.deepEqual(JSON.parse(bodies[0].options.body),{
 projectId:'project-a',version:'2.2.0',runId:'analysis-1',expectedRevision:'',decisionDigest:'reviewed-report-digest',
 answers:{[q1.key]:{choice:'option-0',note:''},[q2.key]:{choice:'defer',note:''}}
});
const html=page.renderReport(run,{...controller.model,interactive:true,answers:drafts.read(run)});
for(const label of ['总监记录的 2 条答案','已同步给总监','暂不决定，待确认','涉及需求：主线统计、生存统计']) assert.ok(html.includes(label),label);
assert.equal(await controller.publish(drafts.read(run)),false);
""")

    def test_new_browser_keeps_other_published_answers_and_withdrawal_is_explicit(self) -> None:
        self.run_js(r"""
const run=fixture(), [q1,q2]=page.decisionQuestions(run), drafts=page.createAnswerDrafts(()=>storage());
const publication={runId:run.runId,revision:'old',answers:{
 [q1.key]:{title:q1.item.title,scenario:q1.item.scenario,choice:'option-0',note:'',question:q1.question,answer:'共享展示入口',consequence:'需要同时展示模式名称。',requirementIds:['r1','r2']},
 [q2.key]:{title:q2.item.title,scenario:q2.item.scenario,choice:'custom',note:'保留统计',question:q2.question,answer:'保留统计',requirementIds:['r1','r2']}
}};
const {controller,calls}=await syncPage(run,publication,(_,reply)=>reply({ok:true,publication:{runId:run.runId,revision:'new',answers:{}}}));
const remote=controller.model.publication;
assert.deepEqual(Object.keys(drafts.read(run,remote)),[q1.key,q2.key]);
assert.equal(await controller.publish(drafts.read(run,remote)),false);
drafts.save(run,q1.key,'option-1','',remote);
assert.equal(drafts.read(run,remote)[q2.key].note,'保留统计');
drafts.save(run,q2.key,'','',remote);
let asked='';
assert.equal(await controller.publish(drafts.read(run,remote),msg=>{asked=msg;return false;}),false);
assert.ok(asked.includes('撤回已清除的 1 条'));
drafts.save(run,q1.key,'','',remote);
assert.deepEqual(drafts.read(run,remote),{});
assert.equal(await controller.publish(drafts.read(run,remote)),false);
assert.equal(await controller.publish(drafts.read(run,remote),msg=>msg.includes('撤回这个版本的全部 2 条')),true);
const posts=calls.filter(call=>call.options.method==='POST');
assert.equal(posts.length,1);
assert.deepEqual(JSON.parse(posts[0].options.body).answers,{});
assert.equal(JSON.parse(posts[0].options.body).expectedRevision,'old');
""")

    def test_cross_run_replacement_conflicts_fail_closed_and_keep_local_draft(self) -> None:
        self.run_js(r"""
const run=fixture(), [q1]=page.decisionQuestions(run), drafts=page.createAnswerDrafts(()=>storage());
const previous={runId:'other-run',revision:'old',answers:{
 [q1.key]:{choice:'custom',note:'上轮决定',question:'上轮问题？',answer:'<img src=x>'}
}};
const {controller,state,calls}=await syncPage(run,previous,()=>({ok:false,status:409,json:async()=>({ok:false,error:'已发生并发修改'})}));
assert.deepEqual(drafts.read(run,previous),{});
drafts.save(run,q1.key,'option-1');
const html=page.renderReport(run,{...controller.model,answers:drafts.read(run),interactive:true});
assert.ok(html.includes('来自另一份分析报告'));assert.ok(html.includes('&lt;img src=x&gt;'));assert.ok(!html.includes('<img'));
assert.equal(await controller.publish(drafts.read(run)),false);
assert.equal(await controller.publish(drafts.read(run),msg=>msg.includes('替换另一次分析')),false);
assert.ok(controller.model.publicationError.includes('并发修改'));
assert.equal(controller.model.publication.revision,'old');
assert.equal(drafts.read(run)[q1.key].choice,'option-1');
await controller.publish(drafts.read(run),()=>true);
assert.equal(calls.filter(call=>call.options.method==='POST').length,1);
state.snapshot=null;await controller.refresh();assert.equal(controller.model.publication,null);
assert.equal(await controller.publish(drafts.read(run),()=>true),false);
state.snapshot=emptyPublication();run.stale=true;await controller.refresh();
assert.equal(await controller.publish(drafts.read(run)),false);
run.stale=false;drafts.save(run,q1.key,'custom','   ');await controller.refresh();
assert.equal(await controller.publish(drafts.read(run)),false);
assert.equal(calls.filter(call=>call.options.method==='POST').length,1);
""")

    def test_report_click_submits_restored_browser_draft_and_renders_receipt(self) -> None:
        self.run_js(r"""
const run=fixture(), [q1]=page.decisionQuestions(run), browserStorage=storage();
page.createAnswerDrafts(()=>browserStorage).save(run,q1.key,'custom','进入关卡时选择对应模式');
const elements=new Map(), calls=[];
for(const id of ['back-manager','refresh-report','regenerate-report','previous-report','previous-report-note','download-report','print-report','page-error','page-status','report-root']){
 elements.set(id,{innerHTML:'',handlers:{},querySelectorAll(){return [];},setAttribute(){},addEventListener(name,fn){this.handlers[name]=fn;}});
}
const win={
 document:{getElementById:id=>elements.get(id),addEventListener(){}},localStorage:browserStorage,location:{href:'http://localhost/manager/analysis?project=project-a&version=2.2.0'},
 addEventListener(){},fetch:async(path,options)=>{
  calls.push({path,options});let data;
  if(path.endsWith('/context')) data={projects:[{id:run.projectId}],token:'local-token'};
  else if(path.includes('/director/resolutions')) data={ok:true,resolutions:[],publication:emptyPublication()};
  else if(path.endsWith('/director/decisions')) {
   const chosen=JSON.parse(options.body).answers[q1.key];
   data={ok:true,publication:{runId:run.runId,revision:'receipt',answers:{
    [q1.key]:{...chosen,title:q1.item.title,scenario:q1.item.scenario,question:q1.question,answer:chosen.note,requirementIds:['r1','r2']}}}};
  } else data={ok:true,analysis:run};
  return {ok:true,json:async()=>data};
 }
};
const controller=page.mount(win);await new Promise(resolve=>setImmediate(resolve));
const root=elements.get('report-root');
assert.ok(root.innerHTML.includes('讨论草稿：补充答案：进入关卡时选择对应模式'));
assert.ok(root.innerHTML.includes('data-publish-decisions>同步给总监'));
assert.equal(calls.filter(item=>item.options.method==='POST').length,0);
await root.handlers.click({target:{closest:selector=>selector==='button[data-publish-decisions]'?{}:null}});
assert.ok(root.innerHTML.includes('总监记录的 1 条答案'));assert.ok(root.innerHTML.includes('已同步给总监'));
assert.equal(controller.model.publication.answers[q1.key].answer,'进入关卡时选择对应模式');
""")

    def test_same_run_does_not_restore_or_label_an_answer_with_changed_meaning(self) -> None:
        self.run_js(r"""
const run=fixture(), [q]=page.decisionQuestions(run), drafts=page.createAnswerDrafts(()=>storage());
const pub={runId:run.runId,revision:'original',answers:{[q.key]:{
 title:q.item.title,scenario:q.item.scenario,question:q.question,requirementIds:q.item.requirementIds,
 choice:'option-0',note:'',answer:'共享展示入口',consequence:'需要同时展示模式名称。'
}}};
assert.equal(drafts.read(run,pub)[q.key].choice,'option-0');
for(const mutation of [a=>a.decisions[0]='新问题？',a=>a.requirementIds=['r2'],a=>a.scenario='新场景',
 a=>a.title='另一件事',a=>a.decisionOptions[0].options[0].label='隐藏入口',a=>a.decisionOptions[0].options[0].consequence='不展示模式名。']){
 const changed=clone(run);mutation(changed.report.decisionBrief.agenda[0]);
 const fresh=page.createAnswerDrafts(()=>storage());
 assert.deepEqual(fresh.read(changed,pub),{});
 const selected=fresh.save(changed,q.key,'option-0','',pub);
 const html=page.renderReport(changed,{interactive:true,answers:selected,publication:pub});
 assert.ok(!html.includes('>已同步给总监</button>'));
}
delete run.report.decisionBrief;
run.report.findings=[{id:'F',title:'同处一段逻辑',requirementIds:['r1','r2'],explanation:'两者共用开关。'}];
run.report.questions=[{question:'第一条需求是否保留？',requirementIds:['r1']}];
const legacy={runId:run.runId,revision:'original',answers:{'F:0':{title:'同处一段逻辑',scenario:'两者共用开关。',
 question:'第一条需求是否保留？',requirementIds:['r1'],choice:'custom',note:'保留',answer:'保留',consequence:''}}};
assert.equal(drafts.read(run,legacy)['F:0'].choice,'custom');
run.report.questions[0].requirementIds=['r2'];
assert.deepEqual(drafts.read(run,legacy),{});
""")


if __name__ == "__main__":
    unittest.main()
