"""The real dirty-repair → read-only review → Stage → Commit recovery path."""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_commit_business_recheck as base

server = base.server


class WorkingRecheckTests(base.CommitBusinessRecheckTests):
    # Keep this suite focused rather than rerunning all inherited commit cases.
    def dirty(self):
        task_id = self.ready()
        path = self.repo / self.fixture.code_path
        path.write_text(path.read_text() + "\n// repair after failed merged check\n")
        return task_id

    def working(self, task_id, *, checks=None, review=None):
        with self.fixture.models({"commitBusinessChecks": checks or self.report,
                                  "review": review or self.fixture.review_result}) as calls:
            status = server.git_status(self.repo)
            handler = self.fixture.post(task_id, "commit/recheck-working-tree", {
                "digest": status["digest"], "head": status["head"], "repairPaths": [self.fixture.code_path]})
            self.fixture.assert_post_ok(handler)
            self.fixture.drain(calls)
        return server.get_task_copy(task_id), calls

    def test_working_review_unlocks_stage_and_exact_content_commit_without_manual_acceptance(self):
        task_id = self.dirty()
        original = copy.deepcopy(server.TASKS[task_id])
        task, calls = self.working(task_id)
        receipt = task["execution"]["commitBusinessRecheck"]
        self.assertEqual(receipt["status"], "complete", receipt.get("error"))
        self.assertTrue(receipt["current"])
        self.assertEqual(receipt["mode"], "working_tree")
        self.assertIn("未提交修复", calls["calls"][1]["prompt"])
        self.assertEqual(task["verification"], original["verification"])
        self.assertEqual([entry["path"] for entry in task["git"]["taskEntries"]], [self.fixture.code_path])
        with self.assertRaisesRegex(server.WorkflowError, "尚未提交"):
            server.confirm_manual_commit(task_id, task["git"]["digest"])
        stage = server.stage_task(task_id, task["git"]["digest"], [self.fixture.code_path])
        self.assertNotEqual(stage["git"]["digest"], task["git"]["digest"])
        self.assertTrue(stage["execution"]["commitBusinessRecheck"]["current"])
        commit_id = server.commit_task(task_id, "fix: reviewed working repair", stage["git"]["digest"], [self.fixture.code_path])
        result = server.get_task_copy(task_id)
        self.assertEqual(result["git"]["commitId"], commit_id)
        self.assertTrue(result["git"]["committed"])
        self.assertEqual(result["stage"], "verify")
        self.assertFalse(result["verification"]["approved"])
        self.assertNotIn("commitBusinessRecheck", result["execution"])
        self.assertEqual(result["execution"]["commitBusinessRecheckHistory"][-1]["commitProof"], "exact_reviewed_content")

    def test_failed_working_review_preserves_original_ownership_and_checks(self):
        task_id = self.dirty()
        original = copy.deepcopy(server.TASKS[task_id]["execution"])
        report = self.report(task_id)
        report["verification"][0].update(status="failed", result="unresolved source regression")
        task, calls = self.working(task_id, checks=lambda *_: report)
        self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "needs_attention")
        self.assertEqual([row["phase"] for row in calls["calls"]], ["commitBusinessChecks"])
        for key in ("taskChangedFiles", "taskMixedChangedFiles", "taskChangedFileFingerprints", "result", "review"):
            self.assertEqual(task["execution"].get(key), original.get(key))
        with self.assertRaises(server.WorkflowError):
            server.stage_task(task_id, server.git_status(self.repo)["digest"], [self.fixture.code_path])

    def test_content_change_after_working_review_cannot_stage(self):
        task_id = self.dirty()
        task, _ = self.working(task_id)
        self.assertTrue(task["execution"]["commitBusinessRecheck"]["current"])
        path = self.repo / self.fixture.code_path
        path.write_text(path.read_text() + "\n// unreviewed new modification\n")
        latest = server.get_task_copy(task_id)
        self.assertFalse(latest["execution"]["commitBusinessRecheck"]["current"])
        with self.assertRaises(server.WorkflowError):
            server.stage_task(task_id, server.git_status(self.repo)["digest"], [self.fixture.code_path])

    def test_fixed_maintenance_gate_is_reobserved_through_working_review_stage_and_commit(self):
        task_id = self.dirty()
        failed = copy.deepcopy(next(row for row in self.fixture.failed_log_result()["verification"]
                                    if row["status"] == "failed"))
        with server.mutate_task(task_id) as live:
            live["execution"]["result"]["verification"].append(failed)
        original = copy.deepcopy(server.TASKS[task_id])
        before = server.get_task_copy(task_id)
        blocked = server.blocking_verification_checks(before, before["execution"]["result"])
        self.assertIn(failed, blocked)
        with self.assertRaises(server.WorkflowError):
            server.stage_task(task_id, before["git"]["digest"], [self.fixture.code_path])

        # Only model transports are replaced by the existing flow fixture. The
        # fixed scanner subprocess, actual Git index and commit all remain real.
        scans = []
        phase = {"name": "working"}
        report = server.baseline_log_checks._report

        def observe(script, root, filters):
            result = report(script, root, filters)
            status = server.git_status(root)
            scans.append({"phase": phase["name"], "head": status["head"],
                          "digest": status["digest"], "errors": list(result["errors"])})
            return result

        with mock.patch.object(server.baseline_log_checks, "_report", side_effect=observe):
            task, calls = self.working(task_id)
            record = task["execution"]["commitBusinessRecheck"]
            self.assertEqual(record["status"], "complete", record.get("error"))
            self.assertTrue(record["current"])
            self.assertEqual([row["phase"] for row in calls["calls"]], ["commitBusinessChecks", "review"])
            self.assertEqual(task["execution"]["checkResults"]["counts"]["blocking"], 0)
            self.assertEqual(task["execution"]["checkResults"]["counts"]["notice"], 1)
            self.assertEqual(task["execution"]["commitCheckRecheck"]["kind"],
                             server.commit_check_recheck.WORKING_KIND)
            self.assertIn(failed, task["execution"]["result"]["verification"])
            self.assertEqual(task["verification"], original["verification"])
            self.assertTrue(any(row["phase"] == "working" and row["errors"] for row in scans))
            maintenance_fields = ("commitCheckRecheck", *(row[0] for row in server.BASELINE_CHECK_ASSESSORS))
            saved_observations = {field: copy.deepcopy(server.TASKS[task_id]["execution"].get(field))
                                  for field in maintenance_fields}

            phase["name"] = "stage"
            stage = server.stage_task(task_id, task["git"]["digest"], [self.fixture.code_path])
            self.assertNotEqual(stage["git"]["digest"], task["git"]["digest"])
            self.assertTrue(stage["execution"]["commitBusinessRecheck"]["current"])
            stage_view_counts = dict(stage["execution"]["checkResults"]["counts"])
            stage_has_fresh_scan = any(row["phase"] == "stage" and row["digest"] == stage["git"]["digest"]
                                       for row in scans)
            self.assertEqual({field: server.TASKS[task_id]["execution"].get(field)
                              for field in maintenance_fields}, saved_observations)
            stage_receipt_refreshed = (stage["execution"]["commitCheckRecheck"]["basis"] !=
                                       saved_observations["commitCheckRecheck"]["basis"])

            phase["name"] = "commit"
            commit_id = server.commit_task(task_id, "fix: reviewed repair with maintenance evidence",
                                           stage["git"]["digest"], [self.fixture.code_path])
            result = server.get_task_copy(task_id)

        self.assertTrue(any(row["phase"] == "commit" and row["head"] == commit_id for row in scans))
        self.assertEqual(result["git"]["commitId"], commit_id)
        self.assertTrue(result["git"]["committed"])
        self.assertEqual(result["stage"], "verify")
        self.assertEqual(result["execution"]["commitCheckRecheck"]["kind"], server.commit_check_recheck.KIND)
        self.assertEqual(result["execution"]["checkResults"]["counts"]["blocking"], 0)
        self.assertEqual(result["execution"]["checkResults"]["counts"]["notice"], 1)
        self.assertIn(failed, result["execution"]["result"]["verification"])
        self.assertFalse(result["verification"]["approved"])
        self.assertEqual(result["execution"]["result"]["manual_cases"],
                         original["execution"]["result"]["manual_cases"])
        # The Stage response must agree with its actionable readiness state.
        # An old raw-index maintenance receipt must not restore a false blocker.
        self.assertEqual(stage_view_counts["blocking"], 0, stage_view_counts)
        self.assertEqual(stage_view_counts["notice"], 1, stage_view_counts)
        self.assertTrue(stage_has_fresh_scan, "Stage view reused an obsolete raw-index observation")
        self.assertTrue(stage_receipt_refreshed, "Stage view did not refresh its private maintenance receipt")


# unittest otherwise inherits the whole already-covered committed-mode suite.
for _name in list(vars(base.CommitBusinessRecheckTests)):
    if _name.startswith("test_") and _name not in WorkingRecheckTests.__dict__:
        setattr(WorkingRecheckTests, _name, None)


if __name__ == "__main__":
    unittest.main()
