from __future__ import annotations

import json
from pathlib import Path
import unittest
from unittest import mock

from knowledge_usage_schema import schema_for_usage
import test_controller as controller_helpers


server = controller_helpers.server


class FakeAppClient:
    process = None

    def __init__(self, events: list[dict], *, mode: str = "api") -> None:
        self.events = events
        self.connection_mode = mode
        self.listener = None
        self.turn_params = None
        self.closed = False
        self.interrupted = False

    def add_listener(self, _thread_id, listener):
        self.listener = listener

    def remove_listener(self, _thread_id, _listener):
        self.listener = None

    def request(self, method, params, timeout=30):
        if method != "turn/start":
            return {}
        self.turn_params = params
        for event in self.events:
            self.listener.put(event)
        return {"turn": {"id": "current-turn"}}

    def interrupt(self, _thread_id, _turn_id):
        self.interrupted = True

    def close(self):
        self.closed = True


class AppServerOutputRecoveryTests(unittest.TestCase):
    # Reuse setup helpers without collecting all ControllerTests again.
    def setUp(self):
        controller_helpers.ControllerTests.setUp(self)
        # Account selection/output validation is independent of local knowledge.
        memory = mock.patch.object(server, "shared_memory_context", return_value="")
        memory.start()
        self.addCleanup(memory.stop)
    tearDown = controller_helpers.ControllerTests.tearDown
    seed_execution_task = controller_helpers.ControllerTests.seed_execution_task
    quick_result = controller_helpers.ControllerTests.quick_result
    def payload(self):
        return {**controller_helpers.ControllerTests.app_server_result(self), "collaboration": None}

    def configure_connections(self) -> bytes:
        settings = {
            "version": 2, "backgroundConnection": "api",
            "connections": {
                "api": {"home": str(self.repo), "structuredOutput": "prompt", "multiAgent": False},
                "account": {"home": str(self.repo), "structuredOutput": "schema", "multiAgent": True},
            },
        }
        server.codex_connections.SETTINGS_PATH.write_text(json.dumps(settings), encoding="utf-8")
        return server.codex_connections.SETTINGS_PATH.read_bytes()

    def seed_app(self) -> str:
        self.configure_connections()
        task_id = self.seed_execution_task()
        with server.mutate_task(task_id) as task:
            task["sessions"]["app"] = "current-thread"
            task["app"].update({"status": "ready", "threadId": "current-thread", "connectionMode": "api"})
            task["execution"].update({"flowMode": "fast", "transport": "app-server", "phase": "implementation"})
        return task_id

    def item(self, item: dict, *, turn: str | None = "current-turn", thread: str = "current-thread") -> dict:
        params = {"threadId": thread, "item": item}
        if turn is not None:
            params["turnId"] = turn
        return {"method": "item/completed", "params": params}

    def command(self, **kwargs) -> dict:
        return self.item({"type": "commandExecution", "command": "git diff --check", "exitCode": 0}, **kwargs)

    def message(self, text: str, **kwargs) -> dict:
        return self.item({"type": "agentMessage", "text": text}, **kwargs)

    def completion(self) -> dict:
        return {"method": "turn/completed", "params": {
            "threadId": "current-thread", "turn": {"id": "current-turn", "status": "completed"},
        }}

    def run_result(self, task_id: str, events: list[dict], *, mode: str = "api"):
        client = FakeAppClient(events, mode=mode)
        self.last_client = client
        with mock.patch.object(server, "CODEX_BIN", "/test/codex"), \
                mock.patch.object(server, "_ensure_task_app_thread", return_value=server.get_task_copy(task_id)), \
                mock.patch.object(server, "AppServerClient", return_value=client) as create:
            result = server.run_app_server_structured(
                task_id, "execution", "Inspect the current worktree.", self.repo,
                server.SCHEMA_ROOT / "execution.schema.json", timeout_seconds=1,
                timeout_label="快速执行", allow_docs_root=False,
            )
        create.assert_called_once_with("/test/codex", connection_mode=mode)
        self.assertTrue(client.closed)
        self.assertIsNone(client.listener)
        return result, client.turn_params

    def test_prompt_mode_uses_selected_connection_and_persists_raw_diagnostics(self) -> None:
        task_id = self.seed_app()
        before = server.codex_connections.SETTINGS_PATH.read_bytes()
        text = json.dumps(self.payload(), ensure_ascii=False)
        result, params = self.run_result(task_id, [self.command(), self.message(text), self.completion()])
        self.assertEqual(result, (self.payload(), "current-thread"))
        self.assertNotIn("outputSchema", params)
        schema = json.loads((server.SCHEMA_ROOT / "execution.schema.json").read_text())
        schema = server.manual_case_output_schema(schema, server.get_task_state_copy(task_id))
        schema = schema_for_usage(schema, False)
        schema = server.task_rules.schema_for_rules(schema, enabled=False)
        schema = server.collaboration_report.schema_for_report(schema)
        self.assertIn(json.dumps(schema, ensure_ascii=False, separators=(",", ":")), params["input"][0]["text"])
        self.assertIn("Inspect the current worktree.", params["input"][0]["text"])
        self.assertIn("functions.exec", params["input"][0]["text"])
        run = server.get_task_copy(task_id)["execution"]["lastCodexRun"]
        self.assertEqual(run["transport"], "app-server")
        self.assertEqual(run["connectionMode"], "api")
        self.assertEqual(run["toolCompletions"], 1)
        output = Path(run["outputPath"])
        self.assertEqual(output.parent, server.task_dir(task_id))
        self.assertTrue(output.name.startswith("app-execution-"))
        self.assertEqual(output.read_text(), text)
        self.assertEqual(server.codex_connections.SETTINGS_PATH.read_bytes(), before)

    def test_task_account_override_keeps_schema_without_changing_global_selection(self) -> None:
        task_id = self.seed_app()
        server.TASKS[task_id]["execution"]["connectionMode"] = "account"
        before = server.codex_connections.SETTINGS_PATH.read_bytes()
        result, params = self.run_result(
            task_id, [self.command(), self.message(json.dumps(self.payload())), self.completion()], mode="account",
        )
        self.assertEqual(result[0], self.payload())
        source = json.loads((server.SCHEMA_ROOT / "execution.schema.json").read_text())
        source = server.manual_case_output_schema(source, server.get_task_state_copy(task_id))
        self.assertEqual(params["outputSchema"], server.collaboration_report.schema_for_report(
            server.task_rules.schema_for_rules(schema_for_usage(source, False), enabled=False)))
        self.assertNotIn("rule_contract_digest", params["outputSchema"]["properties"])
        self.assertNotIn("rule_ids", params["outputSchema"]["properties"]["manual_cases"]["items"]["properties"])
        self.assertNotIn("knowledge_usage", params["outputSchema"]["properties"])
        self.assertNotIn("case_id", params["outputSchema"]["properties"]["manual_cases"]["items"]["properties"])
        self.assertIn("Inspect the current worktree.", params["input"][0]["text"])
        self.assertEqual(server.get_task_copy(task_id)["execution"]["lastCodexRun"]["connectionMode"], "account")
        self.assertEqual(server.codex_connections.SETTINGS_PATH.read_bytes(), before)

    def test_review_turn_is_read_only_and_only_requires_current_pending_checks(self):
        for pending in (False, True):
            with self.subTest(pending=pending):
                identity = self.seed_app()
                execution = server.TASKS[identity]["execution"]
                execution.update(connectionMode="account", phase="review",
                                 pendingReviewChecks=[{"check_id": "case"}] if pending else [])
                client = FakeAppClient([self.command(), self.message("{}"), self.completion()], mode="account")
                with mock.patch.object(server, "CODEX_BIN", "/test/codex"), \
                        mock.patch.object(server, "_ensure_task_app_thread", return_value=server.get_task_copy(identity)), \
                        mock.patch.object(server, "AppServerClient", return_value=client), \
                        self.assertRaises(server.WorkflowError):
                    server.run_app_server_structured(identity, "review", "Inspect only.", self.repo,
                        server.SCHEMA_ROOT / "review.schema.json", timeout_seconds=1,
                        timeout_label="独立审查", allow_docs_root=False)
                self.assertEqual(client.turn_params["sandboxPolicy"], {"type": "readOnly", "networkAccess": False})
                schema = client.turn_params["outputSchema"]
                self.assertEqual("check_reviews" in schema["properties"], pending)
                self.assertEqual(set(schema["required"]), set(schema["properties"]))

    def test_invalid_or_ambiguous_output_is_retained_and_requires_new_session(self) -> None:
        payload = json.dumps(self.payload())
        for text in ("", "not json", payload + "\n" + payload, '{"summary":"claimed complete"}'):
            with self.subTest(text=text[:30]):
                task_id = self.seed_app()
                with self.assertRaises(server.WorkflowError):
                    self.run_result(task_id, [self.command(), self.message(text), self.completion()])
                task = server.get_task_copy(task_id)
                self.assertTrue(task["app"]["requiresFreshSession"])
                self.assertEqual(task["sessions"]["app"], "current-thread")
                run = task["execution"]["lastCodexRun"]
                self.assertEqual(run["toolCompletions"], 1)
                self.assertEqual(Path(run["outputPath"]).read_text(), text)
                self.assertTrue(self.last_client.closed)

    def test_zero_tools_rejects_valid_report_and_does_not_trust_stale_diagnostics(self) -> None:
        task_id = self.seed_app()
        server.TASKS[task_id]["execution"]["lastCodexRun"] = {"toolCompletions": 100}
        with self.assertRaisesRegex(server.WorkflowError, "没有.*记录|工具"):
            self.run_result(task_id, [self.message(json.dumps(self.payload())), self.completion()])
        task = server.get_task_copy(task_id)
        self.assertTrue(task["app"]["requiresFreshSession"])
        self.assertEqual(task["execution"]["lastCodexRun"]["toolCompletions"], 0)

    def test_unattributed_or_other_turn_tools_cannot_satisfy_current_turn_gate(self) -> None:
        for kwargs in ({"turn": None}, {"turn": "previous-turn"}, {"thread": "other-thread"}):
            with self.subTest(kwargs=kwargs):
                task_id = self.seed_app()
                with self.assertRaises(server.WorkflowError):
                    self.run_result(task_id, [self.command(**kwargs), self.message(json.dumps(self.payload())), self.completion()])
                self.assertEqual(server.get_task_copy(task_id)["execution"]["lastCodexRun"]["toolCompletions"], 0)

    def test_unattributed_or_other_turn_messages_cannot_replace_current_result(self) -> None:
        for kwargs in ({"turn": None}, {"turn": "previous-turn"}, {"thread": "other-thread"}):
            with self.subTest(kwargs=kwargs):
                task_id = self.seed_app()
                result, _ = self.run_result(task_id, [
                    self.command(), self.message(json.dumps(self.payload())),
                    self.message("contaminated unrelated result", **kwargs), self.completion(),
                ])
                self.assertEqual(result[0], self.payload())

    def test_unattributed_or_other_turn_progress_does_not_extend_idle_timeout(self) -> None:
        for kwargs in ({"turn": None}, {"turn": "previous-turn"}, {"thread": "other-thread"}):
            with self.subTest(kwargs=kwargs):
                task_id = self.seed_app()
                with mock.patch.object(server.time, "monotonic", side_effect=[0, 0.8, 1.1]):
                    with self.assertRaisesRegex(server.WorkflowError, "没有新进度"):
                        self.run_result(task_id, [self.command(**kwargs)])
                self.assertTrue(self.last_client.interrupted)
                self.assertNotIn("requiresFreshSession", server.get_task_copy(task_id)["app"])

    def test_single_wrapped_result_is_validated_and_clears_fresh_flag(self) -> None:
        task_id = self.seed_app()
        server.TASKS[task_id]["app"]["requiresFreshSession"] = True
        text = "```json\n" + json.dumps(self.payload()) + "\n```"
        result, _ = self.run_result(task_id, [self.command(), self.message(text), self.completion()])
        self.assertEqual(result[0], self.payload())
        self.assertNotIn("requiresFreshSession", server.get_task_copy(task_id)["app"])

    def test_background_client_disables_multi_agent_without_affecting_desktop(self) -> None:
        self.configure_connections()
        for desktop in (False, True):
            with self.subTest(desktop=desktop):
                client = server.AppServerClient("/test/codex", connection_mode="api", desktop=desktop)
                with mock.patch.object(server, "codex_app_server_spec", return_value=(["/resolved/codex"], {}, {})) as spec, \
                        mock.patch.object(server.subprocess, "Popen", side_effect=PermissionError):
                    with self.assertRaises(server.WorkflowError):
                        client.start()
                command = spec.call_args.args[0]
                self.assertEqual(spec.call_args.kwargs, {"mode": "api", "desktop": desktop})
                self.assertEqual("multi_agent" in command, not desktop)
                if not desktop:
                    self.assertEqual(command[command.index("multi_agent") - 1], "--disable")

    def thread_client(self, *, resume_error: Exception | None = None):
        client = mock.Mock()
        client.connection_mode = "api"

        def request(method, params, timeout=30):
            if method == "thread/resume":
                if resume_error:
                    raise resume_error
                return {"thread": {"id": params["threadId"]}}
            if method == "thread/start":
                return {"thread": {"id": "replacement-thread"}}
            return {}

        client.request.side_effect = request
        return client

    def test_invalid_result_thread_rebuilds_once_and_preserves_previous_binding(self) -> None:
        task_id = self.seed_app()
        server.TASKS[task_id]["app"]["requiresFreshSession"] = True
        client = self.thread_client()
        first = server._ensure_task_app_thread(task_id, allow_active=True, client=client)
        second = server._ensure_task_app_thread(task_id, allow_active=True, client=client)
        methods = [call.args[0] for call in client.request.call_args_list]
        self.assertEqual(methods.count("thread/start"), 1)
        self.assertEqual(methods.count("thread/resume"), 1)
        self.assertEqual(first["app"]["previousThreadId"], "current-thread")
        self.assertEqual(second["sessions"]["app"], "replacement-thread")

    def test_known_connection_mismatch_rebuilds_thread(self) -> None:
        task_id = self.seed_app()
        server.TASKS[task_id]["execution"]["connectionMode"] = "account"
        client = self.thread_client()
        client.connection_mode = "account"
        result = server._ensure_task_app_thread(task_id, allow_active=True, client=client)
        self.assertEqual(result["app"]["previousThreadId"], "current-thread")
        self.assertEqual(result["app"]["connectionMode"], "account")
        self.assertNotIn("thread/resume", [call.args[0] for call in client.request.call_args_list])

    def test_existing_client_connection_snapshot_survives_global_selection_change(self) -> None:
        task_id = self.seed_app()
        client = self.thread_client()
        self.assertEqual(client.connection_mode, "api")
        settings_path = server.codex_connections.SETTINGS_PATH
        settings = json.loads(settings_path.read_text())
        settings["backgroundConnection"] = "account"
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
        before = settings_path.read_bytes()

        result = server._ensure_task_app_thread(task_id, allow_active=True, client=client)

        self.assertEqual(result["app"]["connectionMode"], "api")
        self.assertEqual(result["sessions"]["app"], "current-thread")
        methods = [call.args[0] for call in client.request.call_args_list]
        self.assertEqual(methods.count("thread/resume"), 1)
        self.assertNotIn("thread/start", methods)
        self.assertNotIn("previousThreadId", result["app"])
        self.assertEqual(settings_path.read_bytes(), before)
        self.assertEqual(server.codex_connections.background_connection()["id"], "account")

    def test_legacy_thread_without_connection_rebuilds_once_and_preserves_previous_id(self) -> None:
        task_id = self.seed_app()
        server.TASKS[task_id]["app"].pop("connectionMode")
        client = self.thread_client()
        result = server._ensure_task_app_thread(task_id, allow_active=True, client=client)
        self.assertEqual(result["app"]["previousThreadId"], "current-thread")
        self.assertEqual(result["app"]["connectionMode"], "api")
        self.assertEqual(result["sessions"]["app"], "replacement-thread")
        self.assertNotIn("thread/resume", [call.args[0] for call in client.request.call_args_list])
        server._ensure_task_app_thread(task_id, allow_active=True, client=client)
        methods = [call.args[0] for call in client.request.call_args_list]
        self.assertEqual(methods.count("thread/start"), 1)
        self.assertEqual(methods.count("thread/resume"), 1)

    def test_only_missing_thread_errors_rebuild_and_transient_rpc_errors_preserve_binding(self) -> None:
        for message, rebuild in (("thread not loaded: current-thread", True), ("temporary server unavailable", False)):
            with self.subTest(message=message):
                task_id = self.seed_app()
                client = self.thread_client(resume_error=server.AppServerRPCError(message))
                if rebuild:
                    result = server._ensure_task_app_thread(task_id, allow_active=True, client=client)
                    self.assertEqual(result["sessions"]["app"], "replacement-thread")
                else:
                    with self.assertRaisesRegex(server.AppServerRPCError, message):
                        server._ensure_task_app_thread(task_id, allow_active=True, client=client)
                    self.assertEqual(server.get_task_copy(task_id)["sessions"]["app"], "current-thread")
                    self.assertNotIn("thread/start", [call.args[0] for call in client.request.call_args_list])

    def test_fast_invalid_output_retry_preserves_checkpoint_feedback_and_replaces_session(self) -> None:
        task_id = self.seed_app()
        with server.mutate_task(task_id) as task:
            task["app"]["requiresFreshSession"] = True
            task["execution"].update({
                "status": "error", "mode": "acceptance_fix", "feedback": "Log still missing",
                "error": "JSON invalid", "taskChangedFiles": ["feature.cs"],
                "attachments": [{"id": "saved-image"}],
            })
        server.prepare_execution_request(task_id, False, flow_mode="fast")
        task = server.get_task_copy(task_id)
        self.assertIsNone(task["sessions"]["app"])
        self.assertEqual(task["app"]["previousThreadId"], "current-thread")
        self.assertTrue(task["execution"]["resumeFromCheckpoint"])
        self.assertEqual(task["execution"]["feedback"], "Log still missing")
        self.assertEqual(task["execution"]["attachments"], [{"id": "saved-image"}])
        self.assertEqual(task["execution"]["taskChangedFiles"], ["feature.cs"])

    def test_fast_timeout_retry_keeps_existing_thread(self) -> None:
        task_id = self.seed_app()
        server.TASKS[task_id]["execution"].update({"status": "error", "error": "连续 10 分钟没有新进度"})
        server.prepare_execution_request(task_id, False, flow_mode="fast")
        task = server.get_task_copy(task_id)
        self.assertEqual(task["sessions"]["app"], "current-thread")
        self.assertTrue(task["execution"]["resumeFromCheckpoint"])
        client = self.thread_client()
        server._ensure_task_app_thread(task_id, allow_active=True, client=client)
        self.assertNotIn("thread/start", [call.args[0] for call in client.request.call_args_list])

    def test_fast_explicit_connection_change_clears_all_bound_sessions_only_for_this_task(self) -> None:
        task_id = self.seed_app()
        before = server.codex_connections.SETTINGS_PATH.read_bytes()
        with server.mutate_task(task_id) as task:
            task["sessions"].update(execution="old-exec", review="old-review")
            task["execution"].update(threadId="old-exec", reviewThreadId="old-review")
        with mock.patch.object(server, "CODEX_BIN", "/test/codex"):
            server.prepare_execution_request(task_id, False, flow_mode="fast", connection_mode="account")
        task = server.get_task_copy(task_id)
        self.assertEqual(task["execution"]["connectionMode"], "account")
        for slot in ("app", "execution", "review"):
            self.assertIsNone(task["sessions"][slot])
        self.assertEqual(task["app"]["previousThreadId"], "current-thread")
        self.assertEqual(task["execution"]["previousThreadId"], "old-exec")
        self.assertEqual(task["execution"]["previousReviewThreadId"], "old-review")
        self.assertEqual(server.codex_connections.SETTINGS_PATH.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
