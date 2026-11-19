"""Opt-in local Chrome tab focus. Never opens tabs or executes page JavaScript."""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import threading
from urllib.parse import parse_qsl, urlsplit

from task_manager import ManagerError


_FOCUS_LOCK = threading.Lock()
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_HOST = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[1-9][0-9]{0,4})?")
_PROJECT = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_TIMEOUT = 10

# URL is an argv value, never part of this program. Chrome's own dictionary is
# used only to read URLs/IDs and select an existing tab/window.
_SCRIPT = '''on run argv
    set targetURL to item 1 of argv
    if application "Google Chrome" is not running then return "not_running"
    tell application "Google Chrome"
        set matchingWindowID to missing value
        set matchingTabID to missing value
        considering case
            repeat with chromeWindow in windows
                repeat with chromeTab in tabs of chromeWindow
                    set tabURL to URL of chromeTab
                    if tabURL is targetURL then
                        if matchingTabID is not missing value then return "ambiguous"
                        set matchingWindowID to id of chromeWindow
                        set matchingTabID to id of chromeTab
                    end if
                end repeat
            end repeat
            if matchingTabID is missing value then return "not_found"
            set targetWindow to window id matchingWindowID
            set tabIndex to 0
            repeat with chromeTab in tabs of targetWindow
                set tabIndex to tabIndex + 1
                if id of chromeTab is matchingTabID then
                    set tabURL to URL of chromeTab
                    if tabURL is not targetURL then return "not_found"
                    set active tab index of targetWindow to tabIndex
                    set minimized of targetWindow to false
                    set index of targetWindow to 1
                    activate
                    repeat 10 times
                        if frontmost then
                            if id of active tab of window 1 is matchingTabID then
                                set activeURL to URL of active tab of window 1
                                if activeURL is targetURL then return "focused"
                            end if
                        end if
                        delay 0.05
                    end repeat
                    return "not_focused"
                end if
            end repeat
        end considering
    end tell
    return "not_found"
end run
'''


def native_focus_enabled(root: Path | str) -> bool:
    """Separate, strict local opt-in; malformed settings disable native control."""
    try:
        path = Path(root) / "settings.json"
        if path.stat().st_size > 64 * 1024:
            return False
        settings = json.loads(path.read_text(encoding="utf-8"))
        return (isinstance(settings, dict) and settings.get("enabled") is True
                and settings.get("nativeBrowserFocus") is True)
    except (OSError, UnicodeError, ValueError):
        return False


def validate_focus_url(href: object, host: object, project_id: str, server_port: object) -> str:
    """Accept only an exact local task URL carrying a receiver's fresh focus ID."""
    invalid = ManagerError("切换标签页链接无效，请从本地管理页重新打开任务。")
    if (not isinstance(href, str) or len(href) > 2048
            or not isinstance(host, str) or not _HOST.fullmatch(host)
            or not _PROJECT.fullmatch(project_id)
            or type(server_port) is not int or not 1 <= server_port <= 65535
            or any(ord(char) < 33 or ord(char) > 126 for char in href)
            or "\\" in href or "%" in href):
        raise invalid
    try:
        url = urlsplit(href)
        origin = urlsplit("http://" + host)
        if (url.scheme != "http" or url.netloc != host or url.path != "/"
                or url.username is not None or url.password is not None
                or (url.port or 80) != (origin.port or 80)
                or (origin.port or 80) != server_port
                or not re.fullmatch("dc-focus=" + _UUID, url.fragment)):
            raise invalid
        pairs = parse_qsl(url.query, keep_blank_values=True, strict_parsing=True)
        fields = dict(pairs)
        if (len(pairs) != 2 or len(fields) != 2
                or fields.get("project") != project_id
                or set(fields) not in ({"project", "task"}, {"project", "newRequirement"})
                or not re.fullmatch(_UUID, fields.get("task", fields.get("newRequirement", "")))):
            raise invalid
    except (ValueError, TypeError):
        raise invalid from None
    return href


def focus_chrome_tab(href: str) -> dict[str, object]:
    """Focus one URL-validated existing Chrome tab; fail rather than queue focus."""
    if sys.platform != "darwin":
        raise ManagerError("自动切换标签页目前仅支持 macOS 上的 Google Chrome。", 501)
    if not _FOCUS_LOCK.acquire(blocking=False):
        raise ManagerError("正在切换另一个标签页，请稍后重试。", 409)
    try:
        try:
            result = subprocess.run(
                ["/usr/bin/osascript", "-", href], input=_SCRIPT,
                text=True, capture_output=True, timeout=_TIMEOUT, check=False,
            )
        except subprocess.TimeoutExpired:
            raise ManagerError("切换 Google Chrome 标签页超时，请检查系统授权后重试。", 504) from None
        except OSError:
            raise ManagerError("无法调用本机浏览器控制，请检查 macOS 服务环境。", 503) from None
        if result.returncode:
            if re.search(r"(?<!\d)-1743(?!\d)", result.stderr):
                raise ManagerError(
                    "macOS 未允许当前服务控制 Google Chrome，请在系统设置 → 隐私与安全性 → 自动化中授权后重试。", 403)
            if re.search(r"(?<!\d)-1712(?!\d)", result.stderr):
                raise ManagerError("Google Chrome 响应超时，请稍后重试。", 504)
            raise ManagerError("Google Chrome 未完成标签页切换，请确认浏览器仍在运行后重试。", 502)
        outcome = result.stdout.strip()
        errors = {
            "not_running": ("Google Chrome 尚未运行，请先打开任务页。", 404),
            "not_found": ("Google Chrome 中未找到刚打开的任务标签页，请重新点击任务。", 404),
            "ambiguous": ("多个 Chrome 标签页使用了同一任务定位链接，请关闭重复页面后重试。", 409),
            "not_focused": ("任务标签页已定位，但 macOS 未将其切到前台，请手动切换。", 409),
        }
        if outcome in errors:
            message, status = errors[outcome]
            raise ManagerError(message, status)
        if outcome != "focused":
            raise ManagerError("未收到 Google Chrome 的切换确认，请手动切换任务页。", 502)
        return {"ok": True, "focused": True, "browser": "Google Chrome"}
    finally:
        _FOCUS_LOCK.release()
