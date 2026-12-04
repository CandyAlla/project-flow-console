import copy
import hashlib
import json
import unittest
from unittest import mock

import blocker_recovery
import material_case_supersession as replacement
import test_controller as fixture

server = fixture.server


def digest(value):
    return hashlib.sha256(value if isinstance(value, bytes) else json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


class MaterialReplacementTests(unittest.TestCase):
    tearDown = fixture.ControllerTests.tearDown
    seed_execution_task = fixture.ControllerTests.seed_execution_task

    def setUp(self):
        fixture.ControllerTests.setUp(self)
        self.key = self.seed_execution_task()
        self.task = server.TASKS[self.key]
        self.task.update(stage='verify', acceptanceMode='manual_before_commit',
                         sourceRead={'status': 'ready', 'refreshRequired': False})
        self.task['userInputHistory'] = [{'id': 'fixture-receipt', 'role': 'user', 'source': 'execution', 'time': '2026-12-04T10:00:00+08:00',
                                          'note': 'Use the reviewed replacement.', 'answers': {}}]
        old = {'title': 'Supply missing IDs', 'required': True, 'steps': ['Supply 36 IDs'],
               'issue_id': 'fixture-issue', 'controller_pending_case': {'version': 1, 'binding': {
                   'worktree': str(self.repo), 'source_revision': 'old'}, 'definitions': ['original definition']}}
        new = {'title': 'Verify real requests and sparse regression', 'required': True, 'steps': ['Use the device']}
        self.cases = [old, new, {'title': 'Keep unrelated case', 'required': True}]
        self.task['execution'].update(status='complete', result={'manual_cases': self.cases, 'issues': []},
                                      review={'verdict': 'pass', 'findings': []})
        binaries = {replacement.SHEET: b'confirmed data', replacement.CONFIG: b'confirmed configuration'}
        for path, data in binaries.items():
            file = self.repo / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data)
        record = blocker_recovery.latest_user_inputs(self.task, limit=1)[0]
        identity = copy.deepcopy(old)
        identity['controller_pending_case']['binding'].pop('worktree')
        manifest = mock.patch.multiple(replacement, TASK=self.key, PLAN=digest(b'# Plan'), RULES='',
                                       REQUIREMENT=server.commit_business_recheck.requirement_revision(server.DEVICE_CONTROLLER, self.task),
                                       ARTIFACTS={p: digest(v) for p, v in binaries.items()},
                                       USER_RECEIPT=digest({k: record[k] for k in ('id', 'role', 'source', 'note', 'answers')}),
                                       OLD_CASES={digest(identity)}, REQUIRED_CASES={digest(new)})
        manifest.start()
        self.addCleanup(manifest.stop)

    def test_normal_detail_approval_restart_and_commit_gate(self):
        view = server.get_task_copy(self.key)
        projection = view['execution']['manualCaseRouting']
        self.assertEqual([x['required'] for x in projection['manual_cases']], [False, True, True])
        self.assertEqual(projection['supersededMaterialCases'][0]['original'], self.cases[0])
        self.assertEqual(self.task['execution']['result']['manual_cases'], self.cases)
        self.assertTrue(self.cases[0]['required'])
        for checks in ([False, False, False], [False, False, True], [True, True, False]):
            with self.assertRaisesRegex(server.WorkflowError, '必测'):
                server.approve_manual_verification(self.key, checks, '')
        self.assertFalse(self.task['verification']['approved'])
        server.approve_manual_verification(self.key, [True, True, True], 'Confirmed remaining tests')
        saved = json.loads((server.task_dir(self.key) / 'task.json').read_text())
        self.assertEqual(saved['stage'], 'commit')
        self.assertEqual(saved['verification']['checks'], [False, True, True])
        self.assertTrue(saved['verification']['supersededMaterialCases'])
        self.assertFalse(saved['git']['committed'])
        server.require_commit_readiness(saved)
        (self.repo / replacement.CONFIG).write_bytes(b'rolled back')
        with self.assertRaisesRegex(server.WorkflowError, '替代材料'):
            server.require_commit_readiness(saved)

    def test_all_new_case_writers_reconcile_material_and_preserve_existing_gates(self):
        other = {**self.task, 'id': 'another-project-task'}
        for writer in (server.execution_prompt, server.acceptance_fix_prompt, server.bugfix_execution_prompt):
            with self.subTest(writer=writer.__name__):
                prompt = writer(other, 'Recheck the updated material')
                self.assertIn('最新已核实的材料版本', prompt)
                self.assertIn('来源、修订号或快照摘要及实际核对的配置路径', prompt)
                self.assertIn('真实运行、后台结果和旧输入回归', prompt)
                self.assertIn('不得凭模型结论删除、降级已有必测或代替人工验收', prompt)

    def test_forged_cached_view_cannot_authorize_changed_or_withdrawn_material(self):
        saved = copy.deepcopy(self.task)
        good = server.current_manual_case_routing(saved)
        self.assertEqual([x['index'] for x in good['supersededMaterialCases']], [0])
        mutations = {
            'task': lambda t: t.update(id='another task'),
            'rule/review': lambda t: t['execution']['review'].update(verdict='changes_requested'),
            'withdrawn plan': lambda t: t['plan'].update(approved=False),
            'older plan': lambda t: t['plan'].update(markdown='older body'),
            'refresh': lambda t: t['sourceRead'].update(refreshRequired=True),
            'later input': lambda t: t['userInputHistory'].append({**t['userInputHistory'][0], 'note':'withdraw', 'time':'2026-12-05T10:00:00+08:00'}),
            'missing current case': lambda t: t['execution']['result']['manual_cases'][1].update(required=False),
            'forged old title': lambda t: t['execution']['result']['manual_cases'][0].update(steps=['additional real testing']),
            'copied provenance': lambda t: t['execution']['result']['manual_cases'][0]['controller_pending_case']['binding'].update(worktree='/another/path'),
        }
        for name, mutate in mutations.items():
            with self.subTest(name):
                task = copy.deepcopy(saved)
                task['execution']['manualCaseRouting'] = good
                mutate(task)
                self.assertFalse(server.current_manual_case_routing(task).get('supersededMaterialCases'))
                self.assertFalse(server.manual_verification_checks_pass(task, [False, True, True]))
        target = self.repo / replacement.SHEET
        target.write_bytes(b'old sheet')
        self.assertFalse(server.manual_verification_checks_pass(saved, [False, True, True]))
        target.unlink()
        other = self.repo / 'untrusted-sheet'
        other.write_bytes(b'confirmed data')
        target.symlink_to(other)
        self.assertFalse(server.manual_verification_checks_pass(saved, [False, True, True]))
