from __future__ import annotations

import copy
import io
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import device_discovery as discovery


def ios(identifier="core-one", udid="physical-001", **connection):
    # Shape checked against local Xcode 26 devicectl JSON. bootState is absent.
    return {"identifier": identifier,
            "hardwareProperties": {"platform": "iOS", "reality": "physical", "deviceType": "iPhone",
                                   "udid": udid, "marketingName": "iPhone 16e", "productType": "iPhone17,5"},
            "deviceProperties": {"name": "Fixture iPhone", "osVersionNumber": "26.3", "developerModeStatus": "enabled"},
            "connectionProperties": {"pairingState": "paired", "tunnelState": "connected", **connection}}


class ToolsFixture:
    def __init__(self):
        self.commands = []
        self.ios_devices = [ios()]
        # Apple's devicectl apps shape also has install URL/private flags; these
        # must never be exposed by discovery's result.
        self.ios_apps = [{"bundleIdentifier": "com.fixture.ios", "name": "Fixture Game",
                          "version": "1.17.0", "bundleVersion": "27", "appClip": False,
                          "url": "file:///private/container/private-install-path"}]
        self.android_devices = "List of devices attached\nphone-a device product:test model:Pixel_8 device:husky transport_id:1\n"
        self.qemu = "0"
        self.installed = "package:com.fixture.android\n"
        self.dump = "Packages:\n  Package [com.fixture.android] (ffff):\n    versionCode=19 minSdk=24 targetSdk=35\n    versionName=1.17.1\n    User 0: installed=true hidden=false\n"
        self.fail = None

    def run(self, command, **kwargs):
        self.commands.append(command)
        assert isinstance(command, list) and not kwargs.get("shell") and 0 < kwargs["timeout"] <= 20
        if self.fail:
            raise self.fail
        if "devicectl" in command:
            path = Path(command[command.index("--json-output") + 1])
            if command[-2:] == ["list", "devices"]:
                value = {"result": {"devices": self.ios_devices}}
            else:
                assert "--bundle-id" in command
                value = {"result": {"apps": self.ios_apps}}
            path.write_text(json.dumps(value))
            output = ""
        elif command[-2:] == ["devices", "-l"]:
            output = self.android_devices
        elif command[-2:] == ["getprop", "ro.kernel.qemu"]:
            output = self.qemu
        elif command[-2:] == ["getprop", "ro.build.version.release"]:
            output = "15\n"
        elif command[-2:] == ["am", "get-current-user"]:
            output = "0\n"
        elif "packages" in command:
            output = self.installed
        elif "dumpsys" in command:
            output = self.dump
        else:
            raise AssertionError(command)
        kwargs["stdout"].write(output.encode())
        return SimpleNamespace(returncode=0)


class HttpFixture:
    def __init__(self):
        self.urls = []
        self.log_ready = True
        self.appium_ready = True

    def open(self, request, timeout):
        self.urls.append(request.full_url)
        assert request.get_method() == "GET" and request.data is None and timeout <= 3
        if request.full_url.endswith("/api/status"):
            if not self.log_ready:
                raise OSError("fixture service unavailable")
            value = {"toolId": "device-log-viewer", "ownedCaptureApi": 1}
        else:
            assert request.full_url.endswith("/status")
            value = {"value": {"ready": self.appium_ready, "build": {"version": "3.9.0"}}}
        return io.BytesIO(json.dumps(value).encode())


class DeviceDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        settings = self.root / "ProjectSettings/ProjectSettings.asset"
        settings.parent.mkdir()
        settings.write_text("%YAML 1.1\nPlayerSettings:\n  bundleVersion: 9.9.9\n  applicationIdentifier:\n    Android: com.fixture.android\n    Standalone: com.unrelated.desktop\n    iPhone: com.fixture.ios\n  AndroidBundleVersionCode: 999\n")
        self.c = SimpleNamespace(PROJECT_PROFILE={})
        self.task = {"worktree": {"path": str(self.root)}}
        self.wire = ToolsFixture()
        self.http = HttpFixture()
        for patch in (mock.patch.object(discovery, "_tool", side_effect=lambda name: "/fixture/" + name),
                      mock.patch.object(discovery, "_BLUESTACKS_CONFIGS", (self.root / "bluestacks.conf",)),
                      mock.patch.object(discovery.subprocess, "run", side_effect=self.wire.run),
                      mock.patch.object(discovery.urllib.request, "build_opener", return_value=self.http)):
            patch.start()
            self.addCleanup(patch.stop)

    def prepare(self, platform="ios", **extra):
        return discovery.prepare(self.c, self.task, {"platform": platform,
            "deviceId": "physical-001" if platform == "ios" else "phone-a", **extra})

    def test_lists_physical_devices_and_explicit_android_emulators_with_dual_app_ids(self):
        sim = ios("sim-core", "SIMULATOR"); sim["hardwareProperties"]["reality"] = "simulated"
        self.wire.ios_devices.extend([ios("other-core", "physical-002"), sim, ios("lost", "old-phone", tunnelState="unavailable")])
        self.wire.android_devices += "emulator-5554 device model:sdk_gphone\nphone-b unauthorized model:Pixel_7\nphone-c offline\n"
        result = discovery.list_devices(self.c, self.task)
        self.assertEqual(result["defaults"]["appIds"], {"ios": "com.fixture.ios", "android": "com.fixture.android"})
        self.assertEqual(result["defaults"]["logSource"], "logviewer")
        self.assertEqual({d["deviceId"] for d in result["devices"]}, {"physical-001", "physical-002", "old-phone", "phone-a", "phone-b", "phone-c", "emulator-5554"})
        self.assertEqual(next(d for d in result["devices"] if d["deviceId"] == "emulator-5554")["deviceKind"], "emulator")
        self.assertFalse(any(d["available"] for d in result["devices"] if d["deviceId"] in {"old-phone", "phone-b", "phone-c"}))
        self.assertEqual(set(result["devices"][0]), {"platform", "deviceKind", "deviceId", "name", "model", "osVersion", "state", "available", "reason"})
        self.assertNotIn("core-one", json.dumps(result))

    def test_ios_prepare_maps_hardware_udid_and_observes_target_app_version(self):
        result = self.prepare(packageVersion="forged", installedBuildConfirmed=False)
        self.assertEqual(result["packageVersion"], "1.17.0 (27)")
        self.assertEqual(result["buildUrl"], "")
        self.assertEqual(result["buildIdentitySource"], "device_observed")
        self.assertFalse(result["packageCommitVerified"])
        self.assertFalse(result["readiness"]["driverSessionVerified"])
        self.assertEqual(result["installedApp"]["source"], "devicectl")
        self.assertNotIn("private-install-path", json.dumps(result))
        command = self.wire.commands[-1]
        self.assertEqual(command[-4:], ["--device", "core-one", "--bundle-id", "com.fixture.ios"])
        self.assertEqual(self.http.urls[-1], "http://127.0.0.1:8775/api/status")
        self.assertTrue(all("/session" not in url for url in self.http.urls))

    def test_android_prepare_uses_current_user_and_different_package_id(self):
        result = self.prepare("android")
        self.assertEqual(result["appId"], "com.fixture.android")
        self.assertEqual(result["packageVersion"], "1.17.1 (19)")
        self.assertEqual(result["installedApp"]["androidUserId"], 0)
        self.assertIn(["/fixture/adb", "-s", "phone-a", "shell", "pm", "list", "packages", "--user", "0", "com.fixture.android"], self.wire.commands)
        self.assertFalse(any("devicectl" in cmd for cmd in self.wire.commands))

    def test_prepare_reenumerates_and_rejects_missing_offline_unauthorized_and_ambiguous(self):
        for changed in ([], [ios(tunnelState="unavailable")], [ios(pairingState="unpaired")], [ios(), ios("other-core")]):
            with self.subTest(changed=changed):
                self.wire.ios_devices = changed
                with self.assertRaises(ValueError):
                    self.prepare()
        for state in ("offline", "unauthorized"):
            self.wire.android_devices = f"List of devices attached\nphone-a {state}\n"
            with self.assertRaises(ValueError):
                self.prepare("android")

    def test_emulator_with_network_serial_is_rejected_by_qemu_probe(self):
        self.wire.qemu = "1"
        with self.assertRaises(ValueError):
            self.prepare("android")
        self.assertFalse(any("dumpsys" in command for command in self.wire.commands))

    def test_explicit_qemu_emulator_reads_installed_version_and_marks_observation(self):
        self.wire.qemu = "1"
        result = self.prepare("android", deviceKind="emulator")
        self.assertEqual(result["deviceKind"], "emulator")
        self.assertEqual(result["installedApp"]["deviceKind"], "emulator")
        self.assertEqual(result["packageVersion"], "1.17.1 (19)")

    def test_bluestacks_loopback_is_identified_from_local_config_despite_samsung_model(self):
        (self.root / "bluestacks.conf").write_text('bst.instance.Tiramisu64.adb_port="5555"\n'
            'bst.instance.Tiramisu64.display_name="BlueStacks Air"\n')
        self.wire.android_devices = "List of devices attached\n127.0.0.1:5555 device model:SM_S928B\n"
        self.wire.qemu = ""
        row = discovery._android_devices()[0]
        self.assertEqual((row["deviceKind"], row["name"], row["available"]), ("emulator", "BlueStacks Air", True))
        with self.assertRaisesRegex(ValueError, "设备类型"):
            self.prepare("android", deviceId="127.0.0.1:5555")
        result = self.prepare("android", deviceId="127.0.0.1:5555", deviceKind="emulator")
        self.assertEqual(result["deviceName"], "BlueStacks Air")

    def test_unknown_loopback_fails_closed_but_wifi_real_phone_remains_usable(self):
        self.wire.android_devices = ("List of devices attached\n127.0.0.1:5555 device model:SM_S928B\n"
                                     "192.168.1.10:5555 device model:Pixel_8\n")
        first, second = discovery._android_devices()
        self.assertFalse(first["available"])
        self.assertIn("无法确认", first["reason"])
        self.assertTrue(second["available"])
        self.assertEqual(second["deviceKind"], "real")
        for kind in ("real", "emulator"):
            with self.assertRaises(ValueError):
                discovery.verify_device_kind("android", "127.0.0.1:5555", kind)

    def test_bluestacks_port_is_local_only_and_status_port_takes_precedence(self):
        (self.root / "bluestacks.conf").write_text('bst.instance.A.adb_port="5555"\n'
            'bst.instance.A.status.adb_port="5557"\n'
            'bst.instance.A.display_name="My Game"\n'
            'bst.instance.B.adb_port="99999"\n')
        self.assertEqual(discovery._bluestacks_ports(), {5557: "BlueStacks · My Game"})
        self.assertEqual(discovery.bluestacks_name("127.0.0.1:5557"), "BlueStacks · My Game")
        self.assertEqual(discovery.bluestacks_name("localhost:5557"), "BlueStacks · My Game")
        self.assertEqual(discovery.bluestacks_name("192.168.1.10:5557"), "")
        self.assertEqual(discovery.bluestacks_name("127.0.0.1:5555"), "")

    def test_known_bluestacks_stays_visible_offline_without_connecting_or_duplicates(self):
        (self.root / "bluestacks.conf").write_text('bst.instance.Tiramisu64.adb_port="5555"\n')
        rows = discovery._android_devices()
        blue = next(row for row in rows if row["deviceId"] == "127.0.0.1:5555")
        self.assertEqual((blue["deviceKind"], blue["state"], blue["available"]), ("emulator", "offline", False))
        self.assertIn("启动 BlueStacks", blue["reason"])
        self.assertIn("adb connect 127.0.0.1:5555", blue["reason"])
        self.assertFalse(any("connect" in command for command in self.wire.commands))
        with self.assertRaisesRegex(ValueError, "未发现已连接"):
            discovery.verify_device_kind("android", "127.0.0.1:5555", "emulator")
        self.wire.android_devices += "localhost:5555 device model:SM_S928B\n"
        blue_rows = [row for row in discovery._android_devices() if row["deviceKind"] == "emulator"]
        self.assertEqual(len(blue_rows), 1)
        self.assertEqual(blue_rows[0]["deviceId"], "localhost:5555")
        self.assertTrue(blue_rows[0]["available"])

    def test_verify_device_kind_rereads_and_rejects_changed_or_ambiguous_identity(self):
        self.assertEqual(discovery.verify_device_kind("android", "phone-a")["deviceKind"], "real")
        self.wire.qemu = "1"
        with self.assertRaisesRegex(ValueError, "设备类型"):
            discovery.verify_device_kind("android", "phone-a")
        self.assertEqual(discovery.verify_device_kind("android", "phone-a", "emulator")["deviceKind"], "emulator")
        self.wire.android_devices += "phone-a device model:Other\n"
        with self.assertRaisesRegex(ValueError, "不唯一"):
            discovery.verify_device_kind("android", "phone-a", "emulator")

    def test_ios_emulator_and_malformed_kinds_are_rejected_before_discovery(self):
        for kind in ("emulator", "unknown", [], None):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                self.prepare(deviceKind=kind)
        self.assertEqual(self.wire.commands, [])

    def test_uninstalled_and_incomplete_versions_never_use_project_or_input_version(self):
        for apps in ([], [{"bundleIdentifier": "com.fixture.ios", "version": "1.0"}]):
            self.wire.ios_apps = apps
            with self.assertRaises((ValueError, RuntimeError)):
                self.prepare(packageVersion="9.9 (999)")
        self.wire.installed = "package:com.fixture.android.other\n"
        with self.assertRaises(ValueError):
            self.prepare("android")
        self.wire.installed = "package:com.fixture.android\n"
        self.wire.dump = self.wire.dump.replace("versionName=1.17.1", "versionName=null")
        with self.assertRaises(RuntimeError):
            self.prepare("android")

    def test_optional_project_configuration_and_advanced_app_override(self):
        self.c.PROJECT_PROFILE = {"deviceAcceptance": {"appIds": {"ios": "com.profile.ios"}, "logSource": "appium"}}
        self.wire.ios_apps[0]["bundleIdentifier"] = "com.advanced.ios"
        result = self.prepare(appId="com.advanced.ios", buildUrl="https://example.test/build")
        self.assertEqual(result["appId"], "com.advanced.ios")
        self.assertEqual(result["logSource"], "appium")
        self.assertEqual(discovery.list_devices(self.c, self.task)["defaults"]["appIds"]["ios"], "com.profile.ios")
        self.assertFalse(any("8775" in url for url in self.http.urls))

    def test_missing_tools_return_per_platform_warnings_without_processes(self):
        with mock.patch.object(discovery, "_tool", return_value=None):
            result = discovery.list_devices(self.c, self.task)
            self.assertEqual(result["devices"], [])
            self.assertEqual(len(result["warnings"]), 2)
            with self.assertRaisesRegex(ValueError, "xcrun"):
                self.prepare()
        self.assertEqual(self.wire.commands, [])

    def test_auto_logviewer_fallback_but_explicit_failure_blocks(self):
        self.http.log_ready = False
        result = discovery.list_devices(self.c, self.task)
        self.assertEqual(result["defaults"]["logSource"], "appium")
        self.assertTrue(result["warnings"])
        with self.assertRaises(RuntimeError):
            self.prepare(logSource="logviewer")
        self.c.PROJECT_PROFILE = {"deviceAcceptance": {"logSource": "logviewer"}}
        with self.assertRaises(RuntimeError):
            self.prepare()

    def test_appium_readiness_and_untrusted_urls_ids_fail_closed(self):
        self.http.appium_ready = False
        with self.assertRaisesRegex(RuntimeError, "Appium"):
            self.prepare()
        for payload in ({"appiumUrl": "http://example.com:4723"}, {"logviewerUrl": "http://user:pass@127.0.0.1:8775"},
                        {"appId": "com.fixture;touch /tmp/no"}, {"deviceId": "-s other"}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.prepare(**payload)
        with self.assertRaises(ValueError):
            discovery._NoRedirect().redirect_request(None, None, 302, "redirect", {}, "http://example.test/")

    def test_identity_cannot_be_truncated_and_build_links_cannot_include_credentials(self):
        self.wire.ios_devices[0]["hardwareProperties"]["udid"] = "a" * 201
        self.assertEqual(discovery._ios_devices(), [])
        self.wire.ios_devices = [ios()]
        for link in ("javascript:alert(1)", "https://user:secret@example.test/build", "http://example.test:invalid/build"):
            with self.subTest(link=link), self.assertRaises(ValueError):
                self.prepare(buildUrl=link)
        self.c.PROJECT_PROFILE = {"deviceAcceptance": {"appIds": {"ios": "com." + "a" * 201}}}
        with self.assertRaises(ValueError):
            discovery.list_devices(self.c, self.task)

    def test_command_timeout_and_errors_do_not_expose_tool_output(self):
        self.wire.fail = subprocess.TimeoutExpired(["fixture", "private-argument"], 15, output=b"private-output")
        result = discovery.list_devices(self.c, self.task)
        self.assertEqual(result["devices"], [])
        self.assertNotIn("private", json.dumps(result))
        self.assertTrue(all("超时" in warning for warning in result["warnings"]))

    def test_malformed_request_and_configuration_types_are_controlled_errors(self):
        for payload in ({"platform": []}, {"platform": "ios", "deviceId": []},
                        {"platform": "ios", "deviceId": "physical-001", "logSource": ["appium"]}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                discovery.prepare(self.c, self.task, payload)
        for options in ({"appIds": {"ios": True}}, {"logSource": ["appium"]}):
            self.c.PROJECT_PROFILE = {"deviceAcceptance": options}
            with self.subTest(options=options), self.assertRaises(ValueError):
                discovery.list_devices(self.c, self.task)


if __name__ == "__main__":
    unittest.main()
