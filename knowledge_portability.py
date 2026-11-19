"""Pure, bounded serialization for portable DevConductor knowledge packages.

Review metadata describes the source only. Consumers must create pending local
candidates and must never derive publication or execution authorization from it.
"""

from __future__ import annotations

import hashlib
import html
import io
import json
import re
import zipfile
import zlib
from typing import Any


PACKAGE_FORMAT = "devconductor-knowledge"
SCHEMA_VERSION = 1
MAX_ITEMS = 200
MAX_PACKAGE_BYTES = 4 * 1024 * 1024
MAX_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_ZIP_ENTRIES = 8
MAX_ZIP_UNCOMPRESSED_BYTES = 8 * 1024 * 1024
KNOWLEDGE_TYPES = {"fact", "decision", "runbook", "pitfall", "acceptance", "skill", "automation"}
REVIEW_STATUSES = {"pending", "approved", "ignored"}
EVIDENCE_SOURCES = {"commit", "file", "test", "review", "manual"}
SOURCE_LIMITS = {
    "projectKey": 512,
    "repositoryUrl": 1200,
    "projectName": 240,
    "taskId": 160,
    "taskTitle": 240,
    "generatedAt": 80,
    "commitId": 160,
}
SEMANTIC_FIELDS = (
    "type", "title", "content", "scope", "appliesTo", "nonScope",
    "evidence", "suggestedTarget", "novelty",
)


class KnowledgePackageError(ValueError):
    """A knowledge package is invalid, unsupported, or exceeds a size limit."""


def normalize_scope(value: Any) -> str:
    if value == "project":
        return "project"
    if isinstance(value, str) and value in {"cross-project", "global-candidate", "team"}:
        return "cross-project"
    raise KnowledgePackageError("知识使用范围必须为 project 或 cross-project。")


def _text(value: Any, name: str, limit: int, *, required: bool = False) -> str:
    if not isinstance(value, str):
        raise KnowledgePackageError(f"{name} 必须为文本。")
    if "\x00" in value or any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise KnowledgePackageError(f"{name} 包含无效字符。")
    value = value.strip()
    if len(value) > limit:
        raise KnowledgePackageError(f"{name} 超过长度限制（{limit}）。")
    if required and not value:
        raise KnowledgePackageError(f"{name} 不能为空。")
    return value


def _strings(value: Any, name: str) -> list[str]:
    if not isinstance(value, list) or len(value) > 12:
        raise KnowledgePackageError(f"{name} 必须为最多 12 项的文本数组。")
    return [_text(item, name, 800, required=True) for item in value]


def _json_bytes(value: Any, *, pretty: bool = False) -> bytes:
    try:
        text = json.dumps(
            value, ensure_ascii=False, sort_keys=True, allow_nan=False,
            indent=2 if pretty else None, separators=None if pretty else (",", ":"),
        )
        return text.encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise KnowledgePackageError("知识包必须为有效的 JSON 数据。") from exc


def _check_size(value: Any) -> None:
    if len(_json_bytes(value, pretty=True)) > MAX_PACKAGE_BYTES:
        raise KnowledgePackageError("知识包 JSON 超过 4 MiB 限制。")


def _item(value: Any, *, verify_hash: bool) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise KnowledgePackageError("每条知识必须为 JSON 对象。")
    item = {
        "id": _text(value.get("id"), "id", 160, required=True),
        "type": _text(value.get("type"), "type", 40, required=True),
        "title": _text(value.get("title"), "title", 240, required=True),
        "content": _text(value.get("content"), "content", 6000, required=True),
        "scope": normalize_scope(value.get("scope")),
        "appliesTo": _strings(value.get("appliesTo", []), "appliesTo"),
        "nonScope": _strings(value.get("nonScope", []), "nonScope"),
        "suggestedTarget": _text(value.get("suggestedTarget", ""), "suggestedTarget", 1200),
        "novelty": _text(value.get("novelty", ""), "novelty", 1600),
    }
    if item["type"] not in KNOWLEDGE_TYPES:
        raise KnowledgePackageError("知识类型不受支持。")
    evidence = value.get("evidence", [])
    if not isinstance(evidence, list) or len(evidence) > 8:
        raise KnowledgePackageError("evidence 必须为最多 8 项的数组。")
    item["evidence"] = []
    for raw in evidence:
        if not isinstance(raw, dict):
            raise KnowledgePackageError("evidence 条目必须为 JSON 对象。")
        source = _text(raw.get("source"), "evidence.source", 40, required=True)
        if source not in EVIDENCE_SOURCES:
            raise KnowledgePackageError("证据来源类型不受支持。")
        item["evidence"].append({
            "source": source,
            "reference": _text(raw.get("reference"), "evidence.reference", 1200, required=True),
            "detail": _text(raw.get("detail", ""), "evidence.detail", 1600),
        })
    raw_source = value.get("source", {})
    if not isinstance(raw_source, dict):
        raise KnowledgePackageError("source 必须为 JSON 对象。")
    item["source"] = {
        key: _text(raw_source.get(key, ""), f"source.{key}", limit)
        for key, limit in SOURCE_LIMITS.items()
    }
    review_status = value.get("reviewStatus", value.get("status", "pending"))
    if not isinstance(review_status, str) or review_status not in REVIEW_STATUSES:
        raise KnowledgePackageError("reviewStatus 不受支持。")
    item["reviewStatus"] = review_status
    item["reviewedAt"] = _text(value.get("reviewedAt", ""), "reviewedAt", 80)
    content_hash = hashlib.sha256(_json_bytes({key: item[key] for key in SEMANTIC_FIELDS})).hexdigest()
    if verify_hash:
        supplied = value.get("contentHash")
        if not isinstance(supplied, str) or not re.fullmatch(r"[0-9a-f]{64}", supplied):
            raise KnowledgePackageError("知识缺少有效的 contentHash。")
        if supplied != content_hash:
            raise KnowledgePackageError("知识内容与 contentHash 不一致，请重新导出。")
    item["contentHash"] = content_hash
    return item


def _items(values: Any, *, verify_hash: bool) -> list[dict[str, Any]]:
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_ITEMS:
        raise KnowledgePackageError(f"知识包必须包含 1–{MAX_ITEMS} 条知识。")
    result = []
    seen = set()
    for value in values:
        item = _item(value, verify_hash=verify_hash)
        identity = (item["source"]["projectKey"], item["source"]["taskId"], item["id"], item["contentHash"])
        if identity in seen:
            raise KnowledgePackageError("知识包包含重复的来源条目。")
        seen.add(identity)
        result.append(item)
    return result


def build_package(items: Any, *, exported_at: str) -> dict[str, Any]:
    """Create an allowlisted package; the caller chooses reviewed export items."""
    package = {
        "format": PACKAGE_FORMAT,
        "schemaVersion": SCHEMA_VERSION,
        "exportedAt": _text(exported_at, "exportedAt", 80, required=True),
        "items": _items(items, verify_hash=False),
    }
    _check_size(package)
    return package


def validate_package(value: Any) -> list[dict[str, Any]]:
    """Validate hashes and return clean source records, never active candidates."""
    if not isinstance(value, dict) or value.get("format") != PACKAGE_FORMAT:
        raise KnowledgePackageError("文件不是 DevConductor 知识包。")
    version = value.get("schemaVersion")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise KnowledgePackageError("知识包 schemaVersion 不受支持。")
    _text(value.get("exportedAt"), "exportedAt", 80, required=True)
    _check_size(value)
    return _items(value.get("items"), verify_hash=True)


def _normalized_package(value: Any) -> dict[str, Any]:
    items = validate_package(value)
    return {
        "format": PACKAGE_FORMAT,
        "schemaVersion": SCHEMA_VERSION,
        "exportedAt": _text(value["exportedAt"], "exportedAt", 80, required=True),
        "items": items,
    }


def _inline(value: str) -> str:
    return re.sub(r"([\\`*_\[\]#])", r"\\\1", html.escape(" ".join(value.split())))


def render_markdown(package: Any) -> str:
    """Render both reuse layers without giving imported records trusted status."""
    normalized = _normalized_package(package)
    lines = [
        "# DevConductor 知识包", "",
        f"导出时间：{_inline(normalized['exportedAt'])}", "",
        "使用说明：跨项目知识应先核对适用条件；当前项目知识须核对来源项目和接收项目的环境、代码及配置。",
        "导入后的知识一律待审核，来源审核结果仅供追溯；导入或阅读本文件不代表发布共享记忆，也不授权执行 Skill 或自动化。",
        "当前代码、配置、测试和人工确认优先于历史知识。knowledge.json 用于结构化导入，本文件可直接阅读和转交。", "",
    ]
    for scope, label in (("cross-project", "可跨项目使用"), ("project", "当前项目使用")):
        lines.extend([f"## {label}", ""])
        items = [item for item in normalized["items"] if item["scope"] == scope]
        if not items:
            lines.extend(["暂无条目。", ""])
        for item in items:
            source = item["source"]
            lines.extend([
                f"### {_inline(item['title'])}", "",
                f"类型：{_inline(item['type'])} · 来源审核：{_inline(item['reviewStatus'])}", "",
                item["content"], "",
            ])
            for field, field_label in (("appliesTo", "适用条件"), ("nonScope", "不适用范围")):
                if item[field]:
                    lines.extend([f"**{field_label}**", ""])
                    lines.extend(f"- {_inline(text)}" for text in item[field])
                    lines.append("")
            if item["evidence"]:
                lines.extend(["**证据**", ""])
                lines.extend(
                    f"- {_inline(entry['source'])}：{_inline(entry['reference'])} — {_inline(entry['detail'])}"
                    for entry in item["evidence"]
                )
                lines.append("")
            for field, field_label in (("suggestedTarget", "建议去向"), ("novelty", "复用价值")):
                if item[field]:
                    lines.extend([f"{field_label}：{_inline(item[field])}", ""])
            source_parts = [
                f"{label}：{_inline(source[key])}" for key, label in (
                    ("projectName", "项目"), ("projectKey", "项目标识"), ("repositoryUrl", "仓库"),
                    ("taskTitle", "任务"), ("taskId", "任务 ID"), ("generatedAt", "生成时间"), ("commitId", "Commit"),
                ) if source[key]
            ]
            lines.extend([
                "来源：" + ("；".join(source_parts) or "未提供项目来源"), "",
                f"来源条目 ID：{_inline(item['id'])}", "",
                f"内容 Hash：`{item['contentHash']}`", "",
            ])
    return "\n".join(lines).rstrip() + "\n"


def encode_zip(package: Any) -> bytes:
    normalized = _normalized_package(package)
    data = _json_bytes(normalized, pretty=True)
    markdown = render_markdown(normalized).encode("utf-8")
    if len(data) + len(markdown) > MAX_ZIP_UNCOMPRESSED_BYTES:
        raise KnowledgePackageError("导出知识包超过解压大小限制。")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("knowledge.json", data)
        archive.writestr("knowledge.md", markdown)
    result = buffer.getvalue()
    if len(result) > MAX_UPLOAD_BYTES:
        raise KnowledgePackageError("导出知识包超过文件大小限制。")
    return result


def _json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise KnowledgePackageError("知识包 JSON 包含重复字段。")
        result[key] = value
    return result


def decode_upload(filename: str, data: bytes) -> dict[str, Any]:
    """Read JSON or the single root knowledge.json inside a bounded in-memory ZIP."""
    if not isinstance(filename, str) or not isinstance(data, bytes) or not data:
        raise KnowledgePackageError("请选择有效的 JSON 或 ZIP 知识包。")
    if len(data) > MAX_UPLOAD_BYTES:
        raise KnowledgePackageError("上传文件超过 8 MiB 限制。")
    if filename.lower().endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                entries = archive.infolist()
                if not 1 <= len(entries) <= MAX_ZIP_ENTRIES:
                    raise KnowledgePackageError("ZIP 文件条目数量超限。")
                if sum(entry.file_size for entry in entries) > MAX_ZIP_UNCOMPRESSED_BYTES:
                    raise KnowledgePackageError("ZIP 解压大小超过 8 MiB 限制。")
                targets = [entry for entry in entries if entry.filename == "knowledge.json"]
                if len(targets) != 1 or targets[0].is_dir():
                    raise KnowledgePackageError("ZIP 必须包含唯一的根目录 knowledge.json。")
                target = targets[0]
                if target.flag_bits & 1 or target.file_size > MAX_PACKAGE_BYTES:
                    raise KnowledgePackageError("knowledge.json 已加密或超过 4 MiB 限制。")
                with archive.open(target) as stream:
                    data = stream.read(MAX_PACKAGE_BYTES + 1)
        except KnowledgePackageError:
            raise
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError, EOFError, ValueError, zlib.error) as exc:
            raise KnowledgePackageError("ZIP 文件无效或压缩格式不受支持。") from exc
    elif not filename.lower().endswith(".json"):
        raise KnowledgePackageError("只支持 .json 或 .zip 知识包。")
    if len(data) > MAX_PACKAGE_BYTES:
        raise KnowledgePackageError("知识包 JSON 超过 4 MiB 限制。")
    try:
        value = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_json_object)
    except (UnicodeError, ValueError, RecursionError) as exc:
        if isinstance(exc, KnowledgePackageError):
            raise
        raise KnowledgePackageError("知识包不是有效的 UTF-8 JSON。") from exc
    return _normalized_package(value)
