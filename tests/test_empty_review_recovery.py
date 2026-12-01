"""Empty repair verdicts need a new independent Review, not permanent deadlock."""
import copy
import json
from pathlib import Path
import unittest
from unittest import mock

from codex_output import parse_structured_output
import challenge_review
import review_obligations as obligations
import test_challenge_review_flow as challenge_flow
import test_review_obligations_flow as flow
import test_review_obligations_transport as transport

server = flow.server


class EmptyReviewObligationTests(unittest.TestCase):
    def setUp(self):
        self.old = {"verdict": "needs_fix", "summary": "Insufficient evidence",
                    "findings": [], "verification_gaps": []}
        self.basis = {"code_digest": "source-current", "plan_digest": "approved-plan"}

    def response(self, request):
        return {"verdict": "pass", "summary": "Full task scope checked",
                "findings": [], "verification_gaps": [],
                "finding_resolution_digest": request["request_digest"],
                "finding_resolutions": [],
                "source_resolutions": [{"source_id": row["source_id"], "status": "rechecked",
                    "detail": "Read every current task file against the approved requirement; no defect found.",
                    "evidence_refs": ["feature.cs:1"]} for row in request["source_rechecks"]]}

    def test_fresh_empty_failure_is_rejected_without_prior_obligations(self):
        self.assertTrue(obligations.semantic_errors(self.old))
        self.assertTrue(obligations.validate(self.old, obligations.request({}, self.basis), self.basis))

    def test_legacy_empty_verdict_requires_explicit_full_review_evidence(self):
        request = obligations.request(self.old, self.basis)
        self.assertTrue(obligations.full_review_required(request))
        self.assertEqual(request["errors"], [])
        self.assertEqual(request["source_records"][0]["value"], self.old)
        report = self.response(request)
        self.assertEqual(obligations.validate(report, request, self.basis), [])
        for kind in ("missing", "empty", "duplicate", "unknown", "claim_only"):
            with self.subTest(kind=kind):
                candidate = copy.deepcopy(report)
                if kind == "missing": candidate.pop("source_resolutions")
                if kind == "empty": candidate["source_resolutions"] = []
                if kind == "duplicate": candidate["source_resolutions"] *= 2
                if kind == "unknown": candidate["source_resolutions"][0]["source_id"] = "unknown"
                if kind == "claim_only": candidate["source_resolutions"][0]["evidence_refs"] = ["All good"]
                self.assertTrue(obligations.validate(candidate, request, self.basis))
        self.assertTrue(obligations.validate(report, request, {**self.basis, "code_digest": "changed"}))

    def test_old_saved_error_migrates_but_other_damage_and_real_findings_stay(self):
        request = obligations.request(self.old, self.basis)
        # Exact shape written before the recovery path existed.
        request.pop("source_rechecks")
        request["errors"] = [obligations._EMPTY_FINDINGS_ERROR]
        request["request_digest"] = obligations._digest({k: v for k, v in request.items() if k != "request_digest"})
        finding = {"severity": "P1", "title": "Real defect", "file": "feature.cs",
                   "detail": "Incorrect branch", "line": 1}
        candidate = obligations.request({"findings": [finding, None]}, self.basis, pending_request=request)
        self.assertTrue(obligations.full_review_required(candidate))
        self.assertEqual([row["finding"] for row in candidate["obligations"]], [finding])
        self.assertTrue(candidate["errors"])
        self.assertNotIn(obligations._EMPTY_FINDINGS_ERROR, candidate["errors"])
        for _ in range(2):
            candidate = obligations.request({"verdict": "pass", "findings": []}, self.basis, pending_request=candidate)
            self.assertTrue(candidate["errors"])
            self.assertEqual([row["finding"] for row in candidate["obligations"]], [finding])
            self.assertTrue(obligations.full_review_required(candidate))

    def test_transport_schema_demands_the_source_recheck_receipt(self):
        request = obligations.request(self.old, self.basis)
        schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/review.schema.json").read_text())
        schema = obligations.schema_for_review(schema, request)
        report = self.response(request)
        self.assertEqual(parse_structured_output(json.dumps(report), schema)[0], report)
        report.pop("source_resolutions")
        with self.assertRaises(ValueError):
            parse_structured_output(json.dumps(report), schema)

    def test_stored_receipt_is_compatible_with_challenge_review(self):
        request = obligations.request(self.old, self.basis)
        report = self.response(request)
        report["challenge"] = challenge_flow.ChallengeReviewFlowTests.report(self)["challenge"]
        self.assertEqual(challenge_review.validate(report), [])
        schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/review.schema.json").read_text())
        ordinary = obligations.schema_for_review(schema, obligations.request({}, self.basis))
        self.assertNotIn("source_resolutions", ordinary["properties"])


class EmptyReviewRecoveryFlowTests(unittest.TestCase):
    setUp = flow.ReviewObligationsFlowTests.setUp
    tearDown = flow.ReviewObligationsFlowTests.tearDown
    quick_result = flow.ReviewObligationsFlowTests.quick_result
    prepare_panel = flow.ReviewObligationsFlowTests.prepare_panel

    def test_new_empty_verdict_retries_only_review_without_poisoning_next_report(self):
        server.prepare_execution_request(self.task_id, False)
        def model(*args, **_kwargs):
            if args[5] == "review":
                return {"verdict": "needs_fix", "summary": "Missing evidence",
                        "findings": [], "verification_gaps": []}, "bad-review"
            return self.quick_result(), "fixture-implementation"
        with mock.patch.object(server, "run_codex_structured", side_effect=model):
            with self.assertRaises(server.ExecutionServiceError) as caught:
                server.execution_job(self.task_id, "")
        self.assertEqual(caught.exception.code, "structured_output")
        self.assertTrue(server.schedule_execution_transport_retry(self.task, caught.exception))
        self.task["execution"]["status"] = "error"
        self.assertTrue(server.should_retry_review_only(self.task, "", False))
        clean = {"verdict": "pass", "summary": "Independent current source review",
                 "findings": [], "verification_gaps": []}
        with mock.patch.object(server, "run_implementation", side_effect=AssertionError("Must only review")), \
                mock.patch.object(server, "run_codex_structured", return_value=(clean, "fresh-review")):
            server.execution_job(self.task_id, "", retry_review_only=True)
        self.assertEqual(self.task["stage"], "verify")
        self.assertEqual(server.task_rules.review_binding(self.task), [])
        self.assertFalse(self.task["verification"]["approved"])

    def test_normal_execute_recovery_of_saved_error_requires_fresh_source_receipt(self):
        old = {"verdict": "needs_fix", "summary": "Insufficient evidence",
               "findings": [], "verification_gaps": []}
        legacy = obligations.request(old, {"code_digest": "legacy"})
        legacy.pop("source_rechecks")
        legacy["errors"] = [obligations._EMPTY_FINDINGS_ERROR]
        legacy["request_digest"] = obligations._digest({k: v for k, v in legacy.items() if k != "request_digest"})
        previous = {"verdict": "pass", "summary": "Prior retry omitted source correction",
                    "findings": [], "verification_gaps": []}
        self.task["execution"].update(review=previous, phase="review", status="needs_attention",
            reviewObligationRequest=legacy,
            reviewObligations=obligations.assessment(previous, legacy, legacy["basis"]))
        feedback = "Recheck the invalid empty original report and current task scope."
        server.prepare_execution_request(self.task_id, True, feedback=feedback)
        def model(*args, **_kwargs):
            if args[5] == "review":
                request = self.task["execution"]["reviewObligationRequest"]
                return EmptyReviewObligationTests.response(self, request), "fresh-source-review"
            return self.quick_result(), "fresh-implementation"
        with mock.patch.object(server, "run_codex_structured", side_effect=model):
            server.execution_job(self.task_id, feedback)
        self.assertEqual(self.task["stage"], "verify")
        self.assertEqual(server.task_rules.review_binding(self.task), [])
        self.assertEqual(self.task["execution"]["reviewObligations"]["request"]["source_records"][0]["value"], old)
        self.assertFalse(self.task["verification"]["approved"])


class EmptyReviewTransportTests(unittest.TestCase):
    setUp = transport.ReviewObligationsCliTests.setUp
    tearDown = transport.ReviewObligationsCliTests.tearDown
    quick_result = transport.ReviewObligationsCliTests.quick_result
    prepare_panel = flow.ReviewObligationsFlowTests.prepare_panel
    cli = transport.ReviewObligationsCliTests.cli

    def test_real_runner_rejects_empty_failure_and_next_read_only_review_succeeds(self):
        server.prepare_execution_request(self.task_id, False)
        self.task["execution"].update(status="running", phase="review")
        invalid = {"verdict": "needs_fix", "summary": "Insufficient evidence",
                   "findings": [], "verification_gaps": []}
        clean = {"verdict": "pass", "summary": "Task source rechecked",
                 "findings": [], "verification_gaps": []}
        with self.cli([invalid, clean]):
            with self.assertRaises(server.ExecutionServiceError) as caught:
                server.run_review(self.task_id, changed_files=["feature.cs"])
            self.assertTrue(server.schedule_execution_transport_retry(self.task, caught.exception))
            report = server.run_review(self.task_id, changed_files=["feature.cs"])
        self.assertEqual(self.task["execution"]["rejectedReviewHistory"][-1]["raw"], invalid)
        self.assertEqual(report, clean)
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(all("read-only" in command for command in self.calls))

    def test_real_runner_requires_a_receipt_before_retiring_saved_empty_report(self):
        old = {"verdict": "needs_fix", "summary": "Insufficient evidence",
               "findings": [], "verification_gaps": []}
        self.task["execution"]["review"] = old
        def response():
            return EmptyReviewObligationTests.response(self, self.task["execution"]["reviewObligationRequest"])
        def missing():
            report = response()
            report.pop("source_resolutions")
            return report
        with self.cli([missing, response]):
            with self.assertRaises(server.ExecutionServiceError) as caught:
                server.run_review(self.task_id, old, changed_files=["feature.cs"])
            self.assertEqual(caught.exception.code, "structured_output")
            report = server.run_review(self.task_id, old, changed_files=["feature.cs"])
        self.assertEqual(server.task_rules.review_binding(self.task, report), [])
        self.assertEqual(self.task["execution"]["reviewObligations"]["request"]["source_records"][0]["value"], old)

    def test_challenge_review_can_recover_saved_empty_report_through_real_runner(self):
        old = {"verdict": "needs_fix", "summary": "Insufficient evidence",
               "findings": [], "verification_gaps": []}
        self.task["execution"].update(review=old, reviewMethod="challenge")
        def response():
            request = self.task["execution"]["reviewObligationRequest"]
            report = EmptyReviewObligationTests.response(self, request)
            report["challenge"] = challenge_flow.ChallengeReviewFlowTests.report(self)["challenge"]
            return report
        with self.cli([response]):
            report = server.run_review(self.task_id, old, changed_files=["feature.cs"])
        self.assertEqual(server.current_review_binding(self.task, report), [])
        self.assertEqual(self.task["execution"]["reviewEvidence"]["errors"], [])

    def test_saved_empty_failure_needs_full_task_scope_and_explicit_new_evidence(self):
        self.prepare_panel()
        old = {"verdict": "needs_fix", "summary": "Insufficient evidence",
               "findings": [], "verification_gaps": []}
        self.task["execution"].update(review=old, phase="review", status="needs_attention")
        def respond(*args, **_kwargs):
            prompt = args[2][-1]
            self.assertIn("- feature.cs", prompt)
            self.assertIn("- panel.cs", prompt)
            self.assertNotIn("exec resume", " ".join(args[2][1:3]))
            request = self.task["execution"]["reviewObligationRequest"]
            self.assertTrue(obligations.full_review_required(request))
            return EmptyReviewObligationTests.response(self, request), "full-review"
        with mock.patch.object(server, "run_codex_structured", side_effect=respond):
            report = server.run_review(self.task_id, old, changed_files=["panel.cs"], resume_thread="old-thread")
        self.assertEqual(server.task_rules.review_binding(self.task, report), [])
        self.assertEqual(self.task["execution"]["reviewObligations"]["request"]["source_records"][0]["value"], old)
        self.assertFalse(self.task["verification"]["approved"])


if __name__ == "__main__":
    unittest.main()
