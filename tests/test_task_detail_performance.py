from __future__ import annotations

import copy
import threading
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import test_controller as controller
import verification_results


server = controller.server


class TaskDetailPerformanceTests(unittest.TestCase):
    tearDown = controller.ControllerTests.tearDown

    def setUp(self):
        controller.ControllerTests.setUp(self)
        self.task_id = controller.ControllerTests.seed_execution_task(self)
        self.task = server.TASKS[self.task_id]
        self.task["acceptanceMode"] = "manual"
        self.task["execution"]["result"] = {
            "verification": [{"check_id": "check", "status": "failed"}], "manual_cases": [],
        }
        self.basis = server.execution_recheck_context(self.task, server.git_status(self.repo))
        self.assessor = types.SimpleNamespace(
            excludes=lambda task: False,
            current_inputs_match=mock.Mock(return_value=True),
            matches=lambda check, assessment, context: assessment["basis"] == context,
        )
        for field in ("firstAssessment", "secondAssessment"):
            self.task["execution"][field] = {
                "task_id": self.task_id, "basis": copy.deepcopy(self.basis), "checks": [{"check_id": "check"}],
            }
        patch = mock.patch.object(server, "BASELINE_CHECK_ASSESSORS", [
            (field, field, self.assessor, "excludes") for field in ("firstAssessment", "secondAssessment")
        ])
        patch.start()
        self.addCleanup(patch.stop)

    def test_one_git_observation_per_detail_and_next_read_detects_source_change(self):
        original = copy.deepcopy(self.task)
        with mock.patch.object(server, "git_status", wraps=server.git_status) as status:
            current = server.get_task_copy(self.task_id)
            self.assertEqual(status.call_count, 1)
            self.assertIn("firstAssessment", current["execution"])
            self.assertIn("secondAssessment", current["execution"])
            (self.repo / "README.md").write_text("source changed without a new commit\n")
            changed = server.get_task_copy(self.task_id)
            self.assertEqual(status.call_count, 2)
        self.assertNotIn("firstAssessment", changed["execution"])
        self.assertNotIn("secondAssessment", changed["execution"])
        self.assertEqual(self.assessor.current_inputs_match.call_count, 4)
        self.assertEqual(self.task, original)

    def test_every_read_rechecks_assessor_specific_inputs_and_keeps_original_failure(self):
        self.assertIn("firstAssessment", server.get_task_copy(self.task_id)["execution"])
        self.assessor.current_inputs_match.return_value = False
        result = server.get_task_copy(self.task_id)
        self.assertNotIn("firstAssessment", result["execution"])
        self.assertEqual(result["execution"]["result"]["verification"][0]["status"], "failed")
        self.assertIn("firstAssessment", self.task["execution"])

    def test_legacy_assessment_without_checkout_is_unknown_instead_of_a_read_error(self):
        self.task["worktree"].pop("path")
        result = server.get_task_copy(self.task_id)
        self.assertNotIn("firstAssessment", result["execution"])
        self.assertNotIn("secondAssessment", result["execution"])
        self.assertEqual(result["execution"]["result"]["verification"][0]["status"], "failed")

    def test_repository_projection_does_not_block_other_task_lock_users(self):
        entered, release = threading.Event(), threading.Event()

        def blocked_projection(task):
            entered.set()
            if not release.wait(5):
                raise AssertionError("projection was not released")

        def acquire_task_lock():
            with server.LOCK:
                return True

        with mock.patch.object(server, "refresh_repository_usage", side_effect=blocked_projection):
            with ThreadPoolExecutor(max_workers=2) as pool:
                detail = pool.submit(server.get_task_copy, self.task_id)
                try:
                    self.assertTrue(entered.wait(5))
                    self.assertTrue(pool.submit(acquire_task_lock).result(timeout=1))
                finally:
                    release.set()
                detail.result(timeout=5)

    def test_summaries_do_not_traverse_large_history_or_alias_live_state(self):
        class UncopyableHistory:
            def __deepcopy__(self, memo):
                raise AssertionError("list endpoint copied unused task history")

        self.task["largeUnusedHistory"] = UncopyableHistory()
        self.task["manualCompletion"] = {"completed": False, "nested": {"note": "original"}}
        result = server.list_task_summaries()
        result[0]["manualCompletion"]["nested"]["note"] = "changed response"
        self.assertEqual(self.task["manualCompletion"]["nested"]["note"], "original")

    def test_source_scope_reuses_validated_full_content_for_exclusions_only(self):
        (self.repo / "plan.md").write_text("plan one\n")
        expected_full = verification_results.source_fingerprint(self.repo)
        expected_excluded = verification_results.source_fingerprint(self.repo, ["plan.md"])
        with mock.patch.object(verification_results.subprocess, "run", wraps=verification_results.subprocess.run) as run:
            with verification_results.source_snapshot_scope():
                self.assertEqual(verification_results.source_fingerprint(self.repo), expected_full)
                count = run.call_count
                self.assertEqual(verification_results.source_fingerprint(self.repo, ["plan.md"]), expected_excluded)
                self.assertEqual(run.call_count, count)
        (self.repo / "README.md").write_text("updated source\n")
        with verification_results.source_snapshot_scope():
            self.assertNotEqual(verification_results.source_fingerprint(self.repo), expected_full)
            self.assertNotEqual(verification_results.source_fingerprint(self.repo, ["plan.md"]), expected_excluded)

    def test_excluded_observation_cannot_supply_missing_full_content(self):
        (self.repo / "plan.md").write_text("plan\n")
        expected_full = verification_results.source_fingerprint(self.repo)
        with mock.patch.object(verification_results.subprocess, "run", wraps=verification_results.subprocess.run) as run:
            with verification_results.source_snapshot_scope():
                verification_results.source_fingerprint(self.repo, ["plan.md"])
                count = run.call_count
                self.assertEqual(verification_results.source_fingerprint(self.repo), expected_full)
                self.assertGreater(run.call_count, count)

    def test_failed_scope_never_supplies_a_cached_success_to_next_scope(self):
        with verification_results.source_snapshot_scope():
            verification_results.source_fingerprint(self.repo)
        with verification_results.source_snapshot_scope(), mock.patch.object(
            verification_results.subprocess, "run", side_effect=OSError("unreadable checkout")
        ):
            with self.assertRaisesRegex(OSError, "unreadable"):
                verification_results.source_fingerprint(self.repo)


if __name__ == "__main__":
    unittest.main()
