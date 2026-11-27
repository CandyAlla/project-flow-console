"""Rejected candidate evidence stays visible; retries never cross an input/approval boundary."""
from __future__ import annotations

import copy
import json
import unittest
import uuid
from unittest import mock

import recheck_rejections
import test_recheck_fresh_verification as fixtures

server = fixtures.server


class RecheckRejectionTests(unittest.TestCase):
    setUp = fixtures.RecheckFreshVerificationTests.setUp
    seed = fixtures.RecheckFreshVerificationTests.seed
    response = fixtures.RecheckFreshVerificationTests.response

    def patches(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(recheck_rejections, 'STABLE_SAMPLE_DELAY', 0).start()
        mock.patch.object(server, 'prepare_adopted_issue_reconciliation', return_value=False, create=True).start()

    def test_source_drift_retries_then_retains_negative_candidate_and_business_budget(self):
        self.patches()
        task_id = self.seed()
        task = server.TASKS[task_id]
        before = copy.deepcopy(task['execution']['automaticRecovery'])
        calls = []

        def response(*_args, **_kwargs):
            calls.append(copy.deepcopy(server.TASKS[task_id]['execution']['blockerRecheck']['blockers']))
            result, _ = self.response(task_id, status='failed')
            server.TASKS[task_id]['execution']['blockerRecheck']['run']['runId'] = str(uuid.uuid4())
            if len(calls) == 1:
                (self.repo / 'README-drift.txt').write_text('candidate changed\n')
            return result, None

        with mock.patch.object(server, 'run_codex_structured', side_effect=response):
            self.assertFalse(server.recheck_execution_blockers(task_id, ''))
        task = server.get_task_copy(task_id)
        self.assertEqual(len(calls), 2)
        self.assertTrue(any(row['id'].startswith('rejected-check-') for row in calls[1]))
        execution = task['execution']
        self.assertEqual(execution['automaticRecovery'], before)
        self.assertEqual(execution['recheckStabilityRetries']['attempts'], 1)
        self.assertEqual(execution['recheckDiagnostics']['status'], 'superseded')
        rejected = execution['blockerRecheckHistory'][-1]
        self.assertEqual(rejected['rejection']['kind'], 'source_changed')
        self.assertTrue(all(row['status'] == 'failed' for row in rejected['rejectedResult']['verification']))
        self.assertTrue(all(row['status'] == 'failed' for row in execution['result']['verification']))
        self.assertFalse(task['verification']['approved'])

    def test_repeated_source_drift_stops_at_three_runs_without_resetting_repair_budget(self):
        self.patches()
        task_id = self.seed()
        original = copy.deepcopy(server.TASKS[task_id]['execution']['result'])
        calls = []

        def response(*_args, **_kwargs):
            result, _ = self.response(task_id)
            calls.append(1)
            (self.repo / 'README-drift.txt').write_text(str(len(calls)))
            return result, None

        with mock.patch.object(server, 'run_codex_structured', side_effect=response):
            with self.assertRaisesRegex(server.RecheckContextChanged, '上限'):
                server.recheck_execution_blockers(task_id, '')
        task = server.TASKS[task_id]
        self.assertEqual(len(calls), 3)
        self.assertEqual(task['execution']['result'], original)
        self.assertEqual(task['execution']['recheckStabilityRetries']['attempts'], 2)
        self.assertEqual(task['execution']['recheckDiagnostics']['retry_status'], 'exhausted')
        self.assertEqual(task['execution']['automaticRecovery']['repairs'], 0)

    def test_new_input_pause_cancel_archive_and_approval_never_retry(self):
        self.patches()
        for change in ('input', 'pause', 'cancel', 'archive', 'approval', 'new_failure'):
            with self.subTest(change=change):
                task_id = self.seed()
                original = copy.deepcopy(server.TASKS[task_id]['execution']['result'])

                def mutate(live):
                    if change == 'input':
                        live.setdefault('userInputHistory', []).append({'role': 'user', 'note': 'New instruction'})
                    elif change == 'pause':
                        live['execution']['automaticRecovery']['status'] = 'paused'
                    elif change == 'cancel':
                        server.CANCEL_REQUESTED.add(task_id)
                    elif change == 'archive':
                        live['archivedAt'] = 'now'
                    elif change == 'approval':
                        live['verification']['approved'] = True
                    else:
                        live['execution']['result']['verification'].append({'check': 'new failed', 'status': 'failed'})

                with mock.patch.object(server, 'run_codex_structured', side_effect=lambda *_a, **_k: self.response(task_id, changed=mutate)) as call:
                    with self.assertRaises(server.RecheckContextChanged):
                        server.recheck_execution_blockers(task_id, '')
                call.assert_called_once()
                task = server.TASKS[task_id]
                self.assertEqual(task['execution']['recheckDiagnostics']['kind'],
                                 'input_changed' if change in ('input', 'new_failure') else 'state_changed')
                if change != 'new_failure':
                    self.assertEqual(task['execution']['result'], original)
                else:
                    self.assertEqual(task['execution']['result']['verification'][-1]['check'], 'new failed')
                server.CANCEL_REQUESTED.discard(task_id)

    def test_pause_while_waiting_for_two_stable_samples_cannot_be_undone(self):
        self.patches()
        task_id = self.seed()

        def response(*_args, **_kwargs):
            result, _ = self.response(task_id)
            (self.repo / 'README-drift.txt').write_text('changed')
            return result, None

        def pause(_seconds):
            server.TASKS[task_id]['execution']['automaticRecovery']['status'] = 'paused'

        with mock.patch.object(server, 'run_codex_structured', side_effect=response) as call, \
                mock.patch.object(server.SERVER_SHUTTING_DOWN, 'wait', side_effect=pause):
            with self.assertRaisesRegex(server.RecheckContextChanged, '未自动恢复'):
                server.recheck_execution_blockers(task_id, '')
        call.assert_called_once()
        self.assertEqual(server.TASKS[task_id]['execution']['automaticRecovery']['status'], 'paused')

    def test_material_drift_is_distinct_from_user_input_and_can_retry(self):
        self.patches()
        task_id = self.seed()
        revision = ['initial']
        calls = []

        def response(*_args, **_kwargs):
            result, _ = self.response(task_id)
            calls.append(1)
            revision[0] = 'changed'
            return result, None

        with mock.patch.object(server.commit_business_recheck, 'requirement_revision', side_effect=lambda *_a: revision[0]), \
                mock.patch.object(server, 'run_codex_structured', side_effect=response):
            self.assertTrue(server.recheck_execution_blockers(task_id, ''))
        self.assertEqual(len(calls), 2)
        task = server.TASKS[task_id]
        self.assertEqual(task['execution']['recheckDiagnostics']['kind'], 'material_changed')
        self.assertEqual(task['execution']['recheckDiagnostics']['status'], 'superseded')

    def test_automatic_followup_entry_cannot_take_pause_or_new_input_as_its_baseline(self):
        self.patches()
        for kind in ('pause', 'input', 'cancel', 'archive', 'approval'):
            with self.subTest(kind=kind):
                task_id = self.seed()

                def prepare(_task_id):
                    live = server.TASKS[task_id]
                    live['execution'].update(recheckBlockers=True, forceBlockerRecheck=True)
                    if kind == 'pause':
                        live['execution']['automaticRecovery']['status'] = 'paused'
                    elif kind == 'input':
                        live.setdefault('userInputHistory', []).append({'role': 'user', 'note': 'Changed instruction'})
                    elif kind == 'cancel':
                        server.CANCEL_REQUESTED.add(task_id)
                    elif kind == 'archive':
                        live['archivedAt'] = 'now'
                    else:
                        live['verification']['approved'] = True
                    return True

                with mock.patch.object(server, 'prepare_adopted_issue_reconciliation', side_effect=prepare), \
                        mock.patch.object(server, 'run_codex_structured', side_effect=lambda *_a, **_k: self.response(task_id)) as call:
                    with self.assertRaisesRegex(server.RecheckContextChanged, '未启动新调用'):
                        server.recheck_execution_blockers(task_id, '')
                call.assert_called_once()
                server.CANCEL_REQUESTED.discard(task_id)

    def test_source_retry_checks_authorization_again_at_next_call_entry(self):
        self.patches()
        task_id = self.seed()
        once = server._recheck_execution_blockers_once
        entered = []

        def enter(*args, **kwargs):
            entered.append(1)
            if len(entered) == 2:
                server.TASKS[task_id]['execution']['automaticRecovery']['status'] = 'paused'
            return once(*args, **kwargs)

        def response(*_args, **_kwargs):
            result, _ = self.response(task_id)
            (self.repo / 'README-drift.txt').write_text('candidate changed')
            return result, None

        with mock.patch.object(server, '_recheck_execution_blockers_once', side_effect=enter), \
                mock.patch.object(server, 'run_codex_structured', side_effect=response) as call:
            with self.assertRaisesRegex(server.RecheckContextChanged, '未启动新调用'):
                server.recheck_execution_blockers(task_id, '')
        call.assert_called_once()
        self.assertEqual(server.TASKS[task_id]['execution']['automaticRecovery']['status'], 'paused')

    def test_owned_old_rejected_report_is_recovered_as_candidate_not_current_pass(self):
        self.patches()
        task_id = self.seed()
        task = server.TASKS[task_id]
        path = server.task_dir(task_id) / 'blocker-recheck-old.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        report = {'can_continue': True, 'summary': 'Old candidate exposed a failure',
                  'checks': [{'id': 'old', 'status': 'actionable', 'finding': 'Candidate failure',
                              'evidence': ['old source'], 'next_action': 'check current source'}],
                  'verification': [{**self.fixture.check('a', 'failed'), 'supersedes': []}],
                  'rule_contract_digest': server.task_rules.current_digest(task)}
        path.write_text(json.dumps(report))
        task['execution']['blockerRecheck'] = {
            'status': 'error', 'error': 'candidate drift', 'baseline': {}, 'blockers': [{'id': 'old'}],
            'run': {'sessionSlot': 'blockerRecheck', 'runId': str(uuid.uuid4()), 'finishedAt': 'then', 'outputPath': str(path)}}
        seen = []

        def response(*_args, **_kwargs):
            seen.extend(server.TASKS[task_id]['execution']['blockerRecheck']['blockers'])
            return self.response(task_id, status='failed')

        with mock.patch.object(server, 'run_codex_structured', side_effect=response):
            self.assertFalse(server.recheck_execution_blockers(task_id, ''))
        self.assertTrue(any(item['id'].startswith('rejected-check-') for item in seen))
        observation = server.TASKS[task_id]['execution']['recheckDiagnosticsHistory'][0]
        self.assertEqual(observation['kind'], 'legacy_rejection')
        self.assertEqual(observation['output_path'], str(path))
        self.assertEqual(observation['negative_findings'][0]['status'], 'failed')

    def test_legacy_output_cannot_read_another_task_or_symlink(self):
        self.patches()
        task_id = self.seed()
        directory = server.task_dir(task_id)
        directory.mkdir(parents=True, exist_ok=True)
        outside = self.repo / 'blocker-recheck-foreign.json'
        outside.write_text('{}')
        execution = {'blockerRecheck': {'status': 'error', 'run': {'sessionSlot': 'blockerRecheck',
                     'runId': str(uuid.uuid4()), 'finishedAt': 'then', 'outputPath': str(outside)}}}
        self.assertIsNone(recheck_rejections.legacy_report(execution, directory, lambda *_a: None))
        link = directory / 'blocker-recheck-link.json'
        link.symlink_to(outside)
        execution['blockerRecheck']['run']['outputPath'] = str(link)
        self.assertIsNone(recheck_rejections.legacy_report(execution, directory, lambda *_a: None))


if __name__ == '__main__':
    unittest.main()
