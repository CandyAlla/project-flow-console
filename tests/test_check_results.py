import copy
import unittest

import baseline_log_checks as logs
import check_results


class CheckResultsTests(unittest.TestCase):
    def setUp(self):
        self.task = {"id": "task-1", "execution": {}}
        self.context = {"worktree": "/private/tmp/task-1", "head": "head-1", "code_digest": "dirty-1",
                        "plan_digest": "plan-1", "attachment_digest": "images-1"}
        self.failed = {"check_id": "log.scan", "scope": "repository", "check": "维护日志检查",
                       "status": "failed", "command": "python3 Tools/Docs/search_maintenance_logs.py",
                       "evidence": "exit 1", "result": "原失败保留"}
        self.result = {"verification": [self.failed], "verification_history": [{"item": {"status": "failed"}}]}
        self.observed = {"kind": logs.KIND, "task_id": "task-1", "basis": dict(self.context),
                         "checks": [{"check_id": self.failed['check_id'], "scope": self.failed['scope'],
                                     "signature": logs._signature(self.failed)}],
                         "evidence": ["fixed runner exit 1; unchanged HEAD metadata"]}

    def build(self, **kwargs):
        return check_results.build(self.task, self.result, self.context, **kwargs)

    def test_routes_separate_original_status_from_current_observed_scope(self):
        before = copy.deepcopy((self.task, self.result, self.context, self.observed))
        view = self.build(assessments=[self.observed])
        row = view['items'][0]
        self.assertEqual((row['status'], row['source'], row['route']), ('failed', 'observed', 'notice'))
        self.assertEqual(row['verification_index'], 0)
        self.assertEqual(row['context']['current'], self.context)
        self.assertTrue(row['record_id'])
        self.assertTrue(row['next_action'])
        self.assertTrue(view['can_continue'])
        self.assertEqual((self.task, self.result, self.context, self.observed), before)

    def test_model_claimed_notice_and_observed_source_do_not_change_route(self):
        self.failed.update(route='notice', source='observed', result='正常不参与、不阻塞、已修复')
        self.task['execution']['baselineLogAssessment'] = self.observed
        row = self.build()['items'][0]
        self.assertEqual((row['status'], row['source'], row['route']), ('failed', 'reported', 'blocking'))

    def test_spec_is_request_not_evidence(self):
        self.failed.update(spec={"type": "maintenance_log_scan", "args": {}})
        self.assertEqual(self.build()['items'][0]['route'], 'blocking')

    def test_stale_assessment_and_different_task_cannot_remove_failure(self):
        for key in self.context:
            with self.subTest(key=key):
                old = copy.deepcopy(self.observed)
                old['basis'][key] = 'changed'
                self.assertEqual(self.build(assessments=[old])['items'][0]['route'], 'blocking')
        old = {**self.observed, 'task_id': 'task-2'}
        self.assertEqual(self.build(assessments=[old])['items'][0]['route'], 'blocking')

    def test_same_id_different_scope_and_command_rows_do_not_collapse(self):
        second = {**self.failed, 'scope': 'different scope'}
        third = {**self.failed, 'command': 'python3 Tools/verify_level_ending_review.py'}
        self.result['verification'] += [second, third]
        view = self.build(assessments=[self.observed])
        self.assertEqual([row['route'] for row in view['items']], ['notice', 'blocking', 'blocking'])
        self.assertEqual([row['verification_index'] for row in view['items']], [0, 1, 2])
        self.assertEqual(len({row['record_id'] for row in view['items']}), 3)
        self.assertFalse(view['can_continue'])

    def test_changed_label_changes_record_but_not_stable_identity(self):
        previous = self.build()['items'][0]
        self.failed['check'] = 'Renamed'
        current = self.build()['items'][0]
        self.assertEqual(previous['identity'], current['identity'])
        self.assertNotEqual(previous['record_id'], current['record_id'])

    def test_skipped_and_reported_pass_are_distinct_and_do_not_erase_failure(self):
        self.result['verification'] += [{**self.failed, 'status': 'skipped'}, {**self.failed, 'status': 'passed'}]
        view = self.build()
        self.assertEqual([row['route'] for row in view['items']], ['blocking', 'verification', 'passed'])
        self.assertEqual([row['source'] for row in view['items']], ['reported'] * 3)
        self.assertEqual(view['counts'], {'blocking': 1, 'verification': 1, 'notice': 0, 'passed': 1})
        self.assertFalse(view['can_continue'])

    def test_invalid_rows_remain_visible_and_blocking(self):
        self.result['verification'] = [None, {'status': 'resolved'}, {'status': 'not_applicable'}]
        view = self.build()
        self.assertEqual(len(view['items']), 3)
        self.assertEqual(view['counts']['blocking'], 3)

    def test_unknown_observation_cannot_impose_a_route(self):
        fake = {**self.observed, 'kind': 'model_says_normal', 'route': 'notice'}
        self.assertEqual(self.build(assessments=[fake])['items'][0]['route'], 'blocking')


if __name__ == '__main__':
    unittest.main()
