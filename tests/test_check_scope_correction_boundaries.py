import copy
import unittest

import check_scope_correction
import manual_cases
from test_check_scope_correction import fixture


class CorrectionWordingBoundaryTests(unittest.TestCase):
    def test_nonnumeric_rule_requires_the_full_approved_expected_behavior(self):
        task, request = fixture(example="相邻档位均有缓存时直接使用")
        behavior = task["ruleContract"]["rules"][0]["expected_behavior"]
        request["clarification"]["example_quote"] = behavior
        _, audit = check_scope_correction.prepare(task, request, "now")
        self.assertIn(behavior, audit["binding_after"]["pass_criteria"])
        request["clarification"]["example_quote"] = "相邻档位均有缓存"
        with self.assertRaises(ValueError):
            check_scope_correction.prepare(task, request, "now")

    def test_authentic_but_incomplete_selection_text_cannot_replace_the_approved_rule(self):
        task, request = fixture()
        original = copy.deepcopy(task)
        # Both phrases actually occur in the approved selection rule. Neither specifies
        # the anchor and the adjacent higher tiers together.
        for incomplete in ("基准", "上方两档"):
            with self.subTest(incomplete=incomplete):
                changed = copy.deepcopy(request)
                changed["clarification"]["wording"] = incomplete
                with self.assertRaises(ValueError):
                    check_scope_correction.prepare(task, changed, "now")
                self.assertEqual(task, original)

    def test_an_actual_but_unrelated_plan_sentence_cannot_be_used_as_the_selection_example(self):
        task, request = fixture()
        original = copy.deepcopy(task)
        changed = copy.deepcopy(request)
        # This legitimate display obligation supplies no boundary example for tier selection.
        sentence = "展示时继续比价"
        self.assertIn(sentence, task["plan"]["markdown"])
        changed["clarification"]["example_quote"] = sentence
        with self.assertRaises(ValueError):
            check_scope_correction.prepare(task, changed, "now")
        self.assertEqual(task, original)

    def test_only_the_selected_identity_changes_and_its_standard_keeps_complete_selection_obligations(self):
        task, request = fixture()
        revised, _ = check_scope_correction.prepare(task, request, "now")
        previous, current = request["previous"], request["replacement"]
        previous_key = (previous["check_id"], previous["scope"])
        current_key = (current["check_id"], current["scope"])
        before = {(row["check_id"], row["scope"]): row for row in task["ruleContract"]["checks"]}
        after = {(row["check_id"], row["scope"]): row for row in revised["ruleContract"]["checks"]}
        self.assertNotIn(previous_key, after)
        self.assertEqual(set(before) - {previous_key}, set(after))
        for key in set(after) - {current_key}:
            self.assertEqual(before[key], after[key])
        self.assertTrue(after[current_key]["required"])
        expected_rule = next(rule for rule in task["ruleContract"]["rules"] if rule["id"] == "selection")
        self.assertIn(expected_rule["statement"], after[current_key]["pass_criteria"])
        self.assertIn(expected_rule["expected_behavior"], after[current_key]["pass_criteria"])
        self.assertEqual(task["ruleContract"]["rules"], revised["ruleContract"]["rules"])

    def test_reworded_device_log_obligation_cannot_be_selected_as_the_obsolete_anchor(self):
        task, _ = fixture()
        rule = next(row for row in task["ruleContract"]["rules"] if row["id"] == "selection")
        old = {"check_id": "DEVICE", "phase": "acceptance", "required": True, "rule_ids": ["selection"],
               "scope": "设备验证切入、选档及回退", "pass_criteria": "设备日志证明普通阶段与三档阶段切换符合确认口径；缓存取高选层、两轮失败回退。"}
        new = {**old, "scope": "真机记录首次达标切入、按展示选档和回退",
               "pass_criteria": "设备日志证明首次达标后的阶段切换；仅以最近展示价选层、两轮失败回退。"}
        task["execution"]["result"]["manual_cases"] = [manual_cases.required_rule_case(old)]
        def identity(row):
            return {name: row[name] for name in ("check_id", "scope", "pass_criteria")}
        requested = {"previous": identity(old), "current": identity(new), "conflict_words": ["缓存", "取高"],
                     "fragment": "缓存取高选层"}
        evidence = ("缓存取高与正式选层规则冲突", "缓存价格与展示价取高：不采用", [
            {"field": "scope", "original": "展示价与缓存取高", "disposition": "corrected"},
            {"field": "pass_criteria", "original": "有效缓存最高价取高", "disposition": "corrected"},
        ])
        def update(request):
            return check_scope_correction._companion(
                task, request, {"checks": [old, new]}, {"checks": [old]}, [new], rule, *evidence)
        original = copy.deepcopy(task)
        corrected = update(requested)
        standard = corrected["updated"]["pass_criteria"]
        self.assertIn("设备日志证明普通阶段与三档阶段切换符合确认口径", standard)
        self.assertIn("两轮失败回退", standard)
        self.assertIn(rule["statement"], standard)
        self.assertNotIn("缓存取高选层", standard)
        self.assertTrue(corrected["current_case"]["required"])
        requested["fragment"] = "设备日志证明普通阶段与三档阶段切换符合确认口径"
        with self.assertRaises(ValueError):
            update(requested)
        self.assertEqual(task, original)


if __name__ == "__main__":
    unittest.main()
