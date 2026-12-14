from __future__ import annotations

import copy
import json
from pathlib import Path
import unittest
from unittest import mock
import collaboration_report

from codex_output import parse_structured_output
from knowledge_usage_schema import schema_for_usage
import task_rules as rules


class TaskRulesTests(unittest.TestCase):
    def rule(self, identity="R-count", **changes):
        return {"id": identity, "statement": "主线开局计入实验",
                "applies_to": ["主线"], "excludes": ["Daily", "PVP"],
                "expected_behavior": "Daily/PVP 不累计实验次数，实际库存照常扣除",
                "source": "用户：PVP和Daily都不计入；后续明确：照常扣。", **changes}

    def check(self, identity="count.daily", scope="Daily", **changes):
        return {"check_id": identity, "rule_ids": ["R-count"], "scope": scope,
                "phase": "acceptance", "required": True,
                "pass_criteria": "使用一次道具：实验次数不变，实际库存减一", **changes}

    def draft(self, task=None, **proposal):
        task = {} if task is None else task
        rules.update_from_discussion(task, {"rule_contract": {
            "rules": [self.rule()], "checks": [self.check()], **proposal}}, "2026-10-30T10:00:00+08:00")
        return task

    def confirmed(self):
        task = self.draft()
        task["plan"] = {"ruleContractDigest": rules.plan_binding(task)}
        rules.confirm(task, "2026-10-30T11:00:00+08:00")
        return task

    def assert_rejected_atomically(self, task, proposal):
        before = copy.deepcopy(task)
        with self.assertRaises(ValueError):
            rules.update_from_discussion(task, {"rule_contract": proposal}, "later")
        self.assertEqual(task, before)

    def test_fresh_report_paths_are_normalized_across_contract_history_and_input_reviews(self):
        head, historical = "a" * 40, "b" * 40
        payload = {"rule_contract": {"rules": [self.rule()], "checks": [self.check(phase="implementation",
            input_dependencies={"complete": True, "paths": ["Assets", "Assets/"]},
            historical_sources={"revisions": ["task_start", historical], "paths": ["Assets/", "Tools/"]})]},
            "local_check_input_reviews": [{"check_id": "count.daily", "scope": "Daily", "inputs": {
                "checker_paths": ["Tools/check.py"], "config_paths": [],
                "business_paths": ["Assets/", "Assets"], "consumer_paths": []}}]}
        before = copy.deepcopy(payload)
        lookups = {}
        def lookup(repository, revision):
            self.assertEqual(repository, "/fixed/repo")
            lookups[revision] = mock.Mock(return_value="directory")
            return lookups[revision]
        with mock.patch.object(rules.check_dependencies, "report_path_kind", side_effect=lookup):
            normalized = rules.normalize_discussion_paths(payload, repository="/fixed/repo", revision=head)
        self.assertEqual(payload, before)
        self.assertEqual(normalized["rule_contract"]["checks"][0]["input_dependencies"]["paths"], ["Assets"])
        self.assertEqual(normalized["rule_contract"]["checks"][0]["historical_sources"]["paths"], ["Assets", "Tools"])
        self.assertEqual(normalized["local_check_input_reviews"][0]["inputs"]["business_paths"], ["Assets"])
        self.assertEqual(set(lookups), {head, historical})

    def test_historical_file_suffix_and_unresolved_task_start_are_not_silently_accepted(self):
        head, start = "a" * 40, "b" * 40
        payload = {"rule_contract": {"checks": [{"historical_sources": {
            "revisions": ["task_start"], "paths": ["src/old.cs/"]}}]}}
        with mock.patch.object(rules.check_dependencies, "report_path_kind", return_value=lambda path: "file") as lookup:
            with self.assertRaisesRegex(ValueError, r"rule_contract\.checks\[0\]\.historical_sources\.paths\[0\].*src/old.cs/"):
                rules.normalize_discussion_paths(payload, repository="/repo", revision=head, task_start=start)
        lookup.assert_called_once_with("/repo", start)
        with self.assertRaisesRegex(ValueError, "task_start"):
            rules.normalize_discussion_paths(payload, repository="/repo")

    def test_new_report_path_normalization_does_not_mutate_existing_contract_or_digest(self):
        task = self.draft(checks=[self.check(phase="implementation",
            input_dependencies={"complete": True, "paths": ["Assets"]})])
        task["plan"] = {"ruleContractDigest": rules.plan_binding(task)}
        rules.confirm(task, "approved")
        before = copy.deepcopy(task)
        original_digest = rules.current_digest(task)
        payload = {"rule_contract": {key: copy.deepcopy(task["ruleContract"][key]) for key in ("rules", "checks")}}
        payload["rule_contract"]["checks"][0]["input_dependencies"]["paths"] = ["Assets/"]
        with mock.patch.object(rules.check_dependencies, "report_path_kind", return_value=lambda path: "directory"):
            normalized = rules.normalize_discussion_paths(payload, repository="/repo")
        self.assertEqual(task, before)
        self.assertEqual(rules.current_digest(task), original_digest)
        rules.update_from_discussion(task, normalized, "later")
        self.assertEqual(task, before)
        self.assertEqual(rules.current_digest(task), original_digest)

    def test_legacy_without_contract_is_unchanged_and_has_no_new_gate(self):
        task = {"plan": {"approved": True}, "execution": {"result": {"verification": [{"status": "failed"}]}}}
        before = copy.deepcopy(task)
        self.assertIsNone(rules.update_from_discussion(task, {"summary": "old format"}, "now"))
        self.assertIsNone(rules.confirm(task, "now"))
        self.assertIsNone(rules.view(task))
        self.assertEqual(rules.current_digest(task), "")
        self.assertEqual(rules.validate_binding(task), [])
        self.assertEqual(rules.prompt(task), "")
        self.assertEqual(rules.markdown(task), "")
        self.assertIsNone(rules.check_binding(task, "anything", "Daily"))
        self.assertEqual(task, before)

    def test_model_can_propose_but_never_confirm_or_supply_digest(self):
        task = self.draft()
        self.assertEqual(task["ruleContract"]["status"], "draft")
        self.assertIsNone(rules.check_binding(task, "count.daily", "Daily"))
        self.assertTrue(rules.validate_binding(task))
        for field, value in (("status", "confirmed"), ("digest", "a"*64), ("revision", 100), ("history", [])):
            with self.subTest(field=field):
                self.assert_rejected_atomically(task, {"rules": [], "checks": [], field: value})

    def test_approval_binds_current_version_without_changing_digest(self):
        task = self.draft()
        digest = rules.current_digest(task)
        task["plan"] = {"ruleContractDigest": digest}
        rules.confirm(task, "now")
        before = copy.deepcopy(task)
        rules.confirm(task, "later")
        self.assertEqual(task, before)
        self.assertEqual(rules.current_digest(task), digest)
        self.assertEqual(rules.validate_binding(task), [])
        bound = rules.check_binding(task, "count.daily", "Daily")
        self.assertEqual(bound["phase"], "acceptance")
        self.assertEqual(bound["rule_ids"], ["R-count"])
        bound["rule_ids"].append("fake")
        self.assertEqual(task["ruleContract"]["checks"][0]["rule_ids"], ["R-count"])
        task["plan"]["ruleContractDigest"] = "stale"
        self.assertTrue(rules.validate_binding(task))
        self.assertIsNone(rules.check_binding(task, "count.daily", "Daily"))

    def test_bad_approval_metadata_and_nonobject_proposal_are_atomic(self):
        task = self.draft()
        before = copy.deepcopy(task)
        for at in (None, "", 5):
            with self.subTest(at=at), self.assertRaises(ValueError):
                rules.confirm(task, at)
            self.assertEqual(task, before)
        with self.assertRaises(ValueError):
            rules.update_from_discussion(task, None, "now")
        self.assertEqual(task, before)

    def test_omission_or_empty_proposal_preserves_rules_checks_and_confirmation(self):
        task = self.confirmed()
        before = copy.deepcopy(task)
        rules.update_from_discussion(task, {}, "later")
        rules.update_from_discussion(task, {"rule_contract": {"rules": [], "checks": []}}, "later")
        self.assertEqual(task, before)
        self.assertEqual(rules.validate_binding(task), [])

    def test_same_id_changed_without_new_source_is_rejected(self):
        task = self.confirmed()
        self.assert_rejected_atomically(task, {"rules": [self.rule(expected_behavior="Daily也计数")], "checks": []})

    def test_same_id_new_source_creates_draft_history_and_stales_plan(self):
        task = self.confirmed()
        previous = copy.deepcopy(task["ruleContract"])
        rule = self.rule(expected_behavior="PVP排除，Daily计数", source="用户10月30日明确改为Daily计数。")
        rules.update_from_discussion(task, {"rule_contract": {"rules": [rule], "checks": []}}, "later")
        contract = task["ruleContract"]
        self.assertEqual(contract["revision"], 2)
        self.assertEqual(contract["status"], "draft")
        self.assertNotEqual(contract["digest"], previous["digest"])
        self.assertEqual(contract["history"], [{key: value for key, value in previous.items() if key != "history"}])
        self.assertEqual(contract["history"][0]["status"], "confirmed")
        self.assertNotIn("confirmed_at", contract)
        self.assertEqual(len(rules.validate_binding(task)), 2)

    def test_explicit_replacement_migrates_inherited_refs_and_keeps_full_history(self):
        task = self.confirmed()
        replacement = self.rule("R-new", supersedes=["R-count"], source="用户明确用新规则替代旧计数规则。")
        payload = {"rule_contract": {"rules": [replacement], "checks": []}}
        rules.update_from_discussion(task, payload, "later")
        self.assertEqual([item["id"] for item in task["ruleContract"]["rules"]], ["R-new"])
        self.assertEqual(task["ruleContract"]["checks"][0]["rule_ids"], ["R-new"])
        self.assertEqual(task["ruleContract"]["history"][0]["rules"][0]["id"], "R-count")
        before = copy.deepcopy(task)
        rules.update_from_discussion(task, payload, "repeat")
        self.assertEqual(task, before)

    def test_unknown_or_conflicting_supersedes_is_rejected(self):
        task = self.confirmed()
        for proposed in (
                [self.rule("R-new", supersedes=["unknown"])],
                [self.rule("R-new", supersedes=["R-count", "R-count"])],
                [self.rule("R-new", supersedes=["R-count"]), self.rule("R-other", supersedes=["R-count"])],
                [self.rule("R-new", supersedes=["R-count"]), self.rule()],
        ):
            with self.subTest(proposed=proposed):
                self.assert_rejected_atomically(task, {"rules": proposed, "checks": []})

    def test_historical_refs_resolve_through_multiple_replacements_without_reviving_ids(self):
        task = self.confirmed()
        for identity, previous in (("R-new", "R-count"), ("R-latest", "R-new")):
            replacement = self.rule(identity, supersedes=[previous], source="明确替换 " + previous)
            rules.update_from_discussion(task, {"rule_contract": {"rules": [replacement], "checks": []}}, "later")
        before = copy.deepcopy(task)
        self.assertEqual(rules.resolve_rule_ids(task, ["R-count", "R-new", "R-latest"]), ["R-latest"])
        self.assertEqual(task, before)
        for refs in (["unknown"], ["R-count", "unknown"], "R-count", None, [False]):
            with self.subTest(refs=refs), self.assertRaises(ValueError):
                rules.resolve_rule_ids(task, refs)
        self.assert_rejected_atomically(task, {"rules": [self.rule()], "checks": []})
        self.assert_rejected_atomically(task, {"rules": [self.rule(supersedes=["R-latest"])], "checks": []})

    def test_corrupted_replacement_cycle_and_unknown_history_are_rejected(self):
        task = self.confirmed()
        rules.update_from_discussion(task, {"rule_contract": {
            "rules": [self.rule("R-new", supersedes=["R-count"])], "checks": []}}, "later")
        for previous in ("unknown", "R-new"):
            with self.subTest(previous=previous):
                broken = copy.deepcopy(task)
                old = broken["ruleContract"]["history"][0]
                old["rules"][0]["supersedes"] = [previous]
                old["digest"] = rules._content_digest(old["rules"], old["checks"])
                with self.assertRaises(ValueError):
                    rules.resolve_rule_ids(broken, ["R-count"])
                self.assertTrue(rules.validate_binding(broken))

    def test_duplicate_ids_refs_unknown_fields_and_bad_types_are_rejected(self):
        task = self.confirmed()
        candidates = [
            {"rules": [self.rule(), self.rule()], "checks": []},
            {"rules": [], "checks": [self.check(), self.check()]},
            {"rules": [], "checks": [self.check(rule_ids=["unknown"])]},
            {"rules": [], "checks": [self.check(rule_ids=["R-count", "R-count"])]},
            {"rules": [], "checks": [self.check(rule_ids=[])]},
            {"rules": [], "checks": [self.check(required="false")]},
            {"rules": [], "checks": [self.check(phase="passed")]},
            {"rules": [], "checks": [self.check(scope=" ")]},
            {"rules": [self.rule(source=" ")], "checks": []},
            {"rules": [self.rule(applies_to="main")], "checks": []},
            {"rules": [self.rule(observed=True)], "checks": []},
            None,
        ]
        for candidate in candidates:
            with self.subTest(candidate=candidate):
                self.assert_rejected_atomically(task, candidate)

    def test_same_check_id_different_scope_gets_exact_binding_only(self):
        task = self.draft(checks=[self.check(), self.check(scope="主线", phase="implementation")])
        task["plan"] = {"ruleContractDigest": rules.plan_binding(task)}
        rules.confirm(task, "now")
        self.assertEqual(rules.check_binding(task, "count.daily", "Daily")["phase"], "acceptance")
        self.assertEqual(rules.check_binding(task, "count.daily", "主线")["phase"], "implementation")
        self.assertIsNone(rules.check_binding(task, "count.daily", "Daily "))
        self.assertIsNone(rules.check_binding(task, "other", "Daily"))

    def test_required_false_and_acceptance_never_clear_failure_or_change_manual_cases(self):
        task = self.draft(checks=[self.check(required=False)])
        task["execution"] = {"result": {"verification": [{"check_id": "count.daily", "scope": "Daily", "status": "failed"}],
                                        "manual_cases": [{"required": True, "rule_ids": ["R-count"]}]}}
        original = copy.deepcopy(task["execution"])
        task["plan"] = {"ruleContractDigest": rules.plan_binding(task)}
        rules.confirm(task, "now")
        self.assertFalse(rules.check_binding(task, "count.daily", "Daily")["required"])
        rules.view(task); rules.prompt(task); rules.markdown(task)
        self.assertEqual(task["execution"], original)

    def test_display_is_readonly_complete_and_not_an_observation_claim(self):
        task = self.confirmed()
        original = copy.deepcopy(task)
        view = rules.view(task)
        view["rules"][0]["source"] = "changed copy"
        prompt = rules.prompt(task)
        markdown = rules.markdown(task)
        self.assertIn("来源文字不是验证证据", prompt)
        self.assertIn("failed", prompt)
        self.assertIn("实际库存", markdown)
        self.assertIn("人工/设备验收", markdown)
        self.assertIn("PVP", markdown)
        self.assertEqual(task, original)

    def test_digest_is_order_independent_and_source_changes_are_versioned(self):
        first = self.draft(rules=[self.rule(), self.rule("R-second")], checks=[self.check(), self.check(scope="PVP")])
        second = self.draft(rules=[self.rule("R-second"), self.rule()], checks=[self.check(scope="PVP"), self.check()])
        self.assertEqual(rules.current_digest(first), rules.current_digest(second))
        rules.update_from_discussion(first, {"rule_contract": {"rules": [self.rule(source="新增代码来源证据路径")], "checks": []}}, "later")
        self.assertNotEqual(rules.current_digest(first), rules.current_digest(second))

    def test_corrupt_contract_cannot_gain_binding_or_approval(self):
        original = self.confirmed()
        for change in (lambda value: value.update(digest="0"*64),
                       lambda value: value.update(status="passed"),
                       lambda value: value.update(status=[]),
                       lambda value: value.update(revision=True),
                       lambda value: value.update(history=["broken"]),
                       lambda value: value.update(unknown=True)):
            with self.subTest(change=change):
                task = copy.deepcopy(original)
                change(task["ruleContract"])
                self.assertTrue(rules.validate_binding(task))
                self.assertEqual(rules.current_digest(task), "")
                self.assertIsNone(rules.check_binding(task, "count.daily", "Daily"))
                self.assertEqual(rules.view(task)["status"], "invalid")
                with self.assertRaises(ValueError):
                    rules.confirm(task, "now")

    def test_schema_optional_stored_fields_and_native_strict_request_fields(self):
        folder = Path(__file__).resolve().parents[1] / "schemas"

        def assert_strict(value):
            if value.get("type") == "object":
                self.assertEqual(set(value.get("properties", {})), set(value.get("required", [])))
                self.assertIs(value.get("additionalProperties"), False)
            for child in value.get("properties", {}).values(): assert_strict(child)
            if "items" in value: assert_strict(value["items"])
            for branch in value.get("anyOf", []): assert_strict(branch)

        for stage in ("discussion", "plan", "execution", "blocker-recheck"):
            schema = json.loads((folder / (stage + ".schema.json")).read_text())
            original = copy.deepcopy(schema)
            field = "rule_contract" if stage == "discussion" else "rule_contract_digest"
            self.assertIn(field, schema["properties"])
            self.assertNotIn(field, schema["required"])
            for enabled in (False, True):
                native = collaboration_report.schema_for_report(
                    rules.schema_for_rules(schema_for_usage(schema, False), enabled=enabled, discussion=stage == "discussion"))
                if stage == "discussion":
                    import discussion_presentation
                    native = discussion_presentation.schema_for_discussion(native, native=True)
                assert_strict(native)
                self.assertEqual(field in native["properties"], enabled or stage == "discussion")
            self.assertEqual(schema, original)
        proposal = {"rules": [self.rule()], "checks": [self.check()]}
        parsed = parse_structured_output(json.dumps(proposal), rules.proposal_schema())[0]
        self.assertEqual(parsed, proposal)


if __name__ == "__main__":
    unittest.main()
