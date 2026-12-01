"""Approved optional baselines are observations, not failed-check waivers."""
from __future__ import annotations

import copy
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import blocker_recovery
import baseline_log_checks
import check_baselines
import check_dependencies
import check_results
import check_specs
import task_rules
import verification_results


def approve(task, *, required=False, phase="implementation", inputs=True, policy="record_if_unchanged",
            preflight=False):
    check = {"check_id": "existing-check", "rule_ids": ["R-existing"], "scope": "declared complete local inputs",
             "phase": phase, "required": required, "pass_criteria": "preserve task behavior",
             "baseline_policy": policy}
    if inputs:
        check["input_dependencies"] = {"paths": ["checks", "src"], "complete": True}
    if preflight:
        check.update(executor="local_check", preflight_spec={"type": check_specs.LOG_TYPE, "args": {"scope": "all"}},
                     input_dependencies={"paths": ["Doc", baseline_log_checks.SCANNER], "complete": True})
    task_rules.update_from_discussion(task, {"rule_contract": {
        "rules": [{"id": "R-existing", "statement": "Optional unchanged baseline remains separately tracked",
                   "applies_to": ["test"], "excludes": [], "expected_behavior": "Required behavior remains tested",
                   "source": "explicit approved fixture requirement"}], "checks": [check]}}, "now")
    task.setdefault("plan", {}).update(approved=True, ruleContractDigest=task_rules.plan_binding(task))
    task_rules.confirm(task, "approved")


class CheckBaselineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="check-baseline-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        (self.root / "checks").mkdir()
        (self.root / "checks/check.py").write_text("raise AssertionError('existing issue')\n")
        (self.root / "src").mkdir()
        (self.root / "src/logic.cs").write_text("original local inputs\n")
        (self.root / ".gitignore").write_text("*.ignored\n")
        self.git("add", ".")
        self.git("commit", "-qm", "pre-implementation baseline")
        self.head = self.git("rev-parse", "HEAD")
        self.task = {"id": "isolated-baseline", "worktree": {"path": str(self.root)},
                     "execution": {}, "verification": {"approved": False}}
        approve(self.task)
        self.context = {"worktree": str(self.root), "head": self.head, "code_digest": "current-content",
                        "plan_digest": "approved-plan-content", "attachment_digest": ""}
        self.capture()
        self.result = self.failure()

    def git(self, *arguments):
        return subprocess.run(["git", *arguments], cwd=self.root, check=True,
                              capture_output=True, text=True).stdout.strip()

    def capture(self):
        baseline = check_baselines.capture(self.task, self.head, input_basis=self.context)
        self.task["execution"]["checkBaseline"] = baseline
        return baseline

    def evidence_context(self):
        return {"run_id": "actual-run-1", "worktree": str(self.root),
                "source_revision": verification_results.source_fingerprint(self.root),
                "plan_revision": self.context["plan_digest"], "rule_contract_digest": task_rules.current_digest(self.task),
                "check_dependencies": check_dependencies.observe(self.task, self.root)}

    def failure(self):
        check = {"check_id": "existing-check", "scope": "declared complete local inputs",
                 "check": "existing optional check", "status": "failed", "command": "python3 checks/check.py",
                 "evidence": "actual-run-1 exit 1: existing issue", "result": "original failure"}
        rows, history = verification_results.merge_verification([], [check], context=self.evidence_context())
        return {"verification": rows, "verification_history": history, "manual_cases": [],
                "rule_contract_digest": task_rules.current_digest(self.task)}

    def classify(self):
        return check_baselines.classify(self.task, self.result, self.context)

    def test_optional_unchanged_inputs_only_become_notice_and_original_failure_remains(self):
        original = copy.deepcopy((self.task, self.result))
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        projection = check_results.build(self.task, self.result, self.context, assessments=[assessment],
                                         verification_context=self.evidence_context())
        row = projection["items"][0]
        self.assertEqual((row["status"], row["route"], row["source"]), ("failed", "notice", "observed"))
        self.assertIn("批准依赖与实施前基线一致", row["reason"])
        self.assertNotIn("实际复跑", row["reason"])
        self.assertTrue(any("未重新执行" in value for value in assessment["evidence"]))
        self.assertEqual((self.task, self.result), original)
        self.assertFalse(self.task["verification"]["approved"])

    def test_required_implementation_and_acceptance_cannot_use_optional_observation(self):
        old_observation = self.classify()
        for phase in ("implementation", "acceptance"):
            with self.subTest(phase=phase):
                approve(self.task, required=True, phase=phase)
                self.assertIsNone(check_baselines.capture(self.task, self.head, input_basis=self.context))
                self.assertIsNone(self.classify())
                # Even a once-valid observation cannot override the current required binding.
                projection = check_results.build(self.task, self.result, self.context, assessments=[old_observation],
                                                 verification_context=self.evidence_context())
                self.assertEqual(projection["items"][0]["route"], "blocking")

    def test_optional_acceptance_also_cannot_capture_or_reuse_baseline(self):
        old_observation = self.classify()
        approve(self.task, required=False, phase="acceptance")
        self.assertIsNone(check_baselines.capture(self.task, self.head, input_basis=self.context))
        projection = check_results.build(self.task, self.result, self.context, assessments=[old_observation],
                                         verification_context=self.evidence_context())
        self.assertEqual(projection["items"][0]["route"], "blocking")

    def test_dependency_change_after_classification_cannot_override_new_stale_context(self):
        assessment = self.classify()
        original_result = copy.deepcopy(self.result)
        for changed_path in ("src/new.ignored", "src/logic.cs"):
            with self.subTest(path=changed_path):
                target = self.root / changed_path
                original_text = target.read_text() if target.exists() else None
                target.write_text("changed after baseline classification\n")
                projected = check_results.build(self.task, self.result, self.context, assessments=[assessment],
                                                verification_context=self.evidence_context())
                row = projected["items"][0]
                self.assertEqual((row["status"], row["route"], row["source"]), ("failed", "blocking", "reported"))
                self.assertEqual(row["freshness"]["status"], "stale")
                self.assertEqual(self.result, original_result)
                if original_text is None:
                    target.unlink()
                else:
                    target.write_text(original_text)

    def test_blank_or_nontext_original_evidence_cannot_be_replaced_by_observer_explanation(self):
        for evidence in ("", "   ", None, [], ["observer text is not original text evidence"], {"result": "failed"}):
            with self.subTest(evidence=evidence):
                result = copy.deepcopy(self.result)
                result["verification"][0]["evidence"] = evidence
                self.assertIsNone(check_baselines.classify(self.task, result, self.context))
                projected = check_results.build(self.task, result, self.context,
                                                verification_context=self.evidence_context())
                self.assertEqual(projected["items"][0]["route"], "blocking")
                self.assertEqual(result["verification"][0]["evidence"], evidence)

    def test_unrelated_edit_or_commit_does_not_expire_valid_scoped_observation(self):
        assessment = self.classify()
        (self.root / "task-log.md").write_text("new task bookkeeping\n")
        self.git("add", "task-log.md")
        self.git("commit", "-qm", "unrelated task log")
        current = {**self.context, "head": self.git("rev-parse", "HEAD"), "code_digest": "different-global-content"}
        self.assertTrue(check_baselines.current_inputs_match(assessment, self.root))
        self.assertTrue(check_baselines.matches(self.result["verification"][0], assessment, current))
        (self.root / "src/logic.cs").write_text("changed actual dependency\n")
        self.assertFalse(check_baselines.current_inputs_match(assessment, self.root))

    def test_unapproved_draft_or_missing_complete_declaration_never_excludes(self):
        self.task["plan"]["approved"] = False
        self.assertIsNone(self.classify())
        self.task["plan"]["approved"] = True
        self.task["ruleContract"]["status"] = "draft"
        self.assertIsNone(check_baselines.capture(self.task, self.head, input_basis=self.context))
        for inputs in (False, True):
            task = {"id": "other", "worktree": {"path": str(self.root)}, "execution": {}}
            approve(task, inputs=inputs, policy="block")
            self.assertIsNone(check_baselines.capture(task, self.head, input_basis=self.context))
        with self.assertRaises(ValueError):
            approve({"id": "incomplete"}, inputs=False, policy="record_if_unchanged")

    def test_plan_rule_and_user_changes_invalidate_baseline(self):
        original = copy.deepcopy((self.task, self.context))
        self.context["plan_digest"] = "new-requirement-material"
        self.assertIsNone(self.classify())
        self.task, self.context = copy.deepcopy(original)
        blocker_recovery.record_user_input(self.task, source="execution", note="Now repair the historical issue",
                                           created_at="2026-11-05T00:00:00+00:00")
        self.assertIsNone(self.classify())
        self.task, self.context = copy.deepcopy(original)
        approve(self.task, required=True)
        self.assertIsNone(self.classify())

    def test_repeated_identical_user_instruction_does_not_invalidate_baseline(self):
        blocker_recovery.record_user_input(self.task, source="execution", note="Proceed within the approved scope",
                                           created_at="2026-11-05T00:00:00+00:00", context={"head": "first"})
        self.capture()
        expected = copy.deepcopy(self.task["execution"]["checkBaseline"])
        blocker_recovery.record_user_input(self.task, source="execution", note="Proceed within the approved scope",
                                           created_at="2026-11-05T01:00:00+00:00", context={"head": "later"})
        self.assertFalse(check_baselines.scope_requires_checks(self.task))
        self.assertIsNotNone(self.classify())
        self.assertEqual(self.task["execution"]["checkBaseline"], expected)

    def test_new_modified_deleted_and_ignored_dependencies_invalidate_observation(self):
        assessment = self.classify()
        original_text = (self.root / "src/logic.cs").read_text()
        for mutation in ("modify", "delete", "new", "ignored"):
            with self.subTest(mutation=mutation):
                if mutation == "modify":
                    (self.root / "src/logic.cs").write_text("changed")
                elif mutation == "delete":
                    (self.root / "src/logic.cs").unlink()
                else:
                    (self.root / ("src/added.ignored" if mutation == "ignored" else "src/added.cs")).write_text("new")
                self.assertIsNone(self.classify())
                self.assertFalse(check_baselines.current_inputs_match(assessment, self.root))
                (self.root / "src/logic.cs").write_text(original_text)
                for name in ("src/added.ignored", "src/added.cs"):
                    (self.root / name).unlink(missing_ok=True)
        self.assertTrue(check_baselines.current_inputs_match(assessment, self.root))

    def test_unrelated_task_log_does_not_invalidate_complete_approved_inputs(self):
        (self.root / "task-log.md").write_text("implementation progress; no behavior change\n")
        self.assertIsNotNone(self.classify())

    def test_symlink_is_unknown_and_original_failure_stays_blocking(self):
        assessment = self.classify()
        (self.root / "src/escape").symlink_to(self.root.parent, target_is_directory=True)
        self.assertIsNone(self.classify())
        self.assertFalse(check_baselines.current_inputs_match(assessment, self.root))
        self.assertEqual(self.result["verification"][0]["status"], "failed")

    def test_preexisting_dirty_dependency_cannot_be_adopted_as_clean_baseline(self):
        (self.root / "src/logic.cs").write_text("already modified before initial request")
        self.assertIsNone(check_baselines.capture(self.task, self.head, input_basis=self.context))

    def test_no_actual_run_or_model_invented_input_fingerprint_cannot_exclude(self):
        for field in ("run_id", "dependency_revision", "dependency_mode", "rule_contract_digest"):
            with self.subTest(field=field):
                result = copy.deepcopy(self.result)
                result["verification"][0]["verification_context"].pop(field)
                self.assertIsNone(check_baselines.classify(self.task, result, self.context))
        invented = copy.deepcopy(self.result)
        invented["verification"][0]["verification_context"]["dependency_revision"] = "model says unchanged"
        self.assertIsNone(check_baselines.classify(self.task, invented, self.context))

    def test_report_from_other_worktree_or_old_plan_cannot_certify_current_baseline(self):
        for field, value in (("worktree", str(self.root / "another-repo")), ("plan_revision", "old-plan")):
            with self.subTest(field=field):
                result = copy.deepcopy(self.result)
                result["verification"][0]["verification_context"][field] = value
                self.assertIsNone(check_baselines.classify(self.task, result, self.context))

    def test_same_id_wrong_scope_and_new_failed_result_do_not_match_prior_observation(self):
        assessment = self.classify()
        original = self.result["verification"][0]
        for changed in ({**original, "scope": "another scope"}, {**original, "evidence": "new independent failure"}):
            self.assertFalse(check_baselines.matches(changed, assessment, self.context))


class BaselineCaptureLifecycleTests(unittest.TestCase):
    def setUp(self):
        import test_controller as controller
        self.controller = controller
        self.server = controller.server
        controller.ControllerTests.setUp(self)
        (self.repo / "checks").mkdir()
        (self.repo / "checks/check.py").write_text("raise AssertionError('legacy')\n")
        (self.repo / "src").mkdir()
        (self.repo / "src/logic.cs").write_text("unchanged local input\n")
        controller.run(["git", "add", "checks", "src"], self.repo)
        controller.run(["git", "commit", "-m", "fixture baseline"], self.repo)
        self.task_id = controller.ControllerTests.seed_execution_task(self)
        approve(self.server.TASKS[self.task_id])

    def tearDown(self):
        self.controller.ControllerTests.tearDown(self)

    def test_first_request_feedback_is_included_before_baseline_capture(self):
        self.server.prepare_execution_request(self.task_id, False, feedback="Proceed within the approved scope")
        task = self.server.get_task_copy(self.task_id)
        self.assertTrue(task["execution"]["checkBaselineCaptured"])
        self.assertIn("checkBaseline", task["execution"])
        self.assertFalse(check_baselines.scope_requires_checks(task))

    def test_retry_after_new_commit_never_moves_preimplementation_baseline(self):
        self.server.prepare_execution_request(self.task_id, False)
        first = copy.deepcopy(self.server.get_task_copy(self.task_id)["execution"]["checkBaseline"])
        (self.repo / "src/logic.cs").write_text("new behavior\n")
        self.controller.run(["git", "add", "src"], self.repo)
        self.controller.run(["git", "commit", "-m", "user implementation"], self.repo)
        self.server.prepare_execution_request(self.task_id, True)
        current = self.server.get_task_copy(self.task_id)["execution"]["checkBaseline"]
        self.assertEqual(current, first)
        self.assertNotEqual(current["head"], self.server.git_status(self.repo)["head"])

    def test_existing_result_or_prior_run_never_backfills_baseline(self):
        for field, value in (("result", {"outcome": "partial"}), ("lastCodexRun", {"runId": "old"}),
                             ("taskChangedFiles", ["src/logic.cs"])):
            with self.subTest(field=field):
                task = self.server.TASKS[self.task_id]
                task["execution"].update(result=None, lastCodexRun=None, taskChangedFiles=[])
                task["execution"].pop("checkBaselineCaptured", None)
                task["execution"].pop("checkBaseline", None)
                task["execution"][field] = value
                self.server.prepare_execution_request(self.task_id, False)
                self.assertNotIn("checkBaseline", self.server.get_task_copy(self.task_id)["execution"])

    def test_fixed_preflight_is_persisted_before_writes_and_reuse_observes_dependencies(self):
        import hashlib
        from test_baseline_log_checks import SCANNER

        task = self.server.TASKS[self.task_id]
        scanner = self.repo / baseline_log_checks.SCANNER
        scanner.parent.mkdir(parents=True)
        scanner.write_text(SCANNER)
        old_log = self.repo / "Doc/logs/legacy.md"
        old_log.parent.mkdir(parents=True)
        old_log.write_text("invalid timestamp")
        self.controller.run(["git", "add", "Doc", "Tools"], self.repo)
        self.controller.run(["git", "commit", "-m", "fixed log inputs"], self.repo)
        task["plan"].update(markdown="# Approved Plan\n## Scope\nPreserve task behavior.",
                            result={"delivery_kind": "implementation", "scope": ["Preserve task behavior"]})
        approve(task, preflight=True)
        self.server.prepare_execution_request(self.task_id, False)
        digest = hashlib.sha256(scanner.read_bytes()).hexdigest()
        self.assertNotIn("checkPreflight", task["execution"])
        with mock.patch.object(baseline_log_checks, "TRUSTED_SCANNER_SHA256", {digest}):
            self.server.prepare_initial_check_baseline(self.server.get_task_copy(self.task_id))
            key = check_dependencies.identity("existing-check", "declared complete local inputs")
            receipt = copy.deepcopy(task["execution"]["checkPreflight"][key])
            self.assertEqual(receipt.get("status"), "failed", receipt)
            self.assertEqual(receipt["errors"], ["Doc/logs/legacy.md: updated 不是带时区的 ISO 时间"])
            with mock.patch.object(baseline_log_checks, "preflight", side_effect=AssertionError("already captured")):
                self.server.prepare_initial_check_baseline(self.server.get_task_copy(self.task_id))
                self.assertEqual(task["execution"]["checkPreflight"][key], receipt)
                (self.repo / "src/logic.cs").write_text("unrelated change")
                check = {"check": "Maintenance logs", "check_id": "existing-check",
                         "scope": "declared complete local inputs", "status": "failed",
                         "command": "", "spec": receipt["spec"], "evidence": "existing metadata error"}
                def projection():
                    context = self.server.execution_recheck_context(task, self.server.git_status(self.repo))
                    fresh = self.server.verification_evidence_context(task, self.repo, context)
                    result = {"verification": [check], "rule_contract_digest": task_rules.current_digest(task)}
                    assessment = check_baselines.classify(task, result, context)
                    return check_results.build(task, result, context, assessments=[assessment],
                                               verification_context=fresh)["items"][0]
                context = self.server.verification_evidence_context(task, self.repo)
                check["verification_context"] = verification_results.context_for_check(
                    {**context, "run_id": "actual-run-1"}, check)
                self.assertEqual((projection()["route"], check["status"]), ("notice", "failed"))
                old_log.write_text("new invalid timestamp")
                row = projection()
                self.assertEqual(row["route"], "blocking")
                self.assertTrue(any("检查输入或当前检查回执已变化" in evidence for evidence in row["evidence"]))
                self.assertEqual(task["execution"]["checkPreflight"][key], receipt)

    def test_undeclared_or_untrusted_checker_cannot_run_at_start(self):
        with mock.patch.object(baseline_log_checks, "preflight", side_effect=AssertionError("not declared")):
            self.server.prepare_execution_request(self.task_id, False)
            self.server.prepare_initial_check_baseline(self.server.get_task_copy(self.task_id))
        scanner = self.repo / baseline_log_checks.SCANNER
        scanner.parent.mkdir(parents=True)
        scanner.write_text("raise AssertionError('untrusted checker')\n")
        self.controller.run(["git", "add", "Tools"], self.repo)
        self.controller.run(["git", "commit", "-m", "untrusted scanner"], self.repo)
        head = self.server.git_status(self.repo)["head"]
        revision = check_dependencies.fingerprint(self.repo, ["Doc", baseline_log_checks.SCANNER], revision=head)
        with mock.patch.object(baseline_log_checks, "_report", side_effect=AssertionError("not trusted")):
            with self.assertRaisesRegex(ValueError, "尚未受信任"):
                baseline_log_checks.preflight(self.repo.resolve(), head, ["Doc", baseline_log_checks.SCANNER], revision)


if __name__ == "__main__":
    unittest.main()
