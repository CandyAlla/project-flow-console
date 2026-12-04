"""A declared Review-only evidence gap routes to the independent reviewer."""
import copy
import unittest
from unittest import mock

import test_controller as fixtures

server = fixtures.server


class RequiredReviewHandoffTests(unittest.TestCase):
    setUp = fixtures.ControllerTests.setUp
    tearDown = fixtures.ControllerTests.tearDown
    seed_execution_task = fixtures.ControllerTests.seed_execution_task
    quick_result = fixtures.ControllerTests.quick_result

    def seed_gap(self, *, status="skipped", executor="independent_review", scope="candidate source and affected callers"):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        (self.repo / "feature.cs").write_text("class Feature {}\n")
        snapshot = server.worktree_change_snapshot(self.repo)
        rule = {"id": "R", "statement": "Preserve saves", "applies_to": ["source"], "excludes": [],
                "expected_behavior": "Preserve original save", "source": "Approved requirement"}
        server.task_rules.update_from_discussion(task, {"rule_contract": {
            "rules": [rule],
            "checks": [{"check_id": "source-review", "scope": scope, "rule_ids": ["R"], "required": True,
                        "phase": "implementation", **({"executor": executor} if executor is not None else {}),
                        "pass_criteria": "Check current candidate preserves saves"}],
        }}, "now")
        server.task_rules.confirm(task, "approved")
        digest = server.task_rules.current_digest(task)
        task["plan"]["ruleContractDigest"] = digest
        result = self.quick_result()
        result.update(rule_contract_digest=digest, issues=[], verification=[
            {"check": "Source review", "check_id": "source-review", "scope": scope, "status": status,
             "command": "", "result": "Existing report", "evidence": "source check pending"},
        ])
        task["execution"].update(result=result, status="needs_attention", phase="implementation",
                                 taskChangedFiles=["feature.cs"], taskChangedFileFingerprints=snapshot)
        blockers = server.execution_completion_blockers(task, result, snapshot, [])
        task["execution"].update(completionBlockers=blockers, recheckBlockers=True)
        return task_id, digest, scope

    def test_both_worker_entries_handoff_without_classification_or_reimplementation(self):
        for fast in (False, True):
            with self.subTest(fast=fast):
                task_id, digest, scope = self.seed_gap()

                def review(identity, operation, command, _cwd, _output, slot, **_kwargs):
                    self.assertEqual(identity, task_id)
                    self.assertEqual((operation, slot), ("execution", "review"))
                    self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
                    self.assertIn(scope, command[-1])
                    self.assertIn("check_reviews", command[-1])
                    live = server.TASKS[identity]
                    live["execution"]["lastCodexRun"] = {"sessionSlot": "review", "runId": "independent-run",
                                                         "finishedAt": "now", "toolCompletions": 1}
                    return {"verdict": "pass", "summary": "Verified source", "findings": [],
                            "verification_gaps": [], "rule_contract_digest": digest,
                            "check_reviews": [{"check_id": "source-review", "scope": scope, "status": "passed",
                                              "result": "Source preserves save data", "evidence_refs": ["feature.cs:1"]}]}, "review-thread"

                with mock.patch.object(server, "recheck_execution_blockers", side_effect=AssertionError("No recheck")), \
                     mock.patch.object(server, "run_implementation", side_effect=AssertionError("No implementation")), \
                     mock.patch.object(server, "run_app_server_structured", side_effect=AssertionError("No fast edits")), \
                     mock.patch.object(server, "run_codex_structured", side_effect=review) as reviewer:
                    (server.quick_execution_job if fast else server.execution_job)(task_id, "")
                reviewer.assert_called_once()
                task = server.get_task_copy(task_id)
                execution = task["execution"]
                self.assertEqual((execution["status"], task["stage"], execution["flowMode"]), ("complete", "verify", "standard"))
                self.assertEqual(execution["result"]["verification"][0]["verification_context"]["run_id"], "independent-run")
                self.assertEqual(execution["result"]["verification_history"][0]["item"]["status"], "skipped")
                self.assertFalse(task["verification"]["approved"])
                self.assertFalse(task["git"]["committed"])

    def test_failed_or_nonreview_gap_has_no_direct_handoff(self):
        for status, executor in (("failed", "independent_review"), ("skipped", "local_check")):
            with self.subTest(status=status, executor=executor):
                task_id, _, _ = self.seed_gap(status=status, executor=executor)
                original = copy.deepcopy(server.TASKS[task_id]["execution"]["result"]["verification"])
                self.assertFalse(server.can_handoff_required_review(server.get_task_copy(task_id)))
                self.assertEqual(server.TASKS[task_id]["execution"]["result"]["verification"], original)

    def test_initial_handoff_preserves_explicit_prerequisite_after_reconciliation(self):
        for status in ("actionable", "pending_verification"):
            with self.subTest(status=status):
                task_id, _, _ = self.seed_gap()
                task = server.TASKS[task_id]
                execution = task["execution"]
                row = execution["checkResults"]["items"][0]
                result = execution["result"]
                result["issues"] = [{"id": row["recovery_issue_id"], "status": status,
                    "finding": "必须先获得授权后再做独立审查。", "next_action": "控制台执行独立审查。", "evidence": ["授权待办"]}]
                self.assertTrue(server.hold_incomplete_execution(task, result, server.worktree_change_snapshot(self.repo),
                    [], False, allow_review_handoff=True))
                self.assertFalse(execution.get("pendingReviewChecks"))

    def test_bare_review_pass_does_not_close_a_required_check(self):
        task_id, digest, _ = self.seed_gap()
        with mock.patch.object(server, "run_review", return_value={
                "verdict": "pass", "findings": [], "rule_contract_digest": digest}):
            server.execution_job(task_id, "")
        task = server.get_task_copy(task_id)
        execution = task["execution"]
        self.assertEqual((task["stage"], execution["status"], execution["phase"]), ("execute", "needs_attention", "review"))
        self.assertTrue(execution["completionBlockers"])
        self.assertTrue(server.current_review_binding(task))
        self.assertEqual(execution["result"]["verification"][0]["status"], "skipped")

    def test_pass_with_invalid_source_reference_keeps_required_check_open(self):
        for reference in ("missing.cs:1", "feature.cs:2"):
            with self.subTest(reference=reference):
                task_id, digest, scope = self.seed_gap()
                original = copy.deepcopy(server.TASKS[task_id]["execution"]["result"]["verification"])

                def review(identity, *_args, **_kwargs):
                    server.TASKS[identity]["execution"]["lastCodexRun"] = {
                        "sessionSlot": "review", "runId": "independent-run",
                        "finishedAt": "now", "toolCompletions": 1,
                    }
                    return {"verdict": "pass", "summary": "Verified source", "findings": [],
                            "verification_gaps": [], "rule_contract_digest": digest,
                            "check_reviews": [{"check_id": "source-review", "scope": scope, "status": "passed",
                                               "result": "Source preserves save data", "evidence_refs": [reference]}]}, "review-thread"

                with mock.patch.object(server, "run_codex_structured", side_effect=review) as reviewer:
                    server.execution_job(task_id, "")
                reviewer.assert_called_once()
                task = server.get_task_copy(task_id)
                execution = task["execution"]
                self.assertEqual((task["stage"], execution["status"], execution["phase"]),
                                 ("execute", "needs_attention", "review"))
                self.assertEqual(execution["result"]["verification"], original)
                self.assertEqual(execution["review"]["check_reviews"][0]["evidence_refs"], [reference])
                self.assertTrue(execution["reviewBindingErrors"])
                self.assertTrue(execution["completionBlockers"])
