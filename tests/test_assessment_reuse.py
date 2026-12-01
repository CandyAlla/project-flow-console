"""Real fixed scans are reused only while all inputs and ownership stay identical."""
import copy
import unittest
from unittest import mock

import test_baseline_log_flow as fixtures

server = fixtures.server


class AssessmentReuseTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.BaselineLogFlowTests(methodName='runTest')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.addCleanup(self.fixture.tearDown)
        server.assessment_reuse.clear()
        self.addCleanup(server.assessment_reuse.clear)
        self.task_id = self.fixture.seed_log_baseline()
        self.task = server.TASKS[self.task_id]
        self.result = self.fixture.failed_log_result()
        self.task['execution']['result'] = self.result

    def observe(self):
        return server.blocking_verification_checks(self.task, self.result)

    def test_unchanged_gate_reuses_actual_observation_but_keeps_failure_and_approval(self):
        before = copy.deepcopy(self.result)
        with mock.patch.object(server.baseline_log_checks, '_report', wraps=server.baseline_log_checks._report) as scan:
            self.assertEqual(self.observe(), [])
            first = scan.call_count
            self.assertGreater(first, 0)
            self.assertEqual(self.observe(), [])
            self.assertEqual(scan.call_count, first)
        self.assertEqual(self.result, before)
        self.assertTrue(any(row['status'] == 'failed' for row in self.result['verification']))
        self.assertFalse(self.task['verification']['approved'])

    def test_changed_ignored_log_cannot_reuse_notice(self):
        self.observe()
        self.fixture.write('.gitignore', 'Doc/logs/ignored-*.md\n')
        self.observe()  # establish the new, still-valid Git/input basis
        self.fixture.write('Doc/logs/ignored-invalid.md', self.fixture.log_text('new invalid log', invalid=True))
        with mock.patch.object(server.baseline_log_checks, '_report', wraps=server.baseline_log_checks._report) as scan:
            self.assertTrue(self.observe())
            self.assertGreater(scan.call_count, 0)

    def test_index_content_changes_expire_cache_even_when_working_content_is_same(self):
        self.observe()
        server.command_ok(['git', 'add', self.fixture.code_path], self.fixture.repo)
        with mock.patch.object(server.baseline_log_checks, '_report', wraps=server.baseline_log_checks._report) as scan:
            self.observe()
            self.assertGreater(scan.call_count, 0)

    def test_new_ignored_legacy_inputs_expire_notice_and_expose_scan_failure(self):
        # Mirror all production scan entry points without needing another
        # checkout. The production scanner also discovers the legacy index
        # and archives directly under Doc, outside Doc/logs.
        scanner = self.fixture.repo / self.fixture.scanner_path
        scanner.write_text(scanner.read_text().replace(
            "for path in sorted((root / 'Doc/logs').rglob('*.md')):",
            "for path in sorted((root / 'Doc').rglob('*.md')):"))
        server.command_ok(['git', 'add', self.fixture.scanner_path], self.fixture.repo)
        server.command_ok(['git', 'commit', '-m', 'fixture legacy entry discovery'], self.fixture.repo)
        self.fixture.write('.gitignore', 'Doc/log.md\nDoc/log-archive-before-*.md\n')
        for relative in ('Doc/log.md', 'Doc/log-archive-before-fixture.md'):
            with self.subTest(relative=relative):
                self.assertEqual(self.observe(), [])
                context = server.execution_recheck_context(self.task, server.git_status(self.fixture.repo))
                token = server.assessment_reuse.key(self.task, self.result, context)
                self.fixture.write(relative, self.fixture.log_text('new legacy error', invalid=True))
                current = server.execution_recheck_context(self.task, server.git_status(self.fixture.repo))
                self.assertEqual(current, context)
                self.assertNotEqual(server.assessment_reuse.key(self.task, self.result, current), token)
                with mock.patch.object(server.baseline_log_checks, '_report', wraps=server.baseline_log_checks._report) as scan:
                    self.assertTrue(self.observe())
                    self.assertGreater(scan.call_count, 0)
                (self.fixture.repo / relative).unlink()

    def test_new_scope_requirement_and_new_failure_cannot_borrow_previous_observation(self):
        self.observe()
        self.task['plan']['result']['scope'].append('修复全库维护日志错误，完整扫描必须通过')
        self.assertTrue(self.observe())
        self.task['plan']['result']['scope'].pop()
        self.result['verification'].append({'check_id': 'new-business', 'scope': 'current feature',
            'check': 'real failure', 'status': 'failed', 'command': 'check_feature',
            'evidence': 'feature still broken', 'result': 'failed'})
        self.assertTrue(self.observe())
        self.assertTrue(any(row.get('check_id') == 'new-business' and row['route'] == 'blocking'
                            for row in self.task['execution']['checkResults']['items']))

    def test_persisted_or_model_claimed_observation_does_not_populate_process_cache(self):
        self.observe()
        server.assessment_reuse.clear()
        with mock.patch.object(server.baseline_log_checks, 'classify', return_value=None) as classify:
            self.assertTrue(self.observe())
            classify.assert_called_once()

    def test_write_receipt_and_bound_run_changes_expire_cached_log_observation(self):
        execution = self.task['execution']
        execution['writeOwnership'] = {'runId': 'receipt-run', 'receipts': {'Doc/logs/fixture.md': {'fingerprint': 'a'}}}
        self.task['knowledgeUsage'] = {'runs': [{'id': 'receipt-run', 'stage': 'execution', 'status': 'completed',
                                              'cwd': str(self.fixture.repo), 'outputApplied': True}]}
        self.assertEqual(self.observe(), [])
        context = server.execution_recheck_context(self.task, server.git_status(self.fixture.repo))
        token = server.assessment_reuse.key(self.task, self.result, context)
        execution['writeOwnership']['receipts']['Doc/logs/fixture.md']['fingerprint'] = 'b'
        self.assertNotEqual(server.assessment_reuse.key(self.task, self.result, context), token)
        execution['writeOwnership']['receipts']['Doc/logs/fixture.md']['fingerprint'] = 'a'
        self.assertEqual(server.assessment_reuse.key(self.task, self.result, context), token)
        for field, value in [('status', 'running'), ('cwd', '/other/worktree'), ('outputApplied', False)]:
            with self.subTest(field=field):
                run = self.task['knowledgeUsage']['runs'][0]
                original = run[field]
                run[field] = value
                self.assertNotEqual(server.assessment_reuse.key(self.task, self.result, context), token)
                run[field] = original
        self.task['knowledgeUsage']['runs'].append(copy.deepcopy(self.task['knowledgeUsage']['runs'][0]))
        self.assertNotEqual(server.assessment_reuse.key(self.task, self.result, context), token)

    def test_historical_receipts_and_all_linked_runs_expire_cached_observation(self):
        execution = self.task['execution']
        execution['writeOwnership'] = {'runId': 'active-run', 'receipts': {}}
        execution['writeOwnershipHistory'] = [
            {'runId': run_id, 'receipts': {'Doc/logs/fixture.md': {'fingerprint': 'a'}}}
            for run_id in ('first-run', 'second-run')]
        self.task['knowledgeUsage'] = {'runs': [
            {'id': run_id, 'stage': 'execution', 'status': 'completed', 'cwd': str(self.fixture.repo),
             'outputApplied': True, 'createdAt': '2026-11-19T10:00:00+00:00',
             'updatedAt': '2026-11-19T10:02:00+00:00'}
            for run_id in ('first-run', 'second-run', 'active-run')]}
        self.assertEqual(self.observe(), [])
        context = server.execution_recheck_context(self.task, server.git_status(self.fixture.repo))
        token = server.assessment_reuse.key(self.task, self.result, context)
        for index in range(2):
            receipt = execution['writeOwnershipHistory'][index]['receipts']['Doc/logs/fixture.md']
            receipt['fingerprint'] = 'b'
            self.assertNotEqual(server.assessment_reuse.key(self.task, self.result, context), token)
            receipt['fingerprint'] = 'a'
            self.assertEqual(server.assessment_reuse.key(self.task, self.result, context), token)
        for run in self.task['knowledgeUsage']['runs']:
            for field, value in [('stage', 'ask'), ('status', 'started'), ('cwd', '/other/worktree'),
                                 ('outputApplied', False), ('createdAt', 'changed'), ('updatedAt', 'changed')]:
                with self.subTest(run=run['id'], field=field):
                    original = run[field]
                    run[field] = value
                    self.assertNotEqual(server.assessment_reuse.key(self.task, self.result, context), token)
                    run[field] = original
        removed = self.task['knowledgeUsage']['runs'].pop(0)
        self.assertNotEqual(server.assessment_reuse.key(self.task, self.result, context), token)
        self.task['knowledgeUsage']['runs'].insert(0, removed)
        self.assertEqual(server.assessment_reuse.key(self.task, self.result, context), token)
        self.task['knowledgeUsage']['runs'].append(copy.deepcopy(removed))
        self.assertNotEqual(server.assessment_reuse.key(self.task, self.result, context), token)


if __name__ == '__main__':
    unittest.main()
