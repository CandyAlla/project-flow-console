"""Per-issue dependency changes determine dispatch, without closing old failures."""
import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

import blocker_recovery as recovery
import check_dependencies
import check_results
import recovery_issue_identity


class IncrementalRecheckTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.rows = []
        self.blockers = []
        for number in range(30):
            name = f"check-{number}"
            (self.root / name).write_text("same input\n")
            identity = recovery_issue_identity.check_identity(name, "approved")
            self.blockers.append({"id": identity, "finding": f"Gap {number}"})
            self.rows.append({"check_id": name, "scope": "approved", "record_id": f"receipt-{number}",
                "route": "blocking", "status": "failed", "source": "reported", "next_step": "repair",
                "binding": {"check_id": name, "scope": "approved", "required": True,
                    "phase": "implementation", "pass_criteria": "approved check passes",
                    "input_dependencies": {"paths": [name], "complete": True}}})
        self.task = {"execution": {"checkResults": {"items": self.rows}, "result": {"verification": []}}}
        self.context = {"worktree": str(self.root), "head": "head", "code_digest": "original",
                        "plan_digest": "plan", "attachment_digest": "attachments"}

    def evidence(self):
        observations = {}
        for row in self.rows:
            paths = check_dependencies.declaration(row["binding"])
            if paths:
                observations[check_dependencies.identity(row["check_id"], row["scope"])] = {
                    "rule_contract_digest": "rules", "input_paths_digest": check_dependencies.declaration_digest(paths),
                    "dependency_revision": check_dependencies.fingerprint(self.root, paths)}
        return {"worktree": str(self.root), "source_revision": "whole-source", "plan_revision": "plan",
                "rule_contract_digest": "rules", "reuse_context_revision": "materials",
                "approved_plan_revision": "approved-plan-v1:" + "a" * 64, "check_dependencies": observations}

    def dispatch(self, previous=None, *, force=False, rejected=(), feedback=""):
        previous = previous or {}
        result = recovery.recheck_dispatch(self.task, self.context, feedback, self.blockers, previous,
            force_requested=force, rejected_checks=list(rejected), invalid_previous_report=False)
        reused = recovery.incremental_recheck_issues(self.task, self.blockers, previous, result, self.evidence())
        return result, reused

    def previous(self, status="actionable"):
        dispatch, reused = self.dispatch()
        self.assertEqual(reused, {})
        return {"status": "complete", "dispatch": dispatch, "run": {"runId": "accepted-run"},
                "result": {"checks": [{**blocker, "status": status, "evidence": ["recorded facts"],
                                        "next_action": "Waiting or approved repair"} for blocker in self.blockers]}}

    def test_one_of_thirty_changed_dependencies_only_invalidates_that_issue(self):
        previous = self.previous()
        unchanged = copy.deepcopy(previous)
        (self.root / "check-7").write_text("new code\n")
        self.context["code_digest"] = "new global digest"
        _, reused = self.dispatch(previous)
        self.assertEqual(len(reused), 29)
        self.assertNotIn(self.blockers[7]["id"], reused)
        self.assertEqual(previous, unchanged)
        self.assertTrue(all(row["status"] == "failed" for row in self.rows))

    def test_shared_dependency_changes_invalidate_all_consumers(self):
        (self.root / "shared").write_text("old")
        for row in self.rows[:3]:
            row["binding"]["input_dependencies"]["paths"].append("shared")
        previous = self.previous()
        (self.root / "shared").write_text("new")
        _, reused = self.dispatch(previous)
        self.assertEqual(len(reused), 27)

    def test_unknown_force_new_material_and_rejected_reports_are_not_reused(self):
        previous = self.previous()
        self.assertEqual(self.dispatch(previous, force=True)[1], {})
        self.assertEqual(self.dispatch(previous, feedback="实际设备仍然复现")[1], {})
        _, reused = self.dispatch(previous, rejected=[self.blockers[2]])
        self.assertEqual(len(reused), 29)
        self.assertNotIn(self.blockers[2]["id"], reused)
        self.rows[0]["binding"].pop("input_dependencies")
        self.assertNotIn(self.blockers[0]["id"], self.dispatch(previous)[1])
        previous["dispatch"].pop("issueEvidence")
        self.assertEqual(self.dispatch(previous)[1], {})

    def test_missing_declared_file_does_not_form_reusable_evidence(self):
        (self.root / "check-2").unlink()
        previous = self.previous("open")
        self.assertNotIn(self.blockers[2]["id"], self.dispatch(previous)[1])

    def test_unknown_observation_and_positive_closure_require_existing_receipt_route(self):
        for status in ("open", "actionable", "pending_verification"):
            previous = self.previous(status)
            self.assertEqual(len(self.dispatch(previous)[1]), 30)
        previous = self.previous("resolved")
        self.assertEqual(self.dispatch(previous)[1], {})
        previous = self.previous("open")
        dispatch = self.dispatch()[0]
        evidence = self.evidence()
        first = next(iter(evidence["check_dependencies"].values()))
        first["error"] = "unreadable dependency"
        reused = recovery.incremental_recheck_issues(self.task, self.blockers, previous, dispatch, evidence)
        self.assertEqual(len(reused), 29)

    def test_operation_only_input_does_not_change_evidence_but_original_is_retained(self):
        previous = self.previous("open")
        self.task["userInputHistory"] = [{"role": "user", "note": "继续", "answers": {"recovery_choice": "按建议修复并继续"}}]
        _, reused = self.dispatch(previous, feedback="继续")
        self.assertEqual(len(reused), 30)
        self.assertEqual(self.task["userInputHistory"][0]["note"], "继续")

    def test_legacy_issue_reuses_negative_only_when_entire_candidate_is_unchanged(self):
        self.blockers.append({"id": "legacy-unbound", "finding": "Old external input is unavailable"})
        previous = self.previous("open")
        dispatch, reused = self.dispatch(previous)
        self.assertEqual(len(reused), 31)
        self.assertEqual(reused["legacy-unbound"]["basisKind"], "whole_candidate")
        self.assertEqual(reused["legacy-unbound"]["issue"]["status"], "open")
        self.assertEqual(dispatch["issueEvidence"]["legacy-unbound"]["version"], 2)
        self.context["code_digest"] = "unrelated-source-edit"
        _, reused = self.dispatch(previous)
        self.assertEqual(len(reused), 30)
        self.assertNotIn("legacy-unbound", reused)

    def test_missing_dependency_declaration_keeps_whole_basis_without_inventing_scope(self):
        self.rows[0]["binding"].pop("input_dependencies")
        previous = self.previous("actionable")
        self.assertEqual(len(self.dispatch(previous)[1]), 30)
        self.assertEqual(previous["dispatch"]["issueEvidence"][self.blockers[0]["id"]]["basisKind"],
                         "whole_candidate")
        self.context["code_digest"] = "changed-source"
        self.assertNotIn(self.blockers[0]["id"], self.dispatch(previous)[1])
        self.assertEqual(len(self.dispatch(previous)[1]), 29)

    def test_whole_basis_does_not_reuse_after_new_counterexample_or_classification(self):
        self.blockers.append({"id": "legacy-unbound", "finding": "Missing input"})
        previous = self.previous("open")
        self.assertNotIn("legacy-unbound", self.dispatch(previous, feedback="真机仍失败")[1])
        self.assertNotIn("legacy-unbound", self.dispatch(previous, rejected=[self.blockers[-1]])[1])
        self.blockers[-1]["finding"] = "A new failure mode"
        self.assertNotIn("legacy-unbound", self.dispatch(previous)[1])

    def test_whole_basis_never_grants_closure_or_falls_back_from_bad_observations(self):
        self.rows[0]["binding"].pop("input_dependencies")
        previous = self.previous("resolved")
        self.assertNotIn(self.blockers[0]["id"], self.dispatch(previous)[1])
        previous = self.previous("open")
        for field in ("source_revision", "reuse_context_revision", "approved_plan_revision"):
            with self.subTest(field=field):
                evidence = self.evidence()
                evidence.pop(field)
                dispatch = self.dispatch()[0]
                reused = recovery.incremental_recheck_issues(self.task, self.blockers, previous, dispatch, evidence)
                self.assertNotIn(self.blockers[0]["id"], reused)
        evidence = self.evidence()
        next(iter(evidence["check_dependencies"].values()))["error"] = "unreadable input"
        dispatch = self.dispatch()[0]
        reused = recovery.incremental_recheck_issues(self.task, self.blockers, previous, dispatch, evidence)
        self.assertNotIn(self.blockers[0]["id"], reused)

    def test_whole_basis_preserves_distinct_negative_issues_and_source_observation(self):
        self.blockers += [{"id": "legacy-first", "finding": "first independent failure"},
                          {"id": "legacy-second", "finding": "second independent failure"}]
        previous = self.previous("open")
        reused = self.dispatch(previous)[1]
        self.assertEqual(len(reused), 32)
        evidence = self.evidence()
        evidence["source_revision"] = "source changed despite same controller code digest"
        dispatch = self.dispatch()[0]
        reused = recovery.incremental_recheck_issues(self.task, self.blockers, previous, dispatch, evidence)
        self.assertNotIn("legacy-first", reused)
        self.assertNotIn("legacy-second", reused)

    def test_filtered_prompts_expose_only_requested_rows_and_keep_ledger(self):
        before = copy.deepcopy(self.task)
        selected = {self.blockers[5]["id"]}
        text = check_results.recovery_prompt(self.task, issue_ids=selected)
        gaps = json.loads(text[text.index("\n[") + 1:])
        self.assertEqual([row["check_id"] for row in gaps], ["check-5"])
        text = check_results.recheck_evidence_prompt(self.task, issue_ids=selected)
        payload = json.loads(text[text.index("\n{") + 1:])
        self.assertEqual([row["check_id"] for row in payload["required_implementation_checks"]], ["check-5"])
        self.assertEqual(self.task, before)
        self.assertEqual(check_results.recovery_prompt(self.task, issue_ids=set()), "")
        self.assertEqual(check_results.recheck_evidence_prompt(self.task, issue_ids=set()), "")


if __name__ == "__main__":
    unittest.main()
