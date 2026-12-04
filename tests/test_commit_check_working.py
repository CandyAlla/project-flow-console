from __future__ import annotations

import copy
import unittest
from unittest import mock

import commit_check_recheck
import commit_repair_scope
import test_baseline_log_flow as log_fixture
import test_commit_check_recheck as committed_fixture
import test_controller as controller


server = controller.server


class WorkingMaintenanceReceiptTests(unittest.TestCase):
    setUp = controller.ControllerTests.setUp
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task
    quick_result = controller.ControllerTests.quick_result
    write = log_fixture.BaselineLogFlowTests.write
    log_text = staticmethod(log_fixture.BaselineLogFlowTests.log_text)
    seed_log_baseline = log_fixture.BaselineLogFlowTests.seed_log_baseline
    failed_log_result = log_fixture.BaselineLogFlowTests.failed_log_result
    old_log = log_fixture.BaselineLogFlowTests.old_log
    own_log = log_fixture.BaselineLogFlowTests.own_log
    code_path = log_fixture.BaselineLogFlowTests.code_path
    scanner_path = log_fixture.BaselineLogFlowTests.scanner_path
    ready = committed_fixture.CommitCheckRecheckTests.ready

    def fixture(self, *, business_failure=False, shared_repair=False, invalid_own_log=False):
        task_id = self.ready()
        # The older maintenance fixture deliberately leaves its Plan untracked.
        # Working repair scope requires the entire dirty set to be tracked files.
        controller.run(["git", "add", "plan.md"], self.repo)
        controller.run(["git", "commit", "-m", "approved plan fixture"], self.repo)
        if shared_repair:
            self.write("Assets/Shared.cs", "class Shared {}\n")
            controller.run(["git", "add", "Assets/Shared.cs"], self.repo)
            controller.run(["git", "commit", "-m", "other task shared source"], self.repo)
            self.write("Assets/Shared.cs", "class Shared { /* explicit merge repair */ }\n")
        self.write(self.code_path, "class Feature { public bool Enabled => true; /* current repair */ }\n")
        if invalid_own_log:
            self.write(self.own_log, self.log_text("CurrentExperiment broken current log", invalid=True))
        task = server.get_task_copy(task_id)
        if business_failure:
            task["execution"]["result"]["verification"].append({
                "check_id": "CODE-01", "check": "Business invariant", "status": "failed",
                "result": "Still broken", "scope": self.code_path,
            })
        paths = [self.code_path]
        if shared_repair:
            paths.append("Assets/Shared.cs")
        if invalid_own_log:
            paths.append(self.own_log)
        scope = commit_repair_scope.capture(server.DEVICE_CONTROLLER, task, paths)
        task["execution"]["commitBusinessRecheck"] = {
            "mode": "working_tree", "status": "running", "runId": "fixture-current-repair",
            "repairScope": scope,
        }
        original = copy.deepcopy(task)
        # This is the private maintenance view. No live task ownership is adopted.
        commit_repair_scope.adopt(task, scope, "fixture")
        context = self.context(task)
        task["execution"]["commitCheckRecheck"] = commit_check_recheck.working_receipt(
            task, context, scope, at="fixture")
        return task_id, original, task, context, scope

    def context(self, task):
        return server.execution_recheck_context(task, server.git_status(self.repo))

    def test_receipt_refreshes_only_maintenance_view_without_live_ownership_or_stage(self):
        task_id, original, task, context, _ = self.fixture()
        before = copy.deepcopy(task)
        live_before = server.get_task_copy(task_id)
        status_before = server.git_status(self.repo)
        view = commit_check_recheck.candidate(task, context)
        self.assertIsNot(view, task)
        self.assertEqual(task, before)
        self.assertEqual(view["execution"]["result"], before["execution"]["result"])
        self.assertEqual(view["execution"]["taskChangedFiles"], before["execution"]["taskChangedFiles"])
        # Selected code comes from scope; the unselected own log comes from HEAD,
        # even though the original execution fingerprint is older than HEAD.
        self.assertEqual(view["execution"]["taskChangedFileFingerprints"][self.code_path],
                         before["execution"]["taskChangedFileFingerprints"][self.code_path])
        self.assertNotEqual(view["execution"]["taskChangedFileFingerprints"][self.own_log],
                            original["execution"]["taskChangedFileFingerprints"][self.own_log])
        self.assertEqual(server.blocking_verification_checks(task, task["execution"]["result"]), [])
        self.assertEqual(task["execution"]["checkResults"]["counts"]["notice"], 1)
        self.assertEqual(server.get_task_copy(task_id), live_before)
        self.assertEqual(server.git_status(self.repo)["digest"], status_before["digest"])
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])

    def test_unknown_business_failure_stays_blocking(self):
        _, _, task, _, _ = self.fixture(business_failure=True)
        blocked = server.blocking_verification_checks(task, task["execution"]["result"])
        self.assertEqual([row["check_id"] for row in blocked], ["CODE-01"])
        self.assertEqual(task["execution"]["checkResults"]["counts"]["notice"], 1)

    def test_explicit_new_shared_scope_is_only_visible_in_private_candidate(self):
        task_id, original, task, context, scope = self.fixture(shared_repair=True)
        path = "Assets/Shared.cs"
        self.assertNotIn(path, original["execution"]["taskChangedFiles"])
        view = commit_check_recheck.candidate(task, context)
        self.assertIsNot(view, task)
        self.assertEqual(view["execution"]["taskChangedFileFingerprints"][path], scope["fingerprints"][path])
        self.assertNotIn(path, server.get_task_copy(task_id)["execution"]["taskChangedFiles"])
        self.assertEqual(server.blocking_verification_checks(task, task["execution"]["result"]), [])

    def test_selected_but_invalid_own_log_stays_blocking(self):
        _, _, task, context, _ = self.fixture(invalid_own_log=True)
        self.assertIsNot(commit_check_recheck.candidate(task, context), task)
        blocked = server.blocking_verification_checks(task, task["execution"]["result"])
        self.assertEqual([row["check_id"] for row in blocked], ["experiment.maintenance-log-search"])

    def test_unselected_dirty_file_invalidates_receipt(self):
        _, _, task, _, scope = self.fixture()
        self.write("README.md", "unselected edit\n")
        context = self.context(task)
        self.assertIs(commit_check_recheck.candidate(task, context), task)
        with self.assertRaises(ValueError):
            commit_check_recheck.working_receipt(task, context, scope)
        with self.assertRaises(ValueError):
            commit_repair_scope.validate(server.DEVICE_CONTROLLER, task, scope, allow_adopted=True)
        self.assertEqual(server.blocking_verification_checks(task, task["execution"]["result"]), [])
        observed = task["execution"]["baselineLogAssessment"]
        self.assertEqual(observed["basis"]["code_digest"], context["code_digest"])
        self.assertEqual(observed["affected_paths"], [self.old_log])
        self.assertNotIn("README.md", task["execution"]["taskChangedFiles"])

    def test_foreign_task_or_repair_run_cannot_use_receipt(self):
        _, _, task, context, _ = self.fixture()
        for field, value in (("taskId", "other-task"), ("runId", "other-run")):
            changed = copy.deepcopy(task)
            changed["execution"]["commitCheckRecheck"][field] = value
            self.assertIs(commit_check_recheck.candidate(changed, context), changed)
        foreign = copy.deepcopy(task)
        foreign["id"] = "other-task"
        with self.assertRaises(ValueError):
            commit_check_recheck.working_receipt(foreign, context, foreign["execution"]["commitBusinessRecheck"]["repairScope"])

    def test_stale_manifest_cannot_be_reissued_as_current_receipt(self):
        _, _, task, context, scope = self.fixture()
        stale = copy.deepcopy(scope)
        stale["fullSourceRevision"] = "content-v1:" + "0" * 64
        task["execution"]["commitBusinessRecheck"]["repairScope"] = stale
        self.assertIs(commit_check_recheck.candidate(task, context), task)
        with self.assertRaises(ValueError):
            commit_check_recheck.working_receipt(task, context, stale)

    def test_selected_content_change_invalidates_even_old_context(self):
        _, _, task, context, scope = self.fixture()
        self.write(self.code_path, "class ChangedAfterReview {}\n")
        self.assertIs(commit_check_recheck.candidate(task, context), task)
        with self.assertRaises(ValueError):
            commit_check_recheck.working_receipt(task, self.context(task), scope)

    def test_same_content_stage_requires_fresh_fixed_observation(self):
        _, _, task, context, scope = self.fixture()
        with mock.patch.object(server.baseline_log_checks, "_report", wraps=server.baseline_log_checks._report) as report:
            self.assertEqual(server.blocking_verification_checks(task, task["execution"]["result"]), [])
            first_calls = report.call_count
            self.assertGreater(first_calls, 0)
            controller.run(["git", "add", self.code_path], self.repo)
            staged_context = self.context(task)
            self.assertNotEqual(context["code_digest"], staged_context["code_digest"])
            self.assertIs(commit_check_recheck.candidate(task, staged_context), task)
            # Content evidence remains valid, but the raw maintenance observation
            # must be reissued and the fixed scanner actually run after staging.
            task["execution"]["commitCheckRecheck"] = commit_check_recheck.working_receipt(
                task, staged_context, scope, at="after-stage")
            self.assertIsNot(commit_check_recheck.candidate(task, staged_context), task)
            self.assertEqual(server.blocking_verification_checks(task, task["execution"]["result"]), [])
            self.assertGreater(report.call_count, first_calls)

    def test_unproven_adoption_cannot_supply_selected_fingerprints(self):
        _, _, task, context, scope = self.fixture()
        task["execution"].pop(commit_repair_scope.HISTORY)
        with self.assertRaises(ValueError):
            commit_check_recheck.working_receipt(task, context, scope)

    def test_previously_owned_paths_still_require_explicit_candidate_adoption(self):
        _, original, _, context, scope = self.fixture()
        self.assertTrue(set(scope["paths"]) <= set(original["execution"]["taskChangedFiles"]))
        self.assertNotIn(commit_repair_scope.HISTORY, original["execution"])
        with self.assertRaisesRegex(ValueError, "完整采用记录"):
            commit_check_recheck.working_receipt(original, context, scope)

    def test_task_signature_change_invalidates_receipt(self):
        _, _, task, context, _ = self.fixture()
        task["execution"]["result"]["summary"] = "new unobserved business report"
        self.assertIs(commit_check_recheck.candidate(task, context), task)


if __name__ == "__main__":
    unittest.main()
