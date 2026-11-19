from __future__ import annotations

import base64
import copy
import json
import struct
import unittest
from unittest import mock
import zlib

import device_automation as automation
import device_model
import test_device_automation as runner_fixture
import test_device_model as model_fixture


DISCONNECT = "stream disconnected before completion: stream closed before response.completed"


class DeviceModelTransportRetryTests(unittest.TestCase):
    setUp = model_fixture.DeviceModelTests.setUp

    def test_exact_transport_failure_discards_passed_file_and_next_call_uses_new_output(self):
        passed = {**self.decision, "status": "passed"}
        stale = self.root / "decision-0001.json"
        stale.write_text(json.dumps(passed))
        failure = json.dumps({"type": "turn.failed", "error": {"message": DISCONNECT}})
        success = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(self.decision)}})
        next_image = self.root / "next-screen.png"
        next_image.write_bytes(b"new-fixture")
        with mock.patch.object(device_model, "_process", side_effect=[
                (0, "[]", ""), (1, failure, ""), (0, success, "")]) as process:
            decide = device_model.Decider(self.c, "task", self.root)
            with self.assertRaisesRegex(automation.DeviceDecisionRetry, "stream disconnected"):
                decide({}, self.image)
            self.assertFalse(stale.exists())
            self.assertEqual(decide({}, next_image), self.decision)
        self.assertTrue((self.root / "decision-0002.json").is_file())
        self.assertIn(str(next_image.resolve()), process.call_args.args[2])
        self.assertIn(str(self.root / "decision-0002.json"), process.call_args.args[2])

    def test_mixed_auth_unknown_and_near_match_failures_never_retry(self):
        outputs = [
            [{"type": "turn.failed", "message": DISCONNECT, "error": {"message": "HTTP 401 Unauthorized"}}],
            [{"type": "error", "message": "HTTP 429 rate limit"}, {"type": "turn.failed", "error": DISCONNECT}],
            [{"type": "error", "message": "unknown failure"}, {"type": "turn.failed", "error": DISCONNECT}],
            [{"type": "error", "message": "timeout: " + DISCONNECT}],
            [{"type": "turn.failed", "error": {}}],
            [{"type": "error"}, {"type": "turn.failed", "error": DISCONNECT}],
            [{"type": "error", "message": DISCONNECT}, {"type": "turn.failed", "error": {}}],
            [{"type": "error", "message": DISCONNECT},
             {"type": "item.completed", "item": {"type": "command_execution"}}],
        ]
        for events in outputs:
            with self.subTest(events=events), mock.patch.object(device_model, "_process", side_effect=[
                    (0, "[]", ""), (1, "\n".join(json.dumps(e) for e in events), "")]):
                decide = device_model.Decider(self.c, "task", self.root)
                with self.assertRaises(RuntimeError):
                    decide({}, self.image)

    def test_empty_success_cannot_reuse_a_decision_from_an_earlier_invocation(self):
        stale = self.root / "decision-0001.json"
        stale.write_text(json.dumps({**self.decision, "status": "passed"}))
        with mock.patch.object(device_model, "_process", side_effect=[(0, "[]", ""), (0, "", "")]):
            decide = device_model.Decider(self.c, "task", self.root)
            with self.assertRaisesRegex(automation.DeviceDecisionRetry, "格式无效"):
                decide({}, self.image)
        self.assertFalse(stale.exists())


class FreshScreenshotWire(runner_fixture.Wire):
    def __init__(self):
        super().__init__()
        self.frames = 0

    def open(self, request, timeout):
        if request.full_url.endswith("/screenshot"):
            self.frames += 1
            data = b"frame\x00" + str(self.frames).encode()
            chunk = struct.pack(">I", len(data)) + b"tEXt" + data + struct.pack(">I", zlib.crc32(b"tEXt" + data))
            self.screenshot = base64.b64encode(runner_fixture.png()[:-12] + chunk + runner_fixture.png()[-12:]).decode()
        return super().open(request, timeout)


class DeviceRunnerTransportRetryTests(unittest.TestCase):
    setUp = runner_fixture.DeviceAutomationTests.setUp

    def run_retry_case(self, choices, **kwargs):
        self.wire = FreshScreenshotWire()
        calls = []
        pending = iter(choices)

        def decide(observation, image):
            calls.append((copy.deepcopy(observation), image, image.read_bytes()))
            choice = next(pending)
            if isinstance(choice, Exception):
                raise choice
            return choice

        original_act = automation.AppiumClient.act

        def act(client, action, cancelled):
            # Keep the real HTTP actions, but avoid sleeping for host waits.
            if action["action"] != "wait":
                return original_act(client, action, cancelled)

        with mock.patch("device_automation.urllib.request.build_opener", return_value=self.wire), \
                mock.patch.object(automation.AppiumClient, "act", autospec=True, side_effect=act) as acted:
            result = automation.run_suite(self.config, [self.case], self.directory, decide, **kwargs)
        return result, calls, acted

    def test_retry_gets_fresh_image_does_not_repeat_tap_or_restart_owned_log_session(self):
        source = mock.Mock(spec=["name", "assert_matches", "metadata", "case_status", "evidence", "read",
                                 "begin_case", "prepare", "close"])
        source.assert_matches = mock.Mock()
        source.name = "logviewer"
        source.metadata.return_value = {"captureId": "same-owned-capture"}
        source.case_status.return_value = {"complete": True, "errors": []}
        source.evidence.return_value = {"capture": {"captureId": "same-owned-capture"}, "events": []}
        source.read.return_value = []
        finish = runner_fixture.action("finish", step_assertions=[{
            "step_index": 0, "action_indexes": [0], "observation_indexes": [2], "observed": "Fresh screenshot confirms target"}])
        result, calls, acted = self.run_retry_case([
            runner_fixture.action(), automation.DeviceDecisionRetry(DISCONNECT), finish], log_source=source)
        self.assertEqual(result["status"], "passed")
        case = result["cases"][0]
        self.assertEqual([s["action"]["action"] for s in case["steps"]], ["tap", "wait"])
        self.assertEqual(case["steps"][1]["origin"], "transport_retry")
        self.assertLessEqual(case["steps"][1]["action"]["duration_ms"], 1000)
        self.assertEqual([s["index"] for s in case["steps"]], [0, 1])
        self.assertTrue(case["observations"][1]["visual_unavailable"])
        self.assertEqual(case["observations"][1]["observed"], "")
        self.assertEqual(len(case["model_retries"]), 1)
        self.assertEqual(case["model_retries"][0]["screenshot"], str(calls[1][1]))
        self.assertTrue(case["model_retries"][0]["at"])
        self.assertEqual(case["model_retries"][0]["reason"], DISCONNECT)
        self.assertNotEqual(calls[1][1], calls[2][1])
        self.assertNotEqual(calls[1][2], calls[2][2])
        self.assertTrue(calls[2][0]["observations"][1]["visual_unavailable"])
        self.assertEqual(acted.call_count, 2)
        self.assertEqual(sum(path.endswith("/actions") for _, path, _, _ in self.wire.requests), 1)
        self.assertEqual(sum(path.endswith("/execute/sync") for _, path, _, _ in self.wire.requests), 1)
        self.assertEqual(sum(path == "/session" for _, path, _, _ in self.wire.requests), 1)
        source.assert_matches.assert_called_once()
        source.begin_case.assert_called_once_with("0:main")
        source.prepare.assert_not_called()
        source.close.assert_not_called()
        self.assertEqual(self.wire.log_calls, 0)

    def test_third_disconnect_blocks_even_when_successful_actions_separate_retries(self):
        result, calls, _ = self.run_retry_case([
            automation.DeviceDecisionRetry(DISCONNECT), runner_fixture.action(),
            automation.DeviceDecisionRetry(DISCONNECT), runner_fixture.action("text"),
            automation.DeviceDecisionRetry(DISCONNECT), runner_fixture.action("finish")])
        case = result["cases"][0]
        self.assertEqual(result["status"], "blocked")
        self.assertIn("2 次重试上限", case["reason"])
        self.assertEqual(len(calls), 5)
        self.assertEqual(len(case["model_retries"]), 2)
        self.assertEqual([s["action"]["action"] for s in case["steps"]], ["wait", "tap", "wait", "text"])
        self.assertEqual([s["index"] for s in case["steps"]], list(range(4)))
        self.assertEqual(sum(path.endswith("/actions") for _, path, _, _ in self.wire.requests), 1)
        self.assertEqual(sum(path.endswith("/value") for _, path, _, _ in self.wire.requests), 1)

    def test_host_wait_and_unavailable_observation_cannot_support_pass(self):
        for choices in ([automation.DeviceDecisionRetry(DISCONNECT), runner_fixture.action("finish")],
                        [runner_fixture.action(), automation.DeviceDecisionRetry(DISCONNECT), runner_fixture.action("finish")]):
            with self.subTest(choices=choices):
                result, _, _ = self.run_retry_case(choices)
                self.assertEqual(result["status"], "needs_review")
                self.assertIn("lacks references", result["cases"][0]["reason"])

    def test_retry_wait_does_not_consume_real_action_budget(self):
        self.config["max_steps_per_case"] = 1
        finish = runner_fixture.action("finish", step_assertions=[{
            "step_index": 0, "action_indexes": [1], "observation_indexes": [2], "observed": "Visible target"}])
        result, _, _ = self.run_retry_case([automation.DeviceDecisionRetry(DISCONNECT), runner_fixture.action(), finish])
        self.assertEqual(result["status"], "passed")
        self.assertEqual(len(result["cases"][0]["steps"]), 2)

    def test_unknown_timeout_format_or_auth_errors_do_not_retry(self):
        for reason in ("HTTP 401 Unauthorized", "model timeout", "invalid JSON", "unexpected tool", "unknown failure"):
            with self.subTest(reason=reason):
                result, calls, acted = self.run_retry_case([RuntimeError(reason), runner_fixture.action()])
                self.assertEqual(result["status"], "blocked")
                self.assertEqual(len(calls), 1)
                self.assertEqual(result["cases"][0]["model_retries"], [])
                acted.assert_not_called()

    def test_cancel_after_disconnect_prevents_host_wait(self):
        cancelled = [False]

        def decide(*_):
            cancelled[0] = True
            raise automation.DeviceDecisionRetry(DISCONNECT)

        with mock.patch("device_automation.urllib.request.build_opener", return_value=self.wire), \
                mock.patch.object(automation.AppiumClient, "act") as acted:
            result = automation.run_suite(self.config, [self.case], self.directory, decide, cancelled=lambda: cancelled[0])
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["cases"][0]["model_retries"], [])
        acted.assert_not_called()


if __name__ == "__main__":
    unittest.main()
