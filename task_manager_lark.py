"""Bounded, read-only Feishu Bitable imports using the local user's Lark CLI.

This reader is independent of task execution and never registers a task process.
Records are exported into a private temporary directory, normalized, then removed.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import subprocess
import tempfile
import time
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit


MAX_ROWS = 2000
MAX_FIELDS = 200
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
MAX_RECORD_BYTES = 16 * 1024 * 1024
COMMAND_TIMEOUT = 45
LARK_HOST_SUFFIXES = ("feishu.cn", "larksuite.com", "larkoffice.com")
_IDENTIFIER = re.compile(r"[A-Za-z0-9]{1,200}\Z")
_SOURCE_PATH = re.compile(r"/(?:base|wiki)/[A-Za-z0-9]{1,200}/?\Z")
_READ_COMMANDS = frozenset({"+url-resolve", "+field-list", "+view-get-filter", "+record-list"})


class ReaderError(Exception):
    """A safe, user-facing error; raw CLI output and credentials are excluded."""


def _validate_url(url: str):
    try:
        if not isinstance(url, str) or len(url) > 4096 or any(
            char.isspace() or ord(char) < 32 for char in url
        ):
            raise ValueError
        parsed = urlsplit(url)
        hostname = (parsed.hostname or "").lower()
        if (
            parsed.scheme != "https"
            or parsed.username is not None or parsed.password is not None
            or parsed.port not in {None, 443}
            or not any(hostname == host or hostname.endswith("." + host) for host in LARK_HOST_SUFFIXES)
            or not _SOURCE_PATH.fullmatch(parsed.path)
        ):
            raise ValueError
        query = parse_qs(parsed.query, keep_blank_values=True)
        for key in ("table", "view"):
            if key in query and (len(query[key]) != 1 or not _IDENTIFIER.fullmatch(query[key][0])):
                raise ValueError
        return parsed, query
    except (TypeError, ValueError):
        raise ReaderError("请输入飞书多维表格的 HTTPS base 或 wiki 链接；普通电子表格暂不支持。") from None


def _identifier(value: Any, prefix: str = "") -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value) or not value.startswith(prefix):
        raise ReaderError("飞书返回的资源标识无效，请检查表格链接。")
    return value


def _cli_error(stderr: bytes) -> ReaderError:
    # Classify locally, but never forward upstream messages, hints or tokens.
    message = stderr.decode("utf-8", errors="replace").lower()
    if "keychain" in message:
        return ReaderError("飞书读取无法访问本机钥匙串；请从可访问钥匙串的本机服务运行，未修改账号授权。")
    if any(word in message for word in ("missing_scope", "authorization", "unauthorized", "permission", "forbidden")):
        return ReaderError("当前飞书用户缺少读取该表格的授权或权限；请检查既有登录与表格访问权限。")
    if any(word in message for word in ("not logged", "login", "credential", "token expired")):
        return ReaderError("当前飞书用户登录不可用，请先在本机完成 Lark CLI 登录。")
    return ReaderError("飞书读取失败，请检查本机 Lark CLI、网络及表格访问权限。")


def _stop_process(process: subprocess.Popen) -> None:
    if process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass


def _run_cli(args: list[str], *, cwd: Path) -> dict[str, Any]:
    """Only fixed read commands, no shell, user identity, bounded pipes/files."""
    if (
        len(args) < 4 or args[0] != "base" or args[1] not in _READ_COMMANDS
        or args.count("--as") != 1 or args[args.index("--as") + 1:args.index("--as") + 2] != ["user"]
    ):
        raise ReaderError("任务管理器只允许使用飞书用户身份执行受限的读取命令。")
    executable = shutil.which("lark-cli")
    if not executable and Path("/opt/homebrew/bin/lark-cli").is_file():
        executable = "/opt/homebrew/bin/lark-cli"
    if not executable:
        raise ReaderError("未找到本机 lark-cli；请先完成本机飞书 CLI 配置。")
    env = os.environ.copy()
    env.update(LARKSUITE_CLI_NO_UPDATE_NOTIFIER="1", LARKSUITE_CLI_NO_SKILLS_NOTIFIER="1")
    try:
        process = subprocess.Popen(
            [executable, *args], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
        )
    except OSError:
        raise ReaderError("无法启动本机 lark-cli，请检查安装和执行权限。") from None
    outputs = {"stdout": bytearray(), "stderr": bytearray()}
    deadline = time.monotonic() + COMMAND_TIMEOUT
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ, "stdout")
            selector.register(process.stderr, selectors.EVENT_READ, "stderr")
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ReaderError("飞书读取超时，请稍后重试。")
                if any(path.stat().st_size > MAX_RECORD_BYTES for path in cwd.glob("*.ndjson")):
                    raise ReaderError("飞书导出超过大小上限，请在飞书缩小视图范围后重试。")
                for key, _ in selector.select(timeout=min(remaining, 0.1)):
                    chunk = os.read(key.fileobj.fileno(), 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    outputs[key.data].extend(chunk)
                    if sum(map(len, outputs.values())) > MAX_OUTPUT_BYTES:
                        raise ReaderError("飞书命令输出超过大小上限，未导入不完整数据。")
            try:
                returncode = process.wait(timeout=max(0.01, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                raise ReaderError("飞书读取超时，请稍后重试。") from None
        if returncode:
            raise _cli_error(bytes(outputs["stderr"]) + bytes(outputs["stdout"]))
        try:
            result = json.loads(outputs["stdout"])
        except (ValueError, UnicodeDecodeError):
            raise ReaderError("飞书 CLI 未返回有效 JSON，未导入数据。") from None
        if not isinstance(result, dict):
            raise ReaderError("飞书 CLI 返回格式不受支持，未导入数据。")
        return result
    finally:
        _stop_process(process)
        if process.stdout:
            process.stdout.close()
        if process.stderr:
            process.stderr.close()


def _data(result: Any) -> dict[str, Any]:
    if (
        not isinstance(result, dict) or result.get("ok") is not True
        or result.get("identity") != "user" or not isinstance(result.get("data"), dict)
    ):
        raise ReaderError("飞书 CLI 未返回成功的 user 身份读取结果。")
    return result["data"]


def _http_url(value: Any) -> str:
    if not isinstance(value, str) or any(ord(char) < 32 for char in value):
        return ""
    try:
        parsed = urlsplit(value)
        if parsed.scheme in {"https", "http"} and parsed.hostname and not parsed.username and not parsed.password:
            return value
    except ValueError:
        pass
    return ""


def _cell_text(value: Any) -> str:
    """Keep display names and real hyperlink targets, not user/file tokens."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        # Rich text is a sequence of fragments, multi-value cells are a list.
        rich = value and all(isinstance(item, dict) and "type" in item for item in value)
        return ("" if rich else "、").join(text for item in value if (text := _cell_text(item)))
    if isinstance(value, dict):
        label = _cell_text(value.get("text", value.get("name", value.get("title"))))
        target = next((_http_url(value.get(key)) for key in ("url", "href", "link") if _http_url(value.get(key))), "")
        if target:
            return target if not label or label == target else f"{label} ({target})"
        if label:
            return label
        if "full_address" in value:
            return _cell_text(value["full_address"])
        if "value" in value:
            return _cell_text(value["value"])
        if "text_arr" in value:
            return _cell_text(value["text_arr"])
        # Relation record ids are not personal identity or credential tokens.
        if isinstance(value.get("id"), str) and value["id"].startswith("rec"):
            return value["id"]
    return ""


def _read_records(path: Path) -> list[dict[str, Any]]:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_RECORD_BYTES:
        raise ReaderError("飞书导出文件缺失或超过大小上限，未导入数据。")
    try:
        with path.open("rb") as handle:
            payload = handle.read(MAX_RECORD_BYTES + 1)
        if len(payload) > MAX_RECORD_BYTES:
            raise ReaderError("飞书导出超过大小上限，未导入不完整数据。")
        records = [json.loads(line) for line in payload.splitlines() if line.strip()]
    except (OSError, ValueError, UnicodeDecodeError):
        raise ReaderError("飞书导出文件不完整或格式异常，未导入数据。") from None
    if len(records) > MAX_ROWS or not all(isinstance(record, dict) for record in records):
        raise ReaderError("飞书记录数量或格式超出支持范围，未导入数据。")
    return records


def _version_number(value: Any) -> tuple[int, ...] | None:
    if not isinstance(value, str) or len(value) > 100 or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", value):
        return None
    parts = [int(part) for part in value.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _expand_version_filter(
    view_filter: Any, version_field: str, fields: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, list[str]]:
    """Extend one positive numeric version selection; preserve every other rule.

    The override belongs to this read only. It never rewrites the Feishu view,
    removes filters, or fills older versions the user deliberately left out.
    Unknown filter forms must fail before exporting records.
    """
    error = "当前版本筛选无法安全扩展；请使用数字版本的正向选择，并与负责人、状态条件按“且”组合。原数据已保留。"
    if not isinstance(view_filter, dict) or set(view_filter) - {"logic", "conditions"}:
        raise ReaderError(error)
    logic = view_filter.get("logic", "and")
    conditions = view_filter.get("conditions", [])
    if logic not in {"and", "or"} or not isinstance(conditions, list):
        raise ReaderError(error)
    by_id = {field.get("id", field.get("field_id")): field for field in fields}
    version_schema = by_id.get(version_field)
    if version_schema is None:
        raise ReaderError("版本映射字段已不存在，请重新确认来源字段；原数据已保留。")
    matches = []
    for index, condition in enumerate(conditions):
        if (
            not isinstance(condition, list) or len(condition) not in {2, 3}
            or not isinstance(condition[0], str) or not isinstance(condition[1], str)
        ):
            raise ReaderError(error)
        reference = condition[0]
        referenced = [field for field in fields if reference in {field.get("id", field.get("field_id")), field["name"]}]
        if len(referenced) != 1:
            raise ReaderError("视图筛选字段无法唯一识别；原数据已保留，请检查来源字段。")
        if referenced[0] is version_schema:
            matches.append(index)
    if not matches:
        return None, []
    if len(matches) != 1 or (logic == "or" and len(conditions) != 1):
        raise ReaderError(error)
    condition = conditions[matches[0]]
    if (
        version_schema.get("type") != "select" or len(condition) != 3
        or condition[1] != "intersects" or not isinstance(condition[2], list) or not condition[2]
    ):
        raise ReaderError(error)
    selected = condition[2]
    numbers = [_version_number(value) for value in selected]
    if any(number is None for number in numbers):
        raise ReaderError(error)
    options = version_schema.get("options")
    if not isinstance(options, list) or any(not isinstance(option, dict) or not isinstance(option.get("name"), str) for option in options):
        raise ReaderError("版本选项未完整返回，无法发现新版本；原数据已保留。")
    latest = max(numbers)
    additions = sorted({
        option["name"] for option in options
        if (number := _version_number(option["name"])) is not None and number > latest
    }, key=lambda name: (_version_number(name), name))
    if not additions:
        return None, []
    expanded = copy.deepcopy(view_filter)
    expanded["conditions"][matches[0]][2] = [*selected, *additions]
    return expanded, additions


def read_source(
    url: str, runner: Callable[..., dict[str, Any]] | None = None, *, version_field: str = "",
) -> dict[str, Any]:
    """Read the selected view, optionally including its newer numeric versions.

    Test runners receive ``runner(args, cwd=temporary_directory)`` and return
    the CLI JSON object. For record-list they also write ``records.ndjson``.
    """
    parsed, query = _validate_url(url)
    run = runner or _run_cli
    temp_root = "/private/tmp" if Path("/private/tmp").is_dir() else None
    with tempfile.TemporaryDirectory(prefix="task-manager-lark-", dir=temp_root) as temp_name:
        directory = Path(temp_name)
        resolved = _data(run(["base", "+url-resolve", "--url", url, "--as", "user", "--format", "json"], cwd=directory))
        if resolved.get("resource_type") != "bitable" or resolved.get("block_type") not in {None, "table"}:
            raise ReaderError("第一版仅支持飞书多维表格的数据表；此链接不是受支持的数据表。")
        base = _identifier(resolved.get("base_token"))
        table = _identifier(resolved.get("table_id"), "tbl")
        view = _identifier(resolved["view_id"], "vew") if resolved.get("view_id") else ""
        if (query.get("table") and query["table"][0] != table) or (query.get("view") and query["view"][0] != view):
            raise ReaderError("飞书解析结果未保留链接中的数据表或视图范围，已停止导入。")
        coordinates = ["--base-token", base, "--table-id", table]
        schema = _data(run([
            "base", "+field-list", *coordinates, "--limit", str(MAX_FIELDS), "--as", "user", "--format", "json",
        ], cwd=directory))
        raw_fields = schema.get("fields")
        if not isinstance(raw_fields, list) or not raw_fields or len(raw_fields) > MAX_FIELDS:
            raise ReaderError("飞书字段列表无效或过多，无法完成字段映射。")
        total = schema.get("total")
        if (
            schema.get("has_more") is True or schema.get("truncated") is True
            or (total is not None and (type(total) is not int or total != len(raw_fields)))
            or (total is None and len(raw_fields) == MAX_FIELDS)
        ):
            raise ReaderError("飞书字段列表未完整返回，未导入数据。")
        fields = []
        for field in raw_fields:
            if not isinstance(field, dict) or not isinstance(field.get("name"), str):
                raise ReaderError("飞书字段定义格式异常。")
            fields.append({"key": _identifier(field.get("id", field.get("field_id")), "fld"), "name": field["name"]})
        if len({field["key"] for field in fields}) != len(fields):
            raise ReaderError("飞书字段标识重复，无法可靠关联。")
        override = None
        version_sync = None
        if view and version_field:
            filter_data = _data(run([
                "base", "+view-get-filter", *coordinates, "--view-id", view,
                "--as", "user", "--format", "json",
            ], cwd=directory))
            if "filter" not in filter_data:
                raise ReaderError("未能完整读取视图筛选；原数据已保留。")
            override, additions = _expand_version_filter(filter_data["filter"], version_field, raw_fields)
            version_sync = {"mode": "newer_versions", "addedVersions": additions}
        args = ["base", "+record-list", *coordinates]
        if view:
            args.extend(["--view-id", view])
        if override is not None:
            args.extend(["--filter-json", json.dumps(override, ensure_ascii=False)])
        # Explicit projection includes fields needed by the mapping UI without
        # changing its owner/status filters or the stable source identity.
        for field in fields:
            args.extend(["--field-id", field["key"]])
        args.extend(["--format", "ndjson", "--output", "records.ndjson", "--limit", str(MAX_ROWS), "--as", "user"])
        manifest = run(args, cwd=directory)
        if not isinstance(manifest, dict):
            raise ReaderError("飞书未返回有效的记录清单。")
        if "ok" in manifest:
            manifest = _data(manifest)
        if (
            manifest.get("has_more") is not False or manifest.get("truncated") is True
            or manifest.get("complete") is False or manifest.get("ignored_fields") or manifest.get("record_not_found")
        ):
            raise ReaderError("飞书数据未完整返回；第一版最多导入 2000 条，请缩小视图范围后重试。")
        if manifest.get("base_token") != base or manifest.get("table_id") != table:
            raise ReaderError("飞书记录清单与目标数据表不一致，已停止导入。")
        expected_scope = "filtered_records" if override is not None else "view_filtered_records"
        if view and (manifest.get("query_context") or {}).get("record_scope") != expected_scope:
            raise ReaderError("无法确认按链接中的视图筛选读取，已停止导入；未扩大为整表读取。")
        columns = manifest.get("columns")
        if not isinstance(columns, dict):
            raise ReaderError("飞书记录缺少字段映射清单，已停止导入。")
        column_by_id = {}
        for name, column in columns.items():
            if name == "record_id":
                continue
            if not isinstance(column, dict) or not isinstance(column.get("field_id"), str):
                raise ReaderError("飞书记录字段缺少稳定标识，已停止导入。")
            field_id = column["field_id"]
            if field_id in column_by_id:
                raise ReaderError("飞书导出字段标识重复，已停止导入。")
            column_by_id[field_id] = name
        if set(column_by_id) != {field["key"] for field in fields}:
            raise ReaderError("飞书字段在读取期间发生变化或未完整导出，请重新同步。")
        records = _read_records(directory / "records.ndjson")
        if type(manifest.get("records_count")) is not int or manifest["records_count"] != len(records):
            raise ReaderError("飞书导出记录数量不一致，未导入不完整数据。")
        canonical_query = {"table": table}
        if view:
            canonical_query["view"] = view
        source_url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(canonical_query), ""))
        rows = []
        seen = set()
        for record in records:
            record_id = _identifier(record.get("record_id"), "rec")
            if record_id in seen:
                raise ReaderError("飞书记录标识重复，已停止导入。")
            seen.add(record_id)
            rows.append({
                "key": record_id,
                "values": {field["key"]: _cell_text(record.get(column_by_id[field["key"]])) for field in fields},
                "url": source_url + "&" + urlencode({"record": record_id}),
            })
        result = {
            "source": {
                "kind": "bitable", "url": source_url,
                "name": str(resolved.get("title") or resolved.get("block_name") or "飞书多维表格"),
                "baseToken": base, "tableId": table, "viewId": view,
            },
            "fields": [{"key": field["key"], "name": column_by_id[field["key"]]} for field in fields],
            "rows": rows, "complete": True,
            "fetchedAt": datetime.now(timezone.utc).isoformat(),
        }
        if version_sync is not None:
            result["versionSync"] = version_sync
        return result
