import copy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import director_check_recovery
import director_execution
import server
import task_rules
from test_recheck_evidence_partition import approved_task


class DirectorLocalChecksTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        worktree = str(Path(directory.name).resolve())
        self.task = approved_task([{
            "check_id": "SAVE-REVIEW", "scope": "review the changed load path", "phase": "implementation",
        }])
        self.task.update(stage="execute", directorRequirementId="requirement",
                         worktree={"status": "ready", "path": worktree}, userInputHistory=[],
                         verification={"approved": False, "checks": [False]})
        self.status = {"head": "base", "digest": "changes", "entries": []}
        self.queue = []
        edits = mock.patch.multiple(server, TASKS={self.task["id"]: self.task}, CANCEL_REQUESTED=set(),
                                    save_task_locked=mock.Mock(), task_plan_blocking_issues=mock.Mock(return_value=[]),
                                    git_status=mock.Mock(return_value=self.status), launch_job=self.enqueue)
        edits.start()
        self.addCleanup(edits.stop)
        binding = task_rules.check_binding(self.task, "SAVE-REVIEW", "review the changed load path")
        self.rows = [
            {"check_id": "HISTORY", "scope": "original script at task start", "source": "reported",
             "recovery_issue_id": "check-gap-a", "route": "blocking", "status": "failed",
             "reason_category": "failed", "command": "python3 Tools/check_history.py", "binding": None,
             "freshness": {"status": "current", "reasons": []}},
            {"check_id": "SAVE-REVIEW", "scope": binding["scope"], "source": "reported",
             "recovery_issue_id": "check-gap-b", "route": "blocking", "status": "skipped",
             "reason_category": "missing_result", "command": "python3 Tools/check_upgrade.py", "binding": binding,
             "freshness": {"status": "not_run", "reasons": []}},
        ]
        current = [{"id": "check-gap-a", "status": "actionable"}, {"id": "check-gap-b", "status": "open"}]
        reported = [{"id": "check-gap-a", "status": "actionable"},
                    {"id": "check-gap-b", "status": "pending_verification"}]
        digest = task_rules.current_digest(self.task)
        self.execution = self.task["execution"] = {
            "status": "needs_attention", "phase": "implementation", "mode": "standard", "flowMode": "standard",
            "automaticRecovery": {"enabled": True, "status": "waiting_for_change", "stopReason": "external_input",
                                  "policy": "until_review_v1", "generation": "first"},
            "implementationAttempt": {"id": "build", "status": "completed", "worktree": worktree},
            "completionBlockers": ["check-gap-a: history failed", "check-gap-b: review pending"],
            "result": {"outcome": "ready_for_verification", "rule_contract_digest": digest, "blockers": [],
                       "issues": [{"id": "device", "status": "pending_verification"}],
                       "manual_cases": [{"title": "Real upgrade", "required": True}]},
            "recovery": {"status": "waiting_for_input", "issues": copy.deepcopy(current)},
        }
        basis = server.execution_recheck_context(self.task, self.status)
        self.recheck = self.execution["blockerRecheck"] = {
            "status": "complete", "baseline": basis.copy(), "blockers": [{"id": item["id"]} for item in current],
            "run": {"sessionSlot": "blockerRecheck", "runId": "first", "finishedAt": "finished",
                    "toolCompletions": 2, "commandExecutions": [
                        {"command": "python3 Tools/check_history.py", "exitCode": 1},
                        {"command": "python3 Tools/check_upgrade.py", "exitCode": 2}]},
            "reportedResult": {"can_continue": True, "rule_contract_digest": digest, "checks": reported},
            "result": {"can_continue": False, "rule_contract_digest": digest, "checks": current},
            "acceptedResultFingerprint": server.execution_result_fingerprint(self.task),
        }
        self.execution["checkResults"] = {"basis": basis.copy(), "items": self.rows}
        self.execution["automaticRecovery"]["fingerprint"] = server.automatic_recovery_fingerprint(self.task)

    def enqueue(self, task_id, job, callback):
        self.assertEqual((task_id, job), (self.task["id"], "execution"))
        self.task.update(activeJob=job, jobState="queued")
        self.queue.append(callback)

    def step(self):
        return director_execution._step(server, copy.deepcopy(self.task), lambda: True)

    def test_budget_gate_precedes_auto_dispatch_and_preserves_retry_count(self):
        self.task["executionBudget"] = {"calls": 1, "activeMinutes": 0, "additionalWrites": 0}
        self.task["knowledgeUsage"] = {"runs": [{"id": "only-call", "stage": "discussion"}]}
        for stage in ("discuss", "plan", "execute"):
            self.task["stage"] = stage
            before = copy.deepcopy(self.task)
            status, reason = self.step()
            self.assertEqual(status, "blocked")
            self.assertIn("任务上限", reason)
            self.assertEqual(before, self.task)
            self.assertFalse(self.queue)
        self.task["stage"] = "discuss"
        # A new discussion has no existing external-input wait to preserve.
        self.execution["automaticRecovery"] = {}
        identity = self.task["id"]
        with self.assertRaises(server.WorkflowError):
            server.require_task_token_budget(identity)
        server.set_task_token_budget(identity, {"executionBudget": {
            "calls": 4, "activeMinutes": 0, "additionalWrites": 0}})
        self.assertIn("手动继续", self.step()[1])
        self.assertFalse(self.queue)
        server.knowledge_run_start(identity, "discussion", "resume", "cli", ".")
        self.assertNotIn("stopReason", self.execution["automaticRecovery"])

    def test_local_failed_script_and_required_review_are_dispatched_with_their_evidence_intact(self):
        before = copy.deepcopy((self.execution["result"], self.rows, self.recheck, self.task["verification"]))
        self.assertEqual(director_check_recovery.local_checks(self.execution), self.rows)
        self.step()
        self.assertEqual(len(self.queue), 1)
        self.assertEqual(self.task["jobState"], "queued")
        self.assertEqual((self.execution["result"], self.rows, self.recheck, self.task["verification"]), before)
        self.step()
        self.assertEqual(len(self.queue), 1)

    def test_external_decision_alongside_known_rows_is_never_queued(self):
        external = {"id": "cohort-decision", "status": "open"}
        for target, field in ((self.execution["result"], "issues"), (self.execution["recovery"], "issues"),
                              (self.recheck["result"], "checks")):
            with self.subTest(field=field), mock.patch.dict(target, {field: [*target[field], external]}):
                self.assertFalse(director_check_recovery.local_checks(self.execution))
                self.assertEqual(self.step()[0], "blocked")
        self.assertFalse(self.queue)

    def test_additional_blocker_in_original_implementation_prevents_dispatch(self):
        for target, field in ((self.execution["result"], "blockers"), (self.execution, "completionBlockers")):
            values = [*target[field], "Product must choose the country list before implementation"]
            with self.subTest(field=field), mock.patch.dict(target, {field: values}):
                self.assertFalse(director_check_recovery.local_checks(self.execution))
                self.assertEqual(self.step()[0], "blocked")
        self.assertFalse(self.queue)

    def test_three_unbound_failed_checks_get_one_local_attempt_and_keep_device_case_open(self):
        # The other incident had no actionable rerun: two historical checks and one upgrade scan.
        failed = self.rows[0]
        checks = ("SAVE-SCAN", "CAP-BASELINE", "POLICY-BASELINE")
        self.rows[:] = [dict(failed, check_id=check, recovery_issue_id=f"check-gap-{index}")
                        for index, check in enumerate(checks)]
        accepted = [{"id": row["recovery_issue_id"], "status": "open"} for row in self.rows]
        reported = [dict(item, status=("pending_verification" if i == 0 else "resolved"))
                    for i, item in enumerate(accepted)]
        self.recheck["reportedResult"]["checks"] = reported
        self.recheck["result"]["checks"] = accepted
        self.recheck["blockers"] = [{"id": item["id"]} for item in accepted]
        self.execution["recovery"]["issues"] = copy.deepcopy(accepted)
        self.execution["completionBlockers"] = [item["id"] + ": failed" for item in accepted]
        self.assertEqual(director_check_recovery.local_checks(self.execution), self.rows)
        self.assertEqual(self.step()[0], "running")
        before = copy.deepcopy((self.rows, self.recheck, self.task["verification"]))
        with mock.patch.object(server, "resume_rechecked_verification", return_value=False) as resume, \
             mock.patch.object(server, "execution_job") as implementation, \
             mock.patch.object(server.baseline_ic50_checks, "supplement_upgrade_cases", return_value=False):
            self.queue[0]()
        resume.assert_called_once_with(self.task["id"])
        implementation.assert_not_called()
        self.task.update(activeJob=None, jobState="idle")
        self.assertEqual(self.step()[0], "blocked")
        self.assertEqual(len(self.queue), 1)
        self.assertEqual((self.rows, self.recheck, self.task["verification"]), before)

    def test_consumed_or_stale_recheck_unreported_row_and_acceptance_skips_stay_blocked(self):
        changes = [
            (self.recheck, {"consumedAt": "earlier"}), (self.recheck["run"], {"sessionSlot": "execution"}),
            (self.recheck["baseline"], {"head": "other"}),
            (self.recheck["reportedResult"], {"checks": self.recheck["reportedResult"]["checks"][:1]}),
            (self.rows[1]["binding"], {"phase": "acceptance"}), (self.rows[1]["binding"], {"required": False}),
            (self.rows[0], {"status": "passed", "reason_category": "stale_evidence"}),
            (self.rows[0], {"binding": {"phase": "acceptance", "required": True}}),
        ]
        for target, values in changes:
            with self.subTest(values=values), mock.patch.dict(target, values):
                self.assertFalse(director_check_recovery.local_checks(self.execution))
                self.assertEqual(self.step()[0], "blocked")
        self.assertFalse(self.queue)

    def test_paused_stopped_and_explicitly_readonly_requests_do_not_start_repairs(self):
        state = self.execution["automaticRecovery"]
        for values in [{"enabled": False}, {"status": "paused"}, {"stopReason": "user_stop"},
                       {"readOnlyVerification": True}]:
            with self.subTest(values=values), mock.patch.dict(state, values):
                self.assertEqual(self.step()[0], "blocked")
        self.assertFalse(self.queue)

    def test_queued_task_refuses_to_reuse_report_on_changed_candidate(self):
        self.assertEqual(self.step()[0], "running")
        self.status["digest"] = "changed after dispatch"
        with mock.patch.object(server, "resume_rechecked_verification") as resume, \
             mock.patch.object(server, "execution_job") as implementation:
            self.queue[0]()
        resume.assert_not_called()
        implementation.assert_not_called()
        self.assertEqual(self.execution["automaticRecovery"]["status"], "waiting_for_change")
        self.assertFalse(self.execution["directorCheckRecovery"]["attempted"])
        self.task.update(activeJob=None, jobState="idle")
        self.assertEqual(self.step()[0], "blocked")
        self.assertEqual(len(self.queue), 1)

    def test_actionable_history_check_reaches_approved_implementation_after_reprojection(self):
        state = self.execution["automaticRecovery"]
        state.update(noProgressRepairs=1, repairs=1, progressHistory=[{"repair": 1, "closed": []}])
        self.assertEqual(self.step()[0], "running")
        with mock.patch.object(server, "resume_rechecked_verification", return_value=False) as resume, \
             mock.patch.object(server, "execution_job") as implementation, \
             mock.patch.object(server.baseline_ic50_checks, "supplement_upgrade_cases", return_value=False):
            self.queue[0]()
        resume.assert_called_once_with(self.task["id"])
        implementation.assert_called_once()
        task_id, instruction = implementation.call_args.args
        self.assertEqual(task_id, self.task["id"])
        self.assertIn("HISTORY", instruction)
        self.assertIn("SAVE-REVIEW", instruction)
        self.assertEqual([row["status"] for row in self.rows], ["failed", "skipped"])
        self.assertFalse(self.task["verification"]["approved"])
        self.assertEqual([receipt["repair"] for receipt in state["progressHistory"]], [1, 2])
        self.assertNotIn("pendingRepairProgress", state)
        server.run_automatic_execution_recovery(self.task["id"])
        self.assertEqual(state["stopReason"], "no_progress")
        self.assertEqual(state["noProgressRepairs"], 2)

    def test_mixed_recovery_never_assigns_explicit_reviewer_check_to_the_writer(self):
        # Structured executor wins even when a local failed sibling is repairable.
        original_binding = self.rows[1]["binding"]
        self.rows[1]["binding"] = {**original_binding, "executor": "independent_review"}
        with mock.patch.object(task_rules, "validate_binding", return_value=[]), \
                mock.patch.object(task_rules, "check_binding", side_effect=lambda task, key, scope:
                    self.rows[1]["binding"] if key == "SAVE-REVIEW" else None):
            self.recheck["acceptedResultFingerprint"] = server.execution_result_fingerprint(self.task)
            self.assertEqual(self.step()[0], "running")
            with mock.patch.object(server, "resume_rechecked_verification", return_value=False), \
                    mock.patch.object(server, "execution_job") as writer, \
                    mock.patch.object(server.baseline_ic50_checks, "supplement_upgrade_cases", return_value=False):
                self.queue[0]()
        writer.assert_called_once()
        prompt = writer.call_args.args[1]
        self.assertIn("HISTORY", prompt)
        self.assertNotIn("SAVE-REVIEW", prompt)
        self.assertEqual(self.rows[1]["status"], "skipped")

    def test_new_report_during_reprojection_does_not_dispatch_previous_actionable_finding(self):
        self.assertEqual(self.step()[0], "running")

        def replace_report(task_id):
            self.execution["result"]["issues"].append({"id": "platform-decision", "status": "open"})
            self.execution["blockerRecheck"] = dict(self.recheck, run=dict(self.recheck["run"], runId="new"))
            return False

        with mock.patch.object(server, "resume_rechecked_verification", side_effect=replace_report), \
             mock.patch.object(server, "execution_job") as implementation, \
             mock.patch.object(server.baseline_ic50_checks, "supplement_upgrade_cases", return_value=False):
            self.queue[0]()
        implementation.assert_not_called()
        self.assertEqual(self.execution["blockerRecheck"]["run"]["runId"], "new")
        self.assertEqual(self.execution["result"]["issues"][-1]["status"], "open")
        self.assertNotIn(self.execution["automaticRecovery"]["status"], {"checking", "repairing"})

    def test_pause_during_reprojection_preserves_the_user_pause(self):
        self.assertEqual(self.step()[0], "running")

        def pause(task_id):
            self.execution["automaticRecovery"].update(status="paused", reason="用户暂停")
            return False

        with mock.patch.object(server, "resume_rechecked_verification", side_effect=pause), \
             mock.patch.object(server, "execution_job") as implementation, \
             mock.patch.object(server.baseline_ic50_checks, "supplement_upgrade_cases", return_value=False):
            self.queue[0]()
        implementation.assert_not_called()
        self.assertEqual(self.execution["automaticRecovery"]["status"], "paused")
        self.assertEqual(self.execution["automaticRecovery"]["reason"], "用户暂停")
