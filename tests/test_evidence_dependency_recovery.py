"""Scoped evidence survives progress notes, never changed approval or inputs."""
import copy
import hashlib
import json
import unittest

import task_rules
import verification_results as results
import test_check_dependencies as dependencies_fixture
import test_verification_reuse_context as reuse_fixture


class EvidenceDependencyRecoveryTests(unittest.TestCase):
    for _name in ("setUp", "git", "task", "context", "item"):
        locals()[_name] = getattr(dependencies_fixture.CheckDependenciesTests, _name)

    def approved_task(self, paths=("src",)):
        task = self.task(list(paths) if paths else None)
        task["plan"].update(approved=True, markdown="# Approved behavior\n",
                            result={"markdown": "# Approved behavior\n"},
                            finalPath=str(self.root / "Doc/task.md"))
        return task

    def current(self, task, *, run="check-1", reuse="original-material-and-feedback"):
        context = self.context(task, run)
        # Full Plan observations intentionally continue changing for run guards.
        context["plan_revision"] = hashlib.sha256(
            (json.dumps(task["plan"], sort_keys=True) + (self.root / "Doc/task.md").read_text()).encode()).hexdigest()
        context["reuse_context_revision"] = reuse
        context["approved_plan_revision"] = results.approved_plan_revision(task, reuse)
        return context

    def record(self, task):
        context = self.current(task)
        rows, _ = results.merge_verification([], [self.item()], context=context)
        return rows[0], context

    def selected(self, task, context):
        return results.context_for_check(context, self.item(),
                                        binding=task_rules.check_binding(task, "business", "src behavior"))

    def test_progress_note_keeps_original_successful_run_and_history(self):
        task = self.approved_task()
        row, before = self.record(task)
        (self.root / "Doc/task.md").write_text("Added implementation progress and acceptance instructions\n")
        task["plan"]["result"]["summary"] = "Later implementation status"
        current = self.current(task, run="new-report")
        self.assertNotEqual(before["plan_revision"], current["plan_revision"])
        self.assertNotEqual(before["source_revision"], current["source_revision"])
        self.assertEqual(results.evidence_freshness(row["verification_context"],
            self.selected(task, current), require_run=True)["status"], "current")
        active, history = results.merge_verification([row], [self.item(status="skipped", evidence="")],
                                                      context=current)
        self.assertEqual(active, [row])
        self.assertEqual(active[0]["verification_context"]["run_id"], "check-1")
        self.assertEqual(history[0]["disposition"], "not_rerun_current_evidence")

    def test_changed_business_dependency_or_declared_plan_stales(self):
        for paths, changed in ((["src"], "src/logic.cs"), (["src", "Doc/task.md"], "Doc/task.md")):
            with self.subTest(paths=paths):
                task = self.approved_task(paths)
                row, _ = self.record(task)
                (self.root / changed).write_text("Actual declared input changed\n" + str(paths))
                freshness = results.evidence_freshness(row["verification_context"],
                                                       self.selected(task, self.current(task)))
                self.assertEqual(freshness["status"], "stale")
                self.assertIn("检查输入版本已变化", freshness["reasons"])

    def test_new_approved_body_and_external_materials_stale(self):
        task = self.approved_task()
        row, _ = self.record(task)
        for change in ("approved_body", "external_material", "user_feedback", "attachment", "timing_amendment"):
            with self.subTest(change=change):
                changed = copy.deepcopy(task)
                reuse = "original-material-and-feedback"
                if change == "approved_body":
                    changed["plan"]["markdown"] = changed["plan"]["result"]["markdown"] = "New approved behavior"
                else:
                    reuse = "new-" + change
                current = self.selected(changed, self.current(changed, reuse=reuse))
                self.assertEqual(results.evidence_freshness(row["verification_context"], current)["status"], "stale")

    def test_missing_or_conflicting_approval_cannot_reuse_scoped_evidence(self):
        task = self.approved_task()
        row, _ = self.record(task)
        for kind in ("unapproved", "body_missing", "body_conflict", "rule_binding", "reuse_missing"):
            with self.subTest(kind=kind):
                changed = copy.deepcopy(task)
                if kind == "unapproved": changed["plan"]["approved"] = False
                elif kind == "body_missing":
                    changed["plan"].pop("markdown")
                    changed["plan"]["result"].pop("markdown")
                elif kind == "body_conflict": changed["plan"]["result"]["markdown"] = "Unapproved conflict"
                elif kind == "rule_binding": changed["plan"]["ruleContractDigest"] = "outdated"
                current = self.current(changed, reuse="" if kind == "reuse_missing" else "original-material-and-feedback")
                self.assertEqual(current["approved_plan_revision"], "")
                selected = self.selected(changed, current)
                self.assertNotEqual(results.evidence_freshness(row["verification_context"], selected)["status"], "current")
                active, _ = results.merge_verification([row], [self.item(status="skipped", evidence="")], context=current)
                self.assertIn("skipped", [r["status"] for r in active])

    def test_unknown_approval_never_starts_current_even_with_identical_full_plan(self):
        task = self.approved_task()
        task["plan"]["approved"] = False
        selected = self.selected(task, self.current(task))
        self.assertEqual(results.evidence_freshness(selected, selected)["status"], "unknown")

    def test_legacy_or_undeclared_inputs_keep_full_plan_validation(self):
        for kind in ("no_dependencies", "old_context"):
            with self.subTest(kind=kind):
                task = self.approved_task(None if kind == "no_dependencies" else ["src"])
                old = self.current(task)
                current = {**old, "plan_revision": "progress-note-changed"}
                if kind == "old_context":
                    old.pop("approved_plan_revision")
                    current.pop("approved_plan_revision")
                self.assertEqual(results.evidence_freshness(self.selected(task, old),
                    self.selected(task, current))["status"], "stale")

    def test_old_full_plan_receipts_are_not_backfilled_to_new_authority(self):
        task = self.approved_task()
        old = self.current(task)
        old.pop("approved_plan_revision")
        prior = self.selected(task, old)
        current = self.selected(task, self.current(task))
        self.assertNotEqual(results.evidence_freshness(prior, current)["status"], "current")

    def test_unknown_inputs_and_real_failures_are_not_hidden(self):
        task = self.approved_task()
        row, _ = self.record(task)
        (self.root / "src/unsafe").symlink_to(self.root.parent, target_is_directory=True)
        current = self.current(task)
        self.assertEqual(results.evidence_freshness(row["verification_context"],
            self.selected(task, current))["status"], "unknown")
        failed = {**row, "status": "failed"}
        active, _ = results.merge_verification([failed], [self.item(status="skipped", evidence="")], context=current)
        self.assertIn("failed", [r["status"] for r in active])


class ScopedPlanControllerTests(unittest.TestCase):
    for _name in ("context", "receipt", "reconcile", "assert_pending"):
        locals()[_name] = getattr(reuse_fixture.VerificationReuseContextTests, _name)

    def setUp(self):
        reuse_fixture.VerificationReuseContextTests.setUp(self)
        check = copy.deepcopy(self.task["ruleContract"]["checks"][0])
        check["input_dependencies"] = {"paths": ["README.md"], "complete": True}
        task_rules.update_from_discussion(self.task, {"rule_contract": {"rules": [], "checks": [check]}}, "scoped")
        task_rules.confirm(self.task, "scoped-approval")
        self.task["plan"]["ruleContractDigest"] = task_rules.current_digest(self.task)

    def recorded(self):
        context = self.context("actual-original-run")
        row = self.receipt(context)
        rows, _ = results.merge_verification([], [row], context=context)
        return rows[0], context

    def test_real_controller_note_change_preserves_scoped_check_and_global_guard(self):
        old, before = self.recorded()
        self.plan.write_text(self.plan.read_text() + "\nLater execution evidence and pending acceptance steps\n")
        current = self.context("later-report")
        self.assertNotEqual(before["plan_revision"], current["plan_revision"])
        self.assertEqual(before["approved_plan_revision"], current["approved_plan_revision"])
        result, blockers, rows = self.reconcile(old, current)
        self.assertEqual(blockers, [])
        self.assertEqual(result["verification"], [old])
        self.assertTrue(all(row["route"] == "passed" for row in rows))

    def test_real_controller_external_source_change_still_requires_new_check(self):
        old, before = self.recorded()
        self.material.write_text("New externally supplied failure reproducer\n")
        current = self.context("new-material-not-checked")
        self.assertNotEqual(before["approved_plan_revision"], current["approved_plan_revision"])
        self.assert_pending(old, current)

    def test_real_controller_business_change_still_requires_new_check(self):
        old, _ = self.recorded()
        (self.fixture.repo / "README.md").write_text("The approved input changed\n")
        self.assert_pending(old, self.context("new-input-not-checked"))

    def test_real_controller_saved_approval_change_still_requires_new_check(self):
        old, before = self.recorded()
        self.task["plan"]["markdown"] = "# New saved approved behavior\n"
        current = self.context("new-approved-intent-not-checked")
        self.assertNotEqual(before["approved_plan_revision"], current["approved_plan_revision"])
        self.assert_pending(old, current)


if __name__ == "__main__":
    unittest.main()
