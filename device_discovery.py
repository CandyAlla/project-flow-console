"""Read-only phone/emulator discovery and installed-app preflight.

No session, application launch, install, reset, or device-state mutation lives
here. Installed version facts do not establish a relationship to a Git commit.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import ipaddress
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from device_automation import validate_config
from device_logviewer import validate_base_url

_APP_ID = re.compile(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_-]+)+")
_DEVICE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}")
_LIMIT = 4 * 1024 * 1024
_BLUESTACKS_CONFIGS = (
    Path("/Users/Shared/Library/Application Support/BlueStacks/bluestacks.conf"),
    Path.home() / "Library/Application Support/BlueStacks/bluestacks.conf",
)


def _text(value, limit=200):
    return str(value).strip()[:limit] if isinstance(value, (str, int)) and not isinstance(value, bool) else ""


def _identity(value):
    # Never silently turn an overlong/malformed identity into another valid ID.
    return value.strip() if isinstance(value, str) else ""


def _tool(name):
    found = shutil.which(name)
    candidates = ([found] if found else []) + (["/usr/bin/xcrun"] if name == "xcrun" else [
        "/opt/homebrew/bin/adb", "/usr/local/bin/adb", str(Path.home() / "Library/Android/sdk/platform-tools/adb"),
        *[str(Path(os.environ[key]).expanduser() / "platform-tools/adb") for key in ("ANDROID_HOME", "ANDROID_SDK_ROOT") if os.environ.get(key)],
    ])
    return next((str(Path(path)) for path in candidates if Path(path).is_file() and os.access(path, os.X_OK)), None)


def _run(command, label, timeout=15):
    # Fixed argv only. Keep diagnostic envelopes/private device details out of
    # errors returned to the browser, and bound output before loading it.
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        try:
            result = subprocess.run(command, stdout=stdout, stderr=stderr, timeout=timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(label + "超时，请检查连接后重试。") from exc
        except OSError as exc:
            raise RuntimeError(label + "失败，请检查本机工具安装。") from exc
        if result.returncode:
            raise RuntimeError(label + f"失败（退出码 {result.returncode}），请检查连接、授权和工具配置。")
        stdout.seek(0)
        raw = stdout.read(_LIMIT + 1)
        if len(raw) > _LIMIT:
            raise RuntimeError(label + "输出超出上限。")
        return raw.decode("utf-8", errors="replace")


def _devicectl(tool, arguments):
    with tempfile.TemporaryDirectory(prefix="pfc-device-discovery-") as tmp:
        path = Path(tmp) / "result.json"
        _run([tool, "devicectl", "--quiet", "--timeout", "15", "--json-output", str(path), *arguments],
             "读取 iOS 设备信息", timeout=20)
        try:
            if path.stat().st_size > _LIMIT:
                raise ValueError
            value = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(value, dict) or (value.get("info") or {}).get("outcome", "success") != "success":
                raise ValueError
            return value
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            raise RuntimeError("iOS 工具返回的数据无法识别。") from exc


def _records(payload, key):
    root = payload.get("result", payload)
    values = root.get(key, []) if isinstance(root, dict) else []
    if isinstance(values, dict):
        values = list(values.values())
    if not isinstance(values, list):
        raise RuntimeError("设备工具返回的数据格式不受支持。")
    return [value for value in values if isinstance(value, dict)]


def _ios_devices():
    tool = _tool("xcrun")
    if not tool:
        raise RuntimeError("未找到 Xcode 的 xcrun；iOS 设备发现不可用。")
    result = []
    for item in _records(_devicectl(tool, ["list", "devices"]), "devices"):
        hardware = item.get("hardwareProperties") or {}
        props = item.get("deviceProperties") or {}
        connection = item.get("connectionProperties") or {}
        if not all(isinstance(value, dict) for value in (hardware, props, connection)):
            continue
        if _text(hardware.get("platform")).lower() != "ios" or _text(hardware.get("reality")).lower() != "physical":
            continue
        device_id, core_id = _identity(hardware.get("udid")), _identity(item.get("identifier"))
        if not _DEVICE_ID.fullmatch(device_id) or not _DEVICE_ID.fullmatch(core_id):
            continue
        paired = _text(connection.get("pairingState")).lower() == "paired"
        connected = _text(connection.get("tunnelState")).lower() == "connected"
        boot = _text(props.get("bootState")).lower()
        available = paired and connected and boot not in {"shutdown", "disconnected"}
        state = "device" if available else "unauthorized" if not paired else "disconnected"
        reason = "" if available else "请在手机上信任此电脑并完成配对。" if not paired else "手机未连接或连接不可用，请连接并解锁后刷新。"
        result.append({"platform": "ios", "deviceKind": "real", "deviceId": device_id, "name": _text(props.get("name")) or "iPhone",
                       "model": _text(hardware.get("marketingName") or hardware.get("productType")),
                       "osVersion": _text(props.get("osVersionNumber") or props.get("osVersion")),
                       "state": state, "available": available, "reason": reason, "_coreId": core_id, "_tool": tool})
    return result


def _bluestacks_ports():
    """Read only known local config files; never infer BlueStacks from a Samsung model."""
    ports = {}
    for path in _BLUESTACKS_CONFIGS:
        try:
            if path.stat().st_size > _LIMIT:
                continue
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        instances = {}
        for line in content.splitlines():
            match = re.fullmatch(r'bst\.instance\.([A-Za-z0-9_-]+)\.(adb_port|status\.adb_port|display_name)="([^"\r\n]*)"', line)
            if match:
                instances.setdefault(match[1], {})[match[2]] = match[3]
        for instance in instances.values():
            port = instance.get("status.adb_port") or instance.get("adb_port", "")
            if port.isdigit() and 1 <= int(port) <= 65535:
                name = _text(instance.get("display_name"))
                ports[int(port)] = name if "bluestacks" in name.lower() else "BlueStacks" + (" · " + name if name else "")
    return ports


def _loopback_port(device_id):
    match = re.fullmatch(r"([^:]+):(\d{1,5})", device_id)
    if not match:
        return None
    try:
        loopback = match[1] == "localhost" or ipaddress.ip_address(match[1]).is_loopback
    except ValueError:
        loopback = False
    return int(match[2]) if loopback else None


def bluestacks_name(device_id, ports=None):
    return (ports if ports is not None else _bluestacks_ports()).get(_loopback_port(device_id), "")


def normalize_device_kind(value="real", platform=None):
    if not isinstance(value, str) or value not in {"real", "emulator"}:
        raise ValueError("设备类型只能是真机或 Android 模拟器。")
    if value == "emulator" and platform == "ios":
        raise ValueError("iOS 仅支持真机；模拟器选项仅用于 Android。")
    return value


def _android_devices():
    tool = _tool("adb")
    if not tool:
        raise RuntimeError("未找到 adb；请安装 Android Platform Tools 后连接 Android 手机。")
    result = []
    blue_ports = _bluestacks_ports()
    for line in _run([tool, "devices", "-l"], "读取 Android 设备").splitlines():
        fields = line.split()
        if len(fields) < 2 or fields[0] in {"List", "*"}:
            continue
        device_id, state = fields[:2]
        if not _DEVICE_ID.fullmatch(device_id):
            continue
        blue_name = bluestacks_name(device_id, blue_ports)
        kind = "emulator" if device_id.startswith("emulator-") or blue_name else "real"
        metadata = dict(field.split(":", 1) for field in fields[2:] if ":" in field)
        available, version = state == "device", ""
        reason = "" if available else "请在手机上允许 USB 调试。" if state == "unauthorized" else "Android 手机离线或未授权，请重新连接后刷新。"
        if available:
            try:
                qemu = _run([tool, "-s", device_id, "shell", "getprop", "ro.kernel.qemu"], "确认 Android 设备类型").strip()
                if qemu == "1":
                    kind = "emulator"
                if kind == "real" and _loopback_port(device_id) is not None:
                    raise RuntimeError("无法确认本机 TCP 设备类型；未识别到对应的 BlueStacks 配置，不能将其作为真机验收。请检查模拟器 ADB 配置后刷新。")
                version = _text(_run([tool, "-s", device_id, "shell", "getprop", "ro.build.version.release"], "读取 Android 系统版本"))
            except RuntimeError as exc:
                state, available, reason = "unavailable", False, str(exc)
        model = _text(metadata.get("model")).replace("_", " ")
        result.append({"platform": "android", "deviceKind": kind, "deviceId": device_id, "name": blue_name or model or device_id,
                       "model": model, "osVersion": version, "state": state, "available": available, "reason": reason, "_tool": tool})
    observed_ports = {_loopback_port(device["deviceId"]) for device in result}
    for port, name in blue_ports.items():
        if port not in observed_ports:
            device_id = f"127.0.0.1:{port}"
            result.append({"platform": "android", "deviceKind": "emulator", "deviceId": device_id, "name": name,
                           "model": "Android 模拟器", "osVersion": "", "state": "offline", "available": False,
                           "reason": "未发现已连接的 BlueStacks。请启动 BlueStacks 并开启 Android 调试后刷新；"
                                     f"若仍未连接，请执行 adb connect {device_id}。", "_tool": tool})
    return result


def _app_ids(c, task):
    profile = getattr(c, "PROJECT_PROFILE", {}) or {}
    options = profile.get("deviceAcceptance") or {}
    if not isinstance(options, dict) or not isinstance(options.get("appIds", {}), dict):
        raise ValueError("项目 deviceAcceptance.appIds 配置必须是对象。")
    configured = options.get("appIds", {})
    if any(configured.get(platform) is not None and not isinstance(configured.get(platform), str)
           for platform in ("ios", "android")):
        raise ValueError("项目双端包名必须是字符串。")
    result = {platform: _identity(configured.get(platform)) for platform in ("ios", "android")}
    root = (task.get("worktree") or {}).get("path") or profile.get("repoRoot")
    path = Path(root) / "ProjectSettings/ProjectSettings.asset" if root else None
    if path and path.is_file() and path.stat().st_size <= _LIMIT:
        content = path.read_text(encoding="utf-8")
        block = re.search(r"(?m)^([ \t]*)applicationIdentifier:[ \t]*\r?$", content)
        if block:
            indent = len(block.group(1))
            for line in content[block.end():].splitlines():
                if not line.strip():
                    continue
                if len(line) - len(line.lstrip()) <= indent:
                    break
                entry = re.match(r"\s*(Android|iPhone):\s*([^#\r\n]*)", line)
                if entry:
                    platform = "android" if entry[1] == "Android" else "ios"
                    if not result[platform]:
                        result[platform] = entry[2].strip().strip("\"'")
    for platform, app_id in result.items():
        if app_id and (len(app_id) > 200 or not _APP_ID.fullmatch(app_id)):
            raise ValueError(f"{platform} 项目包名格式无效，请检查 deviceAcceptance.appIds 或 Unity applicationIdentifier。")
    return result, options


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("本机设备服务不能重定向到其它地址。")


def _http_json(url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=3) as response:
            raw = response.read(128 * 1024 + 1)
        if len(raw) > 128 * 1024:
            raise ValueError("服务状态数据超出上限。")
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("服务状态数据格式无效。")
        return value
    except urllib.error.HTTPError as exc:
        exc.close()
        raise RuntimeError("本机服务状态查询失败。") from exc
    except (OSError, ValueError) as exc:
        raise RuntimeError("本机服务不可用或状态格式无效。") from exc


def _appium_url(value):
    return validate_config({"platform": "ios", "device_id": "discovery", "app_id": "com.example.discovery",
                            "installed_app_confirmed": True, "appium_url": value})["appium_url"]


def _check_logviewer(url):
    value = _http_json(validate_base_url(url) + "/api/status")
    if value.get("toolId") != "device-log-viewer" or value.get("ownedCaptureApi") != 1:
        raise RuntimeError("LogViewer 未提供隔离日志采集接口，请使用支持 ownedCaptureApi=1 的服务。")


def automation_backend(value="appium"):
    if not isinstance(value, str) or value not in {"appium", "mobile_mcp"}:
        raise ValueError("设备操作方式只能是 Appium 或 Mobile MCP。")
    return value


def require_mobile_mcp_available():
    # Installation inspection only: discovery must never start the MCP server,
    # create a device session, or launch the target app.
    try:
        from device_mobile_mcp import available
        installed = available()
    except ImportError:
        installed = False
    if not installed:
        raise RuntimeError("本机 Mobile MCP 尚未安装，请先完成本机工具配置；也可切回 Appium。")


def _defaults(c, task):
    app_ids, options = _app_ids(c, task)
    url = _appium_url(options.get("appiumUrl", "http://127.0.0.1:4723"))
    log_url = validate_base_url(options.get("logviewerUrl", "http://127.0.0.1:8775"))
    source = options.get("logSource")
    warnings = []
    if source is None:
        try:
            _check_logviewer(log_url)
            source = "logviewer"
        except RuntimeError:
            source = "appium"
            warnings.append("未检测到可用的本机 LogViewer，默认使用 Appium 日志；需要日志证据的用例仍须采集成功。")
    elif not isinstance(source, str) or source not in {"appium", "logviewer"}:
        raise ValueError("deviceAcceptance.logSource 只能是 appium 或 logviewer。")
    return {"appIds": app_ids, "appiumUrl": url, "logSource": source, "logviewerUrl": log_url}, warnings


def _enumerate(platform=None):
    devices, warnings = [], []
    for name, discover in (("ios", _ios_devices), ("android", _android_devices)):
        if platform and name != platform:
            continue
        try:
            devices.extend(discover())
        except (ValueError, RuntimeError) as exc:
            warnings.append(str(exc))
    return devices, warnings


def verify_device_kind(platform, device_id, expected_kind="real"):
    """Fresh identity/type check for queued or legacy manually entered targets."""
    kind = normalize_device_kind(expected_kind, platform)
    if platform not in ("ios", "android") or not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id):
        raise ValueError("设备平台或标识无效，请重新选择设备。")
    devices, issues = _enumerate(platform)
    matches = [device for device in devices if device.get("deviceId") == device_id]
    if len(matches) != 1:
        raise ValueError("所选设备已断开或身份不唯一。" + (" " + "; ".join(issues) if issues else ""))
    device = matches[0]
    if device.get("deviceKind", "real") != kind:
        raise ValueError("设备类型与当前选择不一致，请刷新设备列表后重新选择；模拟器不能作为真机验收。")
    if not device.get("available"):
        raise ValueError(device.get("reason") or "设备当前不可用。")
    return device


def list_devices(c, task):
    defaults, warnings = _defaults(c, task)
    devices, issues = _enumerate()
    return {"devices": [{key: value for key, value in item.items() if not key.startswith("_")}
                        for item in sorted(devices, key=lambda d: (not d["available"], d["platform"], d["name"], d["deviceId"]))],
            "warnings": warnings + issues, "defaults": defaults}


def _installed_ios(device, app_id):
    payload = _devicectl(device["_tool"], ["device", "info", "apps", "--device", device["_coreId"], "--bundle-id", app_id])
    reported_device = (payload.get("result") or {}).get("deviceIdentifier")
    if reported_device and reported_device not in {device["_coreId"], device["deviceId"]}:
        raise ValueError("iOS 应用查询返回了其它设备的身份，未使用该版本信息。")
    matches = [app for app in _records(payload, "apps") if app.get("bundleIdentifier") == app_id and not app.get("appClip")]
    if len(matches) != 1:
        raise ValueError("所选 iPhone 未安装目标应用，或应用身份无法唯一确认。请先安装测试包。")
    app = matches[0]
    return {"name": _text(app.get("name")), "version": _text(app.get("version")),
            "build": _text(app.get("bundleVersion")), "source": "devicectl"}


def _installed_android(device, app_id):
    prefix = [device["_tool"], "-s", device["deviceId"], "shell"]
    user = _run(prefix + ["am", "get-current-user"], "读取 Android 当前用户").strip()
    if not user.isdigit():
        raise RuntimeError("无法确认 Android 当前用户，未读取其它用户的安装信息。")
    installed = _run(prefix + ["pm", "list", "packages", "--user", user, app_id], "检查 Android 目标应用")
    if f"package:{app_id}" not in {line.strip() for line in installed.splitlines()}:
        raise ValueError("所选 Android 当前用户未安装目标应用，请先安装测试包。")
    dump = _run(prefix + ["dumpsys", "package", app_id], "读取 Android 应用版本")
    match = re.search(r"(?m)^\s*Package \[" + re.escape(app_id) + r"\][^\n]*\n", dump)
    if not match:
        raise RuntimeError("Android 目标应用版本数据格式无法识别。")
    block = re.split(r"(?m)^\s*Package \[", dump[match.end():], maxsplit=1)[0]
    version = re.search(r"(?m)^\s*versionName=([^\r\n]+)", block)
    build = re.search(r"(?m)^\s*versionCode=(\d+)\b", block)
    return {"name": app_id, "version": _text(version[1]) if version else "",
            "build": _text(build[1]) if build else "", "source": "adb", "androidUserId": int(user)}


def prepare(c, task, payload):
    if not isinstance(payload, dict) or payload.get("platform") not in ("ios", "android"):
        raise ValueError("请选择 iOS 真机、Android 真机或 Android 模拟器。")
    platform, device_id = payload["platform"], payload.get("deviceId")
    kind = normalize_device_kind(payload.get("deviceKind", "real"), platform)
    if not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id):
        raise ValueError("请选择有效的已连接手机。")
    backend = automation_backend(payload.get("automationBackend", "appium"))
    if backend == "mobile_mcp" and payload.get("logSource") != "logviewer":
        raise ValueError("Mobile MCP 方式需要选择 LogViewer 采集日志，请在高级设置选择 LogViewer。")
    defaults, warnings = _defaults(c, task)
    app_id = payload.get("appId") or defaults["appIds"][platform]
    if not isinstance(app_id, str) or len(app_id) > 200 or not _APP_ID.fullmatch(app_id):
        raise ValueError("无法自动确定目标应用包名，请在高级设置填写，或配置项目 deviceAcceptance.appIds。")
    appium_url = (_appium_url(payload.get("appiumUrl") or defaults["appiumUrl"])
                  if backend == "appium" else defaults["appiumUrl"])
    log_source = payload.get("logSource") or defaults["logSource"]
    log_url = validate_base_url(payload.get("logviewerUrl") or defaults["logviewerUrl"])
    if not isinstance(log_source, str) or log_source not in {"appium", "logviewer"}:
        raise ValueError("日志来源只能是 appium 或 logviewer。")
    devices, issues = _enumerate(platform)
    matches = [device for device in devices if device["deviceId"] == device_id]
    if len(matches) != 1:
        raise ValueError("所选设备已断开或身份不唯一。" + (" " + "; ".join(issues) if issues else ""))
    device = matches[0]
    if device.get("deviceKind", "real") != kind:
        raise ValueError("设备类型与当前选择不一致，请刷新设备列表后重新选择；模拟器不能作为真机验收。")
    if not device["available"]:
        raise ValueError(device["reason"])
    app = (_installed_ios if platform == "ios" else _installed_android)(device, app_id)
    if not app["version"] or not app["build"] or app["version"] in {"null", "None"}:
        raise RuntimeError("设备未返回完整的已安装版本和构建号，不能用项目版本或手填版本替代。")
    if backend == "appium":
        status = _http_json(appium_url + "/status").get("value")
        if not isinstance(status, dict) or status.get("ready") is not True:
            raise RuntimeError("本机 Appium 服务尚未就绪；此检查不会自动启动服务。")
    else:
        require_mobile_mcp_available()
    if log_source == "logviewer":
        _check_logviewer(log_url)  # Explicit selection never silently falls back.
    observed = {**app, "platform": platform, "deviceKind": kind, "deviceId": device_id, "appId": app_id,
                "deviceName": device["name"], "deviceModel": device["model"],
                "versionName": app["version"], "versionCode": app["build"],
                "observedAt": datetime.now(timezone.utc).isoformat()}
    build_url = payload.get("buildUrl") or ""
    if not isinstance(build_url, str) or len(build_url) > 1200 or any(ord(char) < 32 for char in build_url):
        raise ValueError("可选构建链接格式无效。")
    if build_url:
        try:
            parsed = urllib.parse.urlsplit(build_url)
            parsed.port
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError
        except ValueError as exc:
            raise ValueError("可选构建链接必须是无账号密码的 HTTP(S) 链接。") from exc
    return {"platform": platform, "deviceKind": kind, "deviceId": device_id, "deviceName": device["name"], "deviceModel": device["model"],
            "appId": app_id, "packageVersion": f"{app['version']} ({app['build']})", "buildUrl": build_url,
            "automationBackend": backend, "appiumUrl": appium_url, "logSource": log_source, "logviewerUrl": log_url,
            "installedApp": observed, "buildIdentitySource": "device_observed", "packageCommitVerified": False,
            "warnings": warnings, "readiness": {"appiumServerReachable": backend == "appium", "driverSessionVerified": False,
            "mobileMcpInstalled": backend == "mobile_mcp",
            "note": ("仅确认本机 Mobile MCP 已安装且 LogViewer 可达；MCP、WDA 和真机会话在实际执行时验证。"
                     if backend == "mobile_mcp" else "仅确认服务可达；XCUITest/UiAutomator2、WDA 和真机会话在实际执行时验证。")}}
