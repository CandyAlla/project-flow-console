from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import baseline_host_projection_checks as baseline
import check_results
import task_rules


SCANNER = '''def check(value, reason):
    if not value:
        raise AssertionError(reason)
def compact(source):
    return source
def translated(source, mapping):
    return source
def project(manifest):
    subprocess.check_output(['git', 'show', manifest['base'] + ':' + manifest['hosts']['GameView']], cwd=ROOT, text=True)
    runpy.run_path(str(ROOT / 'Tools/verify_gameplay_host_extraction.py'))['argnames']([])
    paths = list(manifest['hosts'].values()) + [manifest['contracts']['path']] + [m['path'] for m in manifest['modules']]
    return {p: 'fixed old projection' for p in paths}, {}
def verify_access(manifest, sources):
    raise AssertionError('Later access assertion must not be claimed as passed')
def audit(manifest, sources, projection=None):
    expected, original = projection
    for path, source in expected.items():
        check(sources[path] == source, 'source differs from fixed baseline projection: ' + path)
    verify_access(manifest, sources)
'''
LEXER = '''def code_mask(source):
    return source
def lex(source):
    return []
def edits(source, changes):
    return source
def members(source, host):
    return []
'''
EXTRACTION = '''def split(source):
    return []
def argnames(params):
    return ''
'''


class BaselineHostProjectionChecksTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='pfc-host-projection-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.manifest = {
            'base': 'projection-reference',
            'hosts': {'GameView': baseline.FAILURE_SOURCE,
                      'BoardView': 'Assets/Scripts/MainGame/Runtime/BoardView.cs',
                      'GamePanel': 'Assets/Scripts/MainGame/UI/GamePanel.cs'},
            'contracts': {'path': 'Assets/Scripts/MainGame/Runtime/Composition/Contracts.cs'},
            'modules': [{'path': 'Assets/Scripts/MainGame/UI/Composition/GamePanelSessionRefresh.cs'}]
                       + [{'path': f'Assets/Scripts/MainGame/Runtime/Composition/Module{i}.cs'} for i in range(35)],
            'phase2': {'registry': {}},
        }
        self.sources = set(self.manifest['hosts'].values()) | {self.manifest['contracts']['path']}
        self.sources |= {row['path'] for row in self.manifest['modules']}
        tools = {baseline.SCANNER: SCANNER, baseline.MANIFEST: json.dumps(self.manifest),
                 baseline.LEXER: LEXER, baseline.EXTRACTION: EXTRACTION}
        pins = {p: hashlib.sha256(value.encode()).hexdigest() for p, value in tools.items()}
        patcher = mock.patch.object(baseline, 'TRUSTED_INPUTS', pins)
        patcher.start()
        self.addCleanup(patcher.stop)
        for path, content in tools.items():
            self.write(path, content)
        for path in self.sources:
            self.write(path, 'existing historically changed source\n')
        for args in [('init', '-q'), ('config', 'user.name', 'Fixture'),
                     ('config', 'user.email', 'fixture@example.invalid'), ('add', '.'),
                     ('commit', '-qm', 'pre-task inputs'), ('tag', 'projection-reference')]:
            self.git(*args)
        head = self.git('rev-parse', 'HEAD').strip()
        self.task = {'id': 'usfb-fixture', 'title': 'US FB model choice', 'worktree': {'path': str(self.root)},
                     'plan': {'approved': True, 'markdown': f'---\nbaseline_commit: {head}\n---\nIndependent historical failures retain their evidence.',
                              'result': {'delivery_kind': 'implementation', 'scope': ['US FB model choice']}},
                     'execution': {'roundChangedFiles': [], 'taskMixedChangedFiles': []}}
        self.rules = [{'id': name, 'statement': 'Keep existing gameplay hosts', 'applies_to': ['US FB'],
                       'excludes': ['unrelated refactors'], 'expected_behavior': 'Add external policy owner',
                       'source': 'Approved fixture requirement'} for name in ('USFB-11', 'USFB-13')]
        self.bindings = [{'check_id': 'USFB-C-BUSINESS', 'scope': 'Actual model behavior', 'required': True,
                          'phase': 'implementation', 'rule_ids': ['USFB-13'], 'pass_criteria': 'Business assertions pass'}]
        self.bind_contract()
        self.check = {'check_id': baseline.CHECK_ID, 'scope': baseline.SCOPE, 'status': 'failed',
                      'command': 'env ' + baseline._COMMAND_ENV + ' python3 -B ' + baseline.SCANNER,
                      'result': 'Original audit stopped at GameView'}
        self.business = {'check_id': 'USFB-C-BUSINESS', 'scope': 'Actual model behavior', 'status': 'failed',
                         'command': 'python3 verify_business.py', 'result': 'Unresolved actual business failure'}
        self.result = {'verification': [self.check, self.business], 'changed_files': []}
        self.context = {'worktree': str(self.root), 'head': head, 'code_digest': 'fixture-code',
                        'plan_digest': 'fixture-plan', 'attachment_digest': ''}

    def write(self, path, content):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, text=True, stderr=subprocess.PIPE)

    def bind_contract(self):
        self.task.pop('ruleContract', None)
        task_rules.update_from_discussion(self.task, {'rule_contract': {'rules': self.rules, 'checks': self.bindings}}, 'fixture-time')
        task_rules.confirm(self.task, 'fixture-time')
        self.task['plan']['ruleContractDigest'] = task_rules.current_digest(self.task)

    def classify(self):
        return baseline.classify(self.task, self.result, self.context)

    def merged_fixture(self, paths=None, *, local_edit=False, resolution=None):
        """Real DAG: task commits on first parent, independent feature on second."""
        paths = sorted(paths or baseline._MERGED_INPUTS)
        start = self.context['head']
        self.git('checkout', '-qb', 'incoming', start)
        for path in paths:
            self.write(path, 'existing historically changed source\nexternal feature addition\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'independent incoming feature')
        incoming = self.git('rev-parse', 'HEAD').strip()
        self.git('checkout', '-qb', 'task', start)
        self.write('task-only.txt', 'task implementation')
        self.git('add', '.')
        self.git('commit', '-qm', 'task-owned feature')
        if local_edit:
            self.write(paths[0], 'task-owned edit before merge\n')
            self.git('add', '.')
            self.git('commit', '-qm', 'local protected input change')
        # Use commit-tree to represent explicit merge results without asking
        # Git's conflict resolver to choose an outcome for the fixture.
        first = self.git('rev-parse', 'HEAD').strip()
        self.git('read-tree', incoming)
        if resolution:
            self.write(paths[0], resolution)
            self.git('add', paths[0])
        tree = self.git('write-tree').strip()
        merged = self.git('commit-tree', tree, '-p', first, '-p', incoming, '-m', 'merge fixture').strip()
        self.git('reset', '--hard', merged)
        self.context['head'] = merged
        return start, first, incoming, merged

    def test_original_failure_is_notice_but_unrelated_business_failure_stays_blocking(self):
        original = copy.deepcopy(self.result)
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(self.result, original)
        self.assertEqual(assessment['observations']['current'], assessment['observations']['task_start'])
        self.assertTrue(baseline.matches(self.check, assessment, self.context))
        self.assertTrue(baseline.current_inputs_match(assessment, self.root))
        self.assertTrue(any('未执行' in text for text in assessment['evidence']))
        with mock.patch.dict(check_results._ASSESSORS, {baseline.KIND: baseline}):
            projection = check_results.build(self.task, self.result, self.context, assessments=[assessment])
        rows = {row['check_id']: row for row in projection['items']}
        self.assertEqual((rows[baseline.CHECK_ID]['status'], rows[baseline.CHECK_ID]['route']), ('failed', 'notice'))
        self.assertEqual(rows[self.business['check_id']]['route'], 'blocking')

    def test_every_source_or_scanner_delta_is_rejected_before_running(self):
        for path in sorted(self.sources | set(baseline.TRUSTED_INPUTS)):
            with self.subTest(path=path):
                original = (self.root / path).read_text()
                self.write(path, original + '\n// task change')
                with mock.patch.object(baseline, '_observe') as observe:
                    self.assertIsNone(self.classify())
                    observe.assert_not_called()
                self.write(path, original)

    def test_committed_task_delta_is_rejected_even_when_head_and_current_match(self):
        self.write(sorted(self.sources)[-1], 'newly committed task change')
        self.git('add', '.')
        self.git('commit', '-qm', 'task delta')
        self.context['head'] = self.git('rev-parse', 'HEAD').strip()
        with mock.patch.object(baseline, '_observe') as observe:
            self.assertIsNone(self.classify())
            observe.assert_not_called()

    def test_exact_second_parent_inheritance_preserves_failed_notice(self):
        start, first, incoming, merged = self.merged_fixture()
        original = copy.deepcopy(self.result)
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(self.result, original)
        merge = assessment['inheritance']['merges'][0]
        self.assertEqual((merge['commit'], merge['first_parent'], merge['incoming_parent'], merge['merge_base']),
                         (merged, first, incoming, start))
        self.assertEqual(set(merge['paths']), baseline._MERGED_INPUTS)
        self.assertEqual(assessment['observations']['current']['error'], baseline.KNOWN_FAILURE)
        self.assertNotEqual(assessment['observations']['current']['host_lines'],
                            assessment['observations']['task_start']['host_lines'])
        self.assertTrue(baseline.current_inputs_match(assessment, self.root))
        with mock.patch.dict(check_results._ASSESSORS, {baseline.KIND: baseline}):
            result = check_results.build(self.task, self.result, self.context, assessments=[assessment])
        rows = {row['check_id']: row for row in result['items']}
        self.assertEqual((rows[baseline.CHECK_ID]['status'], rows[baseline.CHECK_ID]['route']), ('failed', 'notice'))
        self.assertEqual(rows[self.business['check_id']]['route'], 'blocking')

    def test_incoming_first_error_or_other_protected_path_is_not_exempt(self):
        self.merged_fixture([baseline.FAILURE_SOURCE])
        self.assertIsNone(self.classify())

    def test_task_edit_then_merge_cannot_be_hidden_by_copying_incoming_blob(self):
        self.merged_fixture(local_edit=True)
        self.assertIsNone(self.classify())

    def test_merge_resolution_different_from_incoming_is_rejected(self):
        self.merged_fixture(resolution='manually changed merge result\n')
        self.assertIsNone(self.classify())

    def test_later_task_commit_and_revert_are_not_hidden_by_endpoint_match(self):
        self.merged_fixture()
        path = sorted(baseline._MERGED_INPUTS)[0]
        inherited = (self.root / path).read_text()
        self.write(path, 'task edit\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'local edit')
        self.write(path, inherited)
        self.git('add', '.')
        self.git('commit', '-qm', 'local revert')
        self.context['head'] = self.git('rev-parse', 'HEAD').strip()
        self.assertIsNone(self.classify())

    def test_task_declared_ownership_blocks_merge_exemption(self):
        self.merged_fixture()
        for field in ('taskChangedFiles', 'roundChangedFiles', 'taskMixedChangedFiles', 'taskUnattributedChangedFiles'):
            with self.subTest(field=field):
                self.task['execution'][field] = [sorted(baseline._MERGED_INPUTS)[0]]
                self.assertIsNone(self.classify())
                self.task['execution'][field] = []

    def test_incoming_executable_mode_is_rejected(self):
        self.merged_fixture()
        path = sorted(baseline._MERGED_INPUTS)[0]
        self.git('update-index', '--chmod=+x', path)
        self.git('commit', '-qm', 'executable input')
        self.context['head'] = self.git('rev-parse', 'HEAD').strip()
        self.assertIsNone(self.classify())

    def test_worktree_mode_change_invalidates_assessment_even_if_git_ignores_it(self):
        self.merged_fixture()
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.git('config', 'core.filemode', 'false')
        path = self.root / sorted(baseline._MERGED_INPUTS)[0]
        path.chmod(path.stat().st_mode | 0o111)
        self.assertFalse(baseline.current_inputs_match(assessment, self.root))
        self.assertIsNone(self.classify())

    def test_git_replace_cannot_substitute_a_different_merge_snapshot(self):
        _, first, incoming, merged = self.merged_fixture()
        original = self.classify()
        self.assertIsNotNone(original)
        path = sorted(baseline._MERGED_INPUTS)[0]
        self.write(path, 'replacement commit source\n')
        self.git('add', path)
        tree = self.git('write-tree').strip()
        replacement = self.git('commit-tree', tree, '-p', first, '-p', incoming, '-m', 'replacement').strip()
        self.git('replace', merged, replacement)
        self.git('reset', '--hard', merged)
        self.assertEqual((self.root / path).read_text(), 'replacement commit source\n')
        self.assertIsNone(self.classify())
        self.assertFalse(baseline.current_inputs_match(original, self.root))

    def test_staged_delta_is_rejected_when_working_file_is_restored(self):
        path = sorted(self.sources)[-1]
        original = (self.root / path).read_text()
        self.write(path, 'staged different content')
        self.git('add', path)
        self.write(path, original)
        self.assertIsNone(self.classify())

    def test_reported_failed_command_or_scope_cannot_select_an_arbitrary_runner(self):
        for key, value in [('command', 'python3 ' + baseline.SCANNER + '; touch injected'),
                           ('command', 'env PYTHONPATH=/untrusted python3 ' + baseline.SCANNER),
                           ('scope', 'different scope'), ('check_id', 'unrelated'), ('status', 'passed')]:
            with self.subTest(key=key, value=value):
                original = self.check[key]
                self.check[key] = value
                self.assertIsNone(self.classify())
                self.check[key] = original

    def test_required_suite_and_explicit_repair_scope_cannot_be_reclassified(self):
        self.bindings.append({**self.bindings[0], 'check_id': baseline.CHECK_ID, 'scope': baseline.SCOPE})
        self.bind_contract()
        self.assertIsNone(self.classify())
        self.bindings.pop()
        self.bind_contract()
        self.task['plan']['result']['scope'] = ['修复宿主固定投影检查']
        self.assertIsNone(self.classify())

    def test_explicit_and_negative_projection_obligations_remain_distinct(self):
        for value in ['修正宿主投影失败', '固定投影检查需要零错误', '确保固定投影检查通过',
                      '不修改宿主投影，要求固定投影检查通过', '固定投影无需修复但需要零错误',
                      '宿主投影检查，必须修复', '固定投影检查，必须通过',
                      '所有检查必须通过']:
            with self.subTest(required=value):
                self.assertTrue(baseline._requires_repair(value))
                self.task['plan']['result']['scope'] = [value]
                with mock.patch.object(baseline, '_observe') as observe:
                    self.assertIsNone(self.classify())
                    observe.assert_not_called()
        for value in ['不修改宿主投影，要求业务完成', '固定投影无需修复',
                      '不要求固定投影检查通过', '只记录宿主投影历史失败',
                      '固定投影未通过，完成其他业务检查', '固定投影历史失败。必须完成业务检查']:
            with self.subTest(not_required=value):
                self.assertFalse(baseline._requires_repair(value))

    def test_missing_conflicting_or_unapproved_task_baseline_fails_closed(self):
        original = self.task['plan']['markdown']
        for body in ['# no baseline', original + '\n---\nbaseline_commit: bad\n---']:
            # The first body has no front matter; conflicting saved copies
            # cannot be substituted by a mutable worktree Plan either.
            self.task['plan']['markdown'] = body
            self.task['plan']['result']['markdown'] = original + '\ncontradiction'
            self.assertIsNone(self.classify())
        self.task['plan'].pop('markdown')
        self.task['plan']['result'].pop('markdown')
        self.assertIsNone(self.classify())
        self.task['plan'].update(markdown=original, approved=False)
        self.assertIsNone(self.classify())

    def test_unknown_observation_or_later_assertion_cannot_be_adopted(self):
        for observation in ({'complete': True}, {'complete': False, 'error': 'different first error'},
                            {'complete': False, 'error': baseline.KNOWN_FAILURE, 'frames': ['verify_access', 'check']}):
            with self.subTest(observation=observation), mock.patch.object(baseline, '_observe', return_value={
                    label: observation for label in ('current', 'head', 'task_start')}):
                self.assertIsNone(self.classify())

    def test_changed_inputs_and_context_invalidate_cached_assessment(self):
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertFalse(baseline.matches(self.check, assessment, {**self.context, 'plan_digest': 'new-plan'}))
        self.write(sorted(self.sources)[-1], 'subsequent source change')
        self.assertFalse(baseline.current_inputs_match(assessment, self.root))

    def test_source_changes_during_observation_are_rejected(self):
        observe = baseline._observe
        def change_after(*args):
            result = observe(*args)
            self.write(sorted(self.sources)[-1], 'concurrent edit')
            return result
        with mock.patch.object(baseline, '_observe', side_effect=change_after):
            self.assertIsNone(self.classify())


if __name__ == '__main__':
    unittest.main()
