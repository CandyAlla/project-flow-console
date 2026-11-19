"""Pinned local Mobile MCP adapter; only the host's bounded device actions are exposed.

The MCP subprocess is private to one run. Models never receive its unrestricted
tool set, and LogViewer continues to own the per-case log stream.
"""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import urllib.request

from device_automation import AppiumClient, DeviceAutomationError, _Cancelled, _NoRedirect, validate_config

VERSION = "1.0.14"
ROOT = Path(__file__).resolve().parent / ".runtime/mobile-mcp"
PACKAGE = ROOT / "node_modules/@mobilenext/mobile-mcp"
GO_IOS = ROOT / "bin/ios"
TOOLS = frozenset({"mobile_list_available_devices", "mobile_get_screen_size", "mobile_list_apps",
                   "mobile_get_foreground_app", "mobile_launch_app", "mobile_save_screenshot",
                   "mobile_click_on_screen_at_coordinates", "mobile_swipe_on_screen",
                   "mobile_type_keys", "mobile_press_button", "mobile_list_elements_on_screen"})


def available() -> bool:
    try:
        return (bool(shutil.which("node")) and (PACKAGE / "lib/index.js").is_file()
                and json.loads((PACKAGE / "package.json").read_text())["version"] == VERSION)
    except (OSError, ValueError, KeyError):
        return False


class StdioMcp:
    """Synchronous newline JSON-RPC with bounded reads, deadlines and cancellation."""
    def __init__(self, timeout=45, cancelled=lambda: False):
        self.timeout, self.cancelled = timeout, cancelled
        self.process = None
        self.buffer = b""
        self.sequence = 0

    def start(self, legacy_ios=False):
        if not available():
            raise DeviceAutomationError("Mobile MCP 1.0.14 尚未安装到本项目 .runtime/mobile-mcp。")
        environment = {key: value for key, value in os.environ.items() if key in {
            "PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "ANDROID_HOME", "ANDROID_SDK_ROOT", "DEVELOPER_DIR"}}
        environment["MOBILEMCP_DISABLE_TELEMETRY"] = "1"
        if legacy_ios:
            if not GO_IOS.is_file():
                raise DeviceAutomationError("Mobile MCP iOS 兼容方式缺少项目内 go-ios。")
            environment.update(MOBILEMCP_LEGACY_ROBOT="1", GO_IOS_PATH=str(GO_IOS))
        self.process = subprocess.Popen([shutil.which("node"), str(PACKAGE / "lib/index.js")],
            cwd=ROOT, env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, start_new_session=True)
        response = self.rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "devconductor-device-runner", "version": "1"}})
        if not isinstance(response, dict) or not response.get("protocolVersion"):
            raise DeviceAutomationError("Mobile MCP initialization failed.")
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def send(self, message):
        if not self.process or self.process.poll() is not None:
            raise DeviceAutomationError("Mobile MCP process is not running.")
        try:
            self.process.stdin.write(json.dumps(message, allow_nan=False).encode() + b"\n")
            self.process.stdin.flush()
        except (OSError, BrokenPipeError) as exc:
            raise DeviceAutomationError("Mobile MCP connection closed.") from exc

    def rpc(self, method, params):
        if self.cancelled():
            raise _Cancelled("Device test cancelled.")
        self.sequence += 1
        request_id = self.sequence
        self.send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + self.timeout
        with selectors.DefaultSelector() as selector:
            selector.register(self.process.stdout, selectors.EVENT_READ)
            while True:
                if self.cancelled():
                    raise _Cancelled("Device test cancelled.")
                if time.monotonic() >= deadline:
                    raise DeviceAutomationError("Mobile MCP request timed out; no automatic action replay.")
                while b"\n" in self.buffer:
                    raw, self.buffer = self.buffer.split(b"\n", 1)
                    if not raw.strip():
                        continue
                    try:
                        message = json.loads(raw)
                    except ValueError as exc:
                        raise DeviceAutomationError("Mobile MCP returned invalid JSON-RPC.") from exc
                    if not isinstance(message, dict):
                        raise DeviceAutomationError("Mobile MCP returned invalid JSON-RPC.")
                    if message.get("id") != request_id:
                        continue
                    if "error" in message:
                        raise DeviceAutomationError("Mobile MCP rejected the requested operation.")
                    if "result" not in message:
                        raise DeviceAutomationError("Mobile MCP response has no result.")
                    return message["result"]
                if not selector.select(0.1):
                    continue
                chunk = os.read(self.process.stdout.fileno(), 65536)
                if not chunk:
                    raise DeviceAutomationError("Mobile MCP closed before returning a result.")
                self.buffer += chunk
                if len(self.buffer) > 2 * 1024 * 1024:
                    raise DeviceAutomationError("Mobile MCP response exceeded the size limit.")

    def call(self, name, arguments):
        if name not in TOOLS:
            raise DeviceAutomationError("Unsupported Mobile MCP operation.")
        result = self.rpc("tools/call", {"name": name, "arguments": arguments})
        if not isinstance(result, dict) or not isinstance(result.get("content"), list):
            raise DeviceAutomationError("Mobile MCP returned invalid tool content.")
        text = "\n".join(item.get("text", "") for item in result["content"]
                         if isinstance(item, dict) and item.get("type") == "text")
        if result.get("isError"):
            # Only local operation errors, with common secret forms removed.
            text = re.sub(r"(?i)(Bearer\s+|(?:token|password|api_key)\s*[=:]\s*)[^\s,]+", r"\1***", text)
            raise DeviceAutomationError("Mobile MCP: " + text[:700])
        return text

    def close(self):
        if self.process:
            if self.process.poll() is None:
                os.killpg(self.process.pid, signal.SIGTERM)
                try:
                    self.process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    os.killpg(self.process.pid, signal.SIGKILL)
                    self.process.wait(timeout=2)
            for pipe in (self.process.stdin, self.process.stdout):
                pipe.close()
            self.process = None


class MobileMcpClient:
    observation_constraints = ("Mobile MCP swipes must be exactly horizontal or vertical. "
        "Swipe duration is the native backend default; duration_ms is only a requested value. "
        "Use screenshot coordinates scaled to the reported viewport.")

    def __init__(self, config):
        self.config = validate_config(config)
        self.cancelled = lambda: False
        self.transport = StdioMcp(self.config["request_timeout"], lambda: self.cancelled())
        self.forward = None
        self.fixed_forward = None
        self.wda_uuid = ""

    def tool(self, name, **arguments):
        if self.cancelled():
            raise _Cancelled("Device test cancelled.")
        return self.transport.call(name, {"device": self.config["device_id"], **arguments})

    def start(self):
        if self.config["platform"] == "android":
            # BlueStacks can report itself as a Samsung real device upstream.
            # Independently verify the selected host inventory before trusting
            # MCP's type label or allowing a real-device acceptance run.
            from device_discovery import verify_device_kind
            try:
                verify_device_kind("android", self.config["device_id"], self.config["device_kind"])
            except (ValueError, RuntimeError) as exc:
                raise DeviceAutomationError(str(exc)) from exc
        self.transport.start(legacy_ios=self.config["platform"] == "ios")
        try:
            listing = json.loads(self.transport.call("mobile_list_available_devices", {}))
            devices = listing["devices"]
        except (ValueError, TypeError, KeyError) as exc:
            raise DeviceAutomationError("Mobile MCP device inventory is invalid.") from exc
        if not isinstance(devices, list):
            raise DeviceAutomationError("Mobile MCP device inventory is invalid.")
        matches = [d for d in devices if isinstance(d, dict) and d.get("id") == self.config["device_id"]]
        match = matches[0] if len(matches) == 1 else None
        allowed_types = {"real"} if self.config["device_kind"] == "real" else {"real", "emulator", "simulator"}
        if (not match or match.get("platform") != self.config["platform"]
                or match.get("type") not in allowed_types or match.get("state") != "online"):
            raise DeviceAutomationError("Mobile MCP 未找到所选类型的在线设备；请刷新设备后重试。")
        if self.config["platform"] == "ios":
            self._verify_wda_device()
        apps = self.tool("mobile_list_apps")
        if "(" + self.config["app_id"] + ")" not in apps:
            raise DeviceAutomationError("The confirmed target app is not installed on the selected phone.")

    def close(self):
        try:
            self.transport.close()
        finally:
            for forward in (self.forward, self.fixed_forward):
                if forward and forward.poll() is None:
                    os.killpg(forward.pid, signal.SIGTERM)
                    try:
                        forward.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        os.killpg(forward.pid, signal.SIGKILL)
                        forward.wait(timeout=2)
            self.forward = self.fixed_forward = None

    @staticmethod
    def _port_open(port):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=.3):
                return True
        except OSError:
            return False

    def _wda_read(self, port, endpoint):
        if self.cancelled():
            raise _Cancelled("Device test cancelled.")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        try:
            with opener.open(f"http://127.0.0.1:{port}" + endpoint, timeout=3) as response:
                raw = response.read(128 * 1024 + 1)
            if len(raw) > 128 * 1024:
                raise ValueError()
            value = json.loads(raw)["value"]
            if not isinstance(value, dict) or value.get("error"):
                raise ValueError()
            return value
        except (OSError, ValueError, KeyError) as exc:
            raise DeviceAutomationError("无法读取 WDA 设备身份或前台应用；未发送点击。") from exc

    def _verify_wda_device(self):
        # Legacy MCP always uses 8100. Independently forward the selected UDID
        # and compare WDA's vendor identity before trusting that shared port.
        if not self._port_open(8100):
            self.fixed_forward = subprocess.Popen([str(GO_IOS), "--udid=" + self.config["device_id"],
                "forward", "8100", "8100"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True)
            deadline = time.monotonic() + 3
            while not self._port_open(8100) and time.monotonic() < deadline:
                if self.cancelled():
                    raise _Cancelled("Device test cancelled.")
                if self.fixed_forward.poll() is not None:
                    raise DeviceAutomationError("无法为所选 iPhone 建立 WDA 8100 转发。")
                time.sleep(.05)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.forward = subprocess.Popen([str(GO_IOS), "--udid=" + self.config["device_id"],
            "forward", str(port), "8100"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True)
        selected = None
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if self.forward.poll() is not None:
                break
            try:
                selected = self._wda_read(port, "/wda/device/info")
                break
            except DeviceAutomationError:
                if self.cancelled():
                    raise _Cancelled("Device test cancelled.")
                time.sleep(.1)
        current = self._wda_read(8100, "/wda/device/info")
        if (not selected or not selected.get("uuid") or selected["uuid"] == "unknown"
                or selected.get("isSimulator") is not False or current.get("isSimulator") is not False
                or selected["uuid"] != current.get("uuid")):
            raise DeviceAutomationError("WDA 8100 未核实绑定到所选 iPhone；未操作手机。")
        self.wda_uuid = selected["uuid"]

    def viewport(self):
        match = re.fullmatch(r"Screen size is (\d+)x(\d+) pixels", self.tool("mobile_get_screen_size").strip())
        if not match or any(not 1 <= int(n) <= 16000 for n in match.groups()):
            raise DeviceAutomationError("Mobile MCP returned invalid viewport dimensions.")
        return {"width": int(match[1]), "height": int(match[2])}

    def screenshot(self, path):
        path = Path(path).resolve()
        if path.suffix != ".png":
            raise DeviceAutomationError("Mobile MCP evidence must be PNG.")
        path.unlink(missing_ok=True)
        # MCP only permits writes under its cwd or temporary roots. Task
        # evidence lives elsewhere; capture privately, then let the host's PNG
        # validator write the requested evidence path without widening MCP's
        # directory permissions.
        with tempfile.TemporaryDirectory(prefix="pfc-mcp-screen-") as folder:
            captured = Path(folder).resolve() / "screen.png"
            self.tool("mobile_save_screenshot", saveTo=str(captured))
            if not captured.is_file() or captured.stat().st_size > self.config["max_screenshot_bytes"]:
                raise DeviceAutomationError("Mobile MCP screenshot is absent or too large.")
            encoded = base64.b64encode(captured.read_bytes()).decode()
        # Use the same PNG integrity and dimension validation as Appium evidence.
        class ScreenshotResponse:
            config = self.config
            def call(self, *_):
                return encoded
        return AppiumClient.screenshot(ScreenshotResponse(), path)

    def app_state(self):
        if self.config["platform"] == "ios":
            identity = self._wda_read(8100, "/wda/device/info")
            if not self.wda_uuid or identity.get("uuid") != self.wda_uuid or identity.get("isSimulator") is not False:
                raise DeviceAutomationError("WDA 设备身份已变化；未发送手机操作。")
            app = self._wda_read(8100, "/wda/activeAppInfo").get("bundleId")
            if not isinstance(app, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", app):
                raise DeviceAutomationError("WDA could not verify the foreground application.")
            return 4 if app == self.config["app_id"] else 3
        value = self.tool("mobile_get_foreground_app").strip()
        match = re.fullmatch(r"Foreground app: .* \(([A-Za-z0-9_.:-]+)\)(?:, activity: .*)?", value)
        if not match:
            raise DeviceAutomationError("Mobile MCP could not verify the foreground application.")
        return 4 if match[1] == self.config["app_id"] else 3

    def activate(self):
        if self.app_state() != 4:
            self.tool("mobile_launch_app", packageName=self.config["app_id"])
        if self.app_state() != 4:
            raise DeviceAutomationError("The confirmed app could not be brought to the foreground.")

    def logs(self):
        raise DeviceAutomationError("Mobile MCP 验收需要独立 LogViewer 日志采集。")

    def act(self, action, cancelled):
        kind = action["action"]
        if kind in {"tap", "swipe", "text", "back"} and self.app_state() != 4:
            raise DeviceAutomationError("The target app left the foreground; no input was sent.")
        if kind == "tap":
            self.tool("mobile_click_on_screen_at_coordinates", x=action["x"], y=action["y"])
        elif kind == "swipe":
            dx, dy = action["end_x"] - action["x"], action["end_y"] - action["y"]
            if bool(dx) == bool(dy):
                raise DeviceAutomationError("Mobile MCP only supports nonzero, axis-aligned swipes.")
            direction = ("right" if dx > 0 else "left") if dx else ("down" if dy > 0 else "up")
            self.tool("mobile_swipe_on_screen", x=action["x"], y=action["y"], direction=direction, distance=abs(dx or dy))
            return {"duration_source": "native_backend_default", "requested_duration_ms": action["duration_ms"]}
        elif kind == "text":
            self.tool("mobile_type_keys", text=action["text"], submit=False)
        elif kind == "back":
            if self.config["platform"] != "android":
                raise DeviceAutomationError("iOS has no native Back action; use the visible Back button.")
            self.tool("mobile_press_button", button="BACK")
        elif kind == "launch":
            self.activate()
        elif kind == "wait":
            AppiumClient.act(self, action, cancelled)
