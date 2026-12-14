"""Real runner/schema rejection, bounded rerun, and preserved negative gates."""
from __future__ import annotations

import contextlib
import copy
import hashlib
import json
from pathlib import Path
import unittest
from unittest import mock

import test_recheck_fresh_verification as fresh
import test_app_server_output_recovery as app_helpers

server = fresh.server


class StructuredOutputRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fresh.RecheckFreshVerificationTests(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.repo = self.fixture.repo
        self.calls = []
        patcher = mock.patch.object(server, "shared_memory_context", return_value="")
        patcher.start()
        self.addCleanup(patcher.stop)

    def seed(self):
        self.task_id = self.fixture.seed()
        return self.task_id

    def report(self, *, invalid=False, negative=False, omit_rejected=False):
        task = server.TASKS[self.task_id]
        report = {"can_continue": False, "summary": "Current unresolved checks remain", "verification": None,
                  "rule_contract_digest": server.task_rules.current_digest(task), "checks": [
            {"id": item["id"], "status": "open", "finding": "Actual failure still requires repair",
             "title": "A real failure remains", "plain_finding": "The same failure is still there.",
             "evidence": ["Current source inspected"], "next_action": "Repair within approved scope"}
            for item in task["execution"]["blockerRecheck"]["blockers"]
            if not omit_rejected or not item["id"].startswith("rejected-check-")]}
        if invalid:
            report["rule_contract_digest"] = report["rule_contract_digest"][:61]
        if negative:
            report["verification"] = [{"check_id": "new-observation", "scope": "current additional defect",
                "check": "New genuine failure", "status": "failed", "command": "git diff --check",
                "result": "New defect observed during rejected run", "evidence": "Actual negative observation",
                "supersedes": []}]
        return report

    @contextlib.contextmanager
    def cli(self, replies, *, tools=True, after=None):
        """Fake only Codex I/O; retain real filesystem/Git and all controller gates."""
        original = server.subprocess.Popen
        def launch(command, *args, **kwargs):
            if command[0] != "/test/codex":
                return original(command, *args, **kwargs)
            index = len(self.calls)
            self.calls.append(list(command))
            value = replies[index]() if callable(replies[index]) else replies[index]
            file_value, message_value = value if isinstance(value, tuple) else (value, value)
            def text(value):
                return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            output = Path(command[command.index("-o") + 1])
            if file_value is not None:
                output.write_text(text(file_value), encoding="utf-8")
            completed = []
            if tools(index) if callable(tools) else tools:
                # The receipt accompanies an actual read-only command.
                check = server.subprocess.run(["git", "diff", "--check"], cwd=self.repo, capture_output=True, text=True)
                completed = [{"type": "item.completed", "item": {"type": "command_execution",
                              "command": "git diff --check", "exit_code": check.returncode,
                              "aggregated_output": check.stdout}}]
            if after:
                after(index)
            events = [{"type": "thread.started", "thread_id": "fresh-run-" + str(index)}, *completed,
                      {"type": "item.completed", "item": {"type": "agent_message", "text": text(message_value)}},
                      {"type": "turn.completed", "usage": {"output_tokens": 10}}]
            process = mock.Mock()
            process.stdout = iter(json.dumps(event) + "\n" for event in events)
            process.stderr = iter(())
            process.wait.return_value = 0
            return process
        with mock.patch.object(server, "CODEX_BIN", "/test/codex"), \
                mock.patch.object(server.codex_connections, "background_execution_options", return_value={
                    "structuredOutput": "schema", "multiAgent": True}), \
                mock.patch.object(server, "codex_process_spec", side_effect=lambda command, **_: (command, {})), \
                mock.patch.object(server.subprocess, "Popen", side_effect=launch):
            yield

    def start_cycle(self):
        def begin():
            with server.mutate_task(self.task_id) as task:
                task["execution"]["status"] = "needs_attention"
        with server.LOCK:
            server.launch_job(self.task_id, "execution", begin)
            worker = server.ACTIVE_THREADS[self.task_id]
        worker.join(60)
        self.assertFalse(worker.is_alive())

    def poll_now(self):
        automatic = server.TASKS[self.task_id]["execution"]["automaticRecovery"]
        automatic["nextRetryAt"] = 0
        with server.LOCK:
            server.poll_transport_recovery()
            worker = server.ACTIVE_THREADS.get(self.task_id)
        if worker:
            worker.join(60)
            self.assertFalse(worker.is_alive())

    def test_actual_invalid_digest_schedules_fresh_run_and_preserves_new_failure_obligation(self):
        task_id = self.seed()
        before = copy.deepcopy(server.TASKS[task_id]["execution"]["result"])
        with self.cli([lambda: self.report(invalid=True, negative=True), lambda: self.report()]):
            self.start_cycle()
            execution = server.TASKS[task_id]["execution"]
            self.assertEqual(execution["automaticRecovery"]["status"], "retry_scheduled")
            self.assertEqual(execution["serviceFailure"]["code"], "structured_output")
            first_run = copy.deepcopy(execution["blockerRecheck"]["run"])
            self.assertTrue(Path(first_run["outputPath"]).exists())
            self.assertEqual(execution["result"], before)
            self.assertTrue(server.recheck_rejections.pending_checks(execution))
            self.poll_now()
        execution = server.TASKS[task_id]["execution"]
        self.assertEqual(len(self.calls), 2)
        self.assertNotEqual(execution["blockerRecheck"]["run"]["runId"], first_run["runId"])
        self.assertNotIn("serviceFailure", execution)
        self.assertEqual(execution["serviceFailureHistory"][-1]["code"], "structured_output")
        self.assertTrue(any(row["id"].startswith("rejected-check-") for row in execution["blockerRecheck"]["blockers"]))
        self.assertIn("previous_format_error", self.calls[1][-1])
        self.assertIn(server.task_rules.current_digest(server.TASKS[task_id]), self.calls[1][-1])
        self.assertEqual(execution["result"], before)
        self.assertEqual(execution["automaticRecovery"]["status"], "waiting_for_change")
        self.assertFalse(server.TASKS[task_id]["verification"]["approved"])
        self.assertFalse(server.TASKS[task_id]["git"]["committed"])

    def test_second_report_cannot_omit_new_failed_candidate(self):
        task_id = self.seed()
        with self.cli([lambda: self.report(invalid=True, negative=True), lambda: self.report(omit_rejected=True),
                       {"checks": []}]):
            self.start_cycle()
            self.poll_now()
        execution = server.TASKS[task_id]["execution"]
        self.assertEqual(len(self.calls), 3)
        self.assertNotEqual(execution["blockerRecheck"]["status"], "complete")
        self.assertEqual(execution["status"], "error")
        self.assertEqual(execution["automaticRecovery"]["status"], "waiting_for_change")
        self.assertEqual(execution["automaticRecovery"]["stopReason"], "report_recovery")
        self.assertTrue(server.recheck_rejections.pending_checks(execution))
        self.assertTrue(any(row["status"] == "failed" for row in execution["result"]["verification"]))

    def test_invalid_file_negative_cannot_be_masked_by_valid_final_message(self):
        task_id = self.seed()
        with self.cli([lambda: (self.report(invalid=True, negative=True), self.report())]):
            with self.assertRaises(server.ExecutionServiceError) as caught:
                server.recheck_execution_blockers(task_id, "")
        self.assertEqual(caught.exception.code, "structured_output")
        execution = server.TASKS[task_id]["execution"]
        self.assertTrue(server.recheck_rejections.pending_checks(execution))
        self.assertTrue(Path(execution["blockerRecheck"]["run"]["messagePath"]).is_file())
        self.assertTrue(all(row["status"] == "failed" for row in execution["result"]["verification"]))

    def test_complete_blocker_report_repairs_empty_extra_field_and_preserves_actual_open(self):
        task_id = self.seed()
        expected = {}

        def malformed():
            report = self.report()
            expected.update(copy.deepcopy(report))
            item = report["checks"][0]
            item["evidence_note"] = ""
            item["evidence"] = item["evidence"][0]
            return "[" + json.dumps(report, ensure_ascii=False) + ",]"

        with self.cli([malformed]):
            self.assertFalse(server.recheck_execution_blockers(task_id, ""))
        execution = server.TASKS[task_id]["execution"]
        recheck = execution["blockerRecheck"]
        run = recheck["run"]
        receipt = run["reportRepair"]
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(recheck["reportedResult"], expected)
        self.assertEqual(receipt["runId"], run["runId"])
        self.assertEqual(receipt["rawSha256"], hashlib.sha256(Path(run["outputPath"]).read_bytes()).hexdigest())
        self.assertEqual(len(receipt["changes"]), 4)
        self.assertIn("JSON 对象", receipt["validationError"])
        self.assertFalse(server.TASKS[task_id]["verification"]["approved"])

    def test_wrapped_rejected_negative_is_preserved_when_another_source_passes(self):
        task_id = self.seed()

        def alternatives():
            negative = self.report(invalid=True, negative=True)
            return json.dumps(json.dumps(negative)), self.report()

        with self.cli([alternatives]), self.assertRaisesRegex(server.ExecutionServiceError, "负面发现"):
            server.recheck_execution_blockers(task_id, "")
        checks = server.recheck_rejections.pending_checks(server.TASKS[task_id]["execution"])
        self.assertTrue(any("New defect observed" in check["finding"] for check in checks))

    def test_nonempty_extra_note_is_evidence_and_cannot_be_discarded(self):
        task_id = self.seed()

        def malformed():
            report = self.report()
            report["checks"][0]["evidence_note"] = "Additional unreviewed failure"
            return report

        with self.cli([malformed]), self.assertRaises(server.ExecutionServiceError) as caught:
            server.recheck_execution_blockers(task_id, "")
        self.assertEqual(caught.exception.candidate_reports[0]["report"]["checks"][0]["evidence_note"],
                         "Additional unreviewed failure")

    def test_final_message_only_and_empty_output_are_typed_but_missing_tools_stays_hard(self):
        for content, tools in (("", True), ("not json", True), ("not json", False)):
            with self.subTest(content=content, tools=tools):
                task_id = self.seed()
                self.calls.clear()
                with self.cli([(None, content)], tools=tools):
                    with self.assertRaises(server.WorkflowError) as caught:
                        server.recheck_execution_blockers(task_id, "")
                self.assertEqual(isinstance(caught.exception, server.ExecutionServiceError), tools)
                if tools and content:
                    run = server.TASKS[task_id]["execution"]["blockerRecheck"]["run"]
                    self.assertEqual(Path(run["outputPath"]).read_text(), content)

    def test_malformed_candidate_fields_cannot_replace_typed_failure_and_same_pair_failures_survive(self):
        task_id = self.seed()
        def malformed():
            report = self.report(invalid=True, negative=True)
            report["checks"].extend([{"id": "x", "status": []},
                                     {"id": [], "status": "open", "finding": "Unbound negative", "evidence": 42}])
            second = copy.deepcopy(report["verification"][0])
            second.update(command="git status --short", result="A different actual failure in the same scope")
            report["verification"].append(second)
            return report
        with self.cli([malformed]):
            with self.assertRaises(server.ExecutionServiceError) as caught:
                server.recheck_execution_blockers(task_id, "")
        self.assertEqual(caught.exception.code, "structured_output")
        obligations = server.recheck_rejections.pending_checks(server.TASKS[task_id]["execution"])
        self.assertEqual(len(obligations), 3)
        self.assertEqual(len({item["id"] for item in obligations}), 3)
        findings = " ".join(item["finding"] for item in obligations)
        self.assertIn("different actual failure", findings)
        self.assertIn("New defect observed", findings)

    def test_pause_during_actual_invalid_run_is_preserved_and_not_migratable(self):
        task_id = self.seed()
        def pause(_index):
            server.TASKS[task_id]["execution"]["automaticRecovery"].update(
                status="paused", reason="用户已暂停自动续接；再次提交执行或补充说明后恢复。")
        with self.cli([lambda: self.report(invalid=True)], after=pause):
            self.start_cycle()
        task = server.TASKS[task_id]
        automatic = task["execution"]["automaticRecovery"]
        self.assertEqual(automatic["status"], "paused")
        self.assertEqual(automatic["reason"], "用户已暂停自动续接；再次提交执行或补充说明后恢复。")
        self.assertFalse(server.restore_legacy_transport_wait(task))
        self.assertFalse(task["verification"]["approved"])

    def test_pause_cancel_exhaustion_and_writing_phase_do_not_replay(self):
        task_id = self.seed()
        with self.cli([lambda: self.report(invalid=True)]):
            self.start_cycle()
        task = server.TASKS[task_id]
        execution = task["execution"]
        automatic = execution["automaticRecovery"]
        for state in ("paused", "cancelled", "exhausted"):
            with self.subTest(state=state):
                automatic.update(status="retry_scheduled", nextRetryAt=0)
                if state == "paused": automatic["status"] = "paused"
                if state == "cancelled": server.CANCEL_REQUESTED.add(task_id)
                if state == "exhausted":
                    automatic["transportRetries"] = len(server.TRANSPORT_RETRY_DELAYS)
                    automatic["status"] = "armed"
                    server.schedule_execution_transport_retry(task, server.ExecutionServiceError("bad format", code="structured_output"))
                    self.assertEqual(automatic["status"], "retry_exhausted")
                with mock.patch.object(server, "launch_job") as launch:
                    server.poll_transport_recovery()
                    launch.assert_not_called()
                server.CANCEL_REQUESTED.discard(task_id)
        execution["phase"] = "implementation"
        automatic["status"] = "armed"
        self.assertFalse(server.schedule_execution_transport_retry(task, server.ExecutionServiceError("bad format", code="structured_output")))
        self.assertFalse(execution["serviceFailure"]["retryable"])

    def test_source_drift_starts_current_readonly_check_and_never_reuses_old_report(self):
        task_id = self.seed()
        with self.cli([lambda: self.report(invalid=True), lambda: self.report()]):
            self.start_cycle()
            (self.repo / "a.cs").write_text("return false; // changed while waiting\n")
            self.poll_now()
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(all(command[command.index("--sandbox") + 1] == "read-only" for command in self.calls))
        task = server.TASKS[task_id]
        self.assertFalse(task["verification"]["approved"])
        self.assertTrue(any(row["status"] == "failed" for row in task["execution"]["result"]["verification"]))

    def test_one_legacy_migration_requires_owned_invalid_artifact_and_internal_pause(self):
        task_id = self.seed()
        with self.cli([lambda: self.report(invalid=True, negative=True)]):
            with self.assertRaises(server.ExecutionServiceError) as caught:
                server.recheck_execution_blockers(task_id, "")
        task = server.TASKS[task_id]
        execution = task["execution"]
        execution.update(status="error", error=str(caught.exception))
        execution.pop("recheckDiagnostics", None)
        execution["automaticRecovery"].update(status="paused", reason="用户已暂停自动续接；再次提交执行或补充说明后恢复。")
        self.assertFalse(server.restore_legacy_transport_wait(task))
        execution["automaticRecovery"]["reason"] = "自动续接中断，已有结果保留；不会自动重试同一失败。"
        self.assertTrue(server.restore_legacy_transport_wait(task))
        execution = task["execution"]
        self.assertEqual(execution["automaticRecovery"]["structuredOutputRecoveryVersion"], 1)
        self.assertTrue(server.recheck_rejections.pending_checks(execution))
        execution["automaticRecovery"].update(status="paused", reason="自动续接中断，已有结果保留；不会自动重试同一失败。")
        self.assertFalse(server.restore_legacy_transport_wait(task))


class AppStructuredOutputRecoveryTests(unittest.TestCase):
    setUp = app_helpers.AppServerOutputRecoveryTests.setUp
    tearDown = app_helpers.AppServerOutputRecoveryTests.tearDown
    seed_execution_task = app_helpers.AppServerOutputRecoveryTests.seed_execution_task
    configure_connections = app_helpers.AppServerOutputRecoveryTests.configure_connections
    seed_app = app_helpers.AppServerOutputRecoveryTests.seed_app
    item = app_helpers.AppServerOutputRecoveryTests.item
    command = app_helpers.AppServerOutputRecoveryTests.command
    message = app_helpers.AppServerOutputRecoveryTests.message
    completion = app_helpers.AppServerOutputRecoveryTests.completion

    def run_review(self, task_id, content, *, tools=True, change=None):
        client = app_helpers.FakeAppClient([*([self.command()] if tools else []), self.message(content), self.completion()])
        if change:
            start = client.request
            def request(*args, **kwargs):
                value = start(*args, **kwargs)
                change()
                return value
            client.request = request
        with mock.patch.object(server, "CODEX_BIN", "/test/codex"), \
                mock.patch.object(server, "shared_memory_context", return_value=""), \
                mock.patch.object(server, "_ensure_task_app_thread", return_value=server.get_task_copy(task_id)), \
                mock.patch.object(server, "AppServerClient", return_value=client):
            try:
                return server.run_app_server_structured(task_id, "review", "Read-only independent review", self.repo,
                    server.SCHEMA_ROOT / "review.schema.json", timeout_seconds=1,
                    timeout_label="Review", allow_docs_root=False)
            finally:
                self.assertEqual(client.turn_params["sandboxPolicy"], {"type": "readOnly", "networkAccess": False})

    def test_app_format_failure_is_typed_and_success_clears_only_owned_error(self):
        task_id = self.seed_app()
        execution = server.TASKS[task_id]["execution"]
        execution.update(status="running", phase="review", result={"verification": [{"status": "failed"}]})
        server.arm_automatic_recovery(execution)
        with self.assertRaises(server.ExecutionServiceError) as caught:
            self.run_review(task_id, "{bad json}")
        self.assertEqual(caught.exception.code, "structured_output")
        self.assertTrue(server.schedule_execution_transport_retry(server.TASKS[task_id], caught.exception))
        self.assertTrue(execution["requiresFreshReviewSession"])
        first = copy.deepcopy(execution["lastCodexRun"])
        self.assertEqual(first["sessionSlot"], "review")
        self.assertEqual(Path(first["outputPath"]).read_text(), "{bad json}")
        execution["automaticRecovery"]["status"] = "retrying"
        self.run_review(task_id, json.dumps({"verdict": "pass", "summary": "Fresh review", "findings": [], "verification_gaps": []}))
        self.assertNotIn("serviceFailure", execution)
        self.assertNotIn("requiresFreshReviewSession", execution)
        self.assertNotEqual(first["runId"], execution["lastCodexRun"]["runId"])
        self.assertEqual(execution["result"]["verification"], [{"status": "failed"}])
        self.assertFalse(server.TASKS[task_id]["verification"]["approved"])

    def test_app_no_tools_is_hard_and_late_success_preserves_pause(self):
        task_id = self.seed_app()
        with self.assertRaises(server.WorkflowError) as caught:
            self.run_review(task_id, "not json", tools=False)
        self.assertNotIsInstance(caught.exception, server.ExecutionServiceError)
        execution = server.TASKS[task_id]["execution"]
        execution.update(status="running", phase="review", serviceFailure={"code": "structured_output", "phase": "review"})
        server.arm_automatic_recovery(execution)
        self.run_review(task_id, json.dumps({"verdict": "pass", "summary": "Fresh review", "findings": [], "verification_gaps": []}),
                        change=lambda: execution["automaticRecovery"].update(status="paused"))
        self.assertIn("serviceFailure", execution)
        self.assertEqual(execution["automaticRecovery"]["status"], "paused")

    def test_app_preserves_review_finding_when_normalizing_types_and_packaging(self):
        task_id = self.seed_app()
        report = {"verdict": "needs_fix", "summary": "Candidate defect",
                  "findings": [{"title": "Title with escaped literal \\ and ,}",
                                "body": "Saved data is dropped.", "priority": "P1", "file": "README.md",
                                "line": "1"}],
                  "verification_gaps": "Human device acceptance remains"}
        raw = json.dumps(json.dumps(report))
        payload, _ = self.run_review(task_id, raw)
        expected = copy.deepcopy(report)
        expected["verification_gaps"] = [report["verification_gaps"]]
        finding = expected["findings"][0]
        finding["detail"] = finding.pop("body")
        finding["severity"] = finding.pop("priority")
        expected["findings"][0].update(line=1)
        self.assertEqual(payload, expected)
        run = server.TASKS[task_id]["execution"]["lastCodexRun"]
        self.assertEqual(Path(run["outputPath"]).read_text(), raw)
        self.assertEqual(len(run["reportRepair"]["changes"]), 5)
        self.assertFalse(server.TASKS[task_id]["verification"]["approved"])

    def test_app_repair_does_not_supply_missing_finding_or_guess_line_number(self):
        task_id = self.seed_app()
        finding = {"file": "README.md", "line": "1", "severity": "P1",
                   "title": "Potential source defect", "detail": "Save data dropped"}
        for verdict, findings in (
                ("needs_fix", [{**finding, "line": "1 or 2"}]),
                ("needs_fix", [{**finding, "description": "Conflicting finding text"}]),
                ("needs_fix", []),
                ("pass", [finding])):
            with self.subTest(verdict=verdict, findings=findings):
                report = {"verdict": verdict, "summary": "Candidate defect", "verification_gaps": [],
                          "findings": findings}
                with self.assertRaises(server.ExecutionServiceError) as caught:
                    self.run_review(task_id, json.dumps(json.dumps(report)))
                self.assertEqual(caught.exception.candidate_reports[0]["report"], report)

    def test_rejected_review_defect_is_rechecked_while_manual_gaps_keep_their_nature(self):
        task_id = self.seed_app()
        task = server.TASKS[task_id]
        execution = task["execution"]
        execution.update(status="running", phase="review", result={"verification": [{"status": "failed"}]})
        server.arm_automatic_recovery(execution)
        report = {"verdict": "needs_fix", "summary": "Candidate defect", "unknown_schema_field": True,
                  "findings": [{"title": "Save is discarded", "body": "Existing save data lost on restore", "priority": "P1"}],
                  "verification_gaps": ["Approved human device acceptance remains"]}
        with self.assertRaises(server.ExecutionServiceError) as caught:
            self.run_review(task_id, json.dumps(report))
        self.assertTrue(server.schedule_execution_transport_retry(task, caught.exception))
        checks = server.recheck_rejections.pending_checks(execution)
        self.assertEqual(len(checks), 1)
        self.assertIn("save data", checks[0]["finding"])
        execution["automaticRecovery"]["status"] = "retrying"
        with mock.patch.object(server, "run_automatic_execution_recovery") as recheck, \
                mock.patch.object(server, "execution_job") as direct_review:
            server.resume_transport_recovery(task_id, execution["automaticRecovery"]["generation"])
        recheck.assert_called_once_with(task_id)
        direct_review.assert_not_called()
        self.assertTrue(execution["forceBlockerRecheck"])
        self.assertTrue(any(checks[0]["id"] in item for item in execution["completionBlockers"]))
        self.assertEqual(execution["result"]["verification"], [{"status": "failed"}])

    def test_late_app_format_error_in_direct_worker_cannot_replace_user_pause_reason(self):
        task_id = self.seed_app()
        task = server.TASKS[task_id]
        execution = task["execution"]
        execution.update(phase="review", result={"verification": [{"status": "failed"}]})
        server.arm_automatic_recovery(execution)
        reason = "用户已暂停自动续接；再次提交执行或补充说明后恢复。"
        def target():
            execution["status"] = "running"
            self.run_review(task_id, "not json", change=lambda: execution["automaticRecovery"].update(status="paused", reason=reason))
        with server.LOCK:
            server.launch_job(task_id, "execution", target)
            worker = server.ACTIVE_THREADS[task_id]
        worker.join(30)
        self.assertFalse(worker.is_alive())
        self.assertEqual(execution["automaticRecovery"]["reason"], reason)
        self.assertEqual(execution["automaticRecovery"]["status"], "paused")
        self.assertTrue(execution["interruptedRunHistory"])
        self.assertNotIn("serviceFailure", execution)
        self.assertFalse(server.restore_legacy_transport_wait(task))

    def test_actual_cancel_then_late_worker_error_finishes_interrupted_and_can_resume(self):
        task_id = self.seed_app()
        task = server.TASKS[task_id]
        execution = task["execution"]
        failed = {"verification": [{"check": "Unresolved actual failure", "status": "failed"}]}
        execution.update(phase="review", result=copy.deepcopy(failed))
        server.arm_automatic_recovery(execution)
        def target():
            execution["status"] = "running"
            self.run_review(task_id, "not json", change=lambda: server.cancel_task(task_id))
        with server.LOCK:
            server.launch_job(task_id, "execution", target)
            worker = server.ACTIVE_THREADS[task_id]
        worker.join(30)
        self.assertFalse(worker.is_alive())
        self.assertIsNone(task["activeJob"])
        self.assertEqual(execution["status"], "interrupted")
        self.assertEqual(execution["automaticRecovery"]["status"], "paused")
        self.assertFalse(execution["automaticRecovery"]["enabled"])
        self.assertEqual(execution["automaticRecovery"]["reason"], "用户已停止；仅在再次提交执行请求后恢复自动续接。")
        self.assertEqual(execution["result"], failed)
        self.assertFalse(server.restore_legacy_transport_wait(task))
        # Exercise the ordinary explicit resume eligibility, not direct state editing.
        with mock.patch.object(server, "CODEX_BIN", "/test/codex"):
            server.prepare_execution_request(task_id, False)
        self.assertTrue(execution["automaticRecovery"]["enabled"])
        self.assertEqual(execution["result"], failed)
        self.assertFalse(task["verification"]["approved"])


if __name__ == "__main__":
    unittest.main()
