"""Bounded diagnostics for rejected reports, never a replacement validator.

Returned quotes and source excerpts are untrusted material for a correction
prompt. Callers must still apply the original schema and evidence contract to
the corrected report. This module neither modifies reports nor reads sources.
"""
from __future__ import annotations

import json
import re
from typing import Any

import codex_output
from task_manager_analysis_contract import _quote_in


MAX_CONTENT_BYTES = 8 * 1024 * 1024
MAX_ISSUES = 20
MAX_NODES = 20_000
MAX_DEPTH = 80
MAX_PATH = 500
MAX_QUOTE = 400
MAX_EXCERPT = 700


def parse_unvalidated_report(content: str) -> dict | None:
    """Preserve a complete JSON object without treating it as a valid report."""
    if not isinstance(content, str) or len(content) > MAX_CONTENT_BYTES:
        return None
    if len(content.encode("utf-8", errors="replace")) > MAX_CONTENT_BYTES:
        return None
    try:
        return codex_output.parse_structured_output(content)[0]
    except (ValueError, RecursionError):
        return None


def _field(path: str, key: str) -> str:
    segment = "." + key if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) else "[" + json.dumps(key, ensure_ascii=False) + "]"
    return (path + segment)[:MAX_PATH]


def _excerpt(body: str, quote: str) -> str:
    """Find a raw source window; this does not normalize or approve a quote."""
    # Look for short literal anchors when a visible sentence crosses HTML tags.
    # Bound the work and return the exact raw substring, including those tags.
    body, quote = body[:600_000], quote[:4000]
    position = -1
    for width in (40, 20, 10, 6):
        if len(quote) < width:
            continue
        for start in dict.fromkeys((0, len(quote) // 3, 2 * len(quote) // 3, len(quote) - width)):
            anchor = quote[start:start + width]
            if len(anchor) == width and anchor.strip():
                position = body.find(anchor)
                if position >= 0:
                    break
        if position >= 0:
            break
    if position < 0:
        return ""
    start = max(0, position - 120)
    return body[start:start + MAX_EXCERPT]


def report_diagnostics(content: str, schema: dict, requirements: list, documents: list) -> dict:
    """Describe schema errors and document quote mismatches with bounded paths.

    ``issues`` are diagnostic candidates, not a complete validation result.
    Absence of issues does not establish scope, semantics, or code evidence.
    ``requirements`` is accepted alongside the caller's immutable materials;
    requirement/code validation remains owned by the full report contract.
    """
    payload = parse_unvalidated_report(content)
    result: dict[str, Any] = {"jsonComplete": payload is not None, "issues": [], "truncated": False}
    issues = result["issues"]

    def add(path: str, code: str, error: str, **details) -> None:
        if len(issues) >= MAX_ISSUES:
            result["truncated"] = True
            return
        issues.append({"path": path[:MAX_PATH], "code": code, "error": error[:300], **details})

    if payload is None:
        add("$", "invalid_json", "未取得单一完整 JSON 对象；请保留全部需求并重新输出完整报告，不补造截断内容。")
        return result
    try:
        codex_output._check_schema(schema)
    except (ValueError, RecursionError):
        add("$", "invalid_schema", "当前 Schema 无法核验；需要检查分析结构定义。")
        return result

    # Traverse separately so one structural error does not hide quote failures.
    pending = [(payload, schema, "$", 0)]
    visited = 0
    while pending and visited < MAX_NODES:
        value, rule, path, depth = pending.pop()
        visited += 1
        if depth > MAX_DEPTH:
            result["truncated"] = True
            continue
        shallow = {key: item for key, item in rule.items()
                   if key not in {"properties", "items", "required", "additionalProperties"}}
        try:
            codex_output._validate(value, shallow)
        except (ValueError, RecursionError) as exc:
            message = str(exc) if isinstance(exc, ValueError) else "字段嵌套过深。"
            if isinstance(value, list) and len(value) < rule.get("minItems", 0):
                message = f"数组至少需要 {rule['minItems']} 项，实际为 {len(value)} 项。"
                if path.endswith(".evidence"):
                    message += "缺材料说明应保留在 limitations；不能虚构证据或将无证据内容列为已知事实。"
            add(path, "schema", message)
            if "type" in rule and not codex_output._matches_type(value, rule["type"]):
                continue
        children = []
        if isinstance(value, dict):
            properties = rule.get("properties", {})
            for key in rule.get("required", []):
                if key not in value:
                    add(_field(path, key), "required", "缺少必填字段。")
            for key, item in value.items():
                child = properties.get(key)
                if child is None:
                    additional = rule.get("additionalProperties", True)
                    if additional is False:
                        add(_field(path, key), "additional_property", "Schema 不允许此额外字段。")
                    elif isinstance(additional, dict):
                        child = additional
                if child is not None:
                    children.append((item, child, _field(path, key), depth + 1))
        elif isinstance(value, list) and "items" in rule:
            children = [(item, rule["items"], f"{path}[{index}]"[:MAX_PATH], depth + 1)
                        for index, item in enumerate(value[:MAX_NODES])]
            if len(value) > MAX_NODES:
                result["truncated"] = True
        pending.extend(reversed(children))
    if pending:
        result["truncated"] = True

    document_map = {row["id"]: row for row in documents
                    if isinstance(row, dict) and isinstance(row.get("id"), str)}
    pending = [(payload, "$", 0)]
    visited = 0
    while pending and visited < MAX_NODES:
        value, path, depth = pending.pop()
        visited += 1
        if depth > MAX_DEPTH:
            result["truncated"] = True
            continue
        if isinstance(value, dict):
            if value.get("kind") == "document" and isinstance(value.get("sourceId"), str) and isinstance(value.get("quote"), str):
                source, quote = value["sourceId"], value["quote"]
                document = document_map.get(source)
                body = document.get("body", "") if document else ""
                if not isinstance(body, str):
                    body = ""
                if document is None or not quote.strip() or not _quote_in(quote, body):
                    details = {"sourceId": source[:100], "quote": quote[:MAX_QUOTE]}
                    message = "引文不是本次文档正文中的连续原文；需核对原文，不能跨 HTML 标签或表格拼接。"
                    code = "document_quote"
                    if document is None:
                        message = "引用的文档标识不在本次材料中。"
                    else:
                        found_metadata = False
                        for key in ("missingAttachments", "missingSections"):
                            for entry in document.get(key, []) if isinstance(document.get(key), list) else []:
                                if quote.strip() and isinstance(entry, str) and _quote_in(quote, entry):
                                    details.update(sourceField=key, sourceExcerpt=entry[:MAX_EXCERPT])
                                    message = "这条引文属于材料缺口记录，不是正文证据；应保留在 limitations 或待补材料说明中。"
                                    code, found_metadata = "material_gap_as_quote", True
                                    break
                            if found_metadata:
                                break
                        if not found_metadata:
                            excerpt = _excerpt(body, quote)
                            if excerpt:
                                details.update(sourceField="body", sourceExcerpt=excerpt)
                    add(path + ".quote", code, message, **details)
            else:
                pending.extend(reversed([(item, _field(path, key), depth + 1) for key, item in value.items()]))
        elif isinstance(value, list):
            pending.extend(reversed([(item, f"{path}[{index}]"[:MAX_PATH], depth + 1)
                                     for index, item in enumerate(value[:MAX_NODES])]))
            if len(value) > MAX_NODES:
                result["truncated"] = True
    if pending:
        result["truncated"] = True
    return result
