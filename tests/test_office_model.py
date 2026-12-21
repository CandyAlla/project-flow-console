import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import office_model as model


SCHEMA = {"type": "object", "properties": {"topic": {"type": "string"}},
          "required": ["topic"], "additionalProperties": False}
SECRET = "private-test-value"


class OfficeModelTests(unittest.TestCase):
    def setUp(self):
        self.cancel = threading.Event()
        self.project = {"id": "a", "repoRoot": "/unrelated-repository"}
        self.options = {"structuredOutput": "prompt"}
        self.patch(model, "_model_executable", return_value="codex")
        self.patch(model.codex_connections, "background_connection", return_value={"id": "meeting"})
        self.patch(model.codex_connections, "background_execution_options", return_value=self.options)
        self.resolve = self.patch(model.codex_connections, "resolve", side_effect=self.connection)
        self.run = self.patch(model, "_run_process", side_effect=self.process)
        self.events = [{"type": "item.completed", "item": {"type": "error", "severity": "warning"}},
                       {"type": "item.completed", "item": {"type": "agent_message"}},
                       {"type": "turn.completed"}]
        self.output = '{"topic":"车位冲突"}'
        self.status = 0
        self.inventory = [{"name": "example", "enabled": True, "value": SECRET}]

    def patch(self, target, name, **kwargs):
        item = patch.object(target, name, **kwargs)
        self.addCleanup(item.stop)
        return item.start()

    def connection(self, command, *, mode):
        self.assertEqual(mode, "meeting")
        return [command[0], "-c", 'model="test-model"', *command[1:]], {"PRIVATE": SECRET}

    def process(self, command, **kwargs):
        self.assertEqual(kwargs["env"], {"PRIVATE": SECRET})
        if "mcp" in command:
            rows = self.inventory
            if "mcp_servers.example.enabled=false" in command:
                rows = [{"name": "example", "enabled": False}]
            return 0, json.dumps(rows).encode(), b""
        if "--output-schema" in command:
            spec = Path(command[command.index("--output-schema") + 1])
            self.assertEqual(json.loads(spec.read_text()), SCHEMA)
        if self.output is not None:
            kwargs["watched_output"].write_text(self.output)
        for event in self.events:
            kwargs["on_event"](event)
        return self.status, SECRET.encode(), SECRET.encode()

    def test_native_and_prompt_modes_use_stdin_and_isolated_single_turn(self):
        for mode in ("schema", "prompt"):
            with self.subTest(mode=mode):
                self.options["structuredOutput"] = mode
                agent = model.Model(Path("."), self.project)
                self.assertEqual(agent("会议材料", SCHEMA, self.cancel), {"topic": "车位冲突"})
                args, kwargs = self.run.call_args
                command = args[0]
                self.assertEqual(command[-1], "-")
                self.assertIn('model="test-model"', command)
                self.assertIn('web_search="disabled"', command)
                self.assertEqual(command[command.index("-a") + 1], "never")
                self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
                self.assertIn("--ephemeral", command)
                self.assertIn("mcp_servers.example.enabled=false", command)
                for feature in ("multi_agent", "multi_agent_v2", "hooks", "plugins", "apps", "shell_tool",
                                "unified_exec", "browser_use", "computer_use", "memories", "goals"):
                    self.assertEqual(command[command.index(feature) - 1], "--disable")
                self.assertNotIn("会议材料", str(command))
                self.assertNotIn(self.project["repoRoot"], str(command))
                self.assertIn("会议材料", kwargs["stdin_text"])
                self.assertNotIn(SECRET, kwargs["stdin_text"])
                self.assertEqual("--output-schema" in command, mode == "schema")
                self.assertEqual('"additionalProperties"' in kwargs["stdin_text"], mode == "prompt")
                self.assertFalse(kwargs["cwd"].exists())

    def test_reject_unverified_or_still_enabled_mcp_before_sending_input(self):
        agent = model.Model(Path("."), self.project)
        for rows in ({}, [{"name": "illegal.key"}], [{"name": "stays_on"}]):
            self.inventory = rows
            with self.subTest(rows=rows), self.assertRaises(model.ModelError):
                agent("材料", SCHEMA, self.cancel)
        self.assertTrue(all("stdin_text" not in call.kwargs for call in self.run.call_args_list))

    def test_reject_failed_turn_or_tool_even_with_valid_result_file(self):
        agent = model.Model(Path("."), self.project)
        for event in ({"type": "turn.failed", "message": SECRET},
                      {"type": "error", "error": {"message": SECRET}},
                      {"type": "item.completed", "item": {"type": "error", "message": SECRET}},
                      {"type": "item.started", "item": {"type": "command_execution"}},
                      {"type": "item.completed", "item": {"type": "mcp_tool_call"}}):
            self.events = [event, {"type": "turn.completed"}]
            with self.subTest(event=event), self.assertRaises(model.ModelError) as failed:
                agent("材料", SCHEMA, self.cancel)
            self.assertNotIn(SECRET, str(failed.exception))
            self.assertFalse(self.run.call_args.kwargs["cwd"].exists())

    def test_provider_diagnostic_retains_category_only(self):
        self.events = [{"type": "turn.failed", "error": {"message": "Invalid API key " + SECRET}}]
        with self.assertRaisesRegex(model.ModelError, "认证失败") as failed:
            model.Model(Path("."), self.project)("材料", SCHEMA, self.cancel)
        self.assertNotIn(SECRET, str(failed.exception))

    def test_missing_invalid_stale_or_partial_results_are_not_reused(self):
        agent = model.Model(Path("."), self.project)
        agent("材料", SCHEMA, self.cancel)
        original = self.output
        for self.output in (None, "{}", '{"topic":4}', '{"topic":"x","extra":1}', SECRET):
            with self.subTest(output=self.output), self.assertRaises(model.ModelError) as failed:
                agent("材料", SCHEMA, self.cancel)
            self.assertNotIn(SECRET, str(failed.exception))
        self.output = original
        self.status = 1
        with self.assertRaises(model.ModelError):
            agent("材料", SCHEMA, self.cancel)
        self.status = 0
        self.events = []
        with self.assertRaises(model.ModelError):
            agent("材料", SCHEMA, self.cancel)

    def test_pre_cancel_and_excessive_input_do_not_spawn(self):
        agent = model.Model(Path("."), self.project)
        with self.assertRaisesRegex(model.ModelError, "过大"):
            agent("x" * model._LIMIT, SCHEMA, self.cancel)
        self.cancel.set()
        with self.assertRaisesRegex(model.ModelError, "停止"):
            agent("材料", SCHEMA, self.cancel)
        self.run.assert_not_called()

    def test_stop_and_timeout_reap_real_subprocess_without_calling_any_model(self):
        from task_manager_analysis import _run_process
        self.run.side_effect = _run_process
        self.patch(model, "_inventory", return_value=[])
        agent = model.Model(Path("."), self.project)
        with tempfile.TemporaryDirectory() as tmp:
            for cancel in (False, True):
                info = Path(tmp) / str(cancel)
                script = (f"import os,time,pathlib;pathlib.Path({str(info)!r}).write_text("
                          "str(os.getpid())+'\\n'+os.getcwd());time.sleep(15)")
                self.resolve.side_effect = lambda *a, **kw: ([sys.executable, "-c", script], os.environ.copy())
                timer = threading.Timer(0.6, self.cancel.set)
                if cancel:
                    timer.start()
                try:
                    with patch.object(model, "TURN_SECONDS", 5 if cancel else 0.6), \
                            self.assertRaisesRegex(model.ModelError, "停止" if cancel else "超时"):
                        agent("材料", SCHEMA, self.cancel)
                finally:
                    timer.cancel()
                pid, directory = info.read_text().splitlines()
                self.assertFalse(Path(directory).exists())
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(pid), 0)
