import copy
import unittest

import blocker_recovery
import manual_cases
import test_controller


class PendingCaseVersionsTests(unittest.TestCase):
    def setUp(self):
        self.context = {key: key + '-current' for key in ('worktree', 'source_revision', 'plan_revision',
                        'rule_contract_digest', 'reuse_context_revision')}
        self.issue = {'id': 'compile-error', 'status': 'pending_verification', 'finding': '编译错误待复验',
                      'next_action': '重新编译并保留 Console 日志', 'evidence':['静态调用已修复；未运行编译，仍需人工复验']}

    def generated(self, **changes):
        return blocker_recovery.pending_manual_cases([{**self.issue, **changes}], [])

    def test_one_card_preserves_both_instructions_and_invalidates_checked_version(self):
        first, history = manual_cases.merge_generated_pending([], self.generated(), context=self.context)
        second, history = manual_cases.merge_generated_pending(first,
            self.generated(finding='双端编译仍待复验', next_action='分别验证 iOS 和 Android 并记录平台'),
            context=self.context, history=history)
        self.assertEqual(len(second), 1)
        self.assertIn('Console 日志', second[0]['steps'][0])
        self.assertIn('iOS 和 Android', second[0]['steps'][1])
        self.assertTrue(second[0]['required'])
        self.assertEqual(second[0]['priority'], 'P0')
        self.assertNotEqual(manual_cases.content_version(first[0]), manual_cases.content_version(second[0]))
        self.assertTrue(any(row['case'] == first[0] for row in history))
        self.assertEqual(test_controller.server.remap_manual_verification_checks(first, [True], second, []), [False])

    def test_repeating_same_update_is_idempotent(self):
        first, history = manual_cases.merge_generated_pending([], self.generated(), context=self.context)
        second, next_history = manual_cases.merge_generated_pending(first, self.generated(), context=self.context, history=history)
        self.assertEqual((second, next_history), (first, history))

    def test_different_issue_or_any_bound_input_keeps_separate_obligations(self):
        first, _ = manual_cases.merge_generated_pending([], self.generated(), context=self.context)
        for key in self.context:
            with self.subTest(key=key):
                second, _ = manual_cases.merge_generated_pending(first, self.generated(), context={**self.context,key:'changed'})
                self.assertEqual(len(second), 2)
        second, _ = manual_cases.merge_generated_pending(first, self.generated(id='another-error'), context=self.context)
        self.assertEqual(len(second), 2)

    def test_legacy_unknown_scope_is_not_rebound_to_current_source(self):
        legacy = self.generated()
        second, _ = manual_cases.merge_generated_pending(legacy, self.generated(), context=self.context)
        self.assertEqual(len(second), 2)
        self.assertIn(legacy[0], second)
        unbound, _ = manual_cases.merge_generated_pending(legacy, self.generated(next_action='new required action'), context={})
        self.assertEqual(len(unbound), 2)

    def test_changed_expectation_scope_or_explicit_identity_stays_separate(self):
        first, _ = manual_cases.merge_generated_pending([], self.generated(), context=self.context)
        for changes in ({'expected':'另外核对旧存档'}, {'precondition':'只针对 iOS'},
                        {'case_id':'explicit-case'}, {'unknown_scope':'returning users'}):
            with self.subTest(changes=changes):
                new=self.generated();new[0].update(changes)
                second,_=manual_cases.merge_generated_pending(first,new,context=self.context)
                self.assertEqual(len(second),2)
                self.assertEqual(second[0],first[0])

    def test_real_merge_path_preserves_failure_and_rejects_model_origin_marker(self):
        server=test_controller.server
        failed={'check_id':'compile','scope':'dual platform','status':'failed','check':'compile',
                'command':'compile','result':'CS1739','evidence':'console'}
        previous={'verification':[failed], 'manual_cases':[], 'issues':[]}
        first=server.merge_acceptance_fix_result(previous, {'issues':[self.issue], 'manual_cases':[]}, context=self.context)
        update={'issues':[{**self.issue,'next_action':'另外保留工作区与 HEAD'}], 'manual_cases':[]}
        second=server.merge_acceptance_fix_result(first,update,context=self.context)
        self.assertEqual(len(second['manual_cases']),1)
        self.assertEqual(second['verification'][0]['status'],'failed')
        forged=copy.deepcopy(first['manual_cases'][0]);forged['issue_id']='forged'
        third=server.merge_acceptance_fix_result(previous, {'manual_cases':[forged],'issues':[]},context=self.context)
        self.assertNotIn(manual_cases.PENDING_BINDING,third['manual_cases'][0])


if __name__=='__main__':
    unittest.main()
