"""Invalid independent reports cannot silently drop their candidate findings."""
import copy
import unittest
from unittest import mock

import recheck_rejections
import review_evidence_dispatch as dispatch
import test_review_evidence_dispatch as fixtures


server = fixtures.server


class RejectedEvidenceReviewTests(unittest.TestCase):
    for _name in ("setUp", "tearDown", "seed", "seed_gap", "seed_execution_task", "quick_result", "reviewer"):
        locals()[_name] = getattr(fixtures.ReviewEvidenceTests, _name)

    def seed_prior_finding(self):
        task, digest, scope = self.seed()
        task["execution"]["previousReview"] = {
            "verdict": "needs_fix", "rule_contract_digest": digest,
            "findings": [{"file": "feature.cs", "line": 1, "severity": "P2", "title": "Saved state lost",
                          "detail": "A failed write permits a normal snapshot overwrite."}]}
        return task, digest, scope

    def report(self, task, digest, scope, *, mode="changed_detail", title="New clear-path defect", action=None, run_id="review-one"):
        def respond(*args, **kwargs):
            payload, thread = self.reviewer(task, digest, scope)(*args, **kwargs)
            execution = task["execution"]
            execution["lastCodexRun"].update(runId=run_id, outputPath=str(self.repo / f"{run_id}.json"))
            request = execution["reviewObligationRequest"]
            finding = request["obligations"][0]
            retained = copy.deepcopy(finding["finding"])
            if mode == "changed_detail":
                retained["detail"] += " The latest failure model also reaches the save path."
            payload.update(verdict="needs_fix", findings=[retained, {
                "file": "feature.cs", "line": 1, "severity": "P1", "title": title,
                "detail": "A restart clears the original board after a failed write."}],
                finding_resolution_digest=request["request_digest"],
                finding_resolutions=[{"finding_id": finding["finding_id"], "status": "needs_fix",
                    "detail": "The defect remains reachable.", "evidence_refs": ["feature.cs:1"]}])
            if mode in {"missing_coverage", "empty_pass"}:
                payload["finding_resolutions"] = []
            if mode == "empty_pass":
                payload.update(verdict="pass", findings=[])
            if action:
                action()
            return payload, thread
        return respond

    def run_report(self, task, digest, scope, **kwargs):
        with mock.patch.object(server, "run_codex_structured", side_effect=self.report(task, digest, scope, **kwargs)):
            self.assertTrue(dispatch.run(server, task["id"], task["execution"]["automaticRecovery"]["generation"]))

    def assert_unaccepted(self, task):
        execution = task["execution"]
        self.assertIsNone(execution.get("review"))
        self.assertEqual(execution["result"]["verification"][0]["status"], "skipped")
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        self.assertFalse(dispatch.recheck_prompt(server, task))

    def test_changed_finding_detail_retains_all_negatives_in_the_next_recheck_contract(self):
        task, digest, scope = self.seed_prior_finding()
        self.run_report(task, digest, scope)
        execution = task["execution"]
        saved = execution["evidenceReviewRuns"][-1]
        self.assertEqual(saved["status"], "incomplete")
        self.assertTrue(saved["errors"])
        self.assertEqual(saved["receipt"]["runId"], "review-one")
        self.assertIn("latest failure model", saved["report"]["findings"][0]["detail"])
        pending = recheck_rejections.pending_checks(execution)
        self.assertEqual(len(pending), 2)
        self.assertEqual(execution["recheckDiagnostics"]["review_candidate"], saved["candidate"])
        self.assert_unaccepted(task)

        class Captured(Exception):
            pass

        def recheck(_identity, _operation, command, _cwd, _path, slot, **kwargs):
            self.assertEqual(slot, "blockerRecheck")
            actual = execution["blockerRecheck"]["blockers"]
            self.assertTrue({row["id"] for row in pending} <= {row["id"] for row in actual})
            for row in pending:
                self.assertIn(row["id"], command[-1])
            raise Captured()

        with mock.patch.object(server, "run_codex_structured", side_effect=recheck) as model:
            with self.assertRaises(Captured):
                server._recheck_execution_blockers_once(task["id"], "")
        model.assert_called_once()
        self.assertEqual(len(recheck_rejections.pending_checks(execution)), 2)

    def test_missing_finding_coverage_preserves_new_negatives_but_empty_pass_does_not_invent_them(self):
        for mode in ("missing_coverage", "empty_pass"):
            with self.subTest(mode=mode):
                task, digest, scope = self.seed_prior_finding()
                self.run_report(task, digest, scope, mode=mode)
                saved = task["execution"]["evidenceReviewRuns"][-1]
                self.assertEqual(saved["status"], "incomplete")
                self.assertTrue(saved["errors"])
                self.assertEqual(len(recheck_rejections.pending_checks(task["execution"])),
                                 0 if mode == "empty_pass" else 2)
                self.assert_unaccepted(task)

    def test_valid_needs_fix_keeps_the_existing_repair_route(self):
        task, digest, scope = self.seed_prior_finding()
        self.run_report(task, digest, scope, mode="valid")
        execution = task["execution"]
        self.assertEqual((execution["phase"], execution["review"]["verdict"]), ("review", "needs_fix"))
        self.assertEqual(execution["evidenceReviewRuns"][-1]["status"], "complete")
        self.assertFalse(recheck_rejections.pending_checks(execution))
        self.assertTrue(server.automatic_review_recovery_eligible(task, active=True))
        self.assertFalse(task["verification"]["approved"])

    def test_candidate_cancel_and_ownership_changes_keep_only_untrusted_negatives(self):
        for change in ("candidate", "cancel", "ownership"):
            with self.subTest(change=change):
                task, digest, scope = self.seed_prior_finding()
                execution = task["execution"]

                def mutate():
                    if change == "candidate":
                        (self.repo / "feature.cs").write_text("class ChangedFeature {}\n")
                    elif change == "cancel":
                        execution["automaticRecovery"]["status"] = "paused"
                    else:
                        execution["taskChangedFiles"] = []

                self.run_report(task, digest, scope, action=mutate)
                self.assertEqual(execution["evidenceReviewRuns"][-1]["status"], "rejected")
                self.assertEqual(len(recheck_rejections.pending_checks(execution)), 2)
                self.assert_unaccepted(task)
                if change == "cancel":
                    self.assertEqual(execution["automaticRecovery"]["status"], "paused")

    def test_repeated_invalid_reports_accumulate_distinct_negatives_without_duplicates(self):
        task, digest, scope = self.seed_prior_finding()
        self.run_report(task, digest, scope, title="First new defect")
        execution = task["execution"]
        server.arm_automatic_recovery(execution, continuous=True)
        self.run_report(task, digest, scope, title="Second new defect", run_id="review-two")
        pending = recheck_rejections.pending_checks(execution)
        self.assertEqual(len(pending), 3)
        self.assertEqual(len({row["id"] for row in pending}), 3)
        self.assertTrue(any("First new defect" in row["finding"] for row in pending))
        self.assertTrue(any("Second new defect" in row["finding"] for row in pending))
        self.assertEqual(len(execution["recheckDiagnosticsHistory"]), 1)
        self.assert_unaccepted(task)

    def test_report_without_an_independent_run_receipt_is_history_only(self):
        task, digest, scope = self.seed_prior_finding()
        payload = {"verdict": "needs_fix", "rule_contract_digest": digest,
                   "findings": copy.deepcopy(task["execution"]["previousReview"]["findings"])}
        with mock.patch.object(server, "run_review", return_value=payload):
            self.assertTrue(dispatch.run(server, task["id"], task["execution"]["automaticRecovery"]["generation"]))
        self.assertFalse(recheck_rejections.pending_checks(task["execution"]))
        self.assertEqual(task["execution"]["evidenceReviewRuns"][-1]["report"], payload)
        self.assert_unaccepted(task)


if __name__ == "__main__":
    unittest.main()
