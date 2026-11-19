"""Review findings repair once, retain evidence, and require independent review.

Run: python3 -m unittest discover -s tests -p 'test_review_recovery.py' -v
The only replaced services are external model replies, process-slot leases and
the wall clock; task persistence, Git ownership, workers and observers are real.
"""
from __future__ import annotations

import copy
import json
import unittest
from unittest import mock

import test_recovery_end_to_end as fixtures


server = fixtures.server


class ReviewRecoveryTests(unittest.TestCase):
    # Borrow fixture operations without inheriting and rerunning its test cases.
    for _name in (
        "setUp", "tearDown", "seed_execution_task", "quick_result", "write",
        "seed_log_baseline", "failed_log_result", "paired_failed_result",
        "assert_failed_unchanged", "seed_case", "implementation_result",
        "classification", "services", "drain", "start", "advance_retry",
        "assert_pending_acceptance", "old_log", "own_log", "code_path", "scanner_path",
    ):
        locals()[_name] = getattr(fixtures.RecoveryEndToEndTests, _name)
    log_text = staticmethod(fixtures.RecoveryEndToEndTests.log_text)

    def start_legacy_cycle(self, task_id, calls):
        # Preserve compatibility coverage for persisted finite-budget tasks.
        # New explicit starts use continuous execution, tested separately.
        arm = server.arm_automatic_recovery
        with mock.patch.object(server, "arm_automatic_recovery",
                               side_effect=lambda execution, feedback="", **_: arm(execution, feedback, continuous=False)):
            return self.start(task_id, calls)

    def concrete_review(self):
        return {"verdict": "needs_fix", "summary": "The required callback still fails",
                "findings": [{"file": self.code_path, "line": 1, "priority": "P2",
                              "title": "Eligible player loses the callback",
                              "detail": "The approved first-install path must invoke the callback once."}]}

    def seed_waiting_review(self, *, mode="standard", status="armed"):
        task_id = self.seed_case(mode=mode)
        payload = self.implementation_result(finding="", outcome="completed")
        task = server.TASKS[task_id]
        task["execution"].update({
            "status": "needs_attention", "phase": "review", "reviewStatus": "complete",
            "review": self.concrete_review(), "result": copy.deepcopy(payload),
            "completionBlockers": [], "reviewInputDigest": server.git_status(self.repo)["digest"],
            "recheckBlockers": False,
        })
        task["verification"]["checks"] = [False] * 31
        server.arm_automatic_recovery(task["execution"], "继续完成当前批准的任务")
        task["execution"]["automaticRecovery"]["status"] = status
        with server.mutate_task(task_id):
            pass
        return task_id, payload

    def observe(self, calls, samples=4):
        for _ in range(samples):
            server.poll_automatic_execution_recovery()
            self.drain(calls)

    def test_standard_review_findings_trigger_one_scoped_repair_then_independent_review(self):
        task_id = self.seed_case()
        payload = self.implementation_result(finding="", outcome="completed")
        original_failed = copy.deepcopy(self.paired_failed_result()["verification"][-2:])
        payload["verification"].extend(original_failed)
        original_review = self.concrete_review()
        attempts = 0

        def implement(*_args, **_kwargs):
            nonlocal attempts
            attempts += 1
            self.write(self.code_path, f"class Feature {{ public bool Ready => {'true' if attempts == 2 else 'false'}; }}\n")
            # The second model omits old failed checks and manual cases. The
            # real merge must retain them, rather than trusting this omission.
            result = copy.deepcopy(payload)
            if attempts == 2:
                result["verification"] = []
                result["manual_cases"] = []
            return result, None

        reviews = iter((original_review, {"verdict": "pass", "findings": []}))
        with self.services(implementation=implement,
                           classification=AssertionError("Concrete Review findings need no blocker classifier"),
                           review=lambda *_a, **_k: next(reviews)) as calls:
            task = self.start(task_id, calls)
            self.observe(calls)

        self.assert_pending_acceptance(task, payload["manual_cases"])
        self.assert_failed_unchanged(task, original_failed)
        self.assertEqual(calls["standard"].call_count, 2)
        self.assertEqual(calls["review"].call_count, 2)
        self.assertIsNone(calls["standard"].call_args_list[0].kwargs.get("timeout_seconds"))
        self.assertEqual(calls["standard"].call_args_list[1].kwargs["timeout_seconds"],
                         server.ACCEPTANCE_FIX_TIMEOUT_SECONDS)
        self.assertEqual(calls["standard"].call_args_list[1].kwargs["timeout_label"], "Review 定向修复")
        calls["fast"].assert_not_called()
        calls["model"].assert_not_called()
        self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], 1)
        self.assertEqual(task["execution"]["automaticRecovery"]["checks"], 0)
        self.assertEqual(task["execution"]["previousReview"], original_review)
        self.assertEqual(task["execution"]["reviewRepairHistory"][0]["review"], original_review)
        self.assertEqual(calls["review"].call_args_list[1].args[1], original_review)
        self.assertIn(original_review["findings"][0]["title"], calls["standard"].call_args_list[1].args[1])
        self.assertEqual(len(calls["threads"]), 1)

    def test_review_repair_timeout_keeps_findings_and_partial_work_without_review_or_approval(self):
        task_id, payload = self.seed_waiting_review()
        original_review = copy.deepcopy(server.TASKS[task_id]["execution"]["review"])
        original_result = copy.deepcopy(server.TASKS[task_id]["execution"]["result"])

        def interrupted_repair(*_args, **kwargs):
            self.assertEqual(kwargs["timeout_seconds"], server.ACCEPTANCE_FIX_TIMEOUT_SECONDS)
            self.write(self.code_path, "class Feature { /* interrupted repair remains on disk */ }\n")
            raise server.ExecutionServiceError("Review 定向修复连续8分钟没有新进展", code="timeout")

        with self.services(implementation=interrupted_repair,
                           classification=AssertionError("A timed-out write is not a read-only recheck"),
                           review=AssertionError("An interrupted repair cannot enter Review")) as calls:
            self.observe(calls)
            task = server.get_task_copy(task_id)

        calls["standard"].assert_called_once()
        calls["review"].assert_not_called()
        self.assertEqual(task["execution"]["review"], original_review)
        self.assertEqual(task["execution"]["result"], original_result)
        self.assertEqual(task["execution"]["implementationAttempt"]["status"], "interrupted")
        self.assertIn("interrupted repair remains", (self.repo / self.code_path).read_text())
        self.assertEqual(task["stage"], "execute")
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])

    def test_legacy_still_failing_review_keeps_findings_and_exhausted_budget_without_looping(self):
        task_id = self.seed_case()
        payload = self.implementation_result(finding="", outcome="completed")
        review = self.concrete_review()
        with self.services(implementation=(payload, None), review=review,
                           classification=AssertionError("No classification of known Review defects")) as calls:
            task = self.start_legacy_cycle(task_id, calls)
            self.observe(calls, samples=6)

        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["phase"], "review")
        self.assertEqual(task["execution"]["review"], review)
        self.assertEqual(task["execution"]["automaticRecovery"]["status"], "waiting_for_change")
        self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], 1)
        self.assertEqual(task["execution"]["result"]["manual_cases"], payload["manual_cases"])
        self.assertFalse(task["verification"]["approved"])
        self.assertEqual(calls["standard"].call_count, 2)
        self.assertEqual(calls["review"].call_count, 2)
        self.assertEqual(len(calls["threads"]), 1)

    def test_service_retry_review_findings_are_repaired_without_replaying_first_implementation(self):
        task_id = self.seed_case()
        payload = self.implementation_result(finding="", outcome="completed")
        original_review = self.concrete_review()
        attempts = 0

        def review(*_args, **_kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise server.ExecutionServiceError("503 during independent Review", code="transient_service")
            return original_review if attempts == 2 else {"verdict": "pass", "findings": []}

        with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                self.services(implementation=(payload, None), review=review,
                              classification=AssertionError("Review retry needs no blocker classifier")) as calls:
            stopped = self.start(task_id, calls)
            generation = stopped["execution"]["automaticRecovery"]["generation"]
            task = self.advance_retry(task_id, clock, calls)
            self.observe(calls)

        self.assert_pending_acceptance(task, payload["manual_cases"])
        automatic = task["execution"]["automaticRecovery"]
        self.assertEqual(automatic["generation"], generation)
        self.assertEqual(automatic["repairs"], 1)
        self.assertEqual(automatic["transportRetries"], 1)
        self.assertTrue(automatic["transportHistory"])
        self.assertEqual(calls["standard"].call_count, 2)
        self.assertEqual(calls["review"].call_count, 3)
        self.assertEqual(len(calls["threads"]), 2)
        self.assertEqual(task["execution"]["reviewRepairHistory"][0]["review"], original_review)

    def test_restart_resumes_old_armed_review_once_without_resetting_generation_or_budget(self):
        task_id, payload = self.seed_waiting_review()
        before = copy.deepcopy(server.TASKS[task_id]["execution"]["automaticRecovery"])
        server.TASKS.clear()
        server.load_tasks()
        with self.services(implementation=(payload, None),
                           classification=AssertionError("Old Review findings are already concrete")) as calls:
            self.observe(calls, samples=6)
            task = server.get_task_copy(task_id)

        self.assert_pending_acceptance(task, payload["manual_cases"])
        self.assertEqual(task["execution"]["automaticRecovery"]["generation"], before["generation"])
        self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], 1)
        self.assertEqual(task["execution"]["automaticRecovery"]["checks"], before["checks"])
        calls["standard"].assert_called_once()
        calls["review"].assert_called_once()
        self.assertEqual(len(calls["threads"]), 1)

    def test_historical_fast_review_still_uses_standard_repair_and_independent_review(self):
        task_id, payload = self.seed_waiting_review(mode="fast", status="retrying")
        with self.services(implementation=(payload, None),
                           classification=AssertionError("Known Review defects need direct scoped repair")) as calls:
            self.observe(calls)
            task = server.get_task_copy(task_id)

        self.assert_pending_acceptance(task, payload["manual_cases"])
        self.assertEqual(task["execution"]["flowMode"], "standard")
        calls["standard"].assert_called_once()
        calls["review"].assert_called_once()
        calls["fast"].assert_not_called()

    def test_user_control_and_missing_completed_findings_never_start_automatic_repair(self):
        task_id, _payload = self.seed_waiting_review()
        original = copy.deepcopy(server.TASKS[task_id])
        for reason in ("paused", "disabled", "archived", "approved", "committed", "no_findings", "incomplete_review", "unapproved_plan"):
            with self.subTest(reason=reason):
                server.TASKS[task_id] = copy.deepcopy(original)
                task = server.TASKS[task_id]
                if reason == "paused": task["execution"]["automaticRecovery"]["status"] = "paused"
                elif reason == "disabled": task["execution"]["automaticRecovery"]["enabled"] = False
                elif reason == "archived": task["archivedAt"] = server.now_iso()
                elif reason == "approved": task["verification"]["approved"] = True
                elif reason == "committed": task["git"]["committed"] = True
                elif reason == "no_findings": task["execution"]["review"]["findings"] = []
                elif reason == "incomplete_review": task["execution"]["reviewStatus"] = "running"
                elif reason == "unapproved_plan": task["plan"]["approved"] = False
                before = copy.deepcopy(task["execution"]["review"])
                with self.services(implementation=AssertionError("Must not implement"),
                                   classification=AssertionError("Must not classify"),
                                   review=AssertionError("Must not Review")) as calls:
                    server.run_automatic_execution_recovery(task_id)
                    self.observe(calls)
                self.assertEqual(server.TASKS[task_id]["execution"]["review"], before)
                self.assertEqual(server.TASKS[task_id]["execution"]["automaticRecovery"]["repairs"], 0)
                self.assertEqual(calls["threads"], [])

    def test_findings_outside_owned_delivery_or_without_location_stay_visible_without_edits(self):
        task_id, _payload = self.seed_waiting_review()
        original = copy.deepcopy(server.TASKS[task_id])
        for reason in ("missing_line", "unowned_file", "outside_worktree"):
            with self.subTest(reason=reason):
                server.TASKS[task_id] = copy.deepcopy(original)
                finding = server.TASKS[task_id]["execution"]["review"]["findings"][0]
                if reason == "missing_line": finding.pop("line")
                elif reason == "unowned_file": finding["file"] = self.scanner_path
                else: finding["file"] = str(self.root / "unrelated.cs")
                before = server.worktree_change_snapshot(self.repo)
                with self.services(implementation=AssertionError("Do not widen repair scope"),
                                   classification=AssertionError("No classification")) as calls:
                    self.observe(calls, samples=6)
                    task = server.get_task_copy(task_id)
                self.assertEqual(task["stage"], "execute")
                self.assertEqual(task["execution"]["review"]["findings"], [finding])
                self.assertEqual(task["execution"]["automaticRecovery"]["status"], "waiting_for_change")
                self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], 0)
                self.assertTrue(task["execution"]["automaticRecovery"]["reason"])
                self.assertFalse(task["verification"]["approved"])
                self.assertEqual(server.worktree_change_snapshot(self.repo), before)
                calls["review"].assert_not_called()
                self.assertEqual(len(calls["threads"]), 1)

    def test_review_repair_shares_implementation_budget_instead_of_starting_another_cycle(self):
        task_id, _payload = self.seed_waiting_review()
        server.TASKS[task_id]["execution"]["automaticRecovery"]["repairs"] = 1
        with self.services(implementation=AssertionError("The single shared repair was already spent"),
                           classification=AssertionError("Do not restart spent budget")) as calls:
            self.observe(calls, samples=6)
            task = server.get_task_copy(task_id)
        self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], 1)
        self.assertEqual(task["execution"]["review"], self.concrete_review())
        self.assertEqual(task["execution"]["automaticRecovery"]["status"], "waiting_for_change")
        self.assertFalse(task["verification"]["approved"])
        calls["review"].assert_not_called()
        self.assertLessEqual(len(calls["threads"]), 1)

    def test_legacy_waiting_review_resumes_once_after_new_user_evidence_is_stable(self):
        task_id = self.seed_case()
        payload = self.implementation_result(finding="", outcome="completed")
        review = self.concrete_review()
        with self.services(implementation=(payload, None), review=review,
                           classification=AssertionError("Known Review findings need no new classifier")) as calls:
            stopped = self.start_legacy_cycle(task_id, calls)
            automatic = copy.deepcopy(stopped["execution"]["automaticRecovery"])
            self.assertEqual(automatic["status"], "waiting_for_change")
            with server.mutate_task(task_id) as task:
                server.blocker_recovery.record_user_input(
                    task, source="user_feedback", note="补充复现：首次安装的 Parent B 用户，符合已批准的回调规则。")
            calls["review"].return_value = {"verdict": "pass", "findings": []}
            server.poll_automatic_execution_recovery()
            self.assertEqual(len(calls["threads"]), 1, "One observation must not queue a new repair")
            server.poll_automatic_execution_recovery()
            self.drain(calls)
            self.observe(calls, samples=6)
            task = server.get_task_copy(task_id)

        self.assert_pending_acceptance(task, payload["manual_cases"])
        self.assertNotEqual(task["execution"]["automaticRecovery"]["generation"], automatic["generation"])
        self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], 1)
        self.assertEqual(len(task["execution"]["reviewRepairHistory"]), 2)
        self.assertEqual(calls["standard"].call_count, 3)
        self.assertEqual(calls["review"].call_count, 3)
        self.assertEqual(len(calls["threads"]), 2)

    def check_concurrent_change(self, change, *, phase):
        task_id, payload = self.seed_waiting_review()
        original_review = self.concrete_review()
        new_failure = {"check_id": "runtime.current", "scope": "current callback",
                       "check": "Current callback", "status": "failed", "command": "",
                       "evidence": "The user reproduced the callback failure on the current build",
                       "result": "Still fails after the previous fix"}
        note = "刚复测当前版本仍卡在首胜回调，这是新确认的真实失败。"

        def intervene():
            if change == "cancel":
                server.cancel_task(task_id)
            elif change == "source":
                self.write(self.code_path, "class Feature { public bool OtherEdit => false; }\n")
            else:
                with server.mutate_task(task_id) as task:
                    server.blocker_recovery.record_user_input(task, source="user_feedback", note=note)
                    if change == "failed_check":
                        task["execution"]["result"]["verification"].append(copy.deepcopy(new_failure))

        def implement(*_args, **_kwargs):
            if phase == "implementation":
                intervene()
            return copy.deepcopy(payload), None

        def review(*_args, **_kwargs):
            if phase == "review":
                intervene()
            return {"verdict": "pass", "findings": []}

        with self.services(implementation=implement, review=review,
                           classification=AssertionError("No old classification may erase new input")) as calls:
            self.observe(calls, samples=5)
            task = server.get_task_copy(task_id)

        self.assertEqual(task["stage"], "execute")
        self.assertNotEqual(task["execution"]["status"], "complete")
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        self.assertEqual(task["execution"]["result"]["manual_cases"][:31], payload["manual_cases"])
        self.assertEqual(task["execution"]["reviewRepairHistory"][0]["review"], original_review)
        self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], 1)
        calls["standard"].assert_called_once()
        self.assertEqual(calls["review"].call_count, int(phase == "review"))
        self.assertEqual(len(calls["threads"]), 1)
        if change == "failed_check":
            self.assertIn(new_failure, task["execution"]["result"]["verification"])
        if change in {"failed_check", "user_note"}:
            self.assertIn(note, json.dumps(server.blocker_recovery.latest_user_inputs(task), ensure_ascii=False))
        if change == "cancel":
            self.assertFalse(task["execution"]["automaticRecovery"]["enabled"])
            self.assertEqual(task["execution"]["automaticRecovery"]["status"], "paused")

    def test_new_real_failed_check_cannot_be_overwritten_during_automatic_repair(self):
        self.check_concurrent_change("failed_check", phase="implementation")

    def test_plain_user_failure_note_cannot_be_overwritten_by_a_passing_review(self):
        self.check_concurrent_change("user_note", phase="review")

    def test_user_cancel_during_repair_prevents_approval_and_further_review(self):
        self.check_concurrent_change("cancel", phase="implementation")

    def test_code_change_during_independent_review_invalidates_its_old_pass(self):
        self.check_concurrent_change("source", phase="review")

    def test_user_can_cancel_idle_retrying_review_before_observer_dispatch(self):
        task_id, payload = self.seed_waiting_review(status="retrying")
        paused = server.cancel_task(task_id)
        self.assertFalse(paused["execution"]["automaticRecovery"]["enabled"])
        self.assertEqual(paused["execution"]["automaticRecovery"]["status"], "paused")
        with self.services(implementation=AssertionError("User pause must prevent queued repair"),
                           classification=AssertionError("User pause must prevent reclassification"),
                           review=AssertionError("User pause must prevent Review")) as calls:
            self.observe(calls)
            task = server.get_task_copy(task_id)
        self.assertEqual(calls["threads"], [])
        self.assertEqual(task["execution"]["review"], self.concrete_review())
        self.assertEqual(task["execution"]["result"]["manual_cases"], payload["manual_cases"])
        self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], 0)
        self.assertFalse(task["verification"]["approved"])

    def test_legacy_service_retry_after_review_repair_retains_original_findings_and_spent_budget(self):
        task_id = self.seed_case()
        payload = self.implementation_result(finding="", outcome="completed")
        original_review = self.concrete_review()
        attempts = 0

        def review(*_args, **_kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 2:
                raise server.ExecutionServiceError("503 after scoped Review repair", code="transient_service")
            return copy.deepcopy(original_review)

        with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                self.services(implementation=(payload, None), review=review,
                              classification=AssertionError("Review service retry must retain its findings")) as calls:
            stopped = self.start_legacy_cycle(task_id, calls)
            generation = stopped["execution"]["automaticRecovery"]["generation"]
            self.assertEqual(stopped["execution"]["automaticRecovery"]["status"], "retry_scheduled")
            self.assertEqual(stopped["execution"]["automaticRecovery"]["repairs"], 1)
            self.assertIsNone(stopped["execution"]["review"])
            self.assertEqual(stopped["execution"]["previousReview"], original_review)
            task = self.advance_retry(task_id, clock, calls)
            self.observe(calls, samples=6)

        self.assertEqual(calls["review"].call_count, 3)
        self.assertEqual(calls["review"].call_args_list[2].args[1], original_review)
        self.assertEqual(calls["standard"].call_count, 2)
        calls["fast"].assert_not_called()
        calls["model"].assert_not_called()
        self.assertEqual(len(calls["threads"]), 2)
        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["phase"], "review")
        self.assertEqual(task["execution"]["review"], original_review)
        self.assertEqual(task["execution"]["result"]["manual_cases"][:31], payload["manual_cases"])
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        automatic = task["execution"]["automaticRecovery"]
        self.assertEqual(automatic["generation"], generation)
        self.assertEqual(automatic["status"], "waiting_for_change")
        self.assertEqual(automatic["repairs"], 1)
        self.assertEqual(automatic["transportRetries"], 1)
        self.assertEqual(len(task["execution"]["reviewRepairHistory"]), 1)
        self.assertEqual(task["execution"]["reviewRepairHistory"][0]["review"], original_review)


if __name__ == "__main__":
    unittest.main()
