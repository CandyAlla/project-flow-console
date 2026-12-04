"""Current observed scope may change a generated gate, never its raw record."""
from __future__ import annotations

import copy
import json
import unittest

import blocker_recovery
import task_rules
import test_baseline_log_flow as fixtures
import test_blocker_recovery_ui as ui_fixtures


server = fixtures.server


class ScopedManualCaseFlowTests(unittest.TestCase):
    setUp = fixtures.BaselineLogFlowTests.setUp
    tearDown = fixtures.BaselineLogFlowTests.tearDown
    seed_execution_task = fixtures.BaselineLogFlowTests.seed_execution_task
    quick_result = fixtures.BaselineLogFlowTests.quick_result
    write = fixtures.BaselineLogFlowTests.write
    log_text = staticmethod(fixtures.BaselineLogFlowTests.log_text)
    seed_log_baseline = fixtures.BaselineLogFlowTests.seed_log_baseline
    failed_log_result = fixtures.BaselineLogFlowTests.failed_log_result
    execute = fixtures.BaselineLogFlowTests.execute
    old_log = fixtures.BaselineLogFlowTests.old_log
    own_log = fixtures.BaselineLogFlowTests.own_log
    code_path = fixtures.BaselineLogFlowTests.code_path
    scanner_path = fixtures.BaselineLogFlowTests.scanner_path

    def test_detail_exposes_cited_approved_steps_only_in_read_projection(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        body = "| 用例 | 操作 | 预期 |\n| --- | --- | --- |\n| PK03 | 从旧包覆盖安装 | 进度保留 |"
        task["plan"].update(approved=True, markdown=body, result={"markdown": body})
        case = {"title": "升级", "required": True, "steps": ["按 Plan PK03 测试"]}
        task["execution"]["result"] = {"manual_cases": [case]}
        detail = server.get_task_copy(task_id)
        reference = detail["execution"]["manualCaseRouting"]["approvedPlanReferences"][0]["rows"][0]
        self.assertEqual((reference["id"], reference["operation"], reference["expected"]), ("PK03", "从旧包覆盖安装", "进度保留"))
        self.assertEqual(task["execution"]["result"]["manual_cases"], [case])
        self.assertNotIn("manualCaseRouting", task["execution"])
        self.assertFalse(task["verification"]["approved"])

    def ready(self):
        task_id = self.seed_log_baseline()
        payload = self.failed_log_result()
        issue = {
            'id': payload['verification'][-1]['check_id'],
            'status': 'pending_verification',
            'finding': '历史日志仍失败；与当前广告实验实现无关。',
            'next_action': '由维护任务修正历史日志并完整重跑原检查。',
            'evidence': ['原扫描 exit 1 保留'],
        }
        payload['issues'] = [issue]
        payload['manual_cases'] = blocker_recovery.pending_manual_cases(
            [issue], payload['manual_cases'])
        task, review = self.execute(task_id, payload=payload)
        self.assertEqual(task['stage'], 'verify')
        review.assert_called_once()
        return task_id, payload, task

    def test_get_projection_is_read_only_and_approval_keeps_unchecked_original(self):
        task_id, payload, task = self.ready()
        live_before = copy.deepcopy(server.TASKS[task_id])
        files_before = {p: p.read_bytes() for p in server.task_dir(task_id).rglob('*') if p.is_file()}
        task = server.get_task_copy(task_id)
        self.assertEqual(task['execution']['result']['manual_cases'], payload['manual_cases'])
        self.assertEqual([x['required'] for x in task['execution']['manualCaseRouting']['manual_cases']], [True, False])
        self.assertEqual(server.required_manual_case_indexes(server.TASKS[task_id]), [0])
        self.assertEqual(server.TASKS[task_id], live_before)
        self.assertEqual({p: p.read_bytes() for p in server.task_dir(task_id).rglob('*') if p.is_file()}, files_before)
        self.assertNotIn('manualCaseRouting', server.TASKS[task_id]['execution'])
        self.assertFalse(task['verification']['approved'])
        with self.assertRaisesRegex(server.WorkflowError, 'P0 / 必测'):
            server.approve_manual_verification(task_id, [False, True], 'Business case not verified')
        server.approve_manual_verification(task_id, [True, False], 'User verified current business behavior')
        approved = server.get_task_copy(task_id)
        self.assertEqual(approved['stage'], 'commit')
        self.assertEqual(approved['verification']['checks'], [True, False])
        self.assertEqual(approved['execution']['result']['manual_cases'], payload['manual_cases'])
        self.assertEqual(approved['execution']['result']['issues'][0]['status'], 'pending_verification')
        log_row = next(row for row in approved['execution']['result']['verification']
                       if row.get('check_id') == 'experiment.maintenance-log-search')
        self.assertEqual(log_row['status'], 'failed')
        self.assertFalse(approved['git']['committed'])

    def test_new_same_id_failure_revokes_cached_optional_and_prevents_approval(self):
        task_id, payload, task = self.ready()
        live = server.TASKS[task_id]
        live['execution']['manualCaseRouting'] = copy.deepcopy(task['execution']['manualCaseRouting'])
        live['execution']['result']['verification'].append({
            **payload['verification'][-1], 'scope': 'current business behavior',
            'command': 'python3 Tools/verify_business.py', 'result': 'wrong business result',
        })
        fresh = server.get_task_copy(task_id)
        self.assertEqual(server.required_manual_case_indexes(live), [0, 1])
        self.assertTrue(fresh['execution']['manualCaseRouting']['manual_cases'][1]['required'])
        with self.assertRaisesRegex(server.WorkflowError, '失败检查'):
            server.approve_manual_verification(task_id, [True, False], 'Stale browser checkboxes')
        self.assertFalse(server.TASKS[task_id]['verification']['approved'])

    def test_changed_worktree_cannot_reuse_old_notice_or_case_projection(self):
        task_id, payload, task = self.ready()
        live = server.TASKS[task_id]
        live['execution']['manualCaseRouting'] = copy.deepcopy(task['execution']['manualCaseRouting'])
        self.write(self.code_path, 'class Feature { public bool Enabled => false; }\n')
        self.assertEqual(server.required_manual_case_indexes(live), [0, 1])
        fresh = server.get_task_copy(task_id)
        self.assertNotIn('baselineLogAssessment', fresh['execution'])
        self.assertEqual(fresh['execution']['manualCaseRouting']['manual_cases'], payload['manual_cases'])
        self.assertFalse(fresh['verification']['approved'])

    def test_user_edited_case_is_required_despite_same_issue_and_observed_notice(self):
        task_id, _, _ = self.ready()
        live = server.TASKS[task_id]
        live['execution']['result']['manual_cases'][1]['expected'] = 'User explicitly requires this runtime behavior'
        fresh = server.get_task_copy(task_id)
        self.assertEqual(fresh['execution']['checkResults']['counts']['notice'], 1)
        self.assertEqual(server.required_manual_case_indexes(live), [0, 1])
        self.assertEqual(fresh['execution']['manualCaseRouting']['observations'], [])

    def test_exact_task_owned_execution_artifact_restores_pruned_provenance(self):
        task_id, payload, _ = self.ready()
        live = server.TASKS[task_id]
        live['execution']['result']['issues'] = []
        for name in ('blockerRecheck', 'blockerRecheckHistory', 'recoveryHistory'):
            live['execution'].pop(name, None)
        for artifact in server.task_dir(task_id).glob('execution-*.json'):
            artifact.unlink()
        self.assertEqual(server.required_manual_case_indexes(live), [0, 1])
        artifact = server.task_dir(task_id) / 'execution-123.json'
        artifact.write_text(json.dumps(payload), encoding='utf-8')
        fresh = server.get_task_copy(task_id)
        self.assertEqual(server.required_manual_case_indexes(live), [0])
        self.assertEqual(fresh['execution']['result']['manual_cases'], payload['manual_cases'])
        self.assertIn('execution-123.json', fresh['execution']['manualCaseRouting']['observations'][0]['origin']['path'])
        artifact.unlink()
        outside = self.root / 'untrusted-result.json'
        outside.write_text(json.dumps(payload), encoding='utf-8')
        artifact.symlink_to(outside)
        self.assertEqual(server.required_manual_case_indexes(live), [0, 1])

    def test_pending_business_issue_still_blocks_acceptance_when_old_notice_is_optional(self):
        task_id, _, _ = self.ready()
        live = server.TASKS[task_id]
        live['execution']['result']['issues'].append({
            'id': 'business.save', 'status': 'actionable', 'finding': 'Progress is lost',
            'next_action': 'Repair progress persistence', 'evidence': ['actual runtime failure'],
        })
        self.assertEqual(server.required_manual_case_indexes(live), [0])
        with self.assertRaisesRegex(server.WorkflowError, '未解决的实施问题'):
            server.approve_manual_verification(task_id, [True, False], 'Business checkbox cannot close new failure')
        self.assertFalse(live['verification']['approved'])

    def bind_runtime_rule(self, live, *, identity='runtime.required', criterion='Current device behavior'):
        task_rules.update_from_discussion(live, {'rule_contract': {
            'rules': [{'id': 'runtime.rule', 'statement': criterion, 'applies_to': ['Current device build'],
                       'excludes': [], 'expected_behavior': criterion, 'source': 'User confirmed: ' + criterion}],
            'checks': [{'check_id': identity, 'scope': 'Current device build', 'rule_ids': ['runtime.rule'],
                        'phase': 'acceptance', 'required': True, 'pass_criteria': criterion}],
        }}, '2026-10-30T00:00:00Z')
        task_rules.confirm(live, '2026-10-30T00:00:01Z')
        live['plan']['ruleContractDigest'] = task_rules.current_digest(live)
        live['execution']['result']['rule_contract_digest'] = task_rules.current_digest(live)

    def test_new_missing_runtime_rule_does_not_restore_unrelated_historical_gate(self):
        task_id, payload, _ = self.ready()
        live = server.TASKS[task_id]
        self.bind_runtime_rule(live)
        self.assertEqual(server.blocking_verification_checks(live, live['execution']['result']), [])
        before = copy.deepcopy(live)
        fresh = server.get_task_copy(task_id)
        self.assertEqual(len(fresh['execution']['checkResults']['items']), len(payload['verification']) + 1)
        self.assertEqual(fresh['execution']['checkResults']['items'][-1]['source'], 'required_contract')
        self.assertEqual(server.required_manual_case_indexes(live), [0])
        self.assertFalse(fresh['execution']['manualCaseRouting']['manual_cases'][1]['required'])
        self.assertEqual(live, before)
        self.assertEqual(live['execution']['result']['manual_cases'], payload['manual_cases'])
        self.assertEqual(live['execution']['result']['verification'], before['execution']['result']['verification'])
        self.assertFalse(live['verification']['approved'])

    def test_same_id_required_missing_rule_keeps_historical_case_required(self):
        task_id, payload, _ = self.ready()
        live = server.TASKS[task_id]
        self.bind_runtime_rule(live, identity=payload['verification'][-1]['check_id'])
        self.assertEqual(server.blocking_verification_checks(live, live['execution']['result']), [])
        fresh = server.get_task_copy(task_id)
        self.assertEqual(fresh['execution']['checkResults']['counts']['notice'], 1)
        self.assertEqual(server.required_manual_case_indexes(live), [0, 1])
        self.assertTrue(fresh['execution']['manualCaseRouting']['manual_cases'][1]['required'])

    def test_changed_rule_replaces_only_exact_server_case_and_keeps_new_case_required(self):
        task_id, payload, _ = self.ready()
        live = server.TASKS[task_id]
        self.bind_runtime_rule(live, criterion='Old inventory behavior')
        live['execution']['result'] = server.ensure_rule_acceptance_cases(live, live['execution']['result'])
        old_case = copy.deepcopy(live['execution']['result']['manual_cases'][-1])
        self.bind_runtime_rule(live, criterion='Actual inventory still deducted')
        result = server.ensure_rule_acceptance_cases(live, live['execution']['result'])
        result['verification'].append({'check_id': 'runtime.required', 'scope': 'Current device build',
                                       'check': 'Current runtime inventory', 'status': 'skipped',
                                       'command': '', 'result': 'Pending actual runtime verification',
                                       'verification_context': {'rule_contract_digest': task_rules.current_digest(live)}})
        live['execution']['result'] = result
        self.assertEqual(server.blocking_verification_checks(live, result), [])
        before = copy.deepcopy(live)
        fresh = server.get_task_copy(task_id)
        self.assertEqual(server.required_manual_case_indexes(live), [0, 3])
        self.assertEqual(fresh['execution']['manualCaseRouting']['manual_cases'][2], {**old_case, 'required': False})
        self.assertEqual(live, before)
        self.assertTrue(live['execution']['result']['manual_cases'][2]['required'])
        self.assertFalse(live['verification']['approved'])
        # This case exercises the genuine failed-check gate after a current
        # Review; a stale Review has its own independent contract-gate tests.
        live['execution']['review']['rule_contract_digest'] = task_rules.current_digest(live)
        result['verification'][-1]['status'] = 'failed'
        self.assertEqual(server.required_manual_case_indexes(live), [0, 2, 3])
        with self.assertRaisesRegex(server.WorkflowError, '失败检查'):
            server.approve_manual_verification(task_id, [True] * 4, 'Checkboxes cannot close a true failure')


@unittest.skipUnless(ui_fixtures.NODE_BIN, 'Node.js required')
class ScopedManualCaseUiFlowTests(unittest.TestCase):
    setUpClass = classmethod(ui_fixtures.BlockerRecoveryUiTests.setUpClass.__func__)
    evaluate = ui_fixtures.BlockerRecoveryUiTests.evaluate
    task = ui_fixtures.BlockerRecoveryUiTests.task

    def routed(self):
        task = self.task(stage='verify')
        cases = [{'title': 'Business case', 'required': True}, {'title': 'Historical generated case', 'required': True}]
        task['execution']['result'] = {'manual_cases': cases}
        task['execution']['manualCaseRouting'] = {
            'source_cases': copy.deepcopy(cases),
            'manual_cases': [copy.deepcopy(cases[0]), {**cases[1], 'required': False}],
        }
        return task

    def test_fresh_projection_changes_gate_without_mutating_raw_cases(self):
        result = self.evaluate('({indexes:requiredManualIndexes(effectiveManualCases()),raw:task.execution.result.manual_cases})', self.routed())
        self.assertEqual(result['indexes'], [0])
        self.assertTrue(all(case['required'] for case in result['raw']))

    def test_changed_case_or_incomplete_projection_falls_back_to_original_gate(self):
        for setup in (
            "task.execution.result.manual_cases[1].expected='New required behavior';",
            'task.execution.manualCaseRouting.manual_cases.pop();',
            'delete task.execution.manualCaseRouting;',
        ):
            with self.subTest(setup=setup):
                self.assertEqual(self.evaluate('requiredManualIndexes(effectiveManualCases())', self.routed(), setup=setup), [0, 1])


if __name__ == '__main__':
    unittest.main()
