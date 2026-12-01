"""Explicit verify refreshes real evidence and Review without repeating edits."""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_recheck_fresh_verification as fresh

server = fresh.server


class VerifyReviewRecoveryTests(unittest.TestCase):
    setUp = fresh.RecheckFreshVerificationTests.setUp
    response = fresh.RecheckFreshVerificationTests.response

    def seed(self, phase='stopping'):
        task_id = fresh.RecheckFreshVerificationTests.seed(self)
        task = server.TASKS[task_id]
        execution = task['execution']
        execution.update(status='interrupted', phase=phase, completionBlockers=[],
            review={'verdict': 'needs_fix', 'summary': 'Default checker misses a real binding defect',
                    'findings': [{'file': 'a.cs', 'line': 1, 'severity': 'P2',
                                  'title': 'Preserve the valid default check',
                                  'detail': 'The default entry must reject the wrong binding.'}]})
        execution['result'].update(outcome='ready_for_verification', blockers=[], issues=[])
        execution['blockerRecheck'] = {'status': 'complete', 'consumedAt': 'old',
                                     'result': {'checks': []}}
        task['activeJob'] = None
        choices = server.recovery_choices.derive(task)
        self.assertIsNotNone(choices)
        server.prepare_execution_request(task_id, False,
            recovery_choice={'id': 'verify', 'revision': choices['revision']})
        self.assertTrue(server.blocker_recovery.readonly_verification(execution))
        self.assertTrue(execution['recheckBlockers'])
        return task_id

    def review(self, task_id):
        return {'verdict': 'pass', 'findings': [],
                'rule_contract_digest': server.task_rules.current_digest(server.TASKS[task_id])}

    def test_interrupted_review_repair_refreshes_receipts_and_runs_real_review_gate(self):
        task_id = self.seed()
        before = copy.deepcopy(server.TASKS[task_id]['execution']['review'])
        with mock.patch.object(server, 'run_codex_structured', side_effect=lambda *_a, **_k: self.response(task_id)), \
                mock.patch.object(server, 'run_implementation') as implementation, \
                mock.patch.object(server, 'run_review', return_value=self.review(task_id)) as review:
            server.execution_job(task_id, '')
            server.run_automatic_execution_recovery(task_id)
        implementation.assert_not_called()
        review.assert_called_once()
        self.assertEqual(review.call_args.args[1], before)
        task = server.get_task_copy(task_id)
        self.assertEqual((task['stage'], task['execution']['status']), ('verify', 'complete'))
        self.assertFalse(task['verification']['approved'])
        self.assertFalse(task['git']['committed'])
        history = task['execution']['recoveryHistory'][-1]
        self.assertTrue(any(item['id'].startswith('review-finding-') for item in history['checks']))
        self.assertEqual({row['verification_context']['run_id'] for row in task['execution']['result']['verification']},
                         {'fresh-readonly-run'})

    def test_missing_or_failed_receipts_never_fall_back_to_implementation(self):
        for kwargs in ({'receipts': False}, {'status': 'failed'}):
            with self.subTest(kwargs=kwargs):
                task_id = self.seed()
                before = copy.deepcopy(server.TASKS[task_id]['execution']['review'])
                with mock.patch.object(server, 'run_codex_structured', side_effect=lambda *_a, **_k: self.response(task_id, **kwargs)), \
                        mock.patch.object(server, 'run_implementation') as implementation, \
                        mock.patch.object(server, 'run_review') as review:
                    server.execution_job(task_id, '')
                    server.run_automatic_execution_recovery(task_id)
                implementation.assert_not_called()
                review.assert_not_called()
                task = server.TASKS[task_id]
                self.assertEqual(task['execution']['review'], before)
                self.assertEqual(task['stage'], 'execute')
                self.assertEqual(task['execution']['automaticRecovery']['status'], 'waiting_for_change')
                self.assertFalse(server.automatic_recovery_eligible(task))
                self.assertFalse(task['verification']['approved'])

    def test_actionable_review_finding_waits_for_explicit_repair(self):
        task_id = self.seed(phase='review')
        def report(*_args, **_kwargs):
            reconciliation = server.TASKS[task_id]['execution']['blockerRecheck'].get('postAdoptionReconciliation')
            value, thread = self.response(task_id, updates=not bool(reconciliation))
            for row in value['checks']:
                row.update(status='actionable', finding='The binding is still wrong', next_action='Fix a.cs')
            return value, thread
        with mock.patch.object(server, 'run_codex_structured', side_effect=report), \
                mock.patch.object(server, 'run_implementation') as implementation, \
                mock.patch.object(server, 'run_review') as review:
            server.execution_job(task_id, '')
            server.run_automatic_execution_recovery(task_id)
        implementation.assert_not_called()
        review.assert_not_called()
        self.assertEqual(server.TASKS[task_id]['execution']['automaticRecovery']['status'], 'waiting_for_change')

    def test_review_change_during_recheck_rejects_old_report(self):
        task_id = self.seed()
        def changed(task):
            task['execution']['review']['findings'][0]['detail'] = 'New independent defect'
        with mock.patch.object(server, 'run_codex_structured', side_effect=lambda *_a, **_k: self.response(task_id, changed=changed)), \
                mock.patch.object(server, 'run_implementation') as implementation, \
                mock.patch.object(server, 'run_review') as review:
            with self.assertRaises(server.WorkflowError):
                server.execution_job(task_id, '')
        implementation.assert_not_called()
        review.assert_not_called()
        task = server.TASKS[task_id]
        self.assertEqual(task['execution']['review']['findings'][0]['detail'], 'New independent defect')
        self.assertFalse(task['verification']['approved'])

    def test_review_identity_is_stable_but_full_review_change_invalidates_fingerprint(self):
        task_id = self.seed()
        task = server.TASKS[task_id]
        execution = task['execution']
        before = server.blocker_recovery.review_blockers(execution)
        context = server.execution_recheck_context(task, server.git_status(self.repo))
        fingerprint = server.blocker_recovery.recheck_fingerprint(task, context)
        execution['review']['findings'][0]['line'] += 1
        self.assertEqual(before[0]['id'], server.blocker_recovery.review_blockers(execution)[0]['id'])
        self.assertNotEqual(fingerprint, server.blocker_recovery.recheck_fingerprint(task, context))
        execution['automaticRecovery'].pop('readOnlyVerification')
        self.assertEqual(server.blocker_recovery.review_blockers(execution), [])

    def test_new_ordinary_repair_request_releases_only_readonly_intent(self):
        task_id = self.seed()
        execution = server.TASKS[task_id]['execution']
        before = copy.deepcopy(execution['review'])
        execution.update(status='needs_attention', phase='implementation')
        choices = server.recovery_choices.derive(server.TASKS[task_id])
        server.prepare_execution_request(task_id, False,
            recovery_choice={'id': 'repair', 'revision': choices['revision']})
        self.assertFalse(server.blocker_recovery.readonly_verification(execution))
        self.assertEqual(execution['review'], before)

    def test_fast_verify_cannot_fall_back_to_app_server_or_direct_check_implementation(self):
        task_id = self.seed()
        execution = server.TASKS[task_id]['execution']
        generation = execution['automaticRecovery']['generation']
        execution.pop('forceBlockerRecheck', None)
        self.assertFalse(server.prepare_direct_check_recovery(task_id, generation))
        with mock.patch.object(server, 'recheck_execution_blockers', return_value=True), \
                mock.patch.object(server, 'resume_rechecked_verification', return_value=False), \
                mock.patch.object(server, 'run_app_server_structured') as app, \
                mock.patch.object(server, 'run_implementation') as implementation:
            server.quick_execution_job(task_id, '')
            server.run_automatic_execution_recovery(task_id)
        app.assert_not_called()
        implementation.assert_not_called()
        self.assertEqual(execution['automaticRecovery']['status'], 'waiting_for_change')

    def test_repeated_source_drift_keeps_evidence_unadopted_and_cannot_trigger_edits(self):
        task_id = self.seed()
        original = copy.deepcopy(server.TASKS[task_id]['execution']['result'])
        calls = []
        def report(*_args, **_kwargs):
            value, thread = self.response(task_id)
            calls.append(1)
            (self.repo / 'readme-drift.txt').write_text(str(len(calls)))
            return value, thread
        with mock.patch.object(server.recheck_rejections, 'STABLE_SAMPLE_DELAY', 0), \
                mock.patch.object(server, 'run_codex_structured', side_effect=report), \
                mock.patch.object(server, 'run_implementation') as implementation, \
                mock.patch.object(server, 'run_review') as review:
            with self.assertRaises(server.RecheckContextChanged):
                server.execution_job(task_id, '')
            server.run_automatic_execution_recovery(task_id)
        implementation.assert_not_called()
        review.assert_not_called()
        task = server.TASKS[task_id]
        self.assertEqual(task['execution']['result'], original)
        self.assertEqual(task['stage'], 'execute')
        self.assertFalse(task['verification']['approved'])

    def test_late_readonly_hold_preserves_new_request_and_user_pause(self):
        task_id = self.seed()
        execution = server.TASKS[task_id]['execution']
        generation = execution['automaticRecovery']['generation']
        for change in ('generation', 'pause', 'cancel', 'disabled', 'shutdown'):
            with self.subTest(change=change):
                execution['automaticRecovery'].update(generation=generation, status='armed', enabled=True)
                if change == 'generation':
                    execution['automaticRecovery']['generation'] = 'new-request'
                elif change == 'pause':
                    execution['automaticRecovery']['status'] = 'paused'
                elif change == 'cancel':
                    server.CANCEL_REQUESTED.add(task_id)
                elif change == 'disabled':
                    execution['automaticRecovery']['enabled'] = False
                before = copy.deepcopy(execution)
                with mock.patch.object(server.SERVER_SHUTTING_DOWN, 'is_set', return_value=change == 'shutdown'):
                    self.assertTrue(server.hold_readonly_verification(task_id, generation=generation))
                self.assertEqual(execution, before)
                server.CANCEL_REQUESTED.discard(task_id)

    def test_readonly_transport_retry_reruns_recheck_then_review_without_implementation(self):
        task_id = self.seed()
        execution = server.TASKS[task_id]['execution']
        execution.update(status='error', phase='blocker_recheck')
        error = server.ExecutionServiceError('connection interrupted', code='disconnected')
        self.assertTrue(server.schedule_execution_transport_retry(server.TASKS[task_id], error))
        execution['automaticRecovery']['status'] = 'retrying'
        generation = execution['automaticRecovery']['generation']
        with mock.patch.object(server, 'run_codex_structured', side_effect=lambda *_a, **_k: self.response(task_id)) as recheck, \
                mock.patch.object(server, 'run_implementation') as implementation, \
                mock.patch.object(server, 'run_review', return_value=self.review(task_id)) as review:
            server.resume_transport_recovery(task_id, generation)
        recheck.assert_called_once()
        review.assert_called_once()
        implementation.assert_not_called()
        task = server.TASKS[task_id]
        self.assertEqual((task['stage'], task['execution']['status']), ('verify', 'complete'))
        self.assertFalse(task['verification']['approved'])

    def test_readonly_transport_review_retry_preserves_completed_checks(self):
        task_id = self.seed()
        error = server.ExecutionServiceError('Review connection interrupted', code='disconnected')
        with mock.patch.object(server, 'run_codex_structured', side_effect=lambda *_a, **_k: self.response(task_id)), \
                mock.patch.object(server, 'run_review', side_effect=error):
            with self.assertRaises(server.ExecutionServiceError):
                server.execution_job(task_id, '')
        task = server.TASKS[task_id]
        execution = task['execution']
        completed_checks = copy.deepcopy(execution['result']['verification'])
        self.assertEqual(execution['phase'], 'review')
        execution['status'] = 'error'
        self.assertTrue(server.schedule_execution_transport_retry(task, error))
        execution['automaticRecovery']['status'] = 'retrying'
        with mock.patch.object(server, 'run_codex_structured') as recheck, \
                mock.patch.object(server, 'run_implementation') as implementation, \
                mock.patch.object(server, 'run_review', return_value=self.review(task_id)) as review:
            server.resume_transport_recovery(task_id, execution['automaticRecovery']['generation'])
        recheck.assert_not_called()
        implementation.assert_not_called()
        review.assert_called_once()
        self.assertEqual(task['execution']['result']['verification'], completed_checks)
        self.assertEqual((task['stage'], task['execution']['status']), ('verify', 'complete'))
        self.assertFalse(task['verification']['approved'])


if __name__ == '__main__':
    unittest.main()
