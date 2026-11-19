from __future__ import annotations

import copy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import urllib.error
import urllib.parse

import device_logviewer as dlv
import device_automation as automation
from test_device_automation import Wire, action


class LogWire:
    def __init__(self, platform="ios"):
        self.platform = platform
        self.requests = []
        self.capture = None
        self.events = []
        self.lost = False
        self.identity_error = False
        self.disconnect = False
        self.boundary_bad = False
        self.supported = True

    def open(self, request, timeout):
        parsed = urllib.parse.urlsplit(request.full_url)
        data = json.loads(request.data) if request.data else None
        self.requests.append((request.get_method(), parsed.path, data))
        result = {"ok": True}
        if parsed.path == "/api/status":
            result.update(toolId="device-log-viewer", ownedCaptureApi=1 if self.supported else 0)
        elif parsed.path == "/api/devices":
            result["devices"] = [{"serial": "core-device" if self.platform == "ios" else "hardware-1",
                                  "udid": "hardware-1", "available": True}]
        elif parsed.path == "/api/capture/start":
            self.capture = {**data, "udid": "hardware-1", "startedAt": 1000, "startedMonotonicNs": 100,
                            "restartedApp": self.platform == "ios", "lastSeq": len(self.events),
                            "firstSeq": 1, "droppedCount": 0, "state": "running"}
            result["capture"] = copy.deepcopy(self.capture)
        elif parsed.path == "/api/capture/boundary":
            result.update(capture=copy.deepcopy(self.capture), afterSeq=self.capture["lastSeq"],
                          caseId=data["caseId"], at=2000, monotonicNs="bad" if self.boundary_bad else 200,
                          boundaryClock="host_receipt")
        elif parsed.path == "/api/capture/read":
            if self.disconnect:
                raise urllib.error.URLError("disconnected")
            after = int(urllib.parse.parse_qs(parsed.query)["after"][0])
            capture = copy.deepcopy(self.capture)
            if self.identity_error:
                capture["serial"] = "somebody-elses-phone"
            events = [copy.deepcopy(event) for event in self.events if event["seq"] > after]
            result.update(capture=capture, events=events, lost=self.lost,
                          nextSeq=events[-1]["seq"] if events else after, hasMore=False)
        elif parsed.path != "/api/capture/stop":
            raise AssertionError(parsed.path)
        return io.BytesIO(json.dumps(result).encode())

    def add(self, text):
        self.events.append({"seq": len(self.events) + 1, "line": text, "receivedAt": 2001,
                            "monotonicNs": 201 + len(self.events), "truncated": False})
        if self.capture:
            self.capture["lastSeq"] = len(self.events)


class LogViewerTests(unittest.TestCase):
    def source(self, wire):
        with mock.patch("device_logviewer.urllib.request.build_opener", return_value=wire):
            source = dlv.LogViewerSource("http://127.0.0.1:8775", wire.platform, "hardware-1", "com.example.game")
        source.prepare()
        return source

    def test_loopback_url_and_redirect_guard(self):
        for url in ["https://127.0.0.1:8775", "http://localhost:8775", "http://evil.test:8775",
                    "http://u:p@127.0.0.1:8775", "http://127.0.0.1:8775/x", "http://127.0.0.1",
                    "http://127.0.0.1:8775?x=1", "http://127.0.0.1:8775#x", "http://127.0.0.1:8775\n"]:
            with self.subTest(url=url), self.assertRaises(automation.DeviceAutomationError):
                dlv.validate_base_url(url)
        self.assertEqual(dlv.validate_base_url("http://[::1]:8775/"), "http://[::1]:8775")
        with self.assertRaises(automation.DeviceAutomationError):
            dlv._NoRedirect().redirect_request(None, None, 302, "redirect", {}, "http://example.com")

    def test_ios_hardware_mapping_single_start_and_owned_close(self):
        wire = LogWire()
        source = self.source(wire)
        source.prepare()
        self.assertEqual(source.metadata()["serial"], "core-device")
        self.assertTrue(source.metadata()["restartedApp"])
        source.begin_case("case-1")
        wire.add("first case original raw log line")
        self.assertEqual(source.read(), ["first case original raw log line"])
        source.begin_case("case-2")
        self.assertEqual(source.read(), [])
        wire.add("second case original raw log line")
        self.assertEqual(source.read(), ["second case original raw log line"])
        self.assertEqual(len(source.evidence()["events"]), 1)
        source.close()
        self.assertEqual(sum(path == "/api/capture/start" for _, path, _ in wire.requests), 1)
        self.assertEqual(wire.requests[-1], ("POST", "/api/capture/stop", {"captureId": source.capture_id}))
        self.assertFalse(any(path in {"/api/start", "/api/stop"} for _, path, _ in wire.requests))

    def test_old_server_is_rejected_before_starting_any_capture(self):
        wire = LogWire(); wire.supported = False
        with self.assertRaises(automation.DeviceAutomationError):
            self.source(wire)
        self.assertFalse(any(path.endswith("/start") for _, path, _ in wire.requests))

    def test_identity_loss_disconnect_epoch_and_truncation_are_latched(self):
        for failure in ["identity", "lost", "disconnect", "stopped", "epoch", "truncated", "sequence"]:
            with self.subTest(failure=failure):
                wire = LogWire(); source = self.source(wire); source.begin_case("case-1")
                wire.add("a complete line from the current case")
                if failure == "identity": wire.identity_error = True
                if failure == "lost": wire.lost = True
                if failure == "disconnect": wire.disconnect = True
                if failure == "stopped": wire.capture["state"] = "idle"
                if failure == "epoch": wire.capture["startedMonotonicNs"] += 1
                if failure == "truncated": wire.events[0]["truncated"] = True
                if failure == "sequence": wire.events[0]["seq"] += 1
                with self.assertRaises(automation.DeviceAutomationError): source.read()
                self.assertFalse(source.case_status()["complete"])
                with self.assertRaises(automation.DeviceAutomationError): source.begin_case("case-2")
                self.assertEqual(sum(path == "/api/capture/start" for _, path, _ in wire.requests), 1)

    def test_malformed_boundary_is_a_controlled_evidence_failure(self):
        wire = LogWire(); source = self.source(wire); wire.boundary_bad = True
        with self.assertRaises(automation.DeviceAutomationError): source.begin_case("case-1")
        self.assertFalse(source.case_status()["complete"])

    def test_lost_start_response_still_closes_only_the_known_capture_id(self):
        wire = LogWire()
        original_open = wire.open
        def lose_start_reply(request, timeout):
            response = original_open(request, timeout)
            if request.full_url.endswith("/api/capture/start"):
                raise urllib.error.URLError("reply lost after server start")
            return response
        with mock.patch("device_logviewer.urllib.request.build_opener", return_value=wire):
            source = dlv.LogViewerSource("http://127.0.0.1:8775", "ios", "hardware-1", "com.example.game")
        with mock.patch.object(wire, "open", side_effect=lose_start_reply):
            with self.assertRaises(automation.DeviceAutomationError): source.prepare()
            source.close()
        self.assertEqual(wire.requests[-1], ("POST", "/api/capture/stop", {"captureId": source.capture_id}))

    def test_unknown_ownership_on_close_never_uses_legacy_stop(self):
        wire = LogWire(); source = self.source(wire)
        original_open = wire.open
        def absent(request, timeout):
            if request.full_url.endswith("/api/capture/stop"):
                original_open(request, timeout)
                raise urllib.error.HTTPError(request.full_url, 409, "ownership absent", {}, io.BytesIO(b""))
            return original_open(request, timeout)
        with mock.patch.object(wire, "open", side_effect=absent): source.close()
        self.assertFalse(any(path == "/api/stop" for _, path, _ in wire.requests))

    def test_unprepared_or_wrong_target_source_cannot_start_appium(self):
        wire = LogWire(); source = self.source(wire)
        config = {"platform": "android", "device_id": "other", "app_id": "com.example.game", "installed_app_confirmed": True}
        appium = Wire()
        with tempfile.TemporaryDirectory() as folder, mock.patch("device_automation.urllib.request.build_opener", return_value=appium):
            result = automation.run_suite(config, [{"steps": ["one"], "expected": "visible"}], folder, lambda *_: action(), log_source=source)
        self.assertTrue(result["fatal_error"])
        self.assertEqual(appium.requests, [])

    def test_runner_persists_owned_logs_and_late_disconnect_prevents_ui_pass(self):
        for disconnect in [False, True]:
            with self.subTest(disconnect=disconnect), tempfile.TemporaryDirectory() as folder:
                wire = LogWire("android"); source = self.source(wire); appium = Wire()
                config = {"platform": "android", "device_id": "hardware-1", "app_id": "com.example.game", "installed_app_confirmed": True}
                decisions = iter([action(), action("finish")])
                def decide(observation, path):
                    choice = next(decisions)
                    if choice["action"] == "tap": wire.add("observed application event after case boundary")
                    elif disconnect: wire.disconnect = True
                    return choice
                with mock.patch("device_automation.urllib.request.build_opener", return_value=appium):
                    result = automation.run_suite(config, [{"case_id": "one", "steps": ["tap"], "expected": "visible"}], folder, decide, log_source=source)
                self.assertEqual(result["status"], "needs_review" if disconnect else "passed")
                self.assertEqual(appium.log_calls, 0)
                self.assertFalse(any(path == "/api/capture/stop" for _, path, _ in wire.requests))
                evidence = json.loads((Path(folder) / "case-001/device-events.log").read_text())
                self.assertEqual(evidence["capture"]["captureId"], source.capture_id)
                self.assertEqual(evidence["complete"], not disconnect)
                self.assertIn("after case boundary", (Path(folder) / "case-001/device.log").read_text())


if __name__ == "__main__":
    unittest.main()
