"""Owned Device Log Viewer capture; never starts/restarts capture inside a case.

HTTP polling uses server sequence numbers rather than the lossy browser SSE.
Boundaries are host receipt fences, not a claim about application event time.
The caller prepares before Appium/test setup, and closes in its own finally.
"""
from __future__ import annotations

import copy
import json
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from device_automation import DeviceAutomationError


def validate_base_url(url: str) -> str:
    if not isinstance(url, str) or any(ord(char) < 33 for char in url):
        raise DeviceAutomationError("LogViewer requires a literal loopback HTTP URL.")
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise DeviceAutomationError("Invalid LogViewer URL.") from exc
    if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "::1"}
            or parsed.username is not None or parsed.password is not None
            or parsed.path not in {"", "/"} or "?" in url or "#" in url
            or port is None or not 1 <= port <= 65535):
        raise DeviceAutomationError("Use http://127.0.0.1:PORT (or [::1]) for LogViewer; no credentials, paths or redirects.")
    return url.rstrip("/")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise DeviceAutomationError("LogViewer redirects are prohibited.")


class LogViewerSource:
    """One capture and one device/app identity for the whole serial suite."""

    name = "logviewer"

    def __init__(self, base_url: str, platform: str, device_id: str, app_id: str):
        self.base_url = validate_base_url(base_url)
        if platform not in {"android", "ios"}:
            raise DeviceAutomationError("LogViewer platform must be android or ios.")
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", device_id or ""):
            raise DeviceAutomationError("LogViewer requires an explicit device ID.")
        if not re.fullmatch(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_-]+)+", app_id or ""):
            raise DeviceAutomationError("LogViewer requires an explicit app ID.")
        self.platform, self.device_id, self.app_id = platform, device_id, app_id
        self.source = "ios-device" if platform == "ios" else "android"
        self.serial = ""
        self.capture_id = secrets.token_urlsafe(24)
        self._attempted_start = False
        self._prepared = False
        self._metadata: dict[str, Any] = {}
        self._case_id = ""
        self._cursor = 0
        self._boundary: dict[str, Any] = {}
        self._events: list[dict[str, Any]] = []
        self._errors: list[str] = []
        self._total_event_bytes = 0
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(self.base_url + path, data=data, method=method,
                                         headers={"Content-Type": "application/json", "Accept": "application/json"})
        try:
            with self._opener.open(request, timeout=30) as response:
                raw = response.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise DeviceAutomationError("LogViewer response exceeded the evidence limit.")
            value = json.loads(raw)
            if not isinstance(value, dict) or value.get("ok") is not True:
                raise DeviceAutomationError("LogViewer returned an invalid or failed response.")
            return value
        except urllib.error.HTTPError as exc:
            exc.close()
            raise DeviceAutomationError(f"LogViewer HTTP {exc.code}; capture is not complete.") from exc
        except (OSError, urllib.error.URLError, ValueError) as exc:
            if isinstance(exc, DeviceAutomationError):
                raise
            raise DeviceAutomationError(f"LogViewer connection/protocol failure ({type(exc).__name__}); capture is incomplete.") from exc

    def _check_capture(self, capture: Any) -> dict[str, Any]:
        if not isinstance(capture, dict) or any(capture.get(key) != value for key, value in {
            "captureId": self.capture_id, "source": self.source, "serial": self.serial, "appId": self.app_id,
        }.items()):
            raise DeviceAutomationError("LogViewer capture ownership/device/app identity changed.")
        if self.platform == "ios" and capture.get("udid") != self.device_id:
            raise DeviceAutomationError("LogViewer returned a different iOS hardware UDID.")
        if capture.get("state") != "running":
            raise DeviceAutomationError("LogViewer capture stopped; no automatic restart is allowed inside a test.")
        for field in ("lastSeq", "firstSeq", "droppedCount", "startedAt", "startedMonotonicNs"):
            if type(capture.get(field)) is not int or capture[field] < 0:
                raise DeviceAutomationError("LogViewer returned an invalid capture clock/cursor.")
        if self._metadata and capture.get("startedMonotonicNs") != self._metadata.get("startedMonotonicNs"):
            raise DeviceAutomationError("LogViewer capture epoch changed.")
        return capture

    def prepare(self) -> dict[str, Any]:
        if self._prepared:
            return self.metadata()
        status = self._request("GET", "/api/status")
        if status.get("toolId") != "device-log-viewer" or status.get("ownedCaptureApi") != 1:
            raise DeviceAutomationError("This LogViewer service lacks ownedCaptureApi=1; start the upgraded dedicated service.")
        response = self._request("GET", "/api/devices?" + urllib.parse.urlencode({"source": self.source}))
        devices = response.get("devices")
        if not isinstance(devices, list):
            raise DeviceAutomationError("LogViewer returned no device inventory.")
        matches = [item for item in devices if isinstance(item, dict) and
                   item.get("udid" if self.platform == "ios" else "serial") == self.device_id]
        if len(matches) != 1 or matches[0].get("available") is not True:
            raise DeviceAutomationError("The selected LogViewer hardware device is absent, ambiguous, or unavailable.")
        self.serial = str(matches[0].get("serial", ""))
        self._attempted_start = True  # Known ID allows cleanup even if the POST response is lost.
        response = self._request("POST", "/api/capture/start", {
            "captureId": self.capture_id, "source": self.source, "serial": self.serial, "appId": self.app_id})
        self._metadata = dict(self._check_capture(response.get("capture")))
        self._prepared = True
        return self.metadata()

    def assert_matches(self, config: dict[str, Any]) -> None:
        if not self._prepared or any(config.get(key) != value for key, value in {
            "platform": self.platform, "device_id": self.device_id, "app_id": self.app_id}.items()):
            raise DeviceAutomationError("LogViewer must be prepared for this exact device/app before starting the suite.")

    def metadata(self) -> dict[str, Any]:
        return copy.deepcopy(self._metadata)

    def _fail(self, exc: Exception) -> None:
        message = str(exc)
        if message not in self._errors:
            self._errors.append(message)

    def begin_case(self, case_id: str) -> dict[str, Any]:
        self._case_id, self._events, self._boundary, self._total_event_bytes = str(case_id), [], {}, 0
        try:
            if not self._prepared or self._errors:
                raise DeviceAutomationError("LogViewer capture was not prepared or previously became incomplete.")
            response = self._request("POST", "/api/capture/boundary", {"captureId": self.capture_id, "caseId": self._case_id})
            capture = self._check_capture(response.get("capture"))
            if (response.get("caseId") != self._case_id or type(response.get("afterSeq")) is not int
                    or response.get("afterSeq") != capture["lastSeq"]
                    or type(response.get("at")) is not int or type(response.get("monotonicNs")) is not int
                    or response["monotonicNs"] < capture["startedMonotonicNs"]
                    or response.get("boundaryClock") != "host_receipt"):
                raise DeviceAutomationError("LogViewer returned an invalid case boundary.")
            self._cursor = response["afterSeq"]
            self._boundary = {key: response.get(key) for key in ("caseId", "afterSeq", "at", "monotonicNs", "boundaryClock")}
            return self.case_status()
        except DeviceAutomationError as exc:
            self._fail(exc)
            raise

    def read(self) -> list[str]:
        lines: list[str] = []
        try:
            if not self._boundary or self._errors:
                raise DeviceAutomationError("LogViewer case evidence is incomplete; refusing to resume it silently.")
            for _ in range(32):
                response = self._request("GET", "/api/capture/read?" + urllib.parse.urlencode({"captureId": self.capture_id, "after": self._cursor}))
                capture = self._check_capture(response.get("capture"))
                if response.get("lost") is not False or capture["firstSeq"] > self._cursor + 1:
                    raise DeviceAutomationError("LogViewer dropped logs after this case boundary.")
                events = response.get("events")
                if not isinstance(events, list) or len(events) > 1000:
                    raise DeviceAutomationError("LogViewer returned an invalid event page.")
                for event in events:
                    if (not isinstance(event, dict) or event.get("seq") != self._cursor + 1
                            or not isinstance(event.get("line"), str) or event.get("truncated") is not False
                            or type(event.get("receivedAt")) is not int or type(event.get("monotonicNs")) is not int
                            or event["monotonicNs"] < self._boundary["monotonicNs"]):
                        raise DeviceAutomationError("LogViewer event sequence/time is invalid or a line was truncated.")
                    self._cursor = event["seq"]
                    self._events.append(dict(event))
                    self._total_event_bytes += len(json.dumps(event, ensure_ascii=False).encode())
                    lines.append(event["line"])
                    if self._total_event_bytes > 2 * 1024 * 1024:
                        raise DeviceAutomationError("LogViewer per-case evidence limit exceeded.")
                if response.get("nextSeq") != self._cursor:
                    raise DeviceAutomationError("LogViewer response cursor does not match its events.")
                if response.get("hasMore") is False:
                    if self._cursor != capture["lastSeq"]:
                        raise DeviceAutomationError("LogViewer event page omitted captured logs.")
                    return lines
                if not events:
                    raise DeviceAutomationError("LogViewer cursor made no progress.")
            raise DeviceAutomationError("LogViewer backlog exceeds the bounded read budget.")
        except DeviceAutomationError as exc:
            self._fail(exc)
            raise

    def case_status(self) -> dict[str, Any]:
        return {"source": self.name, "capture": self.metadata(), "boundary": copy.deepcopy(self._boundary),
                "lastSeq": self._cursor, "complete": bool(self._boundary) and not self._errors,
                "errors": list(self._errors)}

    def evidence(self) -> dict[str, Any]:
        return {**self.case_status(), "events": copy.deepcopy(self._events)}

    def close(self) -> None:
        if not self._attempted_start:
            return
        try:
            self._request("POST", "/api/capture/stop", {"captureId": self.capture_id})
        except DeviceAutomationError as exc:
            # Unknown ownership means this ID is absent, never a reason to stop another capture.
            if not isinstance(exc.__cause__, urllib.error.HTTPError) or exc.__cause__.code != 409:
                raise
        finally:
            self._prepared = False
        self._attempted_start = False
