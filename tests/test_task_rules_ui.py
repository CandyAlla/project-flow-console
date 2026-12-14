"""Read-only task-rule rendering across the real flow-page dispatcher."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which('node')


@unittest.skipUnless(NODE, 'Node.js required')
class TaskRulesUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = (ROOT / 'app.js').read_text(encoding='utf-8')
        cls.functions = '\n'.join(re.search(
            rf'^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}', source, re.M | re.S
        ).group() for name in ('escapeHTML', 'textItems', 'renderProjectSkillSources', 'renderRequirementEvidence',
                               'renderTaskRuleContract', 'renderUnifiedCheckResults', 'renderCommitAuthorization',
                               'reviewedExternalScope', 'renderReviewedExternalCommit', 'worktreeAdoptionScope',
                               'renderWorktreeAdoption', 'renderDecisionImpact', 'renderTaskTokenUsage',
                               'taskProgressView', 'renderTaskProgress', 'progressElapsed', 'formatDateTime', 'render'))

    def evaluate(self, expression, task=None, stage='discuss', setup=''):
        script = r'''
const data=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
let task=data.task, currentProjectId='project', hubMode=false, hubView='', workspaceRefreshPending=false;
let deviceArtifactScope='', deviceArtifactUrls=new Set(), deviceArtifactCache=new Map();
const health={capabilities:{unifiedCheckResults:true}}, ui={module:'flow'}, requests=[];
const stageTitleEl={}, stageDescriptionEl={}, stageContentEl={innerHTML:'',querySelector:()=>null};
const stages=['input','discuss','plan','worktree','execute','verify','commit','bugfix','knowledge'].map(id=>({id,title:id,label:id,description:id}));
const knowledgeCenterModule={}, askModule={};
const currentStageId=()=>data.stage, activeFlowStageId=()=>task.stage, flowStages=()=>stages;
const isCompletedStageView=()=>false, isReadOnlyStageView=()=>false, hasSourceReadStep=()=>false, sourceReadyForDiscussion=()=>true;
const renderServiceControls=()=>{}, destroySectionNavigator=()=>{}, renderProjectRail=()=>{}, renderHubWorkspace=()=>{},renderShell=()=>{};
const renderKnowledgeCenter=()=>'<knowledge>',renderAsk=()=>'<ask>',renderCodexAppPanel=()=>'',renderAcceptanceModeControl=()=>'',renderAgentMemory=()=>'',renderKnowledgeUsage=()=>'';
const renderManagerBindingNotice=()=>'',callout=(value)=>value,attachHandlers=()=>{},lockCompletedStageView=()=>{},lockArchivedTaskControls=()=>{},setupSectionNavigator=()=>{},saveUi=()=>{};
const renderCollaborationEvidence=()=>'',taskDetailNotice=()=>'',taskDetailPending=()=>false,renderPendingTaskContent=()=>'',updateTaskDetailNotice=()=>{};
const lockPendingTaskActions=()=>{},scheduleTaskDetailRefresh=()=>{};
const renderInput=()=>'<stage-input>',renderDiscuss=()=>'<stage-discuss>',renderPlan=()=>'<stage-plan>',renderWorktree=()=>'<stage-worktree>',renderExecute=()=>'<stage-execute>',renderVerify=()=>'<stage-verify>',renderCommit=()=>'<stage-commit>',renderBugfix=()=>'<stage-bugfix>',renderKnowledge=()=>'<stage-knowledge>';
const document={querySelector:()=>null,getElementById:()=>null};
const post=()=>{throw new Error('Rendering cannot write');},api=()=>{throw new Error('Rendering cannot scan or load');};
''' + self.functions + '\n' + setup + '\nprocess.stdout.write(JSON.stringify(' + expression + '));'
        result = subprocess.run([NODE, '-e', script], input=json.dumps({'task': task or self.task(), 'stage': stage}),
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def task(self):
        contract = {
            'schema_version': 1, 'revision': 2, 'digest': 'current-digest', 'status': 'confirmed',
            'rules': [{'id': 'daily-exclusion', 'statement': 'Daily 与 PvP 不计入实验次数',
                       'applies_to': ['Daily', 'PvP'], 'excludes': ['主线'],
                       'expected_behavior': '实际道具库存照常扣除', 'source': '用户最新确认',
                       'supersedes': ['old-no-stock-charge']}],
            'checks': [
                {'check_id': 'experiment-count', 'rule_ids': ['daily-exclusion'], 'scope': '当前代码',
                 'phase': 'implementation', 'required': True, 'pass_criteria': '计数入口排除 Daily 与 PvP'},
                {'check_id': 'experiment-count', 'rule_ids': ['daily-exclusion'], 'scope': '设备运行',
                 'phase': 'acceptance', 'required': True, 'pass_criteria': '库存扣除，实验计数不增加'},
            ], 'history': [],
        }
        return {'id': 'task-rules', 'stage': 'discuss', 'ruleContract': contract,
                'execution': {'result': {'verification': []}}, 'verification': {'approved': False}}

    def checked_task(self):
        task = self.task()
        task['stage'] = 'execute'
        rows = []
        for index, (route, status) in enumerate((('blocking', 'failed'), ('verification', 'skipped'), ('notice', 'failed'))):
            rows.append({'record_id': str(index), 'check_id': 'experiment-count', 'check': '实验次数核对',
                         'scope': ['当前代码', '设备运行', '其他任务日志'][index], 'route': route, 'status': status,
                         'source': 'reported', 'reason': '原问题保留', 'evidence': [],
                         'binding': {'rule_ids': ['daily-exclusion'], 'phase': 'acceptance',
                                     'required': True, 'pass_criteria': '库存扣除，实验计数不增加'}})
        task['execution']['checkResults'] = {'schema_version': 1, 'task_id': task['id'], 'items': rows}
        return task

    def test_progress_panel_is_visible_before_stage_content_without_changing_gates(self):
        task = self.task()
        task['stage'] = 'execute'
        task['execution'].update(status='needs_attention', automaticRecovery={
            'enabled': True, 'status': 'waiting_for_change', 'stopReason': 'external_input',
            'reason': '需要设备日志',
        })
        result = self.evaluate('(()=>{render();return {html:stageContentEl.innerHTML,task};})()',
                               task=task, stage='execute')
        self.assertEqual(result['task'], task)
        self.assertIn('当前动作：等待外部输入', result['html'])
        self.assertIn('最近有效进展：尚无可核实的关闭记录', result['html'])
        self.assertLess(result['html'].index('id="taskProgressPanel"'), result['html'].index('<stage-execute>'))

    def test_acceptance_page_puts_mode_choice_above_the_cases(self):
        # The mode control lives outside the stage renderer, so assert the composition itself.
        source = (ROOT / 'app.js').read_text(encoding='utf-8')
        composition = source.split('return referenceLast', 1)[1].split(';', 1)[0]
        self.assertIn('${settings}${completedNotice}${stageView}', composition)
        self.assertLess(composition.index('${settings}'), composition.index('${stageView}'))
        self.assertLess(composition.index('${stageView}'), composition.index('${renderCodexAppPanel()}'))

    def test_central_dispatcher_shows_current_contract_in_each_requested_stage(self):
        for stage in ('discuss', 'plan', 'execute', 'verify', 'commit', 'bugfix'):
            with self.subTest(stage=stage):
                rendered = self.evaluate('(()=>{render();return stageContentEl.innerHTML;})()', stage=stage)
                self.assertIn(f'<stage-{stage}>', rendered)
                if stage == 'discuss':
                    # The discussion page renders its own rules at the bottom, after the controls.
                    self.assertNotIn('task-rule-contract', rendered)
                    continue
                self.assertEqual(rendered.count('class="section task-rule-contract"'), 1)
                self.assertIn('实际道具库存照常扣除', rendered)
                self.assertIn('v2 · 已确认', rendered)
                if stage == 'verify':
                    # Acceptance leads with the cases to test; rules follow as reference.
                    self.assertLess(rendered.index(f'<stage-{stage}>'), rendered.index('设置与参考资料'))
                    self.assertLess(rendered.index('设置与参考资料'), rendered.index('本任务规则'))
                else:
                    self.assertNotIn('设置与参考资料', rendered)
                    self.assertLess(rendered.index('本任务规则'), rendered.index(f'<stage-{stage}>'))
                panel = rendered.split('data-section-title="本任务规则">', 1)[1]
                self.assertFalse(panel.startswith('<details open>'))

    def test_other_modules_and_old_tasks_do_not_gain_a_new_requirement(self):
        for stage in ('input', 'worktree', 'knowledge'):
            self.assertEqual(self.evaluate('renderTaskRuleContract(data.stage)', stage=stage), '')
        for change in ('delete task.ruleContract;', 'task.ruleContract.schema_version=2;',
                       'task.ruleContract.rules=null;', 'task.ruleContract.checks={};'):
            with self.subTest(change=change):
                self.assertEqual(self.evaluate("renderTaskRuleContract('discuss')", setup=change), '')
        rendered = self.evaluate('(()=>{ui.module="ask";render();return stageContentEl.innerHTML;})()')
        self.assertNotIn('task-rule-contract', rendered)

    def test_draft_uses_existing_plan_or_direct_confirmation_without_new_control(self):
        task = self.task()
        task['ruleContract']['status'] = 'draft'
        task['plan'] = {'approved': True}
        html = self.evaluate("renderTaskRuleContract('plan')", task)
        self.assertIn('v2 · 待确认', html)
        self.assertIn('随 Plan 批准或直接执行确认', html)
        self.assertNotIn('v2 · 已确认', html)
        self.assertNotRegex(html, r'<(?:button|input|textarea|select)\b')

    def test_discussion_rules_are_collapsed_with_reader_guidance(self):
        html = self.evaluate("renderTaskRuleContract('discuss')")
        self.assertIn('这是后续检查依据，通常不用细看', html)
        self.assertIn('<details><summary><strong>本任务规则</strong>', html)
        self.assertNotIn('<details open', html)
        self.assertIn('Daily 与 PvP 不计入实验次数', html)

    def test_scope_arrays_and_same_check_id_different_scopes_are_preserved(self):
        html = self.evaluate("renderTaskRuleContract('discuss')")
        for value in ('Daily', 'PvP', '主线', '实际道具库存照常扣除', '用户最新确认', 'old-no-stock-charge',
                      '当前代码', '设备运行', '实施检查', '运行验收', '计数入口排除 Daily 与 PvP', '库存扣除，实验计数不增加'):
            self.assertIn(value, html)
        self.assertEqual(html.count('<td>experiment-count'), 2)
        self.assertEqual(html.count('<td>必测</td>'), 2)

    def test_plan_displays_approved_inputs_and_optional_baseline_policy(self):
        task = self.task()
        check = task['ruleContract']['checks'][0]
        check.update(required=False, baseline_policy='record_if_unchanged',
                     input_dependencies={'complete': True, 'paths': ['Tools/check.py', 'Assets/Rules']})
        html = self.evaluate("renderTaskRuleContract('plan')", task)
        self.assertIn('Tools/check.py、Assets/Rules', html)
        self.assertIn('须包含全部检查输入', html)
        self.assertIn('仅可选检查的完整本地输入与实施前基线一致', html)
        self.assertIn('必测失败仍阻塞', html)
        self.assertIn('证据按整个工作区核对', html)

    def test_history_keeps_each_versions_status_and_snapshot(self):
        task = self.task()
        old = copy.deepcopy(task['ruleContract'])
        old.pop('history')
        old.update(revision=1, status='draft', updated_at='2026-10-29T12:00:00+08:00')
        old['rules'][0]['expected_behavior'] = '旧草案尚未确认'
        task['ruleContract']['history'] = [old, {'revision': 0, 'status': 'draft', 'rule_count': 1, 'check_count': 2}]
        html = self.evaluate("renderTaskRuleContract('verify')", task)
        self.assertIn('规则历史（2）', html)
        self.assertIn('v1 · 待确认', html)
        self.assertNotIn('v1 · 已确认', html)
        self.assertIn('旧草案尚未确认', html)
        self.assertIn('历史摘要：1 条规则 · 2 项检查', html)

    def test_contract_and_history_text_are_escaped_and_never_turned_into_links(self):
        task = self.task()
        evil = '<img src=x onerror="bad()"> & </td><script>bad()</script>'
        contract = task['ruleContract']
        contract['revision'] = evil
        contract['rules'] = [{'id': evil, 'statement': evil, 'source': evil, 'expected_behavior': evil,
                              'applies_to': [evil], 'excludes': [evil], 'supersedes': [evil]}]
        contract['checks'] = [{'check_id': evil, 'rule_ids': [evil], 'scope': evil,
                               'phase': 'acceptance', 'required': False, 'pass_criteria': evil}]
        contract['history'] = [{'revision': evil, 'updated_at': evil, 'status': 'draft',
                                'rule_count': evil, 'check_count': evil}]
        html = self.evaluate("renderTaskRuleContract('discuss')", task)
        self.assertIn('&lt;img src=x onerror=&quot;bad()&quot;&gt;', html)
        self.assertIn('&lt;script&gt;bad()&lt;/script&gt;', html)
        self.assertNotIn('<script>', html)
        self.assertNotIn('<img ', html)
        self.assertNotIn('<a ', html)

    def test_rendering_does_not_mutate_contract_history_or_acceptance(self):
        result = self.evaluate("(()=>{const before=JSON.stringify(task);renderTaskRuleContract('discuss');renderTaskRuleContract('commit');return {unchanged:before===JSON.stringify(task),requests};})()")
        self.assertTrue(result['unchanged'])
        self.assertEqual(result['requests'], [])

    def test_check_binding_adds_context_without_promoting_any_status(self):
        result = self.evaluate('(()=>{const before=JSON.stringify(task);const html=renderUnifiedCheckResults();return {html,unchanged:before===JSON.stringify(task)};})()', self.checked_task())
        html = result['html']
        self.assertTrue(result['unchanged'])
        self.assertEqual(html.count('原始结果：failed'), 2)
        self.assertEqual(html.count('原始结果：skipped'), 1)
        self.assertNotIn('原始结果：passed', html)
        for text in ('仍需处理（1）', '待人工复验（1）', '提示，不阻塞本任务（1）',
                     '验证阶段：运行验收 · 必测', 'daily-exclusion · Daily 与 PvP 不计入实验次数',
                     '通过标准：库存扣除，实验计数不增加'):
            self.assertIn(text, html)

    def test_missing_binding_keeps_legacy_results_and_unknown_rules_are_not_inferred(self):
        task = self.checked_task()
        for row in task['execution']['checkResults']['items']:
            row['binding'] = {}
        html = self.evaluate('renderUnifiedCheckResults()', task)
        self.assertNotIn('check-rule-binding', html)
        self.assertIn('原始结果：failed', html)
        task['execution']['checkResults']['items'][0]['binding'] = {
            'rule_ids': ['unknown-rule'], 'phase': 'implementation', 'required': False, 'pass_criteria': '补充检查标准'}
        html = self.evaluate('renderUnifiedCheckResults()', task)
        self.assertIn('相关规则：unknown-rule', html)
        self.assertNotIn('unknown-rule · Daily', html)
        self.assertIn('验证阶段：实施检查 · 补充', html)

    def test_binding_labels_and_pass_criteria_are_escaped(self):
        task = self.checked_task()
        task['ruleContract']['rules'][0]['statement'] = '<script>alert(1)</script>'
        task['execution']['checkResults']['items'][0]['binding']['pass_criteria'] = '<img src=x onerror="bad()">'
        task['execution']['checkResults']['items'][1]['binding']['rule_ids'] = ['<svg onload="bad()">']
        html = self.evaluate('renderUnifiedCheckResults()', task)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', html)
        self.assertIn('&lt;img src=x onerror=&quot;bad()&quot;&gt;', html)
        self.assertIn('&lt;svg onload=&quot;bad()&quot;&gt;', html)
        self.assertNotIn('<script>', html)
        self.assertNotIn('<img ', html)
        self.assertNotIn('<svg ', html)

    def test_missing_rule_checks_display_alongside_original_failures_without_inventing_runs(self):
        task = self.checked_task()
        for index, route in enumerate(('blocking', 'verification')):
            task['execution']['checkResults']['items'].append({
                'record_id': 'required-' + str(index), 'check_id': 'required-' + str(index),
                'check': '缺少检查记录', 'scope': '规则约定范围', 'status': 'skipped',
                'source': 'required_contract', 'verification_index': None, 'route': route,
                'reason': '必需检查尚无结果', 'next_action': '按当前规则执行检查', 'evidence': [],
                'binding': {'rule_ids': ['daily-exclusion'], 'phase': 'implementation' if index == 0 else 'acceptance',
                            'required': True, 'pass_criteria': '确认实际行为'},
            })
        rendered = self.evaluate('(()=>{const before=JSON.stringify(task);const html=renderUnifiedCheckResults();return {html,unchanged:before===JSON.stringify(task)};})()', task)
        self.assertTrue(rendered['unchanged'])
        self.assertEqual(rendered['html'].count('规则要求：尚无执行结果'), 2)
        self.assertEqual(rendered['html'].count('原始结果：failed'), 2)
        self.assertEqual(rendered['html'].count('原始结果：skipped'), 1)
        self.assertIn('仍需处理（2）', rendered['html'])
        self.assertIn('待人工复验（2）', rendered['html'])
        self.assertIn('按当前规则执行检查', rendered['html'])
        self.assertNotIn('原始结果：passed', rendered['html'])

    def test_synthetic_rule_requirement_cannot_claim_a_pass_or_a_ledger_index(self):
        for change in ({'status': 'passed', 'route': 'passed'}, {'verification_index': 0}):
            task = self.checked_task()
            task['execution']['checkResults']['items'].append({
                'record_id': 'invalid-required', 'check_id': 'required-check', 'scope': 'current',
                'status': 'skipped', 'route': 'verification', 'source': 'required_contract',
                'verification_index': None, 'reason': 'Missing run', 'evidence': [], **change,
            })
            with self.subTest(change=change):
                self.assertEqual(self.evaluate('renderUnifiedCheckResults()', task), '')

    def test_skill_panel_uses_actual_repair_chain_and_only_reads_state(self):
        task = self.task()
        task['execution']['mode'] = 'acceptance_fix'
        task['currentSkillResolution'] = {
            'execution': [{'name': 'ordinary-only', 'status': 'resolved', 'path': '/main/SKILL.md'}],
            'acceptanceFix': [{'name': 'repair-only', 'status': 'rejected', 'path': '',
                               'reason': '不能使用其他项目的版本', 'scope': 'project'}],
        }
        for stage in ('execute', 'verify', 'commit', 'bugfix'):
            with self.subTest(stage=stage):
                result = self.evaluate('(()=>{const before=JSON.stringify(task);const html=renderProjectSkillSources(data.stage);return {html,unchanged:before===JSON.stringify(task)};})()',
                                       task, stage, 'health.capabilities.projectSkillResolution=true;')
                self.assertTrue(result['unchanged'])
                self.assertIn('repair-only', result['html'])
                self.assertIn('不能使用其他项目的版本', result['html'])
                self.assertNotIn('ordinary-only', result['html'])

    def test_skill_source_changes_are_escaped_and_do_not_claim_delivery(self):
        task = self.task()
        task['currentSkillResolution'] = {'discussion': [
            {'name': 'discuss', 'status': 'resolved', 'path': '/new/<script>/SKILL.md',
             'sha256': 'a' * 64, 'scope': 'project'}]}
        task['skillResolution'] = {'discussion': [
            {'name': 'discuss', 'path': '/old/<img>/SKILL.md', 'sha256': 'b' * 64}]}
        html = self.evaluate("renderProjectSkillSources('discuss')", task,
                             setup='health.capabilities.projectSkillResolution=true;')
        self.assertIn('上次准备的来源', html)
        self.assertIn('/new/&lt;script&gt;/SKILL.md', html)
        self.assertNotIn('<script>', html)
        self.assertNotIn('提供给 Agent', html)

    def test_trace_displays_stale_and_unmapped_evidence_without_marking_complete(self):
        task = self.task()
        task['execution']['checkResults'] = {'traceability': {
            'rules': [{'rule_id': 'R1', 'statement': '保留库存语义', 'expected_behavior': '扣库存',
                       'state': 'pending', 'checks': [{'check_id': 'check-count', 'scope': '静态',
                         'pass_criteria': '仅排除实验计数', 'rows': [{'status': 'passed',
                         'reason': '原结果保留', 'evidence': ['<script>actual evidence</script>'],
                         'freshness': {'status': 'stale'}}]}],
                       'manual_cases': [{'title': '设备确认', 'expected': '库存减少', 'status': 'unverified',
                                         'approval_recorded': True, 'evidence': ['旧包人工记录']}],
                       'gaps': ['必须核对当前包']}],
            'contract_errors': ['规则关联缺口'], 'unmapped_check_ids': ['orphan'],
            'unmapped_manual_case_indexes': [1]}}
        result = self.evaluate('(()=>{const before=JSON.stringify(task);const html=renderRequirementEvidence(data.stage);return {html,unchanged:before===JSON.stringify(task)};})()',
                               task, 'verify', 'health.capabilities.requirementEvidenceTrace=true;')
        self.assertTrue(result['unchanged'])
        for text in ('待补验证', '依据已变化', '原确认依据待核对', '旧包人工记录', '必须核对当前包',
                     '规则关联缺口', '1 项检查尚未关联', '1 项人工用例尚未关联', '&lt;script&gt;actual evidence&lt;/script&gt;'):
            self.assertIn(text, result['html'])
        self.assertNotIn('<script>', result['html'])
        self.assertNotIn('当前版本已确认', result['html'])

    def test_new_panels_remain_optional_for_legacy_backend_and_tasks(self):
        self.assertEqual(self.evaluate("renderProjectSkillSources('verify')"), '')
        self.assertEqual(self.evaluate("renderRequirementEvidence('verify')"), '')
        self.assertEqual(self.evaluate("renderRequirementEvidence('verify')", setup='health.capabilities.requirementEvidenceTrace=true;'), '')


if __name__ == '__main__':
    unittest.main()
