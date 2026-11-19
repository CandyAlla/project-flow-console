import json
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import codex_output
import device_model


class DeviceModelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="device-model-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.image = self.root / "screen.png"
        self.image.write_bytes(b"synthetic-fixture")
        self.c = SimpleNamespace(CODEX_BIN="codex", CODEX_MISSING_MESSAGE="missing", WorkflowError=RuntimeError,
            TOOL_DIR=Path(__file__).resolve().parents[1], get_task_copy=lambda _: {}, task_execution_connection=lambda _: "fixture",
            codex_process_spec=lambda command, **_: (command, {}), codex_output=codex_output,
            safe_log=lambda value, limit=1200: str(value)[:limit],
            codex_connections=SimpleNamespace(background_execution_options=lambda **_: {"structuredOutput": "schema"}))
        schema = json.loads((self.c.TOOL_DIR / "schemas/device-action.schema.json").read_text())
        self.decision = {}
        for key, spec in schema["properties"].items():
            self.decision[key] = {"string": "", "integer": 0, "boolean": False, "array": []}.get(spec["type"])
        self.decision.update(action="finish", status="needs_review", reason="需要确认", observed="无法证明后台结果")

    def model(self, inventory="[]", result=None):
        final = result or {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(self.decision)}}
        process = mock.patch.object(device_model, "_process", side_effect=[(0, inventory, ""), (0, json.dumps(final), "")])
        return process

    def test_only_screenshot_and_structured_decision_no_shell_or_mcp(self):
        with self.model('[{"name":"private_server","config":"not for model"}]') as process:
            decide = device_model.Decider(self.c, "task", self.root)
            self.assertEqual(decide({"case": {"expected": "main screen"}}, self.image), self.decision)
            command = process.call_args.args[2]
            for feature in ("shell_tool", "unified_exec", "apps", "plugins", "multi_agent"):
                self.assertIn(feature, command)
            self.assertIn("mcp_servers.private_server.enabled=false", command)
            self.assertIn("--ephemeral", command)
            self.assertIn("--image", command)
            self.assertIn("--output-schema", command)
            self.assertNotIn("not for model", process.call_args.kwargs["prompt"])
            self.assertIn("启动 Logo 或加载页先 wait", process.call_args.kwargs["prompt"])
            self.assertIn("AssistiveTouch 系统悬浮球不是 App 按钮", process.call_args.kwargs["prompt"])
            self.assertIn("只允许关闭遮挡恢复原 App", process.call_args.kwargs["prompt"])
            self.assertTrue((self.root / "decision-0001.json").is_file())

    def test_prompt_output_compatibility_uses_same_validated_schema(self):
        self.c.codex_connections.background_execution_options = lambda **_: {"structuredOutput": "prompt"}
        with self.model() as process:
            decide = device_model.Decider(self.c, "task", self.root)
            decide({}, self.image)
            self.assertNotIn("--output-schema", process.call_args.args[2])
            self.assertIn('"additionalProperties": false', process.call_args.kwargs["prompt"])

    def test_cannot_start_without_valid_tool_inventory(self):
        for inventory in ('{}', '[{"name":"bad.name"}]', '[{"missing":"name"}]'):
            with self.subTest(inventory=inventory), mock.patch.object(device_model, "_process", return_value=(0, inventory, "")):
                with self.assertRaisesRegex(RuntimeError, "工具隔离"):
                    device_model.Decider(self.c, "task", self.root)

    def test_rejects_screenshot_from_other_run(self):
        with self.model() as process:
            decide = device_model.Decider(self.c, "task", self.root)
            with self.assertRaisesRegex(RuntimeError, "截图"):
                decide({}, self.c.TOOL_DIR / "README.md")
            self.assertEqual(process.call_count, 1)

    def test_unexpected_tool_or_failed_turn_cannot_produce_action(self):
        for event in ({"type": "turn.failed"}, {"type": "item.completed", "item": {"type": "command_execution"}}):
            with self.subTest(event=event), self.model(result=event):
                decide = device_model.Decider(self.c, "task", self.root)
                with self.assertRaises(RuntimeError):
                    decide({}, self.image)

    def test_failure_messages_block_existing_passed_decision_even_with_zero_exit(self):
        passed = {**self.decision, "status": "passed", "preconditions_met": True, "expected_result_met": True}
        result_path = self.root / "decision-0001.json"
        result_path.write_text(json.dumps(passed), encoding="utf-8")
        events = [
            {"type": "error", "message": "Provider request timed out."},
            {"type": "turn.failed", "error": {"message": "Provider request timed out."}},
            {"type": "turn.failed", "error": "Provider request timed out."},
        ]
        for event in events:
            output = "\n".join(json.dumps(value) for value in [
                {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(passed)}}, event,
            ])
            with self.subTest(event=event), mock.patch.object(device_model, "_process", side_effect=[
                    (0, "[]", ""), (0, output, "")]), \
                    mock.patch.object(codex_output, "parse_structured_output") as parse:
                decide = device_model.Decider(self.c, "task", self.root)
                with self.assertRaisesRegex(RuntimeError, "Provider request timed out"):
                    decide({}, self.image)
                parse.assert_not_called()
                self.assertFalse(result_path.exists())

    def test_failure_detail_is_redacted_bounded_and_ignores_private_envelope_fields(self):
        self.c.safe_log = mock.Mock(side_effect=lambda value, limit: re.sub(
            r"\bsk-[A-Za-z0-9_-]{6,}\b", "sk-***", str(value))[:limit])
        message = ('HTTP 401: Bearer bearer-fixture-secret; token=token-fixture-secret; '
                   'api_key="api-fixture-secret" password=pass-fixture-secret sk-fixture-secret ' + "x" * 2000)
        output = "\n".join(json.dumps(event) for event in [
            {"type": "error"},
            {"type": "turn.failed", "error": {"message": message, "secret": "nested-secret"},
             "command": "private-command", "env": {"KEY": "private-env"}, "account": "private-account"},
        ])
        with mock.patch.object(device_model, "_process", side_effect=[
                (0, "[]", ""), (1, output, "stderr-private-context")]):
            decide = device_model.Decider(self.c, "task", self.root)
            with self.assertRaises(RuntimeError) as raised:
                decide({}, self.image)
        details = str(raised.exception).split(" 原因：", 1)[1]
        self.assertTrue(details.startswith("HTTP 401: Bearer ***; token=***; api_key=*** password=*** sk-***"))
        self.assertEqual(len(details), 1200)
        for secret in ("bearer-fixture-secret", "token-fixture-secret", "api-fixture-secret", "pass-fixture-secret",
                       "sk-fixture-secret", "nested-secret", "private-command", "private-env", "private-account",
                       "stderr-private-context"):
            self.assertNotIn(secret, str(raised.exception))
        self.c.safe_log.assert_called_once()
        self.assertEqual(self.c.safe_log.call_args.args[1], 1200)
        self.assertFalse((self.root / "decision-0001.json").exists())

    def test_failure_without_message_does_not_serialize_error_objects_or_stdout(self):
        event = {"type": "turn.failed", "message": {"account": "private-account"},
                 "error": {"command": "private-command", "env": {"API_KEY": "private-key"}}}
        output = "raw-private-stdout\n" + json.dumps(event)
        with mock.patch.object(device_model, "_process", side_effect=[
                (0, "[]", ""), (0, output, "private-stderr")]):
            decide = device_model.Decider(self.c, "task", self.root)
            with self.assertRaises(RuntimeError) as raised:
                decide({}, self.image)
        self.assertEqual(str(raised.exception), "设备判断模型返回失败；未将该结果当成通过。")

    def test_malformed_decision_is_rejected_before_device_dispatch(self):
        self.decision["action"] = "arbitrary_shell"
        with self.model():
            decide = device_model.Decider(self.c, "task", self.root)
            with self.assertRaisesRegex(RuntimeError, "格式无效"):
                decide({}, self.image)


if __name__ == "__main__":
    unittest.main()
