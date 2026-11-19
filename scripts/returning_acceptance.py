#!/usr/bin/env python3
"""Opt-in Android return-save fixtures. Never used by the default acceptance flow.

Requires the test-only ReturningUserAcceptanceDebug hook in the installed APK.
No system clock changes, data clearing, uninstall, or Unity build operations.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shlex
import subprocess
import sys
import tarfile
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from device_logviewer import LogViewerSource
from device_automation import DeviceAutomationError

PACKAGE = "com.pawdoku.puzzle.game"
SAFE = re.compile(r"[A-Za-z0-9_-]{1,80}\Z")
MAX_ARCHIVE_BYTES = 4 * 1024**3
SCOPES = {"internal": (".", ["files", "shared_prefs"]),
          "external": (f"/sdcard/Android/data/{PACKAGE}", ["files"])}
PROTOCOL = f"{SCOPES['external'][0]}/files/returning-acceptance"


class AcceptanceError(RuntimeError):
    pass


def safe(value: str) -> str:
    if not isinstance(value, str) or not SAFE.fullmatch(value):
        raise AcceptanceError("Invalid protocol identifier.")
    return value


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name(path.name + "." + secrets.token_hex(8) + ".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    os.chmod(temp, 0o600)
    temp.replace(path)


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise AcceptanceError(f"Cannot read JSON evidence: {path.name}") from exc
    if not isinstance(value, dict):
        raise AcceptanceError("Expected an object in evidence.")
    return value


def validate_archive(path: Path, roots: list[str]) -> list[dict]:
    """Validate the entire archive, not only its name or transport checksum.

    Reject links, duplicates, noncanonical/absolute/traversal names and special
    files before passing any bytes to device tar. Hash every regular member.
    """
    if not roots or any(root not in {"files", "shared_prefs"} for root in roots):
        raise AcceptanceError("Unexpected archive storage roots.")
    if path.is_symlink() or path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise AcceptanceError("Unsafe or oversized archive.")
    if path.stat().st_size < 1024 or path.stat().st_size % 512:
        raise AcceptanceError("Truncated archive framing.")
    with path.open("rb") as stream:
        stream.seek(-1024, os.SEEK_END)
        if stream.read() != b"\0" * 1024:
            raise AcceptanceError("Archive end markers are missing.")
    result, seen, total, directories = [], set(), 0, set()
    try:
        with tarfile.open(path, "r:") as archive:
            for member in archive:
                name = member.name.rstrip("/")
                parts = PurePosixPath(name).parts
                if (not parts or name != "/".join(parts) or name.startswith("/") or "\\" in name
                        or any(part in {".", ".."} for part in parts) or parts[0] not in roots
                        or name in seen or not (member.isdir() or member.isfile())
                        or member.size < 0 or member.pax_headers):
                    raise AcceptanceError("Unsafe archive member.")
                seen.add(name)
                if member.isdir():
                    directories.add(name)
                total += member.size
                if total > MAX_ARCHIVE_BYTES:
                    raise AcceptanceError("Archive contents exceed the safety limit.")
                entry = {"path": name, "type": "directory" if member.isdir() else "file", "size": member.size}
                if member.isfile():
                    stream = archive.extractfile(member)
                    if stream is None:
                        raise AcceptanceError("Missing archive member bytes.")
                    h, count = hashlib.sha256(), 0
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        h.update(block)
                        count += len(block)
                    if count != member.size:
                        raise AcceptanceError("Truncated archive member.")
                    entry["sha256"] = h.hexdigest()
                result.append(entry)
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise AcceptanceError("Archive is incomplete or invalid.") from exc
    if any(root not in directories for root in roots):
        raise AcceptanceError("Archive lacks an explicit storage root directory.")
    return sorted(result, key=lambda item: item["path"])


class Android:
    def __init__(self, device: str, package: str = PACKAGE, adb: str = "adb"):
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", device or "") or package != PACKAGE:
            raise AcceptanceError("An explicit Android device and the Pawdoku test package are required.")
        self.device, self.package, self.adb = device, package, adb
        self.identity: dict | None = None

    def call(self, args: list[str], *, data: bytes | None = None, stdin=None, stdout=None,
             check: bool = True, timeout: int = 60) -> subprocess.CompletedProcess:
        try:
            result = subprocess.run([self.adb, "-s", self.device, *args], input=data, stdin=stdin,
                                    stdout=stdout if stdout is not None else subprocess.PIPE,
                                    stderr=subprocess.PIPE, timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise AcceptanceError(f"ADB transport failed ({type(exc).__name__}).") from exc
        if check and result.returncode:
            # Never echo commands or stderr: protocol tokens can occur in input.
            raise AcceptanceError(f"ADB operation failed (exit {result.returncode}); no pass was recorded.")
        return result

    def shell(self, *args: str, **kwargs) -> subprocess.CompletedProcess:
        return self.call(["shell", shlex.join(args)], **kwargs)

    def app(self, *args: str, **kwargs) -> subprocess.CompletedProcess:
        return self.shell("run-as", self.package, *args, **kwargs)

    def probe(self) -> dict:
        if self.call(["get-state"]).stdout.strip() != b"device":
            raise AcceptanceError("Selected device is not online and authorized.")
        qemu = self.shell("getprop", "ro.kernel.qemu").stdout.decode().strip()
        hardware = self.shell("getprop", "ro.hardware").stdout.decode().strip().lower()
        manufacturer = self.shell("getprop", "ro.product.manufacturer").stdout.decode().strip().lower()
        if (self.device.startswith("emulator-") or qemu == "1"
                or any(name in hardware + manufacturer for name in ("goldfish", "ranchu", "vbox", "bluestacks"))):
            raise AcceptanceError("This fixture run requires a physical Android phone; emulator rejected.")
        run_as = self.app("id", "-u", check=False)
        if run_as.returncode:
            raise AcceptanceError("当前安装包不支持 run-as；需要同签名 Android Debug-Dev 包（不卸载、不清数据）。未停止应用或写入设备。")
        uid = run_as.stdout.decode().strip()
        if not uid.isdigit() or int(uid) < 10000:
            raise AcceptanceError("A debuggable APK with working run-as is required.")
        apk_lines = self.shell("pm", "path", self.package).stdout.decode().splitlines()
        paths = [line.removeprefix("package:") for line in apk_lines if line.startswith("package:")]
        if not paths or any(not path.startswith("/data/app/") or "\n" in path for path in paths):
            raise AcceptanceError("Cannot establish installed package identity.")
        apk_hashes = []
        for path in paths:
            value = self.shell("sha256sum", path).stdout.decode().split()[0]
            if not re.fullmatch(r"[a-f0-9]{64}", value):
                raise AcceptanceError("Installed APK hash is unavailable.")
            apk_hashes.append(value)
        self.identity = {"device": self.device, "package": self.package, "uid": uid,
                         "fingerprint": self.shell("getprop", "ro.build.fingerprint").stdout.decode().strip(),
                         "apkSha256": sorted(apk_hashes)}
        if not self.identity["fingerprint"]:
            raise AcceptanceError("Missing device build identity.")
        return self.identity

    def require_probe(self) -> dict:
        return self.identity if self.identity is not None else self.probe()

    def stop(self) -> None:
        self.require_probe()
        self.shell("am", "force-stop", self.package)
        if self.pids():
            raise AcceptanceError("Application still running; storage operation refused.")

    def pids(self) -> set[int]:
        response = self.shell("pidof", self.package, check=False)
        if response.returncode not in (0, 1) or response.stderr.strip():
            raise AcceptanceError("ADB process query failed; process exit is not proven.")
        raw = response.stdout.decode().split()
        if response.returncode == 1 and raw or response.returncode == 0 and not raw:
            raise AcceptanceError("Unexpected pidof result; process exit is not proven.")
        if any(not item.isdigit() for item in raw):
            raise AcceptanceError("Cannot verify the test application process identity.")
        return {int(item) for item in raw}

    def launch(self) -> None:
        result = self.shell("cmd", "package", "resolve-activity", "--brief", "-a", "android.intent.action.MAIN",
                            "-c", "android.intent.category.LAUNCHER", self.package).stdout.decode()
        activities = [line.strip() for line in result.splitlines() if line.strip().startswith(self.package + "/")]
        if len(activities) != 1 or not re.fullmatch(r"[A-Za-z0-9_.$/]+", activities[0]):
            raise AcceptanceError("Could not resolve the exact test app launch activity.")
        result = self.shell("am", "start", "-W", "-n", activities[0]).stdout.decode()
        if "Error:" in result or "Status: timeout" in result:
            raise AcceptanceError("Application launch failed.")

    def protocol_write(self, filename: str, payload: dict) -> None:
        safe(filename.removesuffix(".json"))
        target = PROTOCOL + "/" + filename
        script = f"mkdir -p {shlex.quote(PROTOCOL)} && cat > {shlex.quote(target + '.tmp')} && mv {shlex.quote(target + '.tmp')} {shlex.quote(target)}"
        self.app("sh", "-c", script, data=json.dumps(payload).encode())

    def protocol_read(self, filename: str) -> dict | None:
        safe(filename.removesuffix(".json"))
        result = self.app("cat", PROTOCOL + "/" + filename, check=False)
        if result.returncode:
            return None
        try:
            value = json.loads(result.stdout)
        except ValueError as exc:
            raise AcceptanceError("Malformed fixture response.") from exc
        if not isinstance(value, dict):
            raise AcceptanceError("Fixture response must be an object.")
        return value


def create_backup(phone: Android, directory: Path, *, backup_id: str | None = None) -> dict:
    identity = phone.require_probe()
    if directory.exists():
        raise AcceptanceError("Backup directory already exists; refusing to overwrite it.")
    directory.mkdir(parents=True, mode=0o700)
    backup_id = safe(backup_id or "backup_" + secrets.token_hex(12))
    phone.stop()
    manifest = {"schemaVersion": 1, "tool": "returning-acceptance", "backupId": backup_id,
                "createdAt": int(time.time()), "identity": identity, "scopes": [], "complete": False}
    write_json(directory / "manifest.json", manifest)
    for scope, (base, allowed) in SCOPES.items():
        roots = []
        for root in allowed:
            path = f"{base}/{root}"
            if phone.app("test", "-L", path, check=False).returncode == 0:
                raise AcceptanceError("Storage root is a symlink; backup refused.")
            if phone.app("test", "-e", path, check=False).returncode == 0:
                if phone.app("test", "-d", path, check=False).returncode:
                    raise AcceptanceError("Storage root is not a directory.")
                roots.append(root)
        entry = {"scope": scope, "roots": roots, "managedRoots": allowed}
        if roots:
            path = directory / f"{scope}.tar"
            with path.open("xb") as target:
                os.chmod(path, 0o600)
                phone.call(["exec-out", shlex.join(["run-as", phone.package, "tar", "-C", base, "-cf", "-", *roots])],
                           stdout=target, timeout=180)
            entry.update(archive=path.name, sha256=digest(path), members=validate_archive(path, roots))
        manifest["scopes"].append(entry)
    if not any(entry["roots"] for entry in manifest["scopes"]):
        raise AcceptanceError("No application storage found; backup is incomplete.")
    validate_mmkv(manifest)
    manifest["complete"] = True
    write_json(directory / "manifest.json", manifest)
    return manifest


def validate_mmkv(manifest: dict) -> None:
    members = next((item.get("members", []) for item in manifest.get("scopes", []) if item.get("scope") == "internal"), [])
    files = {item["path"] for item in members if item.get("type") == "file"}
    stores = [path for path in files if path.startswith("files/mmkv/") and not path.endswith(".crc")
              and path + ".crc" in files]
    if not stores:
        raise AcceptanceError("Backup lacks a complete internal MMKV data/CRC pair; enable/restore refused.")


def load_backup(directory: Path, identity: dict | None = None) -> dict:
    manifest_path = directory / "manifest.json"
    if directory.is_symlink() or manifest_path.is_symlink():
        raise AcceptanceError("Backup path cannot be a symlink.")
    value = read_json(manifest_path)
    if (value.get("schemaVersion") != 1 or value.get("tool") != "returning-acceptance"
            or value.get("complete") is not True):
        raise AcceptanceError("Backup was not completed by this tool.")
    safe(value.get("backupId"))
    if identity is not None and value.get("identity") != identity:
        raise AcceptanceError("Backup device/package/installed APK identity does not match; restore refused.")
    scopes = value.get("scopes")
    if not isinstance(scopes, list) or [item.get("scope") for item in scopes] != list(SCOPES):
        raise AcceptanceError("Incomplete backup scope manifest.")
    for item in scopes:
        allowed = SCOPES[item["scope"]][1]
        roots = item.get("roots")
        if (item.get("managedRoots") != allowed or not isinstance(roots, list)
                or roots != [root for root in allowed if root in roots]):
            raise AcceptanceError("Invalid storage roots in manifest.")
        if roots:
            if item.get("archive") != item["scope"] + ".tar":
                raise AcceptanceError("Unsafe archive path in manifest.")
            path = directory / item["archive"]
            if path.is_symlink() or digest(path) != item.get("sha256") or validate_archive(path, roots) != item.get("members"):
                raise AcceptanceError("Archive or member hash mismatch; restore refused.")
        elif any(key in item for key in ("archive", "sha256", "members")):
            raise AcceptanceError("Unexpected archive for an absent directory.")
    validate_mmkv(value)
    return value


def restore_backup(phone: Android, directory: Path, preserve: Path) -> dict:
    manifest = load_backup(directory, phone.require_probe())  # validate everything before mutations
    preserved = create_backup(phone, preserve)
    operation = "restore_" + secrets.token_hex(10)
    applied = []
    for item in manifest["scopes"]:
        scope = item["scope"]
        base, allowed = SCOPES[scope]
        stage, old = f"{base}/.{operation}_stage", f"{base}/.{operation}_previous"
        phone.app("mkdir", "-p", stage, old)
        if item["roots"]:
            with (directory / item["archive"]).open("rb") as stream:
                phone.call(["exec-in", shlex.join(["run-as", phone.package, "tar", "-C", stage, "-xf", "-"])],
                           stdin=stream, timeout=180)
            verify_device_tree(phone, stage, item, preserve / f"verify-{scope}.tar")
        # Rename whole known directories, including directories absent in the
        # original backup. Never merge a historical snapshot into current files.
        # Keep quarantine on-device, and a verified current snapshot on host.
        moved, installed = [], []
        try:
            for root in allowed:
                current = f"{base}/{root}"
                if phone.app("test", "-e", current, check=False).returncode == 0:
                    phone.app("mv", current, f"{old}/{root}")
                    moved.append(root)
                if root in item["roots"]:
                    phone.app("mv", f"{stage}/{root}", current)
                    installed.append(root)
            if item["roots"]:
                verify_device_tree(phone, base, item, preserve / f"verify-{scope}.tar")
            for root in allowed:
                if root not in item["roots"] and phone.app("test", "-e", f"{base}/{root}", check=False).returncode == 0:
                    raise AcceptanceError("Restore left a storage directory absent from the original snapshot.")
            applied.append({"scope": scope, "previousDirectory": old})
            write_json(preserve / "restore-progress.json", {"operation": operation, "applied": applied, "complete": False})
        except AcceptanceError:
            # Roll back only the current scope. Prior scopes and both snapshots
            # are retained for explicit recovery; never launch a mixed state.
            for root in reversed(installed):
                phone.app("mv", f"{base}/{root}", f"{stage}/{root}")
            for root in reversed(moved):
                phone.app("mv", f"{old}/{root}", f"{base}/{root}")
            raise AcceptanceError("Restore interrupted; app remains stopped. Use restore-progress and the preserved snapshot.")
    result = {"operation": operation, "applied": applied, "complete": True,
              "preservedBackupId": preserved["backupId"], "restoredBackupId": manifest["backupId"]}
    write_json(preserve / "restore-progress.json", result)
    return result


def verify_device_tree(phone: Android, base: str, entry: dict, temporary: Path) -> None:
    with temporary.open("wb") as output:
        os.chmod(temporary, 0o600)
        phone.call(["exec-out", shlex.join(["run-as", phone.package, "tar", "-C", base, "-cf", "-", *entry["roots"]])],
                   stdout=output, timeout=180)
    if validate_archive(temporary, entry["roots"]) != entry["members"]:
        raise AcceptanceError("Extracted/restored storage member hashes do not match the verified backup.")
    temporary.unlink()  # Generated verification copy only; original and current backups remain.


def enable(phone: Android, directory: Path) -> dict:
    manifest = load_backup(directory, phone.require_probe())
    if phone.pids():
        raise AcceptanceError("Enable requires the app to remain stopped after backup; no automatic restart was performed.")
    token = manifest.get("fixtureToken") or secrets.token_hex(16)
    if not re.fullmatch(r"[a-f0-9]{32}", token):
        raise AcceptanceError("Invalid fixture token in private manifest.")
    manifest["fixtureToken"] = token
    write_json(directory / "manifest.json", manifest)
    phone.protocol_write("enable.json", {"schemaVersion": 1, "token": token, "backupId": manifest["backupId"]})
    return manifest


def request(phone: Android, manifest: dict, op: str, *, timeout: float = 15, **fields) -> dict:
    if op not in {"inspect", "arm", "disarm"} or not re.fullmatch(r"[a-f0-9]{32}", manifest.get("fixtureToken", "")):
        raise AcceptanceError("Enable a verified backup before fixture requests.")
    request_id = "req_" + secrets.token_hex(12)
    payload = {"schemaVersion": 1, "id": request_id, "token": manifest["fixtureToken"],
               "backupId": manifest["backupId"], "op": op, **fields}
    phone.protocol_write("request.json", payload)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = phone.protocol_read(f"response-{request_id}.json")
        if response is not None:
            if (response.get("schemaVersion") != 1 or response.get("id") != request_id
                    or type(response.get("ok")) is not bool or not isinstance(response.get("state"), dict)):
                raise AcceptanceError("Fixture response identity/schema mismatch.")
            if response["ok"] is not True:
                raise AcceptanceError("Fixture rejected the request; inspect saved hook diagnostics.")
            return response
        time.sleep(0.25)
    raise AcceptanceError("No fixture response. The installed APK may lack the Debug-Dev hook; this is incomplete, never passed.")


def checkpoint(phone: Android, manifest: dict, arm_id: str) -> dict:
    value = phone.protocol_read("checkpoint-hit.json")
    if (not value or value.get("schemaVersion") != 1 or value.get("id") != safe(arm_id)
            or value.get("backupId") != manifest["backupId"] or value.get("controlledTime") is not True
            or value.get("mmkvSync") is not True or value.get("error")
            or not isinstance(value.get("state"), dict) or type(value.get("processId")) is not int
            or value["processId"] <= 0 or value.get("checkpointRequest") is not True):
        raise AcceptanceError("No matching synchronized checkpoint evidence; recovery must not claim this boundary.")
    if value["processId"] in phone.pids():
        raise AcceptanceError("Checkpoint marker exists but its process is still alive; interruption is not proven.")
    value["oldProcessExited"] = True
    return value


def wait_settled(phone: Android, manifest: dict, arm_id: str, *, timeout: float = 25) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = request(phone, manifest, "inspect", timeout=min(5, max(0.25, deadline - time.monotonic())))
        state = response["state"]
        arm = state.get("armed") or {}
        if (arm.get("id") == arm_id and arm.get("clockConsumed") is True
                and type(arm.get("returnGeneration")) is int and arm["returnGeneration"] > 0
                and arm.get("observedAbsenceMs") == arm.get("absenceMs")):
            try:
                intent_text = state.get("raw", {}).get("resetIntentJson")
                intent = json.loads(intent_text) if intent_text else {}
                absence = _json_field(state, "absenceJson")
                snapshot = _json_field(state, "activeSnapshotJson")
                live = state.get("controller", {})
                delivered = intent.get("Generation") == arm["returnGeneration"] and intent.get("Delivered") is True
                below = arm.get("absenceMs", -1) < {2: 86400000, 3: 172800000}.get(arm.get("group"), -1)
                preserved = below and snapshot.get("SelectionId") == arm.get("expectedSelectionId")
                if (absence.get("PendingGeneration") == 0 and (delivered or preserved)
                        and live.get("isPlaying") is True and live.get("isMainline") is True
                        and live.get("board") == snapshot.get("Board")):
                    return response
            except (AcceptanceError, ValueError, AttributeError):
                pass
        time.sleep(0.4)
    raise AcceptanceError("Controlled return did not reach a matching stable state before timeout; incomplete.")


@contextlib.contextmanager
def captured(phone: Android, url: str, evidence: Path, case_id: str):
    if evidence.exists():
        raise AcceptanceError("Evidence directory already exists.")
    evidence.mkdir(parents=True, mode=0o700)
    source = LogViewerSource(url, "android", phone.device, phone.package)
    try:
        source.prepare()
        source.begin_case(case_id)
        yield source
        source.read()
        if source.case_status().get("complete") is not True:
            raise AcceptanceError("LogViewer evidence is incomplete.")
    finally:
        try:
            if source.case_status().get("boundary"):
                source.read()
        finally:
            write_json(evidence / "logviewer.json", source.evidence())
            source.close()


def _json_field(state: dict, key: str) -> dict:
    value = state.get("raw", {}).get(key)
    if not isinstance(value, str) or not value:
        raise AcceptanceError("Missing raw state: " + key)
    parsed = json.loads(value)
    if not isinstance(parsed, dict):
        raise AcceptanceError("Invalid raw state: " + key)
    return parsed


def verify_states(before: dict, after: dict, expected: str, clean_board: list[int] | None = None,
                  *, context: dict | None = None) -> dict:
    """Conservative core assertion, never a claim that the full task passed.

    Inputs are raw hook states, not model summaries. Missing evidence gives
    incomplete. A passed subset explicitly excludes SDK/upgrade/owner settlement.
    """
    failures, missing = [], []
    def require(condition: bool, label: str):
        if not condition:
            failures.append(label)
    try:
        if not isinstance(context, dict) or any(key not in context for key in (
                "device", "package", "backupId", "armId", "group", "absenceMs", "expectedSelectionId", "capture")):
            raise AcceptanceError("Missing explicit arm and owned LogViewer capture context.")
        if context["package"] != PACKAGE or not context["device"]:
            raise AcceptanceError("Missing physical device/package identity.")
        for state in (before, after):
            if any(key not in state for key in ("package", "backupId", "developmentBuild")):
                raise AcceptanceError("Missing fixture state build/package/backup identity.")
            require(state["package"] == context["package"] and state["backupId"] == context["backupId"]
                    and state["developmentBuild"] is True, "fixture state belongs to a different package/build/backup")
        safe(context["backupId"])
        safe(context["armId"])
        capture = context["capture"]
        if (not isinstance(capture, dict) or capture.get("complete") is not True
                or capture.get("capture", {}).get("appId") != context["package"]
                or capture.get("capture", {}).get("serial") != context["device"]
                or not capture.get("boundary", {}).get("caseId")):
            raise AcceptanceError("Missing complete owned LogViewer device/app/case evidence.")
        armed = after.get("armed")
        if not isinstance(armed, dict):
            raise AcceptanceError("Missing durable controlled-return receipt.")
        for key, context_key in (("id", "armId"), ("backupId", "backupId"), ("group", "group"),
                                 ("absenceMs", "absenceMs"), ("expectedSelectionId", "expectedSelectionId")):
            require(armed.get(key) == context[context_key], "controlled-return identity mismatch: " + key)
        if armed.get("clockConsumed") is not True:
            raise AcceptanceError("Controlled return was not consumed; unchanged snapshots prove nothing.")
        if (type(armed.get("returnGeneration")) is not int or armed["returnGeneration"] <= 0
                or armed.get("observedAbsenceMs") != context["absenceMs"]):
            raise AcceptanceError("Missing actual persisted return generation/exact elapsed-time evidence.")
        old, new = _json_field(before, "activeSnapshotJson"), _json_field(after, "activeSnapshotJson")
        for obj in (old, new):
            if any(key not in obj for key in ("SelectionId", "SchemeId", "Level", "Size", "Transform", "Board", "CacheLevelHasPlayerOperation")):
                raise AcceptanceError("Incomplete snapshot identity or board.")
            if not obj["SelectionId"] or not isinstance(obj["Board"], list) or len(obj["Board"]) != obj["Size"]**2:
                raise AcceptanceError("Invalid snapshot board or identity.")
            if obj["SchemeId"] not in {"Legacy", "Linear"}:
                raise AcceptanceError("Unknown or out-of-scope snapshot scheme.")
        if expected == "recovered":
            first, second = _json_field(before, "resetIntentJson"), _json_field(after, "resetIntentJson")
            hit = context.get("checkpoint")
            if (not isinstance(hit, dict) or hit.get("id") != context["armId"]
                    or hit.get("backupId") != context["backupId"] or hit.get("checkpointRequest") is not True
                    or hit.get("mmkvSync") is not True or hit.get("oldProcessExited") is not True
                    or type(hit.get("processId")) is not int or hit["processId"] <= 0):
                raise AcceptanceError("Missing matching synchronized checkpoint and independently proven process exit.")
            interrupted = _json_field(hit.get("state", {}), "resetIntentJson")
            require(interrupted.get("Generation") == armed["returnGeneration"]
                    and interrupted.get("SelectionId") == context["expectedSelectionId"], "checkpoint belongs to a different return")
            processes = context.get("recoveryProcesses")
            if (not isinstance(processes, dict) or processes.get("armId") != context["armId"]
                    or processes.get("backupId") != context["backupId"] or processes.get("firstExited") is not True
                    or processes.get("interruptedPid") != hit["processId"]):
                raise AcceptanceError("Missing independently observed two-cold-recovery process evidence.")
            pids = [processes.get(key) for key in ("interruptedPid", "firstPid", "secondPid")]
            if any(type(pid) is not int or pid <= 0 for pid in pids) or len(set(pids)) != 3:
                raise AcceptanceError("Recovery requires three distinct positive process IDs.")
            for key in ("Generation", "SelectionId", "TargetSelectionId", "TargetEnterCount", "CleanSnapshotJson"):
                if key not in first or key not in second:
                    raise AcceptanceError("Incomplete recovery identity.")
                require(first[key] == second[key], "recovery changed " + key)
            require(first.get("Delivered") is True and second.get("Delivered") is True, "delivery not acknowledged")
            require(second.get("Generation") == armed["returnGeneration"]
                    and second.get("SelectionId") == context["expectedSelectionId"]
                    and second.get("TargetSelectionId") == new["SelectionId"], "recovered an unrelated delivered intent")
            clean = json.loads(second["CleanSnapshotJson"])
            require(all(clean.get(key) == new[key] for key in ("SelectionId", "Level", "Size", "Transform", "Board", "CacheLevelHasPlayerOperation")),
                    "recovered board differs from frozen clean projection")
            for key in ("SelectionId", "Level", "Size", "Transform", "Board", "CacheLevelHasPlayerOperation"):
                require(old[key] == new[key], "recovery changed snapshot " + key)
            for key in ("currentLevel", "currentStrategy", "enterCount"):
                if key not in before or key not in after:
                    raise AcceptanceError("Missing recovery counter: " + key)
                require(before[key] == after[key], "recovery changed " + key)
            for key in ("selectionCommitJson", "normalRankV5Json", "initialItemsV4Json"):
                if key not in before.get("raw", {}) or key not in after.get("raw", {}):
                    missing.append("recovery owner evidence: " + key)
                else:
                    require(before["raw"][key] == after["raw"][key], "recovery changed " + key)
            if old["SchemeId"] == "Linear":
                old_owner, new_owner = _json_field(before, "linearStateJson"), _json_field(after, "linearStateJson")
                old_counters, new_counters = old_owner.get("CurrentLevelCounters"), new_owner.get("CurrentLevelCounters")
                if not isinstance(old_counters, dict) or not isinstance(new_counters, dict):
                    raise AcceptanceError("Missing Linear recovery counters.")
                old_ms, new_ms = old_counters.pop("EffectiveGameplayMilliseconds", None), new_counters.pop("EffectiveGameplayMilliseconds", None)
                if type(old_ms) is not int or type(new_ms) is not int:
                    raise AcceptanceError("Missing effective gameplay clock.")
                require(new_ms >= old_ms, "effective gameplay time moved backwards")
                require(old_owner == new_owner, "recovery changed permanent Linear owner or attempt counters")
            if not isinstance(before.get("inventory"), dict) or not isinstance(after.get("inventory"), dict):
                missing.append("global inventory evidence")
            else:
                require(before["inventory"] == after["inventory"], "recovery changed global inventory")
        elif expected == "preserved":
            require(old["SelectionId"] == context["expectedSelectionId"] and old["CacheLevelHasPlayerOperation"] is True,
                    "before not the armed operated attempt")
            threshold = {2: 86400000, 3: 172800000}.get(context["group"])
            if threshold is None or type(context["absenceMs"]) is not int or not 0 <= context["absenceMs"] < threshold:
                raise AcceptanceError("Preserved assertion requires a below-threshold B/C return.")
            for key in ("SelectionId", "SchemeId", "Level", "Size", "Transform", "Board", "CacheLevelHasPlayerOperation", "LevelConfig"):
                require(old.get(key) == new.get(key), "preservation changed " + key)
            require(after.get("controller", {}).get("board") == new["Board"], "live board differs from preserved snapshot")
            for key in ("currentLevel", "currentStrategy", "enterCount", "failCount", "inventory"):
                if key not in before or key not in after:
                    missing.append("preserved owner evidence: " + key)
                else:
                    require(before[key] == after[key], "below-threshold return changed " + key)
            absence = _json_field(after, "absenceJson")
            require(absence.get("PendingGeneration") == 0, "below-threshold return not acknowledged")
            intent_text = after.get("raw", {}).get("resetIntentJson")
            intent = json.loads(intent_text) if intent_text else {}
            require(intent.get("Generation") != armed["returnGeneration"], "below-threshold return created a reset intent")
        elif expected in {"b_reset", "c_legacy", "c_linear"}:
            intent = _json_field(after, "resetIntentJson")
            require(old["CacheLevelHasPlayerOperation"] is True, "before was not an operated attempt")
            require(new["CacheLevelHasPlayerOperation"] is False, "new attempt retains operation flag")
            require(new["Level"] == old["Level"], "display level changed")
            require(intent.get("Delivered") is True and intent.get("SelectionId") == old["SelectionId"]
                    and intent.get("TargetSelectionId") == new["SelectionId"], "missing matching delivered intent")
            threshold, group = (86400000, 2) if expected == "b_reset" else (172800000, 3)
            require(intent.get("Group") == group and type(intent.get("AbsenceMs")) is int
                    and intent["AbsenceMs"] >= threshold, "group/absence threshold mismatch")
            require(intent.get("AbsenceMs") == context["absenceMs"]
                    and intent.get("Generation") == armed["returnGeneration"], "intent differs from exact controlled return")
            require(old["SelectionId"] == context["expectedSelectionId"], "before not the armed original attempt")
            live = after.get("controller", {})
            require(live.get("present") is True and live.get("isMainline") is True and live.get("isPlaying") is True
                    and live.get("selectionId") == new["SelectionId"] and live.get("board") == new["Board"],
                    "live controller/board does not match published snapshot")
            if clean_board is None:
                prefills = live.get("openingPrefilledOtters")
                if isinstance(prefills, list):
                    clean_board = [0] * new["Size"]**2
                    seen_prefills = set()
                    for cell in prefills:
                        row, col = cell.get("row"), cell.get("column")
                        if (type(row) is not int or type(col) is not int or not 0 <= row < new["Size"]
                                or not 0 <= col < new["Size"] or (row, col) in seen_prefills):
                            raise AcceptanceError("Malformed opening prefill evidence.")
                        clean_board[row * new["Size"] + col] = 1  # CellState.Cat; no marks are prefilled
                        seen_prefills.add((row, col))
            if not isinstance(clean_board, list) or len(clean_board) != new["Size"]**2:
                missing.append("independent clean opening board, including prefills")
            else:
                require(new["Board"] == clean_board, "player marks remain or prefills differ")
            for key in ("currentLevel", "currentStrategy", "enterCount", "failCount", "inventory"):
                if key not in before or key not in after:
                    missing.append("before/after owner evidence: " + key)
                elif key == "enterCount":
                    require(after[key] == before[key] + 1, "enter count is not exactly one new attempt")
                else:
                    require(before[key] == after[key], "return changed " + key)
            if expected == "b_reset":
                for key in ("SelectionId", "SchemeId", "Size", "Transform", "LevelConfig", "TrueLevelId", "EntryBankId"):
                    if key not in old or key not in new:
                        missing.append("complete original puzzle: " + key)
                    else:
                        require(old[key] == new[key], "original puzzle changed " + key)
                if old["SchemeId"] == "Linear":
                    previous, current = _json_field(before, "linearConfigJson"), _json_field(after, "linearConfigJson")
                    for key in ("SelectionId", "Entry", "Transform", "EntryBankId", "TrueLevelId"):
                        if key not in previous or key not in current:
                            raise AcceptanceError("Missing complete original Linear sidecar: " + key)
                        require(previous.get(key) == current.get(key), "B Linear original puzzle changed " + key)
                    for entry in (previous["Entry"], current["Entry"]):
                        if not isinstance(entry, dict) or any(key not in entry for key in ("id", "size", "r", "regionMap", "solution")):
                            raise AcceptanceError("Missing original Linear entry content.")
            elif expected == "c_legacy":
                config, original = new.get("LevelConfig"), old.get("LevelConfig")
                if not isinstance(config, dict) or not isinstance(original, dict):
                    raise AcceptanceError("Missing complete Legacy puzzle configs.")
                for key in ("MaxRank", "Rank", "SelectionSource"):
                    if key not in original:
                        raise AcceptanceError("Missing original actual difficulty/source.")
                original_rank = original["MaxRank"] if original["MaxRank"] > 0 else original["Rank"]
                target_rank = config.get("MaxRank", 0) if config.get("MaxRank", 0) > 0 else config.get("Rank")
                require(original_rank > 3 and original["SelectionSource"] not in {"sp", "new_sp"}, "original not eligible for Legacy reduction")
                require(new["SelectionId"] != old["SelectionId"] and new["Size"] == old["Size"] - 1,
                        "Legacy target identity/size incorrect")
                require(target_rank == 3 and config.get("SelectionRank") == 3
                        and config.get("Tier") in {"", "N"} and config.get("SelectionTier") == "N", "target not exact R3/N")
                selection = live.get("selection")
                if not isinstance(selection, dict):
                    missing.append("actual Legacy selection")
                else:
                    require(selection.get("Rank") == 3 and selection.get("Size") == new["Size"]
                            and selection.get("Tier") == "N", "live target not exact R3/N")
                if "currentStrategy" not in before or "currentStrategy" not in after:
                    missing.append("permanent Legacy strategy")
                else:
                    require(before["currentStrategy"] == after["currentStrategy"], "permanent strategy changed")
            else:
                previous, current = _json_field(before, "linearConfigJson"), _json_field(after, "linearConfigJson")
                entry = previous.get("Entry")
                if not isinstance(entry, dict) or any(key not in entry for key in ("r", "maxR", "strategy", "bankSource", "sourceBank", "specialType")):
                    raise AcceptanceError("Missing original actual Linear rank/source.")
                actual_rank = entry["r"] if entry["r"] > 0 else entry["maxR"] if entry["maxR"] > 0 else entry["strategy"]
                require(actual_rank > 3 and str(entry["bankSource"]).lower() != "sp"
                        and str(entry["sourceBank"]).lower() not in {"sp", "new_sp"}
                        and str(entry["specialType"]).upper() != "SP", "original actual Linear puzzle is not eligible for L0")
                om, nm = previous.get("Metadata", {}), current.get("Metadata", {})
                if any(key not in om or key not in nm for key in ("ContentSlot", "BankFile", "ActualLine")):
                    raise AcceptanceError("Missing Linear slot/variant/line metadata.")
                require(nm["ContentSlot"] == om["ContentSlot"] and nm["ContentSlot"] > 0, "Linear slot changed")
                # Bank filenames encode line as well as variant: do not assert
                # filename equality and accidentally reject a correct L0 target.
                evaluation = nm.get("ReturningEvaluation")
                if not isinstance(evaluation, dict):
                    raise AcceptanceError("Missing original Linear evaluation baseline.")
                expected_evaluation = context.get("expectedReturningEvaluation")
                if not isinstance(expected_evaluation, dict) or any(key not in expected_evaluation for key in (
                        "OriginalSelectionId", "Line", "Size", "Rank", "Tier", "Ordinary", "EstimatedSeconds", "Exhaustion")):
                    raise AcceptanceError("Missing independently recorded original Linear evaluation baseline.")
                require(evaluation == expected_evaluation, "Linear original evaluation baseline lost")
                require(nm["ActualLine"] in (0, "L0") and new["SelectionId"] != old["SelectionId"], "Linear target is not a new L0")
                resource_pattern = r"pawLinearLevelL([0-3])(_SoftScore|_Wave|_BigSize|_V7First50|_V7Shape|_FtueV1170New|_FtueV1170OnlySkill)?"
                old_resource = re.fullmatch(resource_pattern, str(om["BankFile"]))
                new_resource = re.fullmatch(resource_pattern, str(nm["BankFile"]))
                if not old_resource or not new_resource:
                    raise AcceptanceError("Unknown Linear resource variant; needs independent catalog validation.")
                require(new_resource.group(1) == "0" and old_resource.group(2) == new_resource.group(2),
                        "Linear target variant differs from original")
                original_state, new_state = _json_field(before, "linearStateJson"), _json_field(after, "linearStateJson")
                for key in ("PersistentLine", "PendingDecision", "LastCommittedSelectionId", "LastCommittedNextLevel"):
                    if key not in original_state or key not in new_state:
                        raise AcceptanceError("Missing permanent Linear owner evidence: " + key)
                    require(original_state[key] == new_state[key], "permanent Linear owner changed " + key)
        else:
            raise AcceptanceError("Unknown assertion kind.")
    except (AcceptanceError, ValueError, TypeError, KeyError, AttributeError) as exc:
        missing.append(str(exc))
    return {"status": "failed" if failures else "incomplete" if missing else "passed",
            "assertion": expected, "failures": failures, "missingEvidence": missing,
            "scope": "core state assertion only; not full task, Firebase, upgrade or cross-experiment acceptance"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", required=True)
    parser.add_argument("--package", default=PACKAGE, choices=[PACKAGE])
    parser.add_argument("--adb", default="adb")
    subs = parser.add_subparsers(dest="command", required=True)
    subs.add_parser("probe")
    for name in ("backup", "restore", "enable", "inspect", "arm", "checkpoint", "recover", "disarm"):
        sub = subs.add_parser(name)
        sub.add_argument("--backup-dir", required=True, type=Path)
        if name == "restore":
            sub.add_argument("--preserve-current", required=True, type=Path)
        if name in {"inspect", "arm", "checkpoint", "recover", "disarm"}:
            sub.add_argument("--evidence-dir", required=True, type=Path)
            sub.add_argument("--logviewer-url", required=True)
        if name in {"checkpoint", "recover"}:
            sub.add_argument("--arm-id", required=True)
        if name == "arm":
            sub.add_argument("--group", required=True, type=int, choices=[2, 3])
            sub.add_argument("--absence-ms", required=True, type=int)
            sub.add_argument("--expected-selection-id", required=True)
            sub.add_argument("--checkpoint", default="")
    args = parser.parse_args(argv)
    phone = Android(args.device, args.package, args.adb)
    try:
        identity = phone.probe()
        if args.command == "probe":
            print(json.dumps({"status": "ready_for_fixture_probe", "identity": identity}))
            return 0
        if args.command == "backup":
            value = create_backup(phone, args.backup_dir)
            print(json.dumps({"status": "backup_complete", "backupId": value["backupId"], "directory": str(args.backup_dir)}))
            return 0
        if args.command == "restore":
            print(json.dumps(restore_backup(phone, args.backup_dir, args.preserve_current)))
            return 0
        if args.command == "enable":
            value = enable(phone, args.backup_dir)
            print(json.dumps({"status": "enabled_not_yet_verified", "backupId": value["backupId"]}))
            return 0
        manifest = load_backup(args.backup_dir, identity)
        case_id = "case_" + secrets.token_hex(10)
        with captured(phone, args.logviewer_url, args.evidence_dir, case_id) as source:
            if args.command in {"checkpoint", "recover"}:
                value = checkpoint(phone, manifest, args.arm_id)
                write_json(args.evidence_dir / "checkpoint.json", value)
                if args.command == "recover":
                    interrupted_pid = value["processId"]
                    phone.launch()
                    first_pids = phone.pids()
                    if len(first_pids) != 1 or interrupted_pid in first_pids:
                        raise AcceptanceError("Recovery did not start a new process after the proven interruption.")
                    first_pid = next(iter(first_pids))
                    first = wait_settled(phone, manifest, args.arm_id)
                    write_json(args.evidence_dir / "recovery-first.json", first)
                    phone.stop()  # Only after the fixture's original kill and first recovery are proven.
                    if first_pid in phone.pids():
                        raise AcceptanceError("First recovered process did not exit.")
                    phone.launch()
                    second_pids = phone.pids()
                    if len(second_pids) != 1 or second_pids.intersection({interrupted_pid, first_pid}):
                        raise AcceptanceError("Second recovery did not start a distinct new process.")
                    value = wait_settled(phone, manifest, args.arm_id)
                    write_json(args.evidence_dir / "recovery-second.json", value)
                    write_json(args.evidence_dir / "recovery-processes.json", {
                        "armId": args.arm_id, "backupId": manifest["backupId"], "interruptedPid": interrupted_pid,
                        "firstPid": first_pid, "secondPid": next(iter(second_pids)), "firstExited": True})
            else:
                phone.launch()
                fields = {}
                if args.command == "arm":
                    if not 0 <= args.absence_ms <= 604800000 or not args.expected_selection_id:
                        raise AcceptanceError("Arm requires an exact original identity and 0..7 days elapsed milliseconds.")
                    fields = {"group": args.group, "absenceMs": args.absence_ms,
                              "expectedSelectionId": args.expected_selection_id, "checkpoint": args.checkpoint}
                    before = request(phone, manifest, "inspect")
                    write_json(args.evidence_dir / "before.json", before)
                value = request(phone, manifest, args.command, **fields)
                write_json(args.evidence_dir / "response.json", value)
                if args.command == "arm":
                    phone.shell("input", "keyevent", "KEYCODE_HOME")
                    time.sleep(0.75)
                    phone.launch()
                    # The app owns exact elapsed-time injection. Host never edits
                    # device time or synthesizes a successful application result.
                    if args.checkpoint:
                        deadline = time.monotonic() + 20
                        while True:
                            try:
                                hit = checkpoint(phone, manifest, value["id"])
                                write_json(args.evidence_dir / "checkpoint.json", hit)
                                break
                            except AcceptanceError:
                                if time.monotonic() >= deadline:
                                    raise
                                time.sleep(0.5)
                    else:
                        after = wait_settled(phone, manifest, value["id"])
                        write_json(args.evidence_dir / "after.json", after)
                if args.command == "disarm":
                    phone.app("rm", PROTOCOL + "/enable.json")
            write_json(args.evidence_dir / "result.json", {"schemaVersion": 1, "identity": identity,
                       "backupId": manifest["backupId"], "command": args.command, "response": value,
                       "status": "evidence_collected_not_asserted", "logviewer": source.case_status()})
        print(json.dumps({"status": "evidence_collected_not_asserted", "id": value.get("id"),
                          "evidenceDirectory": str(args.evidence_dir)}))
        return 0
    except (AcceptanceError, DeviceAutomationError, OSError, ValueError) as exc:
        if hasattr(args, "evidence_dir") and args.evidence_dir.is_dir():
            write_json(args.evidence_dir / "outcome.json", {"status": "incomplete", "error": str(exc)})
        print(json.dumps({"status": "incomplete", "error": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
