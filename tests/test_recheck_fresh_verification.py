"""Fresh readonly evidence through the real recheck, ledger and Review gates."""
from __future__ import annotations
import copy
import json
import shlex
import subprocess
import unittest
from unittest import mock

import recheck_evidence
import test_progressive_recovery_flow as progressive
from knowledge_usage_schema import schema_for_usage
from task_rules import schema_for_rules

server = progressive.server


class RecheckFreshVerificationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = progressive.ProgressiveRecoveryFlowTests(methodName='runTest')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.addCleanup(self.fixture.tearDown)
        self.repo = self.fixture.repo

    def seed(self):
        task_id = self.fixture.seed()
        task = server.TASKS[task_id]
        contract = task['ruleContract']
        checks = copy.deepcopy(contract['checks'])
        for check in checks:
            check.pop('input_dependencies', None)
        server.task_rules.update_from_discussion(task, {'rule_contract': {'rules': contract['rules'], 'checks': checks}}, 'legacy')
        server.task_rules.confirm(task, 'approved')
        task['plan']['ruleContractDigest'] = server.task_rules.current_digest(task)
        old = task['execution']['result']
        old['rule_contract_digest'] = server.task_rules.current_digest(task)
        old['verification'], _ = server.verification_results.merge_verification(
            [], old['verification'], context=server.execution_verification_context(self.repo, task_id))
        for name in ('a', 'b'):
            (self.repo / (name + '.cs')).write_text('return true;\n')
        task['execution']['taskChangedFileFingerprints'] = server.worktree_change_snapshot(self.repo)
        server.hold_incomplete_execution(task, old, server.worktree_change_snapshot(self.repo), [], False)
        task['execution'].update(recheckBlockers=True, forceBlockerRecheck=True)
        return task_id

    def response(self, task_id, *, changed=None, status='passed', receipts=True, command_override=None, updates=True):
        live = server.TASKS[task_id]
        recheck = live['execution']['blockerRecheck']
        checks = [dict(id=item['id'], status='resolved', finding='Current files and actual command results rechecked',
                       evidence=['This readonly turn inspected the implemented files.'], next_action='')
                  for item in recheck['blockers']]
        rows, runs = [], []
        for name in ('a', 'b'):
            code = f"from pathlib import Path; assert Path('{name}.cs').read_text() == 'return true;\\n'; print('{name}: actual check passed')"
            command = 'python3 -c ' + shlex.quote(code)
            run = subprocess.run(command, shell=True, cwd=self.repo, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            rows.append(dict(check_id=name, scope=name+' path', check=name+' behavior', status=status,
                             command=command_override or command, evidence=run.stdout.strip(), result=status, supersedes=[]))
            runs.append({'command': '/bin/zsh -lc ' + shlex.quote(command), 'exitCode': 0})
        if receipts:
            recheck['run'] = {'sessionSlot': 'blockerRecheck', 'runId': 'fresh-readonly-run',
                              'finishedAt': 'now', 'toolCompletions': 2, 'commandExecutions': runs}
        if changed:
            changed(live)
        return {'can_continue': True, 'summary': 'Fresh readonly checks completed', 'checks': checks,
                'rule_contract_digest': server.task_rules.current_digest(live), 'verification': rows if updates else None}, None

    def test_legacy_failed_checks_are_actually_rerun_then_reach_review_and_manual_gate(self):
        task_id = self.seed()
        before = copy.deepcopy(server.TASKS[task_id]['execution']['result']['verification'])
        with mock.patch.object(server, 'run_codex_structured', side_effect=lambda *_a, **_k: self.response(task_id)):
            self.assertTrue(server.recheck_execution_blockers(task_id, ''))
        current = server.get_task_copy(task_id)
        rows = current['execution']['result']['verification']
        self.assertTrue(all(row['status'] == 'passed' for row in rows))
        self.assertEqual({row['verification_context']['run_id'] for row in rows}, {'fresh-readonly-run'})
        self.assertEqual(current['execution']['blockerRecheck']['adoptedVerification']['closedChecks'],
                         [['a', 'a path'], ['b', 'b path']])
        history = current['execution']['result']['verification_history']
        self.assertTrue(all(any(entry['item'] == old for entry in history) for old in before))
        with mock.patch.object(server, 'run_review', return_value={'verdict':'pass','findings':[],
                'rule_contract_digest': server.task_rules.current_digest(current)}) as review:
            self.assertTrue(server.resume_rechecked_verification(task_id))
        review.assert_called_once()
        final = server.get_task_copy(task_id)
        self.assertEqual((final['stage'], final['execution']['status']), ('verify','complete'))
        self.assertFalse(final['verification']['approved'])
        self.assertFalse(final['git']['committed'])

    def test_copy_without_current_command_or_receipts_cannot_refresh_failed_rows(self):
        for kwargs in ({'receipts':False}, {'command_override':'python3 historical_check.py'}):
            with self.subTest(kwargs=kwargs):
                task_id = self.seed()
                before = copy.deepcopy(server.TASKS[task_id]['execution']['result'])
                with mock.patch.object(server, 'run_codex_structured', side_effect=lambda *_a, **_k: self.response(task_id, **kwargs)):
                    self.assertFalse(server.recheck_execution_blockers(task_id, ''))
                self.assertEqual(server.TASKS[task_id]['execution']['result'], before)
                report = server.TASKS[task_id]['execution']['blockerRecheck']
                self.assertEqual(len(report['verificationAdoptionDiagnostics']), 2)
                self.assertTrue(all(row['code'] == 'missing_current_receipt' for row in report['verificationAdoptionDiagnostics']))
                self.assertTrue(report['reportedResult']['verification'])

    def test_source_or_new_input_or_pause_during_recheck_preserves_latest_facts(self):
        for updates in (True, False):
            # Source changes now use a bounded recheck retry; their convergence
            # and repeated-change cases are covered by test_recheck_rejections.
            for change in ('input', 'pause', 'failure'):
                with self.subTest(updates=updates, change=change):
                    task_id = self.seed()
                    before = copy.deepcopy(server.TASKS[task_id]['execution']['result'])
                    def mutate(live):
                        if change == 'input':
                            live.setdefault('userInputHistory', []).append({'role':'user','note':'New requirement','answers':{}})
                        elif change == 'pause':
                            live['execution']['automaticRecovery']['status'] = 'paused'
                        else:
                            live['execution']['result']['verification'].append({'check':'new independent failure','status':'failed'})
                    with mock.patch.object(server, 'run_codex_structured', side_effect=lambda *_a, **_k: self.response(task_id, changed=mutate, updates=updates)):
                        with self.assertRaises(server.WorkflowError):
                            server.recheck_execution_blockers(task_id, '')
                    after = server.TASKS[task_id]
                    expected = copy.deepcopy(before)
                    if change == 'failure': expected['verification'].append({'check':'new independent failure','status':'failed'})
                    self.assertEqual(after['execution']['result'], expected)
                    if change == 'pause': self.assertEqual(after['execution']['automaticRecovery']['status'], 'paused')
                    self.assertFalse(after['verification']['approved'])

    def test_runtime_or_unknown_scope_cannot_be_recorded_as_implementation_pass(self):
        task_id = self.seed()
        def response(*_args, **_kwargs):
            result, _ = self.response(task_id)
            result['verification'][0]['scope'] = 'device runtime'
            return result, None
        with mock.patch.object(server, 'run_codex_structured', side_effect=response):
            self.assertFalse(server.recheck_execution_blockers(task_id, ''))
        task = server.TASKS[task_id]
        statuses = {row['check_id']: row['status'] for row in task['execution']['result']['verification']}
        self.assertEqual(statuses, {'a':'failed', 'b':'passed'})
        self.assertEqual(task['execution']['blockerRecheck']['verificationAdoptionDiagnostics'][0]['code'], 'outside_implementation_binding')

    def test_receipts_preserve_shell_semantics_and_failed_exit_cannot_claim_pass(self):
        self.assertEqual(recheck_evidence.command_text('/bin/zsh -lc ' + shlex.quote("echo '$HOME'")), "echo '$HOME'")
        self.assertNotEqual(recheck_evidence.command_text("echo '$HOME'"), recheck_evidence.command_text('echo $HOME'))
        task_id = self.seed()
        def response(*_args, **_kwargs):
            result, _ = self.response(task_id)
            server.TASKS[task_id]['execution']['blockerRecheck']['run']['commandExecutions'][0]['exitCode'] = 1
            return result, None
        with mock.patch.object(server, 'run_codex_structured', side_effect=response):
            self.assertFalse(server.recheck_execution_blockers(task_id, ''))
        task = server.TASKS[task_id]
        self.assertTrue(any(row['check_id'] == 'a' and row['status'] == 'failed'
                            for row in task['execution']['result']['verification']))
        self.assertEqual(task['execution']['blockerRecheck']['verificationAdoptionDiagnostics'][0]['code'], 'nonzero_exit')

    def test_optimistic_classification_cannot_erase_actual_failed_results(self):
        task_id = self.seed()
        with mock.patch.object(server, 'run_codex_structured', side_effect=lambda *_a, **_k: self.response(task_id, status='failed')):
            self.assertFalse(server.recheck_execution_blockers(task_id, ''))
        task = server.get_task_copy(task_id)
        self.assertTrue(all(row['status'] == 'failed' for row in task['execution']['result']['verification']))
        self.assertEqual(task['execution']['blockerRecheck']['adoptedVerification']['closedChecks'], [])
        self.assertTrue(server.blocking_verification_checks(task, task['execution']['result']))
        with mock.patch.object(server, 'run_review') as review:
            self.assertFalse(server.resume_rechecked_verification(task_id))
        review.assert_not_called()
        self.assertFalse(task['verification']['approved'])

    def test_optimistic_closure_stops_standard_and_quick_jobs_before_implementation(self):
        for worker in (server.execution_job, server.quick_execution_job):
            with self.subTest(worker=worker.__name__):
                task_id = self.seed()
                before = copy.deepcopy(server.TASKS[task_id]['execution']['result'])
                def optimistic_response(*_args, **_kwargs):
                    report, thread = self.response(task_id, updates=False)
                    for issue in report['checks']:
                        issue.update(title='已完成', plain_finding='全部问题已解决')
                    return report, thread
                with mock.patch.object(server, 'run_codex_structured',
                        side_effect=optimistic_response) as recheck, \
                        mock.patch.object(server, 'run_implementation') as implementation, \
                        mock.patch.object(server, 'run_app_server_structured') as quick, \
                        mock.patch.object(server, 'run_review') as review:
                    worker(task_id, '')
                recheck.assert_called_once()
                implementation.assert_not_called()
                quick.assert_not_called()
                review.assert_not_called()
                task = server.get_task_copy(task_id)
                report = task['execution']['blockerRecheck']
                self.assertTrue(report['reportedResult']['can_continue'])
                self.assertTrue(all(row['title'] == '已完成' for row in report['reportedResult']['checks']))
                self.assertFalse(report['result']['can_continue'])
                self.assertTrue(all(row['status'] == 'open' for row in report['result']['checks']))
                self.assertTrue(all(row['title'] == '检查还缺有效证据' for row in report['result']['checks']))
                self.assertTrue(all('没有采用' in row['plain_finding'] for row in report['result']['checks']))
                self.assertEqual(task['execution']['result'], before)
                self.assertFalse(task['verification']['approved'])

    def test_negative_recheck_is_reused_only_with_the_same_save_upgrade_evidence(self):
        task_id = self.seed()
        current_context = server.execution_recheck_context
        assessment = {}

        def context(task, status):
            basis = current_context(task, status)
            if assessment:
                basis['save_upgrade_assessment'] = copy.deepcopy(assessment)
            return basis

        with mock.patch.object(server, 'execution_recheck_context', side_effect=context), \
                mock.patch.object(server, 'run_codex_structured',
                                  side_effect=lambda *_a, **_k: self.response(task_id, updates=False)) as recheck:
            self.assertFalse(server.recheck_execution_blockers(task_id, ''))
            self.assertEqual(recheck.call_count, 1)
            self.assertFalse(server.recheck_execution_blockers(task_id, ''))
            self.assertEqual(recheck.call_count, 1)

            assessment.update(kind='manual_save_upgrade_verification', route='verification',
                              manual_cases=[{'index': 7, 'signature': 'upgrade-paths'}])
            self.assertFalse(server.recheck_execution_blockers(task_id, ''))
            self.assertEqual(recheck.call_count, 2)
            self.assertFalse(server.recheck_execution_blockers(task_id, ''))
            self.assertEqual(recheck.call_count, 2)

            assessment['manual_cases'][0]['signature'] = 'revised-upgrade-paths'
            self.assertFalse(server.recheck_execution_blockers(task_id, ''))
            self.assertEqual(recheck.call_count, 3)

    def test_old_optimistic_cache_is_not_reused_after_routing_revision(self):
        task_id = self.seed()
        with mock.patch.object(server, 'run_codex_structured',
                side_effect=lambda *_a, **_k: self.response(task_id, updates=False)):
            self.assertFalse(server.recheck_execution_blockers(task_id, ''))
        task = server.TASKS[task_id]
        execution = task['execution']
        previous = execution['blockerRecheck']
        previous['result']['can_continue'] = True
        for issue in previous['result']['checks']:
            issue['status'] = 'actionable'
        execution.update(status='running', phase='implementation', forceBlockerRecheck=False)
        serialize = server.blocker_recovery._json
        def legacy_payload(value):
            if isinstance(value, dict) and 'routing_revision' in value:
                value = {key: item for key, item in value.items() if key != 'routing_revision'}
            return serialize(value)
        with mock.patch.object(server.blocker_recovery, '_json', side_effect=legacy_payload):
            previous['requestFingerprint'] = server.blocker_recovery.recheck_fingerprint(task, previous['baseline'])
        self.assertNotEqual(previous['requestFingerprint'],
                            server.blocker_recovery.recheck_fingerprint(task, previous['baseline']))
        with mock.patch.object(server, 'run_codex_structured',
                side_effect=lambda *_a, **_k: self.response(task_id, updates=False)) as recheck:
            self.assertFalse(server.recheck_execution_blockers(task_id, ''))
        recheck.assert_called_once()
        current = server.TASKS[task_id]['execution']['blockerRecheck']
        self.assertFalse(current['result']['can_continue'])
        self.assertTrue(all(issue['status'] == 'open' for issue in current['result']['checks']))

    def test_recheck_cannot_migrate_other_legacy_failure_by_supersedes(self):
        task_id = self.seed()
        def response(*_args, **_kwargs):
            result, _ = self.response(task_id)
            result['verification'][0]['supersedes'] = ['legacy:unrelated-failure']
            return result, None
        with mock.patch.object(server, 'run_codex_structured', side_effect=response):
            self.assertFalse(server.recheck_execution_blockers(task_id, ''))
        task = server.TASKS[task_id]
        self.assertTrue(any(row['check_id'] == 'a' and row['status'] == 'failed'
                            for row in task['execution']['result']['verification']))
        self.assertEqual(task['execution']['blockerRecheck']['verificationAdoptionDiagnostics'][0]['code'], 'identity_migration_not_adopted')

    def test_change_after_guard_cannot_be_stamped_as_new_source_evidence(self):
        task_id = self.seed()
        merge = server.verification_results.merge_verification
        def change_then_merge(*args, **kwargs):
            (self.repo / 'a.cs').write_text('return false; // concurrent change after checks\n')
            return merge(*args, **kwargs)
        with mock.patch.object(server, 'run_codex_structured', side_effect=lambda *_a, **_k: self.response(task_id)), \
                mock.patch.object(server.verification_results, 'merge_verification', side_effect=change_then_merge):
            server.recheck_execution_blockers(task_id, '')
        task = server.get_task_copy(task_id)
        self.assertTrue(any(row['route'] == 'blocking' and row['freshness']['status'] == 'stale'
                            for row in task['execution']['checkResults']['items']))
        self.assertEqual(task['execution']['blockerRecheck']['adoptedVerification']['closedChecks'], [])
        with mock.patch.object(server, 'run_review') as review:
            self.assertFalse(server.resume_rechecked_verification(task_id))
        review.assert_not_called()
        self.assertFalse(task['verification']['approved'])

    def test_stored_old_schema_and_native_nullable_field_remain_compatible(self):
        schema = json.loads((server.SCHEMA_ROOT / 'blocker-recheck-v2.schema.json').read_text())
        old_schema = json.loads((server.SCHEMA_ROOT / 'blocker-recheck.schema.json').read_text())
        self.assertNotIn('verification', old_schema['properties'])
        old = {'can_continue':True,'summary':'old report','checks':[{'id':'old','status':'resolved',
               'finding':'old resolution','evidence':['original proof'],'next_action':''}]}
        server.blocker_recovery.validate_recheck_result(old, [{'id':'old'}])
        server.codex_output.parse_structured_output(json.dumps(old), old_schema)
        native = schema_for_rules(schema_for_usage(schema,False),enabled=False)
        self.assertIn('verification', native['required'])
        row_schema = native['properties']['verification']['anyOf'][0]['items']
        self.assertNotIn('spec', row_schema['properties'])
        server.codex_output.parse_structured_output(json.dumps({**old,'verification':None}), native)
