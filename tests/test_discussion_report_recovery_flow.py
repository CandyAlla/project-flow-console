"""Real discussion workers and validators, with only Codex process I/O replaced."""
from __future__ import annotations

import contextlib
import copy
import json
from pathlib import Path
import unittest
from unittest import mock

import director_execution
import discussion_report_controller as controller
import discussion_report_recovery as recovery
import test_discussion_rule_repair as fixtures

server = fixtures.server


class DiscussionReportRecoveryFlowTests(unittest.TestCase):
    setUp = fixtures.DiscussionRuleRepairTests.setUp
    tearDown = fixtures.DiscussionRuleRepairTests.tearDown
    seed_execution_task = fixtures.DiscussionRuleRepairTests.seed_execution_task
    original_rule = staticmethod(fixtures.DiscussionRuleRepairTests.original_rule)
    report = fixtures.DiscussionRuleRepairTests.report
    seed_discussion = fixtures.DiscussionRuleRepairTests.seed_discussion

    def complete_report(self):
        report = self.report()
        report["rule_contract"]["rules"][0]["supersedes"] = []
        report["rule_contract"]["checks"][0].update(executor=None, supersedes=[], change_reason=None,
            input_dependencies=None, preflight_spec=None, historical_sources=None, baseline_policy="block")
        report["local_check_input_reviews"] = []
        return report

    @contextlib.contextmanager
    def cli(self, replies, after=None):
        calls = []
        real_popen = server.subprocess.Popen

        def launch(command, *args, **kwargs):
            if command[0] != "/test/codex":
                return real_popen(command, *args, **kwargs)
            index = len(calls)
            calls.append(list(command))
            self.assertLess(index, len(replies), "Unexpected model investigation or repair")
            value = replies[index]
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            output = Path(command[command.index("-o") + 1])
            output.write_text(text, encoding="utf-8")
            if after:
                after(index)
            events = [{"type": "thread.started", "thread_id": "model-session-" + str(index)},
                      {"type": "item.completed", "item": {"type": "agent_message", "text": text}},
                      {"type": "turn.completed", "usage": {"output_tokens": 10}}]
            process = mock.Mock()
            process.stdout = iter(json.dumps(event) + "\n" for event in events)
            process.stderr = iter(())
            process.wait.return_value = 0
            return process

        with mock.patch.object(server, "CODEX_BIN", "/test/codex"), \
                mock.patch.object(server, "shared_memory_context", return_value=""), \
                mock.patch.object(server.codex_connections, "background_execution_options", return_value={
                    "structuredOutput": "prompt", "multiAgent": False}), \
                mock.patch.object(server, "codex_process_spec", side_effect=lambda command, **_: (command, {})), \
                mock.patch.object(server.subprocess, "Popen", side_effect=launch):
            yield calls

    def broken(self, report):
        return json.dumps(report, ensure_ascii=False) + "}"

    def followup(self, tid):
        server.continue_discussion_job(tid, {}, "", user_note="")

    def test_syntax_failure_repairs_once_without_reinvestigation_and_preserves_session(self):
        tid = self.seed_discussion()
        report = self.complete_report()
        raw = self.broken(report)
        with self.cli([raw, report]) as calls:
            self.followup(tid)
        self.assertEqual(len(calls), 2)
        repair = calls[1]
        self.assertIn("禁止重新全面调查", repair[-1])
        self.assertNotIn("先实际调用工具核对工作目录", repair[-1])
        self.assertNotIn("resume", repair)
        d = server.TASKS[tid]["discussion"]
        self.assertEqual(d["threadId"], "model-session-0")
        self.assertEqual(d["status"], "ready")
        self.assertEqual(d["reportRecovery"]["status"], "validated")
        receipt = json.loads(Path(d["reportRecovery"]["receiptPath"]).read_text())
        self.assertEqual(receipt["raw"], raw)
        self.assertFalse(server.TASKS[tid]["verification"]["approved"])

    def test_initial_discussion_uses_the_same_repair_and_full_publication_gates(self):
        tid = self.seed_discussion()
        task = server.TASKS[tid]
        task["discussion"].update(result=None, threadId=None, status="idle")
        task.pop("ruleContract", None)
        report = self.complete_report()
        with self.cli([self.broken(report), report]) as calls, \
                mock.patch.object(server, "apply_semantic_worktree_slug"), \
                mock.patch.object(server, "apply_semantic_document_paths"):
            server.initial_discussion_job(tid)
        self.assertEqual(len(calls), 2)
        self.assertEqual(task["discussion"]["status"], "ready")
        self.assertEqual(task["discussion"]["reportRecovery"]["status"], "validated")
        self.assertEqual(task["ruleContract"]["status"], "draft")
        self.assertFalse(task["verification"]["approved"])

    def test_failed_correction_cannot_trigger_manual_or_director_wholesale_retry(self):
        tid = self.seed_discussion()
        task = server.TASKS[tid]
        before = copy.deepcopy(task["discussion"]["result"])
        raw = self.broken(self.complete_report())
        with self.cli([raw, raw]) as calls:
            with self.assertRaises(server.WorkflowError) as error:
                self.followup(tid)
        task["discussion"].update(status="error", error=str(error.exception))
        task["discussion"]["generation"] = "another-worker-id"
        self.assertEqual(task["discussion"]["result"], before)
        self.assertEqual(len(calls), 2)
        with self.assertRaisesRegex(server.WorkflowError, "不会重新全量调查"):
            server.prepare_discussion_retry(tid)
        self.assertEqual(director_execution._retry_planning_format(
            server, task, "discuss", task["discussion"], lambda: True)[0], "blocked")
        task["source"]["text"] += "新增真实需求"
        self.assertFalse(controller.retry_block(server, task))

    def test_repair_cannot_change_business_decision_or_erase_existing_answers(self):
        tid = self.seed_discussion()
        task = server.TASKS[tid]
        task["discussion"]["messages"] = [{"role": "user", "answers": {"scope": "主线"}, "note": ""}]
        before = copy.deepcopy(task["discussion"]["result"])
        messages = copy.deepcopy(task["discussion"]["messages"])
        report = self.complete_report()
        changed = copy.deepcopy(report)
        changed["rule_contract"]["rules"][0]["expected_behavior"] = "库存不扣除。"
        with self.cli([self.broken(report), changed]):
            with self.assertRaisesRegex(ValueError, "原报告"):
                self.followup(tid)
        self.assertEqual(task["discussion"]["result"], before)
        self.assertEqual(task["discussion"]["messages"], messages)

    def test_source_change_or_cancel_during_repair_prevents_publication(self):
        for cancellation in (False, True):
            with self.subTest(cancellation=cancellation):
                tid = self.seed_discussion()
                task = server.TASKS[tid]
                before = copy.deepcopy(task["discussion"]["result"])
                report = self.complete_report()
                def changed(index):
                    if index == 1:
                        if cancellation:
                            server.CANCEL_REQUESTED.add(tid)
                        else:
                            task["source"]["text"] += "changed during repair"
                with self.cli([self.broken(report), report], after=changed):
                    with self.assertRaises(server.WorkflowError):
                        self.followup(tid)
                self.assertEqual(task["discussion"]["result"], before)
                server.CANCEL_REQUESTED.clear()

    def test_conflicting_duplicates_and_oversize_stop_without_second_model_call(self):
        for raw in ('{"ready_for_plan":false,"ready_for_plan":true}', "x" * (recovery.MAX_CONTENT_BYTES + 1)):
            with self.subTest(raw=raw[:80]):
                tid = self.seed_discussion()
                with self.cli([raw]) as calls:
                    with self.assertRaisesRegex(server.WorkflowError, "未自动重做"):
                        self.followup(tid)
                self.assertEqual(len(calls), 1)
                self.assertEqual(server.TASKS[tid]["discussion"]["reportRecovery"]["status"], "unrepairable")

    def test_directory_spelling_is_fixed_locally_but_file_and_unsafe_paths_stay_rejected(self):
        for path in ("Doc/", "README.md/", "../x", ".git/", "//"):
            with self.subTest(path=path):
                tid = self.seed_discussion()
                report = self.complete_report()
                report["rule_contract"]["checks"][0]["historical_sources"] = {
                    "revisions": ["task_start"], "paths": [path]}
                with self.cli([report]) as calls:
                    if path == "Doc/":
                        self.followup(tid)
                        self.assertEqual(server.TASKS[tid]["discussion"]["result"]["rule_contract"]["checks"][0]
                                         ["historical_sources"]["paths"], ["Doc"])
                    else:
                        with self.assertRaisesRegex(ValueError, r"rule_contract.checks\[0\].historical_sources.paths\[0\]"):
                            self.followup(tid)
                self.assertEqual(len(calls), 1)

    def test_contract_and_slug_failures_are_retained_without_repeating_investigation(self):
        for invalid in ("duplicate_check", "generic_slug"):
            with self.subTest(invalid=invalid):
                tid = self.seed_discussion()
                task = server.TASKS[tid]
                previous = copy.deepcopy(task["discussion"]["result"])
                report = self.complete_report()
                if invalid == "duplicate_check":
                    checks = report["rule_contract"]["checks"]
                    checks.append(copy.deepcopy(checks[0]))
                    expected = "检查 ID 与范围组合重复"
                else:
                    report["worktree_slug"] = "feature-task-update"
                    expected = "过于泛化"
                with self.cli([report]) as calls:
                    with self.assertRaisesRegex((ValueError, server.WorkflowError), expected) as caught:
                        self.followup(tid)
                self.assertEqual(len(calls), 1)
                task["discussion"].update(status="error", error=str(caught.exception))
                state = task["discussion"]["reportRecovery"]
                self.assertEqual(state["status"], "unrepairable")
                self.assertFalse(state["attempted"])
                receipt = json.loads(Path(state["receiptPath"]).read_text())
                self.assertEqual(json.loads(receipt["raw"]), report)
                self.assertFalse(receipt["repairable"])
                with self.assertRaisesRegex(server.WorkflowError, "不会重新全量调查"):
                    server.prepare_discussion_retry(tid)
                self.assertEqual(director_execution._retry_planning_format(
                    server, task, "discuss", task["discussion"], lambda: True)[0], "blocked")
                self.assertEqual(task["discussion"]["result"], previous)

    def test_unreadable_schema_receipt_preserves_report_and_blocks_wholesale_retry(self):
        tid = self.seed_discussion()
        raw = self.broken(self.complete_report())
        with self.cli([raw]) as calls, mock.patch.object(
                controller, "_schema", side_effect=OSError("schema receipt unreadable")):
            with self.assertRaisesRegex(server.WorkflowError, "有效 Schema 无法读取"):
                self.followup(tid)
        self.assertEqual(len(calls), 1)
        task = server.TASKS[tid]
        state = task["discussion"]["reportRecovery"]
        self.assertEqual(state["status"], "unrepairable")
        receipt = json.loads(Path(state["receiptPath"]).read_text())
        self.assertEqual(receipt["raw"], raw)
        self.assertIn("unreadable", receipt["schemaError"])
        self.assertTrue(controller.retry_block(server, task))


if __name__ == "__main__":
    unittest.main()
