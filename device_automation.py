"""Bounded, evidence-producing Appium runner for an already installed app.

The caller owns model invocation and workflow approval. This module only accepts
the small action vocabulary below; it never accepts arbitrary capabilities,
scripts, shell commands, app packages, or remote Appium hosts.
"""
from __future__ import annotations

import base64
import copy
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import struct
import time
import unicodedata
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request


class DeviceAutomationError(ValueError):
    """A configuration, device, protocol, or evidence failure."""


class DeviceDecisionRetry(DeviceAutomationError):
    """A recoverable model-only failure; no device action was accepted."""

    def __init__(self, message: str, *, category: str = "transport"):
        super().__init__(message)
        self.category = category if category in {"transport", "timeout", "format"} else "transport"


class _Cancelled(DeviceAutomationError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise DeviceAutomationError("Appium redirects are not allowed.")


ACTION_FIELDS = frozenset({"action", "reason", "x", "y", "end_x", "end_y", "duration_ms",
                           "text", "status", "observed", "evidence", "completed_steps", "log_assertions",
                           "preconditions_met", "expected_result_met", "step_assertions", "target_assertions"})
ACTIONS = frozenset({"tap", "swipe", "text", "back", "launch", "wait", "finish"})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _number(value: Any, name: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise DeviceAutomationError(f"{name} must be a finite number.")
    if not minimum <= value <= maximum:
        raise DeviceAutomationError(f"{name} must be between {minimum} and {maximum}.")
    return value


def validate_config(config: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(config, dict):
        raise DeviceAutomationError("Device configuration must be an object.")
    value = dict(config)
    backend = value.get("automation_backend", "appium")
    if not isinstance(backend, str) or backend not in {"appium", "mobile_mcp"}:
        raise DeviceAutomationError("Unknown device automation backend.")
    value["automation_backend"] = backend
    url = value.get("appium_url", "http://127.0.0.1:4723") if backend == "appium" else "http://127.0.0.1:4723"
    if not isinstance(url, str) or any(ord(char) < 33 for char in url):
        raise DeviceAutomationError("Appium URL must be a literal loopback HTTP address.")
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise DeviceAutomationError("Invalid Appium URL.") from exc
    if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "::1"}
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or "?" in url or "#" in url
            or parsed.path not in {"", "/", "/wd/hub", "/wd/hub/"}
            or port is None or not 1 <= port <= 65535):
        raise DeviceAutomationError("Use http://127.0.0.1:PORT (or [::1]), optionally /wd/hub; credentials and redirects are prohibited.")
    value["appium_url"] = url.rstrip("/")
    if value.get("platform") not in {"android", "ios"}:
        raise DeviceAutomationError("platform must be android or ios.")
    kind = value.get("device_kind", "real")
    if not isinstance(kind, str) or kind not in {"real", "emulator"}:
        raise DeviceAutomationError("device_kind must be real or emulator.")
    if kind == "emulator" and value["platform"] != "android":
        raise DeviceAutomationError("Only Android emulators are supported.")
    value["device_kind"] = kind
    for name in ("device_id", "app_id"):
        field = value.get(name)
        if not isinstance(field, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", field):
            raise DeviceAutomationError(f"An explicit valid {name} is required.")
    if value.get("installed_app_confirmed") is not True:
        raise DeviceAutomationError("Confirm the intended build is already installed before running device tests.")
    for name, default, low, high in (("max_steps_per_case", 30, 1, 100),
                                    ("request_timeout", 45, 1, 60),
                                    ("max_screenshot_bytes", 8 * 1024 * 1024, 1024, 16 * 1024 * 1024)):
        value[name] = _number(value.get(name, default), name, low, high)
    if int(value["max_steps_per_case"]) != value["max_steps_per_case"]:
        raise DeviceAutomationError("max_steps_per_case must be an integer.")
    value["max_steps_per_case"] = int(value["max_steps_per_case"])
    value["max_screenshot_bytes"] = int(value["max_screenshot_bytes"])
    return value


def validate_action(action: Any, width: int, height: int) -> dict[str, Any]:
    if not isinstance(action, dict) or action.get("action") not in ACTIONS:
        raise DeviceAutomationError("The model returned an unsupported device action.")
    if set(action) - ACTION_FIELDS:
        raise DeviceAutomationError("The action contains unsupported fields.")
    result = copy.deepcopy(action)
    kind = result["action"]
    for name in ("reason", "text", "observed"):
        text = result.get(name, "")
        if not isinstance(text, str) or len(text) > (4000 if name != "text" else 2000):
            raise DeviceAutomationError(f"Invalid action {name}.")
    if not result.get("observed", "").strip():
        raise DeviceAutomationError("Every decision must record concrete facts observed in the current screenshot before any action.")
    target_assertions = result.get("target_assertions", [])
    if not isinstance(target_assertions, list) or len(target_assertions) > 10:
        raise DeviceAutomationError("Invalid target assertions.")
    for assertion in target_assertions:
        if (not isinstance(assertion, dict)
                or set(assertion) != {"observation_index", "visible_texts", "observed"}
                or type(assertion["observation_index"]) is not int or assertion["observation_index"] < 0
                or not isinstance(assertion["observed"], str) or len(assertion["observed"]) > 2000
                or not isinstance(assertion["visible_texts"], list) or len(assertion["visible_texts"]) > 30
                or any(not isinstance(text, str) or not text.strip() or len(text) > 300
                       for text in assertion["visible_texts"])):
            raise DeviceAutomationError("Target assertions need an actual screenshot index and its visible target text.")
    if kind in {"tap", "swipe"}:
        for name, limit in (("x", width), ("y", height)):
            _number(result.get(name), name, 0, limit - 1)
            if int(result[name]) != result[name]:
                raise DeviceAutomationError("Coordinates must be integer viewport points.")
        if kind == "swipe":
            for name, limit in (("end_x", width), ("end_y", height)):
                _number(result.get(name), name, 0, limit - 1)
                if int(result[name]) != result[name]:
                    raise DeviceAutomationError("Coordinates must be integer viewport points.")
    if kind in {"swipe", "wait"}:
        _number(result.get("duration_ms"), "duration_ms", 1, 5000)
    if kind == "text" and not result.get("text"):
        raise DeviceAutomationError("Text input cannot be empty.")
    if kind == "finish":
        if result.get("status") not in {"passed", "failed", "needs_review", "blocked"}:
            raise DeviceAutomationError("Invalid finish status.")
        evidence = result.get("evidence", [])
        if not isinstance(evidence, list) or len(evidence) > 30 or any(not isinstance(item, str) or len(item) > 2000 for item in evidence):
            raise DeviceAutomationError("Invalid model evidence.")
        completed = result.get("completed_steps", [])
        if not isinstance(completed, list) or len(completed) > 200 or any(type(item) is not int or item < 0 for item in completed):
            raise DeviceAutomationError("Invalid completed_steps.")
        assertions = result.get("log_assertions", [])
        if not isinstance(assertions, list) or len(assertions) > 100:
            raise DeviceAutomationError("Invalid log assertions.")
        for assertion in assertions:
            if (not isinstance(assertion, dict) or set(assertion) != {"expectation", "quote"}
                    or any(not isinstance(assertion[key], str) or len(assertion[key]) > 4000 for key in assertion)):
                raise DeviceAutomationError("Log assertions must contain expectation and quote strings.")
        for name in ("preconditions_met", "expected_result_met"):
            if type(result.get(name)) is not bool:
                raise DeviceAutomationError(f"finish requires a boolean {name}.")
        step_assertions = result.get("step_assertions", [])
        if not isinstance(step_assertions, list) or len(step_assertions) > 200:
            raise DeviceAutomationError("Invalid step assertions.")
        for assertion in step_assertions:
            if (not isinstance(assertion, dict)
                    or set(assertion) != {"step_index", "action_indexes", "observation_indexes", "observed"}
                    or type(assertion["step_index"]) is not int or assertion["step_index"] < 0
                    or not isinstance(assertion["observed"], str) or len(assertion["observed"]) > 2000):
                raise DeviceAutomationError("Each step assertion needs a step index, action and observation references, and observed result.")
            for name in ("action_indexes", "observation_indexes"):
                if (not isinstance(assertion[name], list) or len(assertion[name]) > 100
                        or any(type(item) is not int or item < 0 for item in assertion[name])):
                    raise DeviceAutomationError("Step evidence indexes must be nonnegative integers.")
    return result


class AppiumClient:
    def __init__(self, config: dict[str, Any]):
        self.config = validate_config(config)
        self.base_url = self.config["appium_url"]
        self.session_id = ""
        self.cancelled: Callable[[], bool] = lambda: False
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        if method != "DELETE" and self.cancelled():
            raise _Cancelled("Device test cancelled.")
        if not path.startswith("/") or ".." in path or any(char in path for char in "?#\\"):
            raise DeviceAutomationError("Invalid Appium endpoint.")
        body = json.dumps(payload, allow_nan=False).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(self.base_url + path, data=body, method=method,
                                         headers={"Content-Type": "application/json", "Accept": "application/json"})
        limit = max(1024 * 1024, self.config["max_screenshot_bytes"] * 4 // 3 + 8192)
        try:
            with self.opener.open(request, timeout=self.config["request_timeout"]) as response:
                raw = response.read(limit + 1)
        except urllib.error.HTTPError as exc:
            # Do not include arbitrary server responses or credentials in task state.
            code = exc.code
            exc.close()
            raise DeviceAutomationError(f"Appium {method} {path.rsplit('/', 1)[-1]} returned HTTP {code}.") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise DeviceAutomationError("Cannot reach the local Appium service or its request timed out.") from exc
        if len(raw) > limit:
            raise DeviceAutomationError("Appium response exceeded the size limit.")
        try:
            value = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise DeviceAutomationError("Appium returned invalid JSON.") from exc
        if not isinstance(value, dict) or "value" not in value:
            raise DeviceAutomationError("Appium returned an invalid W3C response.")
        value = value["value"]
        if isinstance(value, dict) and value.get("error"):
            raise DeviceAutomationError("Appium command failed: " + str(value["error"])[:100])
        return value

    def start(self) -> None:
        config = self.config
        ios = config["platform"] == "ios"
        capabilities = {"platformName": "iOS" if ios else "Android",
                        "appium:automationName": "XCUITest" if ios else "UiAutomator2",
                        "appium:udid": config["device_id"], "appium:noReset": True,
                        "appium:fullReset": False, "appium:autoLaunch": False,
                        "appium:newCommandTimeout": 300,
                        "appium:bundleId" if ios else "appium:appPackage": config["app_id"]}
        if ios:
            capabilities["appium:shouldTerminateApp"] = False
        else:
            capabilities["appium:dontStopAppOnReset"] = True
        value = self.request("POST", "/session", {"capabilities": {"alwaysMatch": capabilities, "firstMatch": [{}]}})
        if not isinstance(value, dict) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", str(value.get("sessionId", ""))):
            raise DeviceAutomationError("Appium did not return a valid session ID.")
        self.session_id = value["sessionId"]
        returned = value.get("capabilities") or {}
        if isinstance(returned, dict):
            actual_id = returned.get("appium:udid", returned.get("udid"))
            if actual_id and actual_id != config["device_id"]:
                raise DeviceAutomationError("Appium created a session for a different device.")

    def call(self, method: str, suffix: str, payload: dict[str, Any] | None = None) -> Any:
        if not self.session_id:
            raise DeviceAutomationError("No device session exists.")
        return self.request(method, "/session/" + self.session_id + suffix, payload)

    def close(self) -> None:
        if self.session_id:
            try:
                self.call("DELETE", "")
            finally:
                self.session_id = ""

    def screenshot(self, path: Path) -> dict[str, int]:
        value = self.call("GET", "/screenshot")
        if not isinstance(value, str) or len(value) > self.config["max_screenshot_bytes"] * 4 // 3 + 8:
            raise DeviceAutomationError("Screenshot is absent or exceeds the size limit.")
        try:
            data = base64.b64decode(value, validate=True)
        except (ValueError, TypeError) as exc:
            raise DeviceAutomationError("Screenshot is not valid base64.") from exc
        if (len(data) > self.config["max_screenshot_bytes"] or len(data) < 45
                or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR"
                or data[-8:-4] != b"IEND"):
            raise DeviceAutomationError("Screenshot is not a bounded PNG image.")
        width, height = struct.unpack(">II", data[16:24])
        if not 1 <= width <= 16000 or not 1 <= height <= 16000:
            raise DeviceAutomationError("Screenshot dimensions are invalid.")
        path.write_bytes(data)
        return {"width": width, "height": height}

    def viewport(self) -> dict[str, int]:
        value = self.call("GET", "/window/rect")
        if not isinstance(value, dict):
            raise DeviceAutomationError("Appium returned no viewport dimensions.")
        return {key: int(_number(value.get(key), key, 1, 16000)) for key in ("width", "height")}

    def logs(self) -> list[str]:
        value = self.call("POST", "/log", {"type": "syslog" if self.config["platform"] == "ios" else "logcat"})
        if not isinstance(value, list) or len(value) > 20000:
            raise DeviceAutomationError("Appium returned invalid device logs.")
        if any(not isinstance(item, dict) or not isinstance(item.get("message"), str) for item in value):
            raise DeviceAutomationError("Appium returned invalid device log entries.")
        return [item["message"] for item in value]

    def app_state(self) -> int:
        key = "bundleId" if self.config["platform"] == "ios" else "appId"
        state = self.call("POST", "/appium/device/app_state", {key: self.config["app_id"]})
        if type(state) is not int or state not in range(5):
            raise DeviceAutomationError("Appium returned an invalid application state.")
        return state

    def activate(self) -> None:
        ios = self.config["platform"] == "ios"
        state = self.app_state()
        if state == 0:
            raise DeviceAutomationError("The confirmed target app is not installed on this device.")
        script = "mobile: launchApp" if ios and state == 1 else "mobile: activateApp"
        arguments = {"bundleId" if ios else "appId": self.config["app_id"]}
        self.call("POST", "/execute/sync", {"script": script, "args": [arguments]})
        if self.app_state() != 4:
            raise DeviceAutomationError("The target app could not be brought to the foreground.")

    def act(self, action: dict[str, Any], cancelled: Callable[[], bool]) -> None:
        kind = action["action"]
        if kind in {"tap", "swipe"}:
            pointer = [{"type": "pointerMove", "duration": 0, "origin": "viewport", "x": action["x"], "y": action["y"]},
                       {"type": "pointerDown", "button": 0}, {"type": "pause", "duration": 100}]
            if kind == "swipe":
                pointer.append({"type": "pointerMove", "duration": int(action["duration_ms"]), "origin": "viewport",
                                "x": action["end_x"], "y": action["end_y"]})
            pointer.append({"type": "pointerUp", "button": 0})
            self.call("POST", "/actions", {"actions": [{"type": "pointer", "id": "finger", "parameters": {"pointerType": "touch"}, "actions": pointer}]})
        elif kind == "text":
            element = self.call("GET", "/element/active")
            element_id = element.get("element-6066-11e4-a52e-4f735466cecf") if isinstance(element, dict) else None
            if not isinstance(element_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", element_id):
                raise DeviceAutomationError("Focus an editable element before typing.")
            self.call("POST", "/element/" + element_id + "/value", {"text": action["text"]})
        elif kind == "back":
            if self.config["platform"] != "android":
                raise DeviceAutomationError("iOS has no universal native Back action; use the app's visible Back button.")
            self.call("POST", "/back", {})
        elif kind == "launch":
            self.activate()
        elif kind == "wait":
            end = time.monotonic() + action["duration_ms"] / 1000
            while time.monotonic() < end:
                if cancelled():
                    raise _Cancelled("Device test cancelled.")
                time.sleep(min(0.1, max(0, end - time.monotonic())))


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str) and item.strip()]
    return []


def _target_text(value: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).casefold()


def _target_evidence_error(action: dict[str, Any], case: dict[str, Any], record: dict[str, Any]) -> str:
    """Bind a visual verdict to its declared target and an actual current image.

    This checks evidence provenance and scope, not the truth of pixels through
    an independent OCR engine. The original screenshot remains reviewable.
    Neighboring cards may share a frame; only the verdict's target assertion and
    failure explanation are restricted to the declared test subject.
    """
    automation = case.get("automation")
    if not isinstance(automation, dict) or "target" not in automation:
        return ""
    target = automation["target"]
    if not isinstance(target, dict) or not _strings(target.get("requiredTexts")):
        return "测试目标缺少可核对的标识文字，不能自动判定通过或失败。"
    observations = [item for item in record.get("observations", [])
                    if isinstance(item, dict) and not item.get("visual_unavailable")
                    and isinstance(item.get("observed"), str) and item["observed"].strip()]
    if not observations:
        return "未保留当前测试目标的有效截图观测，结果需复核。"
    current = observations[-1]
    if (record.get("app_state") != 4 or not isinstance(current.get("path"), str)
            or not Path(current["path"]).is_file()):
        return "目标应用不在前台或对应截图缺失，不能确认测试目标。"
    forbidden = [_target_text(text) for text in _strings(target.get("forbiddenTargets"))]
    if action.get("status") == "failed":
        failure = _target_text(action.get("reason", "") + "\n" + "\n".join(action.get("evidence", [])))
        if any(text in failure for text in forbidden):
            return "失败依据指向本用例范围外的控件；已保留截图，需复核目标后再判定。"
    # The first required label names the subject; later labels identify its
    # controls. Merely listing those labels is insufficient to bind a defect.
    required = _strings(target.get("requiredTexts"))
    identity = _target_text(required[0])
    anchors = {_target_text(text) for text in required}
    facts = _target_text(current["observed"])
    failure_reason = _target_text(action.get("reason", ""))
    if action.get("status") == "failed" and (identity not in failure_reason or failure_reason not in facts):
        return "失败说明未明确绑定当前截图中的测试目标及实际异常；已转为待复核。"
    for assertion in action.get("target_assertions", []):
        if assertion["observation_index"] != current.get("index") or not assertion["observed"].strip():
            continue
        words = {_target_text(text) for text in assertion["visible_texts"]}
        subject = _target_text(assertion["observed"])
        if (anchors.issubset(words) and all(text in facts for text in words)
                and identity in subject and subject in facts
                and (action.get("status") != "failed" or failure_reason in subject)
                and not any(text in subject for text in forbidden)):
            return ""
    return "尚无当前截图中指定目标及其标识文字的完整证据；不能用其他实验卡片或历史截图代替。"


def _finish_status(action: dict[str, Any], case: dict[str, Any], record: dict[str, Any], logs: list[str]) -> tuple[str, str]:
    status, reason = action["status"], action.get("reason", "") or action.get("observed", "")
    if status in {"passed", "failed"}:
        error = _target_evidence_error(action, case, record)
        if error:
            record["verdict_guard"] = "target_unconfirmed"
            return "needs_review", error
    if status != "passed":
        return status, reason or "The model could not establish a pass."
    if not action["preconditions_met"] or not action["expected_result_met"]:
        return "needs_review", "The required preconditions or expected result were not established."
    if record.get("app_state") != 4:
        return "needs_review", "The target app is not in the foreground at the final observation."
    if not record["steps"] or not action.get("observed", "").strip() or not any(item.strip() for item in action.get("evidence", [])):
        return "needs_review", "A pass requires actual actions, screenshots, and a concrete observed result."
    expected_steps = set(range(len(_strings(case.get("steps")))))
    if not expected_steps or not str(case.get("expected") or "").strip():
        return "needs_review", "The case needs explicit steps and an expected result before a pass can be established."
    if expected_steps - set(action.get("completed_steps", [])):
        return "needs_review", "Not every test step has been reported as executed."
    for step_index in expected_steps:
        supported = False
        observations = {item.get("index"): item for item in record.get("observations", [])
                        if isinstance(item, dict) and not item.get("visual_unavailable")
                        and isinstance(item.get("observed"), str) and item["observed"].strip()}
        for assertion in action.get("step_assertions", []):
            if assertion["step_index"] != step_index or not assertion["observed"].strip():
                continue
            action_indexes = assertion["action_indexes"]
            observation_indexes = assertion["observation_indexes"]
            if not action_indexes or not observation_indexes:
                continue
            if any(index >= len(record["steps"]) or record["steps"][index]["status"] != "executed"
                   or record["steps"][index].get("origin") == "transport_retry" for index in action_indexes):
                continue
            if any(index < 1 or index not in observations for index in observation_indexes):
                continue
            if max(observation_indexes) < max(action_indexes) + 1:
                continue
            supported = True
        if not supported:
            return "needs_review", f"Test step {step_index + 1} lacks references to actual actions and subsequent screenshots."
    expected_logs = _strings(case.get("expected_logs"))
    if expected_logs and record["log_errors"]:
        return "needs_review", "Required log capture was incomplete; review the preserved evidence."
    log_text = "\n".join(logs)
    log_lines = {line.strip() for entry in logs for line in entry.splitlines() if line.strip()}
    for expected in expected_logs:
        matched = any(item["expectation"] == expected and len(item["quote"].strip()) >= 16
                      and item["quote"].strip() in log_lines for item in action.get("log_assertions", []))
        if not matched:
            return "needs_review", "No verified log quote supports: " + expected[:300]
    for signal in _strings(case.get("failure_signals")):
        if signal in log_text:
            return "failed", "A declared failure signal was observed in device logs: " + signal[:300]
    return "passed", reason or action["observed"]


def run_suite(config: dict[str, Any], cases: list[dict[str, Any]], evidence_dir: Path | str,
              decide: Callable[[dict[str, Any], Path], dict[str, Any]],
              emit: Callable[[dict[str, Any]], None] | None = None,
              cancelled: Callable[[], bool] | None = None, *, log_source: Any | None = None) -> dict[str, Any]:
    """Run one platform serially; model-generated pass is distinct from approval.

    ``decide`` receives untrusted visual/log observations. It must not execute
    actions itself. Coordinates are viewport points (not screenshot pixels).
    The caller should arrange model timeouts and cancellation as appropriate.
    An injected log source is prepared and closed by the caller before/after
    this suite. The runner never starts an iOS console or takes another owner.
    """
    config = validate_config(config)
    if config["automation_backend"] == "mobile_mcp" and getattr(log_source, "name", None) != "logviewer":
        raise DeviceAutomationError("Mobile MCP 验收必须保留 LogViewer 日志采集。")
    if not isinstance(cases, list) or not cases or len(cases) > 200 or any(not isinstance(case, dict) for case in cases):
        raise DeviceAutomationError("Supply 1–200 explicit test cases.")
    directory = Path(evidence_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    cancelled = cancelled or (lambda: False)
    emit = emit or (lambda _event: None)
    suite_start = time.monotonic()
    result: dict[str, Any] = {"status": "running", "platform": config["platform"], "device_id": config["device_id"],
                              "automation_backend": config["automation_backend"], "device_kind": config["device_kind"], "timings": {},
                              "app_id": config["app_id"], "started_at": _now(), "finished_at": "", "cases": [],
                              "cleanup_error": "", "fatal_error": False}
    for index, case in enumerate(cases):
        result["cases"].append({"index": index, "case_id": str(case.get("case_id") or case.get("caseId") or f"case-{index + 1}"),
                                "title": str(case.get("title") or f"Case {index + 1}"), "required": case.get("required") is not False,
                                "status": "pending", "reason": "", "steps": [], "observations": [], "evidence": [], "logs": [],
                                "log_errors": [], "model_retries": []})

    def publish(event_type: str, record: dict[str, Any] | None = None) -> None:
        snapshot = directory / "run-result.json"
        temporary = directory / "run-result.json.tmp"
        temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(snapshot)
        event: dict[str, Any] = {"type": event_type, "status": result["status"], "platform": config["platform"],
                                 "device_kind": config["device_kind"]}
        if record is not None:
            event.update(case_id=record["case_id"], case=copy.deepcopy(record))
        emit(event)

    def check_cancelled() -> None:
        if cancelled():
            raise _Cancelled("Device test cancelled.")

    if config["automation_backend"] == "mobile_mcp":
        from device_mobile_mcp import MobileMcpClient
        client = MobileMcpClient(config)
    else:
        client = AppiumClient(config)
    client.cancelled = cancelled
    active: dict[str, Any] | None = None

    def timed(name, operation, *args):
        before = time.monotonic()
        try:
            return operation(*args)
        finally:
            elapsed = round((time.monotonic() - before) * 1000, 3)
            targets = [result] + ([active] if active is not None else [])
            for target in targets:
                durations = target.setdefault("timings", {})
                durations[name + "_ms"] = round(durations.get(name + "_ms", 0) + elapsed, 3)
    try:
        publish("suite_started")
        check_cancelled()
        if log_source is not None:
            log_source.assert_matches(config)
            result["log_source"] = {"name": log_source.name, "capture": log_source.metadata()}
        timed("connect", client.start)
        check_cancelled()
        timed("activate", client.activate)
        for index, case in enumerate(cases):
            check_cancelled()
            active = result["cases"][index]
            active["status"] = "running"
            active["started_at"] = _now()
            case_dir = directory / f"case-{index + 1:03d}"
            case_dir.mkdir(exist_ok=True)
            logs: list[str] = []
            log_path = case_dir / "device.log"
            log_path.write_text("", encoding="utf-8")
            active["evidence"].append({"type": "log", "path": str(log_path), "label": "Device logs captured during this case"})
            event_path = case_dir / "device-events.log"
            if log_source is not None:
                active["evidence"].append({"type": "log", "path": str(event_path), "label": "LogViewer capture identity, case boundary and sequenced events"})

            def persist_logs() -> None:
                log_path.write_text("\n".join(logs), encoding="utf-8")
                active["logs"] = logs[-1000:]
                if log_source is not None:
                    active["log_capture"] = log_source.case_status()
                    event_path.write_text(json.dumps(log_source.evidence(), ensure_ascii=False, indent=2), encoding="utf-8")

            def collect_logs() -> None:
                try:
                    incoming = timed("logs", log_source.read if log_source is not None else client.logs)
                    if sum(len(line) + 1 for line in logs + incoming) > 2 * 1024 * 1024:
                        raise DeviceAutomationError("Per-case log limit exceeded; required log evidence is incomplete.")
                    logs.extend(incoming)
                except DeviceAutomationError as exc:
                    if str(exc) not in active["log_errors"]:
                        active["log_errors"].append(str(exc))
                persist_logs()

            try:
                # Flush old entries so a previous case cannot satisfy this case.
                if log_source is not None:
                    log_source.begin_case(f"{index}:{active['case_id']}")
                else:
                    client.logs()
            except DeviceAutomationError as exc:
                active["log_errors"].append(str(exc))
            persist_logs()
            publish("case_started", active)
            try:
                action_count = 0
                # Two host waits preserve the action/observation index mapping
                # without spending the case's actual model-action allowance.
                for step_index in range(config["max_steps_per_case"] + 3):
                    check_cancelled()
                    viewport = timed("viewport", client.viewport)
                    image_path = case_dir / f"observation-{step_index:03d}.png"
                    dimensions = timed("screenshot", client.screenshot, image_path)
                    active["app_state"] = timed("app_state", client.app_state)
                    active["evidence"].append({"type": "screenshot", "path": str(image_path), "label": f"Observation {step_index}"})
                    if active["steps"]:
                        active["steps"][-1]["after"] = str(image_path)
                    collect_logs()
                    publish("observation", active)
                    check_cancelled()
                    observation = {"platform": config["platform"], "device_id": config["device_id"], "app_id": config["app_id"],
                                   "device_kind": config["device_kind"],
                                   "case": copy.deepcopy(case), "case_index": index, "step_index": step_index,
                                   "viewport": viewport, "screenshot": dimensions,
                                   "coordinate_system": "integer viewport points; scale screenshot pixels to viewport width/height",
                                   "history": copy.deepcopy(active["steps"]), "observations": copy.deepcopy(active["observations"]),
                                   "logs": logs[-1000:],
                                   "log_errors": list(active["log_errors"]), "max_steps": config["max_steps_per_case"],
                                   "app_state": active["app_state"],
                                   "backend_constraints": getattr(client, "observation_constraints", ""),
                                   "action_semantics": {"launch": "Bring the installed app to the foreground; this does not terminate or cold-restart it.",
                                                        "back": "Android Back navigation; this does not inject a crash or a storage-write interruption.",
                                                        "tap": "Tap the visible UI; a board cell tap cannot substitute for a persistence write-point failure."},
                                   "model_recovery": copy.deepcopy(active["model_retries"][-1:]),
                                   "pass_requirements": "Confirm the test preconditions and expected result; login, inaccessible features, missing test data, or an external app are not passes. Reference actual action and subsequent observation indexes for every case step. Quote complete captured log lines (at least 16 characters) for required logs."}
                    try:
                        decision = timed("decision", decide, observation, image_path)
                    except DeviceDecisionRetry as exc:
                        check_cancelled()
                        active["observations"].append({"index": step_index, "path": str(image_path),
                                                       "observed": "", "visual_unavailable": True})
                        labels = {"transport": "模型连接中断", "timeout": "模型判断超时", "format": "模型返回格式错误"}
                        label = labels[exc.category]
                        if len(active["model_retries"]) >= 2:
                            active["blocker_category"] = "model_" + exc.category
                            raise DeviceAutomationError(label + "，已达到本条用例 2 次重试上限；未重复手机动作：" + str(exc)[:1000]) from exc
                        retry = {"attempt": len(active["model_retries"]) + 1, "category": exc.category, "reason": str(exc)[:1200],
                                 "screenshot": str(image_path), "at": _now()}
                        active["model_retries"].append(retry)
                        host_wait = {"action": "wait", "duration_ms": 1000,
                                     "reason": label + "；等待后重新截图判断，不重复已执行动作。", "observed": ""}
                        step = {"index": step_index, "origin": "transport_retry", "action": host_wait,
                                "before": str(image_path), "status": "running", "at": retry["at"]}
                        active["steps"].append(step)
                        publish("model_retry", active)
                        timed("action", client.act, host_wait, cancelled)
                        step["status"] = "executed"
                        publish("action_finished", active)
                        continue
                    action = validate_action(decision, viewport["width"], viewport["height"])
                    check_cancelled()
                    active["observations"].append({"index": step_index, "path": str(image_path), "observed": action["observed"]})
                    publish("observation_recorded", active)
                    if action["action"] == "finish":
                        # The model can take time; check the owned stream again
                        # before recording a terminal pass, without relaunching.
                        if log_source is not None:
                            collect_logs()
                        active["model_result"] = action
                        active["status"], active["reason"] = _finish_status(action, case, active, logs)
                        if log_source is not None and active["log_errors"] and active["status"] == "passed":
                            active["status"], active["reason"] = "needs_review", "LogViewer capture became incomplete; review the preserved capture errors."
                        break
                    if action_count == config["max_steps_per_case"]:
                        active["status"], active["reason"] = "needs_review", "The action limit was reached before a supported result."
                        break
                    step = {"index": step_index, "action": action, "before": str(image_path), "status": "running", "at": _now()}
                    active["steps"].append(step)
                    action_count += 1
                    publish("action_started", active)
                    details = timed("action", client.act, action, cancelled)
                    if details:
                        step["execution_details"] = details
                    step["status"] = "executed"
                    publish("action_finished", active)
                active["finished_at"] = _now()
                publish("case_finished", active)
            except _Cancelled:
                raise
            except Exception as exc:
                active["status"], active["reason"] = "blocked", str(exc)[:1000]
                if active["steps"] and active["steps"][-1]["status"] == "running":
                    active["steps"][-1]["status"] = "failed"
                    if not cancelled():
                        try:
                            failure_image = case_dir / "action-error.png"
                            client.screenshot(failure_image)
                            active["steps"][-1]["after"] = str(failure_image)
                            active["evidence"].append({"type": "screenshot", "path": str(failure_image), "label": "After action error"})
                        except DeviceAutomationError:
                            pass
                active["finished_at"] = _now()
                publish("case_finished", active)
        statuses = {record["status"] for record in result["cases"]}
        result["status"] = next((status for status in ("blocked", "failed", "needs_review") if status in statuses), "passed")
    except _Cancelled as exc:
        result["status"] = "cancelled"
        for record in result["cases"]:
            if record["status"] in {"pending", "running"}:
                record["status"], record["reason"] = "blocked", str(exc)
    except Exception as exc:
        result["status"], result["reason"] = "blocked", str(exc)[:1000]
        result["fatal_error"] = True
        for record in result["cases"]:
            if record["status"] in {"pending", "running"}:
                record["status"], record["reason"] = "blocked", result["reason"]
    finally:
        active = None
        try:
            timed("cleanup", client.close)
        except Exception as exc:
            result["cleanup_error"] = str(exc)[:1000]
            if result["status"] == "passed":
                result["status"] = "needs_review"
        result["finished_at"] = _now()
        result["timings"]["total_ms"] = round((time.monotonic() - suite_start) * 1000, 3)
        publish("suite_finished")
    return result
