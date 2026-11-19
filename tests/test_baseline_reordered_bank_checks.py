from __future__ import annotations

import copy
import hashlib
import unittest
from unittest import mock

import baseline_reordered_bank_checks as baseline
import check_results
import test_baseline_ab_split_checks as common


SCANNER = r'''def body(text, signature):
    return text
def enrollment(source):
    for index in range(98):
        assert source != 'broken enrollment'
    return 90
def contracts():
    shared = read(AB + 'ABTestMgr.Pawdoku.Shared.cs')
    count = enrollment(shared)
    lifecycle = read(AB + 'ABTestMgr.Pawdoku.cs')
    assert lifecycle.count('TEST_LevelBank_Reorder_Event();') == 1
    new = body(lifecycle, 'void GroupNewUserABTest(')
    assert 'TEST_LevelBank_Reorder_Event();' in new
    assert re.findall(r'\b(TEST_\w+_Event)\(', new)[-3:] == [
        KEY + '_Event', 'TEST_TiredLevel2_Event', 'TEST_ItemRVicon_Event']
    raise AssertionError('Later assertions must never be claimed as passed')
'''


class BaselineReorderedBankChecksTests(unittest.TestCase):
    write = common.BaselineAbSplitChecksTests.write
    git = common.BaselineAbSplitChecksTests.git
    bind_contract = common.BaselineAbSplitChecksTests.bind_contract

    def setUp(self):
        common.BaselineAbSplitChecksTests.setUp(self)
        self.write(baseline.SCANNER, SCANNER)
        self.write(baseline.FAILURE_SOURCE, '\n'.join(name + '();' for name in baseline._TAIL))
        self.write(baseline.AB + 'ABTestMgr.Pawdoku.Shared.cs', 'valid enrollment')
        for path in baseline.PROTECTED:
            self.write(path, 'unchanged later input')
        self.write(baseline.BANK + '/fixture.json', '{}')
        self.write(baseline.BANK + '/fixture.json.meta', 'unchanged metadata')
        self.git('add', '.')
        self.git('commit', '-qm', 'fixed bank fixture')
        self.context['head'] = self.git('rev-parse', 'HEAD').strip()
        patcher = mock.patch.object(baseline, 'TRUSTED_SCANNER_SHA256', {hashlib.sha256(SCANNER.encode()).hexdigest()})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.check = {'check_id': baseline.CHECK_ID, 'scope': baseline.SCOPE, 'status': 'failed',
                      'command': 'python3 -B ' + baseline.SCANNER, 'result': 'Original terminal-three failure'}
        self.result = {'verification': [self.check, self.business_check], 'changed_files': []}

    def classify(self):
        return baseline.classify(self.task, self.result, self.context)

    def test_exact_historical_failure_is_observed_without_claiming_later_checks_pass(self):
        original = copy.deepcopy(self.result)
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(assessment['observations']['head'], assessment['observations']['current'])
        self.assertEqual(assessment['observations']['current']['passed_assertions'], 100)
        self.assertTrue(baseline.matches(self.check, assessment, self.context))
        self.assertTrue(baseline.current_inputs_match(assessment, self.root))
        self.assertFalse(baseline.matches(self.business_check, assessment, self.context))
        self.assertEqual(self.result, original)
        self.assertTrue(any('未执行' in row for row in assessment['evidence']))
        contract = check_results.build(self.task, self.result, self.context, assessments=[assessment])
        rows = {row['check_id']: row for row in contract['items']}
        self.assertEqual((rows[baseline.CHECK_ID]['route'], rows[baseline.CHECK_ID]['status']), ('notice', 'failed'))
        self.assertEqual(rows[self.business_check['check_id']]['route'], 'blocking')

    def test_later_unexecuted_input_changes_block_even_with_same_first_failure(self):
        for path in (*baseline.PROTECTED, baseline.BANK + '/fixture.json', baseline.BANK + '/fixture.json.meta'):
            with self.subTest(path=path):
                original = (self.root / path).read_bytes()
                self.write(path, 'unreviewed current change')
                with mock.patch.object(baseline, '_observe') as observe:
                    self.assertIsNone(self.classify())
                    observe.assert_not_called()
                (self.root / path).write_bytes(original)

    def test_unknown_earlier_head_failure_is_not_the_terminal_assertion(self):
        self.write(baseline.AB + 'ABTestMgr.Pawdoku.Shared.cs', 'broken enrollment')
        self.git('add', '.')
        self.git('commit', '-qm', 'different failure')
        self.context['head'] = self.git('rev-parse', 'HEAD').strip()
        self.assertIsNone(self.classify())

    def test_removed_duplicate_reordered_or_unknown_append_are_not_known_baseline(self):
        original = (self.root / baseline.FAILURE_SOURCE).read_text()
        for content in (original.replace(baseline._TAIL[0] + '();', ''),
                        original + '\n' + baseline._TAIL[0] + '();',
                        original.replace(baseline._TAIL[0], 'SWAP').replace(baseline._TAIL[1], baseline._TAIL[0]).replace('SWAP', baseline._TAIL[1]),
                        original + '\nTEST_Unknown_Event();'):
            with self.subTest(content=content):
                self.write(baseline.FAILURE_SOURCE, content)
                self.git('add', '.')
                self.git('commit', '-qm', 'different ordering')
                self.context['head'] = self.git('rev-parse', 'HEAD').strip()
                self.assertIsNone(self.classify())

    def test_untrusted_or_changed_scanner_is_never_executed(self):
        self.write(baseline.SCANNER, "raise RuntimeError('must not run')")
        with mock.patch.object(baseline, '_observe') as observe:
            self.assertIsNone(self.classify())
            self.git('add', baseline.SCANNER)
            self.git('commit', '-qm', 'unreviewed scanner')
            self.context['head'] = self.git('rev-parse', 'HEAD').strip()
            self.assertIsNone(self.classify())
            observe.assert_not_called()

    def test_exact_required_contract_or_explicit_bank_scope_prevents_observation(self):
        self.bindings.append({**self.bindings[0], 'check_id': baseline.CHECK_ID, 'scope': baseline.SCOPE})
        self.bind_contract()
        self.assertIsNone(self.classify())
        self.bindings.pop()
        self.bind_contract()
        self.task['plan']['result']['scope'].append('修复重排题库完整检查')
        self.assertIsNone(self.classify())
        self.task['plan']['result']['scope'].pop()
        self.task['plan']['markdown'] += '\n## 验收\n必须通过 verify_reordered_level_bank 全套检查。\n'
        self.assertTrue(baseline.scope_requires_reordered_bank(self.task))

    def test_current_round_or_mixed_input_is_not_historical(self):
        for field in ('roundChangedFiles', 'taskMixedChangedFiles'):
            with mock.patch.dict(self.task['execution'], {field: [baseline.FAILURE_SOURCE]}):
                self.assertIsNone(self.classify())
        self.result['changed_files'] = [baseline.PROTECTED[0]]
        self.assertIsNone(self.classify())

    def test_upgrade_identity_obligation_and_old_failure_report_are_not_full_suite_success(self):
        self.task['plan']['markdown'] += '''\n## 验收\n
| R3 题库与 Tired：ReorderedLevelBankPolicy/TiredLevelBank | 237与437身份必须精确匹配资源键及正整数ID，不能只认关号 |
- `verify_reordered_level_bank.py` **exit1**，旧断言要求特定实验仍是末尾三项；未修改检查器。
'''
        self.assertFalse(baseline.scope_requires_reordered_bank(self.task))
        self.assertIsNotNone(self.classify())
        self.task['plan']['markdown'] += '\n必须修复 verify_reordered_level_bank.py 并通过完整检查。\n'
        self.assertTrue(baseline.scope_requires_reordered_bank(self.task))

    def test_explicit_english_full_suite_obligation_blocks_cached_scope(self):
        original = self.task['plan']['markdown']
        obligation = 'verify_reordered_level_bank must pass all checks.'
        self.task['plan']['markdown'] += '\n## Acceptance\n' + obligation + '\n'
        self.assertTrue(baseline.scope_requires_reordered_bank(self.task))
        self.assertIsNone(self.classify())
        self.task['plan']['markdown'] = original
        self.task['userInputHistory'] = [{'role': 'user', 'note': obligation}]
        self.assertIsNone(self.classify())
        self.assertTrue(baseline._requires_full_bank_check('Required: run verify_reordered_level_bank completely'))

    def test_complete_input_manifest_and_basis_expire_cached_observation(self):
        assessment = self.classify()
        self.assertFalse(baseline.matches({**self.check, 'result': 'changed'}, assessment, self.context))
        self.assertFalse(baseline.matches(self.check, assessment, {**self.context, 'plan_digest': 'changed'}))
        self.write(baseline.BANK + '/new.json', '{}')
        self.assertFalse(baseline.current_inputs_match(assessment, self.root))
        self.assertIsNone(self.classify())

    def test_commands_and_symlinks_fail_closed(self):
        for change in ({'command': self.check['command'] + ' ; touch marker'}, {'command': self.check['command'] + ' --source elsewhere'},
                       {'scope': 'other'}, {'check_id': 'other'}, {'status': 'passed'}, {'spec': {}}):
            with mock.patch.dict(self.check, change):
                self.assertIsNone(self.classify())
        path = self.root / baseline.PROTECTED[0]
        path.unlink()
        path.symlink_to(self.root / baseline.PROTECTED[1])
        self.assertIsNone(self.classify())
        self.assertFalse((self.root / 'marker').exists())

    def test_edits_during_observation_expire_assessment(self):
        original = baseline._observe
        def changed(*args):
            result = original(*args)
            self.write(baseline.PROTECTED[0], 'changed during observer')
            return result
        with mock.patch.object(baseline, '_observe', side_effect=changed):
            self.assertIsNone(self.classify())

    def test_extracted_predicates_cannot_call_or_access_python_objects(self):
        source = SCANNER.replace("assert source != 'broken enrollment'", "assert eval(source, {}, {})")
        self.write(baseline.SCANNER, source)
        self.write(baseline.AB + 'ABTestMgr.Pawdoku.Shared.cs', "().__class__.__base__.__subclasses__()")
        self.git('add', '.')
        self.git('commit', '-qm', 'unsafe extracted predicate fixture')
        self.context['head'] = self.git('rev-parse', 'HEAD').strip()
        with mock.patch.object(baseline, 'TRUSTED_SCANNER_SHA256', {hashlib.sha256(source.encode()).hexdigest()}):
            self.assertIsNone(self.classify())


if __name__ == '__main__':
    unittest.main()
