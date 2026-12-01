import copy
import unittest
from unittest import mock

import review_repair_window as window
import test_review_recovery as fixtures

server = fixtures.server
HARD = "Review 定向修复达到 30 分钟绝对上限，已自动停止；已有结果与 Worktree 改动均已保留。"


def prior_repairs(task, path, current):
    execution = task["execution"]
    root = task["worktree"]["path"]
    runs = [{"stage": "review", "id": "original-review", "status": "completed", "outputApplied": True, "cwd": root}]
    attempts, ledgers = [], []
    for n, fingerprint in enumerate(["earlier-bytes", current], 1):
        run_id, attempt_id = f"run-{n}", f"attempt-{n}"
        runs.append({"stage": "execution", "id": run_id, "transport": "cli", "cwd": root, "status": "failed", "error": HARD})
        attempts.append({"id": attempt_id, "mode": "standard", "status": "interrupted", "worktree": root,
                         "startedAt": f"2026-11-25T0{n}:00:00+08:00",
                         "attributedChangedFiles": [path], "afterSnapshot": {path: fingerprint}})
        ledgers.append({"version": 1, "attemptId": attempt_id, "runId": run_id, "worktree": root,
                        "receipts": {path: {"eventId": "written", "fingerprint": fingerprint}}})
    execution.update(lastCodexRun={"sessionSlot": "review", "runId": "original-review"},
                     implementationAttempt=attempts[-1], implementationAttemptHistory=attempts[:-1],
                     writeOwnership=ledgers[-1], writeOwnershipHistory=ledgers[:-1],
                     reviewRepairHistory=[{"review": copy.deepcopy(execution["review"]), "time": "2026-11-25T00:00:00+08:00"}])
    task.setdefault("knowledgeUsage", {})["runs"] = runs


class WindowEligibilityTests(unittest.TestCase):
    def setUp(self):
        self.task = {"worktree": {"path": "/checkout"}, "execution": {"review": {"verdict": "needs_fix",
                     "findings": [{"file": "game.cs", "line": 10, "title": "Reward consumed twice", "detail": "Closing twice"}]}}}
        prior_repairs(self.task, "game.cs", "current")

    def reserve(self, task=None, seconds=1800):
        return window.reserve(task or self.task, "next", {"game.cs": "current"}, seconds)

    def test_once_per_group_including_reworded_or_shifted_evidence(self):
        self.assertEqual(self.reserve()["hardSeconds"], 2700)
        execution = self.task["execution"]
        execution["review"]["findings"][0].update(line=19, detail="Duplicate callback on a later line")
        prior_repairs(self.task, "game.cs", "current")
        self.assertIsNone(self.reserve())
        execution["review"]["findings"][0]["title"] = "Other player never receives reward"
        self.assertIsNone(self.reserve())  # Timeouts are still bound to the former findings.
        prior_repairs(self.task, "game.cs", "current")
        self.assertEqual(self.reserve(seconds=3500)["hardSeconds"], 3600)

    def test_both_runs_must_be_completed_hard_timeouts_with_matching_source_and_attribution(self):
        for change in ["idle", "single", "stale", "unowned", "foreign_review", "changed_review", "intervening_review",
                       "foreign_run", "wrong_report", "one_without_write", "different_bound_key", "not_hard_code"]:
            with self.subTest(change=change):
                task = copy.deepcopy(self.task)
                e, runs = task["execution"], task["knowledgeUsage"]["runs"]
                if change == "idle": runs[-1]["error"] = "Review 定向修复连续 8 分钟没有新进展，已自动停止。"
                if change == "single": del runs[-2]
                if change == "stale": e["implementationAttempt"]["afterSnapshot"]["game.cs"] = "changed"
                if change == "unowned": e["implementationAttempt"]["attributedChangedFiles"] = []
                if change == "foreign_review": runs[0]["cwd"] = "/other"
                if change == "changed_review": e["review"]["findings"][0]["detail"] = "A different defect"
                if change == "intervening_review": runs.insert(-1, {**runs[0], "id": "another"})
                if change == "foreign_run": e["writeOwnership"]["runId"] = "different-run"
                if change == "wrong_report": e["lastCodexRun"]["sessionSlot"] = "execution"
                if change == "one_without_write": e["writeOwnershipHistory"][0]["receipts"] = {}
                if change == "different_bound_key": e["implementationAttempt"]["reviewRepairKey"] = "other"
                if change == "not_hard_code": e["implementationAttempt"]["reviewRepairKey"] = window.finding_key(task)
                self.assertIsNone(self.reserve(task))
                self.assertNotIn("reviewRepairWindows", e)
        self.assertIsNone(window.reserve(self.task, "next", {"game.cs": "outside-edits"}, 1800))
        self.assertIsNone(self.reserve(seconds=3600))


class ReviewWindowFlowTests(unittest.TestCase):
    for _key in ("setUp", "tearDown", "seed_waiting_review", "seed_case", "seed_log_baseline", "seed_execution_task",
                 "quick_result", "write", "log_text", "implementation_result", "concrete_review", "old_log",
                 "own_log", "code_path", "scanner_path"):
        locals()[_key] = vars(fixtures.ReviewRecoveryTests)[_key]

    def seed_checkpoint(self):
        identity, payload = self.seed_waiting_review()
        task = server.TASKS[identity]
        server.arm_automatic_recovery(task["execution"], continuous=True)
        finding = {**self.concrete_review()["findings"][0], "file": "README.md", "title": "Check remaining caller"}
        task["execution"]["review"]["findings"].append(finding)
        check = {"check_id": "fixture.source", "scope": "Feature callback", "check": "Callback source",
                 "status": "passed", "command": "python3 fixture-check.py", "evidence": "Original fixture",
                 "result": "Original source inspection"}
        task["execution"]["result"]["verification"].append(check)
        return identity, payload

    def emit_checkpoint(self, identity):
        run_id = "interrupted-finding-writer"
        server.write_run_start(identity, run_id, self.repo)
        self.write(self.code_path, "class Feature { public bool Fixed => true; }\n")
        server.write_run_event(identity, run_id, {"type": "item.completed", "item": {
            "type": "file_change", "id": "actual-file-write", "status": "completed",
            "changes": [{"path": self.code_path}]}}, self.repo)
        server.write_run_event(identity, run_id, {"type": "item.completed", "item": {
            "type": "command_execution", "id": "actual-command", "command": "/bin/zsh -lc 'python3 fixture-check.py'",
            "exit_code": 0, "aggregated_output": "fixture PASS"}}, self.repo)

    def test_timeout_durably_resumes_finding_edits_and_observed_checks(self):
        identity, payload = self.seed_checkpoint()
        original_review = copy.deepcopy(server.TASKS[identity]["execution"]["review"])
        task = server.TASKS[identity]
        error = server.ExecutionServiceError(HARD, code="timeout")

        def interrupted(*_args, **_kwargs):
            self.emit_checkpoint(identity)
            raise error

        with mock.patch.object(server, "run_implementation", side_effect=interrupted), \
                self.assertRaises(server.ExecutionServiceError):
            server.execution_job(identity, "")
        with server.mutate_task(identity) as live:
            self.assertTrue(server.execution_continuation.recover_interrupted_implementation(
                server.DEVICE_CONTROLLER, live, error))
            generation = live["execution"]["automaticRecovery"]["generation"]
        self.assertEqual(task["execution"]["automaticRecovery"]["resumeKind"], "review_repair")
        self.assertEqual(task["execution"]["review"], original_review)
        server.TASKS.clear()
        server.load_tasks()
        with mock.patch.object(server, "run_implementation", return_value=(payload, "resumed")) as writer, \
                mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}) as review:
            server.execution_continuation.resume(server.DEVICE_CONTROLLER, identity, generation)
        resume_prompt = writer.call_args.args[1]
        self.assertIn("<review-repair-checkpoint>", resume_prompt)
        self.assertIn("actual-command", resume_prompt)
        self.assertIn('"scope": "Feature callback"', resume_prompt)
        self.assertIn('"title": "Check remaining caller", "saved_fingerprint": null', resume_prompt)
        self.assertIn(server.worktree_change_snapshot(self.repo)[self.code_path], resume_prompt)
        self.assertEqual(review.call_args.args[1], original_review)
        current = server.get_task_copy(identity)
        self.assertEqual(current["stage"], "verify")
        self.assertFalse(current["verification"]["approved"])

    def test_restart_observes_current_bytes_and_discards_stale_command_receipts(self):
        identity, payload = self.seed_checkpoint()
        task = server.TASKS[identity]
        original_review = copy.deepcopy(task["execution"]["review"])

        def interrupted(*_args, **_kwargs):
            self.emit_checkpoint(identity)
            raise KeyboardInterrupt

        with mock.patch.object(server, "run_implementation", side_effect=interrupted), \
                self.assertRaises(KeyboardInterrupt):
            server.execution_job(identity, "")
        with server.mutate_task(identity) as live:
            self.assertEqual(live["execution"]["implementationAttempt"]["status"], "running")
            live.update(activeJob="execution", jobState="running")
        server.TASKS.clear()
        server.load_tasks()
        restored = server.TASKS[identity]
        self.assertEqual(restored["execution"]["automaticRecovery"]["resumeKind"], "review_repair")
        self.assertIn("actual-command", window.resume_instruction(restored, original_review,
            server.worktree_change_snapshot(self.repo), server.review_repair_basis(restored, self.repo)))
        self.write(self.code_path, "class Feature { public bool Fixed => false; }\n")
        prompt = window.resume_instruction(restored, original_review,
            server.worktree_change_snapshot(self.repo), server.review_repair_basis(restored, self.repo))
        self.assertIn('"current_command_receipts": []', prompt)
        self.assertIn('"saved_files": {}', prompt)
        self.assertEqual(restored["execution"]["review"], original_review)
        self.write(self.code_path, "class Feature { public bool Fixed => true; }\n")
        generation = restored["execution"]["automaticRecovery"]["generation"]
        with mock.patch.object(server, "run_implementation", return_value=(payload, "resumed")) as writer, \
                mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}) as review:
            server.execution_continuation.resume(server.DEVICE_CONTROLLER, identity, generation)
        writer.assert_called_once()
        self.assertIn(self.code_path, review.call_args.kwargs["changed_files"])
        self.assertEqual(review.call_args.args[1], original_review)
        self.assertEqual(server.get_task_copy(identity)["stage"], "verify")

    def test_timeout_resume_leaves_moved_finding_bytes_and_original_review_untouched(self):
        identity, _ = self.seed_checkpoint()
        task = server.TASKS[identity]
        original_review = copy.deepcopy(task["execution"]["review"])
        error = server.ExecutionServiceError(HARD, code="timeout")

        def interrupted(*_args, **_kwargs):
            self.emit_checkpoint(identity)
            raise error

        with mock.patch.object(server, "run_implementation", side_effect=interrupted), \
                self.assertRaises(server.ExecutionServiceError):
            server.execution_job(identity, "")
        with server.mutate_task(identity) as live:
            self.assertTrue(server.execution_continuation.recover_interrupted_implementation(
                server.DEVICE_CONTROLLER, live, error))
            generation = live["execution"]["automaticRecovery"]["generation"]
        foreign = "class Feature { /* external edit after timeout */ }\n"
        self.write(self.code_path, foreign)
        with mock.patch.object(server, "run_implementation") as writer, \
                mock.patch.object(server, "run_review") as review:
            server.execution_continuation.resume(server.DEVICE_CONTROLLER, identity, generation)
        writer.assert_not_called()
        review.assert_not_called()
        self.assertEqual((self.repo / self.code_path).read_text(), foreign)
        execution = server.get_task_copy(identity)["execution"]
        self.assertEqual((execution["phase"], execution["status"]), ("review", "needs_attention"))
        self.assertEqual(execution["review"], original_review)
        state = execution["automaticRecovery"]
        self.assertEqual(state["status"], "waiting_for_change")
        self.assertIn(self.code_path, state["reviewRepairBlockedReason"])

    def ready(self):
        identity, payload = self.seed_waiting_review()
        task = server.TASKS[identity]
        snapshot = server.worktree_change_snapshot(self.repo)
        prior_repairs(task, self.code_path, snapshot[self.code_path])
        server.arm_automatic_recovery(task["execution"], "只处理上轮发现", continuous=True)
        return identity, payload

    def test_standard_entry_keeps_idle_and_invokes_separate_review_with_original_findings(self):
        identity, payload = self.ready()
        with mock.patch.object(server, "run_implementation", return_value=(payload, "writer")) as writer, \
                mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}) as review:
            server.execution_job(identity, "只处理上轮发现")
        self.assertEqual(writer.call_args.kwargs["timeout_seconds"], server.ACCEPTANCE_FIX_TIMEOUT_SECONDS)
        self.assertEqual(writer.call_args.kwargs["hard_timeout_seconds"], 2700)
        self.assertIn("收口窗口", writer.call_args.args[1])
        self.assertEqual(review.call_args.args[1], self.concrete_review())
        self.assertIsNone(review.call_args.kwargs["resume_thread"])
        self.assertFalse(server.TASKS[identity]["verification"]["approved"])

    def test_runner_receives_only_the_selected_hard_limit(self):
        identity, _ = self.ready()
        with mock.patch.object(server, "run_codex_structured", return_value=({}, "session")) as run:
            server.run_implementation(identity, "report current evidence", timeout_seconds=480, hard_timeout_seconds=2700)
        self.assertEqual(run.call_args.kwargs["timeout_seconds"], 480)
        self.assertEqual(run.call_args.kwargs["hard_timeout_seconds"], 2700)
        self.assertTrue(run.call_args.kwargs["progress_timeout"])

    def test_exhaustion_waits_for_changes_and_explicit_start_retains_spent_window(self):
        identity, _ = self.ready()
        task = server.TASKS[identity]
        error = server.ExecutionServiceError(HARD.replace("30", "45"), code="timeout")
        with mock.patch.object(server, "run_implementation", side_effect=error):
            with self.assertRaises(server.ExecutionServiceError):
                server.execution_job(identity, "")
        e = task["execution"]
        self.assertIs(e["implementationAttempt"]["reviewRepairHardTimeout"], True)
        self.assertTrue(server.execution_continuation.recover_interrupted_implementation(server.DEVICE_CONTROLLER, task, error))
        self.assertEqual(e["automaticRecovery"]["status"], "waiting_for_change")
        self.assertEqual(e["review"], self.concrete_review())
        self.assertTrue(server.automatic_review_recovery_eligible(task))
        self.assertEqual(e["automaticRecovery"]["fingerprint"], server.automatic_recovery_fingerprint(task))
        self.write(self.code_path, "class Feature { public bool NewFix => true; }\n")
        self.assertNotEqual(e["automaticRecovery"]["fingerprint"], server.automatic_recovery_fingerprint(task))
        server.arm_automatic_recovery(e, "继续", continuous=True)
        self.assertTrue(server.automatic_recovery_authorized(task))
        self.assertEqual(len(e["reviewRepairWindows"]), 1)
