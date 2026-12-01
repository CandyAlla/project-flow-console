from __future__ import annotations

import copy
from datetime import datetime
import json
import unittest
from unittest import mock

import test_codex_execution_recovery as transport_helpers


server = transport_helpers.server


class BlockerRecoveryTransportTests(unittest.TestCase):
    # Borrow only fixture/helper methods, not the other suite's test methods.
    tearDown = transport_helpers.CodexExecutionRecoveryTests.tearDown
    seed_execution_task = transport_helpers.CodexExecutionRecoveryTests.seed_execution_task
    run_result = transport_helpers.CodexExecutionRecoveryTests.run_result
    configure_background_connections = transport_helpers.CodexExecutionRecoveryTests.configure_background_connections

    def setUp(self):
        transport_helpers.CodexExecutionRecoveryTests.setUp(self)
        # CLI Popen is mocked below. Keep unrelated repository recall from
        # routing Git subprocesses through that fake Codex process.
        recall = mock.patch.object(server, "shared_memory_context", return_value="")
        recall.start()
        self.addCleanup(recall.stop)

    def payload(self, slot="blocker-recheck"):
        return {"can_continue": True, "summary": "依赖已经可定位，继续消费侧集成", "verification": None, "checks": [
            {"id": "EC-18", "status": "actionable", "finding": "上游已有实现，消费侧还未接入",
             "title": "消费侧还没接入", "plain_finding": "上游已经可供使用，本任务这边还需要接入。",
             "evidence": ["/producer/DynamicReward.cs:18"], "next_action": "仅在消费侧完成已批准的接入"},
        ]}

    def seed_recheck(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task["sessions"].update({"execution": "implementation-thread", "review": "review-thread", "ask": "ask-thread"})
        task["execution"].update({
            "phase": "blocker_recheck", "connectionMode": "account", "threadId": "implementation-thread",
            "reviewThreadId": "review-thread", "requiresFreshSession": True, "requiresFreshReviewSession": True,
            "lastCodexRun": {"sessionSlot": "execution", "threadId": "implementation-thread", "toolCompletions": 7},
            "blockerRecheck": {"status": "running", "baseline": {"head": "abc", "code_digest": "123"},
                               "blockers": [{"id": "EC-18"}]},
        })
        return task_id, copy.deepcopy(task["execution"])

    def assert_implementation_records_preserved(self, task_id, before):
        current = server.get_task_copy(task_id)
        execution = current["execution"]
        for key in ("lastCodexRun", "threadId", "reviewThreadId", "requiresFreshSession", "requiresFreshReviewSession"):
            self.assertEqual(execution[key], before[key])
        self.assertEqual(current["sessions"]["execution"], "implementation-thread")
        self.assertEqual(current["sessions"]["review"], "review-thread")
        self.assertEqual(current["sessions"]["ask"], "ask-thread")
        self.assertEqual(current["sessions"]["blockerRecheck"], "fresh-test-thread")
        self.assertEqual(execution["blockerRecheck"]["baseline"], before["blockerRecheck"]["baseline"])
        return execution["blockerRecheck"]["run"]

    def test_recheck_rejects_report_without_completed_tools_and_preserves_original_run(self):
        for items in ([], [{"type": "item.started", "item": {"type": "command_execution", "command": "git status"}}]):
            with self.subTest(items=items):
                task_id, before = self.seed_recheck()
                with self.assertRaisesRegex(server.WorkflowError, "没有命令执行"):
                    self.run_result(task_id, slot="blockerRecheck", schema_slot="blocker-recheck-v2", items=items,
                                    expected_mode="account")
                record = self.assert_implementation_records_preserved(task_id, before)
                self.assertEqual(record["sessionSlot"], "blockerRecheck")
                self.assertEqual(record["toolCompletions"], 0)
                self.assertEqual(record["connectionMode"], "account")

    def test_completed_tool_passes_in_both_output_modes_with_task_connection_and_separate_metadata(self):
        settings_before = self.configure_background_connections()
        for output_mode in ("schema", "prompt"):
            with self.subTest(output_mode=output_mode):
                task_id, before = self.seed_recheck()
                result, command, _ = self.run_result(
                    task_id, slot="blockerRecheck", schema_slot="blocker-recheck-v2", expected_mode="account",
                    structured_output=output_mode, multi_agent=False,
                    items=[{"type": "item.completed", "item": {
                        "type": "command_execution", "command": "git status --short", "exit_code": 0,
                    }}],
                )
                self.assertEqual(result, (self.payload(), "fresh-test-thread"))
                record = self.assert_implementation_records_preserved(task_id, before)
                self.assertEqual(record["sessionSlot"], "blockerRecheck")
                self.assertEqual(record["toolCompletions"], 1)
                self.assertEqual(record["commandExecutions"], [{"command": "git status --short", "exitCode": 0}])
                self.assertEqual(record["connectionMode"], "account")
                self.assertEqual(record["structuredOutput"], output_mode)
                self.assertEqual(record["threadId"], "fresh-test-thread")
                self.assertEqual("--output-schema" in command, output_mode == "schema")
                self.assertNotIn("resume", command)
                self.assertEqual(server.codex_connections.SETTINGS_PATH.read_bytes(), settings_before)
                self.assertEqual(server.codex_connections.background_connection()["id"], "api")

    def test_worker_persists_sleep_and_cli_reconnect_as_one_exclusion(self):
        task_id, _ = self.seed_recheck()
        usage = server.knowledge_usage
        def stamp(seconds):
            return f"2026-11-27T10:00:{seconds:02d}+00:00"

        saved = server.save_task_locked
        def save_at_reconnect(task):
            timing = ((task.get("knowledgeUsage") or {}).get("runs") or [{}])[-1].get("timing", {})
            if timing.get("reconnectingAt"):
                clock["now"] = stamp(12)
            saved(task)

        clock = {"now": stamp(0)}
        def run():
            self.run_result(task_id, slot="blockerRecheck", schema_slot="blocker-recheck-v2",
                            expected_mode="account", items=[
                                {"type": "item.completed", "item": {"type": "command_execution", "exit_code": 0}},
                                {"type": "error", "message": "Reconnecting... 1/5 (stream disconnected before completion: stream closed before response.completed)"},
                            ])
        sleep = [{"kind": "host_sleep_ms", "source": "macos_power_log",
                  "startedAt": stamp(8), "endedAt": stamp(14)}]
        with (
            mock.patch.object(usage, "_now", side_effect=lambda: clock["now"]),
            mock.patch.object(server, "save_task_locked", side_effect=save_at_reconnect),
            mock.patch.object(usage, "observed_host_sleep", return_value=sleep) as observe,
            mock.patch.object(server, "datetime") as real_time,
        ):
            real_time.now.return_value = datetime.fromisoformat(stamp(20))
            server.launch_job(task_id, "ask", run)
            thread = server.ACTIVE_THREADS.get(task_id)
            if thread:
                thread.join(timeout=20)
                self.assertFalse(thread.is_alive())
        observe.assert_called_once()
        task = server.get_task_state_copy(task_id)
        self.assertEqual(task["execution"]["blockerRecheck"]["run"]["sessionSlot"], "blockerRecheck")
        timing = task["knowledgeUsage"]["runs"][-1]["timing"]
        self.assertEqual(timing["observedExclusions"], {"disconnect_ms": 12000, "host_sleep_ms": 4000})
        self.assertEqual(timing["excludedMs"], 12000)
        self.assertEqual(timing["netSegments"]["active_call_ms"], 0)
        self.assertEqual(task["runtimeObservability"]["history"][-1]["excludedMs"], 14000)

    def test_missing_routing_flag_keeps_complete_report_and_raw_output(self):
        for status, can_continue in (("actionable", True), ("open", False)):
            with self.subTest(status=status):
                task_id, before = self.seed_recheck()
                raw = self.payload()
                raw["checks"][0]["status"] = status
                del raw["can_continue"]
                result, _, _ = self.run_result(
                    task_id, slot="blockerRecheck", schema_slot="blocker-recheck-v2", expected_mode="account",
                    text=json.dumps(raw),
                )
                self.assertEqual(result[0], {**raw, "can_continue": can_continue})
                self.assertEqual(json.loads((self.root / "result.json").read_text()), raw)
                self.assert_implementation_records_preserved(task_id, before)

    def test_missing_routing_flag_cannot_recover_a_missing_or_uncovered_list(self):
        for checks in (None, [], [{"id": "EC-18", "status": "resolved"}]):
            with self.subTest(checks=checks):
                task_id, _ = self.seed_recheck()
                raw = self.payload()
                del raw["can_continue"]
                if checks is None:
                    del raw["checks"]
                else:
                    raw["checks"] = checks
                with self.assertRaisesRegex(server.WorkflowError, "结构化结果校验失败"):
                    self.run_result(task_id, slot="blockerRecheck", schema_slot="blocker-recheck-v2",
                                    expected_mode="account", text=json.dumps(raw))

    def test_recovered_negative_alternative_is_retained_instead_of_adopting_the_positive_file(self):
        task_id, _ = self.seed_recheck()
        positive = self.payload()
        positive["checks"][0]["status"] = "resolved"
        negative = self.payload()
        negative["checks"][0]["status"] = "open"
        del negative["can_continue"]
        with self.assertRaisesRegex(server.WorkflowError, "负面发现") as error:
            self.run_result(task_id, slot="blockerRecheck", schema_slot="blocker-recheck-v2",
                            expected_mode="account", text=json.dumps(positive), message_text=json.dumps(negative))
        candidates = error.exception.candidate_reports
        self.assertTrue(any(candidate["report"] == negative for candidate in candidates))


if __name__ == "__main__":
    unittest.main()
