"""Completed repair evidence can reach a fresh Review without another edit run."""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_commit_business_repair as repair


server = repair.server


class CommitBusinessRepairReviewHandoffTests(unittest.TestCase):
    for _name in ("setUp", "ready", "report", "failed", "payload", "repaired_result", "repair"):
        locals()[_name] = getattr(repair.CommitBusinessRepairTests, _name)

    def waiting_review(self, *, outcome="completed", bugfix=False):
        identity = self.failed(review_failure=True, bugfix=bugfix)
        actual_hold = server.hold_incomplete_execution

        def hold_before_review(task, result, snapshot, paths, bugfix_active, **routing):
            self.assertFalse(actual_hold(task, result, snapshot, paths, bugfix_active, **routing))
            # Preserve a historical derived gate after the implementation has
            # returned genuine fresh evidence. No model or Review pass is added.
            task["execution"].update(status="needs_attention", phase="implementation",
                completionBlockers=["历史维护观察尚不可用"], error="历史维护观察尚不可用")
            return True

        def implemented(task_id, prompt):
            result = self.repaired_result(task_id, prompt)
            result["outcome"] = outcome
            return result

        with mock.patch.object(server, "hold_incomplete_execution", side_effect=hold_before_review):
            task, calls = self.repair(identity, implementation=implemented)
        self.assertEqual([row["phase"] for row in calls["calls"]], ["execution"])
        execution = task["execution"]
        # The worker also captures fixture exceptions. Verify this is the intended
        # implementation pause before exercising the review-only retry path.
        self.assertEqual((execution["status"], execution["phase"]), ("needs_attention", "implementation"),
                         execution.get("error"))
        self.assertEqual(execution["completionBlockers"], ["历史维护观察尚不可用"])
        self.assertEqual(execution["commitBusinessRepair"]["status"], "pending")
        server.TASKS[identity]["execution"].update(
            reviewInputDigest=server.git_status(self.repo)["digest"], reviewThreadId="old-review-session")
        server.TASKS[identity]["sessions"]["review"] = "old-review-session"
        return identity

    def continue_review(self, identity, review_result=None):
        with self.fixture.models({"review": review_result or self.fixture.review_result}) as calls, \
                mock.patch.object(server, "run_implementation") as implementation, \
                mock.patch.object(server, "recheck_execution_blockers") as recheck, \
                mock.patch.object(server, "run_review", wraps=server.run_review) as review, \
                mock.patch.object(server, "run_automatic_execution_recovery"):
            handler = self.fixture.post(identity, "execute", {"mode": "standard"})
            self.fixture.assert_post_ok(handler)
            self.fixture.drain(calls)
        implementation.assert_not_called()
        recheck.assert_not_called()
        review.assert_called_once()
        self.assertIsNone(review.call_args.kwargs["resume_thread"])
        self.assertEqual([row["phase"] for row in calls["calls"]], ["review"])
        return server.get_task_copy(identity)

    def test_completed_and_ready_results_reach_fresh_review_without_another_implementation(self):
        for outcome, bugfix in (("completed", False), ("ready_for_verification", True)):
            with self.subTest(outcome=outcome, bugfix=bugfix):
                identity = self.waiting_review(outcome=outcome, bugfix=bugfix)
                before = copy.deepcopy(server.TASKS[identity])
                self.assertTrue(server.should_retry_review_only(before, "", False))
                self.assertEqual(server.TASKS[identity], before)
                with self.assertRaises(server.WorkflowError):
                    server.commit_business_repair.require_ready(server.DEVICE_CONTROLLER, before)
                task = self.continue_review(identity)
                self.assertEqual(task["execution"]["status"], "complete", task["execution"].get("error"))
                self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "complete")
                self.assertEqual(task["stage"], "bugfix" if bugfix else "commit")
                if bugfix:
                    self.assertEqual(task["bugfix"]["status"], "commit")
                self.assertEqual(task["execution"]["result"]["verification"], before["execution"]["result"]["verification"])
                self.assertEqual(task["execution"]["result"]["issues"], before["execution"]["result"]["issues"])
                self.assertFalse(task["execution"]["recheckBlockers"])
                self.assertFalse(task["verification"]["approved"])
                self.assertFalse(task["git"]["committed"])

    def test_missing_old_failed_or_incomplete_evidence_never_selects_the_handoff(self):
        identity = self.waiting_review()
        original = copy.deepcopy(server.TASKS[identity])
        for kind in ("missing", "scope", "failed", "skipped", "command", "evidence", "old_run",
                     "open", "missing_issue", "blocker", "partial", "real_failure", "ordinary", "recheck"):
            with self.subTest(kind=kind):
                task = copy.deepcopy(original)
                execution = task["execution"]
                result = execution["result"]
                required = execution["commitBusinessRepair"]["requiredChecks"][0]
                row = next(item for item in result["verification"]
                           if (item["check_id"], item["scope"]) == (required["check_id"], required["scope"]))
                if kind == "missing":
                    result["verification"] = []
                elif kind == "scope":
                    row["scope"] = "other exact scope"
                elif kind in {"failed", "skipped"}:
                    row["status"] = kind
                elif kind in {"command", "evidence"}:
                    row[kind] = ""
                elif kind == "old_run":
                    row["verification_context"]["run_id"] = execution["commitBusinessRepair"]["previousEvidenceRunIds"][0]
                elif kind == "open":
                    result["issues"][0]["status"] = "open"
                elif kind == "missing_issue":
                    result["issues"] = []
                elif kind == "blocker":
                    result["blockers"] = ["actual implementation still missing"]
                elif kind == "partial":
                    result["outcome"] = "partial"
                elif kind == "real_failure":
                    result["verification"].append({"check_id": "real-business", "scope": "current save",
                        "check": "Lost save", "status": "failed", "command": "python3 Tools/check.py",
                        "evidence": "exit 1; old save lost", "result": "actual regression"})
                elif kind == "ordinary":
                    execution.pop("commitBusinessRepair")
                else:
                    execution["blockerRecheck"] = {"status": "complete", "result": {"checks": [
                        {"id": "new-real-defect", "status": "open", "finding": "new current failure"}]}}
                unchanged = copy.deepcopy(task)
                self.assertFalse(server.should_retry_review_only(task, "", False))
                self.assertEqual(task, unchanged)
        self.assertFalse(server.should_retry_review_only(original, "new repair request", False))
        self.assertFalse(server.should_retry_review_only(original, "", True))

    def test_source_requirement_or_ownership_changes_cannot_reuse_completed_evidence(self):
        identity = self.waiting_review()
        task = server.get_task_copy(identity)
        source = self.repo / self.fixture.code_path
        content = source.read_text()
        source.write_text(content + "\n// changed after execution\n")
        self.assertFalse(server.should_retry_review_only(task, "", False))
        source.write_text(content)
        task["source"]["text"] += " changed original requirement"
        self.assertFalse(server.should_retry_review_only(task, "", False))
        task = server.get_task_copy(identity)
        task["execution"]["taskMixedChangedFiles"] = [self.fixture.code_path]
        self.assertFalse(server.should_retry_review_only(task, "", False))

    def test_change_after_queue_stops_before_any_review_or_implementation(self):
        identity = self.waiting_review()
        self.assertTrue(server.should_retry_review_only(server.TASKS[identity], "", False))
        server.prepare_execution_request(identity, False)
        task = server.TASKS[identity]
        task.update(activeJob="execution", jobState="running")
        task["execution"]["status"] = "queued"
        source = self.repo / self.fixture.code_path
        source.write_text(source.read_text() + "\n// edited while queued\n")
        with mock.patch.object(server, "run_review") as review, \
                mock.patch.object(server, "run_implementation") as implementation, \
                mock.patch.object(server, "recheck_execution_blockers") as recheck:
            with self.assertRaisesRegex(server.WorkflowError, "返修实施证据已变化"):
                server.execution_job(identity, "", retry_review_only=True)
        review.assert_not_called()
        implementation.assert_not_called()
        recheck.assert_not_called()
        self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "pending")

    def test_actual_review_failure_still_blocks_commit(self):
        identity = self.waiting_review()
        review = self.fixture.review_result(identity)
        review.update(verdict="needs_fix", findings=[{"priority": "P1", "title": "Actual regression",
            "body": "Counter still increments twice", "file": self.fixture.code_path, "line": 1}])
        task = self.continue_review(identity, review)
        self.assertEqual(task["execution"]["status"], "needs_attention")
        self.assertEqual(task["execution"]["review"], review)
        self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "pending")
        with self.assertRaises(server.WorkflowError):
            server.require_commit_readiness(task)


if __name__ == "__main__":
    unittest.main()
