from __future__ import annotations

import copy
import unittest

import baseline_ending_checks as ending
import baseline_log_checks as logs
import blocker_recovery
import check_results
import scoped_manual_cases as scoped
import task_rules


class ScopedManualCasesTests(unittest.TestCase):
    def setUp(self):
        self.task={'id':'isolated-prefill','execution':{}}
        self.context={'worktree':'/private/tmp/isolated-prefill','head':'head-current',
                      'code_digest':'code-current','plan_digest':'approved-plan','attachment_digest':''}
        self.row={'check_id':'level_ending_review_static','check':'结算既有检查','status':'failed',
                  'scope':'结算规则、Prefab引用及后续断言','command':'python3 -B '+ending.SCANNER,
                  'result':'original six idle failure preserved'}
        self.issue={'id':self.row['check_id'],'status':'pending_verification',
                    'finding':'结算静态检查仍是真实 failed，但与本任务预填范围无关。',
                    'evidence':['Original full scanner exit 1'],
                    'next_action':'保留真实失败，由资源所属任务修复并完整重跑。'}
        self.generated=blocker_recovery.pending_manual_cases([self.issue],[])[0]
        self.business=[{'title':f'真实业务用例 {i}','required':True,'priority':'P0',
                        'steps':['在本任务构建复测预填和存档'],'expected':'原业务规则正确'} for i in range(40)]
        legacy_id=blocker_recovery.normalize_blockers(['自动检查未通过：'+self.row['check']])[0]['id']
        self.legacy={**self.issue,'id':legacy_id,'finding':'结算检查仍待完整复测。'}
        self.legacy_case=blocker_recovery.pending_manual_cases([self.legacy],[])[0]
        self.result={'verification':[self.row,{**self.row,'scope':'结算规则、Prefab引用、Spine idle 和快照断言'}],
                     'verification_history':[{'item':copy.deepcopy(self.row)}],
                     'issues':[self.issue], 'manual_cases':[*self.business,self.generated,self.legacy_case]}
        self.task['execution']['result']=self.result
        self.task['execution']['blockerRecheckHistory']=[{'status':'complete','result':{'checks':[self.legacy]}}]

    def projection(self, observed=True):
        assessment={'kind':ending.KIND,'task_id':self.task['id'],'basis':dict(self.context),
                    'runner_sha256':ending._runner_digest(),
                    'checks':[{'check_id':row['check_id'],'scope':row['scope'],'signature':logs._signature(row)}
                              for row in self.result['verification']], 'evidence':['server fixed-runner proof']}
        return check_results.build(self.task,self.result,self.context,assessments=[assessment] if observed else [])

    def normalize(self, projection=None, **kwargs):
        return scoped.normalize(self.task,self.result,self.context,
                                self.projection() if projection is None else projection,**kwargs)

    def rules(self, identity='runtime.current', scope='current runtime', phase='acceptance', criterion='Current approved behavior'):
        rule = {'id': 'runtime.rule', 'statement': criterion, 'applies_to': ['Current runtime'],
                'excludes': [], 'expected_behavior': criterion, 'source': 'User confirmed: ' + criterion}
        check = {'check_id': identity, 'scope': scope, 'rule_ids': [rule['id']],
                 'phase': phase, 'required': True, 'pass_criteria': criterion}
        task_rules.update_from_discussion(self.task, {'rule_contract': {'rules': [rule], 'checks': [check]}}, '2026-10-30T00:00:00Z')
        task_rules.confirm(self.task, '2026-10-30T00:00:01Z')
        self.task['plan'] = {'approved': True, 'ruleContractDigest': task_rules.current_digest(self.task)}
        self.result['rule_contract_digest'] = task_rules.current_digest(self.task)
        return check

    def test_unrelated_required_synthetic_rows_preserve_observed_scope_routing(self):
        for phase in ('implementation', 'acceptance'):
            with self.subTest(phase=phase):
                self.rules(phase=phase)
                projection = self.projection()
                self.assertEqual(len(projection['items']), len(self.result['verification']) + 1)
                output = self.normalize(projection)
                self.assertEqual([case['required'] for case in output['manual_cases']], [True] * 40 + [False, False])
                self.assertEqual(output['manual_cases'][:40], self.business)
                self.assertEqual([row['status'] for row in self.result['verification']], ['failed', 'failed'])

    def test_same_id_missing_rule_check_preserves_generated_and_legacy_requirements(self):
        for phase in ('implementation', 'acceptance'):
            with self.subTest(phase=phase):
                self.rules(identity=self.row['check_id'], phase=phase)
                projection = self.projection()
                self.assertEqual(projection['items'][-1]['source'], 'required_contract')
                self.assertEqual(self.normalize(projection)['manual_cases'], self.result['manual_cases'])
                self.assertEqual(self.normalize(projection)['observations'], [])

    def test_required_synthetic_rows_must_be_complete_exact_and_current(self):
        self.rules()
        view = self.projection()
        mutations = []
        for field, value in (('status', 'passed'), ('source', 'observed'), ('route', 'notice'),
                             ('verification_index', 0), ('check_id', 'unrelated'), ('binding', None)):
            changed = copy.deepcopy(view); changed['items'][-1][field] = value; mutations.append(changed)
        changed = copy.deepcopy(view); changed['items'].pop(); mutations.append(changed)
        changed = copy.deepcopy(view); changed['items'].append(copy.deepcopy(changed['items'][-1])); mutations.append(changed)
        changed = copy.deepcopy(view); changed['items'].pop(0); mutations.append(changed)
        changed = copy.deepcopy(view); changed['items'][1] = copy.deepcopy(changed['items'][0]); mutations.append(changed)
        for changed in mutations:
            with self.subTest(changed=changed):
                self.assertEqual(self.normalize(changed)['observations'], [])
        self.rules(criterion='Newer required behavior')
        self.assertEqual(self.normalize(view)['observations'], [])

    def revised_cases(self):
        previous = self.rules(criterion='Old approved inventory rule')
        old_case = scoped._rule_case(previous)
        current = self.rules(criterion='Corrected inventory rule')
        new_case = scoped._rule_case(current)
        self.result['manual_cases'] += [old_case, new_case]
        self.result['verification'].append({'check_id': current['check_id'], 'scope': current['scope'],
                                            'check': 'Current runtime check', 'status': 'skipped',
                                            'command': '', 'result': 'Pending device acceptance',
                                            'verification_context': {'rule_contract_digest': task_rules.current_digest(self.task)}})
        return old_case, new_case

    def test_exact_confirmed_historical_rule_case_is_optional_only_with_current_required_replacement(self):
        old_case, new_case = self.revised_cases()
        original = copy.deepcopy((self.task, self.result))
        output = self.normalize()
        self.assertFalse(output['manual_cases'][-2]['required'])
        self.assertTrue(output['manual_cases'][-1]['required'])
        self.assertEqual(output['manual_cases'][-2], {**old_case, 'required': False})
        self.assertEqual(output['manual_cases'][-1], new_case)
        self.assertEqual(output['manual_cases'][:40], self.business)
        self.assertEqual(output['observations'][-1]['kind'], scoped.RULE_KIND)
        self.assertEqual((self.task, self.result), original)

    def test_rule_replacement_never_waives_real_failure_missing_check_or_edited_case(self):
        old_case, _ = self.revised_cases()
        before = copy.deepcopy((self.task, self.result))
        changes = [lambda: self.result['verification'][-1].update(status='failed'),
                   lambda: self.result['verification'].pop(),
                   lambda: self.result['manual_cases'].pop(),
                   lambda: self.result['manual_cases'][-2].update(expected='Explicit user requirement'),
                   lambda: self.result['manual_cases'][-2].update(custom='User-owned field'),
                   lambda: self.task['plan'].update(ruleContractDigest='old'),
                   lambda: self.task['ruleContract'].update(status='draft'),
                   lambda: self.result.update(rule_contract_digest='old'),
                   lambda: self.result['issues'].append({'id': 'runtime.current', 'status': 'actionable',
                                                         'finding': 'Runtime still uses the wrong rule'}),
                   lambda: self.task['ruleContract']['history'][0].update(status='draft')]
        for change in changes:
            self.task, self.result = copy.deepcopy(before)
            with self.subTest(change=change):
                change()
                output = self.normalize()
                self.assertFalse(any(item['kind'] == scoped.RULE_KIND for item in output['observations']))
                self.assertTrue(all(case['required'] for case in output['manual_cases'] if case.get('case_id') == old_case['case_id']))

    def test_cached_rule_case_exemption_is_reversed_when_new_failure_arrives(self):
        old_case, _ = self.revised_cases()
        first = self.normalize()
        self.result['manual_cases'] = first['manual_cases']
        self.result['verification'][-1]['status'] = 'failed'
        restored = self.normalize(previous_observations=first['observations'])
        self.assertEqual(restored['manual_cases'][-2], old_case)
        self.assertFalse(any(item['kind'] == scoped.RULE_KIND for item in restored['observations']))

    def test_only_generated_direct_and_exact_legacy_alias_cases_become_optional(self):
        projection=self.projection()
        before=copy.deepcopy((self.task,self.result,self.context,projection))
        output=self.normalize(projection)
        self.assertEqual(len(output['manual_cases']),42)
        self.assertEqual(output['manual_cases'][:40],self.business)
        self.assertEqual([case['required'] for case in output['manual_cases']], [True]*40+[False,False])
        self.assertTrue(all(case['expected'].startswith('范围提示：') for case in output['manual_cases'][40:]))
        self.assertEqual([item['original'] for item in output['observations']],[self.generated,self.legacy_case])
        self.assertEqual([item['case_index'] for item in output['observations']],[40,41])
        self.assertTrue(all(len(item['checks'])==2 for item in output['observations']))
        self.assertEqual((self.task,self.result,self.context,projection),before)
        self.assertEqual([row['status'] for row in self.result['verification']],['failed','failed'])
        output['observations'][0]['origin']['issue']['evidence'].append('mutated copy')
        self.assertEqual((self.task,self.result,self.context,projection),before)

    def test_resolved_current_issue_does_not_erase_historical_pending_provenance(self):
        pending=copy.deepcopy(self.issue)
        self.issue['status']='resolved'
        self.task['execution']['recoveryHistory']=[{'result':{'issues':[pending]}}]
        output=self.normalize()
        self.assertEqual(len(output['observations']),2)
        self.assertIn('recoveryHistory',output['observations'][0]['origin']['path'])

    def test_known_current_recheck_is_valid_origin_without_current_result_issue(self):
        self.result['issues']=[]
        self.task['execution']['blockerRecheck']={'status':'complete','result':{'checks':[self.issue]}}
        self.assertEqual(len(self.normalize()['observations']),2)

    def test_case_edit_extra_field_type_or_no_origin_never_becomes_optional(self):
        for change in ({'title':'用户改写过的标题'},{'steps':['用户明确要求复测设备']}, {'required':1},
                       {'expected':'实际库存仍照常扣除'},{'priority':'P1'},{'custom':'user field'},
                       {'issue_id':'unknown-id'}):
            with self.subTest(change=change):
                case={**self.generated,**change};self.result['manual_cases']=[case]
                output=self.normalize()
                self.assertEqual(output['manual_cases'],[case]);self.assertEqual(output['observations'],[])
        self.result['manual_cases']=[copy.deepcopy(self.generated)]
        self.result['issues']=[]
        self.assertEqual(self.normalize()['manual_cases'],self.result['manual_cases'])
        self.assertEqual(self.normalize()['observations'],[])

    def test_same_id_any_blocking_verification_pass_or_unknown_row_still_requires_case(self):
        for change in ({'scope':'Android runtime'}, {'status':'skipped'}, {'status':'passed'}, {'status':'unknown'}):
            with self.subTest(change=change):
                extra={**self.row,**change}
                self.result['verification'].append(extra)
                output=self.normalize()
                self.assertEqual(output['manual_cases'],self.result['manual_cases'])
                self.assertEqual(output['observations'],[])
                self.result['verification'].pop()

    def test_same_display_name_different_check_id_business_failure_blocks_legacy_and_direct(self):
        self.result['verification'].append({**self.row,'check_id':'business.runtime','scope':'runtime'})
        self.assertEqual(self.normalize()['observations'],[])
        self.assertEqual(self.normalize()['manual_cases'],self.result['manual_cases'])

    def test_unrelated_business_failure_and_original_required_cases_remain(self):
        business={**self.row,'check_id':'save-upgrade','check':'真实存档升级','scope':'device save migration'}
        self.result['verification'].append(business)
        output=self.normalize()
        self.assertEqual(len(output['observations']),2)
        self.assertEqual(output['manual_cases'][:40],self.business)
        self.assertEqual(self.result['verification'][-1],business)
        self.assertEqual(self.projection()['items'][-1]['route'],'blocking')

    def test_stale_foreign_partial_or_changed_projection_is_not_authority(self):
        view=self.projection()
        mutations=[]
        for key in self.context:
            changed=copy.deepcopy(view);changed['basis'][key]='changed';mutations.append(changed)
        changed=copy.deepcopy(view);changed['task_id']='other-task';mutations.append(changed)
        changed=copy.deepcopy(view);changed['schema_version']=99;mutations.append(changed)
        changed=copy.deepcopy(view);changed['items'].pop();mutations.append(changed)
        for field,value in (('record_id','stale'),('scope','runtime'),('check_id','other'),('check','other'),
                            ('task_id','other'),('verification_index',True),('status','passed'),
                            ('context',{'task_id':self.task['id'],'current':{}}),('source','reported'),('route','verification')):
            changed=copy.deepcopy(view);changed['items'][0][field]=value;mutations.append(changed)
        for changed in [None,{},*mutations]:
            with self.subTest(changed=changed):
                output=scoped.normalize(self.task,self.result,self.context,changed)
                self.assertEqual(output['manual_cases'],self.result['manual_cases'])
                self.assertEqual(output['observations'],[])
        self.row['result']='New original failure'
        self.assertEqual(self.normalize(view)['observations'],[])

    def test_projection_cannot_omit_new_same_id_business_failure(self):
        view=self.projection()
        self.result['verification'].append({**self.row,'scope':'iOS compilation'})
        self.assertEqual(self.normalize(view)['manual_cases'],self.result['manual_cases'])
        self.assertEqual(self.normalize(view)['observations'],[])

    def test_model_claim_and_unrecognized_legacy_title_do_not_grant_exemption(self):
        self.result['manual_cases'].append({**self.legacy_case,'issue_id':'legacy-unrelated'})
        self.result['issues'].append({**self.legacy,'id':'legacy-unrelated'})
        output=self.normalize()
        self.assertTrue(output['manual_cases'][-1]['required'])
        self.row.update(route='notice',source='observed')
        output=self.normalize(self.projection(observed=False))
        self.assertEqual(output['observations'],[])
        self.assertEqual(output['manual_cases'],self.result['manual_cases'])

    def test_persisted_optional_is_reversible_on_new_failure_stale_basis_and_reorder(self):
        first=self.normalize()
        self.result['manual_cases']=first['manual_cases']
        self.task['execution']['scopedManualCaseObservations']=first['observations']
        second=self.normalize()
        self.assertEqual(second,first)
        self.result['manual_cases']=[first['manual_cases'][41],*first['manual_cases'][:41]]
        self.result['verification'].append({**self.row,'scope':'true runtime failure'})
        restored=self.normalize()
        self.assertEqual(restored['observations'],[])
        self.assertTrue(all(case['required'] for case in restored['manual_cases']))
        self.assertEqual(restored['manual_cases'][0],self.legacy_case)
        # A stale basis also revokes persisted exemptions, without new failures.
        self.result['verification'].pop()
        old_view=self.projection();self.context['code_digest']='new source'
        restored=self.normalize(old_view)
        self.assertTrue(all(case['required'] for case in restored['manual_cases']))

    def test_user_edit_of_derived_case_is_preserved_and_tampered_audit_is_rejected(self):
        first=self.normalize();self.result['manual_cases']=first['manual_cases']
        self.result['manual_cases'][40]['steps']=['用户指定新操作']
        output=self.normalize(previous_observations=first['observations'])
        self.assertEqual(output['manual_cases'][40],self.result['manual_cases'][40])
        self.assertEqual(len(output['observations']),1)
        first['observations'][1]['original']['title']='untrusted tamper'
        output=self.normalize({},previous_observations=first['observations'])
        self.assertEqual(output['manual_cases'],self.result['manual_cases'])

    def test_prior_provenance_survives_history_pruning_without_closing_issue(self):
        first=self.normalize();self.result['manual_cases']=first['manual_cases']
        self.result['issues']=[];self.task['execution']['blockerRecheckHistory']=[]
        output=self.normalize(previous_observations=first['observations'])
        self.assertEqual(output['manual_cases'],first['manual_cases'])
        self.assertEqual(len(output['observations']),2)
        self.assertTrue(all(item['origin']['issue']['status']=='pending_verification' for item in output['observations']))

    def test_exact_server_read_historical_pending_restores_legacy_provenance(self):
        self.task['execution']['blockerRecheckHistory']=[]
        self.result['issues'].append({**self.legacy,'status':'resolved','finding':'当前只保留范围外缺陷'})
        before=copy.deepcopy((self.task,self.result))
        historical=[{'path':'execution-151654585682.json','result':{'issues':[self.legacy]}}]
        output=self.normalize(historical_results=historical)
        self.assertEqual([item['issue_id'] for item in output['observations']],
                         [self.issue['id'],self.legacy['id']])
        self.assertEqual(output['observations'][1]['origin']['path'],
                         'historical_results[0](execution-151654585682.json).issues[0]')
        self.assertEqual(output['observations'][1]['origin']['issue'],self.legacy)
        self.assertEqual((self.task,self.result),before)
        self.assertEqual(historical[0]['result']['issues'],[self.legacy])

    def test_historical_same_title_different_next_action_is_not_the_case_origin(self):
        self.task['execution']['blockerRecheckHistory']=[]
        historical=[{'path':'execution-150433629134.json',
                     'result':{'issues':[{**self.legacy,'next_action':'另一条旧复测步骤，不能证明当前用例'}]}}]
        output=self.normalize(historical_results=historical)
        self.assertEqual(len(output['observations']),1)
        self.assertEqual(output['manual_cases'][41],self.legacy_case)
        for path in ('../execution-151654585682.json','/tmp/execution-151654585682.json',
                     'execution-../other.json','task.json','execution-151654585682.json/other'):
            with self.subTest(path=path):
                output=self.normalize(historical_results=[{'path':path,'result':{'issues':[self.legacy]}}])
                self.assertEqual(output['manual_cases'][41],self.legacy_case)


if __name__=='__main__':
    unittest.main()
