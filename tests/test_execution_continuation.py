"""Explicit start continues local work through Review; acceptance stays human.

Temporary Git repositories and real controller jobs/gates are used. Only model
responses, the wall clock and the global process-slot lease are substituted.
"""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_recovery_end_to_end as fixtures
import test_review_recovery as review_fixtures


server = fixtures.server


class ExecutionContinuationTests(unittest.TestCase):
    for _name in (
        "setUp", "tearDown", "seed_execution_task", "quick_result", "write",
        "seed_log_baseline", "failed_log_result", "paired_failed_result",
        "assert_failed_unchanged", "seed_case", "implementation_result",
        "classification", "services", "drain", "start", "advance_retry",
        "old_log", "own_log", "code_path", "scanner_path",
    ):
        locals()[_name] = getattr(fixtures.RecoveryEndToEndTests, _name)
    log_text = staticmethod(fixtures.RecoveryEndToEndTests.log_text)
    concrete_review = review_fixtures.ReviewRecoveryTests.concrete_review

    def assert_unapproved(self, task):
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        self.assertFalse(any(task["verification"].get("checks") or []))

    def drain(self, service):
        # Six real Git/gate rounds can exceed the old single-repair 15 s fixture
        # deadline. This remains bounded and never substitutes worker behavior.
        for thread in list(service["threads"]):
            thread.join(timeout=45)
            self.assertFalse(thread.is_alive(), "The real continuation batch did not finish within 45 seconds")

    def test_quick_intake_queues_read_only_discussion_before_approving_a_plan(self):
        with mock.patch.object(server, "WORKTREES_ROOT", self.root / "worktrees"), \
                mock.patch.object(server, "launch_job") as launch:
            task = server.create_task({"title": "Callback timing", "workflowMode": "quick",
                "sourceType": "paste", "sourceText": "Move the callback after the existing completion event.",
                "baseBranch": "main"})
        self.assertEqual(task["intake"]["mode"], "quick_change")
        self.assertEqual(task["stage"], "discuss")
        self.assertEqual(task["discussion"]["status"], "queued")
        self.assertEqual(task["plan"]["status"], "idle")
        self.assertFalse(task["plan"]["approved"])
        self.assertEqual(task["worktree"]["status"], "idle")
        launch.assert_called_once()
        self.assertEqual(launch.call_args.args[:2], (task["id"], "discussion"))

    def test_only_explicit_start_enables_continuation_without_another_approval(self):
        task_id = self.seed_case()
        original = server.get_task_copy(task_id)
        self.assertNotIn("policy", original["execution"].get("automaticRecovery") or {})
        server.poll_automatic_execution_recovery()
        self.assertEqual(server.get_task_copy(task_id)["execution"], original["execution"])
        server.prepare_execution_request(task_id, False, flow_mode="fast")
        task = server.get_task_copy(task_id)
        self.assertEqual(task["execution"]["automaticRecovery"]["policy"], "until_review_v1")
        self.assertTrue(task["execution"]["automaticRecovery"]["enabled"])
        self.assertEqual(task["plan"], original["plan"])
        self.assertEqual(task["discussion"], original["discussion"])
        self.assertEqual(task["stage"], "execute")
        self.assert_unapproved(task)

    def check_fast_delivery(self, device):
        task_id = self.seed_case(mode="fast")
        task = server.TASKS[task_id]
        if device:
            task.update(acceptanceMode="device_after_commit", acceptancePlatforms=["ios"])
        payload = self.implementation_result(finding="", outcome="completed")
        payload["verification"].append({"check_id": "runtime", "scope": "candidate device",
            "check": "Actual device behavior", "status": "skipped", "command": "",
            "evidence": "Device not run", "result": "User will verify the built candidate"})
        phases = []
        def implement(*_args, **_kwargs):
            phases.append("implementation")
            return copy.deepcopy(payload), "fast-fixture"
        def review(*_args, **_kwargs):
            phases.append("independent_review")
            current = server.get_task_copy(task_id)
            self.assertEqual(current["stage"], "execute")
            self.assertNotEqual(current["execution"]["status"], "complete")
            return {"verdict": "pass", "findings": []}
        with self.services(implementation=implement,
                classification=AssertionError("No unresolved implementation issue"), review=review) as calls:
            task = self.start(task_id, calls, mode="fast")
        self.assertEqual(phases, ["implementation", "independent_review"])
        self.assertEqual(task["stage"], "commit" if device else "verify")
        self.assertEqual(task["execution"]["review"]["verdict"], "pass")
        self.assertEqual(task["execution"]["status"], "complete")
        self.assertEqual(task["execution"]["result"]["manual_cases"][:31], payload["manual_cases"])
        row = next(row for row in task["execution"]["checkResults"]["items"] if row["check_id"] == "runtime")
        self.assertEqual((row["status"], row["route"]), ("skipped", "verification"))
        self.assert_unapproved(task)
        calls["fast"].assert_called_once()
        calls["standard"].assert_not_called()

    def test_fast_implementation_runs_independent_review_before_manual_acceptance(self):
        self.check_fast_delivery(False)

    def test_fast_implementation_runs_independent_review_before_device_commit(self):
        self.check_fast_delivery(True)

    def test_repeated_review_repairs_stop_after_two_without_verified_progress(self):
        task_id = self.seed_case()
        attempts = []
        payload = self.implementation_result(finding="", outcome="completed")
        original_review = self.concrete_review()
        def implement(*_args, **_kwargs):
            attempts.append(len(attempts) + 1)
            self.write(self.code_path, f"class Feature {{ public int Revision => {len(attempts)}; }}\n")
            return copy.deepcopy(payload), None
        def review(*_args, **_kwargs):
            return copy.deepcopy(original_review)
        with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                self.services(implementation=implement, classification=AssertionError("Concrete finding needs repair"), review=review) as calls:
            task = self.start(task_id, calls)
            automatic = task["execution"]["automaticRecovery"]
            self.assertEqual(automatic["status"], "waiting_for_change")
            self.assertEqual(automatic["stopReason"], "no_progress")
            self.assertEqual(automatic["repairs"], 2)
            generation, repairs = automatic["generation"], automatic["repairs"]
            inputs = copy.deepcopy(task.get("userInputHistory"))
            count = len(attempts)
            for _ in range(3):
                server.poll_automatic_execution_recovery()
                self.drain(calls)
            self.assertEqual(len(attempts), count, "Unchanged evidence must not restart a stopped task")
            self.assert_unapproved(task)
            clock.return_value += 600
            server.poll_automatic_execution_recovery()
            self.drain(calls)
            task = server.get_task_copy(task_id)
        self.assertEqual(len(attempts), 3, "Initial implementation plus two unsuccessful repairs")
        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["review"], original_review)
        self.assertEqual(task["execution"]["automaticRecovery"]["generation"], generation)
        self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], repairs)
        self.assertEqual(task.get("userInputHistory"), inputs)
        self.assertTrue(all(item["review"] == original_review for item in task["execution"]["reviewRepairHistory"]))
        self.assertEqual(len(calls["threads"]), 1)
        self.assert_unapproved(task)

    def test_alternating_reports_without_current_check_evidence_do_not_earn_more_repairs(self):
        task_id = self.seed_case()
        attempts = []
        def implement(*_args, **_kwargs):
            attempt = len(attempts) + 1
            attempts.append(attempt)
            failed = attempt == 2
            self.write(self.code_path, f"class Feature {{ public int Revision => {attempt}; public bool Wired => {str(not failed).lower()}; }}\n")
            result = self.implementation_result(finding="", outcome="partial" if failed else "completed")
            result["verification"].append({"check_id": "wiring", "scope": "Feature.Wired",
                "check": "Required wiring", "command": "inspect Feature.Wired",
                "status": "failed" if failed else "passed", "result": "missing" if failed else "connected",
                "evidence": f"Inspected fixture revision {attempt}: Wired={not failed}"})
            result["issues"] = [{**copy.deepcopy(issue), "status": "actionable" if failed else "resolved",
                "evidence": [f"Inspected fixture revision {attempt}"], "next_action": "Repair wiring" if failed else "Review remaining behavior"}
                for issue in server.get_task_copy(task_id)["execution"].get("recovery", {}).get("issues", [])]
            return result, None
        def review(*_args, **_kwargs):
            return {"verdict": "pass", "findings": []} if len(attempts) >= 4 else self.concrete_review()
        with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                self.services(implementation=implement,
                    classification=lambda *_a, **_k: self.classification(task_id, status="actionable", next_action="Repair the locally reproducible wiring"),
                    review=review) as calls:
            task = self.start(task_id, calls)
            automatic = task["execution"]["automaticRecovery"]
            self.assertEqual(automatic["status"], "waiting_for_change")
            self.assertEqual(automatic["stopReason"], "no_progress")
            for _ in range(3):
                server.poll_automatic_execution_recovery()
                self.drain(calls)
                task = server.get_task_copy(task_id)
        self.assertEqual(len(attempts), 3)
        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["review"]["verdict"], "needs_fix")
        history = task["execution"]["result"].get("verification_history") or []
        self.assertTrue(any(item.get("item", {}).get("check_id") == "wiring"
                            and item["item"].get("status") == "failed" for item in history))
        self.assert_unapproved(task)

    def test_service_outage_stops_after_three_retries_preserving_implementation(self):
        task_id = self.seed_case()
        payload = self.implementation_result(finding="", outcome="completed")
        attempts = []
        def review(*_args, **_kwargs):
            attempts.append(len(attempts) + 1)
            if len(attempts) <= 5:
                raise server.ExecutionServiceError("Temporary Review service unavailable", code="transient_service")
            return {"verdict": "pass", "findings": []}
        with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                self.services(implementation=(payload, None), classification=AssertionError("No business reclassification"), review=review) as calls:
            task = self.start(task_id, calls)
            generation = task["execution"]["automaticRecovery"]["generation"]
            for _ in range(3):
                task = self.advance_retry(task_id, clock, calls)
            self.assertEqual(len(attempts), 4)
            self.assertEqual(task["execution"]["automaticRecovery"]["status"], "retry_exhausted")
            clock.return_value += 3600
            for _ in range(3):
                server.poll_automatic_execution_recovery()
                self.drain(calls)
            self.assertEqual(len(attempts), 4)
        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["automaticRecovery"]["generation"], generation)
        self.assertEqual(task["execution"]["automaticRecovery"]["transportRetries"], 3)
        self.assertEqual(task["execution"]["result"]["outcome"], "completed")
        calls["standard"].assert_called_once()
        self.assert_unapproved(task)

    def test_empty_needs_fix_reports_stop_after_two_unsuccessful_completions(self):
        task_id = self.seed_case()
        payload = self.implementation_result(finding="", outcome="completed")
        attempts = []
        incomplete = {"verdict": "needs_fix", "summary": "Reviewer did not locate the reported issue", "findings": []}
        def review(*_args, **_kwargs):
            attempts.append(len(attempts) + 1)
            return copy.deepcopy(incomplete)
        with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                self.services(implementation=(payload, None), classification=AssertionError("Report completion is read-only Review"), review=review) as calls:
            task = self.start(task_id, calls)
            automatic = task["execution"]["automaticRecovery"]
            self.assertEqual(automatic["status"], "waiting_for_change")
            self.assertEqual(automatic["stopReason"], "no_progress")
            self.assertEqual(automatic["noProgressReadOnly"], 2)
            self.assertEqual(automatic["repairs"], 0, "Missing findings do not authorize speculative business edits")
            self.assertEqual(task["stage"], "execute")
            self.assertEqual(task["execution"]["review"], incomplete)
            self.assert_unapproved(task)
            clock.return_value += 600
            server.poll_automatic_execution_recovery()
            self.drain(calls)
            task = server.get_task_copy(task_id)
        self.assertEqual(len(attempts), 3, "Initial report plus two unsuccessful report completion attempts")
        calls["standard"].assert_called_once()
        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["review"], incomplete)
        reports = task["execution"].get("reviewRepairHistory", []) + task["execution"].get("ruleReviewHistory", [])
        self.assertTrue(reports)
        self.assertTrue(all(row["review"] == incomplete for row in reports))
        self.assert_unapproved(task)

    def test_verified_review_closures_continue_across_batches_without_new_click(self):
        task_id = self.seed_case()
        attempts = []
        payload = self.implementation_result(finding="", outcome="completed")
        original_review = self.concrete_review()
        def implement(*_args, **_kwargs):
            attempts.append(len(attempts) + 1)
            self.write(self.code_path, f"class Feature {{ public int Revision => {len(attempts)}; }}\n")
            return copy.deepcopy(payload), None
        def review(*_args, **_kwargs):
            if len(attempts) >= 8:
                return {"verdict": "pass", "findings": []}
            result = copy.deepcopy(original_review)
            result["findings"] = [{**result["findings"][0], "title": f"Required callback {index} is missing"}
                                  for index in range(len(attempts), 8)]
            return result
        with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                self.services(implementation=implement, classification=AssertionError("Concrete Review findings"), review=review) as calls:
            task = self.start(task_id, calls)
            automatic = task["execution"]["automaticRecovery"]
            self.assertEqual(automatic["status"], "continuation_scheduled")
            generation = automatic["generation"]
            clock.return_value = automatic["nextRetryAt"] + 0.01
            server.poll_automatic_execution_recovery()
            self.drain(calls)
            task = server.get_task_copy(task_id)
        self.assertEqual(len(attempts), 8)
        self.assertEqual(task["stage"], "verify")
        self.assertEqual(task["execution"]["review"]["verdict"], "pass")
        self.assertEqual(task["execution"]["automaticRecovery"]["generation"], generation)
        self.assertEqual(task["execution"]["automaticRecovery"]["noProgressRepairs"], 0)
        self.assert_unapproved(task)

    def test_missing_review_coordinates_are_completed_read_only_with_late_result_guards(self):
        for variant in ("file", "line", "pause", "generation"):
            with self.subTest(variant=variant):
                server.CANCEL_REQUESTED.clear()
                task_id = self.seed_case()
                payload = self.implementation_result(finding="", outcome="completed")
                broken = self.concrete_review()
                del broken["findings"][0][variant if variant in {"file", "line"} else "line"]
                phases, review_count, new_generation = [], [], []
                def implement(*_args, **_kwargs):
                    phases.append("implementation")
                    if phases.count("implementation") > 1:
                        self.assertEqual(phases[-3:], ["review", "review", "implementation"])
                        self.write(self.code_path, "class Feature { public bool CallbackFixed => true; }\n")
                    return copy.deepcopy(payload), None
                def review(*_args, **_kwargs):
                    phases.append("review")
                    review_count.append(len(review_count) + 1)
                    if len(review_count) == 1:
                        return copy.deepcopy(broken)
                    if len(review_count) == 2:
                        self.assertEqual(phases, ["implementation", "review", "review"])
                        if variant == "pause":
                            server.cancel_task(task_id)
                            return {"verdict": "pass", "findings": []}
                        if variant == "generation":
                            with server.mutate_task(task_id) as live:
                                server.arm_automatic_recovery(live["execution"], "New request during report completion", continuous=True)
                                new_generation.append(live["execution"]["automaticRecovery"]["generation"])
                            return {"verdict": "pass", "findings": []}
                        return self.concrete_review()
                    return {"verdict": "pass", "findings": []}
                with self.services(implementation=implement, classification=AssertionError("No business reclassification"), review=review) as calls:
                    task = self.start(task_id, calls)
                self.assert_unapproved(task)
                self.assertEqual(task["execution"]["reviewRepairHistory"][0]["review"], broken)
                if variant in {"file", "line"}:
                    self.assertEqual(phases, ["implementation", "review", "review", "implementation", "review"])
                    self.assertEqual(task["stage"], "verify")
                else:
                    self.assertEqual(phases, ["implementation", "review", "review"])
                    self.assertEqual(task["stage"], "execute")
                    self.assertNotEqual((task["execution"].get("review") or {}).get("verdict"), "pass")
                    state = task["execution"]["automaticRecovery"]
                    self.assertEqual(state["status"], "paused" if variant == "pause" else "armed")
                    if new_generation:
                        self.assertEqual(state["generation"], new_generation[0])

    def test_reconnected_review_findings_continue_to_targeted_repair_and_pass(self):
        task_id = self.seed_case()
        payload = self.implementation_result(finding="", outcome="completed")
        phases, review_count = [], []
        finding = self.concrete_review()
        def implement(*_args, **_kwargs):
            phases.append("implementation")
            if phases.count("implementation") > 1:
                self.assertEqual(phases[-3:], ["review", "review", "implementation"])
                self.write(self.code_path, "class Feature { public bool CallbackFixed => true; }\n")
            return copy.deepcopy(payload), None
        def review(*_args, **_kwargs):
            phases.append("review")
            review_count.append(len(review_count) + 1)
            if len(review_count) == 1:
                raise server.ExecutionServiceError("Temporary read-only Review outage", code="transient_service")
            if len(review_count) == 2:
                return copy.deepcopy(finding)
            return {"verdict": "pass", "findings": []}
        with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                self.services(implementation=implement, classification=AssertionError("Concrete findings need targeted repair"), review=review) as calls:
            task = self.start(task_id, calls)
            self.assertEqual(task["execution"]["automaticRecovery"]["status"], "retry_scheduled")
            self.assertEqual(phases, ["implementation", "review"])
            task = self.advance_retry(task_id, clock, calls)
        self.assertEqual(phases, ["implementation", "review", "review", "implementation", "review"])
        self.assertEqual(task["stage"], "verify")
        self.assertEqual(task["execution"]["status"], "complete")
        self.assertEqual(task["execution"]["reviewRepairHistory"][0]["review"], finding)
        self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], 1)
        self.assert_unapproved(task)

    def check_late_review(self, intervention):
        task_id = self.seed_case()
        payload = self.implementation_result(finding="", outcome="completed")
        expected_generation = []
        def review(*_args, **_kwargs):
            if intervention == "pause":
                server.cancel_task(task_id)
            else:
                with server.mutate_task(task_id) as live:
                    if intervention == "archive":
                        live["archivedAt"] = server.now_iso()
                    else:
                        server.arm_automatic_recovery(live["execution"], "New explicit execution request", continuous=True)
                        expected_generation.append(live["execution"]["automaticRecovery"]["generation"])
            return {"verdict": "pass", "findings": []}
        with self.services(implementation=(payload, None), classification=AssertionError("No old work may restart"), review=review) as calls:
            task = self.start(task_id, calls)
            for _ in range(2):
                server.poll_automatic_execution_recovery()
                self.drain(calls)
            task = server.get_task_copy(task_id)
        self.assertEqual(task["stage"], "execute")
        self.assertNotEqual(task["execution"]["status"], "complete")
        self.assertNotEqual((task["execution"].get("review") or {}).get("verdict"), "pass")
        self.assert_unapproved(task)
        calls["review"].assert_called_once()
        if intervention == "pause":
            self.assertEqual(task["execution"]["automaticRecovery"]["status"], "paused")
            self.assertFalse(task["execution"]["automaticRecovery"]["enabled"])
        elif intervention == "archive":
            self.assertTrue(task["archivedAt"])
        else:
            self.assertEqual(task["execution"]["automaticRecovery"]["generation"], expected_generation[0])
            self.assertEqual(task["execution"]["automaticRecovery"]["status"], "armed")

    def test_user_pause_rejects_late_passing_review(self):
        self.check_late_review("pause")

    def test_archive_rejects_late_passing_review(self):
        self.check_late_review("archive")

    def test_new_generation_rejects_late_passing_review_without_pausing_new_request(self):
        self.check_late_review("generation")


if __name__ == "__main__":
    unittest.main()
