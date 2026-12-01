from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import baseline_hrx_structure_checks as baseline
import task_rules


class HrxStructureAssessmentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='pfc-hrx-assessment-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.write('Assets/Source.cs', 'class Existing { }\n')
        self.write('Assets/Source.cs.meta', 'guid: 0123456789abcdef0123456789abcdef\n')
        self.write('.gitignore', 'Assets/ignored/\n')
        self.write(baseline.SCANNER, '# fixed scanner\n')
        for args in [('init', '-q'), ('config', 'user.name', 'Fixture'),
                     ('config', 'user.email', 'fixture@example.invalid'), ('add', '.'),
                     ('commit', '-qm', 'task creation')]:
            self.git(*args)
        self.head = self.git('rev-parse', 'HEAD').strip()
        pins = {baseline.SCANNER: hashlib.sha256(b'# fixed scanner\n').hexdigest()}
        for name, value in [('TASK_START', self.head), ('TRUSTED_INPUTS', pins)]:
            patcher = mock.patch.object(baseline, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.task = {'id': 'hrx-fixture', 'title': '困难关回流白叉梳理',
                     'worktree': {'path': str(self.root), 'output': 'Verified:\n  HEAD: '+self.head+'\n'},
                     'plan': {'approved': True, 'markdown': baseline._SCOPE_PERMISSION,
                              'result': {'delivery_kind': 'implementation', 'scope': ['HRX feature']}}}
        self.rules = [{'id': name, 'statement': 'Preserve approved behavior', 'applies_to': ['HRX'],
                       'excludes': ['unrelated full refactor'], 'expected_behavior': 'Explicitly bounded task changes',
                       'source': 'Approved requirement'} for name in ('HRX-DELIVERY', 'HOST-02', 'HOST-06')]
        self.bindings = [{'check_id': 'HRX-C07-independent-review', 'scope': 'Independent feature review',
                          'phase': 'implementation', 'required': True, 'rule_ids': ['HRX-DELIVERY'],
                          'pass_criteria': 'No unresolved feature regression'}]
        self.bind()
        self.check = {'check_id': baseline.CHECK_ID, 'scope': baseline.SCOPE, 'status': 'failed',
                      'command': 'env PATH="/Applications/Xcode.app/Contents/Developer/usr/bin:$PATH" python3 -B '
                          + baseline.SCANNER + ' --phase p12 --self-check --output /private/tmp/unchanged.json',
                      'result': 'Original independent p12 failure'}
        self.result = {'verification': [self.check]}
        self.context = {'worktree': str(self.root), 'head': self.head, 'code_digest': 'current-code',
                        'plan_digest': 'saved-plan', 'attachment_digest': ''}
        paths = sorted(baseline._TASK_PATHS)
        inherited = ['Assets/Source.cs', *paths[:-1]]
        drift = sorted(set(inherited) | set(paths))
        self.observation = {
            'exit_code': 1, 'checks': [
                *[{'name': name, 'status': 'FAIL', 'output': 'trace\nAssertionError: '+error+'\n'}
                  for name, error in baseline._EXPECTED_ERRORS.items()],
                {'name': 'production-scope', 'status': 'FAIL',
                 'output': 'trace\nAssertionError: Reviewed integration scope drift:\n'+'\n'.join(drift)+'\n'},
                {'name': 'meta', 'status': 'PASS', 'output': ''},
                {'name': 'frozen-evidence', 'status': 'PASS', 'output': 'Scope negatives rejected'},
                {'name': 'negative-controls', 'status': 'BLOCKED', 'output': 'Prerequisite did not pass: source-contracts'}],
            'first_errors': {'source-current': baseline._EXPECTED_ERRORS['source-contracts'],
                             'source-before': baseline._EXPECTED_ERRORS['source-contracts'],
                             'r4-current': baseline._EXPECTED_ERRORS['tool-locations'],
                             'r4-before': baseline._EXPECTED_ERRORS['tool-locations']},
            'protected': drift, 'historical_input_drift': sorted(inherited), 'current_drift': drift,
            'task_overlap': paths, 'additional_drift': [paths[-1]], 'removed_drift': [],
            'unchanged_inherited': ['Assets/Source.cs'],
            'log': '13 exact owners, 26 seam/remainder mutations rejected\n6 semantic mutations rejected\n'
                   '10 DDA source/priority/freeze mutations rejected',
            'reads': {'Assets/Source.cs': baseline._state(self.root/'Assets/Source.cs')},
            'attribution_ref': self.head, 'original_ref': 'f'*40}

    def write(self, path, value):
        target = self.root/path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(value)

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, text=True, stderr=subprocess.PIPE)

    def bind(self):
        self.task.pop('ruleContract', None)
        task_rules.update_from_discussion(self.task, {'rule_contract': {'rules': self.rules, 'checks': self.bindings}}, 'fixture')
        task_rules.confirm(self.task, 'fixture')
        self.task['plan']['ruleContractDigest'] = task_rules.current_digest(self.task)

    def classify(self, observer=None):
        with mock.patch.object(baseline, '_observe', side_effect=observer or (lambda *_: copy.deepcopy(self.observation))):
            return baseline.classify(self.task, self.result, self.context)

    def test_notice_retains_failed_evidence_and_bound_unexecuted_checks(self):
        original = copy.deepcopy(self.result)
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(self.result, original)
        self.assertTrue(baseline.matches(self.check, assessment, self.context))
        self.assertTrue(baseline.current_inputs_match(assessment, self.root))
        self.assertEqual(assessment['observations']['checks'][-1]['status'], 'BLOCKED')
        self.assertTrue(any('原 36 个负例' in line for line in assessment['evidence']))

    def test_wrong_identity_command_status_and_spec_fail_closed(self):
        for field, value in [('check_id', 'Other'), ('scope', 'Changed scope'), ('status', 'passed'), ('spec', {}),
                             ('command', 'python3 '+baseline.SCANNER+' --phase p12 --self-check; touch /tmp/no'),
                             ('command', 'python3 Other.py --phase p12 --self-check'),
                             ('command', 'python3 '+baseline.SCANNER+' --phase p1 --self-check')]:
            with self.subTest(field=field,value=value):
                changed = dict(self.check, **{field:value})
                self.assertFalse(baseline._candidate(changed))

    def test_required_contract_or_explicit_repair_instruction_prevents_notice(self):
        self.bindings.append({'check_id': baseline.CHECK_ID, 'scope': baseline.SCOPE,
            'phase': 'implementation', 'required': True, 'rule_ids': ['HRX-DELIVERY'], 'pass_criteria': 'p12 full pass'})
        self.bind()
        self.assertIsNone(self.classify())
        self.bindings.pop()
        self.bind()
        self.task['plan']['markdown'] += '\np12，必须修复并通过。'
        self.assertIsNone(self.classify())

    def test_scope_permission_and_immutable_receipt_are_required(self):
        self.task['worktree']['output'] = 'moving HEAD '+self.head
        self.assertIsNone(self.classify())
        self.task['worktree']['output'] = '  HEAD: '+self.head+'\n'
        self.task['plan']['markdown'] = 'Some general historical issues exist'
        self.assertIsNone(self.classify())

    def test_scope_parser_rejects_positive_repair_in_mixed_statement(self):
        for value in ('p12，必须修复并通过。', 'p12 无需修复旧断言但必须保证全绿。',
                      '历史结构检查需要纠正。', '所有检查必须通过。', 'p12检查需要通过',
                      'p12，检查必须通过', '历史结构映射无需修复但需要零错误'):
            with self.subTest(value=value):
                self.assertTrue(baseline._requires_repair(value))
        for value in ('p12 不要求修复。', baseline._SCOPE_PERMISSION,
                      '无需修复 p12；业务功能必须通过。'):
            with self.subTest(value=value):
                self.assertFalse(baseline._requires_repair(value))

    def test_changed_tool_does_not_execute(self):
        self.write(baseline.SCANNER, 'raise RuntimeError("changed scanner")')
        with mock.patch.object(baseline, '_observe') as run:
            self.assertIsNone(baseline.classify(self.task, self.result, self.context))
            run.assert_not_called()

    def test_unknown_subcheck_error_or_status_is_not_historical(self):
        for field, value in [('output', 'AssertionError: A new regression'), ('status', 'PASS')]:
            with self.subTest(field=field):
                changed = copy.deepcopy(self.observation)
                changed['checks'][0][field] = value
                self.assertFalse(baseline._valid_observation(changed))
        changed = copy.deepcopy(self.observation)
        changed['first_errors']['source-before'] = 'Different old issue'
        self.assertFalse(baseline._valid_observation(changed))
        changed = copy.deepcopy(self.observation)
        changed['checks'][3]['status'] = 'FAIL'
        self.assertFalse(baseline._valid_observation(changed))

    def test_unaccounted_scope_or_missing_mutations_are_rejected(self):
        for key, value in [('task_overlap', ['Assets/Unapproved.cs']),
                           ('additional_drift', ['Assets/Unapproved.cs']),
                           ('removed_drift', ['Assets/Source.cs']), ('log', 'All good')]:
            with self.subTest(key=key):
                changed = dict(self.observation, **{key:value})
                self.assertFalse(baseline._valid_observation(changed))

    def test_pending_hint_apply_and_double_tap_require_complete_new_seam_evidence(self):
        for relative in ('Runtime/BoardInteraction/BoardInteractionCoordinator.cs',
                         'UI/Composition/GameInteractionBindingsFactory.cs',
                         'UI/Composition/GameToolBindingsFactory.cs'):
            with self.subTest(owner=relative):
                owner = 'Assets/Scripts/MainGame/' + relative
                self.assertIn(owner, baseline._TASK_PATHS)
                changed = copy.deepcopy(self.observation)
                changed['task_overlap'].remove(owner)
                self.assertFalse(baseline._valid_observation(changed))
        for evidence in ('11 exact owners, 22 seam/remainder mutations rejected',
                         '13 exact owners, 24 seam/remainder mutations rejected',
                         '12 exact owners, 26 seam/remainder mutations rejected'):
            with self.subTest(evidence=evidence):
                changed = copy.deepcopy(self.observation)
                changed['log'] = changed['log'].replace(
                    '13 exact owners, 26 seam/remainder mutations rejected', evidence)
                self.assertFalse(baseline._valid_observation(changed))

    def test_fixed_task_start_reads_ignore_local_replace_objects(self):
        self.write('Assets/Source.cs', 'class Replacement { }\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'replacement fixture')
        replacement = self.git('rev-parse', 'HEAD').strip()
        self.git('replace', self.head, replacement)
        self.assertIn('Replacement', self.git('show', self.head + ':Assets/Source.cs'))
        self.assertEqual(baseline._git(self.root, 'show', self.head + ':Assets/Source.cs'),
                         b'class Existing { }\n')
        prefix = baseline._RUNNER.split('log = io.StringIO()', 1)[0]
        code = prefix + ('\nvalue = subprocess.check_output(["git", "show", '
                         'payload["start"] + ":Assets/Source.cs"], cwd=root, text=True)\n'
                         'print(json.dumps({"value": value}))\n')
        with tempfile.TemporaryDirectory(prefix='pfc-hrx-replace-') as temporary:
            payload = {'root': str(self.root), 'temporary': temporary, 'tools': {}, 'start': self.head}
            proc = subprocess.run([sys.executable, '-I', '-B', '-c', code], cwd=temporary,
                                  input=json.dumps(payload), text=True, capture_output=True, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {'value': 'class Existing { }\n'})

    def test_feature_review_cannot_be_classified_as_historical_structure(self):
        changed = dict(self.check, check_id='HRX-C07-independent-review')
        self.assertFalse(baseline._candidate(changed))
        with mock.patch.object(baseline, '_observe') as run:
            self.assertIsNone(baseline.classify(self.task, {'verification': [changed]}, self.context))
            run.assert_not_called()

    def test_staged_changes_are_not_observed_as_clean(self):
        self.write('Assets/Source.cs', 'class Staged { }')
        self.git('add','Assets/Source.cs')
        self.write('Assets/Source.cs', 'class Existing { }\n')
        self.assertIsNone(self.classify())

    def test_change_during_runner_cannot_be_assessed(self):
        def change(*_):
            self.write('Assets/Source.cs', 'class Concurrent { }')
            return self.observation
        self.assertIsNone(self.classify(change))

    def test_new_ignored_meta_or_script_invalidates_prior_observation(self):
        assessment = self.classify()
        for relative in ['Assets/ignored/Duplicate.cs.meta', 'Assets/ignored/Duplicate.cs']:
            with self.subTest(relative=relative):
                self.write(relative, 'new hidden input')
                self.assertFalse(baseline.current_inputs_match(assessment,self.root))
                (self.root/relative).unlink()
        self.assertTrue(baseline.current_inputs_match(assessment,self.root))

    def test_modes_links_and_deletions_invalidate_prior_observation(self):
        assessment = self.classify()
        source = self.root/'Assets/Source.cs'
        content = source.read_text()
        source.chmod(0o755)
        self.assertFalse(baseline.current_inputs_match(assessment,self.root))
        source.chmod(0o644)
        source.unlink()
        self.assertFalse(baseline.current_inputs_match(assessment,self.root))
        target = self.root/'same-source';target.write_text(content)
        source.symlink_to(target)
        self.assertFalse(baseline.current_inputs_match(assessment,self.root))

    def test_assets_root_symlink_is_not_followed(self):
        assessment = self.classify()
        assets = self.root/'Assets'
        assets.rename(self.root/'real-assets')
        assets.symlink_to(self.root/'real-assets', target_is_directory=True)
        self.assertFalse(baseline.current_inputs_match(assessment,self.root))

    def test_runner_source_and_context_changes_expire_notice(self):
        assessment = self.classify()
        self.assertFalse(baseline.matches(self.check,assessment,dict(self.context,code_digest='new')))
        with mock.patch.object(baseline,'_RUNNER',baseline._RUNNER+'\n# version change'):
            self.assertFalse(baseline.current_inputs_match(assessment,self.root))

    def test_isolated_runner_rejects_unpinned_import_write_and_process(self):
        cases = ['import unpinned_repository_module',
                 'from pathlib import Path\nPath('+repr(str(self.root/'forbidden'))+').write_text("bad")',
                 'import subprocess\nsubprocess.run(["git", "status"], cwd='+repr(str(self.root))+')']
        self.write('unpinned_repository_module.py', 'raise RuntimeError("repository code executed")')
        for source in cases:
            with self.subTest(source=source):
                with self.assertRaises(ValueError):
                    baseline._observe(self.root,{baseline.SCANNER:source},self.head)
        self.assertFalse((self.root/'forbidden').exists())

    def test_isolated_runner_can_load_standard_library_under_controller_python(self):
        # Negative-only sandbox tests can pass when every import is broken.
        # Exercise a successful stdlib import through the same pinned loader.
        prefix = baseline._RUNNER.split('log = io.StringIO()', 1)[0]
        code = prefix + '\nimport fractions\nprint(json.dumps({"value": str(fractions.Fraction(1, 3))}))\n'
        with tempfile.TemporaryDirectory(prefix='pfc-hrx-import-') as temporary:
            payload = {'root': str(self.root), 'temporary': temporary, 'tools': {}, 'start': self.head}
            result = subprocess.run([sys.executable, '-I', '-B', '-c', code], cwd=temporary,
                                    input=json.dumps(payload), text=True, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {'value': '1/3'})


if __name__ == '__main__':
    unittest.main()
