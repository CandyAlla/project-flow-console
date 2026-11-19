"""Historical report syntax must traverse the real completion and Review gates."""
import copy
import unittest

import test_baseline_skill_flow as fixtures


class CheckAdapterRecoveryFlowTests(unittest.TestCase):
    setUp = fixtures.BaselineSkillFlowTests.setUp
    tearDown = fixtures.BaselineSkillFlowTests.tearDown
    seed_execution_task = fixtures.BaselineSkillFlowTests.seed_execution_task
    quick_result = fixtures.BaselineSkillFlowTests.quick_result
    write = fixtures.BaselineSkillFlowTests.write
    log_text = staticmethod(fixtures.BaselineSkillFlowTests.log_text)
    seed_log_baseline = fixtures.BaselineSkillFlowTests.seed_log_baseline
    seed_skill_inputs = fixtures.BaselineSkillFlowTests.seed_skill_inputs
    seed_skill_baseline = fixtures.BaselineSkillFlowTests.seed_skill_baseline
    failed_log_result = fixtures.BaselineSkillFlowTests.failed_log_result
    combined_result = fixtures.BaselineSkillFlowTests.combined_result
    execute = fixtures.BaselineSkillFlowTests.execute
    old_log = fixtures.BaselineSkillFlowTests.old_log
    own_log = fixtures.BaselineSkillFlowTests.own_log
    code_path = fixtures.BaselineSkillFlowTests.code_path
    scanner_path = fixtures.BaselineSkillFlowTests.scanner_path
    skill_scanner_path = fixtures.BaselineSkillFlowTests.skill_scanner_path

    def input_case(self):
        task_id = self.seed_log_baseline()
        self.seed_skill_inputs()
        with (self.repo / 'plan.md').open('a') as f:
            f.write('\n## 本轮核验\n- `skill_health_strict` failed，errors0/warnings1/ok2；原基线治理事项仍保留，阻塞不适用结论不变。\n')
        result = self.combined_result()
        next(item for item in result['verification'] if item.get('check_id') == 'experiment.maintenance-log-search')['command'] += ' --output /tmp/historical-report.json'
        return task_id, result

    def test_report_syntax_resumes_independent_review_with_original_failures_and_cases(self):
        task_id, result = self.input_case()
        original = copy.deepcopy(result)
        task, review = self.execute(task_id, 'standard', result)
        self.assertEqual(task['stage'], 'verify')
        self.assertEqual(task['execution']['checkResults']['counts']['blocking'], 0)
        self.assertEqual(task['execution']['checkResults']['counts']['notice'], 2)
        self.assertEqual(task['execution']['result']['manual_cases'], original['manual_cases'])
        self.assertEqual({x.get('check_id', x.get('check')): x['status'] for x in task['execution']['result']['verification']},
                         {x.get('check_id', x.get('check')): x['status'] for x in original['verification']})
        review.assert_called_once()
        self.assertFalse(task['verification']['approved'])
        self.assertFalse(task['git']['committed'])
        self.assertFalse((self.repo / 'historical-report.json').exists())

    def test_same_report_syntax_never_hides_an_actual_business_failure(self):
        task_id, result = self.input_case()
        result['verification'].append({'check_id': 'prefill', 'check': '预填业务检查',
            'scope': 'mainline', 'command': 'python3 verify_prefill.py',
            'status': 'failed', 'result': 'wrong cell', 'evidence': 'assertion failed'})
        task, review = self.execute(task_id, 'standard', result)
        self.assertEqual(task['stage'], 'execute')
        self.assertEqual(task['execution']['status'], 'needs_attention')
        blocked = [x for x in task['execution']['checkResults']['items'] if x['route'] == 'blocking']
        self.assertEqual([x['check_id'] for x in blocked], ['prefill'])
        review.assert_not_called()

    def test_other_task_observation_cannot_appear_in_review_context(self):
        task_id, result = self.input_case()
        task, _ = self.execute(task_id, 'standard', result)
        task['id'] = 'different-task'
        self.assertEqual(fixtures.server.baseline_log_review_context(task), '')
