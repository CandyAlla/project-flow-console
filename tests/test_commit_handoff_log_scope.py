"""Real failed global scanner and Git candidate, using the original isolated receipt fixture."""
import unittest
from unittest import mock

import baseline_log_checks
import commit_handoff
import test_commit_baseline_continuity as continuity


class HandoffLogScopeTests(unittest.TestCase):
    directive = '\n- 本任务必须修复全库日志扫描，所有维护记录均需有效。\n'

    def setUp(self):
        self.f = continuity.CommitBaselineContinuityTests('runTest')
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.addCleanup(self.f.tearDown)
        self.id, self.original = self.f.ready()
        self.server = continuity.server
        self.c = self.server.DEVICE_CONTROLLER
        self.task = self.server.TASKS[self.id]
        self.file = self.f.repo / 'plan.md'
        self.saved = self.file.read_text()

    def record_review_and_grant(self):
        # This older fixture replaces run_review itself. Supply its runner receipt, then
        # exercise the real post-review candidate capture, checkout, scanner and handoff.
        status = self.server.git_status(self.f.repo)
        execution = self.task['execution']
        execution.update(reviewInputDigest=status['digest'], reviewStatus='complete', lastCodexRun={
            'sessionSlot': 'review', 'runId': 'independent-review', 'finishedAt': self.server.now_iso()})
        self.task['reviewedCommitCandidate'] = commit_handoff.capture(self.task, status,
            self.server.worktree_change_snapshot(self.f.repo), self.server.commit_business_recheck.requirement_revision(self.c, self.task))
        self.assertTrue(self.task['reviewedCommitCandidate'])
        commit_handoff.set_authorization(self.c, self.id, {'enabled': True, 'scope': commit_handoff.scope(self.task),
                                                           'message': 'feat: reviewed implementation'})

    def assert_waits(self):
        with mock.patch.object(self.server, 'launch_job', side_effect=AssertionError('unresolved conflict dispatched Git write')):
            commit_handoff.poll(self.c)
        self.assertFalse(self.task['git']['committed'])
        self.assertIn('全库日志扫描仍失败', self.task['commitHandoffNotice'])

    def test_changed_plan_before_review_cannot_auto_commit_or_register_matching_external_sha(self):
        self.file.write_text(self.saved + self.directive)
        self.record_review_and_grant()
        self.assert_waits()
        self.f.manual_commit()
        self.assert_waits()
        check = next(r for r in self.task['execution']['result']['verification'] if r.get('status') == 'failed')
        self.assertEqual(check['check_id'], 'experiment.maintenance-log-search')

    def test_changed_plan_after_review_keeps_previous_grant_from_delivering(self):
        self.record_review_and_grant()
        self.file.write_text(self.saved + self.directive)
        self.assert_waits()
        self.f.manual_commit()
        self.assert_waits()

    def test_approved_global_success_requirement_keeps_original_commit_gate(self):
        self.file.write_text(self.saved + self.directive)
        self.task['plan']['markdown'] = self.file.read_text()
        self.record_review_and_grant()
        with self.assertRaisesRegex(self.server.WorkflowError, 'experiment.maintenance-log-search'):
            self.server.require_commit_readiness(self.server.get_task_state_copy(self.id))
        self.f.manual_commit()
        commit_handoff.poll(self.c)
        self.assertFalse(self.task['git']['committed'])
        self.assertIn('experiment.maintenance-log-search', self.task['commitHandoffNotice'])

    def test_background_or_explicit_scope_exclusion_preserves_normal_handoff(self):
        for sentence in ('不代表全库日志扫描必须完整通过。', '无需修复全库历史日志。',
                         '全库日志扫描失败的诊断仍保留。', '## 历史记录\n全库日志扫描必须通过。'):
            with self.subTest(sentence=sentence):
                self.file.write_text(self.saved + '\n' + sentence)
                self.assertFalse(baseline_log_checks.conflicting_delivery_directive(self.task))
