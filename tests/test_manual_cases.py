from __future__ import annotations

import copy
import unittest

import manual_cases


def case(**changes):
    return {"title": "取消消费不会推进", "priority": "P0", "required": True,
            "precondition": "Android 新安装，游标为 0", "steps": ["选第 7 题", "取消并冷启动"],
            "expected": "只消费第 7 题且游标仍为 0", "log_filters": [],
            "expected_logs": [], "failure_signals": [], **changes}


def rule_case(**changes):
    rule = {"case_id": "rule-check-old-metadata-hash", "rule_check_id": "CHK-RECOVERY",
            "rule_check_scope": "Android / new_install / Parent-B", "rule_ids": ["R1"], **changes}
    rule.setdefault("title", "规则验收：" + rule["rule_check_id"])
    return case(**rule)


class ManualCasesTests(unittest.TestCase):
    def test_exact_duplicates_do_not_accumulate(self):
        original = case()
        merged, history = manual_cases.merge([original] * 3, [original] * 2)
        self.assertEqual(merged, [original])
        self.assertEqual(history, [])

    def test_stable_id_title_rewrite_preserves_both_versions(self):
        old = case(case_id="cancel-recovery")
        new = case(case_id="cancel-recovery", title="冷启动重放取消后的题库")
        merged, history = manual_cases.merge([old], [new])
        self.assertEqual(merged, [new, old])
        self.assertEqual(history[0]["case"], old)

    def test_stable_case_or_issue_id_cannot_erase_title_only_platform_scope(self):
        for binding in ({"case_id": "first-launch"}, {"issue_id": "first-launch"}):
            with self.subTest(binding=binding):
                old = case(**binding, title="Android首次启动", precondition="已安装",
                           steps=["启动游戏"], expected="进入首页")
                new = {**old, "title": "iOS首次启动"}
                merged, history = manual_cases.merge([old], [new])
                self.assertEqual(merged, [new, old])
                self.assertIn(old, [record["case"] for record in history])
                self.assertEqual(manual_cases.remap_checks([old], [True], merged), [False, True])

    def test_custom_rule_case_title_is_not_assumed_to_be_presentation(self):
        old = rule_case(title="Android首次启动")
        new = rule_case(title="iOS首次启动")
        merged, _ = manual_cases.merge([old], [new])
        self.assertEqual(merged, [new, old])
        self.assertEqual(manual_cases.remap_checks([old], [True], merged), [False, True])

    def test_anonymous_platform_or_cohort_in_title_preserves_both_obligations(self):
        for titles in (("iOS", "Android"), ("新用户", "回流用户"), ("Parent-A", "Parent-B")):
            with self.subTest(titles=titles):
                old = case(title=titles[0], precondition="已安装", steps=["启动游戏"], expected="进入首页")
                new = {**old, "title": titles[1]}
                merged, _ = manual_cases.merge([old], [new])
                self.assertEqual(merged, [new, old])
                self.assertEqual(manual_cases.remap_checks([old], [True], merged), [False, True])

    def test_title_alone_never_merges_different_obligations(self):
        for change in ({"expected": "游标必须为 7"}, {"precondition": "iOS 老安装"},
                       {"steps": ["取消并冷启动", "选第 7 题"]},
                       {"expected_logs": ["commit marker persisted"]},
                       {"failure_signals": ["奖励重复发放"]}, {"log_filters": ["R1"]},
                       {"scope": {"platform": "ios"}}, {"unknown_metadata": "must be preserved"}):
            with self.subTest(change=change):
                merged, _ = manual_cases.merge([case()], [case(**change)])
                self.assertEqual(len(merged), 2)

    def test_distinct_explicit_ids_preserve_separate_obligations(self):
        merged, _ = manual_cases.merge([case(case_id="first")], [case(case_id="second")])
        self.assertEqual(len(merged), 2)

    def test_same_explicit_id_changed_steps_retains_both_versions_and_history(self):
        old = case(case_id="cancel-recovery")
        new = case(case_id="cancel-recovery", steps=["写 commit marker 后杀进程"])
        merged, history = manual_cases.merge([old], [new])
        self.assertEqual(merged, [new, old])
        self.assertEqual(history[0]["case"], old)
        self.assertEqual(history[0]["reason"], "retained_content_version")

    def test_rule_metadata_hash_and_rule_id_drift_do_not_accumulate(self):
        old = rule_case()
        new = {**old, "case_id": "rule-check-new-hash", "rule_ids": ["R2", "R1"]}
        merged, history = manual_cases.merge([old], [new])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["case_id"], new["case_id"])
        self.assertEqual(merged[0]["rule_ids"], ["R1", "R2"])
        self.assertIn(old, [row["case"] for row in history])
        for _ in range(4):
            again, next_history = manual_cases.merge(merged, [new], history=history)
            self.assertEqual((again, next_history), (merged, history))

    def test_full_rule_scope_is_not_truncated_or_casefolded(self):
        old = rule_case(rule_check_scope="scope:" + "x" * 700 + "/Android")
        new = rule_case(rule_check_scope="scope:" + "x" * 700 + "/android")
        merged, _ = manual_cases.merge([old], [new])
        self.assertEqual(len(merged), 2)

    def test_rule_behavior_change_is_not_metadata_drift(self):
        old = rule_case()
        new = rule_case(expected="游标推进一次，奖励一次")
        merged, history = manual_cases.merge([old], [new])
        self.assertEqual(len(merged), 2)
        self.assertTrue(history)

    def test_pending_issue_repeated_generation_merges_but_keeps_changed_title_and_steps(self):
        old = case(issue_id="ISSUE-CANCEL")
        merged, _ = manual_cases.merge([old], [copy.deepcopy(old)])
        self.assertEqual(len(merged), 1)
        renamed = case(issue_id="ISSUE-CANCEL", title="待复验：另一种描述")
        merged, _ = manual_cases.merge([old], [renamed])
        self.assertEqual(len(merged), 2)
        changed = case(issue_id="ISSUE-CANCEL", steps=["中断写入后冷启两次"])
        merged, _ = manual_cases.merge(merged, [changed])
        self.assertEqual(len(merged), 3)

    def test_missing_semantics_cannot_use_title_rewrite_as_proof(self):
        merged, _ = manual_cases.merge([{"title": "old"}], [{"title": "new"}])
        self.assertEqual(len(merged), 2)

    def test_missing_optional_empty_log_fields_can_match_legacy_rule_product(self):
        old = rule_case()
        del old["expected_logs"], old["failure_signals"]
        merged, _ = manual_cases.merge([old], [rule_case()])
        self.assertEqual(len(merged), 1)

    def test_required_and_priority_are_never_weakened(self):
        old = case(required=True, priority="P0")
        new = case(required=False, priority="P2")
        merged, history = manual_cases.merge([old], [new])
        self.assertEqual(len(merged), 1)
        self.assertTrue(merged[0]["required"])
        self.assertEqual(merged[0]["priority"], "P0")
        self.assertIn(new, [row["case"] for row in history])

    def test_legacy_missing_required_is_not_optional(self):
        old = case()
        del old["required"]
        merged, _ = manual_cases.merge([old], [case(required=False)])
        self.assertEqual(len(merged), 1)
        self.assertTrue(merged[0]["required"])

    def test_unknown_priority_and_malformed_rule_ids_are_conservative(self):
        for change in ({"priority": "critical"}, {"priority": ["P0"]}, {"rule_ids": "R1"}, {"case_id": 1},
                       {"required": "false"}):
            with self.subTest(change=change):
                merged, _ = manual_cases.merge([case()], [case(**change)])
                self.assertEqual(len(merged), 2)

    def test_missing_priority_cannot_replace_an_existing_p0(self):
        unknown = case()
        del unknown["priority"]
        merged, _ = manual_cases.merge([case()], [unknown])
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[1]["priority"], "P0")

    def test_repeated_malformed_required_does_not_silently_rewrite_metadata(self):
        original = case(required="false")
        merged, history = manual_cases.normalize([original, original])
        self.assertEqual(merged, [original])
        self.assertEqual(history, [])
        self.assertEqual(manual_cases.normalize(merged), (merged, history))

    def test_non_dict_legacy_rows_are_retained_and_cannot_be_approved(self):
        values = [None, "legacy obligation", {"title": "missing steps"}]
        merged, _ = manual_cases.normalize(values)
        self.assertEqual(merged, values)
        self.assertEqual(manual_cases.remap_checks(values, [True] * 3, merged), [False, False, True])

    def test_exact_unchanged_incomplete_definition_keeps_historical_user_check(self):
        for original in ({"title": "旧验收"}, {"title": "旧验收", "expected": "游标不推进"},
                         {"case_id": "legacy", "title": "旧验收", "unknown": {"value": 1}}):
            with self.subTest(original=original):
                self.assertEqual(manual_cases.remap_checks([original], [True], [copy.deepcopy(original)]), [True])

    def test_legacy_same_title_but_changed_expected_or_fields_cannot_inherit(self):
        old = {"case_id": "legacy", "title": "旧验收", "expected": "游标不推进"}
        for new in ({**old, "expected": "游标推进"}, {"case_id": "legacy", "title": "旧验收"},
                    {**old, "required": True}, {**old, "title": "新标题"}):
            with self.subTest(new=new):
                self.assertEqual(manual_cases.remap_checks([old], [True], [new]), [False])

    def test_legacy_missing_or_conflicting_duplicate_checks_never_become_passed(self):
        original = {"title": "旧验收", "expected": "游标不推进"}
        old = [original, copy.deepcopy(original)]
        for checks in ([True], [True, False], [False, True], [True, "true"], []):
            with self.subTest(checks=checks):
                self.assertEqual(manual_cases.remap_checks(old, checks, [original]), [False])
        self.assertEqual(manual_cases.remap_checks(old, [True, True], [original]), [True])

    def test_affected_incomplete_definition_resets_historical_check(self):
        original = {"title": "旧验收", "expected": "游标不推进"}
        self.assertEqual(manual_cases.remap_checks([original], [True], [original], [original]), [False])

    def test_inputs_are_untouched_and_outputs_are_independent(self):
        old, new, history = [case()], [case(title="new")], [{"legacy": ["entry"]}]
        before = copy.deepcopy((old, new, history))
        merged, saved = manual_cases.merge(old, new, history=history)
        merged[0]["steps"].append("new output only")
        saved[0]["legacy"].append("new output only")
        self.assertEqual((old, new, history), before)

    def test_normalization_and_history_are_idempotent(self):
        merged, history = manual_cases.normalize([case(), case(title="new"), case(required=False)])
        self.assertEqual(manual_cases.normalize(merged, history=history), (merged, history))

    def test_true_duplicates_can_carry_unchanged_approval(self):
        old = [case(case_id="cancel"), case(case_id="cancel")]
        merged, _ = manual_cases.normalize(old)
        self.assertEqual(manual_cases.remap_checks(old, [True, True], merged), [True])

    def test_any_false_or_missing_old_duplicate_blocks_approval(self):
        old = [case(case_id="cancel"), case(case_id="cancel")]
        merged, _ = manual_cases.normalize(old)
        for checks in ([True, False], [False, True], [True], [], [True, "true"], [True, 1]):
            with self.subTest(checks=checks):
                self.assertEqual(manual_cases.remap_checks(old, checks, merged), [False])

    def test_changed_case_or_new_explicit_identity_never_inherits_check(self):
        old = case(case_id="cancel")
        for new in (case(case_id="cancel", expected="new expectation"),
                    case(case_id="new"), case(case_id="cancel", scope="new scope")):
            with self.subTest(new=new):
                self.assertEqual(manual_cases.remap_checks([old], [True], [new]), [False])

    def test_stably_identified_renamed_case_cannot_inherit_approval(self):
        self.assertEqual(manual_cases.remap_checks([case(case_id="cancel")], [True],
                                                  [case(case_id="cancel", title="new title")]), [False])

    def test_anonymous_rename_cannot_inherit_approval(self):
        self.assertEqual(manual_cases.remap_checks([case()], [True], [case(title="new title")]), [False])

    def test_strengthening_or_new_rule_association_requires_acceptance(self):
        for old, new in ((case(required=False), case()), (case(priority="P2"), case()),
                         (rule_case(), {**rule_case(), "rule_ids": ["R1", "R2"]})):
            with self.subTest(old=old, new=new):
                merged, _ = manual_cases.merge([old], [new])
                self.assertEqual(manual_cases.remap_checks([old], [True], merged), [False])

    def test_affected_family_resets_every_retained_version(self):
        old = case(case_id="cancel")
        changed = case(case_id="cancel", expected="new expected")
        self.assertEqual(manual_cases.remap_checks([old, changed], [True, True], [old, changed], [changed]),
                         [False, False])

    def test_unrelated_affected_case_does_not_clear_other_approvals(self):
        self.assertEqual(manual_cases.remap_checks([case(case_id="a")], [True], [case(case_id="a")],
                                                  [case(case_id="b")]), [True])

    def test_rule_generated_hash_change_does_not_alone_reset_content_version(self):
        old, new = rule_case(), {**rule_case(), "case_id": "rule-check-new-metadata-hash"}
        self.assertEqual(manual_cases.identity(old), manual_cases.identity(new))
        self.assertEqual(manual_cases.content_version(old), manual_cases.content_version(new))
        self.assertEqual(manual_cases.remap_checks([old], [True], [new]), [True])

    def test_unknown_metadata_change_cannot_reuse_approval(self):
        self.assertEqual(manual_cases.remap_checks([case()], [True], [case(unknown="different")]), [False])


if __name__ == "__main__":
    unittest.main()
