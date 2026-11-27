"""Replay mixed real report shapes without losing the valid rows or failures."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import unittest
from unittest import mock

import recheck_evidence
import task_rules
import test_recheck_fresh_verification as flow

server = flow.server
FIXTURE = Path(__file__).with_name('fixtures') / 'recheck_r1_partial_reports.json'


def approved_task(bindings):
    task = {'id':'partition-fixture', 'plan':{'approved':True}}
    task_rules.update_from_discussion(task, {'rule_contract':{
        'rules':[{'id':'scope','statement':'Required obligations stay blocked until checked',
                  'applies_to':['fixture'],'excludes':[], 'expected_behavior':'Keep every original failure',
                  'source':'Approved regression fixture'}],
        'checks':[{**row,'rule_ids':['scope'],'required':True,'pass_criteria':'Original approved criteria'}
                  for row in bindings]}}, 'fixture')
    task_rules.confirm(task,'approved')
    task['plan']['ruleContractDigest'] = task_rules.current_digest(task)
    return task


class RecheckEvidencePartitionTests(unittest.TestCase):
    def test_actual_r1_report_shapes_keep_supplemental_failure_and_every_skipped_obligation(self):
        for fixture in json.loads(FIXTURE.read_text()):
            with self.subTest(report=fixture['source_report']):
                task = approved_task(fixture['bindings'])
                report = {'verification':fixture['verification']}
                before = copy.deepcopy((task,report,fixture['run']))
                result = recheck_evidence.partition_updates(task,report,fixture['run'])
                self.assertEqual(result['verified'], fixture['verification'])
                self.assertEqual(result['unverified_failures'], [])
                self.assertEqual(result['verified'][0]['status'],'failed')
                self.assertTrue(all(row['status']=='skipped' for row in result['verified'][1:]))
                self.assertFalse(any(row['disposition']=='rejected' for row in result['diagnostics']))
                self.assertEqual((task,report,fixture['run']), before)

    def test_failed_pair_dominates_pass_and_missing_receipts_preserve_negative_observations(self):
        fixture = json.loads(FIXTURE.read_text())[0]
        task = approved_task(fixture['bindings'])
        failed = copy.deepcopy(fixture['verification'][0])
        passed = {**copy.deepcopy(failed), 'status':'passed'}
        unverified = {**copy.deepcopy(failed), 'check_id':'NEW-FAILURE', 'command':'python3 not_run.py', 'supersedes':['legacy:other']}
        report = {'verification':[passed,failed,unverified]}
        result = recheck_evidence.partition_updates(task,report,fixture['run'])
        self.assertEqual(result['verified'],[failed])
        self.assertEqual(len(result['unverified_failures']),1)
        self.assertEqual(result['unverified_failures'][0]['status'],'failed')
        self.assertEqual(result['unverified_failures'][0]['supersedes'],[])
        self.assertEqual(result['diagnostics'][0]['code'],'conflicting_failure')
        self.assertEqual(result['diagnostics'][2]['code'],'failure_requires_verification')
        self.assertEqual(report['verification'][2]['supersedes'],['legacy:other'])

    def test_acceptance_and_unknown_positive_rows_are_rejected_individually(self):
        fixture=json.loads(FIXTURE.read_text())[0]
        bindings=copy.deepcopy(fixture['bindings'])
        bindings[0]['phase']='acceptance'
        task=approved_task(bindings)
        acceptance={**copy.deepcopy(fixture['verification'][1]),'status':'passed'}
        unknown={**copy.deepcopy(fixture['verification'][0]),'status':'passed'}
        good=copy.deepcopy(fixture['verification'][2])
        result=recheck_evidence.partition_updates(task,{'verification':[acceptance,unknown,good]},fixture['run'])
        self.assertEqual(result['verified'],[good])
        self.assertEqual([row['code'] for row in result['diagnostics'][:2]],['outside_implementation_binding']*2)


class RecheckEvidencePartitionFlowTests(unittest.TestCase):
    def setUp(self):
        self.fixture=flow.RecheckFreshVerificationTests(methodName='runTest')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_mixed_rows_finish_classification_continue_implementation_and_keep_failed_gate(self):
        fixture=self.fixture
        task_id=fixture.seed()
        def response(*_args,**_kwargs):
            payload,_=fixture.response(task_id)
            failure={**copy.deepcopy(payload['verification'][0]),'check_id':'supplemental','scope':'extra static check',
                     'status':'failed','evidence':'Actual current output still violates extra invariant'}
            no_receipt={**copy.deepcopy(failure),'check_id':'unverified-negative','command':'not executed',
                        'evidence':'New observation needs checking'}
            runtime={**copy.deepcopy(payload['verification'][1]),'check_id':'runtime','scope':'device acceptance'}
            payload['verification']=[failure,payload['verification'][0],runtime,payload['verification'][1],no_receipt]
            return payload,None
        with mock.patch.object(server,'run_codex_structured',side_effect=response):
            self.assertTrue(server.recheck_execution_blockers(task_id,''))
        task=server.get_task_copy(task_id)
        record=task['execution']['blockerRecheck']
        self.assertEqual(record['status'],'complete')
        self.assertTrue(record['result']['can_continue'])
        self.assertEqual(task['execution']['phase'],'implementation')
        self.assertEqual(task['execution'].get('error'),'')
        self.assertEqual(len(record['reportedResult']['verification']),5)
        rows={row['check_id']:row for row in task['execution']['result']['verification']}
        self.assertEqual(rows['a']['status'],'passed')
        self.assertEqual(rows['b']['status'],'passed')
        self.assertEqual(rows['supplemental']['status'],'failed')
        self.assertTrue(rows['supplemental'].get('verification_context'))
        self.assertEqual(rows['unverified-negative']['status'],'failed')
        self.assertNotIn('verification_context',rows['unverified-negative'])
        self.assertNotIn('runtime',rows)
        self.assertTrue(any(row['code']=='outside_implementation_binding' for row in record['verificationAdoptionDiagnostics']))
        self.assertTrue(any(row['code']=='failure_requires_verification' for row in record['verificationAdoptionDiagnostics']))
        self.assertTrue(server.blocking_verification_checks(task,task['execution']['result']))
        with mock.patch.object(server,'run_review') as review:
            self.assertFalse(server.resume_rechecked_verification(task_id))
        review.assert_not_called()
        self.assertFalse(task['verification']['approved'])
        self.assertFalse(task['git']['committed'])

    def test_duplicate_pair_never_allows_pass_to_replace_failed_for_either_order(self):
        fixture=self.fixture
        for failure_first in (True,False):
            with self.subTest(failure_first=failure_first):
                task_id=fixture.seed()
                def response(*_args,**_kwargs):
                    payload,_=fixture.response(task_id)
                    passed=payload['verification'][0]
                    failed={**copy.deepcopy(passed),'status':'failed','evidence':'Still has a current defect'}
                    payload['verification']=[failed,passed] if failure_first else [passed,failed]
                    payload['verification'].append({**copy.deepcopy(failed),'command':'not executed','evidence':'Separate unverified failure'})
                    return payload,None
                with mock.patch.object(server,'run_codex_structured',side_effect=response):
                    self.assertFalse(server.recheck_execution_blockers(task_id,''))
                task=server.get_task_copy(task_id)
                a_rows=[row for row in task['execution']['result']['verification'] if row['check_id']=='a']
                self.assertGreaterEqual(len(a_rows),2)
                self.assertTrue(all(row['status']=='failed' for row in a_rows))
                self.assertTrue(any(row.get('verification_context') for row in a_rows))
                self.assertTrue(any(not row.get('verification_context') for row in a_rows))
                self.assertFalse(task['verification']['approved'])

    def test_only_unverified_failure_without_run_is_preserved_and_does_not_raise(self):
        fixture=self.fixture
        task_id=fixture.seed()
        def response(*_args,**_kwargs):
            payload,_=fixture.response(task_id,receipts=False)
            payload['verification']=[{**payload['verification'][0],'check_id':'unknown-negative',
                                      'status':'failed','command':'unobserved','evidence':''}]
            return payload,None
        with mock.patch.object(server,'run_codex_structured',side_effect=response):
            self.assertFalse(server.recheck_execution_blockers(task_id,''))
        task=server.get_task_copy(task_id)
        row=next(row for row in task['execution']['result']['verification'] if row['check_id']=='unknown-negative')
        self.assertEqual(row['status'],'failed')
        self.assertNotIn('verification_context',row)
        self.assertTrue(server.blocking_verification_checks(task,task['execution']['result']))
        self.assertEqual(task['execution']['blockerRecheck']['status'],'complete')
