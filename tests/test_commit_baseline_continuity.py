"""Real staging/commits retain maintenance scope without hiding new failures.

Run: python3 -m unittest discover -s tests -p 'test_commit_baseline_continuity.py' -v
All Git writes and task files belong to an isolated temporary fixture. No live
task, Unity process or external model is used.
"""
from __future__ import annotations

import contextlib
import copy
import subprocess
import unittest
from unittest import mock

import test_baseline_log_flow as fixtures
import test_controller as controller


server = controller.server


class CommitBaselineContinuityTests(unittest.TestCase):
    for _name in (
        "setUp", "tearDown", "seed_execution_task", "quick_result", "write",
        "seed_log_baseline", "failed_log_result", "execute", "old_log", "own_log",
        "code_path", "scanner_path",
    ):
        locals()[_name] = getattr(fixtures.BaselineLogFlowTests, _name)
    log_text = staticmethod(fixtures.BaselineLogFlowTests.log_text)

    @contextlib.contextmanager
    def no_models(self):
        with mock.patch.object(server, "run_implementation", side_effect=AssertionError("Commit checks must not reimplement")), \
                mock.patch.object(server, "run_review", side_effect=AssertionError("Do not fabricate another Review")), \
                mock.patch.object(server, "run_codex_structured", side_effect=AssertionError("Fixed checks need no model")), \
                mock.patch.object(server, "run_app_server_structured", side_effect=AssertionError("No model during commit")):
            yield

    def ready(self):
        task_id = self.seed_log_baseline()
        server.TASKS[task_id].update({"acceptanceMode": "device_after_commit", "acceptancePlatforms": ["ios"]})
        payload = self.failed_log_result()
        first = payload["manual_cases"][0]
        payload["manual_cases"] = [{**copy.deepcopy(first), "title": f"Required original case {i + 1}"} for i in range(31)]
        task, _review = self.execute(task_id, payload=payload)
        self.assertEqual(task["stage"], "commit")
        self.assertEqual(task["execution"]["review"]["verdict"], "pass")
        self.assertIn("baselineLogAssessment", task["execution"])
        self.assertFalse(task["verification"]["approved"])
        return task_id, copy.deepcopy(task)

    def manual_commit(self, *, paths=None):
        controller.run(["git", "add", "--", *(paths or [self.code_path, self.own_log, "plan.md"])], self.repo)
        controller.run(["git", "commit", "-m", "user manually commits isolated fixture"], self.repo)
        return server.git_status(self.repo)

    def assert_delivery_unchanged(self, task, original):
        self.assertEqual(task["execution"]["result"], original["execution"]["result"])
        self.assertEqual(task["execution"]["review"], original["execution"]["review"])
        self.assertEqual(task["execution"]["taskChangedFileFingerprints"], original["execution"]["taskChangedFileFingerprints"])
        self.assertEqual(len(task["execution"]["result"]["manual_cases"]), 31)
        self.assertFalse(task["verification"]["approved"])

    def assert_delivery_not_ready(self, task_id, original):
        before = server.git_status(self.repo)
        with self.no_models(), self.assertRaises(server.WorkflowError):
            server.require_commit_readiness(server.get_task_copy(task_id))
        task = server.get_task_copy(task_id)
        self.assertEqual(server.git_status(self.repo)["digest"], before["digest"])
        self.assertEqual(task["stage"], "commit")
        self.assertFalse(task["git"]["committed"])
        self.assert_delivery_unchanged(task, original)

    def test_pure_staging_reobserves_baseline_and_does_not_reblock_commit_readiness(self):
        task_id, original = self.ready()
        status = server.git_status(self.repo)
        with self.no_models():
            server.stage_task(task_id, status["digest"], [self.code_path, self.own_log])
            staged = server.git_status(self.repo)
            self.assertNotEqual(staged["digest"], status["digest"])
            self.assertEqual(staged["head"], status["head"])
            task = server.get_task_copy(task_id)
            server.require_commit_readiness(task)
        self.assertEqual(task["execution"]["checkResults"]["counts"]["blocking"], 0)
        self.assertEqual(task["execution"]["checkResults"]["counts"]["notice"], 1)
        self.assertEqual(task["execution"]["baselineLogAssessment"]["basis"]["code_digest"], staged["digest"])
        self.assert_delivery_unchanged(task, original)
        self.assertEqual(task["stage"], "commit")
        self.assertFalse(task["git"]["committed"])

    def test_same_content_manual_commit_confirms_without_new_user_recheck_or_git_write(self):
        task_id, original = self.ready()
        status = self.manual_commit()
        self.assertNotEqual(status["head"], original["execution"]["baselineLogAssessment"]["basis"]["head"])
        self.assertFalse(status["entries"])
        with self.no_models(), mock.patch.object(server.commit_check_recheck, "refresh",
                side_effect=AssertionError("Registration needs no fresh maintenance scan")):
            commit_id = server.confirm_manual_commit(task_id, status["digest"])
        task = server.get_task_copy(task_id)
        self.assertEqual(commit_id, status["head"])
        self.assertEqual(server.git_status(self.repo)["digest"], status["digest"])
        self.assertEqual(task["git"]["commitSource"], "manual")
        self.assertEqual(task["stage"], "verify")
        self.assertEqual(task["deviceAcceptance"]["status"], "waiting_build")
        self.assert_delivery_unchanged(task, original)

    def confirm_with_fresh_observation(self, task_id, original):
        status = server.git_status(self.repo)
        with self.no_models():
            # Stale provenance cannot silently stand in for current evidence.
            # The current scope observer may now validate committed bytes
            # directly. If it cannot observe them, the old receipt is no pass.
            server.assessment_reuse.clear()
            with mock.patch.object(server.baseline_log_checks, "classify", return_value=None):
                with self.assertRaises(server.WorkflowError):
                    server.require_commit_readiness(server.get_task_copy(task_id))
            with mock.patch.object(server.commit_check_recheck, "refresh", wraps=server.commit_check_recheck.refresh) as refresh:
                # Maintenance review remains available as an explicit action.
                server.commit_check_recheck.refresh(server.DEVICE_CONTROLLER, task_id, status["digest"])
                confirmed = server.confirm_manual_commit(task_id, status["digest"])
        refresh.assert_called_once()
        task = server.get_task_copy(task_id)
        self.assertEqual(confirmed, status["head"])
        self.assertEqual(server.git_status(self.repo)["digest"], status["digest"])
        self.assertEqual(task["git"]["commitSource"], "manual")
        self.assertEqual(task["stage"], "verify")
        self.assertEqual(task["deviceAcceptance"]["status"], "waiting_build")
        receipt = task["execution"]["commitCheckRecheck"]
        self.assertEqual(receipt["basis"]["head"], status["head"])
        self.assertNotEqual(receipt["fingerprints"], original["execution"]["taskChangedFileFingerprints"])
        self.assertEqual(task["execution"]["checkResults"]["counts"]["notice"], 1)
        self.assertEqual(task["execution"]["checkResults"]["counts"]["blocking"], 0)
        self.assert_delivery_unchanged(task, original)

    def test_explicit_content_recheck_preserves_original_delivery_before_registration(self):
        task_id, original = self.ready()
        self.write(self.code_path, "class Feature { public bool Enabled => true; /* user commit */ }\n")
        self.manual_commit()
        self.confirm_with_fresh_observation(task_id, original)

    def test_committed_valid_log_can_be_explicitly_reobserved_before_registration(self):
        task_id, original = self.ready()
        self.write(self.own_log, self.log_text("CurrentExperiment revised evidence after Review"))
        self.manual_commit()
        self.confirm_with_fresh_observation(task_id, original)

    def test_new_plan_requirement_for_global_log_success_stays_blocking(self):
        task_id, original = self.ready()
        with (self.repo / "plan.md").open("a", encoding="utf-8") as document:
            document.write("\n- 本任务必须修复全库日志扫描，所有维护记录均需有效。\n")
        self.manual_commit()
        self.assert_delivery_not_ready(task_id, original)

    def test_worktree_directive_stops_stage_without_expanding_approved_scope(self):
        task_id, original = self.ready()
        path = self.repo / "plan.md"
        path.write_text(original["plan"]["markdown"] + "\n- 全库日志扫描必须完整通过。\n", encoding="utf-8")
        before = server.git_status(self.repo)
        with self.no_models(), self.assertRaisesRegex(server.WorkflowError, "全库日志扫描仍失败"):
            server.stage_task(task_id, before["digest"], [self.code_path, self.own_log])
        self.assertEqual(server.git_status(self.repo)["digest"], before["digest"])
        current = server.get_task_state_copy(task_id)
        self.assertFalse(server.baseline_log_checks.scope_requires_global_logs(current))
        self.assertEqual(current["plan"]["markdown"], original["plan"]["markdown"])
        self.assert_delivery_unchanged(current, original)

    def test_worktree_failure_note_keeps_unrelated_failure_visible_without_changing_commit_scope(self):
        task_id, original = self.ready()
        path = self.repo / "plan.md"
        path.write_text(original["plan"]["markdown"] + "\n- 已核对本任务日志，不代表全库日志扫描通过。\n", encoding="utf-8")
        self.manual_commit()
        current = server.get_task_copy(task_id)
        with self.no_models():
            server.require_commit_readiness(current)
        self.assertEqual(current["execution"]["checkResults"]["counts"]["notice"], 1)
        self.assertEqual(current["execution"]["checkResults"]["counts"]["blocking"], 0)
        self.assert_delivery_unchanged(current, original)

    def test_legacy_manual_acceptance_does_not_hide_conflict_when_projection_drops_old_assessment(self):
        task_id = self.seed_log_baseline()
        task, _ = self.execute(task_id)
        self.assertEqual(task["stage"], "verify")
        server.approve_manual_verification(task_id, [True], "完成本任务原验收项")
        original = server.get_task_state_copy(task_id)
        self.assertTrue(original["verification"]["approved"])
        self.assertIn("baselineLogAssessment", original["execution"])
        with (self.repo / "plan.md").open("a", encoding="utf-8") as document:
            document.write("\n- The repo-wide log scan must pass.\n")
        projected = server.get_task_copy(task_id)
        self.assertNotIn("baselineLogAssessment", projected["execution"])
        self.assertTrue(server.baseline_log_checks.conflicting_delivery_directive(projected))
        history_only = copy.deepcopy(projected)
        for row in history_only["execution"]["checkResults"]["items"]:
            if row["check_id"] == "experiment.maintenance-log-search":
                row.update(route="notice", reason_category="superseded_check")
        self.assertFalse(server.baseline_log_checks.conflicting_delivery_directive(history_only))
        unrelated = copy.deepcopy(projected)
        for check in unrelated["execution"]["result"]["verification"]:
            if check.get("check_id") == "experiment.maintenance-log-search":
                check["command"] = "python3 Tools/check_payments.py"
        self.assertFalse(server.baseline_log_checks.conflicting_delivery_directive(unrelated))
        before = server.git_status(self.repo)
        with self.no_models(), self.assertRaisesRegex(server.WorkflowError, "全库日志扫描仍失败"):
            server.stage_task(task_id, before["digest"], [self.code_path, self.own_log])
        self.assertEqual(server.git_status(self.repo)["digest"], before["digest"])
        current = server.get_task_state_copy(task_id)
        self.assertEqual(current["verification"], original["verification"])
        self.assertEqual(current["execution"]["result"], original["execution"]["result"])

    def test_invalid_own_log_remains_blocking_after_explicit_fixed_scanner_recheck(self):
        task_id, original = self.ready()
        self.write(self.own_log, self.log_text("CurrentExperiment owned log", invalid=True))
        status = self.manual_commit()
        with self.no_models():
            observed = server.commit_check_recheck.refresh(server.DEVICE_CONTROLLER, task_id, status["digest"])
        self.assertGreater(observed["execution"]["checkResults"]["counts"]["blocking"], 0)
        self.assert_delivery_not_ready(task_id, original)

    def test_invalid_own_log_remains_not_ready_after_optional_observation_fails(self):
        task_id, original = self.ready()
        self.write(self.own_log, self.log_text("CurrentExperiment owned log", invalid=True))
        self.manual_commit()
        with mock.patch.object(server.commit_check_recheck, "refresh", wraps=server.commit_check_recheck.refresh) as refresh:
            server.commit_check_recheck.refresh_if_needed(
                server.DEVICE_CONTROLLER, task_id, server.git_status(self.repo)["digest"])
            self.assert_delivery_not_ready(task_id, original)
        refresh.assert_called_once()
        task = server.get_task_copy(task_id)
        self.assertGreater(task["execution"]["checkResults"]["counts"]["blocking"], 0)
        # A current failed observation is retained; checking it again does
        # not create another refresh receipt or erase the same failure.
        receipt = copy.deepcopy(task["execution"]["commitCheckRecheck"])
        with mock.patch.object(server.commit_check_recheck, "refresh", wraps=server.commit_check_recheck.refresh) as refresh:
            server.commit_check_recheck.refresh_if_needed(
                server.DEVICE_CONTROLLER, task_id, server.git_status(self.repo)["digest"])
            self.assert_delivery_not_ready(task_id, original)
        refresh.assert_not_called()
        self.assertEqual(server.TASKS[task_id]["execution"]["commitCheckRecheck"], receipt)

    def test_business_failure_still_blocks_delivery_after_explicit_content_observation(self):
        task_id, _original = self.ready()
        self.write(self.code_path, "class Feature { public bool Enabled => true; /* user commit */ }\n")
        failure = {"check_id": "current.compile", "scope": "current task", "check": "Compilation",
                   "status": "failed", "result": "CS0103", "command": "Unity -batchmode",
                   "evidence": "Actual current compilation failed"}
        with server.mutate_task(task_id) as task:
            task["execution"]["result"]["verification"].append(copy.deepcopy(failure))
        original = copy.deepcopy(server.TASKS[task_id])
        self.manual_commit()
        with mock.patch.object(server.commit_check_recheck, "refresh", wraps=server.commit_check_recheck.refresh) as refresh:
            server.commit_check_recheck.refresh_if_needed(
                server.DEVICE_CONTROLLER, task_id, server.git_status(self.repo)["digest"])
            self.assert_delivery_not_ready(task_id, original)
        refresh.assert_called_once()
        task = server.get_task_copy(task_id)
        self.assertIn(failure, task["execution"]["result"]["verification"])
        self.assertEqual(task["execution"]["checkResults"]["counts"]["notice"], 1)
        self.assertEqual(task["execution"]["checkResults"]["counts"]["blocking"], 1)

    def test_unfinished_review_still_blocks_controller_delivery_without_auto_refresh(self):
        task_id, _original = self.ready()
        self.write(self.code_path, "class Feature { public bool Enabled => true; /* user commit */ }\n")
        self.manual_commit()
        with server.mutate_task(task_id) as task:
            task["execution"]["review"] = {"verdict": "needs_fix", "findings": [{"title": "Callback still missing"}]}
        original = copy.deepcopy(server.TASKS[task_id])
        with mock.patch.object(server.commit_check_recheck, "refresh", side_effect=AssertionError("Unfinished Review cannot auto-recheck")):
            self.assert_delivery_not_ready(task_id, original)
        self.assertNotIn("commitCheckRecheck", server.TASKS[task_id]["execution"])

    def test_dirty_owned_file_still_blocks_controller_delivery_without_auto_refresh(self):
        task_id, original = self.ready()
        self.write(self.code_path, "class Feature { public bool Enabled => true; /* user commit */ }\n")
        self.manual_commit()
        self.write(self.code_path, "class Feature { public bool Enabled => false; /* uncommitted */ }\n")
        with mock.patch.object(server.commit_check_recheck, "refresh", side_effect=AssertionError("Dirty ownership cannot auto-recheck")):
            self.assert_delivery_not_ready(task_id, original)
        self.assertNotIn("commitCheckRecheck", server.TASKS[task_id]["execution"])

    def test_missing_original_ownership_is_not_recreated_by_delivery_gate(self):
        task_id, _original = self.ready()
        self.write(self.code_path, "class Feature { public bool Enabled => true; /* user commit */ }\n")
        self.manual_commit()
        with server.mutate_task(task_id) as task:
            task["execution"]["taskChangedFileFingerprints"].pop(self.code_path)
        original = copy.deepcopy(server.TASKS[task_id])
        with mock.patch.object(server.commit_check_recheck, "refresh", side_effect=AssertionError("Missing ownership cannot auto-recheck")):
            self.assert_delivery_not_ready(task_id, original)
        self.assertNotIn("commitCheckRecheck", server.TASKS[task_id]["execution"])

    def test_same_id_real_business_failure_survives_commit_and_unrelated_baseline_notice(self):
        task_id, _original = self.ready()
        failure = {"check_id": "experiment.maintenance-log-search", "scope": "current feature runtime",
                   "check": "Current callback behavior", "command": "python3 Tools/verify_feature.py",
                   "status": "failed", "result": "Required callback is missing", "evidence": "Current-build runtime failure"}
        with server.mutate_task(task_id) as task:
            task["execution"]["result"]["verification"].append(copy.deepcopy(failure))
        original = copy.deepcopy(server.TASKS[task_id])
        self.manual_commit()
        with self.no_models():
            candidate = server.get_task_copy(task_id)
            remaining = server.blocking_verification_checks(candidate, candidate["execution"]["result"])
        self.assertEqual(remaining, [failure])
        self.assertEqual(candidate["execution"]["checkResults"]["counts"]["notice"], 1)
        self.assert_delivery_not_ready(task_id, original)

    def concurrent_commit_confirmation(self, change):
        task_id, original = self.ready()
        self.write(self.code_path, "class Feature { public bool Enabled => true; /* user commit */ }\n")
        status = self.manual_commit()
        server.commit_check_recheck.refresh(server.DEVICE_CONTROLLER, task_id, status["digest"])
        command_ok = server.command_ok
        intercepted = []
        failure = {"check_id": "runtime.just-reproduced", "scope": "current callback",
                   "check": "Newly reproduced callback failure", "status": "failed",
                   "command": "", "result": "Current build still loses the callback",
                   "evidence": "User failure arrived while confirming the existing commit"}

        def read_then_change(command, *args, **kwargs):
            result = command_ok(command, *args, **kwargs)
            if command[:4] == ["git", "show", "-s", "--format=%s"]:
                self.assertFalse(intercepted, "The single confirmation should read one commit message")
                intercepted.append(copy.deepcopy(server.TASKS[task_id]["execution"]["commitCheckRecheck"]))
                if change == "archive":
                    server.archive_task(task_id)
                elif change == "failed_check":
                    with server.mutate_task(task_id) as task:
                        task["execution"]["result"]["verification"].append(copy.deepcopy(failure))
                else:
                    # This models a separate user/tool changing Git while the
                    # controller only reads it. It must not confirm the old HEAD.
                    controller.run(["git", "commit", "--allow-empty", "-m", "concurrent user commit"], self.repo)
            return result

        with self.no_models(), \
                mock.patch.object(server.commit_check_recheck, "refresh", wraps=server.commit_check_recheck.refresh) as refresh, \
                mock.patch.object(server, "command_ok", side_effect=read_then_change), \
                self.assertRaises(server.WorkflowError):
            server.confirm_manual_commit(task_id, status["digest"])

        refresh.assert_not_called()
        self.assertEqual(len(intercepted), 1)
        task = server.get_task_copy(task_id)
        self.assertEqual(task["stage"], "commit")
        self.assertFalse(task["git"]["committed"])
        self.assertFalse(task["git"].get("commitId"))
        self.assertFalse(task["verification"]["approved"])
        self.assertNotEqual((task.get("deviceAcceptance") or {}).get("status"), "waiting_build")
        self.assertEqual(task["execution"]["review"], original["execution"]["review"])
        self.assertEqual(task["execution"]["result"]["manual_cases"], original["execution"]["result"]["manual_cases"])
        self.assertEqual(task["execution"]["taskChangedFileFingerprints"], original["execution"]["taskChangedFileFingerprints"])
        self.assertEqual(task["execution"]["commitCheckRecheck"], intercepted[0],
                         "The completed read-only observation remains historical evidence")
        self.assertFalse(any("已确认人工 Commit" in event["message"] for event in task["events"]))
        latest = server.git_status(self.repo)
        if change == "archive":
            self.assertTrue(task.get("archivedAt"))
            self.assertEqual(latest["digest"], status["digest"])
        elif change == "failed_check":
            self.assertIn(failure, task["execution"]["result"]["verification"])
            self.assertEqual(latest["digest"], status["digest"])
        else:
            self.assertNotEqual(latest["head"], status["head"])
            self.assertNotEqual(latest["digest"], status["digest"])
            self.assertFalse(latest["entries"])
            self.assertEqual(subprocess.check_output(
                ["git", "rev-list", "--count", f"{status['head']}..HEAD"], cwd=self.repo, text=True).strip(), "1")

    def test_archive_while_reading_commit_message_prevents_final_confirmation(self):
        self.concurrent_commit_confirmation("archive")

    def test_new_failed_check_while_reading_commit_message_is_preserved_and_not_confirmed(self):
        self.concurrent_commit_confirmation("failed_check")

    def test_new_git_head_while_reading_commit_message_prevents_recording_old_commit(self):
        self.concurrent_commit_confirmation("git_head")


if __name__ == "__main__":
    unittest.main()
