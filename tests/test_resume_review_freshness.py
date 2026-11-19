"""Every resumed Review must retain the facts and lifecycle it actually read."""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_recovery_routing as routing


server = routing.server


class ResumeReviewFreshnessTests(unittest.TestCase):
    def setUp(self):
        self.fixture = routing.RecoveryRoutingTests(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.addCleanup(self.fixture.tearDown)

    def test_fresh_review_rejects_new_failure_input_or_changed_evidence(self):
        for change in ("failed", "note", "evidence", "source"):
            with self.subTest(change=change):
                task_id = self.fixture.seed_recovery("resolved")
                original_cases = copy.deepcopy(server.TASKS[task_id]["execution"]["result"]["manual_cases"])

                def reviewed(*_args, **_kwargs):
                    with server.mutate_task(task_id) as task:
                        result = task["execution"]["result"]
                        if change == "failed":
                            result["verification"].append({"check_id": "new-failure", "scope": "current feature",
                                "check": "New failure", "status": "failed", "result": "current behavior broken"})
                        elif change == "note":
                            task.setdefault("userInputHistory", []).append({"role": "user", "note": "新反馈：仍丢进度",
                                                                           "time": "2026-11-05T20:00:00+08:00"})
                        elif change == "source":
                            task["source"] = {"type": "text", "text": "Updated approved-input material"}
                        else:
                            result["verification"][0]["evidence"] = ""
                    return {"verdict": "pass", "findings": []}

                with mock.patch.object(server, "run_review", side_effect=reviewed):
                    with self.assertRaises(server.WorkflowError):
                        server.resume_rechecked_verification(task_id)
                task = server.get_task_copy(task_id)
                self.assertEqual(task["stage"], "execute")
                self.assertNotEqual(task["execution"]["status"], "complete")
                self.assertFalse(task["verification"]["approved"])
                self.assertFalse(task["git"]["committed"])
                self.assertEqual(task["execution"]["result"]["manual_cases"], original_cases)
                if change == "failed":
                    self.assertTrue(any(item.get("check_id") == "new-failure" and item["status"] == "failed"
                                        for item in task["execution"]["result"]["verification"]))
                elif change == "note":
                    self.assertEqual(task["userInputHistory"][-1]["note"], "新反馈：仍丢进度")
                elif change == "source":
                    self.assertEqual(task["source"]["text"], "Updated approved-input material")
                else:
                    self.assertEqual(task["execution"]["result"]["verification"][0]["evidence"], "")

    def test_fresh_review_cannot_overwrite_pause_archive_cancel_or_new_stage(self):
        for change in ("paused", "archived", "cancelled", "phase", "stage", "job"):
            with self.subTest(change=change):
                task_id = self.fixture.seed_recovery("resolved")
                def reviewed(*_args, **_kwargs):
                    with server.mutate_task(task_id) as task:
                        if change == "paused":
                            task["execution"]["automaticRecovery"] = {"enabled": False, "status": "paused"}
                        elif change == "archived":
                            task["archivedAt"] = "2026-11-05T20:00:00+08:00"
                        elif change == "cancelled":
                            server.CANCEL_REQUESTED.add(task_id)
                        elif change == "phase":
                            task["execution"]["phase"] = "stopping"
                        elif change == "stage":
                            task["stage"] = "discuss"
                        else:
                            task["activeJob"] = "another-operation"
                    return {"verdict": "pass", "findings": []}
                try:
                    with mock.patch.object(server, "run_review", side_effect=reviewed):
                        with self.assertRaises(server.WorkflowError):
                            server.resume_rechecked_verification(task_id)
                    task = server.get_task_copy(task_id)
                    self.assertNotEqual(task["stage"], "verify")
                    self.assertNotEqual(task["execution"]["status"], "complete")
                    self.assertFalse(task["verification"]["approved"])
                    self.assertFalse(task["git"]["committed"])
                    if change == "paused":
                        self.assertEqual(task["execution"]["automaticRecovery"]["status"], "paused")
                    elif change == "archived":
                        self.assertTrue(task["archivedAt"])
                    elif change == "phase":
                        self.assertEqual(task["execution"]["phase"], "stopping")
                    elif change == "stage":
                        self.assertEqual(task["stage"], "discuss")
                    elif change == "job":
                        self.assertEqual(task["activeJob"], "another-operation")
                finally:
                    server.CANCEL_REQUESTED.discard(task_id)


if __name__ == "__main__":
    unittest.main()
