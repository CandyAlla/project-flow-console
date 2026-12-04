"""Replay review-to-commit using isolated repositories and real commit/registration gates."""
import contextlib
import threading
import unittest
from unittest import mock

import commit_business_recheck
import commit_handoff
import commit_operations
import director_execution
from director_store import DirectorStore
from task_manager import manager_root
from test_task_manager import MAPPING, result
import test_post_commit_acceptance as fixture


class ReviewedHandoffTests(unittest.TestCase):
    def setUp(self):
        self.git = fixture.PostCommitAcceptanceTests('runTest')
        self.git.setUp()
        self.addCleanup(self.git.doCleanups)
        self.server = fixture.server
        self.c = self.server.DEVICE_CONTROLLER
        self.task = self.git.seed()
        self.root = self.git.repo
        self.status = self.git.add_change()
        e = self.task['execution']
        snapshot = self.server.worktree_change_snapshot(self.root)
        e.update(reviewInputDigest=self.status['digest'], reviewStatus='complete',
                 taskChangedFileFingerprints=snapshot, lastCodexRun={'sessionSlot': 'review', 'runId': 'review1',
                 'finishedAt': '2026-12-04T12:00:00+08:00'}, implementationAttempt={'afterSnapshot': snapshot})
        self.task['git'].update(self.status)
        self.task['reviewedCommitCandidate'] = commit_handoff.capture(self.task, self.status, snapshot)
        self.assertIsNotNone(self.task['reviewedCommitCandidate'])
        self.threads = []
        thread = threading.Thread
        def capture(*args, **kwargs):
            worker = thread(*args, **kwargs)
            self.threads.append(worker)
            return worker
        for patch in (mock.patch.object(self.server, 'global_job_slot', side_effect=lambda *_: contextlib.nullcontext()),
                      mock.patch.object(self.server.threading, 'Thread', side_effect=capture)):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(self.drain)

    def drain(self):
        for worker in self.threads:
            if worker.ident is not None:
                worker.join(15)
                self.assertFalse(worker.is_alive())

    def enable(self):
        commit_handoff.set_authorization(self.c, self.task['id'], {'enabled': True, 'scope': commit_handoff.scope(self.task),
            'message': 'feat: ship reviewed feature', 'previousId': (self.task.get('commitAuthorization') or {}).get('id', '')})

    def test_poll_only_commits_after_explicit_authorization_and_review(self):
        commit_handoff.poll(self.c)
        self.assertEqual(self.git.git('rev-parse', 'HEAD').strip(), self.git.base_head)
        self.enable()
        commit_handoff.poll(self.c)
        commit_handoff.poll(self.c)
        self.drain()
        self.assertEqual(self.git.git('rev-list', '--count', 'HEAD').strip(), '2')
        self.assertEqual(self.task['git']['commitId'], self.git.git('rev-parse', 'HEAD').strip())
        self.assertEqual(self.task['deviceAcceptance']['status'], 'waiting_build')
        self.assertFalse(self.task['verification']['approved'])

    def test_external_child_matches_exact_scope_and_bytes_without_creating_second_commit(self):
        self.enable()
        self.git.git('add', 'feature.txt')
        self.git.git('commit', '-m', 'feat: reviewed externally')
        sha = self.git.git('rev-parse', 'HEAD').strip()
        commit_handoff.poll(self.c)
        self.assertEqual(self.task['git']['commitId'], sha, self.task.get('commitHandoffNotice'))
        self.assertEqual(self.task['git']['handoffAuthorizationId'], self.task['commitAuthorization']['id'])
        self.assertEqual(self.task['git']['reviewRunId'], 'review1')
        commit_handoff.poll(self.c)
        self.assertEqual(self.git.git('rev-list', '--count', 'HEAD').strip(), '2')
        self.assertFalse(self.task['verification']['approved'])

    def test_changed_candidate_foreign_commit_or_plan_keeps_task_pending(self):
        self.enable()
        (self.root / 'feature.txt').write_text('different\n')
        commit_handoff.poll(self.c)
        self.assertFalse(self.task['git']['committed'])
        self.assertIn('候选', self.task['commitHandoffNotice'])
        (self.root / 'extra.txt').write_text('not reviewed')
        self.git.git('add', '.')
        self.git.git('commit', '-m', 'fix: unrelated bytes')
        commit_handoff.poll(self.c)
        self.assertFalse(self.task['git']['committed'])
        self.task['plan']['result']['amended'] = True
        commit_handoff.poll(self.c)
        self.assertIn('授权', self.task['commitHandoffNotice'])

    def test_concurrent_schedulers_bind_one_commit_and_leave_other_files(self):
        (self.root / 'someone-else.txt').write_text('leave this file alone')
        status = self.server.git_status(self.root)
        snapshot = self.server.worktree_change_snapshot(self.root)
        self.task['execution']['reviewInputDigest'] = status['digest']
        self.task['reviewedCommitCandidate'] = commit_handoff.capture(self.task, status, snapshot)
        self.enable()
        runners = [threading.Thread(target=commit_handoff.poll, args=(self.c,)) for _ in range(2)]
        for runner in runners:
            runner.start()
        for runner in runners:
            runner.join(15)
        self.drain()
        self.assertEqual(self.git.git('rev-list', '--count', 'HEAD').strip(), '2')
        self.assertEqual(self.git.git('status', '--short').strip(), '?? someone-else.txt')
        self.assertEqual(self.git.git('show', '--format=', '--name-only', 'HEAD').strip(), 'feature.txt')

    def test_old_tasks_and_actual_http_authorization_support_revoke_and_stale_request(self):
        self.task.pop('reviewedCommitCandidate')
        scope = self.server.get_task_snapshot(self.task['id'])['commitAuthorizationScope']
        request = self.server.WorkflowHandler.__new__(self.server.WorkflowHandler)
        request.path = '/api/tasks/' + self.task['id'] + '/commit/authorization'
        request.host_allowed = request.token_allowed = lambda: True
        payload = {'enabled': True, 'scope': scope, 'message': 'feat: recorded user authorization'}
        request.read_json = lambda: payload
        request.send_json, request.send_error_json = mock.Mock(), mock.Mock()
        request.do_POST()
        self.assertTrue(request.send_json.call_args.args[0]['ok'])
        grant_id = self.task['commitAuthorization']['id']
        commit_handoff.set_authorization(self.c, self.task['id'], {'enabled': False, 'scope': scope, 'previousId': grant_id})
        request.do_POST()
        self.assertTrue(request.send_error_json.called)
        commit_handoff.poll(self.c)
        self.assertEqual(self.git.git('rev-parse', 'HEAD').strip(), self.git.base_head)
        self.enable()
        commit_handoff.poll(self.c)
        self.drain()
        self.assertTrue(self.task['git']['committed'])

    def test_two_external_commits_containing_the_reviewed_bytes_require_manual_reconciliation(self):
        self.enable()
        self.git.git('add', 'feature.txt')
        self.git.git('commit', '-m', 'feat: reviewed candidate')
        self.git.git('commit', '--allow-empty', '-m', 'chore: additional external commit')
        commit_handoff.poll(self.c)
        self.assertFalse(self.task['git']['committed'])
        self.assertIn('父提交', self.task['commitHandoffNotice'])

    def test_restarted_worker_can_resume_prewrite_record_with_original_grant(self):
        self.enable()
        with mock.patch.object(self.server, 'launch_job'):
            commit_handoff.poll(self.c)
        first_id = self.task['commitOperation']['id']
        self.assertTrue(commit_operations.recover(self.task, self.server.now_iso()))
        commit_handoff.poll(self.c)
        self.drain()
        self.assertNotEqual(self.task['commitOperation']['id'], first_id)
        self.assertTrue(self.task['git']['committed'])
        self.assertEqual(self.git.git('rev-list', '--count', 'HEAD').strip(), '2')

    def test_restart_after_possible_git_write_preserves_uncertainty(self):
        self.enable()
        with mock.patch.object(self.server, 'launch_job'):
            commit_handoff.poll(self.c)
        self.task['commitOperation'].update(phase='committing', mayHaveCreatedCommit=True)
        commit_operations.recover(self.task, self.server.now_iso())
        self.git.git('add', 'feature.txt')
        self.git.git('commit', '-m', 'feat: candidate needing reconciliation')
        commit_handoff.poll(self.c)
        self.assertFalse(self.task['git']['committed'])
        self.assertEqual(self.task['commitOperation']['status'], 'interrupted')
        self.assertIn('核对已有提交', self.task['commitHandoffNotice'])

    def test_revocation_between_observation_and_dispatch_blocks_old_grant(self):
        self.enable()
        original = commit_handoff.validate
        def revoke(*args, **kwargs):
            paths = original(*args, **kwargs)
            commit_handoff.set_authorization(self.c, self.task['id'], {'enabled': False,
                'scope': commit_handoff.scope(self.task), 'previousId': self.task['commitAuthorization']['id']})
            return paths
        with mock.patch.object(commit_handoff, 'validate', side_effect=revoke):
            commit_handoff.poll(self.c)
        self.assertFalse(self.threads)
        self.assertEqual(self.git.git('rev-parse', 'HEAD').strip(), self.git.base_head)

    def test_new_decision_between_observation_and_dispatch_blocks_stale_grant_and_manual_commit(self):
        self.enable()
        grant = self.task['commitAuthorization']['id']
        original = commit_handoff.validate

        def record_new_decision(*args, **kwargs):
            paths = original(*args, **kwargs)
            with self.server.mutate_task(self.task['id']) as live:
                live['directorDecisionPending'] = {}
            return paths

        with mock.patch.object(commit_handoff, 'validate', side_effect=record_new_decision):
            commit_handoff.poll(self.c)
        self.assertFalse(self.threads)
        with self.assertRaisesRegex(self.server.WorkflowError, '业务决定'):
            self.enable()
        with self.assertRaisesRegex(self.server.WorkflowError, '业务决定'):
            commit_handoff.validate(self.c, self.task, grant, self.status)
        with self.assertRaisesRegex(self.server.WorkflowError, '业务决定'):
            self.server.confirm_manual_commit(self.task['id'], self.status['digest'])
        with self.assertRaisesRegex(self.server.WorkflowError, '业务决定'):
            self.server.stage_task(self.task['id'], self.status['digest'], ['feature.txt'])
        with self.assertRaisesRegex(self.server.WorkflowError, '业务决定'):
            self.server.commit_task(self.task['id'], 'feat: reviewed change', self.status['digest'], ['feature.txt'])
        self.assertFalse(self.task['git']['committed'])
        self.assertEqual(self.git.git('diff', '--cached', '--name-only').strip(), '')
        self.assertEqual(self.git.git('rev-parse', 'HEAD').strip(), self.git.base_head)

    def bind_to_version(self):
        root = manager_root(self.c.RUNTIME_BASE)
        root.mkdir(parents=True)
        (root / 'settings.json').write_text('{"enabled":true}')
        store = DirectorStore(root)
        project = self.c.PROJECT_ID
        catalog = store.manager.connect_source(project, result([{'key': 'one'}, {'key': 'two'}]), MAPPING, {})
        requirement, other = [row['id'] for row in catalog['requirements']]
        version = catalog['requirements'][0]['version']
        store.manager.bind(requirement, project, self.task['id'])
        store.configure(project, version, enabled=True)
        store.select(project, version, requirement, True)
        def publish(row):
            store.publish_decisions(project, version, 'run', {'q': row},
                expected_revision=store.publication(project, version)['revision'],
                catalog_revision=store.manager.state(project)['revision'])

        return store, project, version, requirement, other, publish

    def test_published_decision_reaches_bound_task_before_first_director_sync(self):
        self.enable()
        store, project, version, requirement, other, publish = self.bind_to_version()
        grant = self.task['commitAuthorization']['id']
        answer = {'question': '先执行哪一步？', 'answer': '先更新进度', 'requirementIds': [other]}
        publish(answer)
        self.assertEqual(commit_handoff.validate(self.c, self.task, grant, self.status), ['feature.txt'])
        publish({**answer, 'requirementIds': [requirement]})
        self.assertNotIn('directorDecisionPending', self.task)
        self.assertNotIn('directorRequirementId', self.task)
        commit_handoff.poll(self.c)
        self.assertFalse(self.threads)
        self.assertIn('业务决定', self.task['commitHandoffNotice'])
        with self.assertRaisesRegex(self.server.WorkflowError, '业务决定'):
            self.server.confirm_manual_commit(self.task['id'], self.status['digest'])
        self.assertEqual(self.git.git('rev-parse', 'HEAD').strip(), self.git.base_head)
        store.select(project, version, requirement, False)
        self.assertEqual(commit_handoff.validate(self.c, self.task, grant, self.status), ['feature.txt'])
        store.select(project, version, requirement, True)
        self.task['directorGuidance'] = {'decisions': [{**answer, 'requirementIds': [requirement], 'title': '前一份报告'}]}
        publish({**answer, 'requirementIds': [requirement], 'title': '新报告中的相同结论'})
        self.assertEqual(commit_handoff.validate(self.c, self.task, grant, self.status), ['feature.txt'])

    def test_publishing_after_staging_stops_already_dispatched_git_commit(self):
        self.enable()
        _, _, _, requirement, _, publish = self.bind_to_version()
        progress = commit_operations.progress

        def publish_then_commit(c, task_id, operation_id, phase, **values):
            if phase == 'committing':
                publish({'requirementIds': [requirement], 'question': '如何处理旧存档？', 'answer': '保留原进度'})
            return progress(c, task_id, operation_id, phase, **values)

        with mock.patch.object(commit_operations, 'progress', side_effect=publish_then_commit):
            commit_handoff.poll(self.c)
            self.drain()
        self.assertNotIn('directorDecisionPending', self.task)
        self.assertEqual(self.task['commitOperation']['status'], 'failed')
        self.assertIn('业务决定', self.task['commitOperation']['error'])
        self.assertEqual(self.git.git('rev-parse', 'HEAD').strip(), self.git.base_head)

    def test_old_authorization_form_cannot_arm_after_completed_decision_review(self):
        form = {'enabled': True, 'message': 'feat: preapproved', 'scope': commit_handoff.scope(self.task)}
        self.task['directorDecisionHistory'] = [{'path': 'change-receipt.json'}]
        with self.assertRaisesRegex(self.server.WorkflowError, '提交授权'):
            commit_handoff.set_authorization(self.c, self.task['id'], form)
        self.assertNotIn('commitAuthorization', self.task)

    def test_unavailable_catalog_pauses_known_managed_grants_and_leaves_ordinary_tasks_usable(self):
        store, _, _, _, _, _ = self.bind_to_version()
        self.enable()
        grant = self.task['commitAuthorization']
        self.assertTrue(grant['directorManaged'])
        self.assertNotIn('directorRequirementId', self.task)
        store.manager.database.write_bytes(b'invalid SQLite header in the temporary test catalog')
        with self.assertRaisesRegex(self.server.WorkflowError, '稍后重试'):
            commit_handoff.validate(self.c, self.task, grant['id'], self.status)
        self.assertFalse(self.server.require_current_director_decision({'id': 'ordinary-unbound'}))
        with self.assertRaisesRegex(self.server.WorkflowError, '稍后重试'):
            self.server.require_current_director_decision({'id': 'known-task', 'directorRequirementId': 'known'})
        self.assertEqual(self.git.git('rev-parse', 'HEAD').strip(), self.git.base_head)

    def test_partially_staged_owned_file_keeps_separate_index_bytes(self):
        self.enable()
        file = self.root / 'feature.txt'
        file.write_text('other staged version\n')
        self.git.git('add', 'feature.txt')
        file.write_text('implemented\n')
        commit_handoff.poll(self.c)
        self.assertEqual(self.git.git('show', ':feature.txt'), 'other staged version\n')
        self.assertEqual(self.git.git('rev-parse', 'HEAD').strip(), self.git.base_head)
        self.assertIn('部分暂存', self.task['commitHandoffNotice'])
        self.git.git('add', 'feature.txt')
        commit_handoff.poll(self.c)
        self.drain()
        self.assertTrue(self.task['git']['committed'])

    def test_legacy_file_requires_review_time_material_and_rejects_later_user_change(self):
        source = self.git.root / 'requirements.md'
        source.write_text('Requirement A')
        self.task['source'] = {'type': 'existing_file', 'filePath': str(source)}
        self.task.pop('reviewedCommitCandidate')
        requirement = commit_business_recheck.requirement_revision(self.c, self.task)
        self.enable()
        commit_handoff.poll(self.c)
        self.assertFalse(self.task['git']['committed'])
        e = self.task['execution']
        e['reviewObligations'] = {'run': e['lastCodexRun'], 'raw': e['review'], 'errors': [],
            'basis': {'requirement_revision': requirement, 'user_inputs': [], 'rule_contract_digest': ''}}
        self.assertIsNotNone(commit_handoff._proof(self.task))
        source.write_text('Requirement B')
        self.enable()
        commit_handoff.poll(self.c)
        self.assertFalse(self.task['git']['committed'])
        self.assertIn('需求正文', self.task['commitHandoffNotice'])
        source.write_text('Requirement A')
        self.task['userInputHistory'] = [{'role': 'user', 'source': 'execution', 'note': 'Change the UI',
            'time': '2026-12-05T16:00:00+08:00'}]
        commit_handoff.poll(self.c)
        self.assertFalse(self.threads)
        self.assertIsNone(commit_handoff._proof(self.task))
        self.assertEqual(self.git.git('rev-parse', 'HEAD').strip(), self.git.base_head)

    def test_manual_mode_director_reuses_authorization_only_after_human_approval(self):
        self.task['acceptanceMode'] = 'manual_before_commit'
        self.task['reviewedCommitCandidate']['scope'] = commit_handoff.scope(self.task)
        self.task['directorRequirementId'] = 'requirement'
        self.enable()
        commit_handoff.poll(self.c)
        self.assertFalse(self.threads)
        with self.assertRaises(director_execution._Paused):
            director_execution._step(self.c, self.task, lambda: False)
        # Manual verification precedes the Commit stage. Simulate a broken client
        # putting it there without approval; the real worker must still reject it.
        director_execution._step(self.c, self.task, lambda: True)
        self.drain()
        self.assertFalse(self.task['git']['committed'])
        self.assertIn('人工验收', self.task['commitOperation']['error'])
