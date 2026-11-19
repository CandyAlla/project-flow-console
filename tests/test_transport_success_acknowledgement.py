"""Transport recovery cannot leave an active old error or erase task facts."""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_controller as fixtures

server = fixtures.server


class TransportSuccessAcknowledgementTests(unittest.TestCase):
    setUp = fixtures.ControllerTests.setUp
    tearDown = fixtures.ControllerTests.tearDown
    seed_execution_task = fixtures.ControllerTests.seed_execution_task

    def seed(self, phase="blocker_recheck"):
        task_id = self.seed_execution_task()
        execution = server.TASKS[task_id]["execution"]
        failure = {"schema_version": 1, "code": "timeout", "phase": phase,
                   "message": "Earlier transport timed out", "time": "2026-11-06T14:14:27+08:00", "retryable": True}
        execution.update(status="running", phase=phase, serviceFailure=copy.deepcopy(failure),
                         result={"verification": [{"check": "Actual unresolved defect", "status": "failed"}]},
                         automaticRecovery={"enabled": True, "generation": "g", "status": "retrying",
                                            "transportRetries": 1, "transportHistory": [copy.deepcopy(failure)]})
        return task_id, failure

    def run_success(self, task_id, *, slot="blockerRecheck", change=None):
        def completed(*_args, **kwargs):
            kwargs["usage_trace"]["id"] = "actual-current-run"
            execution = server.TASKS[task_id]["execution"]
            record = {"sessionSlot": slot, "runId": "actual-current-run", "finishedAt": "now", "toolCompletions": 1}
            if slot == "blockerRecheck":
                execution.setdefault("blockerRecheck", {})["run"] = record
            else:
                execution["lastCodexRun"] = record
            if change:
                change(server.TASKS[task_id])
            return {"can_continue": False, "summary": "Business failure remains"}, None
        with mock.patch.object(server, "_run_codex_structured", side_effect=completed):
            return server.run_codex_structured(task_id, "execution", ["fixture"], self.repo,
                                               self.root / "result.json", slot)

    def test_owned_success_archives_old_transport_error_even_when_business_remains_blocked(self):
        task_id, failure = self.seed()
        before = copy.deepcopy(server.TASKS[task_id]["execution"])
        report, _ = self.run_success(task_id)
        execution = server.TASKS[task_id]["execution"]
        self.assertFalse(report["can_continue"])
        self.assertNotIn("serviceFailure", execution)
        archived = execution["serviceFailureHistory"][-1]
        self.assertEqual({key: archived[key] for key in failure}, failure)
        self.assertEqual(archived["status"], "resolved")
        self.assertEqual(archived["resolvedByRun"]["runId"], "actual-current-run")
        self.assertEqual(execution["result"], before["result"])
        self.assertEqual(execution["automaticRecovery"], before["automaticRecovery"])
        self.assertFalse(server.TASKS[task_id]["verification"]["approved"])

    def test_review_and_implementation_success_resolve_only_their_own_phase_failure(self):
        for phase, slot in (("review", "review"), ("implementation", "execution")):
            with self.subTest(phase=phase):
                task_id, _ = self.seed(phase)
                self.run_success(task_id, slot=slot)
                execution = server.TASKS[task_id]["execution"]
                self.assertNotIn("serviceFailure", execution)
                self.assertEqual(execution["serviceFailureHistory"][-1]["resolvedByRun"]["sessionSlot"], slot)

    def test_new_failure_pause_cancel_or_changed_owner_cannot_be_cleared_by_late_success(self):
        mutations = {
            "new_failure": lambda t: t["execution"]["serviceFailure"].update(time="new-failure", message="New disconnected run"),
            "pause": lambda t: t["execution"]["automaticRecovery"].update(status="paused"),
            "cancel": lambda t: server.CANCEL_REQUESTED.add(t["id"]),
            "phase": lambda t: t["execution"].update(phase="review"),
            "job": lambda t: t.update(activeJob="different-job"),
            "generation": lambda t: t["execution"]["automaticRecovery"].update(generation="new-generation"),
            "run": lambda t: t["execution"]["blockerRecheck"]["run"].update(runId="different-run"),
        }
        for name, mutate in mutations.items():
            with self.subTest(change=name):
                task_id, _ = self.seed()
                self.run_success(task_id, change=mutate)
                execution = server.TASKS[task_id]["execution"]
                self.assertIn("serviceFailure", execution)
                self.assertNotIn("serviceFailureHistory", execution)
                server.CANCEL_REQUESTED.discard(task_id)

    def test_failed_or_invalid_report_does_not_resolve_previous_transport_record(self):
        task_id, failure = self.seed()
        with mock.patch.object(server, "_run_codex_structured", side_effect=server.WorkflowError("invalid schema")):
            with self.assertRaisesRegex(server.WorkflowError, "invalid schema"):
                server.run_codex_structured(task_id, "execution", ["fixture"], self.repo,
                                           self.root / "result.json", "blockerRecheck")
        self.assertEqual(server.TASKS[task_id]["execution"]["serviceFailure"], failure)
        self.assertNotIn("serviceFailureHistory", server.TASKS[task_id]["execution"])


if __name__ == "__main__":
    unittest.main()
