"""Shared workbench defaults, separate from connection credentials and task state."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import threading
from typing import Any, Iterator

try:
    import fcntl
except ImportError:  # Atomic replacement remains available on non-POSIX hosts.
    fcntl = None
try:
    import tomllib
except ImportError:
    try:
        import tomli as tomllib
    except ImportError:
        try:
            from pip._vendor import tomli as tomllib
        except ImportError:
            tomllib = None


SETTINGS_PATH: Path | None = None
DEFAULTS = {"workflowMode": "standard", "executionMode": "fast"}
EFFORTS = ("", "none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/+-]{0,127}")
_LOCK = threading.RLock()
_MAX_BYTES = 128 * 1024


class SettingsError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _path() -> Path:
    if SETTINGS_PATH is not None:
        return Path(SETTINGS_PATH)
    import codex_connections
    return codex_connections.SETTINGS_PATH.with_name("global-settings.json")


def _read_bytes(path: Path, label: str, *, limit: int = _MAX_BYTES) -> bytes:
    try:
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
    except FileNotFoundError:
        return b""
    except OSError:
        raise SettingsError(f"无法读取{label}，请检查本机配置文件。") from None
    if len(data) > limit:
        raise SettingsError(f"{label}过大，请检查本机配置文件。")
    return data


def _defaults(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) != set(DEFAULTS):
        raise SettingsError("默认操作必须包含需求处理方式和执行方式。")
    choices = {"workflowMode": {"standard", "quick", "direct"}, "executionMode": {"fast", "standard"}}
    if any(not isinstance(value[key], str) or value[key] not in choices[key] for key in DEFAULTS):
        raise SettingsError("默认操作选项无效，请重新选择。")
    return dict(value)


def _connection(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) != {"model", "reasoningEffort"}:
        raise SettingsError("模型设置只能包含模型名称和推理强度。")
    model, effort = value["model"], value["reasoningEffort"]
    if not isinstance(model, str) or not isinstance(effort, str):
        raise SettingsError("模型名称和推理强度必须是文本。")
    model = model.strip()
    if model and not _MODEL.fullmatch(model):
        raise SettingsError("模型名称需为 1–128 位字母、数字或 . _ : / + -，不能包含空格。")
    if effort not in EFFORTS:
        raise SettingsError("推理强度无效，请重新选择。")
    return {"model": model, "reasoningEffort": effort}


def _stored(raw: bytes | None = None) -> dict[str, Any]:
    if raw is None:
        raw = _read_bytes(_path(), "全局设置")
    if not raw:
        if _path().exists():
            raise SettingsError("全局设置文件为空，请修复配置后重试。")
        return {"version": 1, "defaults": dict(DEFAULTS), "connections": {}}
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError):
        raise SettingsError("全局设置格式无效，请修复配置后重试。") from None
    if (not isinstance(value, dict) or set(value) != {"version", "defaults", "connections"}
            or type(value["version"]) is not int or value["version"] != 1
            or not isinstance(value["connections"], dict)):
        raise SettingsError("全局设置格式或版本无效，请修复配置后重试。")
    defaults = _defaults(value["defaults"])
    connections = {}
    for key, settings in value["connections"].items():
        if not isinstance(key, str) or not _ID.fullmatch(key):
            raise SettingsError("全局设置中的连接标识无效。")
        connections[key] = _connection(settings)
    return {"version": 1, "defaults": defaults, "connections": connections}


def task_defaults() -> dict[str, str]:
    """Return current defaults; callers copy these only into newly created tasks."""
    return _stored()["defaults"]


def connection_overrides() -> dict[str, dict[str, str]]:
    return _stored()["connections"]


def _home_config(home: Path) -> tuple[dict[str, Any], bytes]:
    raw = _read_bytes(home / "config.toml", "Codex 默认配置", limit=1024 * 1024)
    if not raw:
        return {}, raw
    if tomllib is None:
        raise SettingsError("当前 Python 缺少 TOML 读取支持，请安装 tomli 或使用 Python 3.11+ 启动服务。")
    try:
        config = tomllib.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError):
        raise SettingsError("Codex 默认配置格式无效，请修复后重试。") from None
    profile = config.get("profile")
    profiles = config.get("profiles")
    if isinstance(profile, str) and isinstance(profiles, dict) and isinstance(profiles.get(profile), dict):
        config = {**config, **profiles[profile]}
    return config, raw


def _public_text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def snapshot() -> dict[str, Any]:
    """Expose editable defaults and model information without credentials or paths."""
    import codex_connections as c

    raw = _read_bytes(_path(), "全局设置")
    stored = _stored(raw)
    base_raw = _read_bytes(c.SETTINGS_PATH, "Codex 连接配置")
    try:
        base = c._base_settings()
        background = c._selected(base, None, False)
    except c.ConnectionError as exc:
        raise SettingsError(str(exc)) from None
    if base_raw != _read_bytes(c.SETTINGS_PATH, "Codex 连接配置"):
        raise SettingsError("连接配置正在变化，请重新加载全局设置。", 409)
    fingerprint = hashlib.sha256()
    for data in (base_raw, raw):
        fingerprint.update(len(data).to_bytes(8, "big"))
        fingerprint.update(data)
    entries = []
    for mode, connection in [("default", {})] + list(base["connections"].items()):
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") if mode == "default" else Path(connection["home"])
        if mode != "default" and base.get("_legacy"):
            try:
                home = c.codex_desktop.legacy_background_home(base, connection, home)
            except c.ConnectionError as exc:
                raise SettingsError(str(exc)) from None
        inherited, home_raw = _home_config(home.expanduser())
        inherited.update(connection.get("config", {}))
        override = stored["connections"].get(mode, {"model": "", "reasoningEffort": ""})
        model = _public_text(inherited.get("model"))
        effort = _public_text(inherited.get("model_reasoning_effort"))
        entries.append({
            "id": mode, "label": connection.get("label", mode) if mode != "default" else "默认 Codex 环境",
            **override,
            "inheritedModel": model, "inheritedReasoningEffort": effort,
            "effectiveModel": override["model"] or model,
            "effectiveReasoningEffort": override["reasoningEffort"] or effort,
        })
        for data in (str(home).encode(), home_raw):
            fingerprint.update(len(data).to_bytes(8, "big"))
            fingerprint.update(data)
    return {"revision": fingerprint.hexdigest(), "defaults": stored["defaults"],
            "connections": entries, "backgroundConnection": background}


@contextmanager
def _write_lock(path: Path) -> Iterator[None]:
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_suffix(path.suffix + ".lock").open("a+b") as stream:
            if fcntl is not None:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def save(payload: Any) -> dict[str, Any]:
    """Validate and atomically save one complete settings form using its revision."""
    if not isinstance(payload, dict) or set(payload) != {"revision", "defaults", "connections"}:
        raise SettingsError("全局设置请求格式无效。")
    if not isinstance(payload["revision"], str) or not re.fullmatch(r"[a-f0-9]{64}", payload["revision"]):
        raise SettingsError("缺少有效的设置版本，请刷新后重试。", 409)
    defaults = _defaults(payload["defaults"])
    rows = payload["connections"]
    if not isinstance(rows, list) or len(rows) > 128:
        raise SettingsError("模型设置列表无效。")
    connections = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"id", "model", "reasoningEffort"}:
            raise SettingsError("模型设置条目无效。")
        mode = row["id"]
        if not isinstance(mode, str) or not _ID.fullmatch(mode) or mode in connections:
            raise SettingsError("模型设置包含无效或重复连接。")
        connections[mode] = _connection({key: row[key] for key in ("model", "reasoningEffort")})
    path = _path()
    temporary = None
    try:
        with _write_lock(path):
            current = snapshot()
            if payload["revision"] != current["revision"]:
                raise SettingsError("设置已在其他页面或配置文件中更新，请重新加载后再保存。", 409)
            if set(connections) != {row["id"] for row in current["connections"]}:
                raise SettingsError("连接列表已变化或不完整，请重新加载后再保存。", 409)
            saved = {"version": 1, "defaults": defaults, "connections": connections}
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                             prefix=".global-settings-", suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(saved, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            temporary = None
            return snapshot()
    except OSError:
        raise SettingsError("无法保存全局设置，请检查本机目录是否可写。") from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
