from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest import mock
import urllib.error
import zlib

import device_automation as automation


def png() -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00\x00\xff\x00" * 2)) + chunk(b"IEND", b""))


def action(kind="tap", **changes):
    return {"action": kind, "reason": "Exercise the visible control", "x": 20, "y": 30,
            "end_x": 40, "end_y": 60, "duration_ms": 1, "text": "hello",
            "status": "passed" if kind == "finish" else "", "observed": "The expected result is visible",
            "evidence": ["The screenshot shows the requested result"], "completed_steps": [0],
            "log_assertions": [], "target_assertions": [], "preconditions_met": True, "expected_result_met": True,
            "step_assertions": [{"step_index": 0, "action_indexes": [0], "observation_indexes": [1],
                                 "observed": "The action caused the expected visible result"}], **changes}


class Wire:
    """Mock only HTTP transport; real client, routing and runner remain in use."""
    def __init__(self):
        self.requests = []
        self.log_calls = 0
        self.log_values = []
        self.log_error = False
        self.screenshot = base64.b64encode(png()).decode()
        self.capabilities = {}
        self.fail_action = False
        self.fail_delete = False
        self.app_states = []
        self.app_state_calls = 0

    def open(self, request, timeout):
        data = json.loads(request.data) if request.data else None
        path = request.full_url.split(":4723", 1)[1]
        self.requests.append((request.get_method(), path, data, timeout))
        value = None
        if path == "/session":
            value = {"sessionId": "our-session", "capabilities": self.capabilities}
        elif path == "/session/our-session/window/rect":
            value = {"width": 100, "height": 200, "x": 0, "y": 0}
        elif path == "/session/our-session/screenshot":
            value = self.screenshot
        elif path == "/session/our-session/log":
            self.log_calls += 1
            if self.log_error:
                raise urllib.error.HTTPError(request.full_url, 500, "unsupported log", {}, io.BytesIO(b""))
            value = self.log_values[self.log_calls - 1] if self.log_calls <= len(self.log_values) else []
        elif path == "/session/our-session/element/active":
            value = {"element-6066-11e4-a52e-4f735466cecf": "input-1"}
        elif path == "/session/our-session/appium/device/app_state":
            self.app_state_calls += 1
            value = self.app_states[self.app_state_calls - 1] if self.app_state_calls <= len(self.app_states) else 4
        elif path == "/session/our-session/actions" and self.fail_action:
            value = {"error": "unknown error", "message": "action failed"}
        elif path == "/session/our-session" and self.fail_delete:
            raise urllib.error.HTTPError(request.full_url, 500, "delete failed", {}, io.BytesIO(b""))
        return io.BytesIO(json.dumps({"value": value}).encode())


class DeviceAutomationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.config = {"appium_url": "http://127.0.0.1:4723", "platform": "android",
                       "device_id": "device-1", "app_id": "com.example.game", "installed_app_confirmed": True}
        self.case = {"case_id": "main", "title": "Main flow", "steps": ["Tap the control"], "expected": "Expected result", "required": True}
        self.wire = Wire()

    def run_case(self, actions, case=None, **kwargs):
        choices = iter(actions)
        decide = kwargs.pop("decide", lambda observation, path: next(choices))
        with mock.patch("device_automation.urllib.request.build_opener", return_value=self.wire):
            return automation.run_suite(self.config, [case or self.case], self.directory, decide, **kwargs)

    def test_android_wire_protocol_and_persisted_before_after_evidence(self):
        events = []
        observations = []
        choices = iter([action("launch"), action(), action("swipe"), action("text"), action("back"), action("finish")])
        def decide(observation, path):
            self.assertTrue(path.is_file())
            observations.append(observation)
            return next(choices)
        result = self.run_case([], decide=decide, emit=events.append)
        self.assertEqual(result["status"], "passed")
        self.assertFalse(result["fatal_error"])
        caps = self.wire.requests[0][2]["capabilities"]["alwaysMatch"]
        self.assertEqual(caps["appium:automationName"], "UiAutomator2")
        self.assertEqual(caps["appium:udid"], "device-1")
        self.assertEqual(caps["appium:appPackage"], "com.example.game")
        self.assertIs(caps["appium:noReset"], True)
        self.assertIs(caps["appium:fullReset"], False)
        self.assertIs(caps["appium:autoLaunch"], False)
        self.assertNotIn("appium:app", caps)
        self.assertEqual(self.wire.requests[-1][:2], ("DELETE", "/session/our-session"))
        launch = next(item for item in self.wire.requests if item[1].endswith("/execute/sync"))
        self.assertEqual(launch[2], {"script": "mobile: activateApp", "args": [{"appId": "com.example.game"}]})
        pointers = [item[2]["actions"][0] for item in self.wire.requests if item[1].endswith("/actions")]
        self.assertEqual(pointers[0]["parameters"], {"pointerType": "touch"})
        self.assertEqual(pointers[0]["actions"][0]["x"], 20)
        self.assertEqual(pointers[1]["actions"][-2]["x"], 40)
        self.assertIn(("POST", "/session/our-session/element/input-1/value", {"text": "hello"}, 45), self.wire.requests)
        images = [item for item in result["cases"][0]["evidence"] if item["type"] == "screenshot"]
        self.assertEqual(len(images), 6)
        self.assertTrue(all(step.get("before") and step.get("after") for step in result["cases"][0]["steps"]))
        self.assertTrue(all(Path(item["path"]).read_bytes() == png() for item in images))
        self.assertEqual(observations[0]["viewport"], {"width": 100, "height": 200})
        self.assertEqual(observations[0]["screenshot"], {"width": 2, "height": 2})
        self.assertEqual(observations[0]["observations"], [])
        self.assertEqual(observations[1]["observations"][0]["index"], 0)
        self.assertEqual(observations[1]["observations"][0]["observed"], "The expected result is visible")
        self.assertEqual(len(result["cases"][0]["observations"]), 6)
        self.assertEqual(json.loads((self.directory / "run-result.json").read_text())["status"], "passed")
        self.assertEqual(events[1]["case"]["status"], "running")

    def test_ios_wire_protocol_uses_xcuitest_and_fixed_bundle(self):
        self.config["platform"] = "ios"
        result = self.run_case([action("launch"), action(), action("finish")])
        self.assertEqual(result["status"], "passed")
        caps = self.wire.requests[0][2]["capabilities"]["alwaysMatch"]
        self.assertEqual(caps["platformName"], "iOS")
        self.assertEqual(caps["appium:automationName"], "XCUITest")
        self.assertEqual(caps["appium:bundleId"], "com.example.game")
        self.assertIs(caps["appium:shouldTerminateApp"], False)
        self.assertTrue(all(item[2] == {"type": "syslog"} for item in self.wire.requests if item[1].endswith("/log")))
        launch = next(item for item in self.wire.requests if item[1].endswith("/execute/sync"))
        self.assertEqual(launch[2]["args"], [{"bundleId": "com.example.game"}])

    def test_urls_cannot_reach_remote_hosts_credentials_or_arbitrary_paths(self):
        for url in ("https://127.0.0.1:4723", "http://example.com:4723", "http://127.0.0.1.evil:4723",
                    "http://localhost:4723", "http://user:pass@127.0.0.1:4723", "http://127.0.0.1:4723/admin",
                    "http://127.0.0.1:4723?x=1", "http://127.0.0.1:4723#x", "http://127.0.0.1:4723/../",
                    "http://127.0.0.1:4723\n", "http://127.0.0.1:99999", "http://127.0.0.1"):
            with self.subTest(url=url), self.assertRaises(automation.DeviceAutomationError):
                automation.validate_config({**self.config, "appium_url": url})
        self.assertEqual(automation.validate_config({**self.config, "appium_url": "http://[::1]:4723/wd/hub/"})["appium_url"], "http://[::1]:4723/wd/hub")
        with self.assertRaises(automation.DeviceAutomationError):
            automation._NoRedirect().redirect_request(None, None, 302, "redirect", {}, "http://example.com")

    def test_invalid_coordinates_and_unknown_fields_never_execute(self):
        for changes in ({"x": -1}, {"x": 100}, {"y": 200}, {"x": float("nan")}, {"x": True}, {"x": 1.5}, {"shell": "whoami"}):
            with self.subTest(changes=changes), self.assertRaises(automation.DeviceAutomationError):
                automation.validate_action(action(**changes), 100, 200)
        result = self.run_case([action(x=500)])
        self.assertEqual(result["cases"][0]["status"], "blocked")
        self.assertFalse(any(item[1].endswith("/actions") for item in self.wire.requests))
        self.assertEqual(self.wire.requests[-1][0], "DELETE")

    def test_cancel_after_model_returns_prevents_action_and_deletes_own_session(self):
        cancelled = [False]
        def decide(observation, path):
            cancelled[0] = True
            return action()
        result = self.run_case([], decide=decide, cancelled=lambda: cancelled[0])
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["cases"][0]["status"], "blocked")
        self.assertFalse(any(item[1].endswith("/actions") for item in self.wire.requests))
        self.assertEqual(self.wire.requests[-1][:2], ("DELETE", "/session/our-session"))

    def test_cancel_before_start_does_not_create_a_session(self):
        result = self.run_case([], cancelled=lambda: True)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(self.wire.requests, [])

    def test_pass_without_actions_or_model_evidence_is_not_accepted(self):
        result = self.run_case([action("finish")])
        self.assertEqual(result["status"], "needs_review")
        result = self.run_case([action(), action("finish", evidence=[])])
        self.assertEqual(result["status"], "needs_review")
        result = self.run_case([action(), action("finish", completed_steps=[])])
        self.assertEqual(result["status"], "needs_review")

    def test_exact_log_quote_must_come_from_this_case(self):
        expected = "Reward completion should report the correct amount"
        case = {**self.case, "expected_logs": [expected]}
        finish = action("finish", log_assertions=[{"expectation": expected, "quote": "reward amount=5"}])
        finish["log_assertions"][0]["quote"] = "app reward amount=5 success"
        self.wire.log_values = [[], [], [{"message": "app reward amount=5 success"}]]
        result = self.run_case([action(), finish], case)
        self.assertEqual(result["status"], "passed")
        self.assertIn("reward amount=5", (self.directory / "case-001/device.log").read_text())
        self.wire = Wire()
        self.wire.log_values = [[{"message": "app reward amount=5 success"}], [], []]
        result = self.run_case([action(), finish], case)
        self.assertEqual(result["status"], "needs_review")
        self.assertNotIn("reward amount=5", (self.directory / "case-001/device.log").read_text())

    def test_missing_logs_block_log_cases_but_allow_visual_only_results(self):
        self.wire.log_error = True
        result = self.run_case([action(), action("finish")], {**self.case, "expected_logs": ["Expected log"]})
        self.assertEqual(result["status"], "needs_review")
        result = self.run_case([action(), action("finish")])
        self.assertEqual(result["status"], "passed")
        self.assertTrue(result["cases"][0]["log_errors"])

    def test_declared_failure_signal_overrides_model_pass(self):
        self.wire.log_values = [[], [], [{"message": "PERSISTENCE_CORRUPT"}]]
        result = self.run_case([action(), action("finish")], {**self.case, "failure_signals": ["PERSISTENCE_CORRUPT"]})
        self.assertEqual(result["status"], "failed")

    def test_action_failure_and_model_exception_preserve_evidence_and_cleanup(self):
        self.wire.fail_action = True
        result = self.run_case([action()])
        self.assertEqual(result["status"], "blocked")
        self.assertFalse(result["fatal_error"])
        self.assertTrue(result["cases"][0]["evidence"])
        self.assertEqual(result["cases"][0]["steps"][0]["status"], "failed")
        self.assertTrue(result["cases"][0]["steps"][0].get("after"))
        self.assertEqual(self.wire.requests[-1][0], "DELETE")
        self.wire = Wire()
        result = self.run_case([], decide=mock.Mock(side_effect=RuntimeError("model unavailable")))
        self.assertEqual(result["status"], "blocked")
        self.assertFalse(result["fatal_error"])
        self.assertEqual(self.wire.requests[-1][0], "DELETE")

    def test_step_limit_and_unsupported_ios_back_are_visible(self):
        self.config["max_steps_per_case"] = 1
        result = self.run_case([action(), action()])
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(len(result["cases"][0]["steps"]), 1)
        self.config["platform"] = "ios"
        result = self.run_case([action("back")])
        self.assertEqual(result["status"], "blocked")
        self.assertIn("visible Back", result["cases"][0]["reason"])

    def test_bad_or_oversized_screenshot_blocks_before_model_and_cleans_up(self):
        for screenshot in ("not-base64", base64.b64encode(b"not a PNG").decode(), "A" * 2000):
            self.wire = Wire()
            self.wire.screenshot = screenshot
            self.config["max_screenshot_bytes"] = 1024
            decide = mock.Mock()
            result = self.run_case([], decide=decide)
            self.assertEqual(result["status"], "blocked")
            decide.assert_not_called()
            self.assertEqual(self.wire.requests[-1][0], "DELETE")

    def test_mismatched_device_and_cleanup_failures_cannot_report_all_clear(self):
        self.wire.capabilities = {"appium:udid": "other-device"}
        result = self.run_case([])
        self.assertEqual(result["status"], "blocked")
        self.assertTrue(result["fatal_error"])
        self.assertEqual(self.wire.requests[-1][0], "DELETE")
        self.wire = Wire()
        self.wire.fail_delete = True
        result = self.run_case([action(), action("finish")])
        self.assertEqual(result["status"], "needs_review")
        self.assertTrue(result["cleanup_error"])

    def test_requires_explicit_installed_build_confirmation(self):
        for flag in (False, None, "true", 1):
            with self.subTest(flag=flag), self.assertRaises(automation.DeviceAutomationError):
                automation.validate_config({**self.config, "installed_app_confirmed": flag})

    def test_target_is_activated_before_initial_screenshot_and_ios_cold_launch_works(self):
        self.config["platform"] = "ios"
        self.wire.app_states = [1, 4]
        result = self.run_case([action(), action("finish")])
        self.assertEqual(result["status"], "passed")
        launch_index = next(index for index, item in enumerate(self.wire.requests) if item[1].endswith("/execute/sync"))
        screenshot_index = next(index for index, item in enumerate(self.wire.requests) if item[1].endswith("/screenshot"))
        self.assertLess(launch_index, screenshot_index)
        self.assertEqual(self.wire.requests[launch_index][2], {"script": "mobile: launchApp", "args": [{"bundleId": "com.example.game"}]})

    def test_login_unreachable_or_background_app_cannot_pass(self):
        for changes in ({"preconditions_met": False}, {"expected_result_met": False}):
            with self.subTest(changes=changes):
                self.wire = Wire()
                result = self.run_case([action(), action("finish", **changes)])
                self.assertEqual(result["status"], "needs_review")
        self.wire = Wire()
        self.wire.app_states = [4, 4, 4, 3]
        result = self.run_case([action(), action("finish")])
        self.assertEqual(result["status"], "needs_review")

    def test_step_claims_need_actual_actions_and_subsequent_observations(self):
        for assertions in ([], [{"step_index": 0, "action_indexes": [30], "observation_indexes": [1], "observed": "claimed"}],
                           [{"step_index": 0, "action_indexes": [0], "observation_indexes": [0], "observed": "claimed"}],
                           [{"step_index": 0, "action_indexes": [0], "observation_indexes": [99], "observed": "claimed"}]):
            with self.subTest(assertions=assertions):
                self.wire = Wire()
                result = self.run_case([action(), action("finish", step_assertions=assertions)])
                self.assertEqual(result["status"], "needs_review")

    def test_generic_short_log_quote_cannot_support_pass(self):
        self.wire.log_values = [[], [], [{"message": "app reward amount=5 success"}]]
        result = self.run_case([action(), action("finish", log_assertions=[{"expectation": "Reward is correct", "quote": "success"}])],
                               {**self.case, "expected_logs": ["Reward is correct"]})
        self.assertEqual(result["status"], "needs_review")

    def test_every_action_requires_current_observed_facts_before_dispatch(self):
        for kind in ("tap", "wait", "launch", "finish"):
            with self.subTest(kind=kind):
                self.wire = Wire()
                result = self.run_case([action(kind, observed="   ")])
                self.assertEqual(result["status"], "blocked")
                self.assertEqual(result["cases"][0]["observations"], [])
                self.assertEqual(result["cases"][0]["steps"], [])
                self.assertFalse(any(item[1].endswith("/actions") for item in self.wire.requests))

    def test_step_assertion_cannot_reference_a_screenshot_without_observed_facts(self):
        finish = action("finish")
        record = {"app_state": 4, "steps": [{"status": "executed", "after": "observation-1.png"}],
                  "observations": [{"index": 0, "path": "observation-0.png", "observed": "Initial screen"}], "log_errors": []}
        status, reason = automation._finish_status(finish, self.case, record, [])
        self.assertEqual(status, "needs_review")
        self.assertIn("lacks references", reason)
        record["observations"].append({"index": 1, "path": "observation-1.png", "observed": "Actual expected screen"})
        self.assertEqual(automation._finish_status(finish, self.case, record, [])[0], "passed")


if __name__ == "__main__":
    unittest.main()
