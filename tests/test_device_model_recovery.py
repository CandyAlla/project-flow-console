from __future__ import annotations

import json
import os
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

import device_automation as automation
import device_model
import test_device_model as fixture
import test_device_transport_retry as runner_fixture
from test_device_automation import action


DISCONNECT = "stream disconnected before completion: stream closed before response.completed"


class ModelRecoveryTests(unittest.TestCase):
    setUp = fixture.DeviceModelTests.setUp

    def decide_output(self, output, *, code=1, errors=""):
        with mock.patch.object(device_model, "_process", side_effect=[(0, "[]", ""), (code, output, errors)]):
            return device_model.Decider(self.c, "task", self.root)({}, self.image)

    def test_actual_reconnecting_envelope_is_retryable(self):
        for attempt in (1, 3, 5):
            output = json.dumps({"type": "error", "message": f"Reconnecting... {attempt}/5 ({DISCONNECT})"})
            with self.subTest(attempt=attempt), self.assertRaises(automation.DeviceDecisionRetry) as caught:
                self.decide_output(output)
            self.assertEqual(caught.exception.category, "transport")

    def test_unknown_auth_rate_or_tool_failure_never_becomes_transport_retry(self):
        for detail in ("HTTP 401 Unauthorized", "HTTP 429 rate limit", "Approval required", "unknown failure"):
            events = [
                {"type": "error", "message": f"Reconnecting... 1/5 ({DISCONNECT})"},
                {"type": "turn.failed", "error": {"message": detail}},
            ]
            with self.subTest(detail=detail), self.assertRaises(RuntimeError):
                self.decide_output("\n".join(json.dumps(e) for e in events))
        for detail in ("HTTP 401: " + DISCONNECT, "timeout: " + DISCONNECT,
                       f"Reconnecting... 1/5 ({DISCONNECT})\nHTTP 401"):
            with self.subTest(detail=detail), self.assertRaises(RuntimeError):
                self.decide_output(json.dumps({"type": "error", "message": detail}))

    def test_only_exact_stderr_transport_is_retryable(self):
        with self.assertRaises(automation.DeviceDecisionRetry) as caught:
            self.decide_output("", errors=f"Reconnecting... 5/5 ({DISCONNECT})")
        self.assertEqual(caught.exception.category, "transport")
        with self.assertRaises(RuntimeError):
            self.decide_output("", errors="401 Unauthorized " + DISCONNECT)

    def test_cli_completed_after_reconnect_warning_uses_valid_final_without_host_retry(self):
        events = [{"type": "error", "message": f"Reconnecting... 1/5 ({DISCONNECT})"},
                  {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(self.decision)}},
                  {"type": "turn.completed"}]
        result = self.decide_output("\n".join(json.dumps(e) for e in events), code=0)
        self.assertEqual(result, self.decision)

    def test_completed_event_cannot_hide_terminal_or_later_errors(self):
        completed = {"type": "turn.completed"}
        transient = {"type": "error", "message": f"Reconnecting... 1/5 ({DISCONNECT})"}
        for events in ([completed, transient], [{"type": "turn.failed", "message": DISCONNECT}, completed]):
            with self.subTest(events=events), self.assertRaises(automation.DeviceDecisionRetry):
                self.decide_output("\n".join(json.dumps(e) for e in events), code=0)
        events = [{"type": "error", "message": "HTTP 401 Unauthorized"}, completed]
        with self.assertRaises(RuntimeError):
            self.decide_output("\n".join(json.dumps(e) for e in events), code=0)

    def test_duplicate_missing_truncated_or_empty_output_is_discarded_for_recovery(self):
        valid = json.dumps(self.decision)
        choices = [valid[:-1] + ', "observed": "duplicate"}', valid[:-3], "", '{"action":"tap"}']
        for content in choices:
            with self.subTest(content=content):
                output = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": content}})
                with self.assertRaises(automation.DeviceDecisionRetry) as caught:
                    self.decide_output(output, code=0)
                self.assertEqual(caught.exception.category, "format")
                self.assertFalse((self.root / "decision-0001.json").exists())

    def test_unsupported_action_and_extra_fields_do_not_retry(self):
        for change in ({"action": "arbitrary_shell"}, {"command": "touch anything"}):
            output = json.dumps({"type": "item.completed", "item": {
                "type": "agent_message", "text": json.dumps({**self.decision, **change})}})
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                self.decide_output(output, code=0)

    def test_host_timeout_retries_but_scans_captured_events_before_recovery(self):
        for output, expected in (("", automation.DeviceDecisionRetry),
                (json.dumps({"type": "item.completed", "item": {"type": "command_execution"}}), RuntimeError),
                (json.dumps({"type": "error", "message": "HTTP 401 Unauthorized"}), RuntimeError),
                (json.dumps({"type": "turn.failed"}), RuntimeError)):
            with self.subTest(output=output), mock.patch.object(device_model, "_process", side_effect=[
                    (0, "[]", ""), device_model._DecisionTimeout(output)]):
                decide = device_model.Decider(self.c, "task", self.root)
                with self.assertRaises(expected) as caught:
                    decide({}, self.image)
                if expected is automation.DeviceDecisionRetry:
                    self.assertEqual(caught.exception.category, "timeout")

    def test_timeout_process_is_stopped_and_unregistered_with_bounded_event_evidence(self):
        events = json.dumps({"type": "item.completed", "item": {"type": "command_execution"}})
        process = mock.Mock()
        state = {"running": True}
        process.poll.side_effect = lambda: None if state["running"] else 143
        controller = SimpleNamespace(LOCK=threading.Lock(), CANCEL_REQUESTED=set(),
            SERVER_SHUTTING_DOWN=threading.Event(), ACTIVE_PROCESSES={}, os=os, WorkflowError=RuntimeError,
            stop_codex_process=lambda *_: state.update(running=False))

        def popen(*args, **kwargs):
            kwargs["stdout"].write(events.encode())
            kwargs["stdout"].flush()
            return process

        with mock.patch.object(device_model.subprocess, "Popen", side_effect=popen), \
                mock.patch.object(device_model.time, "monotonic", side_effect=[0, 121]):
            with self.assertRaises(device_model._DecisionTimeout) as caught:
                device_model._process(controller, "task", ["not-executed"], {}, self.root, prompt="fixture")
        self.assertEqual(caught.exception.output, events)
        self.assertFalse(state["running"])
        self.assertEqual(controller.ACTIVE_PROCESSES, {})
        process.wait.assert_called_once()


class ModelRecoveryRunnerTests(unittest.TestCase):
    setUp = runner_fixture.DeviceRunnerTransportRetryTests.setUp
    run_retry_case = runner_fixture.DeviceRunnerTransportRetryTests.run_retry_case

    def test_format_and_timeout_share_bound_and_never_replay_executed_tap(self):
        finish = action("finish", step_assertions=[{"step_index": 0, "action_indexes": [0],
            "observation_indexes": [3], "observed": "Fresh screenshot confirms target"}])
        result, calls, _ = self.run_retry_case([action(),
            automation.DeviceDecisionRetry("duplicate JSON", category="format"),
            automation.DeviceDecisionRetry("model timed out", category="timeout"), finish])
        self.assertEqual(result["status"], "passed")
        self.assertEqual([row["category"] for row in result["cases"][0]["model_retries"]], ["format", "timeout"])
        self.assertEqual(calls[2][0]["model_recovery"][0]["category"], "format")
        self.assertEqual(calls[3][0]["model_recovery"][0]["category"], "timeout")
        self.assertEqual(sum(path.endswith("/actions") for _, path, _, _ in self.wire.requests), 1)

    def test_exhausted_retry_records_actionable_category(self):
        for kind in ("transport", "format", "timeout"):
            with self.subTest(kind=kind):
                result, calls, _ = self.run_retry_case([
                    automation.DeviceDecisionRetry(kind, category=kind) for _ in range(3)])
                row = result["cases"][0]
                self.assertEqual(row["blocker_category"], "model_" + kind)
                self.assertEqual(row["status"], "blocked")
                self.assertEqual(len(calls), 3)
                self.assertIn("未重复手机动作", row["reason"])
                self.assertEqual(sum(path.endswith("/actions") for _, path, _, _ in self.wire.requests), 0)


if __name__ == "__main__":
    unittest.main()
