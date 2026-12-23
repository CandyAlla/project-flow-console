"""Independent evidence is produced on first detection, with the original gates intact."""
import copy
import unittest
from unittest import mock

import review_evidence_dispatch as dispatch
import reviewed_worktree_adoption as adoption
import test_baseline_log_checks as log_fixture
import test_required_review_handoff as fixtures

server = fixtures.server


class ReviewEvidenceTests(unittest.TestCase):
    setUp = fixtures.RequiredReviewHandoffTests.setUp
    tearDown = fixtures.RequiredReviewHandoffTests.tearDown
    seed_gap = fixtures.RequiredReviewHandoffTests.seed_gap
    seed_execution_task = fixtures.RequiredReviewHandoffTests.seed_execution_task
    quick_result = fixtures.RequiredReviewHandoffTests.quick_result

    def seed(self, *, mixed=False):
        task_id, digest, scope = self.seed_gap()
        task = server.TASKS[task_id]
        if mixed:
            rules = copy.deepcopy(task["ruleContract"]["rules"])
            check = {**task["ruleContract"]["checks"][0], "executor": None,
                     "pass_criteria": "从原文和代码独立复核。不得以作者自查冒充独立Review，不得将待运行项标成通过。"}
            task.pop("ruleContract")
            server.task_rules.update_from_discussion(task, {"rule_contract": {"rules": rules, "checks": [check]}}, "now")
            server.task_rules.confirm(task, "approved")
            digest = server.task_rules.current_digest(task)
            task["plan"]["ruleContractDigest"] = digest
        execution = task["execution"]
        execution["result"].update(outcome="blocked", rule_contract_digest=digest,
            blockers=["实施已经停在独立审查交接；审查会话尚无回执。"])
        execution["completionBlockers"] = server.execution_completion_blockers(
            task, execution["result"], server.worktree_change_snapshot(self.repo), [])
        server.arm_automatic_recovery(execution, continuous=True)
        task["activeJob"] = "execution"
        self.assertFalse(server.can_handoff_required_review(copy.deepcopy(task)))
        return task, digest, scope

    def reviewer(self, task, digest, scope, action=None):
        def respond(identity, operation, command, _cwd, _path, slot, **kwargs):
            self.assertEqual((identity, operation, slot), (task["id"], "execution", "review"))
            self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
            self.assertIn("check_reviews", command[-1])
            self.assertIn(scope, command[-1])
            self.assertTrue(dispatch.active_checks(identity))
            if action:
                action()
            task["execution"]["lastCodexRun"] = {"sessionSlot": "review", "runId": "independent-run",
                                                  "finishedAt": "now", "toolCompletions": 2}
            return {"verdict": "pass", "summary": "Checked current source", "findings": [],
                    "verification_gaps": [], "rule_contract_digest": digest,
                    "check_reviews": [{"check_id": "source-review", "scope": scope, "status": "passed",
                                      "result": "Read current feature and caller", "evidence_refs": ["feature.cs:1"]}]}, "review-thread"
        return respond

    def adopted_feature(self, *, omitted_input=False):
        task, rules, scope = self.seed()
        task["activeJob"] = None
        task["worktree"]["branch"] = server.git_status(self.repo)["branch"]
        task["execution"]["taskMixedChangedFiles"] = ["plan.md"]
        (self.repo / "plan.md").write_text("# Plan\nExecution notes\n")
        (self.repo / "feature.cs").write_text("class CurrentFeature {}\n")
        if omitted_input:
            (self.repo / "fixture.json").write_text('["changed input"]')
        view = adoption.candidate(server, task)
        self.assertEqual([r["path"] for r in view["files"]], ["feature.cs"])
        adoption.adopt(server, task["id"], {"digest": view["digest"], "confirmCandidateScope": True,
            "reason": "Use the reviewed correction", "evidence": "Compared updated source",
            "files": [{"path": row["path"], "sha256": row["sha256"]} for row in view["files"]]})
        return task, view["digest"], rules, scope

    def test_queue_adopted_dispatches_review_once_and_preserves_mixed_plan_and_open_gates(self):
        task, digest, rules, scope = self.adopted_feature()
        callbacks = []
        def queue(task_id, job, callback):
            self.assertEqual((task_id, job), (task["id"], "execution"))
            task["activeJob"] = job
            task["execution"]["status"] = "queued"
            callbacks.append(callback)
        with mock.patch.object(server, "launch_job", side_effect=queue), \
                mock.patch.object(server, "run_codex_structured", side_effect=self.reviewer(task, rules, scope)) as review:
            self.assertTrue(dispatch.queue_adopted(server, task["id"], digest))
            self.assertFalse(dispatch.queue_adopted(server, task["id"], digest))
            self.assertTrue(callbacks.pop()())
            task["activeJob"] = None
            self.assertFalse(dispatch.queue_adopted(server, task["id"], digest))
        review.assert_called_once()
        execution = task["execution"]
        self.assertEqual(execution["evidenceReviewRuns"][-1]["observed"][0]["check_id"], "source-review")
        self.assertEqual(execution["evidenceReviewRuns"][-1]["adoptionDigest"], digest)
        self.assertIn("plan.md", execution["evidenceReviewRuns"][-1]["candidate"]["context"]["changed_files"])
        self.assertNotIn("plan.md", execution["taskChangedFiles"])
        self.assertTrue(execution["completionBlockers"])
        self.assertFalse(task["verification"]["approved"])

    def test_queued_adopted_candidate_rejects_drift_before_start(self):
        task, digest, _, _ = self.adopted_feature()
        with mock.patch.object(server, "launch_job") as queue:
            self.assertTrue(dispatch.queue_adopted(server, task["id"], digest))
            callback = queue.call_args.args[2]
            task["activeJob"] = "execution"
            task["execution"]["status"] = "queued"
            (self.repo / "plan.md").write_text("Plan changed after the request")
            with mock.patch.object(server, "run_review") as reviewer:
                self.assertFalse(callback())
                reviewer.assert_not_called()
        self.assertEqual(task["execution"]["automaticRecovery"]["status"], "waiting_for_change")
        self.assertNotIn("evidenceReviewRuns", task["execution"])

    def test_queue_adopted_rejects_stale_digest_paused_authority_and_queue_failure(self):
        task, digest, _, _ = self.adopted_feature()
        execution = task["execution"]
        record = copy.deepcopy(execution["reviewedWorktreeAdoptions"][-1])
        with mock.patch.object(server, "launch_job", side_effect=server.WorkflowError("checkout busy")) as queue:
            self.assertFalse(dispatch.queue_adopted(server, task["id"], "a" * 64))
            state = execution["automaticRecovery"]["status"]
            execution["automaticRecovery"]["status"] = "paused"
            self.assertFalse(dispatch.queue_adopted(server, task["id"], digest))
            execution["automaticRecovery"]["status"] = state
            queue.assert_not_called()
            self.assertFalse(dispatch.queue_adopted(server, task["id"], digest))
            queue.assert_called_once()
        self.assertEqual(execution["reviewedWorktreeAdoptions"], [record])

    def test_adoption_with_unreviewed_dirty_input_keeps_registration_and_does_not_queue(self):
        task, digest, _, _ = self.adopted_feature(omitted_input=True)
        with mock.patch.object(server, "launch_job") as queue:
            self.assertFalse(dispatch.queue_adopted(server, task["id"], digest))
            queue.assert_not_called()
        self.assertEqual(task["execution"]["reviewedWorktreeAdoptions"][-1]["digest"], digest)

    def test_adopted_transport_retry_cannot_review_another_candidate(self):
        task, digest, _, _ = self.adopted_feature()
        execution = task["execution"]
        generation = execution["automaticRecovery"]["generation"]
        with mock.patch.object(server, "launch_job") as queue:
            self.assertTrue(dispatch.queue_adopted(server, task["id"], digest))
        task["activeJob"] = "execution"
        execution["status"] = "queued"
        with mock.patch.object(server, "run_review", side_effect=server.ExecutionServiceError(
                "disconnected", code="disconnected")), self.assertRaises(server.ExecutionServiceError):
            queue.call_args.args[2]()
        execution["automaticRecovery"]["status"] = "retrying"
        (self.repo / "plan.md").write_text("Another candidate")
        with mock.patch.object(server, "run_review") as reviewer:
            self.assertTrue(dispatch.resume_interrupted(server, task, generation))
            reviewer.assert_not_called()
        self.assertEqual(execution["automaticRecovery"]["status"], "waiting_for_change")
        self.assertEqual([r["status"] for r in execution["evidenceReviewRuns"]], ["interrupted"])

    def test_delivery_evidence_changed_while_queued_cannot_be_reviewed_on_old_adoption(self):
        task, digest, _, _ = self.adopted_feature()
        with mock.patch.object(server, "launch_job") as queue:
            self.assertTrue(dispatch.queue_adopted(server, task["id"], digest))
        task["activeJob"] = "execution"
        task["execution"]["status"] = "queued"
        task["execution"]["result"]["manual_cases"] = [{"case_id": "replacement"}]
        with mock.patch.object(server, "run_review") as reviewer:
            self.assertFalse(queue.call_args.args[2]())
            reviewer.assert_not_called()

    def test_handoff_and_compound_evidence_keep_original_gates(self):
        for mixed in (False, True):
            with self.subTest(mixed=mixed):
                task, digest, scope = self.seed(mixed=mixed)
                original = copy.deepcopy(task["execution"]["result"])
                self.assertTrue(dispatch.pending(server, task, active=True))
                with mock.patch.object(server, "run_codex_structured", side_effect=self.reviewer(task, digest, scope)) as reviewer:
                    task["execution"]["status"] = "queued"  # Director's launch_job sets this while awaiting a slot.
                    self.assertTrue(dispatch.run(server, task["id"], task["execution"]["automaticRecovery"]["generation"]))
                    reviewer.assert_called_once()
                self.assertFalse(dispatch.active_checks(task["id"]))
                execution = task["execution"]
                self.assertEqual((task["stage"], execution["status"], execution["automaticRecovery"]["status"]),
                                 ("execute", "needs_attention", "armed"))
                self.assertTrue(execution["forceBlockerRecheck"])
                self.assertFalse(dispatch.pending(server, task, active=True))
                self.assertIn("independent-run", dispatch.recheck_prompt(server, task))
                row = execution["result"]["verification"][0]
                if mixed:
                    self.assertEqual(row, original["verification"][0])
                    self.assertIn('"review_only": false', dispatch.recheck_prompt(server, task))
                else:
                    self.assertEqual(row["verification_context"]["executor"], "independent_review")
                    self.assertEqual(execution["result"]["verification_history"][0]["item"]["status"], "skipped")
                self.assertEqual(execution["result"]["blockers"], original["blockers"])
                self.assertFalse(task["verification"]["approved"])
                self.assertFalse(task["git"]["committed"])

    def test_code_change_during_review_retains_report_and_schedules_current_input(self):
        task, digest, scope = self.seed()
        execution = task["execution"]
        with mock.patch.object(server, "run_codex_structured", side_effect=self.reviewer(task, digest, scope,
                lambda: (self.repo / "feature.cs").write_text("different candidate\n"))):
            self.assertTrue(dispatch.run(server, task["id"], execution["automaticRecovery"]["generation"]))
        self.assertEqual(execution["evidenceReviewRuns"][-1]["status"], "rejected")
        self.assertEqual(execution["result"]["verification"][0]["status"], "skipped")
        self.assertEqual(execution["automaticRecovery"]["status"], "armed")
        self.assertFalse(dispatch.recheck_prompt(server, task))

    def test_failed_sibling_does_not_delay_collection_and_real_precondition_does(self):
        task, _, _ = self.seed()
        execution = task["execution"]
        execution["result"]["verification"].append({"check_id": "separate", "scope": "other check",
            "status": "failed", "check": "other", "command": "false", "evidence": "exit 1", "result": "exit 1"})
        server.blocking_verification_checks(task, execution["result"])
        self.assertTrue(dispatch.pending(server, task, active=True))
        row = next(x for x in execution["checkResults"]["items"] if x["check_id"] == "source-review")
        execution["result"]["issues"] = [{"id": row["recovery_issue_id"], "status": "open",
            "finding": "审查候选范围未确定。", "next_action": "先取得产品批准，再安排独立审查。", "evidence": ["批准记录未出。"]}]
        self.assertFalse(dispatch.pending(server, task, active=True))

    def test_invalid_or_missing_receipt_cannot_mark_check_or_spawn_again(self):
        task, digest, scope = self.seed()
        report = {"verdict": "pass", "summary": "Reviewed", "findings": [], "rule_contract_digest": digest,
                  "check_reviews": [{"check_id": "source-review", "scope": scope, "status": "passed",
                                     "result": "Claim", "evidence_refs": ["feature.cs:1"]}]}
        with mock.patch.object(server, "run_review", return_value=report) as reviewer:
            self.assertTrue(dispatch.run(server, task["id"], task["execution"]["automaticRecovery"]["generation"]))
            self.assertFalse(dispatch.pending(server, task, active=True))
            reviewer.assert_called_once()
        self.assertEqual(task["execution"]["result"]["verification"][0]["status"], "skipped")
        self.assertEqual(task["execution"]["evidenceReviewRuns"][-1]["status"], "incomplete")
        self.assertFalse(dispatch.recheck_prompt(server, task))

    def test_director_single_pure_check_uses_one_formal_review_to_finish(self):
        task_id, digest, scope = self.seed_gap()
        task = server.TASKS[task_id]
        execution = task["execution"]
        server.arm_automatic_recovery(execution, continuous=True)
        task["activeJob"] = "execution"
        execution["status"] = "queued"
        execution["automaticRecovery"]["status"] = "waiting_for_change"

        def reviewer(identity, _operation, _command, _cwd, _path, slot, **kwargs):
            self.assertEqual(slot, "review")
            self.assertFalse(dispatch.active_checks(identity))  # The normal delivery gate owns this review.
            execution["lastCodexRun"] = {"sessionSlot": "review", "runId": "final-review",
                                         "toolCompletions": 2, "finishedAt": "now"}
            return {"verdict": "pass", "summary": "Current candidate", "findings": [], "verification_gaps": [],
                    "rule_contract_digest": digest, "check_reviews": [{"check_id": "source-review", "scope": scope,
                    "status": "passed", "result": "Inspected current source", "evidence_refs": ["feature.cs:1"]}]}, "thread"
        with mock.patch.object(server, "run_codex_structured", side_effect=reviewer) as review, \
                mock.patch.object(server, "run_implementation", side_effect=AssertionError("No implementation")):
            self.assertTrue(dispatch.run(server, task_id, execution["automaticRecovery"]["generation"]))
        review.assert_called_once()
        self.assertEqual((execution["status"], task["stage"]), ("complete", "verify"))
        handoff, = execution["blockerHandoffs"]
        self.assertTrue(handoff["evidenceReadyAt"] and handoff["resumedAt"])
        self.assertEqual(handoff["resumePhase"], "verify")
        self.assertFalse(task["verification"]["approved"])

    def test_transport_retry_returns_to_evidence_producer(self):
        task, digest, scope = self.seed(mixed=True)
        execution = task["execution"]
        generation = execution["automaticRecovery"]["generation"]
        with mock.patch.object(server, "run_review", side_effect=server.ExecutionServiceError(
                "disconnected", code="disconnected")):
            with self.assertRaises(server.ExecutionServiceError) as raised:
                dispatch.run(server, task["id"], generation)
        self.assertEqual(execution["evidenceReviewRuns"][-1]["status"], "interrupted")
        self.assertTrue(server.schedule_execution_transport_retry(task, raised.exception))
        execution["automaticRecovery"]["status"] = "retrying"
        execution["status"] = "queued"
        with mock.patch.object(server, "run_codex_structured", side_effect=self.reviewer(task, digest, scope)) as reviewer, \
                mock.patch.object(server, "execution_job", side_effect=AssertionError("Expected the evidence producer")):
            server.resume_transport_recovery(task["id"], generation)
        reviewer.assert_called_once()
        self.assertEqual([r["status"] for r in execution["evidenceReviewRuns"]], ["interrupted", "complete"])
        self.assertFalse(dispatch.pending(server, task, active=True))

    def interrupt_review(self, task, *, code="timeout", old_fresh=False):
        execution = task["execution"]
        if old_fresh:
            execution["requiresFreshReviewSession"] = True

        def interrupt(identity, _operation, command, _cwd, _path, slot, **kwargs):
            self.assertEqual(slot, "review")
            self.assertNotIn("resume", command)
            self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
            thread = "unfinished-review-thread"
            run_id = server.knowledge_run_start(identity, "review", command[-1], "cli", self.repo)
            event = {"type": "thread.started", "thread_id": thread}
            server.knowledge_run_event(identity, run_id, event)
            server.record_codex_event(identity, "execution", event, "review")
            server.knowledge_run_status(identity, run_id, "failed", error="interrupted", transport_code=code)
            if code == "structured_output":
                execution["requiresFreshReviewSession"] = True
            raise server.ExecutionServiceError("interrupted", code=code)

        with mock.patch.object(server, "run_codex_structured", side_effect=interrupt):
            with self.assertRaises(server.ExecutionServiceError) as raised:
                dispatch.run(server, task["id"], execution["automaticRecovery"]["generation"])
        self.assertTrue(server.schedule_execution_transport_retry(task, raised.exception))
        execution["automaticRecovery"]["status"] = "retrying"
        execution["status"] = "queued"

    def test_timeout_continues_same_independent_review_and_requires_new_receipt(self):
        task, digest, scope = self.seed(mixed=True)
        self.interrupt_review(task, old_fresh=True)
        execution = task["execution"]
        interrupted = copy.deepcopy(execution["evidenceReviewRuns"][-1])
        self.assertEqual(interrupted["continuation"]["threadId"], "unfinished-review-thread")

        def resumed(identity, _operation, command, _cwd, _path, slot, **kwargs):
            self.assertEqual((identity, slot), (task["id"], "review"))
            self.assertIn("resume", command)
            self.assertEqual(command[-2], "unfinished-review-thread")
            self.assertIn("继续上一次未完成的 Code Review", command[-1])
            self.assertTrue(dispatch.active_checks(identity))
            self.assertEqual(execution["result"]["verification"][0]["status"], "skipped")
            execution["lastCodexRun"] = {"sessionSlot": "review", "runId": "continued-review",
                                         "finishedAt": "now", "toolCompletions": 2}
            return {"verdict": "pass", "summary": "Checked remaining source", "findings": [],
                    "verification_gaps": [], "rule_contract_digest": digest,
                    "check_reviews": [{"check_id": "source-review", "scope": scope, "status": "passed",
                                      "result": "Read candidate and caller", "evidence_refs": ["feature.cs:1"]}]}, command[-2]

        with mock.patch.object(server, "run_codex_structured", side_effect=resumed) as review:
            server.resume_transport_recovery(task["id"], execution["automaticRecovery"]["generation"])
        review.assert_called_once()
        self.assertEqual(execution["evidenceReviewRuns"][-1]["resumedFrom"], interrupted["id"])
        self.assertEqual(execution["evidenceReviewRuns"][-1]["receipt"]["runId"], "continued-review")
        self.assertFalse(task["verification"]["approved"])

    def test_failed_review_preflight_retains_existing_session_reset(self):
        task, _, _ = self.seed(mixed=True)
        execution = task["execution"]
        execution["requiresFreshReviewSession"] = True
        with mock.patch.object(server, "run_review", side_effect=server.WorkflowError("Preflight unavailable")):
            with self.assertRaises(server.WorkflowError):
                dispatch.run(server, task["id"], execution["automaticRecovery"]["generation"])
        self.assertTrue(execution["requiresFreshReviewSession"])
        self.assertNotIn("continuation", execution["evidenceReviewRuns"][-1])

    def test_changed_inputs_or_invalid_report_start_fresh_review(self):
        cases = ("candidate", "evidence", "findings", "fresh", "thread", "binding", "schema", "missing_call")
        for case in cases:
            with self.subTest(case=case):
                task, digest, scope = self.seed(mixed=True)
                self.interrupt_review(task, code="structured_output" if case == "schema" else "timeout")
                execution = task["execution"]
                if case == "candidate":
                    (self.repo / "feature.cs").write_text("class Feature { int changed; }\n")
                elif case == "evidence":
                    execution["result"]["manual_cases"] = [{"case_id": "new-evidence"}]
                elif case == "findings":
                    execution["previousReview"] = {"verdict": "needs_fix", "findings": []}
                elif case == "fresh":
                    execution["requiresFreshReviewSession"] = True
                elif case == "thread":
                    execution["reviewThreadId"] = "another-review-thread"
                elif case == "binding":
                    execution["reviewBindingErrors"] = ["current evidence differs"]
                elif case == "missing_call":
                    execution["evidenceReviewRuns"][-1].pop("continuation")
                with mock.patch.object(server, "run_codex_structured", side_effect=self.reviewer(task, digest, scope)) as review:
                    server.resume_transport_recovery(task["id"], execution["automaticRecovery"]["generation"])
                if case == "candidate":
                    # New bytes first need the normal ownership/recheck gate.
                    review.assert_not_called()
                else:
                    review.assert_called_once()
                self.assertNotIn("resumedFrom", execution["evidenceReviewRuns"][-1])
                self.assertFalse(task["verification"]["approved"])

    def test_completed_repair_and_specialist_check_require_one_fresh_review(self):
        self.run_combined_repair(resume=True)

    def test_explicit_stall_retry_keeps_review_obligations_for_unchanged_repair(self):
        self.run_combined_repair(resume=True, retry=True)

    def test_fresh_implementation_hands_both_obligations_to_one_reviewer(self):
        self.run_combined_repair(resume=False)

    def run_combined_repair(self, *, resume, retry=False):
        task_id, digest, scope = self.seed_gap()
        task = server.TASKS[task_id]
        execution = task["execution"]
        server.arm_automatic_recovery(execution, continuous=True)
        execution["automaticRecovery"]["repairKind"] = "review"
        task["activeJob"] = "execution"
        snapshot = server.worktree_change_snapshot(self.repo)
        execution.update(previousReview={"verdict": "needs_fix", "rule_contract_digest": digest,
            "findings": [{"file": "feature.cs", "title": "Missing fallback", "detail": "A saved value is discarded",
                          "severity": "P1", "line": 1}]}, mode="standard", reviewThreadId="old-thread",
            reviewInputDigest=server.git_status(self.repo)["digest"])
        execution["implementationAttempt"] = {"id": "completed-repair", "worktree": str(self.repo), "status": "completed",
            "mode": "standard", "finishedAt": "now", "afterSnapshot": snapshot, "attributedChangedFiles": ["feature.cs"],
            "reviewRepairKey": server.review_repair_window.finding_key(task),
            "reviewRepairBasis": server.review_repair_basis(task, self.repo)["inputs"]}
        identity = execution["checkResults"]["items"][0]["recovery_issue_id"]
        execution["result"]["issues"] = [{"id": identity, "status": "pending_verification",
            "finding": "定向返修已完成，当前候选仍须控制台独立复审；该必需检查尚未关闭。",
            "evidence": ["作者自检完成"], "next_action": "控制台接续 independent_review，按原完整scope及通过标准登记当前候选结果；作者自检不替代该结果。"}]
        repaired_report = copy.deepcopy(execution["result"])
        execution["completionBlockers"] = server.execution_completion_blockers(task, execution["result"], snapshot, [])
        for change in ("new answer", "other candidate", "missing repair"):
            probe = copy.deepcopy(task)
            if change == "new answer":
                probe["userInputHistory"] = [{"role": "user", "note": "Also update the iOS case", "time": "now"}]
            elif change == "other candidate":
                probe["execution"]["implementationAttempt"]["afterSnapshot"] = {}
            else:
                del probe["execution"]["implementationAttempt"]["reviewRepairKey"]
            self.assertFalse(server.can_handoff_required_review(probe), change)
        self.assertTrue(server.can_handoff_required_review(copy.deepcopy(task)))

        def reviewer(identity, _operation, command, _cwd, _path, slot, **kwargs):
            self.assertEqual(slot, "review")
            self.assertFalse(dispatch.active_checks(identity))
            self.assertNotIn("old-thread", command)
            self.assertIn(scope, command[-1])
            self.assertIn("finding_resolutions", command[-1])
            request = execution["reviewObligationRequest"]
            finding, = request["obligations"]
            execution["lastCodexRun"] = {"sessionSlot": "review", "runId": "combined", "finishedAt": "now", "toolCompletions": 2}
            return {"verdict": "pass", "summary": "Checked both obligations", "findings": [], "verification_gaps": [],
                "rule_contract_digest": digest, "finding_resolution_digest": request["request_digest"],
                "finding_resolutions": [{"finding_id": finding["finding_id"], "status": "resolved",
                                        "detail": "Read saved-value fallback", "evidence_refs": ["feature.cs:1"]}],
                "check_reviews": [{"check_id": "source-review", "scope": scope, "status": "passed",
                                   "result": "Checked affected callers", "evidence_refs": ["feature.cs:1"]}]}, "fresh"
        def repair(*_args, **_kwargs):
            (self.repo / "feature.cs").write_text("class Feature { int fallback = 1; }\n")
            return repaired_report, "implementation"

        with mock.patch.object(server, "run_codex_structured", side_effect=reviewer) as reviews, \
                mock.patch.object(server, "run_implementation", side_effect=repair) as implementations:
            if retry:
                task["activeJob"] = None
                execution["automaticRecovery"].update(status="waiting_for_change", stopReason="no_progress",
                                                       noProgressRepairs=2)
                with mock.patch.object(server, "launch_job") as queue:
                    server.start_ordinary_execution(task_id, {"mode": "standard", "forceRecheck": True,
                                                               "recheckBlockers": True})
                task["activeJob"] = "execution"
                execution["status"] = "queued"
                self.assertTrue(server.can_handoff_required_review(copy.deepcopy(task)))
                with mock.patch.object(server, "recheck_execution_blockers", side_effect=AssertionError("repeated")):
                    queue.call_args.args[2]()
                implementations.assert_not_called()
            elif resume:
                self.assertTrue(dispatch.run(server, task_id, execution["automaticRecovery"]["generation"]))
                implementations.assert_not_called()
            else:
                execution.update(review=execution.pop("previousReview"), phase="review", recheckBlockers=False)
                execution.pop("implementationAttempt")
                server.execution_job(task_id, "")
                implementations.assert_called_once()
        reviews.assert_called_once()
        self.assertEqual(task["stage"], "verify")
        self.assertFalse(task["verification"]["approved"])

    def test_duplicate_claim_and_cancelled_result_do_not_publish(self):
        task, digest, scope = self.seed()
        execution = task["execution"]
        generation = execution["automaticRecovery"]["generation"]
        def cancel():
            self.assertFalse(dispatch.run(server, task["id"], generation))
            execution["automaticRecovery"]["status"] = "paused"
        with mock.patch.object(server, "run_codex_structured", side_effect=self.reviewer(task, digest, scope, cancel)):
            dispatch.run(server, task["id"], generation)
        self.assertEqual(execution["result"]["verification"][0]["status"], "skipped")
        self.assertEqual(execution["automaticRecovery"]["status"], "paused")
        self.assertEqual(execution["status"], "interrupted")
        self.assertEqual([r["status"] for r in execution["evidenceReviewRuns"]], ["rejected"])

    def test_partial_report_returns_only_verified_pairs(self):
        task, _, scope = self.seed()
        checks = [{"check_id": "first", "scope": scope}, {"check_id": "second", "scope": scope}]
        answer = {"check_reviews": [{**checks[0], "status": "passed", "result": "Current file", "evidence_refs": ["feature.cs:1"]},
                                   {**checks[1], "status": "skipped", "result": "Missing evidence", "evidence_refs": []}]}
        actual = dispatch._observations(answer, checks, self.repo)
        self.assertEqual([check["check_id"] for check, _ in actual], ["first"])
        answer["check_reviews"].append(copy.deepcopy(answer["check_reviews"][0]))
        self.assertFalse(dispatch._observations(answer, checks, self.repo))

    def test_real_review_findings_reach_existing_repair_gate(self):
        task, digest, scope = self.seed()
        execution = task["execution"]
        original_rows = copy.deepcopy(execution["result"]["verification"])
        def reviewer(*args, **kwargs):
            (report, thread) = self.reviewer(task, digest, scope)(*args, **kwargs)
            report.update(verdict="needs_fix", findings=[{"file": "feature.cs", "line": 1, "title": "State cleared",
                          "severity": "P1", "detail": "Clears saved state during restore"}])
            return report, thread
        with mock.patch.object(server, "run_codex_structured", side_effect=reviewer):
            self.assertTrue(dispatch.run(server, task["id"], execution["automaticRecovery"]["generation"]))
        self.assertEqual(execution["result"]["verification"], original_rows)
        self.assertTrue(server.automatic_review_recovery_eligible(task, active=True))
        check, = [row for row in execution["blockerHandoffs"] if row["checkId"] == "source-review"]
        self.assertIsNone(check["evidenceReadyAt"])
        self.assertTrue(any(r["issueId"].startswith("review-finding-") and r["detectedAt"]
                            for r in execution["blockerHandoffs"]))

    def test_failed_projection_validation_keeps_valid_finding_on_the_same_candidate(self):
        task, rules, scope = self.seed()
        execution = task["execution"]
        rows = copy.deepcopy(execution["result"]["verification"])

        def needs_fix(*args, **kwargs):
            report, thread = self.reviewer(task, rules, scope)(*args, **kwargs)
            report.update(verdict="needs_fix", findings=[{"file": "feature.cs", "line": 1, "title": "Wrong output",
                          "severity": "P2", "detail": "Return the configured value"}])
            return report, thread

        with mock.patch.object(server, "run_codex_structured", side_effect=needs_fix), \
                mock.patch.object(server, "check_projection_is_current", return_value=False), \
                mock.patch.object(server, "publish_check_projection") as publish:
            self.assertTrue(dispatch.run(server, task["id"], execution["automaticRecovery"]["generation"]))
        publish.assert_not_called()
        self.assertEqual((execution["phase"], execution["review"]["verdict"]), ("review", "needs_fix"))
        self.assertEqual(execution["result"]["verification"], rows)

    def test_adoption_and_needs_fix_publish_log_notice_without_passing_other_gates(self):
        scanner = self.repo / log_fixture.baseline.SCANNER
        scanner.parent.mkdir(parents=True, exist_ok=True)
        scanner.write_text(log_fixture.SCANNER)
        old_log = self.repo / "Doc/logs/historical.md"
        old_log.parent.mkdir(parents=True, exist_ok=True)
        old_log.write_text("invalid historical metadata")
        fixtures.fixtures.run(["git", "add", str(scanner), str(old_log)], self.repo)
        fixtures.fixtures.run(["git", "commit", "-m", "fixture: original scanner and logs"], self.repo)
        task, rules, scope = self.seed()
        task["activeJob"] = None
        task["plan"]["result"] = {"delivery_kind": "implementation", "scope": ["Implement the feature"]}
        log_path = "Doc/logs/current.md"
        (self.repo / log_path).write_text("current feature log")
        execution = task["execution"]
        execution["taskChangedFiles"].append(log_path)
        execution["taskChangedFileFingerprints"].update(server.worktree_change_snapshot(self.repo))
        ledger = execution["result"]["verification"]
        ledger.extend([
            {"check_id": "log-search", "scope": "task log", "check": "Search logs", "status": "failed",
             "command": "python3 -B Tools/Docs/search_maintenance_logs.py --query 'current feature'",
             "result": "historical metadata failed", "evidence": "exit 1"},
            {"check_id": "other", "scope": "business check", "check": "other", "status": "failed",
             "command": "false", "result": "failed", "evidence": "exit 1"},
        ])
        (self.repo / "feature.cs").write_text("class UpdatedFeature {}\n")
        view = adoption.candidate(server, task)
        payload = {"digest": view["digest"], "confirmCandidateScope": True,
                   "reason": "Use reviewed source", "evidence": "Compared the updated source",
                   "files": [{"path": r["path"], "sha256": r["sha256"]} for r in view["files"]]}
        original_rows = copy.deepcopy(ledger)
        callbacks = []

        def queue(_identity, job, callback):
            task["activeJob"] = job
            execution["status"] = "queued"
            callbacks.append(callback)

        def needs_fix(*args, **kwargs):
            report, thread = self.reviewer(task, rules, scope)(*args, **kwargs)
            report.update(verdict="needs_fix", findings=[{"file": "feature.cs", "line": 1, "title": "Wrong output",
                          "severity": "P2", "detail": "Return the configured value"}])
            # Drop the saved derived view. The raw checks and candidate remain identical.
            execution.pop("baselineLogAssessment")
            execution["checkResults"] = {}
            return report, thread

        def assert_routes(state):
            rows = {row["check_id"]: row for row in state["execution"]["checkResults"]["items"]}
            self.assertEqual((rows["log-search"]["status"], rows["log-search"]["route"]), ("failed", "notice"))
            self.assertEqual(rows["source-review"]["route"], "blocking")
            self.assertEqual(rows["other"]["route"], "blocking")
            self.assertIn("baselineLogAssessment", state["execution"])

        with mock.patch.object(server, "blocking_verification_checks", wraps=server.blocking_verification_checks) as scan:
            assert_routes(adoption.adopt(server, task["id"], payload))
            with mock.patch.object(server, "launch_job", side_effect=queue), \
                    mock.patch.object(server, "run_codex_structured", side_effect=needs_fix):
                self.assertTrue(dispatch.queue_adopted(server, task["id"], view["digest"]))
                scan.assert_called_once()  # registration; admission reused the same projection
                self.assertTrue(callbacks.pop()())
            self.assertEqual(scan.call_count, 2)  # worker start reused it; review completion refreshed once
        assert_routes(task)
        assert_routes(server.get_task_copy(task["id"]))
        self.assertEqual(execution["result"]["verification"], original_rows)
        self.assertEqual((execution["phase"], execution["review"]["verdict"]), ("review", "needs_fix"))
        self.assertFalse(task["verification"]["approved"])

    def test_mixed_business_pass_requires_fresh_independent_corroboration(self):
        task, digest, scope = self.seed(mixed=True)
        execution = task["execution"]
        raw = execution["result"]["verification"][0]
        raw.update(status="passed", command="python3 check.py", result="Local business assertions passed",
                   evidence="Local check: passed", verification_context={
                       **server.verification_evidence_context(task), "executor": "local_check", "run_id": "author-run"})
        server.blocking_verification_checks(task, execution["result"])
        row = execution["checkResults"]["items"][0]
        self.assertEqual((row["status"], row["route"], row["next_step"]), ("passed", "blocking", "independent_review"))
        row.update(route="passed", reason_category="passed", next_step="complete")
        # The old service persisted this projection. Do not depend on a GET
        # request to discover and persist the missing independent obligation.
        self.assertTrue(dispatch.pending(server, task, active=True))
        with mock.patch.object(server, "run_codex_structured", side_effect=self.reviewer(task, digest, scope)):
            self.assertTrue(dispatch.run(server, task["id"], execution["automaticRecovery"]["generation"]))
        row = execution["checkResults"]["items"][0]
        self.assertEqual((row["status"], row["route"]), ("passed", "passed"))
        self.assertEqual(raw["verification_context"]["run_id"], "author-run")
        self.assertEqual(execution["evidenceReviewRuns"][0]["receipt"]["runId"], "independent-run")
        # A new business self-check against changed code must also have a new independent report.
        (self.repo / "feature.cs").write_text("changed again\n")
        raw = execution["result"]["verification"][0]
        raw["verification_context"] = {**server.verification_evidence_context(task), "run_id": "another-author"}
        server.blocking_verification_checks(task, execution["result"])
        self.assertEqual(execution["checkResults"]["items"][0]["next_step"], "independent_review")

    def test_existing_bound_director_receipt_and_closed_legacy_delivery(self):
        task, digest, scope = self.seed(mixed=True)
        execution = task["execution"]
        current = server.verification_evidence_context(task)
        row = execution["result"]["verification"][0]
        row.update(status="passed", evidence="Script passed", verification_context={**current, "run_id": "pre-existing-check"})
        approved = task["ruleContract"]["checks"][0]
        exact = {key: approved[key] for key in ("check_id", "scope", "pass_criteria")}
        audit = {"passed": True, "finishedAt": "original-run", "reviewResult": {
            "verdict": "pass", "findings": [], "rule_contract_digest": digest},
            "inputBinding": {"evidence_context": current}, "directorReviewRequirements": [exact]}
        execution["reviewBeforeRequiredCheck"] = audit
        def route():
            server.blocking_verification_checks(task, execution["result"])
            return execution["checkResults"]["items"][0]["route"]
        self.assertEqual(route(), "passed")
        audit["directorReviewRequirements"] = [{**exact, "scope": scope + " partial"}]
        self.assertEqual(route(), "blocking")
        task["stage"] = "commit"
        task["git"]["committed"] = True
        self.assertEqual(route(), "passed")

    def test_mixed_evidence_and_formal_delivery_keep_targeted_scope_feedback_and_images(self):
        for mode, stage in (("standard", "execute"), ("bugfix", "bugfix"), ("acceptance_fix", "execute"),
                            ("acceptance_fix", "bugfix")):
            with self.subTest(mode=mode, stage=stage):
                task, digest, scope = self.seed(mixed=True)
                execution = task["execution"]
                task["stage"] = stage
                feedback = "Returning to the foreground loses the timer"
                attachments = []
                if mode != "standard":
                    images = server.decode_feedback_images([fixtures.fixtures.ControllerTests.feedback_image_payload(self)])
                    attachments = server.persist_feedback_images(task["id"], images, mode.replace("_", "-"))
                if stage == "bugfix":
                    task["bugfix"].update(status="running", description=feedback,
                                          attachments=attachments if mode == "bugfix" else [])
                (self.repo / "earlier.cs").write_text("class Earlier {}\n")
                snapshot = server.worktree_change_snapshot(self.repo)
                execution.update(mode=mode, feedback=feedback if mode == "acceptance_fix" else "",
                                 attachments=attachments if mode == "acceptance_fix" else [],
                                 taskChangedFiles=["earlier.cs", "feature.cs"], taskChangedFileFingerprints=snapshot,
                                 roundChangedFiles=["feature.cs"])
                result = execution["result"]
                result.update(outcome="completed", blockers=[])
                result["verification"][0].update(status="passed", result="Business checks passed",
                    evidence="Actual local assertions", verification_context={
                        **server.verification_evidence_context(task), "run_id": "author", "executor": "local_check"})
                execution["completionBlockers"] = server.execution_completion_blockers(task, result, snapshot, [])
                calls = []
                def review(identity, operation, command, _cwd, _path, slot, **kwargs):
                    self.assertEqual(slot, "review")
                    collecting = bool(dispatch.active_checks(identity))
                    calls.append(collecting)
                    prompt = command[-1]
                    self.assertIn("- feature.cs", prompt)
                    if mode == "standard":
                        self.assertIn("- earlier.cs", prompt)
                    else:
                        self.assertNotIn("- earlier.cs", prompt)
                        self.assertIn(feedback, prompt)
                        self.assertEqual(command[command.index("--image") + 1], attachments[0]["path"])
                    execution["lastCodexRun"] = {"sessionSlot": slot, "runId": str(len(calls)),
                                                 "toolCompletions": 2, "finishedAt": "now"}
                    report = {"verdict": "pass", "summary": "Checked scope", "findings": [],
                              "rule_contract_digest": digest, "verification_gaps": []}
                    if collecting:
                        report["check_reviews"] = [{"check_id": "source-review", "scope": scope,
                            "status": "passed", "result": "Source checked", "evidence_refs": ["feature.cs:1"]}]
                    return report, "independent"
                with mock.patch.object(server, "run_implementation", side_effect=AssertionError("No edits")), \
                        mock.patch.object(server, "run_codex_structured", side_effect=review):
                    self.assertTrue(dispatch.pending(server, task, active=True))
                    self.assertTrue(dispatch.run(server, task["id"], execution["automaticRecovery"]["generation"]))
                self.assertEqual(calls, [True, False])
                self.assertEqual((execution["mode"], execution["status"]), (mode, "complete"))
                self.assertEqual(task["stage"], "bugfix" if stage == "bugfix" else "verify")
                if stage == "bugfix":
                    self.assertEqual(task["bugfix"]["status"], "verify")
                self.assertFalse(task["verification"]["approved"])

    def test_bugfix_only_image_change_invalidates_independent_repair_receipt(self):
        task, digest, scope = self.seed(mixed=True)
        execution = task["execution"]
        task["stage"] = "bugfix"
        images = server.decode_feedback_images([fixtures.fixtures.ControllerTests.feedback_image_payload(self)])
        attachments = server.persist_feedback_images(task["id"], images, "bugfix")
        task["bugfix"].update(status="running", description="Restore the current timer", attachments=attachments)
        execution.update(mode="bugfix", roundChangedFiles=["feature.cs"], attachments=[])
        def change_image():
            with open(attachments[0]["path"], "ab") as image:
                image.write(b"updated")
        with mock.patch.object(server, "run_codex_structured", side_effect=self.reviewer(task, digest, scope, change_image)):
            self.assertTrue(dispatch.run(server, task["id"], execution["automaticRecovery"]["generation"]))
        self.assertEqual(execution["evidenceReviewRuns"][-1]["status"], "rejected")
        self.assertTrue(dispatch.pending(server, task, active=True))
        self.assertEqual(execution["mode"], "bugfix")
