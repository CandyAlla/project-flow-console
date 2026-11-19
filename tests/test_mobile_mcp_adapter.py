"""Independent adapter checks using synthetic MCP replies and isolated subprocesses.

No real MCP server, Appium service, installed app, or phone is contacted.
"""
import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import device_automation as automation
import device_mobile_mcp as mobile
from test_device_automation import action, png, Wire


class MobileMcpAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = {"automation_backend": "mobile_mcp", "platform": "android",
                       "device_id": "fixture-001", "app_id": "com.fixture.game",
                       "installed_app_confirmed": True, "log_source": "logviewer"}
        self.client = mobile.MobileMcpClient(self.config)
        self.transport = mock.Mock()
        self.client.transport = self.transport
        self.inventory = [{"id": "fixture-001", "platform": "android", "type": "real", "state": "online"}]
        self.replies = {"mobile_list_available_devices": lambda: json.dumps({"devices": self.inventory}),
                        "mobile_list_apps": "Fixture Game (com.fixture.game)",
                        "mobile_get_foreground_app": "Foreground app: Fixture Game (com.fixture.game)",
                        "mobile_get_screen_size": "Screen size is 100x200 pixels"}
        self.transport.call.side_effect = self.respond
        kind_patch = mock.patch("device_discovery.verify_device_kind")
        self.kind_check = kind_patch.start()
        self.addCleanup(kind_patch.stop)

    def respond(self, name, arguments):
        reply = self.replies.get(name, "Success")
        return reply() if callable(reply) else reply

    def test_requires_unique_selected_online_physical_device_and_platform(self):
        invalid = [[], [{**self.inventory[0], "id": "another-phone"}],
                   [{**self.inventory[0], "type": "simulator"}],
                   [{**self.inventory[0], "state": "offline"}],
                   [{**self.inventory[0], "platform": "ios"}],
                   [dict(self.inventory[0]), dict(self.inventory[0])]]
        for listing in invalid:
            with self.subTest(listing=listing):
                self.inventory = listing
                self.transport.reset_mock()
                with self.assertRaises(automation.DeviceAutomationError):
                    self.client.start()
                self.assertFalse(any(c.args[0] == "mobile_launch_app" for c in self.transport.call.call_args_list))

    def test_installed_app_must_match_exact_package(self):
        self.replies["mobile_list_apps"] = "Fixture Clone (com.fixture.game.clone)"
        with self.assertRaisesRegex(automation.DeviceAutomationError, "not installed"):
            self.client.start()

    def test_emulator_accepts_upstream_real_only_after_host_type_check(self):
        self.client.config["device_kind"] = "emulator"
        self.client.start()
        self.kind_check.assert_called_once_with("android", "fixture-001", "emulator")
        self.transport.start.assert_called_once_with(legacy_ios=False)

    def test_android_emulator_inventory_supported_for_explicit_emulator(self):
        self.client.config["device_kind"] = "emulator"
        self.inventory[0]["type"] = "emulator"
        self.client.start()
        self.kind_check.assert_called_once_with("android", "fixture-001", "emulator")

    def test_host_kind_mismatch_stops_before_mcp_or_input(self):
        for kind in ("real", "emulator"):
            with self.subTest(kind=kind):
                self.client.config["device_kind"] = kind
                self.kind_check.side_effect = ValueError("设备类型已变化")
                self.transport.reset_mock()
                with self.assertRaisesRegex(automation.DeviceAutomationError, "设备类型已变化"):
                    self.client.start()
                self.transport.start.assert_not_called()
                self.transport.call.assert_not_called()

    def test_selected_device_is_forwarded_to_each_tool(self):
        self.client.start()
        self.transport.start.assert_called_once_with(legacy_ios=False)
        self.assertEqual(self.client.viewport(), {"width": 100, "height": 200})
        self.client.act(action("tap"), lambda: False)
        calls = [call for call in self.transport.call.call_args_list if call.args[0] != "mobile_list_available_devices"]
        self.assertTrue(calls)
        self.assertTrue(all(call.args[1]["device"] == "fixture-001" for call in calls))
        self.assertEqual(calls[-1].args, ("mobile_click_on_screen_at_coordinates", {"device": "fixture-001", "x": 20, "y": 30}))

    def test_inputs_are_refused_when_other_app_is_foreground(self):
        self.replies["mobile_get_foreground_app"] = "Foreground app: Other App (com.other.app)"
        for kind in ("tap", "swipe", "text", "back"):
            with self.subTest(kind=kind):
                self.transport.reset_mock()
                with self.assertRaisesRegex(automation.DeviceAutomationError, "foreground"):
                    self.client.act(action(kind), lambda: False)
                self.assertEqual([c.args[0] for c in self.transport.call.call_args_list], ["mobile_get_foreground_app"])

    def test_unknown_foreground_response_never_permits_input(self):
        for value in ("", "Foreground app unavailable", "Error: not connected"):
            self.replies["mobile_get_foreground_app"] = value
            self.transport.reset_mock()
            with self.subTest(value=value), self.assertRaises(automation.DeviceAutomationError):
                self.client.act(action("tap"), lambda: False)
            self.assertFalse(any(c.args[0].startswith("mobile_click") for c in self.transport.call.call_args_list))

    def test_launch_checks_result_before_following_input(self):
        self.replies["mobile_get_foreground_app"] = "Foreground app: Other App (com.other.app)"
        with self.assertRaisesRegex(automation.DeviceAutomationError, "foreground"):
            self.client.activate()
        self.assertEqual([c.args[0] for c in self.transport.call.call_args_list],
                         ["mobile_get_foreground_app", "mobile_launch_app", "mobile_get_foreground_app"])
        self.assertEqual(self.transport.call.call_args_list[1].args[1]["packageName"], "com.fixture.game")

    def test_cancelled_tool_does_not_send_request(self):
        self.client.cancelled = lambda: True
        with self.assertRaises(automation._Cancelled):
            self.client.tool("mobile_click_on_screen_at_coordinates", x=20, y=30)
        self.transport.call.assert_not_called()

    def test_swipe_preserves_direction_and_does_not_claim_exact_duration(self):
        result = self.client.act(action("swipe", x=20, y=30, end_x=20, end_y=70, duration_ms=400), lambda: False)
        self.assertEqual(self.transport.call.call_args.args,
                         ("mobile_swipe_on_screen", {"device": "fixture-001", "x": 20, "y": 30,
                                                    "direction": "down", "distance": 40}))
        self.assertEqual(result["duration_source"], "native_backend_default")
        self.assertEqual(result["requested_duration_ms"], 400)
        for dx, dy in ((20, 30), (40, 50)):
            self.transport.reset_mock()
            with self.assertRaises(automation.DeviceAutomationError):
                self.client.act(action("swipe", x=20, y=30, end_x=dx, end_y=dy), lambda: False)
            self.assertFalse(any(c.args[0] == "mobile_swipe_on_screen" for c in self.transport.call.call_args_list))

    def test_screenshot_old_file_is_removed_before_failed_capture(self):
        path = self.root / "before.png"
        path.write_bytes(png())
        with self.assertRaisesRegex(automation.DeviceAutomationError, "absent"):
            self.client.screenshot(path)
        self.assertFalse(path.exists())

    def test_screenshot_checks_real_saved_png_and_bounded_dimensions(self):
        path = self.root / "after.png"
        captured_paths = []
        def save(name, arguments):
            self.assertEqual(name, "mobile_save_screenshot")
            self.assertNotEqual(Path(arguments["saveTo"]), path)
            captured_paths.append(Path(arguments["saveTo"]))
            Path(arguments["saveTo"]).write_bytes(png())
            return "Saved screenshot"
        self.transport.call.side_effect = save
        self.assertEqual(self.client.screenshot(path), {"width": 2, "height": 2})
        self.assertEqual(path.read_bytes(), png())
        self.assertFalse(captured_paths[0].exists())
        invalid = [b"not an image", png()[:-12], png()[:16] + struct.pack(">II", 16001, 2) + png()[24:]]
        self.client.config["max_screenshot_bytes"] = 1024
        invalid.append(b"x" * 1025)
        for value in invalid:
            def invalid_save(name, arguments):
                Path(arguments["saveTo"]).write_bytes(value)
                return "Saved screenshot"
            self.transport.call.side_effect = invalid_save
            with self.subTest(size=len(value)), self.assertRaises(automation.DeviceAutomationError):
                self.client.screenshot(path)

    def test_bad_viewport_and_appium_log_fallback_are_refused(self):
        for response in ("Screen size is 0x200 pixels", "Screen size is 100x16001 pixels", "100x200", "Error"):
            self.replies["mobile_get_screen_size"] = response
            with self.subTest(response=response), self.assertRaises(automation.DeviceAutomationError):
                self.client.viewport()
        with self.assertRaisesRegex(automation.DeviceAutomationError, "LogViewer"):
            self.client.logs()


class MobileMcpIosIdentityTests(unittest.TestCase):
    def setUp(self):
        self.client = mobile.MobileMcpClient({"automation_backend": "mobile_mcp", "platform": "ios",
            "device_id": "fixture-iphone", "app_id": "com.fixture.game", "installed_app_confirmed": True,
            "log_source": "logviewer"})
        self.client.transport = mock.Mock()
        self.client.wda_uuid = "fixture-wda-vendor-uuid"

    def verify_with_identities(self, selected, current):
        # The two HTTP routes represent different USB bindings; only fixture
        # responses are provided. No local forwarding process is launched.
        sock = mock.MagicMock()
        sock.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 48123)
        process = mock.Mock()
        process.poll.return_value = None
        def read(port, endpoint):
            self.assertEqual(endpoint, "/wda/device/info")
            return selected if port == 48123 else current
        with mock.patch.object(mobile.socket, "socket", return_value=sock), \
                mock.patch.object(mobile.subprocess, "Popen", return_value=process) as popen, \
                mock.patch.object(self.client, "_port_open", return_value=True), \
                mock.patch.object(self.client, "_wda_read", side_effect=read) as request:
            self.client._verify_wda_device()
        argv = popen.call_args.args[0]
        self.assertIn("--udid=fixture-iphone", argv)
        self.assertEqual(argv[-3:], ["forward", "48123", "8100"])
        self.assertEqual(request.call_args_list,
                         [mock.call(48123, "/wda/device/info"), mock.call(8100, "/wda/device/info")])

    def test_existing_8100_listener_is_never_replaced_or_closed(self):
        sock = mock.MagicMock()
        sock.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 48123)
        owned_probe = mock.Mock(pid=9123)
        owned_probe.poll.return_value = None
        identity = {"uuid": "fixture-wda-vendor-uuid", "isSimulator": False}
        with mock.patch.object(self.client, "_port_open", return_value=True), \
                mock.patch.object(mobile.socket, "socket", return_value=sock), \
                mock.patch.object(mobile.subprocess, "Popen", return_value=owned_probe) as popen, \
                mock.patch.object(self.client, "_wda_read", return_value=identity):
            self.client._verify_wda_device()
        popen.assert_called_once()
        self.assertEqual(popen.call_args.args[0][-3:], ["forward", "48123", "8100"])
        self.assertIsNone(self.client.fixed_forward)
        with mock.patch.object(mobile.os, "killpg") as kill:
            self.client.close()
            self.client.close()
        kill.assert_called_once_with(9123, mobile.signal.SIGTERM)
        owned_probe.wait.assert_called_once_with(timeout=2)
        self.assertIsNone(self.client.forward)

    def test_absent_8100_creates_owned_forward_and_closes_only_owned_processes(self):
        sock = mock.MagicMock()
        sock.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 48123)
        fixed = mock.Mock(pid=9124)
        probe = mock.Mock(pid=9125)
        fixed.poll.return_value = probe.poll.return_value = None
        identity = {"uuid": "fixture-wda-vendor-uuid", "isSimulator": False}
        with mock.patch.object(self.client, "_port_open", side_effect=[False, True]), \
                mock.patch.object(mobile.socket, "socket", return_value=sock), \
                mock.patch.object(mobile.subprocess, "Popen", side_effect=[fixed, probe]) as popen, \
                mock.patch.object(self.client, "_wda_read", return_value=identity):
            self.client._verify_wda_device()
        self.assertEqual(len(popen.call_args_list), 2)
        self.assertEqual(popen.call_args_list[0].args[0][-4:],
                         ["--udid=fixture-iphone", "forward", "8100", "8100"])
        self.assertEqual(popen.call_args_list[1].args[0][-4:],
                         ["--udid=fixture-iphone", "forward", "48123", "8100"])
        self.assertIs(self.client.fixed_forward, fixed)
        self.assertIs(self.client.forward, probe)
        with mock.patch.object(mobile.os, "killpg") as kill:
            self.client.close()
            self.client.close()
        self.assertEqual(kill.call_args_list,
                         [mock.call(9125, mobile.signal.SIGTERM), mock.call(9124, mobile.signal.SIGTERM)])
        fixed.wait.assert_called_once_with(timeout=2)
        probe.wait.assert_called_once_with(timeout=2)
        self.assertIsNone(self.client.fixed_forward)
        self.assertIsNone(self.client.forward)

    def test_owned_forward_cleanup_still_runs_when_mcp_close_fails(self):
        fixed = mock.Mock(pid=9126)
        fixed.poll.return_value = None
        self.client.fixed_forward = fixed
        self.client.transport.close.side_effect = RuntimeError("fixture close failed")
        with mock.patch.object(mobile.os, "killpg") as kill:
            with self.assertRaisesRegex(RuntimeError, "fixture close failed"):
                self.client.close()
        kill.assert_called_once_with(9126, mobile.signal.SIGTERM)
        self.assertIsNone(self.client.fixed_forward)

    def test_failed_owned_forward_does_not_attempt_other_device_or_kill_external_port(self):
        fixed = mock.Mock(pid=9127)
        fixed.poll.return_value = 1
        with mock.patch.object(self.client, "_port_open", return_value=False), \
                mock.patch.object(mobile.subprocess, "Popen", return_value=fixed) as popen, \
                mock.patch.object(self.client, "_wda_read") as read:
            with self.assertRaisesRegex(automation.DeviceAutomationError, "8100"):
                self.client._verify_wda_device()
        popen.assert_called_once()
        read.assert_not_called()
        with mock.patch.object(mobile.os, "killpg") as kill:
            self.client.close()
        kill.assert_not_called()

    def test_iOS_requires_matching_explicit_udid_forward_and_rejects_simulator(self):
        valid = {"uuid": "fixture-wda-vendor-uuid", "isSimulator": False}
        self.verify_with_identities(valid, valid)
        self.assertEqual(self.client.wda_uuid, valid["uuid"])
        for selected, current in ((valid, {**valid, "uuid": "another-phone-uuid"}),
                                  ({**valid, "isSimulator": True}, valid),
                                  (valid, {**valid, "isSimulator": True}),
                                  ({"uuid": "unknown", "isSimulator": False}, {"uuid": "unknown", "isSimulator": False}),
                                  ({"isSimulator": False}, {"isSimulator": False})):
            with self.subTest(selected=selected, current=current), self.assertRaises(automation.DeviceAutomationError):
                self.verify_with_identities(selected, current)

    def test_ios_start_enables_legacy_and_checks_binding_before_apps(self):
        self.client.transport.call.side_effect = [json.dumps({"devices": [
            {"id": "fixture-iphone", "platform": "ios", "type": "real", "state": "online"}]}),
            "Fixture (com.fixture.game)"]
        with mock.patch.object(self.client, "_verify_wda_device") as binding:
            self.client.start()
        self.client.transport.start.assert_called_once_with(legacy_ios=True)
        binding.assert_called_once()

    def test_changed_wda_identity_blocks_before_reading_foreground_or_clicking(self):
        for identity in ({"uuid": "another", "isSimulator": False},
                         {"uuid": "fixture-wda-vendor-uuid", "isSimulator": True}):
            with self.subTest(identity=identity), mock.patch.object(self.client, "_wda_read", return_value=identity) as read:
                with self.assertRaises(automation.DeviceAutomationError):
                    self.client.act(action("tap"), lambda: False)
            read.assert_called_once_with(8100, "/wda/device/info")
        self.client.transport.call.assert_not_called()

    def test_ios_foreground_guard_uses_wda_and_does_not_send_input_to_other_app(self):
        info = {"uuid": self.client.wda_uuid, "isSimulator": False}
        with mock.patch.object(self.client, "_wda_read", side_effect=[info, {"bundleId": "com.other.app"}]) as read:
            with self.assertRaisesRegex(automation.DeviceAutomationError, "foreground"):
                self.client.act(action("tap"), lambda: False)
        self.assertEqual(read.call_args_list,
                         [mock.call(8100, "/wda/device/info"), mock.call(8100, "/wda/activeAppInfo")])
        self.client.transport.call.assert_not_called()
        with mock.patch.object(self.client, "_wda_read", side_effect=[info, {"bundleId": "com.fixture.game"}]):
            self.client.act(action("tap"), lambda: False)
        self.client.transport.call.assert_called_once_with("mobile_click_on_screen_at_coordinates",
                                                          {"device": "fixture-iphone", "x": 20, "y": 30})

    def test_wda_reads_are_bounded_read_only_and_reject_error_envelopes(self):
        opener = mock.Mock()
        opener.open.return_value = io.BytesIO(json.dumps({"value": {"uuid": "fixture", "isSimulator": False}}).encode())
        with mock.patch.object(mobile.urllib.request, "build_opener", return_value=opener):
            self.assertEqual(self.client._wda_read(8100, "/wda/device/info")["uuid"], "fixture")
        opener.open.assert_called_once_with("http://127.0.0.1:8100/wda/device/info", timeout=3)
        for raw in (b"not-json", b"x" * (128 * 1024 + 1), b'{"value":{"error":"device locked"}}'):
            opener.open.return_value = io.BytesIO(raw)
            with self.subTest(raw_size=len(raw)), mock.patch.object(mobile.urllib.request, "build_opener", return_value=opener):
                with self.assertRaises(automation.DeviceAutomationError):
                    self.client._wda_read(8100, "/wda/device/info")


class StdioMcpProtocolTests(unittest.TestCase):
    def subprocess_transport(self, script, timeout=1):
        transport = mobile.StdioMcp(timeout=timeout)
        transport.process = subprocess.Popen([sys.executable, "-u", "-c", script], stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                             start_new_session=True)
        self.addCleanup(transport.close)
        return transport

    def test_rpc_ignores_notifications_and_matches_response_id(self):
        script = "import json,sys\nr=json.loads(sys.stdin.readline())\nprint(json.dumps({'jsonrpc':'2.0','method':'notice'}))\nprint(json.dumps({'jsonrpc':'2.0','id':r['id'],'result':{'ok':True}}))\n"
        transport = self.subprocess_transport(script)
        self.assertEqual(transport.rpc("tools/list", {}), {"ok": True})

    def test_rpc_rejects_error_invalid_json_and_oversized_response(self):
        outputs = ["print('invalid-json')", "print('[]')",
                   "print(json.dumps({'id':r['id'],'error':{'code':-1}}))",
                   "print(json.dumps({'id':r['id']}))", "sys.stdout.write('x'*(2*1024*1024+1));sys.stdout.flush()"]
        for output in outputs:
            with self.subTest(output=output):
                transport = self.subprocess_transport("import json,sys\nr=json.loads(sys.stdin.readline())\n" + output)
                with self.assertRaises(automation.DeviceAutomationError):
                    transport.rpc("tools/list", {})
                transport.close()

    def test_timeout_is_bounded_and_does_not_replay_action(self):
        transport = self.subprocess_transport("import sys,time\nsys.stdin.readline()\ntime.sleep(30)", timeout=0.05)
        with mock.patch.object(transport, "send", wraps=transport.send) as send:
            with self.assertRaisesRegex(automation.DeviceAutomationError, "timed out"):
                transport.rpc("tools/call", {"name": "mobile_click_on_screen_at_coordinates"})
        send.assert_called_once()

    def test_cancelled_rpc_never_sends_action(self):
        transport = self.subprocess_transport("import time\ntime.sleep(30)")
        transport.cancelled = lambda: True
        with mock.patch.object(transport, "send") as send:
            with self.assertRaises(automation._Cancelled):
                transport.rpc("tools/call", {"name": "mobile_click_on_screen_at_coordinates"})
        send.assert_not_called()

    def test_tool_errors_cannot_be_treated_as_success_or_leak_secrets(self):
        transport = mobile.StdioMcp()
        result = {"isError": True, "content": [{"type": "text", "text": "Error token=fixture-secret password=hidden Bearer test-token"}]}
        with mock.patch.object(transport, "rpc", return_value=result):
            with self.assertRaises(automation.DeviceAutomationError) as error:
                transport.call("mobile_launch_app", {"device": "fixture-001", "packageName": "com.fixture.game"})
        for secret in ("fixture-secret", "hidden", "test-token"):
            self.assertNotIn(secret, str(error.exception))
        with mock.patch.object(transport, "rpc") as rpc:
            with self.assertRaises(automation.DeviceAutomationError):
                transport.call("mobile_uninstall_app", {})
        rpc.assert_not_called()

    def test_transport_legacy_is_explicit_and_does_not_inherit_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            go_ios = Path(directory) / "go-ios"
            go_ios.write_text("fixture")
            for legacy in (False, True):
                process = mock.Mock()
                process.poll.return_value = None
                process.stdin = io.BytesIO()
                transport = mobile.StdioMcp()
                with self.subTest(legacy=legacy), mock.patch.object(mobile, "available", return_value=True), \
                        mock.patch.object(mobile, "GO_IOS", go_ios), \
                        mock.patch.dict(mobile.os.environ, {"API_KEY": "private-secret", "MOBILEMCP_LEGACY_ROBOT": "1"}), \
                        mock.patch.object(mobile.subprocess, "Popen", return_value=process) as popen, \
                        mock.patch.object(transport, "rpc", return_value={"protocolVersion": "2024-11-05"}):
                    transport.start(legacy_ios=legacy)
                env = popen.call_args.kwargs["env"]
                self.assertNotIn("API_KEY", env)
                self.assertEqual(env["MOBILEMCP_DISABLE_TELEMETRY"], "1")
                self.assertEqual(env.get("MOBILEMCP_LEGACY_ROBOT"), "1" if legacy else None)
                self.assertEqual(env.get("GO_IOS_PATH"), str(go_ios) if legacy else None)


class BackendSelectionTests(unittest.TestCase):
    def test_kind_defaults_to_real_and_only_android_accepts_emulator(self):
        config = {"platform": "android", "device_id": "fixture", "app_id": "com.fixture.game",
                  "installed_app_confirmed": True}
        self.assertEqual(automation.validate_config(config)["device_kind"], "real")
        self.assertEqual(automation.validate_config({**config, "device_kind": "emulator"})["device_kind"], "emulator")
        for kind in (None, [], {}, "simulator", True):
            with self.subTest(kind=kind), self.assertRaises(automation.DeviceAutomationError):
                automation.validate_config({**config, "device_kind": kind})
        with self.assertRaisesRegex(automation.DeviceAutomationError, "Only Android"):
            automation.validate_config({**config, "platform": "ios", "device_kind": "emulator"})

    def test_backend_config_rejects_invalid_types_as_controlled_errors(self):
        for backend in ([], {}, None, "other"):
            with self.subTest(backend=backend), self.assertRaises(automation.DeviceAutomationError):
                automation.validate_config({"automation_backend": backend})

    def test_mcp_requires_logviewer_for_the_entire_suite(self):
        config = {"automation_backend": "mobile_mcp", "platform": "android", "device_id": "fixture-001",
                  "app_id": "com.fixture.game", "installed_app_confirmed": True, "log_source": "logviewer"}
        with tempfile.TemporaryDirectory() as root, mock.patch.object(mobile.MobileMcpClient, "start") as start:
            with self.assertRaisesRegex(automation.DeviceAutomationError, "LogViewer"):
                automation.run_suite(config, [{"steps": ["tap"]}], root, mock.Mock())
        start.assert_not_called()

    def test_default_runner_stays_appium_without_mcp(self):
        config = {"platform": "android", "device_id": "device-1", "app_id": "com.example.game",
                  "installed_app_confirmed": True}
        choices = iter([action("tap"), action("finish")])
        with tempfile.TemporaryDirectory() as root, mock.patch.object(mobile.MobileMcpClient, "start") as mcp_start, \
                mock.patch("device_automation.urllib.request.build_opener", return_value=Wire()):
            result = automation.run_suite(config, [{"steps": ["tap"], "expected": "Expected result", "required": True}], root, lambda *args: next(choices))
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["device_kind"], "real")
        mcp_start.assert_not_called()


class RunnerTimingTests(unittest.TestCase):
    def test_timings_measure_existing_calls_without_changing_evidence_or_pass(self):
        elapsed = [0.0]
        def advance(seconds): elapsed[0] += seconds
        class Client:
            def __init__(self, config): pass
            def start(self): advance(2)
            def activate(self): advance(3)
            def viewport(self):
                advance(.1)
                return {"width": 100, "height": 200}
            def screenshot(self, path):
                advance(.2)
                path.write_bytes(png())
                return {"width": 2, "height": 2}
            def app_state(self):
                advance(.3)
                return 4
            def logs(self):
                advance(.4)
                return []
            def act(self, value, cancelled): advance(.6)
            def close(self): advance(.7)
        config = {"platform": "android", "device_id": "fixture-001", "app_id": "com.fixture.game",
                  "installed_app_confirmed": True}
        choices = iter([action("tap"), action("finish")])
        def decide(observation, path):
            advance(.5)
            return next(choices)
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(automation, "AppiumClient", Client), \
                mock.patch.object(automation.time, "monotonic", side_effect=lambda: elapsed[0]):
            result = automation.run_suite(config, [{"steps": ["tap"], "expected": "Expected result"}], directory, decide)
            persisted = json.loads((Path(directory) / "run-result.json").read_text())
        self.assertEqual(result["status"], "passed")
        expected = {"connect_ms": 2000, "activate_ms": 3000, "viewport_ms": 200, "screenshot_ms": 400,
                    "app_state_ms": 600, "logs_ms": 800, "decision_ms": 1000, "action_ms": 600,
                    "cleanup_ms": 700, "total_ms": 9700}
        self.assertEqual(result["timings"], expected)
        self.assertEqual(persisted["timings"], expected)
        case = result["cases"][0]
        self.assertEqual(case["timings"], {k: v for k, v in expected.items()
                                         if k not in {"connect_ms", "activate_ms", "cleanup_ms", "total_ms"}})
        self.assertEqual(len(case["steps"]), 1)
        self.assertEqual(case["steps"][0]["status"], "executed")
        self.assertTrue(case["steps"][0]["before"] and case["steps"][0]["after"])
        self.assertEqual(len([x for x in case["evidence"] if x["type"] == "screenshot"]), 2)


if __name__ == "__main__":
    unittest.main()
