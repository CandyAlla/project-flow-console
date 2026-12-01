"""Real task persistence/Git gates with controlled external model responses.

These tests exercise the controller, not the quality of an actual model Review.
"""
from __future__ import annotations

import copy
import json
import unittest
from unittest import mock

import test_controller as controller
import test_blocker_recovery_ui as recovery_ui


server = controller.server


class ChallengeReviewFlowTests(unittest.TestCase):
    tearDown = controller.ControllerTests.tearDown
    quick_result = controller.ControllerTests.quick_result

    def setUp(self):
        controller.ControllerTests.setUp(self)
        for name, value in (("WORKSPACE_ROOT", self.root), ("DOCS_ROOT", self.root / "docs"),
                            ("HTML_TASK_ROOT", self.root / "html"), ("GLOBAL_SLOTS_ENABLED", False)):
            patch = mock.patch.object(server, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.task_id = controller.ControllerTests.seed_execution_task(self)
        self.task = server.TASKS[self.task_id]
        self.task["source"] = {"type": "paste", "text": "The feature must return true for eligible input."}
        (self.repo / "plan.md").write_text("# Plan\nReturn true for eligible input.\n")
        before = server.worktree_change_snapshot(self.repo)
        (self.repo / "feature.cs").write_text("class Feature { public bool Eligible => true; }\n")
        server.record_task_change_delta(self.task, before, server.worktree_change_snapshot(self.repo),
                                        reported_files=["feature.cs"])
        self.task["execution"]["result"] = self.quick_result()

    def report(self, finding=False):
        return {"verdict": "needs_fix" if finding else "pass", "summary": "Inspected the explicit eligible branch.",
                "findings": [{"severity": "P1", "title": "Eligible input is rejected", "file": "feature.cs", "line": 1,
                              "detail": "The current predicate returns false for eligible input.",
                              "evidence_kind": "source_confirmed", "requirement": "Original eligible-input requirement",
                              "trigger": "Call with eligible input", "impact": "Required behavior is unavailable",
                              "evidence_refs": ["feature.cs:1"]}] if finding else [],
                "verification_gaps": [], "challenge": {
                    "scope": "feature.cs eligible branch; device behavior excluded",
                    "checks": [{"requirement": "Original eligible-input requirement", "expected": "Returns true",
                                "counterexample": "An eligible input close to the boundary",
                                "observation": "Inspected the predicate in feature.cs:1",
                                "evidence_kind": "source_confirmed", "evidence_refs": ["feature.cs:1"]}],
                    "limitations": []}}

    def run_review(self, report=None, side_effect=None):
        self.task["execution"].update(reviewMethod="challenge", flowMode="standard")
        report = copy.deepcopy(self.report() if report is None else report)
        with mock.patch.object(server, "run_codex_structured", side_effect=side_effect,
                               return_value=(report, "isolated-review-thread")) as model:
            result = server.run_review(self.task_id, changed_files=["feature.cs"])
        return result, model

    def current_review(self):
        report, model = self.run_review()
        self.task["execution"].update(review=report, status="complete", phase="complete")
        self.task["stage"] = "verify"
        return report, model

    def drain(self):
        with server.LOCK:
            threads = list(server.ACTIVE_THREADS.values())
        for thread in threads:
            thread.join(10)
            self.assertFalse(thread.is_alive(), "Isolated controller worker did not finish")
        self.assertFalse(server.ACTIVE_THREADS)

    def test_default_off_and_fast_challenge_rejection_are_explicit(self):
        server.prepare_execution_request(self.task_id, False)
        self.assertEqual(self.task["execution"]["reviewMethod"], "standard")
        self.assertNotIn("reviewEvidence", self.task["execution"])
        before = copy.deepcopy(self.task)
        for method, mode in (("challenge", "fast"), ("unknown", "standard"), ([], "standard"), ({}, "standard")):
            with self.subTest(method=method, mode=mode), self.assertRaises(server.WorkflowError):
                server.prepare_execution_request(self.task_id, False, flow_mode=mode, review_method=method)
            self.assertEqual(self.task, before)

    def test_challenge_switch_requires_fresh_review_and_retains_old_report(self):
        old = {"verdict": "pass", "summary": "Previous ordinary review", "findings": [], "verification_gaps": []}
        self.task["execution"].update(status="interrupted", phase="review", review=copy.deepcopy(old),
                                      reviewThreadId="ordinary-review-thread", reviewInputDigest=server.git_status(self.repo)["digest"])
        self.task["sessions"]["review"] = "ordinary-review-thread"
        server.prepare_execution_request(self.task_id, False, review_method="challenge")
        self.assertTrue(self.task["execution"]["requiresFreshReviewSession"])
        self.assertEqual(self.task["execution"]["review"], old)
        with mock.patch.object(server, "run_codex_structured", return_value=(self.report(), "new-review")) as model, \
                mock.patch.object(server, "run_implementation", side_effect=AssertionError("Review retry must not implement")) as implement:
            server.execution_job(self.task_id, "", retry_review_only=True)
        implement.assert_not_called()
        command = model.call_args.args[2]
        self.assertNotIn("resume", command)
        self.assertEqual(self.task["stage"], "verify")
        self.assertFalse(self.task["verification"]["approved"])

    def test_review_uses_original_material_and_read_only_command_then_persists_basis(self):
        report, model = self.current_review()
        command = model.call_args.args[2]
        self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
        self.assertIn(self.task["source"]["text"], command[-1])
        self.assertIn("feature.cs", command[-1])
        evidence = self.task["execution"]["reviewEvidence"]
        self.assertEqual(evidence["raw"], report)
        self.assertEqual(evidence["errors"], [])
        self.assertEqual(evidence["basis"], server.challenge_review_basis(self.task))
        saved = json.loads(server.task_file(self.task_id).read_text())
        self.assertEqual(saved["execution"]["reviewEvidence"], evidence)
        self.assertEqual(server.pilot_delivery_errors(self.task), [])
        self.assertFalse(self.task["verification"]["approved"])

    def test_semantic_failure_keeps_raw_and_only_retries_review(self):
        invalid = self.report()
        invalid["challenge"]["checks"][0]["evidence_refs"] = []
        self.task["execution"].update(reviewMethod="challenge", flowMode="standard", phase="review",
                                      reviewInputDigest=server.git_status(self.repo)["digest"])
        before_result = copy.deepcopy(self.task["execution"]["result"])
        with mock.patch.object(server, "run_codex_structured", return_value=(invalid, "failed-review")), \
                mock.patch.object(server.traceback, "print_exc"):
            server.launch_job(self.task_id, "execution", lambda: server.run_review(self.task_id, changed_files=["feature.cs"]))
            self.drain()
        self.assertEqual(self.task["execution"]["status"], "error")
        self.assertEqual(self.task["execution"]["reviewEvidence"]["raw"], invalid)
        self.assertTrue(self.task["execution"]["reviewEvidence"]["errors"])
        self.assertEqual(self.task["execution"]["result"], before_result)
        self.assertTrue(server.should_retry_review_only(self.task, "", False))
        server.prepare_execution_request(self.task_id, False, review_method="challenge")
        with mock.patch.object(server, "run_codex_structured", return_value=(self.report(), "recovered-review")), \
                mock.patch.object(server, "run_implementation", side_effect=AssertionError("Must not reimplement")) as implement:
            server.execution_job(self.task_id, "", retry_review_only=True)
        implement.assert_not_called()
        self.assertEqual(self.task["stage"], "verify")
        self.assertEqual(self.task["execution"]["reviewEvidenceHistory"][0]["raw"], invalid)
        self.assertEqual(len(self.task["execution"]["reviewEvidenceHistory"]), 2)
        self.assertFalse(self.task["verification"]["approved"])

    def test_findings_and_invalid_evidence_cannot_be_hidden_by_method_downgrade(self):
        for report in (self.report(finding=True), self.report()):
            if not report["findings"]:
                report["challenge"]["checks"][0]["evidence_refs"] = []
            try:
                self.run_review(report)
            except server.WorkflowError:
                pass
            before = copy.deepcopy(self.task)
            with self.assertRaisesRegex(server.WorkflowError, "未关闭"):
                server.prepare_execution_request(self.task_id, False, review_method="standard")
            self.assertEqual(self.task, before)

    def test_same_head_code_and_plan_changes_block_approval_without_overwriting_report(self):
        for filename, replacement in (("feature.cs", "class Feature { public bool Eligible => false; }\n"),
                                      ("plan.md", "# Plan\nA different approved behavior\n")):
            with self.subTest(filename=filename):
                original = (self.repo / filename).read_text()
                self.current_review()
                head = server.git_status(self.repo)["head"]
                evidence = copy.deepcopy(self.task["execution"]["reviewEvidence"])
                (self.repo / filename).write_text(replacement)
                self.assertEqual(server.git_status(self.repo)["head"], head)
                with self.assertRaisesRegex(server.WorkflowError, "审查或协作证据"):
                    server.approve_manual_verification(self.task_id, [True], "This must not approve stale review")
                self.assertEqual(self.task["execution"]["reviewEvidence"], evidence)
                self.assertFalse(self.task["verification"]["approved"])
                (self.repo / filename).write_text(original)

    def test_external_requirement_content_change_invalidates_same_path(self):
        requirement = self.root / "external-requirement.md"
        requirement.write_text("Eligible input returns true.\n")
        self.task["source"] = {"type": "existing_file", "filePath": str(requirement)}
        self.current_review()
        before = copy.deepcopy(self.task["execution"]["reviewEvidence"])
        requirement.write_text("Eligible input returns false.\n")
        with self.assertRaisesRegex(server.WorkflowError, "需求、源码或 Plan 已变化"):
            server.approve_manual_verification(self.task_id, [True], "Must reject changed external requirement")
        self.assertEqual(self.task["execution"]["reviewEvidence"], before)
        self.assertFalse(self.task["verification"]["approved"])

    def test_legacy_link_without_local_body_cannot_claim_bound_challenge_evidence(self):
        self.task["source"] = {"type": "link", "url": "https://example.com/requirements"}
        self.task["execution"]["reviewMethod"] = "challenge"
        with mock.patch.object(server, "run_codex_structured") as model:
            with self.assertRaisesRegex(server.WorkflowError, "仅有链接"):
                server.run_review(self.task_id, changed_files=["feature.cs"])
        model.assert_not_called()
        self.assertNotIn("reviewEvidence", self.task["execution"])
        self.assertFalse(self.task["verification"]["approved"])

    def test_changed_input_during_review_keeps_report_but_rejects_result(self):
        def response(*_args, **_kwargs):
            (self.repo / "feature.cs").write_text("class Feature { public bool Eligible => false; }\n")
            return self.report(), "review"

        with self.assertRaisesRegex(server.WorkflowError, "审查期间"):
            self.run_review(side_effect=response)
        evidence = self.task["execution"]["reviewEvidence"]
        self.assertEqual(evidence["raw"], self.report())
        self.assertTrue(evidence["errors"])
        self.assertFalse(self.task["verification"]["approved"])

    def test_external_requirement_change_starts_new_session_without_reimplementing(self):
        requirement = self.root / "external-requirement.md"
        requirement.write_text("Eligible input returns true.\n")
        self.task["source"] = {"type": "existing_file", "filePath": str(requirement)}
        self.run_review()
        with mock.patch.object(server, "run_codex_structured", return_value=(self.report(), "same-input-review")) as same:
            server.run_review(self.task_id, changed_files=["feature.cs"], resume_thread="prior-review")
        self.assertIn("resume", same.call_args.args[2])
        requirement.write_text("Eligible input returns false.\n")
        with mock.patch.object(server, "run_codex_structured", return_value=(self.report(), "fresh-review")) as changed, \
                mock.patch.object(server, "run_implementation", side_effect=AssertionError("Only review may restart")) as implement:
            server.run_review(self.task_id, changed_files=["feature.cs"], resume_thread="prior-review")
        implement.assert_not_called()
        self.assertNotIn("resume", changed.call_args.args[2])
        self.assertEqual(self.task["execution"]["reviewRequestBasis"], server.challenge_review_basis(self.task))

    def test_current_review_still_requires_manual_acceptance_and_fast_keeps_skipped(self):
        self.current_review()
        with self.assertRaisesRegex(server.WorkflowError, "人工验收尚未确认"):
            server.require_commit_readiness(self.task)
        server.approve_manual_verification(self.task_id, [True], "Explicit isolated fixture acceptance")
        server.require_commit_readiness(self.task)
        # Legacy quick flow without continuous Review keeps its skipped report.
        self.task["stage"] = "execute"
        self.task["execution"].update(reviewMethod="standard", reviewEvidence={}, review=None)
        server.prepare_execution_request(self.task_id, False, flow_mode="fast", review_method="standard")
        self.task["execution"]["automaticRecovery"].pop("policy", None)
        def implement(*_args, **_kwargs):
            (self.repo / "feature.cs").write_text("class Feature { public bool Eligible => 1 == 1; }\n")
            return self.quick_result(), "fast-thread"
        with mock.patch.object(server, "run_app_server_structured", side_effect=implement), \
                mock.patch.object(server, "run_review", side_effect=AssertionError("Fast mode has no independent Review")) as review:
            server.quick_execution_job(self.task_id, "")
        review.assert_not_called()
        self.assertEqual(self.task["execution"]["review"]["verdict"], "skipped")
        self.assertFalse(self.task["verification"]["approved"])


@unittest.skipUnless(recovery_ui.NODE_BIN, "Node.js required")
class ChallengeReviewUiTests(unittest.TestCase):
    evaluate = recovery_ui.BlockerRecoveryUiTests.evaluate
    task = recovery_ui.BlockerRecoveryUiTests.task

    @classmethod
    def setUpClass(cls):
        recovery_ui.BlockerRecoveryUiTests.setUpClass()
        cls.functions = recovery_ui.BlockerRecoveryUiTests.functions

    def test_unverified_risk_and_original_evidence_remain_visible_and_escaped(self):
        task = self.task()
        task["execution"]["review"] = {"verdict": "pass", "summary": "Static review only", "findings": [],
            "verification_gaps": ["Device callback has not run <pending>"], "challenge": {
                "scope": "Callback branch <scope>", "checks": [{"requirement": "R-call",
                    "expected": "Exactly once", "counterexample": "Late callback", "observation": "Not executed",
                    "evidence_kind": "unverified", "evidence_refs": ["source.cs:8 <reference>"]}],
                "limitations": ["No device permission"]}}
        value = self.evaluate("(() => { const before = JSON.stringify(task); return {html: reviewPanel(task.execution.review), unchanged: before === JSON.stringify(task), requests}; })()", task)
        self.assertIn("待验证", value["html"])
        self.assertIn("&lt;pending&gt;", value["html"])
        self.assertIn("&lt;reference&gt;", value["html"])
        self.assertIn("No device permission", value["html"])
        self.assertTrue(value["unchanged"])
        self.assertEqual(value["requests"], [])

    def test_stale_challenge_warning_is_visible_without_a_collaboration_report(self):
        task = self.task()
        task["execution"]["pilotDeliveryErrors"] = ["原需求 <已变化>；必须重新审查"]
        value = self.evaluate("({html: renderCollaborationEvidence('verify'), requests})", task)
        self.assertIn("审查或协作证据待补齐", value["html"])
        self.assertIn("&lt;已变化&gt;", value["html"])
        self.assertEqual(value["requests"], [])


if __name__ == "__main__":
    unittest.main()
