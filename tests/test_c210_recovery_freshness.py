"""Late blocker and Review replies must still match the C210 evidence they received."""
import copy
import unittest
from unittest.mock import patch

import baseline_c210_compound_checks as c210
import test_baseline_log_recovery as fixtures


server = fixtures.server


class C210RecoveryFreshnessTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.BaselineLogRecoveryTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.task_id = self.fixture.seed_completed_recheck()
        self.task = server.TASKS[self.task_id]
        self.execution = self.task["execution"]
        self.external = self.fixture.root.resolve() / "reviewed-companion.txt"
        self.external.write_bytes(b"independently checked original")
        root = self.fixture.repo.resolve()
        basis = server.execution_recheck_context(self.task, server.git_status(root))
        row = self.execution["result"]["verification"][-1]
        row.update(check_id=c210.CHECK_ID, scope=c210.SCOPE, command=c210.SCAN + "\n" + c210.COMPANION)
        row_digest = c210.logs._signature(row)
        self.receipt = {
            "kind": c210.KIND, "task_id": self.task_id, "basis": basis,
            "runner_sha256": c210._runner_digest(),
            "checks": [{"check_id": row["check_id"], "scope": row["scope"], "signature": row_digest}],
            "evidence": ["distinctive C210 companion observation"],
            "affected_paths": [],
            "business_receipts": {"context": server.verification_evidence_context(self.task, root, basis)},
            "observation": {
                "files": {str(self.external): [c210._sha(self.external.read_bytes()), self.external.stat().st_mode]},
                "source_exclusions": [], "source_revision": {"source_revision": c210._fresh_source(root, [])},
                "refs": {}, "log_inputs_revision": c210._log_inputs_revision(root),
            },
        }
        # Supply isolated historical admission inputs. File freshness, controller
        # prompt assembly, report adoption and the rejection history remain real.
        for name, kwargs in (
            ("REVIEWED_ROW_SHA256", {"new": row_digest}),
            ("scope_requires_compound", {"return_value": False}),
            ("current_task_matches", {"return_value": True}),
            ("classify", {"return_value": self.receipt}),
        ):
            override = patch.object(c210, name, **kwargs)
            override.start()
            self.addCleanup(override.stop)
        self.execution["baselineC210CompoundAssessment"] = copy.deepcopy(self.receipt)

    def test_review_rejects_report_when_observed_external_file_changes(self):
        report = {"verdict": "pass", "summary": "Reviewed the current feature", "findings": [], "verification_gaps": []}

        def delayed_reply(*args, **kwargs):
            self.assertIn(self.receipt["evidence"][0], args[2][-1])
            self.external.write_bytes(b"changed while reviewer was running")
            return report, "review-thread"

        with patch.object(server, "run_codex_structured", side_effect=delayed_reply), \
                self.assertRaisesRegex(server.WorkflowError, "C210 复合检查依据已变化"):
            server.run_review(self.task_id, changed_files=[self.fixture.code_path])
        self.assertTrue(self.execution["requiresFreshReviewSession"])
        self.assertEqual(self.execution["rejectedReviewHistory"][-1]["result"], report)
        self.assertNotEqual(self.execution.get("review"), report)

    def test_blocker_recheck_rejects_reply_before_adopting_changed_evidence(self):
        self.execution["forceBlockerRecheck"] = True
        ledger = copy.deepcopy(self.execution["result"]["verification"])

        def delayed_reply(*args, **kwargs):
            self.assertIn(self.receipt["evidence"][0], args[2][-1])
            self.external.unlink()
            request = self.execution["blockerRecheck"]
            checks = [dict(item, status="resolved", evidence=["Source was reviewed"], next_action="Continue review")
                      for item in request["blockers"]]
            return {"can_continue": True, "summary": "Checked the recorded inputs", "checks": checks}, None

        with patch.object(server, "run_codex_structured", side_effect=delayed_reply), \
                self.assertRaisesRegex(server.RecheckContextChanged, "C210 复合检查依据已变化"):
            server._recheck_execution_blockers_once(self.task_id, "")
        self.assertEqual(self.execution["blockerRecheck"]["status"], "error")
        self.assertNotIn("reportedResult", self.execution["blockerRecheck"])
        self.assertEqual(self.execution["result"]["verification"], ledger)

    def test_unchanged_receipt_matches_with_and_without_get_indexes(self):
        saved = server.baseline_prompt_evidence(self.receipt)
        _, supplied = server.baseline_review_material(self.task)
        self.assertEqual(saved, supplied)
        self.assertTrue(server.c210_prompt_evidence_current(self.task, supplied))
        self.external.unlink()
        self.assertFalse(server.c210_prompt_evidence_current(self.task, supplied))

    def assert_execution_rejects_changed_companion(self, *, before_model):
        self.execution.update(phase="review", status="interrupted", recheckBlockers=False)
        self.execution.pop("blockerRecheck", None)
        report = {"verdict": "pass", "summary": "Reviewed source", "findings": [], "verification_gaps": []}
        review = server.run_review

        def model(*args, **kwargs):
            if before_model:
                self.assertNotIn(self.receipt["evidence"][0], args[2][-1])
            else:
                self.assertIn(self.receipt["evidence"][0], args[2][-1])
            return report, "review-thread"

        def change_companion(*args, **kwargs):
            if before_model:
                self.external.unlink()
            returned = review(*args, **kwargs)
            self.assertEqual(returned, report)
            if not before_model:
                self.external.unlink()
            return returned

        with patch.object(server, "run_codex_structured", side_effect=model) as called, \
                patch.object(server, "run_review", side_effect=change_companion), \
                self.assertRaisesRegex(server.WorkflowError, "旧审查报告已保留"):
            server.execution_job(self.task_id, "", retry_review_only=True)
        called.assert_called_once()
        rejected = self.execution["rejectedReviewHistory"][-1]
        self.assertEqual(rejected["result"], report)
        self.assertEqual(rejected["basis"]["baseline_c210_compound_assessment"], server.baseline_prompt_evidence(self.receipt))
        self.assertTrue(self.execution["requiresFreshReviewSession"])
        self.assertNotEqual(self.execution.get("review"), report)
        self.assertNotEqual(self.task["stage"], "verify")

    def test_execution_rejects_review_when_companion_changes_after_reviewer_returns(self):
        self.assert_execution_rejects_changed_companion(before_model=False)

    def test_execution_cannot_use_review_without_the_observation_that_admitted_it(self):
        self.assert_execution_rejects_changed_companion(before_model=True)
