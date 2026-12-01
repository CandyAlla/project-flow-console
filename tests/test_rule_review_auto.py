"""Current-rule Review retries are automatic, read-only and independently bounded.

Only external model transport and the process lease are substituted. Each case
uses the real discussion/approval/execution workers and an isolated Git tree.
Run: python3 -m unittest discover -s tests -p 'test_rule_review_auto.py' -v
"""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_task_rules_flow as fixtures


server = fixtures.server


class RuleReviewAutomaticRecoveryTests(unittest.TestCase):
    # Reuse fixture operations only: inheriting its TestCase would collect all
    # unrelated tests a second time under this class.
    for _name in (
        "setUp", "tearDown", "write", "quick_result", "seed_log_baseline",
        "failed_log_result", "paired_failed_result", "assert_failed_unchanged",
        "implementation_result", "classification", "assert_pending_acceptance",
        "old_log", "own_log", "code_path", "scanner_path", "seed_execution_task",
        "discussion_result", "seed_discussion", "post", "assert_post_ok",
        "models", "drain", "discuss", "approve_direct", "ready_contract",
        "result", "recorded_result", "review_result", "run_execution",
        "assert_prompt_contract",
    ):
        locals()[_name] = getattr(fixtures.TaskRulesFlowTests, _name)
    log_text = staticmethod(fixtures.TaskRulesFlowTests.log_text)
    proposal = staticmethod(fixtures.TaskRulesFlowTests.proposal)

    def stale_review(self, task_id, *, missing=False):
        review = self.review_result(task_id)
        if missing:
            review.pop("rule_contract_digest")
        else:
            review["rule_contract_digest"] = "obsolete-approved-rules"
        return review

    def observe(self, state, samples=5):
        for _ in range(samples):
            server.poll_automatic_execution_recovery()
            self.drain(state)

    def assert_unapproved(self, task):
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])

    def test_missing_or_wrong_digest_retries_read_only_and_preserves_original_report(self):
        for missing in (True, False):
            with self.subTest(missing=missing):
                task_id = self.ready_contract()
                payload = self.result(task_id)
                stale = self.stale_review(task_id, missing=missing)
                replies = iter((stale, self.review_result(task_id)))
                original_results = []

                def review(identity, _prompt):
                    original_results.append(copy.deepcopy(server.get_task_copy(identity)["execution"]["result"]))
                    return next(replies)

                before = server.git_status(self.repo)
                with self.models({"execution": payload, "review": review}) as state:
                    task = self.run_execution(task_id, state)
                    self.observe(state)
                    review_commands = [call.args[2] for call in server.run_codex_structured.call_args_list
                                       if call.args[5] == "review"]
                self.assertEqual([call["phase"] for call in state["calls"]], ["execution", "review", "review"])
                self.assertEqual(len(review_commands), 2)
                for command in review_commands:
                    self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
                self.assert_pending_acceptance(task, payload["manual_cases"])
                self.assertEqual(task["execution"]["review"], self.review_result(task_id))
                self.assertEqual(task["execution"]["previousReview"], stale)
                self.assertEqual(task["execution"]["ruleReviewHistory"][0]["review"], stale)
                self.assertEqual(task["execution"]["result"], original_results[0])
                self.assertEqual(original_results[0], original_results[1])
                self.assertFalse(task["execution"]["reviewBindingErrors"])
                automatic = task["execution"]["automaticRecovery"]
                self.assertEqual(automatic["ruleReviewRetries"], 1)
                self.assertEqual(automatic["checks"], 0)
                self.assertEqual(automatic["repairs"], 0)
                self.assertEqual(server.git_status(self.repo)["digest"], before["digest"])
                self.assertEqual(server.git_status(self.repo)["head"], before["head"])
                self.assert_prompt_contract(state, "review", task)

    def test_second_wrong_digest_waits_without_polling_or_forging_acceptance(self):
        task_id = self.ready_contract()
        stale = self.stale_review(task_id)
        with self.models({"execution": self.result(task_id), "review": stale}) as state:
            task = self.run_execution(task_id, state)
            self.observe(state, samples=8)
        task = server.get_task_copy(task_id)
        self.assertEqual([call["phase"] for call in state["calls"]], ["execution", "review", "review"])
        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["status"], "needs_attention")
        self.assertEqual(task["execution"]["phase"], "review")
        self.assertEqual(task["execution"]["review"], stale)
        self.assertTrue(task["execution"]["reviewBindingErrors"])
        automatic = task["execution"]["automaticRecovery"]
        self.assertEqual(automatic["status"], "waiting_for_change")
        self.assertEqual(automatic["ruleReviewRetries"], 1)
        self.assertEqual(automatic["repairs"], 0)
        self.assertEqual(automatic["fingerprint"], server.automatic_recovery_fingerprint(task))
        self.assert_unapproved(task)
        count = len(task["execution"]["result"]["manual_cases"])
        with self.assertRaises(server.WorkflowError):
            server.approve_manual_verification(task_id, [True] * count, "旧规则 Review 不能充当当前批准")

    def test_stale_needs_fix_findings_are_re_reviewed_before_any_repair(self):
        task_id = self.ready_contract()
        stale = {**self.stale_review(task_id), "verdict": "needs_fix", "findings": [{
            "file": self.code_path, "line": 1, "priority": "P2", "title": "Stale inventory proposal",
            "detail": "This finding references the obsolete rule and must not authorize a code edit."}]}
        replies = 0

        def review(identity, _prompt):
            nonlocal replies
            replies += 1
            # Build the successful response after run_review has frozen its
            # retained finding request, not before that request exists.
            return stale if replies == 1 else self.review_result(identity)

        before = server.git_status(self.repo)
        with self.models({"execution": self.result(task_id), "review": review}) as state:
            task = self.run_execution(task_id, state)
            self.observe(state)
        self.assertEqual([call["phase"] for call in state["calls"]], ["execution", "review", "review"])
        self.assert_pending_acceptance(task, self.result(task_id)["manual_cases"])
        self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], 0)
        self.assertEqual(task["execution"]["ruleReviewHistory"][0]["review"], stale)
        self.assertEqual(server.git_status(self.repo)["digest"], before["digest"])
        self.assertNotIn("只确认下面的既有 findings", state["calls"][2]["prompt"])

    def test_protected_tasks_never_start_rule_review_recovery(self):
        task_id = self.ready_contract()
        task = server.TASKS[task_id]
        task["stage"] = "execute"
        task["execution"].update({
            "status": "needs_attention", "phase": "review", "reviewStatus": "complete",
            "review": self.stale_review(task_id), "reviewBindingErrors": ["rule digest mismatch"],
            "result": self.recorded_result(task_id), "completionBlockers": [],
        })
        server.arm_automatic_recovery(task["execution"], "继续当前已批准任务")
        baseline = copy.deepcopy(task)
        for reason in ("paused", "disabled", "cancelled", "manual_completed", "archived", "approved", "committed"):
            with self.subTest(reason=reason):
                server.CANCEL_REQUESTED.clear()
                server.TASKS[task_id] = copy.deepcopy(baseline)
                current = server.TASKS[task_id]
                if reason == "paused":
                    current["execution"]["automaticRecovery"]["status"] = "paused"
                elif reason == "disabled":
                    current["execution"]["automaticRecovery"]["enabled"] = False
                elif reason == "cancelled":
                    server.CANCEL_REQUESTED.add(task_id)
                elif reason == "manual_completed":
                    current["manualCompletion"] = {"at": "2026-10-30T10:00:00+08:00"}
                elif reason == "archived":
                    current["archivedAt"] = "2026-10-30T10:00:00+08:00"
                elif reason == "approved":
                    current["verification"]["approved"] = True
                elif reason == "committed":
                    current["git"]["committed"] = True
                expected = server.get_task_copy(task_id)
                with self.models({}) as state:
                    server.run_automatic_execution_recovery(task_id)
                    self.observe(state)
                self.assertEqual(state["calls"], [])
                self.assertEqual(server.get_task_copy(task_id), expected)
        server.CANCEL_REQUESTED.clear()

    def test_changed_code_user_input_or_real_failure_during_retry_cannot_adopt_old_review(self):
        for changed in ("code", "user_input", "failure"):
            with self.subTest(changed=changed):
                task_id = self.ready_contract()
                stale = self.stale_review(task_id)
                attempts = 0

                def review(identity, _prompt):
                    nonlocal attempts
                    attempts += 1
                    if attempts == 1:
                        return stale
                    with server.mutate_task(identity) as live:
                        if changed == "code":
                            self.write(self.code_path, "class Feature { public bool ChangedDuringReview => true; }\n")
                        elif changed == "user_input":
                            server.blocker_recovery.record_user_input(
                                live, source="execution", note="当前回归仍出现重复扣库存，继续保留真实失败。",
                                created_at="2026-10-30T10:01:00+08:00")
                        else:
                            live["execution"]["result"]["verification"].append({
                                "check_id": "inventory.actual_failure", "check": "Inventory actual regression",
                                "scope": "current task runtime", "status": "failed", "command": "retest-current-build",
                                "evidence": "Observed inventory deducted twice", "result": "Still fails"})
                    return self.review_result(identity)

                with self.models({"execution": self.result(task_id), "review": review}) as state:
                    self.run_execution(task_id, state)
                    self.observe(state)
                task = server.get_task_copy(task_id)
                self.assertEqual(attempts, 2)
                self.assertEqual(task["stage"], "execute")
                self.assertNotEqual(task["execution"]["status"], "complete")
                self.assertNotEqual(task["execution"].get("review"), self.review_result(task_id))
                self.assert_unapproved(task)
                if changed == "failure":
                    self.assertTrue(any(item.get("check_id") == "inventory.actual_failure" and item["status"] == "failed"
                                        for item in task["execution"]["result"]["verification"]))
                self.assertEqual([call["phase"] for call in state["calls"]].count("execution"), 1)

    def test_new_failure_before_retry_first_write_survives_snapshot_race(self):
        task_id = self.ready_contract()
        stale = self.stale_review(task_id)
        replies = iter((stale, self.review_result(task_id)))
        original = server.prior_execution_evidence
        injected = False
        failure = {"check_id": "concurrent.runtime", "check": "Concurrent regression",
                   "scope": "current task runtime", "status": "failed", "command": "runtime-retest",
                   "evidence": "A real failure arrived after the retry snapshot", "result": "Still broken"}

        def snapshot_then_failure(execution, **kwargs):
            nonlocal injected
            result = original(execution, **kwargs)
            if not injected and (execution.get("automaticRecovery") or {}).get("ruleReviewRetries") == 1:
                injected = True
                with server.mutate_task(task_id) as live:
                    live["execution"]["result"]["verification"].append(copy.deepcopy(failure))
            return result

        with self.models({"execution": self.result(task_id), "review": lambda *_: next(replies)}) as state, \
                mock.patch.object(server, "prior_execution_evidence", side_effect=snapshot_then_failure):
            self.run_execution(task_id, state)
            self.observe(state)
        task = server.get_task_copy(task_id)
        self.assertTrue(injected)
        self.assertIn(failure, task["execution"]["result"]["verification"])
        self.assertEqual(task["stage"], "execute")
        self.assertNotEqual(task["execution"]["status"], "complete")
        self.assertEqual([call["phase"] for call in state["calls"]], ["execution", "review"])
        self.assert_unapproved(task)

    def test_current_review_findings_receive_only_the_existing_scoped_repair_budget(self):
        for repaired in (True, False):
            with self.subTest(repaired=repaired):
                task_id = self.ready_contract()
                stale = self.stale_review(task_id)
                finding = {**self.review_result(task_id), "verdict": "needs_fix", "findings": [{
                    "file": self.code_path, "line": 1, "priority": "P2", "title": "Inventory deducted twice",
                    "detail": "The approved inventory rule requires exactly one deduction."}]}
                review_attempts = 0
                last_review = None
                implementations = 0

                def review(identity, _prompt):
                    nonlocal review_attempts, last_review
                    review_attempts += 1
                    if review_attempts == 1:
                        return stale
                    if review_attempts == 2:
                        return finding
                    if repaired:
                        last_review = self.review_result(identity)
                    else:
                        request = server.get_task_copy(identity)["execution"]["reviewObligationRequest"]
                        self.assertEqual(len(request["obligations"]), 1)
                        last_review = {**copy.deepcopy(finding),
                            "finding_resolution_digest": request["request_digest"],
                            "finding_resolutions": [{
                                "finding_id": request["obligations"][0]["finding_id"], "status": "needs_fix",
                                "detail": "Current source still violates the original inventory deduction requirement.",
                                "evidence_refs": [self.code_path + ":1"]}]}
                    return last_review

                def implement(identity, _prompt):
                    nonlocal implementations
                    implementations += 1
                    if implementations == 2:
                        self.write(self.code_path, "class Feature { public int InventoryDeduction => 1; }\n")
                    return self.result(identity)

                with self.models({"execution": implement, "review": review}) as state:
                    task = self.run_execution(task_id, state)
                    self.observe(state)
                self.assertEqual([call["phase"] for call in state["calls"]],
                                 ["execution", "review", "review", "execution", "review"])
                self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], 1)
                self.assertEqual(task["execution"]["automaticRecovery"]["ruleReviewRetries"], 1)
                self.assertEqual(task["execution"]["ruleReviewHistory"][0]["review"], stale)
                self.assertEqual(task["execution"]["reviewRepairHistory"][0]["review"], finding)
                self.assert_unapproved(task)
                if repaired:
                    self.assert_pending_acceptance(task, self.result(task_id)["manual_cases"])
                else:
                    self.assertEqual(task["stage"], "execute")
                    self.assertEqual(task["execution"]["automaticRecovery"]["status"], "waiting_for_change")
                    self.assertEqual(task["execution"]["review"], last_review)
                    self.assertEqual(task["execution"]["review"]["findings"], finding["findings"])

    def test_transport_retry_has_separate_budget_and_resumes_rule_review_without_implementation(self):
        task_id = self.ready_contract()
        stale = self.stale_review(task_id)
        attempts = 0

        def review(identity, _prompt):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return stale
            if attempts == 2:
                raise server.ExecutionServiceError("503 during current-rule Review", code="transient_service")
            return self.review_result(identity)

        with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                self.models({"execution": self.result(task_id), "review": review}) as state:
            interrupted = self.run_execution(task_id, state)
            automatic = interrupted["execution"]["automaticRecovery"]
            self.assertEqual(automatic["status"], "retry_scheduled")
            self.assertEqual(automatic["ruleReviewRetries"], 1)
            generation = automatic["generation"]
            clock.return_value = automatic["nextRetryAt"] + 0.01
            self.observe(state)
        task = server.get_task_copy(task_id)
        self.assert_pending_acceptance(task, self.result(task_id)["manual_cases"])
        automatic = task["execution"]["automaticRecovery"]
        self.assertEqual(automatic["generation"], generation)
        self.assertEqual(automatic["ruleReviewRetries"], 1)
        self.assertEqual(automatic["transportRetries"], 1)
        self.assertEqual(automatic["repairs"], 0)
        self.assertTrue(automatic["transportHistory"])
        self.assertEqual([call["phase"] for call in state["calls"]], ["execution", "review", "review", "review"])
        self.assertEqual(task["execution"]["ruleReviewHistory"][0]["review"], stale)

    def test_transport_exhaustion_does_not_reset_rule_retry_or_replay_implementation(self):
        task_id = self.ready_contract()
        stale = self.stale_review(task_id)
        attempts = 0

        def review(_identity, _prompt):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return stale
            raise server.ExecutionServiceError("503 repeatedly during rule Review", code="transient_service")

        with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                self.models({"execution": self.result(task_id), "review": review}) as state:
            self.run_execution(task_id, state)
            for _ in range(3):
                automatic = server.get_task_copy(task_id)["execution"]["automaticRecovery"]
                self.assertEqual(automatic["status"], "retry_scheduled")
                clock.return_value = automatic["nextRetryAt"] + 0.01
                self.observe(state, samples=1)
            self.observe(state)
        task = server.get_task_copy(task_id)
        automatic = task["execution"]["automaticRecovery"]
        self.assertEqual(automatic["status"], "retry_exhausted")
        self.assertEqual(automatic["transportRetries"], 3)
        self.assertEqual(automatic["ruleReviewRetries"], 1)
        self.assertEqual(automatic["repairs"], 0)
        self.assertEqual(attempts, 5)
        self.assertEqual([call["phase"] for call in state["calls"]].count("execution"), 1)
        self.assertEqual(task["execution"]["ruleReviewHistory"][0]["review"], stale)
        self.assertEqual(task["stage"], "execute")
        self.assert_unapproved(task)


if __name__ == "__main__":
    unittest.main()
