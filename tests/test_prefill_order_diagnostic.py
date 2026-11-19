"""Read-only diagnosis of a pinned checker's obsolete absolute-last rule.

All Git commits and edits are temporary fixtures. No live task or Unity runs.
"""
from __future__ import annotations

import ast
import copy
import hashlib
import json
import unittest
from unittest import mock

import baseline_ending_checks as baseline
import test_baseline_ending_checks as fixtures


AB_PATH = 'Assets/Scripts/GameFoundation/ABTest/ABTestMgr.Pawdoku.cs'
EVENTS = 'Assets/Scripts/MainGame/Analytics/PawdokuEvents.cs'
CALL = 'TEST_V118_Prefill_Event();'
INCOMING = '''void GroupNewUserABTest() {
#if UNITY_IOS || UNITY_ANDROID
TEST_ClearSavedLevel_Event();
TEST_Hint_V115_Event();
#endif
}
'''


class PrefillOrderDiagnosticTests(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.BaselineEndingChecksTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fixture = fixture
        self.root = fixture.root
        fixture.write(AB_PATH, INCOMING)
        fixture.git('add', AB_PATH)
        fixture.git('commit', '-qm', 'incoming AB fixture')
        incoming = fixture.git('rev-parse', 'HEAD').strip()
        approved = INCOMING.replace('\n}', '\n            ' + CALL + '\n}')
        self.approved_ab = approved
        fixture.write(AB_PATH, approved)
        fixture.git('add', AB_PATH)
        fixture.git('commit', '-qm', 'approved Prefill fixture')
        accepted = fixture.git('rev-parse', 'HEAD').strip()
        fixture.context['head'] = accepted
        self.current_ab = approved.replace(CALL, CALL + '\nTEST_FAQ_Event();\nTEST_Revive_Event();')
        fixture.write(AB_PATH, self.current_ab)
        self.baseline_refs = ((incoming, AB_PATH), (accepted, AB_PATH))
        fixture.patch('_PREFILL_ORDER_CONTRACT', baseline._PREFILL_ORDER_CONTRACT.replace(baseline.PREFILL_APPROVED_BASE, accepted))
        source = f'''from pathlib import Path
import re, subprocess
ROOT = Path(__file__).resolve().parents[1]
AB = 'Assets/Scripts/GameFoundation/ABTest/'
AB_BASELINE = {incoming!r}
def baseline(path, revision):
    return subprocess.check_output(['git','show',revision+':'+path],cwd=ROOT,text=True)
def body(source, signature):
    start = source.index('{{', source.index(signature))
    depth, end = 1, start + 1
    while depth:
        depth += (source[end] == '{{') - (source[end] == '}}')
        end += 1
    return source[start+1:end-1]
def norm(source):
    return re.sub(r'\\s+', '', re.sub(r'//[^\\n]*', '', source))
ab = (ROOT / {AB_PATH!r}).read_text()
assert (ROOT / {baseline.PREFILL_OWNER!r}).read_text() == 'prefill feature'
'''
        # Pin the original failure to the same assertion site as the reviewed
        # production checker, rather than accepting any empty AssertionError.
        old = baseline._PREFILL_ORDER_OLD.lstrip('\n')
        assertion_line = next(node.lineno for node in ast.walk(ast.parse(old))
                              if isinstance(node, ast.Assert))
        source += '\n' * (81 - assertion_line - source.count('\n')) + old
        source += f'''
ab_contract(ab)
def first_ten_contract(value):
    assert value == 'valid'
def reached_contract(value):
    assert value == 'valid'
first_ten_contract('valid')
reached_contract('valid')
mutations = [
    (first_ten_contract, 'invalid'),
    {baseline._PREFILL_ORDER_OLD_MUTATION},
    (reached_contract, 'invalid'),
]
for validate, bad in mutations:
    try:
        validate(bad)
    except AssertionError:
        continue
    raise AssertionError('validator accepted intentional regression')
assert (ROOT / {EVENTS!r}).read_text() == 'valid', 'new post-order business failure'
'''
        self.source = source
        self.pin(source)
        first = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Assert)
                     and ast.unparse(node.test) == "calls[-1] == 'TEST_V118_Prefill_Event'")
        self.assertEqual(first.lineno, 81)

    def pin(self, source):
        fixture = self.fixture
        fixture.write(baseline.PREFILL, source)
        digest = hashlib.sha256(source.encode()).hexdigest()
        fixture.patch('PREFILL_ORDER_SHA256', digest)
        fixture.patch('TRUSTED_PREFILL_SHA256', {digest})
        fixture.patch('PREFILL_EXTRA_BASELINES', {digest: self.baseline_refs})
        fixture.task['execution']['taskChangedFileFingerprints'][baseline.PREFILL] = fixture.fingerprint(baseline.PREFILL)

    def observe_diagnostic(self, source=None):
        raw = (self.source if source is None else source).encode()
        return baseline._observe(self.root, baseline.PREFILL, baseline._prefill_order_source(raw),
                                 baseline._manifest(self.root), False, prefill_order='diagnostic')

    def test_appended_experiments_recover_scoped_check_without_erasing_raw_failures(self):
        before = copy.deepcopy((self.fixture.task, self.fixture.result))
        git_before = self.fixture.git('status', '--porcelain=v1')
        assessment = self.fixture.classify()
        self.assertIsNotNone(assessment)
        observed = assessment['observations']
        self.assertEqual(observed['prefill_original']['error'], {'type': 'AssertionError', 'message': '', 'line': 81})
        self.assertEqual(observed['prefill_original']['exit_code'], 1)
        self.assertEqual(observed['prefill'], {'complete': True, 'error': None, 'idle_failures': [], 'exit_code': 0})
        self.assertEqual(observed['diagnostic']['idle_failures'], list(baseline.IDLES))
        self.assertTrue(baseline.matches(self.fixture.check, assessment, self.fixture.context))
        self.assertTrue(baseline.current_inputs_match(assessment, self.root))
        self.assertEqual((self.fixture.task, self.fixture.result), before)
        self.assertEqual(self.fixture.git('status', '--porcelain=v1'), git_before)

    def test_missing_duplicate_moved_prefill_prior_draws_and_macro_changes_fail(self):
        changes = (
            self.current_ab.replace(CALL, ''),
            self.current_ab.replace(CALL, CALL + CALL),
            self.current_ab.replace(CALL, CALL + 'TEST_V118_Prefill_Event/**/();'),
            self.current_ab + '\nvoid OtherOwner() { TEST_V118_Prefill_Event(); }',
            self.current_ab.replace(CALL, '').replace('TEST_ClearSavedLevel_Event();', CALL + 'TEST_ClearSavedLevel_Event();'),
            self.current_ab.replace('TEST_ClearSavedLevel_Event();', ''),
            self.current_ab.replace('TEST_ClearSavedLevel_Event();', 'TEST_SWAP_TMP();').replace('TEST_Hint_V115_Event();', 'TEST_ClearSavedLevel_Event();').replace('TEST_SWAP_TMP();', 'TEST_Hint_V115_Event();'),
            self.current_ab.replace('#if UNITY_IOS || UNITY_ANDROID', '#if UNITY_ANDROID'),
        )
        for changed in changes:
            with self.subTest(changed=changed):
                self.fixture.write(AB_PATH, changed)
                observed = self.observe_diagnostic()
                self.assertFalse(observed['complete'])
                self.assertEqual(observed['exit_code'], 1)
                self.assertIsNone(self.fixture.classify())

    def test_other_preceding_failure_cannot_be_misidentified_as_last_position(self):
        self.fixture.write(baseline.PREFILL_OWNER, 'broken')
        self.fixture.task['execution']['taskChangedFileFingerprints'][baseline.PREFILL_OWNER] = self.fixture.fingerprint(baseline.PREFILL_OWNER)
        self.assertIsNone(self.fixture.classify())

    def test_same_reviewed_checker_before_any_later_append_still_succeeds(self):
        self.fixture.write(AB_PATH, self.approved_ab)
        assessment = self.fixture.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(assessment['observations']['prefill_original']['exit_code'], 0)
        self.assertEqual(assessment['observations']['prefill']['exit_code'], 0)

    def test_later_business_assertions_and_unvisited_sites_still_block(self):
        self.fixture.write(EVENTS, 'new failure')
        self.assertIsNone(self.fixture.classify())
        self.fixture.write(EVENTS, 'valid')
        source = self.source + '\nif False:\n    assert False, "unvisited real contract"\n'
        self.pin(source)
        observed = self.observe_diagnostic(source)
        self.assertEqual(observed['error']['type'], 'ValueError')
        self.assertIn('every required', observed['error']['message'])
        self.assertIsNone(self.fixture.classify())

    def test_both_exact_historical_baselines_and_events_are_bound(self):
        manifest = baseline._manifest(self.root)
        for revision, path in self.baseline_refs:
            self.assertIn(json.dumps(['git', 'show', revision + ':' + path]), manifest['commands'])
        assessment = self.fixture.classify()
        self.assertIsNotNone(assessment)
        self.fixture.write(EVENTS, 'new analytics source')
        self.assertFalse(baseline.current_inputs_match(assessment, self.root))
        self.fixture.write(EVENTS, 'valid')
        for missing in self.baseline_refs:
            digest = hashlib.sha256(self.source.encode()).hexdigest()
            with self.subTest(missing=missing), mock.patch.object(baseline, 'PREFILL_EXTRA_BASELINES',
                    {digest: tuple(ref for ref in self.baseline_refs if ref != missing)}):
                self.assertFalse(baseline.current_inputs_match(assessment, self.root))
                self.assertIsNone(self.fixture.classify())

    def test_unknown_bytes_or_changed_contract_never_gain_diagnostic(self):
        with self.assertRaises(ValueError):
            baseline._prefill_order_source((self.source + '\n# unknown revision').encode())
        bad = self.source.replace("calls[-1] == 'TEST_V118_Prefill_Event'", 'True')
        self.pin(bad)
        with self.assertRaisesRegex(ValueError, 'contract changed'):
            baseline._prefill_order_source(bad.encode())

    def test_all_other_business_statements_and_negative_examples_are_unchanged(self):
        original = ast.parse(self.source)
        diagnostic = ast.parse(baseline._prefill_order_source(self.source.encode()))
        def unaffected(tree):
            return [ast.dump(node, include_attributes=False) for node in tree.body
                    if not (isinstance(node, ast.FunctionDef) and node.name == 'ab_contract')
                    and not (isinstance(node, ast.Assign) and any(isinstance(target, ast.Name)
                             and target.id == 'mutations' for target in node.targets))]
        self.assertEqual(unaffected(original), unaffected(diagnostic))
        def mutations(tree):
            return next(node.value.elts for node in tree.body if isinstance(node, ast.Assign)
                        and any(isinstance(target, ast.Name) and target.id == 'mutations' for target in node.targets))
        old, new = mutations(original), mutations(diagnostic)
        self.assertEqual(len(new), 9)
        for before, after in ((old[0], new[0]), (old[-1], new[-1])):
            self.assertEqual(ast.dump(before, include_attributes=False), ast.dump(after, include_attributes=False))

    def test_diagnostic_revision_invalidates_previous_assessment(self):
        assessment = self.fixture.classify()
        self.assertIsNotNone(assessment)
        with mock.patch.object(baseline, '_PREFILL_ORDER_CONTRACT', baseline._PREFILL_ORDER_CONTRACT + '\n# changed diagnostic'):
            self.assertFalse(baseline.current_inputs_match(assessment, self.root))
            self.assertFalse(baseline.matches(self.fixture.check, assessment, self.fixture.context))


if __name__ == '__main__':
    unittest.main()
