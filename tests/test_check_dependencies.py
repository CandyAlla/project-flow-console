from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import check_dependencies as dependencies
from codex_output import parse_structured_output
import task_rules
import verification_results as results


class CheckDependenciesTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        (self.root / "src").mkdir()
        (self.root / "src/logic.cs").write_text("original business logic\n")
        (self.root / "Doc").mkdir()
        (self.root / "Doc/task.md").write_text("task report\n")
        (self.root / ".gitignore").write_text("*.ignored\n")
        self.git("add", ".")
        self.git("commit", "-qm", "baseline")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True,
                              capture_output=True).stdout.decode().strip()

    def task(self, inputs=None, policy=None, confirmed=True):
        check = {"check_id": "business", "rule_ids": ["R-business"], "scope": "src behavior",
                 "phase": "implementation", "required": True, "pass_criteria": "behavior preserved"}
        if inputs is not None:
            check["input_dependencies"] = {"paths": inputs, "complete": True}
        if policy is not None:
            check["baseline_policy"] = policy
        task = {}
        task_rules.update_from_discussion(task, {"rule_contract": {
            "rules": [{"id": "R-business", "statement": "business rule", "applies_to": ["game"],
                       "excludes": [], "expected_behavior": "behavior preserved", "source": "user request"}],
            "checks": [check]}}, "now")
        task["plan"] = {"ruleContractDigest": task_rules.current_digest(task)}
        if confirmed:
            task_rules.confirm(task, "approved")
        return task

    def context(self, task, run="run-1"):
        return {"run_id": run, "worktree": str(self.root), "source_revision": results.source_fingerprint(self.root),
                "plan_revision": "approved-plan-and-materials", "rule_contract_digest": task_rules.current_digest(task),
                "check_dependencies": dependencies.observe(task, self.root)}

    def item(self, **changes):
        return {"check_id": "business", "scope": "src behavior", "status": "passed", "check": "Business",
                "command": "check src", "evidence": "actual successful check", **changes}

    def test_task_log_change_preserves_scoped_business_result_but_business_change_stales(self):
        task = self.task(["src"])
        before = self.context(task)
        items, _ = results.merge_verification([], [self.item()], context=before)
        recorded = items[0]["verification_context"]
        (self.root / "Doc/task.md").write_text("new task progress report\n")
        current = self.context(task)
        self.assertNotEqual(before["source_revision"], current["source_revision"])
        bound = task_rules.check_binding(task, "business", "src behavior")
        selected = results.context_for_check(current, self.item(), binding=bound)
        self.assertEqual(results.evidence_freshness(recorded, selected, require_run=True)["status"], "current")
        (self.root / "src/logic.cs").write_text("business behavior changed\n")
        selected = results.context_for_check(self.context(task), self.item(), binding=bound)
        self.assertEqual(results.evidence_freshness(recorded, selected)["status"], "stale")

    def test_legacy_contract_keeps_whole_worktree_freshness(self):
        task = self.task()
        items, _ = results.merge_verification([], [self.item()], context=self.context(task))
        self.assertNotIn("dependency_mode", items[0]["verification_context"])
        (self.root / "Doc/task.md").write_text("changed")
        selected = results.context_for_check(self.context(task), self.item())
        self.assertEqual(results.evidence_freshness(items[0]["verification_context"], selected)["status"], "stale")

    def test_new_discussion_binds_reviewed_local_inputs_only_after_plan_approval(self):
        contract = self.task()["ruleContract"]
        check = {**contract["checks"][0], "executor": "local_check"}
        inputs = {"checker_paths": ["Tools/check.py", "Tools/helper.py"], "config_paths": ["Config/table.json"],
                  "business_paths": ["src/logic.cs"], "consumer_paths": ["src/Caller.cs"]}
        paths = sorted(path for group in inputs.values() for path in group)
        for name in paths:
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.write_text("original " + name)
        doc_check = {**check, "check_id": "documented-data", "scope": "task data contract"}
        payload = {"rule_contract": {"rules": contract["rules"], "checks": [check, doc_check]},
                   "local_check_input_reviews": [
                       {"check_id": check["check_id"], "scope": check["scope"], "inputs": inputs},
                       {"check_id": doc_check["check_id"], "scope": doc_check["scope"],
                        "inputs": {**inputs, "config_paths": ["Doc/task.md"]}}]}
        task = {}
        approved = task_rules.normalize_discussion_check_updates(task, payload)
        task_rules.update_from_discussion(task, approved, "discussion")
        task["plan"] = {"ruleContractDigest": task_rules.plan_binding(task)}
        self.assertEqual(dependencies.observe(task, self.root), {})
        task_rules.confirm(task, "approved")
        self.assertEqual(paths, task_rules.check_binding(task, "business", "src behavior")["input_dependencies"]["paths"])
        doc_item = self.item(check_id=doc_check["check_id"], scope=doc_check["scope"])
        rows, _ = results.merge_verification([], [self.item(), doc_item], context=self.context(task))
        by_id = {row["check_id"]: row for row in rows}
        (self.root / "Doc/task.md").write_text("report edited")
        def freshness(row):
            return results.evidence_freshness(row["verification_context"],
                results.context_for_check(self.context(task), row), require_run=True)["status"]
        self.assertEqual({key: freshness(row) for key, row in by_id.items()},
                         {"business": "current", "documented-data": "stale"})
        for name in paths:
            with self.subTest(name=name):
                path = self.root / name
                original = path.read_text()
                path.write_text("changed input")
                self.assertEqual(freshness(by_id["business"]), "stale")
                path.write_text(original)

    def test_new_declarations_fail_closed_without_reclassifying_in_flight_or_older_reports(self):
        contract = self.task()["ruleContract"]
        checks = [{**contract["checks"][0], "executor": "local_check",
                   "input_dependencies": {"complete": True, "paths": ["src"]}}]
        old = {"rule_contract": {"rules": contract["rules"], "checks": checks}}
        self.assertEqual(old, task_rules.normalize_discussion_check_updates({}, old))
        inputs = {"checker_paths": ["Tools/check.py"], "config_paths": [],
                  "business_paths": ["src/logic.cs"], "consumer_paths": []}
        row = {"check_id": "business", "scope": "src behavior", "inputs": inputs}
        def normalized(check, rows):
            result = task_rules.normalize_discussion_check_updates({}, {"local_check_input_reviews": rows,
                "rule_contract": {"rules": contract["rules"], "checks": [check]}})
            return result["rule_contract"]["checks"][0]["input_dependencies"]
        for rows in ([], [row], [{**row, "inputs": {"whole_candidate_reason": "依赖 SDK 返回的配置"}}]):
            self.assertIsNone(normalized(checks[0], rows))
        uncited_caller = {**checks[0], "input_dependencies": None,
                          "pass_criteria": "核验 Tools/check.py:14 和 src/runtime/Caller.cs 的调用关系"}
        self.assertIsNone(normalized(uncited_caller, [row]))
        traced = {**row, "inputs": {**inputs, "consumer_paths": ["src/runtime"]}}
        self.assertIsNotNone(normalized(uncited_caller, [traced]))
        for executor, phase in (("independent_review", "implementation"), ("manual_acceptance", "acceptance"),
                                (None, "implementation")):
            self.assertIsNone(normalized({**checks[0], "phase": phase, "executor": executor}, [row]))
        self.assertIsNone(normalized({**checks[0], "input_dependencies": None}, [row, row]))
        self.assertIsNone(normalized(checks[0], [{**row, "scope": "different"}]))

    def test_ignored_new_and_deleted_files_and_empty_directory_change_fingerprint(self):
        original = dependencies.fingerprint(self.root, ["src"])
        for path in ("src/new.cs", "src/cache.ignored"):
            with self.subTest(path=path):
                (self.root / path).write_text("new input")
                self.assertNotEqual(original, dependencies.fingerprint(self.root, ["src"]))
                (self.root / path).unlink()
                self.assertEqual(original, dependencies.fingerprint(self.root, ["src"]))
        (self.root / "src/empty").mkdir()
        self.assertNotEqual(original, dependencies.fingerprint(self.root, ["src"]))
        (self.root / "src/empty").rmdir()
        (self.root / "src/logic.cs").unlink()
        self.assertNotEqual(original, dependencies.fingerprint(self.root, ["src"]))

    def test_missing_file_creation_is_observed(self):
        missing = dependencies.fingerprint(self.root, ["src/future.cs"])
        (self.root / "src/future.cs").write_text("created")
        self.assertNotEqual(missing, dependencies.fingerprint(self.root, ["src/future.cs"]))

    def test_symbolic_links_and_parent_escape_are_unknown(self):
        task = self.task(["src"])
        (self.root / "src/out").symlink_to(self.root.parent, target_is_directory=True)
        with self.assertRaises(ValueError):
            dependencies.fingerprint(self.root, ["src"])
        with self.assertRaises(ValueError):
            dependencies.fingerprint(self.root, ["src/out/missing"])
        observed = dependencies.observe(task, self.root)
        item = next(iter(observed.values()))
        self.assertIn("error", item)
        self.assertNotIn("dependency_revision", item)

    def test_input_observation_error_cannot_fall_back_to_global_pass(self):
        task = self.task(["src"])
        current = self.context(task)
        recorded = results.context_for_check(current, self.item())
        observation = next(iter(current["check_dependencies"].values()))
        observation.pop("dependency_revision")
        observation["error"] = "unreadable"
        selected = results.context_for_check(current, self.item())
        self.assertEqual(results.evidence_freshness(recorded, selected)["status"], "unknown")

    def test_exact_check_identity_and_server_observation_defeat_model_spoof(self):
        task = self.task(["src"])
        context = self.context(task)
        fake = self.item(verification_context={"dependency_revision": "forged", "run_id": "forged"},
                         input_dependencies={"paths": ["Doc"], "complete": True})
        items, _ = results.merge_verification([], [fake], context=context)
        self.assertNotEqual(items[0]["verification_context"]["dependency_revision"], "forged")
        self.assertEqual(items[0]["verification_context"]["run_id"], "run-1")
        wrong = results.context_for_check(context, self.item(scope="different scope"))
        self.assertNotIn("dependency_revision", wrong)
        forged, _ = results.merge_verification([], [fake])
        self.assertNotIn("verification_context", forged[0])

    def test_changed_plan_material_or_rule_stales_scoped_result(self):
        task = self.task(["src"])
        selected = results.context_for_check(self.context(task), self.item())
        for field in ("plan_revision", "rule_contract_digest", "input_paths_digest", "worktree"):
            with self.subTest(field=field):
                changed = {**selected, field: "changed"}
                self.assertEqual(results.evidence_freshness(selected, changed)["status"], "stale")

    def test_draft_or_stale_plan_cannot_supply_scoped_observation(self):
        task = self.task(["src"], confirmed=False)
        self.assertEqual(dependencies.observe(task, self.root), {})
        task_rules.confirm(task, "approved")
        task["plan"]["ruleContractDigest"] = "outdated"
        self.assertEqual(dependencies.observe(task, self.root), {})

    def test_failure_is_preserved_until_new_executed_evidence_and_acceptance_not_changed(self):
        task = self.task(["src"])
        failed, _ = results.merge_verification([], [self.item(status="failed")], context=self.context(task))
        (self.root / "Doc/task.md").write_text("report only")
        pending, history = results.merge_verification(failed, [self.item(status="skipped")], context=self.context(task, "run-2"))
        self.assertTrue(any(item["status"] == "failed" for item in pending))
        self.assertEqual(history, [])
        accepted = {"approved": False, "cases": [{"id": "manual", "status": "pending"}]}
        task["verification"] = copy.deepcopy(accepted)
        self.context(task)
        self.assertEqual(task["verification"], accepted)

    def test_commit_manifest_matches_current_without_checkout_and_sees_added_ignored_inputs(self):
        before_index = (self.root / ".git/index").read_bytes()
        head = self.git("rev-parse", "HEAD")
        baseline = dependencies.fingerprint(self.root, ["src"], revision=head)
        self.assertEqual(baseline, dependencies.fingerprint(self.root, ["src"]))
        (self.root / "src/generated.ignored").write_text("ignored input")
        self.assertNotEqual(baseline, dependencies.fingerprint(self.root, ["src"]))
        self.assertEqual(head, self.git("rev-parse", "HEAD"))
        self.assertEqual(before_index, (self.root / ".git/index").read_bytes())

    def test_same_file_read_race_fails_closed(self):
        original = dependencies._working_manifest
        calls = 0
        def changed(root, paths):
            nonlocal calls
            calls += 1
            if calls == 2:
                (self.root / "src/logic.cs").write_text("concurrent change")
            return original(root, paths)
        with mock.patch.object(dependencies, "_working_manifest", side_effect=changed), self.assertRaises(ValueError):
            dependencies.fingerprint(self.root, ["src"])

    def test_path_validation_rejects_traversal_globs_and_git_metadata(self):
        for paths in ([], ["../outside"], ["/absolute"], ["src/*"], [".git/index"], ["src/../Doc"],
                      ["src/"], ["src", "src"], ["src\x00x"], ["src\\logic.cs"]):
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                dependencies.normalize_paths(paths)

    def test_new_report_directory_spelling_is_canonical_but_legacy_hashing_stays_strict(self):
        paths = ["src/", "src", "Doc/", "future/"]
        before = dependencies.fingerprint(self.root, ["src"])
        canonical = dependencies.normalize_report_paths(paths, field="rule_contract.checks[0].input_dependencies.paths",
            path_kind=dependencies.report_path_kind(self.root))
        self.assertEqual(canonical, ["Doc", "future", "src"])
        self.assertEqual(paths, ["src/", "src", "Doc/", "future/"])
        self.assertEqual(before, dependencies.fingerprint(self.root, ["src"]))
        for operation in (dependencies.normalize_paths, dependencies.declaration_digest):
            with self.assertRaises(ValueError):
                operation(["src/"])

    def test_new_report_path_errors_identify_original_field_and_value(self):
        field = "rule_contract.checks[3].historical_sources.paths"
        for path in ("src//", "src//nested/", "../src/", "src/../Doc/", ".git/", "src/.git/config/",
                     "/absolute/", "src/logic.cs/", "src/*/", "src\\logic.cs/", "src/./"):
            with self.subTest(path=path), self.assertRaises(ValueError) as caught:
                dependencies.normalize_report_paths([path], field=field,
                    path_kind=dependencies.report_path_kind(self.root))
            self.assertIn(field + "[0]", str(caught.exception))
            self.assertIn(repr(path), str(caught.exception))
        for paths in (["src", "src"], ["src/", "src/"], ["src", "src/", "src"]):
            with self.subTest(paths=paths), self.assertRaisesRegex(ValueError, "不得重复"):
                dependencies.normalize_report_paths(paths, field=field,
                    path_kind=dependencies.report_path_kind(self.root))

    def test_new_report_uses_fixed_commit_types_instead_of_current_checkout(self):
        head = self.git("rev-parse", "HEAD")
        (self.root / "src/logic.cs").unlink()
        (self.root / "src/logic.cs").mkdir()
        field = "local_check_input_reviews[0].inputs.business_paths"
        self.assertEqual(dependencies.normalize_report_paths(["src/logic.cs/"], field=field,
            path_kind=dependencies.report_path_kind(self.root)), ["src/logic.cs"])
        with self.assertRaisesRegex(ValueError, "不是目录"):
            dependencies.normalize_report_paths(["src/logic.cs/"], field=field,
                path_kind=dependencies.report_path_kind(self.root, head))
        self.assertEqual(dependencies.normalize_report_paths(["src/", "new_directory/"], field=field,
            path_kind=dependencies.report_path_kind(self.root, head)), ["new_directory", "src"])

    def test_new_report_never_follows_symbolic_links_for_directory_suffixes(self):
        (self.root / "link").symlink_to("src", target_is_directory=True)
        self.git("add", "link")
        self.git("commit", "-qm", "symlink")
        head = self.git("rev-parse", "HEAD")
        for revision in (None, head):
            for path in ("link/", "link/logic.cs/"):
                with self.subTest(revision=revision, path=path), self.assertRaisesRegex(ValueError, "符号链接"):
                    dependencies.normalize_report_paths([path], field="inputs.paths",
                        path_kind=dependencies.report_path_kind(self.root, revision))

    def test_legacy_digest_is_unchanged_with_explicit_defaults_and_new_fields_need_approval(self):
        task = self.task()
        original = copy.deepcopy(task)
        proposal = copy.deepcopy(task["ruleContract"]["checks"][0])
        proposal.update(input_dependencies=None, baseline_policy="block")
        task_rules.update_from_discussion(task, {"rule_contract": {"rules": [], "checks": [proposal]}}, "later")
        self.assertEqual(task, original)
        proposal["input_dependencies"] = {"paths": ["src"], "complete": True}
        task_rules.update_from_discussion(task, {"rule_contract": {"rules": [], "checks": [proposal]}}, "later")
        self.assertEqual(task["ruleContract"]["status"], "draft")
        self.assertTrue(task_rules.validate_binding(task))
        self.assertEqual(dependencies.observe(task, self.root), {})

    def test_baseline_policy_requires_complete_approved_inputs(self):
        with self.assertRaises(ValueError):
            self.task(policy="record_if_unchanged")
        task = self.task(["src"], policy="record_if_unchanged")
        self.assertEqual(task_rules.check_binding(task, "business", "src behavior")["baseline_policy"], "record_if_unchanged")
        proposal = copy.deepcopy(task["ruleContract"]["checks"][0])
        proposal["input_dependencies"]["complete"] = False
        with self.assertRaises(ValueError):
            task_rules.update_from_discussion(task, {"rule_contract": {"rules": [], "checks": [proposal]}}, "later")

    def test_schema_keeps_old_stored_payloads_and_native_request_fields_strict(self):
        stored = task_rules.proposal_schema()
        check = stored["properties"]["checks"]["items"]
        self.assertNotIn("input_dependencies", check["required"])
        wrapper = {"type": "object", "additionalProperties": False, "properties": {"rule_contract": stored}, "required": []}
        native = task_rules.schema_for_rules(wrapper, enabled=True, discussion=True)
        check = native["properties"]["rule_contract"]["properties"]["checks"]["items"]
        self.assertEqual(set(check["properties"]), set(check["required"]))
        task = self.task(["src"], policy="record_if_unchanged")
        proposal = {key: task["ruleContract"][key] for key in ("rules", "checks")}
        self.assertEqual(parse_structured_output(json.dumps(proposal), stored)[0], proposal)


if __name__ == "__main__":
    unittest.main()
