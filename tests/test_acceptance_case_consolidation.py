"""Real controller integration: fewer equivalent cases without weaker acceptance."""
import copy
import json
import unittest
from pathlib import Path

import test_controller as controller

server = controller.server


def case(**changes):
    return {'case_id': 'save-once-ios', 'title': 'iOS save recovery', 'priority': 'P0', 'required': True,
            'precondition': 'iOS old save', 'steps': ['Interrupt the selected write', 'Cold start twice'],
            'expected': 'Exactly one consumption', 'log_filters': [], **changes}


class AcceptanceCaseConsolidationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = controller.ControllerTests(methodName='runTest')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.addCleanup(self.fixture.tearDown)
        self.task_id = self.fixture.seed_execution_task()
        self.task = server.TASKS[self.task_id]
        self.task['execution'].update(status='complete', result={'manual_cases': [case(), case()],
            'verification': [{'check_id': 'real-failure', 'scope': 'save', 'status': 'failed',
                              'evidence': 'recovery consumes twice'}]})
        self.task['stage'] = 'verify'
        self.task['verification'].update(approved=False, checks=[True, False])

    def test_idle_migration_is_idempotent_and_preserves_false_failure_and_original_records(self):
        before = copy.deepcopy(self.task)
        self.assertTrue(server.consolidate_pending_acceptance(self.task))
        self.assertEqual(len(self.task['execution']['result']['manual_cases']), 1)
        self.assertEqual(self.task['verification']['checks'], [False])
        self.assertFalse(self.task['verification']['approved'])
        self.assertEqual(self.task['stage'], before['stage'])
        self.assertEqual(self.task['execution']['result']['verification'], before['execution']['result']['verification'])
        audit = self.task['execution']['manualCaseConsolidationHistory'][0]
        self.assertEqual(audit['cases'], before['execution']['result']['manual_cases'])
        self.assertEqual(audit['checks'], [True, False])
        self.assertFalse(server.consolidate_pending_acceptance(self.task))
        self.assertFalse(server.manual_verification_checks_pass(self.task, [False]))

    def test_loading_unapproved_idle_task_persists_consolidation_without_starting_work(self):
        server.save_task_locked(self.task)
        server.TASKS.clear()
        server.load_tasks()
        loaded = server.TASKS[self.task_id]
        self.assertEqual(len(loaded['execution']['result']['manual_cases']), 1)
        self.assertEqual(loaded['verification']['checks'], [False])
        self.assertFalse(loaded['verification']['approved'])
        self.assertIsNone(loaded['activeJob'])
        disk = json.loads(server.task_file(self.task_id).read_text())
        self.assertEqual(disk['execution']['result']['verification'][0]['status'], 'failed')
        self.assertEqual(len(disk['execution']['manualCaseConsolidationHistory']), 1)

    def test_approved_active_archived_or_device_evidence_tasks_are_not_rewritten(self):
        for change in ('approved', 'active', 'archived', 'device'):
            task = copy.deepcopy(self.task)
            if change == 'approved': task['verification']['approved'] = True
            elif change == 'active': task['activeJob'] = 'execution'
            elif change == 'archived': task['archivedAt'] = 'earlier'
            else: task['deviceAcceptance'] = {'runs': [{'status': 'failed'}]}
            before = copy.deepcopy(task)
            self.assertFalse(server.consolidate_pending_acceptance(task))
            self.assertEqual(task, before)

    def test_empty_deltas_and_repeated_stable_case_do_not_accumulate_or_remove_failure(self):
        result = {'manual_cases': [case()], 'verification': self.task['execution']['result']['verification']}
        before_failure = copy.deepcopy(result['verification'])
        for i in range(4):
            result = server.merge_acceptance_fix_result(result, {'manual_cases': [], 'verification': []})
            result = server.merge_acceptance_fix_result(result, {'manual_cases': [case()],
                                                                  'verification': []})
            result = server.ensure_rule_acceptance_cases(self.task, result)
        self.assertEqual(len(result['manual_cases']), 1)
        self.assertTrue(result['manual_cases'][0]['required'])
        self.assertEqual(result['verification'], before_failure)

    def test_changed_expected_result_and_new_scope_remain_required_and_unapproved(self):
        old = case()
        result = server.merge_acceptance_fix_result({'manual_cases': [old]}, {
            'manual_cases': [case(expected='Additional refund invariant', required=False),
                             case(case_id='save-once-android', precondition='Android old save')]})
        self.assertEqual(len(result['manual_cases']), 3)
        self.assertIn(old, result['manual_cases'])
        checks = server.remap_manual_verification_checks([old], [True], result['manual_cases'], result['manual_cases'][:2])
        self.assertFalse(any(checks))

    def test_rule_generated_cases_do_not_accumulate_when_metadata_or_iteration_changes(self):
        rule = {'id': 'R-save', 'statement': 'Persist once', 'applies_to': ['iOS'], 'excludes': [],
                'expected_behavior': 'Exactly once', 'source': 'user requirement'}
        check = {'check_id': 'A-save', 'scope': 'iOS old saves', 'rule_ids': ['R-save'],
                 'phase': 'acceptance', 'required': True, 'pass_criteria': 'Cold start twice; exactly once'}
        server.task_rules.update_from_discussion(self.task, {'rule_contract': {'rules': [rule], 'checks': [check]}}, 'now')
        server.task_rules.confirm(self.task, 'approved')
        self.task['plan']['ruleContractDigest'] = server.task_rules.current_digest(self.task)
        result = {'manual_cases': [], 'rule_contract_digest': server.task_rules.current_digest(self.task)}
        for _ in range(4): result = server.ensure_rule_acceptance_cases(self.task, result)
        self.assertEqual(len(result['manual_cases']), 1)
        self.assertEqual(result['manual_cases'][0]['rule_check_scope'], check['scope'])
        self.assertFalse(self.task['verification']['approved'])

    def test_schema_allows_empty_delta_only_with_existing_acceptance_scope(self):
        schema = json.loads((Path(server.SCHEMA_ROOT) / 'execution.schema.json').read_text())
        before = copy.deepcopy(schema)
        self.assertEqual(server.manual_case_output_schema(schema, self.task)['properties']['manual_cases']['minItems'], 0)
        self.assertEqual(server.manual_case_output_schema(schema, {})['properties']['manual_cases']['minItems'], 1)
        self.assertEqual(schema, before)
        self.assertFalse(server.manual_verification_checks_pass({'execution': {'result': {'manual_cases': []}}}, []))


if __name__ == '__main__':
    unittest.main()
