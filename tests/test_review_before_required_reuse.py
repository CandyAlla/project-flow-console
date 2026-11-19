"""A completed code Review must not loop while a required runtime check waits.

All tasks, Git data and attachments are isolated fixtures. The model boundary
is mocked; the real required-check projection and resume route remain active.
"""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_recovery_routing as routing


server = routing.server


class ReviewBeforeRequiredReuseTests(unittest.TestCase):
    def setUp(self):
        self.fixture = routing.RecoveryRoutingTests(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.addCleanup(self.fixture.tearDown)
        self.repo = self.fixture.repo

    @staticmethod
    def proposal(criteria="Interrupt each persistent write and restart twice"):
        return {"rules": [{"id": "save.once", "statement": "Consume the selected level exactly once",
                    "applies_to": ["mainline"], "excludes": [],
                    "expected_behavior": "Recovery preserves the selected level and consumes once",
                    "source": "Approved runtime recovery requirement: " + criteria}],
                "checks": [{"check_id": "save.recovery", "scope": "persistent journal and cursor",
                    "phase": "implementation", "required": True, "rule_ids": ["save.once"],
                    "pass_criteria": criteria}]}

    def seed(self):
        identity = self.fixture.seed_recovery("resolved")
        task = server.TASKS[identity]
        task["source"] = {"type": "text", "text": "Preserve the selected level and consume once"}
        server.task_rules.update_from_discussion(task, {"rule_contract": self.proposal()}, "draft")
        server.task_rules.confirm(task, "approved")
        task["plan"]["ruleContractDigest"] = server.task_rules.current_digest(task)
        execution = task["execution"]
        execution["mode"] = "implementation"
        execution["result"]["rule_contract_digest"] = server.task_rules.current_digest(task)
        execution["result"]["verification"] = [{
            "check_id": "save.recovery", "scope": "persistent journal and cursor",
            "check": "Required storage interruption recovery", "status": "skipped",
            "command": "", "evidence": "", "result": "Not run on a real storage backend",
        }]
        execution["automaticRecovery"] = {"enabled": True, "generation": "fixture-generation",
            "status": "armed", "feedback": "", "checks": 0, "repairs": 0}
        self.rechecked(identity)
        return identity

    def rechecked(self, identity):
        """Represent a fresh read-only recheck; it never produces runtime evidence."""
        task = server.TASKS[identity]
        execution = task["execution"]
        server.blocking_verification_checks(task, execution["result"])
        row = next(row for row in execution["checkResults"]["items"]
                   if row.get("check_id") == "save.recovery")
        incident = self.fixture.issue("resolved")
        gap = self.fixture.issue("actionable", identity=row["recovery_issue_id"],
            finding="Storage interruption recovery still lacks actual results",
            evidence=["Original required check is skipped; no runtime results were added"],
            next_action="Run the approved storage interruption cases")
        execution["status"] = "needs_attention"
        execution["phase"] = "implementation"
        execution["recheckBlockers"] = True
        basis = server.execution_recheck_context(task, server.git_status(self.repo))
        execution["blockerRecheck"] = {
            "status": "complete", "baseline": basis,
            "requestFingerprint": server.blocker_recovery.recheck_fingerprint(task, basis),
            "blockers": [{"id": incident["id"], "finding": "Original issue"},
                         {"id": gap["id"], "finding": gap["finding"]}],
            "result": {"can_continue": True, "summary": "Only the original runtime gap remains",
                       "rule_contract_digest": server.task_rules.current_digest(task),
                       "checks": [incident, gap]},
        }

    def review_result(self, identity):
        return {"verdict": "pass", "findings": [], "summary": "Reviewed the complete delivery",
                "verification_gaps": ["Required storage interruption check remains unrun"],
                "rule_contract_digest": server.task_rules.current_digest(server.TASKS[identity])}

    def run_first_review(self, identity):
        before = server.get_task_copy(identity)
        with mock.patch.object(server, "run_review", return_value=self.review_result(identity)) as review:
            self.assertTrue(server.resume_rechecked_verification(identity))
        review.assert_called_once()
        self.assertEqual(review.call_args.kwargs["changed_files"], ["feature.cs"])
        after = server.get_task_copy(identity)
        self.assert_preserved_gate(before, after)
        return after

    def assert_preserved_gate(self, before, after):
        self.assertEqual(after["stage"], "execute")
        self.assertEqual(after["execution"]["result"], before["execution"]["result"])
        self.assertEqual(after["execution"]["result"]["outcome"], "blocked")
        self.assertEqual(after["execution"]["result"]["verification"][0]["status"], "skipped")
        self.assertEqual(after["verification"], before["verification"])
        self.assertFalse(after["verification"]["approved"])
        self.assertFalse(after["git"]["committed"])
        self.assertEqual(after["execution"]["status"], "needs_attention")

    def test_same_input_reuses_bound_review_and_keeps_required_check_blocked(self):
        identity = self.seed()
        first = self.run_first_review(identity)
        audit = first["execution"]["reviewBeforeRequiredCheck"]
        self.assertTrue(audit.get("inputBinding"))
        self.assertEqual(audit.get("reviewResult"), first["execution"]["review"])
        self.assertTrue(first["execution"]["blockerRecheck"].get("consumedAt"))
        self.assertFalse(first["execution"]["recheckBlockers"])
        self.rechecked(identity)
        before = server.get_task_copy(identity)
        with mock.patch.object(server, "run_review") as review:
            self.assertTrue(server.resume_rechecked_verification(identity))
        review.assert_not_called()
        after = server.get_task_copy(identity)
        self.assert_preserved_gate(before, after)
        self.assertEqual(after["execution"]["review"], first["execution"]["review"])
        self.assertTrue(after["execution"]["blockerRecheck"].get("consumedAt"))
        self.assertFalse(after["execution"]["recheckBlockers"])
        automatic = after["execution"]["automaticRecovery"]
        self.assertEqual(automatic["status"], "waiting_for_change")
        self.assertEqual(automatic.get("fingerprint"), server.automatic_recovery_fingerprint(after))
        with self.assertRaises(server.WorkflowError):
            server.approve_manual_verification(identity, [True] * 10, "No runtime results exist")

    def test_changed_review_inputs_require_a_new_review(self):
        for change in ("source", "plan", "scope", "rules", "attachment", "feedback", "user_input",
                       "requirement", "result", "method", "skill"):
            with self.subTest(change=change):
                identity = self.seed()
                self.run_first_review(identity)
                task = server.TASKS[identity]
                execution = task["execution"]
                if change == "source":
                    (self.repo / "feature.cs").write_text("class Feature { /* changed after Review */ }\n")
                    execution["taskChangedFileFingerprints"] = server.worktree_change_snapshot(self.repo)
                elif change == "plan":
                    (self.repo / "plan.md").write_text("# Updated approved execution details\n")
                elif change == "scope":
                    (self.repo / "another.cs").write_text("class Another {}\n")
                    execution["taskChangedFiles"].append("another.cs")
                    execution["taskChangedFileFingerprints"] = server.worktree_change_snapshot(self.repo)
                elif change == "rules":
                    server.task_rules.update_from_discussion(task, {"rule_contract": self.proposal(
                        "Check an additional interruption window")}, "updated")
                    server.task_rules.confirm(task, "approved-again")
                    task["plan"]["ruleContractDigest"] = server.task_rules.current_digest(task)
                    execution["result"]["rule_contract_digest"] = server.task_rules.current_digest(task)
                elif change == "attachment":
                    path = server.task_dir(identity) / "runtime.png"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b"new runtime observation")
                    execution["attachments"] = [{"path": str(path)}]
                elif change == "feedback":
                    execution["feedback"] = "Still loses progress on the second cold start"
                elif change == "user_input":
                    task.setdefault("userInputHistory", []).append({"role": "user", "note": "Still reproduces",
                        "source": "execution", "time": "2026-11-08T17:00:00+08:00"})
                elif change == "requirement":
                    task["source"]["text"] += "; verify reward dispatch is exactly once"
                elif change == "result":
                    execution["result"]["verification"][0]["result"] += "; a new observation needs review"
                elif change == "method":
                    execution["reviewMethod"] = "challenge"
                else:
                    path = self.repo / "Doc/Skills/code-review/SKILL.md"
                    path.write_text(path.read_text() + "\nCheck cold-start interruption observations.\n")
                self.rechecked(identity)
                before = server.get_task_copy(identity)
                with mock.patch.object(server, "run_review", return_value=self.review_result(identity)) as review:
                    self.assertTrue(server.resume_rechecked_verification(identity))
                review.assert_called_once()
                self.assert_preserved_gate(before, server.get_task_copy(identity))
                # Each subcase starts with the same isolated baseline contents.
                (self.repo / "plan.md").unlink(missing_ok=True)
                (self.repo / "another.cs").unlink(missing_ok=True)

    def test_unbound_or_changed_latest_review_cannot_reuse_an_old_pass(self):
        for change in ("no_binding", "no_snapshot", "not_complete", "needs_fix", "new_findings", "other_pass"):
            with self.subTest(change=change):
                identity = self.seed()
                self.run_first_review(identity)
                execution = server.TASKS[identity]["execution"]
                audit = execution["reviewBeforeRequiredCheck"]
                if change == "no_binding":
                    audit.pop("inputBinding", None)
                elif change == "no_snapshot":
                    audit.pop("reviewResult", None)
                elif change == "not_complete":
                    execution["reviewStatus"] = "interrupted"
                elif change == "needs_fix":
                    execution["review"] = {**self.review_result(identity), "verdict": "needs_fix",
                        "findings": [{"severity": "P2", "title": "A current defect remains"}]}
                elif change == "new_findings":
                    execution["review"]["findings"] = [{"severity": "P2", "title": "Do not trust contradictory pass"}]
                else:
                    execution["review"]["summary"] = "A different unbound Review report"
                prior = copy.deepcopy(execution["review"])
                self.rechecked(identity)
                # A fresh failing Review makes accidental reuse of the old pass visible.
                finding = {**self.review_result(identity), "verdict": "needs_fix",
                           "findings": [{"severity": "P2", "title": "Current independent finding"}]}
                with mock.patch.object(server, "run_review", return_value=finding) as review:
                    self.assertTrue(server.resume_rechecked_verification(identity))
                review.assert_called_once()
                after = server.get_task_copy(identity)
                self.assertEqual(after["execution"]["review"], finding)
                self.assertEqual(after["execution"]["reviewBeforeRequiredCheck"]["priorReview"], prior)
                self.assertEqual(after["stage"], "execute")
                self.assertFalse(after["verification"]["approved"])

    def test_actual_review_runner_can_refresh_skill_metadata_then_reuse_its_pass(self):
        identity = self.seed()
        task = server.TASKS[identity]
        task.pop("skillResolution", None)
        before = server.get_task_copy(identity)
        with mock.patch.object(server, "run_codex_structured", return_value=(self.review_result(identity), "fixture-review")) as model, \
                mock.patch.object(server, "shared_memory_context", return_value=""):
            self.assertTrue(server.resume_rechecked_verification(identity))
        model.assert_called_once()
        reviewed = server.get_task_copy(identity)
        self.assertTrue(reviewed["skillResolution"]["review"])
        self.assert_preserved_gate(before, reviewed)
        self.rechecked(identity)
        with mock.patch.object(server, "run_review") as review:
            self.assertTrue(server.resume_rechecked_verification(identity))
        review.assert_not_called()

    def test_truncated_review_scope_is_never_recorded_as_a_reusable_full_pass(self):
        identity = self.seed()
        scope = ["feature.cs", *[f"extra-{index}.cs" for index in range(80)]]
        with mock.patch.object(server, "execution_delivery_paths", return_value=scope), \
                mock.patch.object(server, "run_review", return_value=self.review_result(identity)) as review:
            self.assertTrue(server.resume_rechecked_verification(identity))
            first = server.get_task_copy(identity)
            self.assertFalse(first["execution"]["reviewBeforeRequiredCheck"].get("inputBinding"))
            self.rechecked(identity)
            self.assertTrue(server.resume_rechecked_verification(identity))
        self.assertEqual(review.call_count, 2)
        after = server.get_task_copy(identity)
        self.assert_preserved_gate(first, after)
        self.assertFalse(after["execution"]["reviewBeforeRequiredCheck"].get("inputBinding"))

    def test_reuse_rejects_new_job_or_pause_before_adoption(self):
        for change in ("job", "pause", "stage"):
            with self.subTest(change=change):
                identity = self.seed()
                self.run_first_review(identity)
                self.rechecked(identity)
                calculate = server.required_check_review_binding
                fired = False

                def binding(*args, **kwargs):
                    nonlocal fired
                    value = calculate(*args, **kwargs)
                    if not fired:
                        fired = True
                        live = server.TASKS[identity]
                        if change == "job":
                            live["activeJob"] = "another-operation"
                        elif change == "stage":
                            live["stage"] = "discuss"
                        else:
                            live["execution"]["automaticRecovery"].update(enabled=False, status="paused")
                    return value

                with mock.patch.object(server, "required_check_review_binding", side_effect=binding), \
                        mock.patch.object(server, "run_review") as review:
                    with self.assertRaises(server.WorkflowError):
                        server.resume_rechecked_verification(identity)
                review.assert_not_called()
                after = server.get_task_copy(identity)
                self.assertFalse(after["execution"]["blockerRecheck"].get("consumedAt"))
                self.assertFalse(after["verification"]["approved"])
                if change == "job":
                    self.assertEqual(after["activeJob"], "another-operation")
                elif change == "stage":
                    self.assertEqual(after["stage"], "discuss")
                else:
                    self.assertEqual(after["execution"]["automaticRecovery"]["status"], "paused")

    def test_changes_during_review_prevent_adoption_of_its_old_pass(self):
        for change in ("pause", "job", "stage", "feedback", "review"):
            with self.subTest(change=change):
                identity = self.seed()
                before = server.get_task_copy(identity)

                def reviewed(*_args, **_kwargs):
                    task = server.TASKS[identity]
                    execution = task["execution"]
                    if change == "pause":
                        execution["automaticRecovery"].update(enabled=False, status="paused")
                    elif change == "job":
                        task["activeJob"] = "another-operation"
                    elif change == "stage":
                        task["stage"] = "discuss"
                    elif change == "feedback":
                        execution["feedback"] = "New failure: still loses progress"
                    else:
                        execution["review"] = {"verdict": "needs_fix", "findings": [
                            {"severity": "P1", "title": "A newer finding must remain"}]}
                    return self.review_result(identity)

                with mock.patch.object(server, "run_review", side_effect=reviewed):
                    with self.assertRaises(server.WorkflowError):
                        server.resume_rechecked_verification(identity)
                after = server.get_task_copy(identity)
                self.assertEqual(after["execution"]["result"], before["execution"]["result"])
                self.assertFalse(after["execution"]["blockerRecheck"].get("consumedAt"))
                self.assertFalse(after["execution"]["reviewBeforeRequiredCheck"].get("passed"))
                self.assertFalse(after["verification"]["approved"])
                if change == "pause":
                    self.assertEqual(after["execution"]["automaticRecovery"]["status"], "paused")
                elif change == "job":
                    self.assertEqual(after["activeJob"], "another-operation")
                elif change == "stage":
                    self.assertEqual(after["stage"], "discuss")
                elif change == "feedback":
                    self.assertIn("New failure", after["execution"]["feedback"])
                else:
                    self.assertEqual(after["execution"]["review"]["verdict"], "needs_fix")


if __name__ == "__main__":
    unittest.main()
