"""Fixed ending evidence survives commit representation changes, not failures.

All checker inputs, Git writes and task state are isolated temporary fixtures.
The actual trusted fixture runners execute; no model, Unity or live task runs.
"""
from __future__ import annotations

import copy
import hashlib
import unittest
from unittest import mock

import test_baseline_ending_checks as ending_fixture
import test_controller as controller


server = controller.server
ending = server.baseline_ending_checks


class CommitEndingRecheckTests(unittest.TestCase):
    setUp = controller.ControllerTests.setUp
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task

    def ready(self, *, changed_after_review=True):
        fixture = ending_fixture.BaselineEndingChecksTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fixture = fixture
        self.repo = fixture.root
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        fixture_task = copy.deepcopy(fixture.task)
        task.update({key: value for key, value in fixture_task.items()
                     if key not in {"id", "execution", "plan", "worktree"}})
        task["plan"].update(fixture_task["plan"])
        (self.repo / "plan.md").write_text(task["plan"]["markdown"])
        result = copy.deepcopy(fixture.result)
        result.update({"outcome": "ready_for_verification", "blockers": [], "issues": [],
                       "manual_cases": [{"title": "Verify approved prefill on device", "required": True}]})
        result["verification"] = [{**fixture.check, "scope": scope} for scope in (
            "结算规则、Prefab引用及后续断言", "结算规则、Prefab引用及快照版本断言",
            "结算规则、Prefab引用、Spine idle 和快照断言")]
        task["execution"].update(fixture_task["execution"])
        task["execution"].update({"status": "complete", "phase": "complete", "flowMode": "standard",
                                  "review": {"verdict": "pass", "findings": []},
                                  "completionBlockers": [], "result": result})
        task.update({"stage": "commit", "acceptanceMode": "device_after_commit", "acceptancePlatforms": ["ios"]})
        self.assertEqual(server.blocking_verification_checks(task, result), [])
        original = copy.deepcopy(task)
        if changed_after_review:
            script = (self.repo / ending.PREFILL).read_text() + "\n# isolated committed source update\n"
            fixture.write(ending.PREFILL, script)
            fixture.patch("TRUSTED_PREFILL_SHA256", {hashlib.sha256(script.encode()).hexdigest()})
        fixture.git("add", ".")
        fixture.git("commit", "-qm", "user commits approved prefill")
        self.assertFalse(server.git_status(self.repo)["entries"])
        return task_id, original

    def refresh_if_needed(self, task_id):
        return server.commit_check_recheck.refresh_if_needed(
            server.DEVICE_CONTROLLER, task_id, server.git_status(self.repo)["digest"])

    def assert_original_delivery(self, task_id, original):
        task = server.TASKS[task_id]
        self.assertEqual(task["execution"]["result"], original["execution"]["result"])
        self.assertEqual(task["execution"]["review"], original["execution"]["review"])
        self.assertEqual(task["execution"]["taskChangedFileFingerprints"],
                         original["execution"]["taskChangedFileFingerprints"])
        self.assertFalse(task["verification"]["approved"])

    def test_explicit_ending_recheck_preserves_failed_ledger_before_registration(self):
        task_id, original = self.ready()
        status = server.git_status(self.repo)
        with mock.patch.object(server, "run_review", side_effect=AssertionError("No new Review")), \
                mock.patch.object(server, "run_implementation", side_effect=AssertionError("No implementation")), \
                mock.patch.object(server.commit_check_recheck, "refresh", wraps=server.commit_check_recheck.refresh) as refresh:
            self.refresh_if_needed(task_id)
            commit = server.confirm_manual_commit(task_id, status["digest"])
        refresh.assert_called_once()
        task = server.TASKS[task_id]
        self.assertEqual(commit, status["head"])
        self.assertEqual(server.git_status(self.repo)["digest"], status["digest"])
        self.assertEqual(task["stage"], "verify")
        self.assertEqual(task["deviceAcceptance"]["status"], "waiting_build")
        self.assertEqual(task["execution"]["checkResults"]["counts"]["notice"], 3)
        self.assertEqual(task["execution"]["checkResults"]["counts"]["blocking"], 0)
        observation = task["execution"]["baselineEndingAssessment"]
        self.assertEqual(observation["basis"]["head"], status["head"])
        self.assertEqual(observation["observations"]["diagnostic"]["exit_code"], 1)
        self.assertEqual(observation["idle_failures"], list(ending.IDLES))
        self.assert_original_delivery(task_id, original)

    def test_receipt_without_ending_evidence_does_not_hide_newly_supported_runner(self):
        task_id, original = self.ready()
        status = server.git_status(self.repo)
        with mock.patch.object(ending, "TRUSTED_PREFILL_SHA256", set()):
            server.commit_check_recheck.refresh(server.DEVICE_CONTROLLER, task_id, status["digest"])
        receipt = copy.deepcopy(server.TASKS[task_id]["execution"]["commitCheckRecheck"])
        self.assertNotIn("baselineEndingAssessment", server.TASKS[task_id]["execution"])
        task = server.get_task_copy(task_id)
        context = server.execution_recheck_context(task, status)
        self.assertIsNot(server.commit_check_recheck.candidate(task, context), task)
        with mock.patch.object(server.commit_check_recheck, "refresh", wraps=server.commit_check_recheck.refresh) as refresh:
            self.refresh_if_needed(task_id)
        refresh.assert_called_once()
        self.assertIn(receipt, server.TASKS[task_id]["execution"]["commitCheckRecheckHistory"])
        self.assertIn("baselineEndingAssessment", server.TASKS[task_id]["execution"])
        self.assert_original_delivery(task_id, original)

    def test_same_owned_bytes_still_refresh_missing_current_head_evidence(self):
        task_id, original = self.ready(changed_after_review=False)
        with mock.patch.object(server.commit_check_recheck, "refresh", wraps=server.commit_check_recheck.refresh) as refresh:
            self.refresh_if_needed(task_id)
        refresh.assert_called_once()
        self.assertIn("baselineEndingAssessment", server.TASKS[task_id]["execution"])
        self.assert_original_delivery(task_id, original)

    def test_fresh_each_row_coverage_does_not_repeat_runner_or_receipt(self):
        task_id, original = self.ready()
        self.refresh_if_needed(task_id)
        receipt = copy.deepcopy(server.TASKS[task_id]["execution"]["commitCheckRecheck"])
        with mock.patch.object(server.commit_check_recheck, "refresh", side_effect=AssertionError("Fresh receipt")), \
                mock.patch.object(ending, "_observe", side_effect=AssertionError("Fresh observation")):
            self.refresh_if_needed(task_id)
        self.assertEqual(server.TASKS[task_id]["execution"]["commitCheckRecheck"], receipt)
        self.assert_original_delivery(task_id, original)

    def test_ignored_input_stales_assessment_even_with_same_receipt_and_git_digest(self):
        task_id, original = self.ready()
        self.refresh_if_needed(task_id)
        status = server.git_status(self.repo)
        exclude = self.repo / ".git/info/exclude"
        exclude.write_text(exclude.read_text() + "\n# ignored-input evidence changed\n")
        self.assertEqual(server.git_status(self.repo)["digest"], status["digest"])
        with mock.patch.object(server.commit_check_recheck, "refresh", wraps=server.commit_check_recheck.refresh) as refresh:
            self.refresh_if_needed(task_id)
        refresh.assert_called_once()
        self.assertIn("baselineEndingAssessment", server.TASKS[task_id]["execution"])
        self.assert_original_delivery(task_id, original)

    def test_known_id_with_business_scope_does_not_trigger_an_arbitrary_command(self):
        task_id, _ = self.ready()
        task = server.TASKS[task_id]
        failure = {**task["execution"]["result"]["verification"][0], "scope": "current device behavior",
                   "command": "python3 Tools/actual_business.py", "result": "New runtime failure"}
        task["execution"]["result"]["verification"] = [failure]
        with mock.patch.object(server.commit_check_recheck, "refresh", side_effect=AssertionError("Unknown runner")), \
                mock.patch.object(ending, "_observe", side_effect=AssertionError("No fixed candidate")):
            self.refresh_if_needed(task_id)
        self.assertEqual(task["execution"]["result"]["verification"], [failure])
        self.assertNotIn("commitCheckRecheck", task["execution"])

    def test_real_business_failure_remains_blocking_after_maintenance_refresh(self):
        task_id, _ = self.ready()
        failure = {"check_id": "current.build", "scope": "prefill compilation", "check": "Compilation",
                   "status": "failed", "command": "Unity -batchmode", "result": "CS0103"}
        server.TASKS[task_id]["execution"]["result"]["verification"].append(failure)
        original = copy.deepcopy(server.TASKS[task_id])
        self.refresh_if_needed(task_id)
        with self.assertRaises(server.WorkflowError):
            server.require_commit_readiness(server.get_task_copy(task_id))
        task = server.TASKS[task_id]
        self.assertEqual(task["execution"]["checkResults"]["counts"]["notice"], 3)
        self.assertEqual(task["execution"]["checkResults"]["counts"]["blocking"], 1)
        self.assertFalse(task["git"]["committed"])
        self.assert_original_delivery(task_id, original)

    def test_new_explicit_animation_requirement_revokes_old_notice(self):
        task_id, _ = self.ready()
        self.refresh_if_needed(task_id)
        server.TASKS[task_id]["userInputHistory"].append({
            "role": "user", "time": "2026-10-29T10:00:00Z", "note": "本任务必须补齐六个 idle 动画。"})
        original = copy.deepcopy(server.TASKS[task_id])
        with mock.patch.object(ending, "_observe", side_effect=AssertionError("Explicit scope prevents exclusion")), \
                self.assertRaises(server.WorkflowError):
            self.refresh_if_needed(task_id)
            server.require_commit_readiness(server.get_task_copy(task_id))
        task = server.TASKS[task_id]
        self.assertNotIn("baselineEndingAssessment", task["execution"])
        self.assertEqual(task["execution"]["checkResults"]["counts"]["blocking"], 3)
        self.assertFalse(task["git"]["committed"])
        self.assert_original_delivery(task_id, original)

    def test_committed_new_assertion_failure_cannot_reuse_old_six_idle_exclusion(self):
        task_id, original = self.ready()
        self.refresh_if_needed(task_id)
        self.fixture.write(ending_fixture.TAIL, "new actual business failure")
        self.fixture.git("add", ending_fixture.TAIL)
        self.fixture.git("commit", "-qm", "separate committed input change")
        self.refresh_if_needed(task_id)
        with self.assertRaises(server.WorkflowError):
            server.require_commit_readiness(server.get_task_copy(task_id))
        task = server.TASKS[task_id]
        self.assertNotIn("baselineEndingAssessment", task["execution"])
        self.assertEqual(task["execution"]["checkResults"]["counts"]["blocking"], 3)
        self.assertFalse(task["git"]["committed"])
        self.assert_original_delivery(task_id, original)

    def test_dirty_or_missing_ownership_does_not_adopt_committed_fingerprints(self):
        task_id, _ = self.ready()
        for change in ("dirty", "missing", "mixed"):
            with self.subTest(change=change):
                original = copy.deepcopy(server.TASKS[task_id])
                content = (self.repo / ending.PREFILL_OWNER).read_text()
                if change == "dirty":
                    self.fixture.write(ending.PREFILL_OWNER, "uncommitted feature")
                elif change == "missing":
                    server.TASKS[task_id]["execution"]["taskChangedFileFingerprints"].pop(ending.PREFILL_OWNER)
                else:
                    server.TASKS[task_id]["execution"]["taskMixedChangedFiles"] = [ending.PREFILL_OWNER]
                with mock.patch.object(ending, "_observe", side_effect=AssertionError("No candidate ownership")):
                    self.refresh_if_needed(task_id)
                self.assertNotIn("baselineEndingAssessment", server.get_task_copy(task_id)["execution"])
                self.assertFalse(server.TASKS[task_id]["git"]["committed"])
                server.TASKS[task_id] = original
                self.fixture.write(ending.PREFILL_OWNER, content)


if __name__ == "__main__":
    unittest.main()
