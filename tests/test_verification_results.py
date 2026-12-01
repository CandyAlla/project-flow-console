from __future__ import annotations

import copy
import json
from pathlib import Path
import unittest

import check_results
import task_rules
from verification_results import legacy_identity, merge_verification


class VerificationResultsTests(unittest.TestCase):
    def check(self, status="failed", **changes):
        return {
            "check_id": "linear.v6.history", "check": "完整 V6 历史验证器",
            "scope": "Pawdoku/iOS/linear", "command": "python3 Tools/verify_v6.py",
            "evidence": "exit 1: restored snapshot does not match saved level",
            "result": "snapshot regression", "status": status, "supersedes": [],
            **changes,
        }

    def context(self, run_id="run-2", source_revision="HEAD-plus-dirty-digest-2"):
        return {"run_id": run_id, "source_revision": source_revision}

    def assert_failed(self, items, count=1):
        self.assertEqual(sum(item.get("status") == "failed" for item in items), count)

    def test_renamed_check_keeps_identity_and_archives_failure(self):
        old = self.check(verification_context=self.context("run-1", "old-digest"))
        new = self.check("passed", check="V6 全量回归", evidence="exit 0: 17 checks passed")
        items, history = merge_verification([old], [new], context=self.context())
        self.assertEqual([item["status"] for item in items], ["passed"])
        self.assertEqual(history[0]["item"], old)
        self.assertEqual(history[0]["replacement_context"], self.context())
        self.assertEqual(items[0]["verification_context"], self.context())

    def test_unrelated_check_cannot_supersede_failure(self):
        old = self.check()
        new = self.check("passed", check_id="leaderboard", supersedes=["linear.v6.history"])
        items, history = merge_verification([old], [new], context=self.context())
        self.assert_failed(items)
        self.assertEqual(len(items), 2)
        self.assertEqual(history, [])

    def test_typed_request_cannot_replace_different_checker_or_args(self):
        old = self.check(command='python3 Tools/Docs/search_maintenance_logs.py --query old',
                         spec={"type": "maintenance_log_scan", "args": {"query": "old"}})
        for new in (
            self.check('passed', command='python3 Doc/Skills/skill-health-check/scripts/check_skill_health.py --project-root . --strict',
                       spec={"type": "skill_health", "args": {}}),
            self.check('passed', command='python3 Tools/Docs/search_maintenance_logs.py --query new',
                       spec={"type": "maintenance_log_scan", "args": {"query": "new"}}),
            self.check('passed', command=old['command'], spec=None),
        ):
            with self.subTest(new=new):
                items, history = merge_verification([old], [new], context=self.context())
                self.assert_failed(items)
                self.assertEqual(history, [])

    def test_composite_record_is_not_superseded_by_only_its_first_runner(self):
        base = 'python3 Tools/Docs/search_maintenance_logs.py --scope task --query current-feature'
        composite = self.check(command=base + '\npython3 /tmp/postcommit_facts.py',
                               evidence='exit 1: scan output; attribution exit 0',
                               result='historical metadata errors')
        rerun = {**self.check("passed", command=base),
                 "evidence": "exit 0: query matched the task log", "result": "task log valid"}
        items, history = merge_verification([composite], [rerun], context=self.context())
        self.assertEqual([item["status"] for item in items], ["passed", "failed"])
        self.assertEqual(items[1], composite)
        self.assertEqual(history, [])

    def test_maintenance_rerun_cannot_clear_a_required_composite_business_failure(self):
        task = {"id": "composite-business-check", "execution": {}}
        rule = {"id": "save.restore", "statement": "Restore the saved level",
                "applies_to": ["saved game"], "excludes": [],
                "expected_behavior": "The restored snapshot matches the saved level", "source": "User requirement"}
        required = {"check_id": "linear.v6.history", "scope": "Pawdoku/iOS/linear",
                    "rule_ids": [rule["id"]], "phase": "implementation", "required": True,
                    "pass_criteria": "Maintenance log is valid and saved snapshots restore correctly"}
        task_rules.update_from_discussion(task, {"rule_contract": {"rules": [rule], "checks": [required]}}, "created")
        task["plan"] = {"ruleContractDigest": task_rules.plan_binding(task)}
        task_rules.confirm(task, "approved")
        digest = task_rules.current_digest(task)
        base = 'python3 Tools/Docs/search_maintenance_logs.py --scope task'
        composite = self.check(command=base + '\npython3 Tools/verify_v6.py',
                               evidence='maintenance scan exit 0; verify_v6.py exit 1: snapshot regression',
                               verification_context={**self.context('run-1', 'old'), 'rule_contract_digest': digest})
        current = {**self.context(), 'rule_contract_digest': digest, 'worktree': '/private/tmp/composite-check'}
        result = {'rule_contract_digest': digest, 'verification': [composite]}
        before = check_results.build(task, result, {}, verification_context=current)
        self.assertFalse(before['can_continue'])
        rerun = self.check('passed', command=base, evidence='maintenance scan exit 0', result='Log valid')
        items, history = merge_verification([composite], [rerun], context=current)
        after = check_results.build(task, {**result, 'verification': items}, {}, verification_context=current)
        self.assertEqual([row['route'] for row in after['items']], ['passed', 'blocking'])
        self.assertFalse(after['can_continue'])
        self.assertEqual(history, [])
        # Re-running the entire obligation still has a normal completion path.
        complete = self.check('passed', command=composite['command'],
                              evidence='maintenance scan exit 0; verify_v6.py exit 0: all snapshots match')
        complete_context = {**current, 'run_id': 'complete-run'}
        items, history = merge_verification(items, [complete], context=complete_context)
        final = check_results.build(task, {**result, 'verification': items}, {}, verification_context=complete_context)
        self.assertTrue(final['can_continue'])
        self.assertEqual([entry['item'] for entry in history], [composite])

    def test_partial_business_rerun_does_not_erase_unobserved_composite_steps(self):
        base = 'python3 Tools/Docs/search_maintenance_logs.py --scope task'
        for separator in ('\n', '; ', ' && ', ' || ', ' | ', ' & '):
            original = self.check(command=base + separator + 'python3 Tools/verify_v6.py',
                                  evidence='maintenance scan exit 1; V6 outcome unknown')
            for command in ('python3 Tools/verify_v6.py', base + separator + 'python3 Tools/verify_other.py'):
                with self.subTest(separator=separator, command=command):
                    rerun = self.check('passed', command=command, evidence='exit 0: selected checks passed')
                    items, history = merge_verification([original], [rerun], context=self.context())
                    self.assertIn(original, items)
                    self.assert_failed(items)
                    self.assertEqual(history, [])

    def test_composite_record_with_different_runner_arguments_stays_a_separate_failure(self):
        composite = self.check(
            command='python3 Tools/Docs/search_maintenance_logs.py --scope task --query old'
                    '\npython3 /tmp/postcommit_facts.py')
        rerun = self.check("passed", command='python3 Tools/Docs/search_maintenance_logs.py --scope task --query new',
                           evidence="exit 0: other query", result="other query clean")
        items, history = merge_verification([composite], [rerun], context=self.context())
        self.assert_failed(items)
        self.assertEqual(history, [])

    def test_composite_record_never_becomes_a_bridge_to_another_checker(self):
        composite = self.check(command='python3 Tools/verify_business_rules.py --strict\n'
                                       'python3 Tools/Docs/search_maintenance_logs.py --scope task')
        rerun = self.check("passed", command='python3 Tools/Docs/search_maintenance_logs.py --scope task',
                           evidence="exit 0: scan clean", result="no log errors")
        items, history = merge_verification([composite], [rerun], context=self.context())
        self.assert_failed(items)
        self.assertEqual(history, [])

    def test_compatible_legacy_and_typed_records_can_migrate_with_existing_run_evidence(self):
        command = 'python3 Tools/Docs/search_maintenance_logs.py --query old'
        old = self.check(command=command)
        new = self.check('passed', command=command, spec={"type": "maintenance_log_scan", "args": {"query": "old"}})
        items, history = merge_verification([old], [new], context=self.context())
        self.assert_failed(items, 0)
        self.assertEqual(history[0]['item'], old)

    def test_spec_only_pass_does_not_fabricate_actual_execution_evidence(self):
        old = self.check(command='', spec={"type": "maintenance_log_scan", "args": {}})
        new = {**old, 'status': 'passed', 'evidence': 'claimed success'}
        items, history = merge_verification([old], [new], context=self.context())
        self.assert_failed(items)
        self.assertEqual(history, [])

    def test_business_legacy_failure_cannot_migrate_to_a_maintenance_spec(self):
        old = self.check(command='dotnet build')
        new = self.check('passed', command='python3 Tools/Docs/search_maintenance_logs.py',
                         spec={"type": "maintenance_log_scan", "args": {}})
        items, history = merge_verification([old], [new], context=self.context())
        self.assert_failed(items)
        self.assertEqual(history, [])

    def test_legacy_known_runner_type_changes_cannot_replace_failure(self):
        old = self.check(command='python3 Tools/Docs/search_maintenance_logs.py')
        for command in ('dotnet build', 'python3 Doc/Skills/skill-health-check/scripts/check_skill_health.py --project-root . --strict'):
            with self.subTest(command=command):
                items, history = merge_verification([old], [self.check('passed', command=command)], context=self.context())
                self.assert_failed(items)
                self.assertEqual(history, [])

    def test_same_name_different_identity_cannot_clear_failure(self):
        items, history = merge_verification([self.check()], [self.check("passed", check_id="another.check")], context=self.context())
        self.assert_failed(items)
        self.assertEqual(history, [])

    def test_other_platform_same_identity_cannot_clear_failure(self):
        items, _ = merge_verification([self.check()], [self.check("passed", scope="Pawdoku/Android/linear")], context=self.context())
        self.assert_failed(items)

    def test_explicit_scope_spelling_must_match_before_replacing_failure(self):
        old = self.check(scope=" approved scope ", verification_context=self.context("run-1"))
        new = self.check("passed", scope="approved scope", evidence="exit 0: another exact scope")
        items, history = merge_verification([old], [new], context=self.context())
        self.assert_failed(items)
        self.assertEqual(history, [])
        self.assertIn(old, items)
        items, history = merge_verification([old], [{**new, "scope": old["scope"]}], context=self.context())
        self.assert_failed(items, 0)
        self.assertEqual(history[0]["item"], old)

    def test_same_identity_without_concrete_evidence_cannot_clear_failure(self):
        for missing in ("scope", "command", "evidence", "check_id"):
            with self.subTest(missing=missing):
                items, _ = merge_verification([self.check()], [self.check("passed", **{missing: ""})], context=self.context())
                self.assert_failed(items)

    def test_runner_context_is_required(self):
        for context in (None, {}, {"run_id": "run-2"}, {"source_revision": "head"}):
            with self.subTest(context=context):
                items, _ = merge_verification([self.check()], [self.check("passed")], context=context)
                self.assert_failed(items)

    def test_model_supplied_provenance_is_ignored(self):
        forged = self.check("passed", verification_context=self.context())
        items, _ = merge_verification([self.check()], [forged])
        self.assert_failed(items)
        self.assertNotIn("verification_context", items[0])

    def test_same_run_report_does_not_override_failed_observation(self):
        old = self.check(verification_context=self.context())
        items, _ = merge_verification([old], [self.check("passed")], context=self.context())
        self.assert_failed(items)

    def test_same_round_conflicting_reports_preserve_failure_in_both_orders(self):
        passed, failed = self.check("passed"), self.check()
        for updates in ([passed, failed], [failed, passed]):
            with self.subTest(updates=updates):
                items, _ = merge_verification([], updates, context=self.context())
                self.assert_failed(items)

    def test_different_worktree_does_not_close_previous_failure(self):
        old = self.check(verification_context={**self.context("run-1"), "worktree": "/task-one"})
        items, _ = merge_verification([old], [self.check("passed")], context={**self.context(), "worktree": "/task-two"})
        self.assert_failed(items)

    def test_skipped_never_resolves_failure(self):
        items, history = merge_verification([self.check()], [self.check("skipped")], context=self.context())
        self.assert_failed(items)
        self.assertEqual(history, [])

    def test_legacy_renamed_pass_needs_explicit_reference(self):
        old = {"check": "完整V6历史验证器", "result": "failed", "status": "failed"}
        new = self.check("passed", evidence="exit 0: 17 checks passed")
        items, _ = merge_verification([old], [new], context=self.context())
        self.assert_failed(items)
        new["supersedes"] = [legacy_identity(old["check"])]
        items, history = merge_verification([old], [new], context=self.context())
        self.assert_failed(items, 0)
        self.assertEqual(history[0]["item"], old)

    def test_legacy_same_name_pass_alone_never_clears_failure(self):
        old = {"check": "V6", "result": "failed", "status": "failed"}
        for new in (
            {"check": "V6", "result": "passed", "status": "passed"},
            self.check("passed", check="V6"),
        ):
            with self.subTest(new=new):
                items, _ = merge_verification([old], [new], context=self.context())
                self.assert_failed(items)

    def test_legacy_reference_does_not_clear_different_old_failure(self):
        old_v6 = {"check": "V6", "status": "failed", "result": "broken"}
        old_rank = {"check": "leaderboard", "status": "failed", "result": "broken"}
        new = self.check("passed", supersedes=[legacy_identity("V6")])
        items, history = merge_verification([old_v6, old_rank], [new], context=self.context())
        self.assert_failed(items)
        self.assertEqual([item["check"] for item in items if item["status"] == "failed"], ["leaderboard"])
        self.assertEqual(len(history), 1)

    def test_legacy_reference_is_case_and_whitespace_stable(self):
        self.assertEqual(legacy_identity("  V6  HISTORY\nCheck "), legacy_identity("v6 history check"))

    def test_old_passes_can_be_deduplicated_by_legacy_label(self):
        old = {"check": "V6", "status": "passed", "result": "old success"}
        items, history = merge_verification([old], [self.check("passed", check="V6")], context=self.context())
        self.assertEqual(len(items), 1)
        self.assertEqual(len(history), 1)

    def test_no_array_limit_discards_failures(self):
        old = [self.check(check_id=f"failure.{i}", check=f"Failure {i}") for i in range(35)]
        new = [self.check("passed", check_id=f"success.{i}", check=f"Success {i}") for i in range(30)]
        items, _ = merge_verification(old, new, context=self.context())
        self.assertEqual(len(items), 65)
        self.assert_failed(items, 35)

    def test_history_accumulates_and_inputs_are_not_mutated(self):
        previous = [self.check()]
        updates = [self.check("passed")]
        history = [{"item": {"check": "older evidence", "status": "failed"}}]
        originals = copy.deepcopy((previous, updates, history))
        _, archived = merge_verification(previous, updates, context=self.context(), history=history)
        self.assertEqual((previous, updates, history), originals)
        self.assertEqual(len(archived), 2)
        self.assertEqual(archived[0], history[0])

    def test_duplicate_report_does_not_grow_active_items(self):
        item = self.check(verification_context=self.context())
        items, history = merge_verification([item], [self.check()], context=self.context())
        self.assertEqual(items, [item])
        self.assertEqual(history, [])

    def test_result_schemas_are_strict_and_express_pending_verification(self):
        root = Path(__file__).resolve().parent.parent
        for name in ("execution.schema.json", "acceptance-fix.schema.json"):
            with self.subTest(schema=name):
                schema = json.loads((root / "schemas" / name).read_text())
                self.assertIn("ready_for_verification", schema["properties"]["outcome"]["enum"])
                self.assertIn("issues", schema["required"])
                self.assertNotIn("maxItems", schema["properties"]["verification"])
                for obj in (schema, schema["properties"]["verification"]["items"], schema["properties"]["issues"]["items"]):
                    # Stored legacy results may omit extensions. New requests
                    # compose usage, rules and collaboration strictly.
                    optional = {"knowledge_usage", "rule_contract_digest", "collaboration"} if obj is schema else {"spec"} if obj is schema["properties"]["verification"]["items"] else set()
                    self.assertEqual(set(obj["properties"]) - optional, set(obj["required"]))
                    self.assertFalse(obj["additionalProperties"])


if __name__ == "__main__":
    unittest.main()
