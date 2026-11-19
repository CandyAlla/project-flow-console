from __future__ import annotations

import copy
import unittest

import task_rules


class TaskRuleWordingTests(unittest.TestCase):
    @staticmethod
    def rule(identity="R-debug", **changes):
        return {
            "id": identity,
            "statement": "保留完整 Debug 标题",
            "applies_to": ["iOS", "Android"],
            "excludes": ["发布构建", "自动化运行"],
            "expected_behavior": "保留原始需求标题 Debug/Export，调用 ExportLog，最多 1000 行，不清除日志。",
            "source": "需求正文第 3 节及用户已确认的调试要求。",
            **changes,
        }

    def confirmed(self, rules=None):
        task = {}
        task_rules.update_from_discussion(task, {"rule_contract": {
            "rules": rules if rules is not None else [self.rule()], "checks": [],
        }}, "initial")
        task_rules.confirm(task, "approved")
        return task

    @staticmethod
    def payload(*rules):
        return {"rule_contract": {"rules": list(rules), "checks": []}}

    def test_condition_order_and_outer_whitespace_keep_original_text_and_approval(self):
        original = self.rule(
            statement="  保留完整 Debug 标题\n",
            applies_to=[" iOS ", "Android"],
            expected_behavior="\n保留完整标题，最多 1000 行。 ",
            source="  需求正文第 3 节。 ",
        )
        task = self.confirmed([original])
        before = copy.deepcopy(task)
        proposed = {
            **original,
            "statement": original["statement"].strip(),
            "applies_to": [" Android\n", "iOS"],
            "excludes": [" 自动化运行 ", "发布构建\n"],
            "expected_behavior": original["expected_behavior"].strip(),
            "source": original["source"].strip(),
            "supersedes": [],
        }
        payload = self.payload(proposed)
        submitted = copy.deepcopy(payload)
        result = task_rules.update_from_discussion(task, payload, "reworded")
        self.assertEqual(task, before)
        self.assertEqual(result, before["ruleContract"])
        self.assertEqual(payload, submitted)
        self.assertEqual(task["ruleContract"]["rules"][0], original)

    def test_supersedes_order_preserves_existing_lineage_and_digest(self):
        task = self.confirmed([self.rule("R-one"), self.rule("R-two")])
        replacement = self.rule("R-current", supersedes=["R-one", "R-two"],
                                source="用户明确将两条调试规则合并，原要求均保留。")
        task_rules.update_from_discussion(task, self.payload(replacement), "replaced")
        task_rules.confirm(task, "approved-again")
        before = copy.deepcopy(task)
        task_rules.update_from_discussion(task, self.payload({
            **replacement, "supersedes": ["R-two", "R-one"],
        }), "reordered")
        self.assertEqual(task, before)
        self.assertEqual(task_rules.resolve_rule_ids(task, ["R-one", "R-two"]), ["R-current"])

    def test_omitted_existing_lineage_is_retained_during_whitespace_comparison(self):
        task = self.confirmed()
        replacement = self.rule("R-current", supersedes=["R-debug"], source="用户确认替代旧调试规则。")
        task_rules.update_from_discussion(task, self.payload(replacement), "replaced")
        before = copy.deepcopy(task)
        proposed = {key: value for key, value in replacement.items() if key != "supersedes"}
        proposed["statement"] += "\n"
        task_rules.update_from_discussion(task, self.payload(proposed), "formatted")
        self.assertEqual(task, before)

    def test_numeric_negative_condition_and_code_changes_still_require_provenance(self):
        changes = (
            {"expected_behavior": "最多 100 行，不清除日志。"},
            {"expected_behavior": "最多 1000 行，清除日志。"},
            {"applies_to": ["iOS"]},
            {"excludes": ["发布构建"]},
            {"expected_behavior": "调用 ClearLog，最多 1000 行，不清除日志。"},
            {"statement": "保留完整Debug标题"},
        )
        for change in changes:
            with self.subTest(change=change):
                task = self.confirmed()
                before = copy.deepcopy(task)
                with self.assertRaises(task_rules.RuleChangeNeedsSource) as caught:
                    task_rules.update_from_discussion(task, self.payload(self.rule(**change)), "changed")
                self.assertEqual(task, before)
                conflict, = caught.exception.conflicts
                self.assertEqual(conflict["rule_id"], "R-debug")
                self.assertEqual(set(conflict["fields"]), set(change))
                for field, value in change.items():
                    self.assertEqual(conflict["fields"][field], {"old": self.rule()[field], "new": value})

    def test_source_whitespace_cannot_authorize_a_business_change(self):
        task = self.confirmed()
        proposed = self.rule(expected_behavior="改为清除全部日志。", source="\n" + self.rule()["source"] + " ")
        before = copy.deepcopy(task)
        with self.assertRaises(task_rules.RuleChangeNeedsSource) as caught:
            task_rules.update_from_discussion(task, self.payload(proposed), "changed")
        self.assertEqual(task, before)
        self.assertEqual(set(caught.exception.conflicts[0]["fields"]), {"expected_behavior"})

    def test_plain_wording_edit_is_not_silently_inferred_equivalent(self):
        task = self.confirmed()
        proposed = self.rule(expected_behavior=self.rule()["expected_behavior"].replace("原始需求标题", ""))
        with self.assertRaises(task_rules.RuleChangeNeedsSource):
            task_rules.update_from_discussion(task, self.payload(proposed), "wording")

    def test_all_conflicts_are_reported_without_publishing_any_rule(self):
        task = self.confirmed([self.rule(), self.rule("R-other")])
        before = copy.deepcopy(task)
        payload = self.payload(
            self.rule(expected_behavior="最多 100 行。"),
            self.rule("R-other", statement="清除所有历史日志", excludes=[]),
        )
        submitted = copy.deepcopy(payload)
        with self.assertRaises(task_rules.RuleChangeNeedsSource) as caught:
            task_rules.update_from_discussion(task, payload, "changed")
        self.assertIsInstance(caught.exception, ValueError)
        self.assertEqual([item["rule_id"] for item in caught.exception.conflicts], ["R-debug", "R-other"])
        self.assertEqual(set(caught.exception.conflicts[1]["fields"]), {"statement", "excludes"})
        self.assertNotIn("source", str(caught.exception))
        self.assertIn("调整依据", str(caught.exception))
        self.assertEqual(task, before)
        self.assertEqual(payload, submitted)
        caught.exception.conflicts[0]["fields"]["expected_behavior"]["new"] = "mutated diagnostic"
        self.assertEqual(payload, submitted)

    def test_real_change_with_explanation_remains_an_unconfirmed_new_revision(self):
        task = self.confirmed()
        before = copy.deepcopy(task["ruleContract"])
        proposed = self.rule(expected_behavior="最多 2000 行，不清除日志。",
                             source="用户本轮将日志容量从 1000 行调整为 2000 行，清理行为不变。")
        task_rules.update_from_discussion(task, self.payload(proposed), "changed")
        contract = task["ruleContract"]
        self.assertEqual(contract["status"], "draft")
        self.assertEqual(contract["revision"], before["revision"] + 1)
        self.assertNotEqual(contract["digest"], before["digest"])
        self.assertEqual(contract["rules"], [proposed])
        self.assertEqual(contract["history"], [{key: value for key, value in before.items() if key != "history"}])
        self.assertNotIn("confirmed_at", contract)

    def test_meaningful_source_only_change_is_still_versioned(self):
        task = self.confirmed()
        previous = task["ruleContract"]["digest"]
        task_rules.update_from_discussion(task, self.payload(self.rule(source="补充真实来源：需求正文第 3 节及本轮核实记录。")), "new-source")
        self.assertNotEqual(task["ruleContract"]["digest"], previous)
        self.assertEqual(task["ruleContract"]["revision"], 2)
        self.assertEqual(task["ruleContract"]["status"], "draft")

    def test_conflict_inspection_is_read_only_and_propagates_other_invalid_proposals(self):
        task = self.confirmed()
        before = copy.deepcopy(task)
        payload = self.payload(self.rule(excludes=[]))
        first = task_rules.provenance_conflicts(task, payload)
        self.assertEqual(first[0]["fields"]["excludes"], {"old": ["发布构建", "自动化运行"], "new": []})
        first[0]["fields"]["excludes"]["old"].clear()
        self.assertEqual(task_rules.provenance_conflicts(task, payload)[0]["fields"]["excludes"]["old"],
                         ["发布构建", "自动化运行"])
        self.assertEqual(task_rules.provenance_conflicts(task, self.payload(self.rule(source="真实来源更新。"))), [])
        self.assertEqual(task_rules.provenance_conflicts(task, {}), [])
        for invalid in (
            self.payload(self.rule(applies_to=["iOS", "iOS"])),
            self.payload(self.rule(" R-debug ")),
            self.payload(self.rule("R-new", supersedes=["unknown"])),
            self.payload(self.rule(unknown="unsupported")),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError) as caught:
                task_rules.provenance_conflicts(task, invalid)
            self.assertNotIsInstance(caught.exception, task_rules.RuleChangeNeedsSource)
            self.assertEqual(task, before)
        self.assertEqual(task, before)

    def test_prompt_reuses_existing_wording_without_asking_for_new_confirmation(self):
        prompt = task_rules.prompt(self.confirmed())
        self.assertIn("逐字复用已有规则", prompt)
        self.assertIn("无需让用户重新确认", prompt)
        self.assertIn("真实变化", prompt)
        self.assertIn("不得只补空白", prompt)


if __name__ == "__main__":
    unittest.main()
