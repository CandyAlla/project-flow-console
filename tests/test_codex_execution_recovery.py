from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import unittest
from unittest import mock

from knowledge_usage_schema import schema_for_usage
from task_rules import schema_for_rules
import test_controller as controller_helpers


server = controller_helpers.server


class CodexExecutionRecoveryTests(unittest.TestCase):
    # Reuse fixtures without inheriting ControllerTests and rediscovering its tests.
    def setUp(self):
        controller_helpers.ControllerTests.setUp(self)
        # Runner tests must not import the developer's repository knowledge or
        # let their Codex-only Popen fake intercept Git used to discover it.
        memory = mock.patch.object(server, "shared_memory_context", return_value="")
        memory.start()
        self.addCleanup(memory.stop)
        # Keep the CLI fake local to server.Popen. Checkpoint discovery runs real
        # read-only Git commands via subprocess.run in the isolated fixture.
        import types
        runner = mock.patch.object(server, "subprocess", types.SimpleNamespace(**vars(server.subprocess)))
        runner.start()
        self.addCleanup(runner.stop)
    tearDown = controller_helpers.ControllerTests.tearDown
    seed_execution_task = controller_helpers.ControllerTests.seed_execution_task
    quick_result = controller_helpers.ControllerTests.quick_result

    def payload(self, slot: str = "execution") -> dict:
        if slot == "review":
            return {
                "verdict": "pass", "summary": "Checked the current files",
                "findings": [], "verification_gaps": [],
            }
        payload = controller_helpers.ControllerTests.app_server_result(self)
        payload["collaboration"] = None
        case = {
            "title": "Verify logs", "required": True, "priority": "P0",
            "precondition": "Open an isolated test save", "steps": ["Enter a level"],
            "expected": "One result log", "log_filters": ["OpeningScore"],
            "expected_logs": ["finished"], "failure_signals": ["missing log"],
        }
        payload["manual_cases"] = [copy.deepcopy(case) for _ in range(3)]
        payload["acceptance_logs"] = [{
            "name": "Opening result", "source": "device", "filter": "OpeningScore",
            "trigger": "Enter a level", "expected": "finished", "failure_signals": ["missing log"],
        }]
        return payload

    def run_result(
        self, task_id: str, *, slot: str | None = "execution", text: str | None = None,
        items: list[dict] | None = None, structured_output: str = "schema",
        multi_agent: bool = True, schema_slot: str | None = None,
        expected_mode: str | None = None, message_text: str | None = None,
    ):
        output = self.root / "result.json"
        report_slot = schema_slot or slot or "execution"
        schema = server.SCHEMA_ROOT / f"{report_slot}.schema.json"
        content = text if text is not None else json.dumps(self.payload(report_slot), ensure_ascii=False)
        command = [
            "/test/codex", "-c", 'model="existing-model"', "exec", "--json",
            "--output-schema", str(schema), "-o", str(output), "Check the current worktree.",
        ]
        original_command = list(command)
        environment = {"CODEX_HOME": "/test/existing-connection", "PATH": "/test/bin"}
        if items is None:
            items = [{"type": "item.completed", "item": {
                "type": "command_execution", "command": "git diff --check", "exit_code": 0,
            }}]
        events = [
            {"type": "thread.started", "thread_id": "fresh-test-thread"},
            *items,
            {"type": "item.completed", "item": {
                "type": "agent_message", "text": content if message_text is None else message_text,
            }},
            {"type": "turn.completed", "usage": {"output_tokens": 100}},
        ]
        process = mock.Mock()
        process.stdout = iter(json.dumps(event) + "\n" for event in events)
        process.stderr = iter(())
        process.wait.return_value = 0

        def launch(*_args, **_kwargs):
            # run_codex_structured removes stale results before starting the CLI.
            output.write_text(content, encoding="utf-8")
            return process

        with mock.patch.object(server, "CODEX_BIN", "/test/codex"), \
                mock.patch.object(server.codex_connections, "background_execution_options", return_value={
                    "structuredOutput": structured_output, "multiAgent": multi_agent,
                }) as options, \
                mock.patch.object(server.codex_connections, "resolve", side_effect=lambda cmd, **_kw: (cmd, environment)) as resolve, \
                mock.patch.object(server.subprocess, "Popen", side_effect=launch) as popen:
            result = server.run_codex_structured(task_id, "execution", command, self.repo, output, slot)

        self.assertEqual(command, original_command)
        resolved_command = resolve.call_args.args[0]
        options.assert_called_once_with(mode=expected_mode)
        resolve.assert_called_once_with(resolved_command, mode=expected_mode, desktop=False)
        self.assertEqual(popen.call_args.args[0], resolved_command)
        self.assertEqual(popen.call_args.kwargs["env"], environment)
        self.assertEqual(popen.call_args.kwargs["cwd"], self.repo)
        return result, resolved_command, original_command

    def configure_background_connections(self) -> bytes:
        settings = {
            "version": 2, "backgroundConnection": "api",
            "connections": {
                "api": {
                    "label": "NewAPI", "home": str(self.repo), "config": {},
                    "structuredOutput": "prompt", "multiAgent": False,
                },
                "account": {"label": "ChatGPT", "home": str(self.repo), "config": {}},
            },
        }
        server.codex_connections.SETTINGS_PATH.write_text(json.dumps(settings), encoding="utf-8")
        return server.codex_connections.SETTINGS_PATH.read_bytes()

    def test_prompt_compatibility_embeds_schema_without_changing_connection(self) -> None:
        task_id = self.seed_execution_task()
        result, command, original = self.run_result(
            task_id, structured_output="prompt", multi_agent=False,
        )
        self.assertEqual(result, (self.payload(), "fresh-test-thread"))
        self.assertNotIn("--output-schema", command)
        self.assertEqual(command[1:3], ["--disable", "multi_agent"])
        self.assertIn('model="existing-model"', command)
        self.assertIn(original[-1], command[-1])
        expected_schema = json.loads((server.SCHEMA_ROOT / "execution.schema.json").read_text())
        expected_schema = server.manual_case_output_schema(expected_schema, server.get_task_state_copy(task_id))
        expected_schema = schema_for_rules(schema_for_usage(expected_schema, False), enabled=False)
        expected_schema = server.collaboration_report.schema_for_report(expected_schema)
        self.assertIn(json.dumps(expected_schema, ensure_ascii=False, separators=(",", ":")), command[-1])

    def test_schema_mode_preserves_original_cli_arguments(self) -> None:
        task_id = self.seed_execution_task()
        result, command, original = self.run_result(task_id)
        self.assertEqual(result, (self.payload(), "fresh-test-thread"))
        schema_index = original.index("--output-schema") + 1
        # A request-local native-strict schema replaces the legacy-compatible
        # source schema; all other CLI options and the user's prompt survive.
        self.assertEqual(command[:schema_index], original[:schema_index])
        self.assertEqual(command[schema_index + 1:-1], original[schema_index + 1:-1])
        self.assertIn(original[-1], command[-1])
        effective = json.loads(Path(command[schema_index]).read_text())
        source = json.loads(Path(original[schema_index]).read_text())
        source = server.manual_case_output_schema(source, server.get_task_state_copy(task_id))
        self.assertNotIn("platforms", effective["properties"]["manual_cases"]["items"]["properties"])
        self.assertEqual(effective, server.collaboration_report.schema_for_report(
            schema_for_rules(schema_for_usage(source, False), enabled=False)))
        self.assertNotIn("knowledge_usage", effective["properties"])
        self.assertNotIn("case_id", effective["properties"]["manual_cases"]["items"]["properties"])
        self.assertNotIn("--disable", command)

    def test_task_connection_override_applies_to_execution_and_review(self) -> None:
        for slot in ("execution", "review"):
            with self.subTest(slot=slot):
                task_id = self.seed_execution_task()
                server.TASKS[task_id]["execution"]["connectionMode"] = "account"
                result, _, _ = self.run_result(task_id, slot=slot, expected_mode="account")
                self.assertEqual(result, (self.payload(slot), "fresh-test-thread"))
                self.assertEqual(
                    server.get_task_copy(task_id)["execution"]["lastCodexRun"]["connectionMode"], "account",
                )

    def test_other_session_slots_ignore_execution_connection_override(self) -> None:
        for slot in ("ask", "discussion", None):
            with self.subTest(slot=slot):
                task_id = self.seed_execution_task()
                server.TASKS[task_id]["execution"]["connectionMode"] = "account"
                result, _, _ = self.run_result(task_id, slot=slot, schema_slot="review", expected_mode=None)
                self.assertEqual(result, (self.payload("review"), "fresh-test-thread"))

    def test_selecting_account_resets_background_sessions_and_preserves_other_sessions(self) -> None:
        before_settings = self.configure_background_connections()
        before_environment = dict(os.environ)
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task["sessions"] = {slot: f"old-{slot}" for slot in task["sessions"]}
        other_sessions = {
            slot: thread for slot, thread in task["sessions"].items()
            if slot not in {"execution", "review", "app"}
        }
        task["app"].update({"threadId": "old-app", "turnId": "old-turn", "deepLink": "codex://threads/old-app"})
        task["execution"].update({
            "threadId": "old-execution", "reviewThreadId": "old-review",
            "taskChangedFiles": ["feature.cs"], "feedback": "搜索log，啥也没有",
        })
        (self.repo / "feature.cs").write_text("preserve existing implementation\n")

        with mock.patch.object(server, "CODEX_BIN", "/test/codex"):
            server.prepare_execution_request(task_id, False, connection_mode="account")

        task = server.get_task_copy(task_id)
        execution = task["execution"]
        self.assertEqual(execution["connectionMode"], "account")
        for slot, field, previous_field in (
            ("execution", "threadId", "previousThreadId"),
            ("review", "reviewThreadId", "previousReviewThreadId"),
        ):
            self.assertIsNone(task["sessions"][slot])
            self.assertIsNone(execution[field])
            self.assertEqual(execution[previous_field], f"old-{slot}")
        self.assertIsNone(task["sessions"]["app"])
        self.assertIsNone(task["app"]["threadId"])
        self.assertIsNone(task["app"]["turnId"])
        self.assertEqual(task["app"]["previousThreadId"], "old-app")
        self.assertEqual(task["app"]["deepLink"], "")
        self.assertEqual({slot: task["sessions"][slot] for slot in other_sessions}, other_sessions)
        self.assertEqual(execution["taskChangedFiles"], ["feature.cs"])
        self.assertEqual(execution["feedback"], "搜索log，啥也没有")
        self.assertEqual((self.repo / "feature.cs").read_text(), "preserve existing implementation\n")
        self.assertEqual(server.codex_connections.SETTINGS_PATH.read_bytes(), before_settings)
        self.assertEqual(server.codex_connections.background_connection()["id"], "api")
        self.assertEqual(dict(os.environ), before_environment)

    def test_unknown_task_connection_is_rejected_without_mutating_task(self) -> None:
        before_settings = self.configure_background_connections()
        task_id = self.seed_execution_task()
        before_task = server.get_task_copy(task_id)
        with self.assertRaises((server.WorkflowError, server.codex_connections.ConnectionError)):
            server.prepare_execution_request(task_id, False, connection_mode="unknown-connection")
        self.assertEqual(server.get_task_copy(task_id), before_task)
        self.assertEqual(server.codex_connections.SETTINGS_PATH.read_bytes(), before_settings)

    def test_active_execution_rejects_connection_change_without_mutating_task(self) -> None:
        before_settings = self.configure_background_connections()
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task.update({"activeJob": "execution", "jobState": "running"})
        task["sessions"].update({"execution": "running-execution", "review": "saved-review"})
        task["execution"].update({
            "status": "running", "phase": "implementation", "threadId": "running-execution",
            "reviewThreadId": "saved-review", "taskChangedFiles": ["feature.cs"],
            "feedback": "搜索log，啥也没有",
        })
        before_task = server.get_task_copy(task_id)
        with mock.patch.object(server, "CODEX_BIN", "/test/codex"), \
                mock.patch.object(server, "save_task_locked") as save_task, \
                self.assertRaisesRegex(server.WorkflowError, "任务正在执行"):
            server.prepare_execution_request(task_id, False, connection_mode="account")

        self.assertEqual(server.get_task_copy(task_id), before_task)
        self.assertEqual(server.codex_connections.SETTINGS_PATH.read_bytes(), before_settings)
        save_task.assert_not_called()

    def test_fast_mode_preserves_explicit_or_saved_task_connection_override(self) -> None:
        before_settings = self.configure_background_connections()
        for explicit in (True, False):
            with self.subTest(explicit=explicit):
                task_id = self.seed_execution_task()
                if not explicit:
                    server.TASKS[task_id]["execution"]["connectionMode"] = "account"
                with mock.patch.object(server, "CODEX_BIN", "/test/codex"):
                    server.prepare_execution_request(
                        task_id, False, flow_mode="fast", connection_mode="account" if explicit else None,
                    )
                execution = server.get_task_copy(task_id)["execution"]
                self.assertEqual(execution["connectionMode"], "account")
                self.assertEqual(execution["flowMode"], "fast")
                self.assertEqual(execution["transport"], "app-server")
                self.assertEqual(server.codex_connections.SETTINGS_PATH.read_bytes(), before_settings)
                self.assertEqual(server.codex_connections.background_connection()["id"], "api")

    def test_fast_bugfix_preserves_task_connection_without_changing_global_default(self) -> None:
        before_settings = self.configure_background_connections()
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task["execution"].update({"connectionMode": "account", "taskChangedFiles": ["feature.cs"]})
        task["git"].update({"committed": True, "commitId": task["git"]["head"]})
        head_before = task["git"]["head"]
        image_payload = controller_helpers.ControllerTests.feedback_image_payload(self)
        prompt = server.prepare_bugfix_request(
            task_id, "Missing logs", task["git"]["digest"], [image_payload], execution_mode="fast",
        )

        task = server.get_task_copy(task_id)
        self.assertEqual(task["execution"]["connectionMode"], "account")
        self.assertEqual(task["execution"]["flowMode"], "fast")
        self.assertEqual(task["execution"]["transport"], "app-server")
        self.assertEqual(task["bugfix"]["executionMode"], "fast")
        self.assertEqual(task["bugfix"]["status"], "running")
        self.assertEqual(task["stage"], "bugfix")
        self.assertEqual(len(task["bugfix"]["attachments"]), 1)
        self.assertIn("Missing logs", prompt)
        self.assertEqual(server.git_status(self.repo)["head"], head_before)
        self.assertEqual(server.codex_connections.SETTINGS_PATH.read_bytes(), before_settings)
        self.assertEqual(server.codex_connections.background_connection()["id"], "api")

    def test_valid_execution_and_review_reports_require_completed_tools(self) -> None:
        for slot in ("execution", "review"):
            with self.subTest(slot=slot):
                task_id = self.seed_execution_task()
                with self.assertRaisesRegex(server.WorkflowError, "没有命令执行"):
                    self.run_result(task_id, slot=slot, items=[])
                record = server.get_task_copy(task_id)["execution"]["lastCodexRun"]
                self.assertEqual(record["toolCompletions"], 0)
                self.assertEqual(record["sessionSlot"], slot)
                flag = "requiresFreshSession" if slot == "execution" else "requiresFreshReviewSession"
                self.assertTrue(server.get_task_copy(task_id)["execution"][flag])

    def test_started_command_does_not_count_as_completed_tool(self) -> None:
        task_id = self.seed_execution_task()
        with self.assertRaisesRegex(server.WorkflowError, "没有命令执行"):
            self.run_result(task_id, items=[{
                "type": "item.started", "item": {"type": "command_execution", "command": "git diff"},
            }])
        self.assertTrue(server.get_task_copy(task_id)["execution"]["requiresFreshSession"])

    def test_completed_command_file_change_mcp_or_collaboration_allows_a_valid_report(self) -> None:
        for slot in ("execution", "review"):
            for item_type in ("command_execution", "file_change", "mcp_tool_call", "collab_tool_call"):
                with self.subTest(slot=slot, item_type=item_type):
                    task_id = self.seed_execution_task()
                    server.TASKS[task_id]["execution"].update({
                        "requiresFreshSession": True, "requiresFreshReviewSession": True,
                    })
                    result, _, _ = self.run_result(task_id, slot=slot, items=[{
                        "type": "item.completed", "item": {"type": item_type, "status": "completed"},
                    }])
                    self.assertEqual(result, (self.payload(slot), "fresh-test-thread"))
                    execution = server.get_task_copy(task_id)["execution"]
                    self.assertEqual(execution["lastCodexRun"]["toolCompletions"], 1)
                    cleared = "requiresFreshSession" if slot == "execution" else "requiresFreshReviewSession"
                    preserved = "requiresFreshReviewSession" if slot == "execution" else "requiresFreshSession"
                    self.assertNotIn(cleared, execution)
                    self.assertTrue(execution[preserved])

    def test_failed_or_incomplete_collaboration_does_not_count_as_tool_activity(self) -> None:
        for status in ("failed", "in_progress", None):
            with self.subTest(status=status):
                task_id = self.seed_execution_task()
                item = {"type": "collab_tool_call"}
                if status is not None:
                    item["status"] = status
                with self.assertRaisesRegex(server.WorkflowError, "没有命令执行"):
                    self.run_result(task_id, items=[{"type": "item.completed", "item": item}])
                execution = server.get_task_copy(task_id)["execution"]
                self.assertEqual(execution["lastCodexRun"]["toolCompletions"], 0)
                self.assertTrue(execution["requiresFreshSession"])

    def test_missing_required_field_is_rejected_in_both_output_modes(self) -> None:
        for mode in ("schema", "prompt"):
            with self.subTest(mode=mode):
                task_id = self.seed_execution_task()
                payload = self.payload()
                del payload["summary"]
                with self.assertRaisesRegex(server.WorkflowError, "必填"):
                    self.run_result(task_id, text=json.dumps(payload), structured_output=mode)
                self.assertTrue(server.get_task_copy(task_id)["execution"]["requiresFreshSession"])

    def test_multiple_json_reports_are_rejected_and_require_fresh_session(self) -> None:
        task_id = self.seed_execution_task()
        text = json.dumps(self.payload()) + "\n" + json.dumps(self.payload())
        with self.assertRaisesRegex(server.WorkflowError, "结构化结果校验失败"):
            self.run_result(task_id, text=text)
        self.assertTrue(server.get_task_copy(task_id)["execution"]["requiresFreshSession"])

    def test_invalid_review_format_requires_a_fresh_review_session(self) -> None:
        task_id = self.seed_execution_task()
        text = json.dumps(self.payload("review")) + "\n" + json.dumps(self.payload("review"))
        with self.assertRaisesRegex(server.WorkflowError, "结构化结果校验失败|局部报告恢复未通过"):
            self.run_result(task_id, slot="review", text=text)
        execution = server.get_task_copy(task_id)["execution"]
        self.assertTrue(execution["requiresFreshReviewSession"])
        self.assertNotIn("requiresFreshSession", execution)

    def test_review_retry_uses_fresh_session_even_when_input_digest_matches(self) -> None:
        task_id = self.seed_execution_task()
        implementation = self.payload()
        (self.repo / "feature.cs").write_text("class Feature {}\n", encoding="utf-8")
        completed_snapshot = server.worktree_change_snapshot(self.repo)
        task = server.TASKS[task_id]
        task["sessions"].update({"execution": "saved-implementation", "review": "invalid-review"})
        status = server.git_status(self.repo)
        task["execution"].update({
            "status": "error", "phase": "review", "threadId": "saved-implementation",
            "reviewThreadId": "invalid-review", "reviewInputDigest": status["digest"],
            "requiresFreshReviewSession": True, "result": implementation,
            "error": "Codex 结构化结果校验失败", "taskChangedFiles": ["feature.cs"],
            "taskChangedFileFingerprints": completed_snapshot,
        })
        with mock.patch.object(server, "run_implementation") as run_implementation, \
                mock.patch.object(server, "run_review", return_value=self.payload("review")) as run_review, \
                mock.patch.object(server, "git_status", return_value=status):
            server.execution_job(task_id, "", retry_review_only=True)

        run_implementation.assert_not_called()
        self.assertIsNone(run_review.call_args.kwargs["resume_thread"])
        task = server.get_task_copy(task_id)
        saved = task["execution"]["result"]
        self.assertEqual({k: saved[k] for k in implementation if k != "manual_cases"},
                         {k: v for k, v in implementation.items() if k != "manual_cases"})
        for case in implementation["manual_cases"]:
            self.assertIn(case, saved["manual_cases"])
        self.assertEqual(task["execution"]["taskChangedFiles"], ["feature.cs"])
        self.assertEqual(task["sessions"]["execution"], "saved-implementation")
        self.assertEqual(task["stage"], "verify")

    def test_invalid_results_reset_session_but_preserve_worktree_and_changes(self) -> None:
        for error, flag in (
            ("Codex 输出文件未返回有效 JSON；当前执行方式可能未遵循 output schema。", False),
            ("Codex 结构化结果为空。", False),
            ("Codex 本轮没有命令执行记录。", True),
        ):
            with self.subTest(error=error, flag=flag):
                task_id = self.seed_execution_task()
                task = server.TASKS[task_id]
                task["sessions"].update({"execution": "old-thread", "review": "review-thread"})
                task["execution"].update({
                    "status": "error", "phase": "implementation", "error": error,
                    "threadId": "old-thread", "taskChangedFiles": ["feature.cs"],
                    "requiresFreshSession": flag,
                    "feedback": "搜索log，啥也没有", "mode": "acceptance_fix",
                })
                (self.repo / "feature.cs").write_text("preserve existing implementation\n")
                original_worktree = copy.deepcopy(task["worktree"])

                server.prepare_execution_request(task_id, False)

                task = server.get_task_copy(task_id)
                self.assertIsNone(task["sessions"]["execution"])
                self.assertIsNone(task["execution"]["threadId"])
                self.assertEqual(task["execution"]["previousThreadId"], "old-thread")
                self.assertEqual(task["execution"]["taskChangedFiles"], ["feature.cs"])
                self.assertEqual(task["execution"]["feedback"], "搜索log，啥也没有")
                self.assertEqual(task["execution"]["mode"], "acceptance_fix")
                self.assertEqual(task["sessions"]["review"], "review-thread")
                self.assertEqual(task["worktree"], original_worktree)
                self.assertEqual((self.repo / "feature.cs").read_text(), "preserve existing implementation\n")
                self.assertTrue(any("重新核对事实" in item["message"] for item in task["events"]))

    def test_ordinary_network_error_preserves_the_resumable_session(self) -> None:
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task["sessions"]["execution"] = "network-interrupted-thread"
        task["execution"].update({
            "status": "error", "phase": "implementation", "threadId": "network-interrupted-thread",
            "error": "stream disconnected before completion", "taskChangedFiles": ["feature.cs"],
        })

        server.prepare_execution_request(task_id, False)

        task = server.get_task_copy(task_id)
        self.assertEqual(task["sessions"]["execution"], "network-interrupted-thread")
        self.assertEqual(task["execution"]["threadId"], "network-interrupted-thread")
        self.assertEqual(task["execution"]["taskChangedFiles"], ["feature.cs"])
        self.assertNotIn("previousThreadId", task["execution"])


if __name__ == "__main__":
    unittest.main()
