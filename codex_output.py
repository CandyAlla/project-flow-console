"""Strict, dependency-free decoding of the project's structured Codex results."""

from __future__ import annotations

import json
import math
import re
from typing import Any


class StructuredOutputError(ValueError):
    """An unusable result or unsupported schema, without including model output."""


_KEYWORDS = {
    "type", "required", "properties", "additionalProperties", "items",
    "minItems", "maxItems", "enum", "minimum", "maximum", "pattern",
    "minLength", "maxLength", "anyOf", "description",
}
_TYPES = {"object", "array", "string", "integer", "number", "boolean", "null"}


def _check_schema(schema: Any) -> None:
    """Check every branch before validation, including unused optional properties."""
    if not isinstance(schema, dict) or set(schema) - _KEYWORDS:
        raise StructuredOutputError("结构化输出 Schema 含不支持的规则。")
    if "type" in schema and (
        not isinstance(schema["type"], str) or schema["type"] not in _TYPES
    ):
        raise StructuredOutputError("结构化输出 Schema 的类型规则无效。")
    if "description" in schema and not isinstance(schema["description"], str):
        raise StructuredOutputError("结构化输出 Schema 的说明规则无效。")
    if "properties" in schema:
        properties = schema["properties"]
        if not isinstance(properties, dict) or any(not isinstance(key, str) for key in properties):
            raise StructuredOutputError("结构化输出 Schema 的字段规则无效。")
        for child in properties.values():
            _check_schema(child)
    if "required" in schema:
        required = schema["required"]
        if (
            not isinstance(required, list)
            or any(not isinstance(key, str) for key in required)
            or len(set(required)) != len(required)
        ):
            raise StructuredOutputError("结构化输出 Schema 的必填规则无效。")
    if "additionalProperties" in schema:
        additional = schema["additionalProperties"]
        if not isinstance(additional, bool):
            _check_schema(additional)
    if "items" in schema:
        _check_schema(schema["items"])
    for key in ("minItems", "maxItems", "minLength", "maxLength"):
        if key in schema and (type(schema[key]) is not int or schema[key] < 0):
            raise StructuredOutputError("结构化输出 Schema 的长度规则无效。")
    for key in ("minimum", "maximum"):
        if key in schema and (
            type(schema[key]) not in (int, float)
            or (isinstance(schema[key], float) and not math.isfinite(schema[key]))
        ):
            raise StructuredOutputError("结构化输出 Schema 的数值范围无效。")
    if "enum" in schema and (not isinstance(schema["enum"], list) or not schema["enum"]):
        raise StructuredOutputError("结构化输出 Schema 的枚举规则无效。")
    if "pattern" in schema:
        try:
            if not isinstance(schema["pattern"], str):
                raise TypeError
            re.compile(schema["pattern"])
        except (TypeError, re.error):
            raise StructuredOutputError("结构化输出 Schema 的文本匹配规则无效。") from None
    if "anyOf" in schema:
        branches = schema["anyOf"]
        if not isinstance(branches, list) or not branches:
            raise StructuredOutputError("结构化输出 Schema 的候选规则无效。")
        for branch in branches:
            _check_schema(branch)


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "integer":
        return type(value) is int or (type(value) is float and value.is_integer())
    if expected == "number":
        return type(value) in (int, float)
    return isinstance(value, {
        "object": dict, "array": list, "string": str,
        "boolean": bool, "null": type(None),
    }[expected])


def _json_equal(left: Any, right: Any) -> bool:
    # Python equates True with 1, whereas JSON Schema treats them as distinct.
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_json_equal(left[key], right[key]) for key in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_json_equal(a, b) for a, b in zip(left, right))
    return left == right


def _validate(value: Any, schema: dict[str, Any]) -> None:
    if "type" in schema and not _matches_type(value, schema["type"]):
        raise StructuredOutputError("结构化结果字段类型不符合 Schema。")
    if "enum" in schema and not any(_json_equal(value, item) for item in schema["enum"]):
        raise StructuredOutputError("结构化结果字段值不在 Schema 允许的范围内。")
    if "anyOf" in schema:
        for branch in schema["anyOf"]:
            try:
                _validate(value, branch)
                break
            except StructuredOutputError:
                pass
        else:
            raise StructuredOutputError("结构化结果不符合 Schema 的任何候选规则。")
    if isinstance(value, dict):
        if any(key not in value for key in schema.get("required", [])):
            raise StructuredOutputError("结构化结果缺少 Schema 要求的必填字段。")
        properties = schema.get("properties", {})
        additional = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in properties:
                _validate(item, properties[key])
            elif additional is False:
                raise StructuredOutputError("结构化结果包含 Schema 不允许的额外字段。")
            elif isinstance(additional, dict):
                _validate(item, additional)
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", math.inf):
            raise StructuredOutputError("结构化结果的数组长度不符合 Schema。")
        if "items" in schema:
            for item in value:
                _validate(item, schema["items"])
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", math.inf):
            raise StructuredOutputError("结构化结果的文本长度不符合 Schema。")
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            raise StructuredOutputError("结构化结果的文本格式不符合 Schema。")
    if type(value) in (int, float):
        if value < schema.get("minimum", -math.inf) or value > schema.get("maximum", math.inf):
            raise StructuredOutputError("结构化结果的数值不符合 Schema 范围。")


def _object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise StructuredOutputError("结构化结果包含重复字段，无法可靠解析。")
        result[key] = value
    return result


def _invalid_constant(_value: str) -> Any:
    raise StructuredOutputError("结构化结果包含 JSON 不允许的非有限数值。")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        _invalid_constant("")
    return number


def _unwrap(content: str) -> tuple[str, list[str]]:
    if not isinstance(content, str):
        raise StructuredOutputError("Codex 结构化结果必须是文本。")
    notes: list[str] = []
    text = content.strip()
    if text.startswith("\ufeff"):
        text = text[1:].strip()
        notes.append("已移除结果开头的 BOM。")
    while text.startswith("<think>"):
        end = text.find("</think>", len("<think>"))
        if end == -1 or "<think>" in text[len("<think>"):end]:
            raise StructuredOutputError("Codex 输出的思考标签包装不完整或嵌套，无法可靠解析。")
        text = text[end + len("</think>"):].strip()
        if "已移除结果开头的思考标签包装。" not in notes:
            notes.append("已移除结果开头的思考标签包装。")
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) < 3 or lines[0].strip().lower() != "```json" or lines[-1].strip() != "```":
            raise StructuredOutputError("Codex 输出的 JSON 代码围栏不完整或含额外内容。")
        text = "\n".join(lines[1:-1]).strip()
        notes.append("已移除完整的 JSON 代码围栏。")
    if not text:
        raise StructuredOutputError("Codex 结构化结果为空。")
    return text, notes


def _decode_json(text: str) -> Any:
    try:
        return json.loads(
            text, object_pairs_hook=_object_pairs,
            parse_constant=_invalid_constant, parse_float=_finite_float,
        )
    except StructuredOutputError:
        raise
    except (ValueError, RecursionError):
        raise StructuredOutputError("Codex 输出必须包含且仅包含一个完整的 JSON 对象；检测到无效格式、额外内容或截断。") from None


def parse_structured_output(
    content: str, schema: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Decode exactly one object; normalize only explicit, complete outer wrappers."""
    if schema is not None:
        try:
            _check_schema(schema)
        except RecursionError:
            raise StructuredOutputError("结构化输出 Schema 嵌套过深。") from None
    text, notes = _unwrap(content)
    payload = _decode_json(text)
    if not isinstance(payload, dict):
        raise StructuredOutputError("Codex 结构化结果必须是 JSON 对象。")
    if schema is not None:
        try:
            _validate(payload, schema)
        except RecursionError:
            raise StructuredOutputError("Codex 结构化结果嵌套过深。") from None
    return payload, notes


def _without_trailing_commas(text: str) -> str:
    """Remove commas after complete values only, outside JSON strings."""
    quoted = escaped = False
    previous = ""
    removed = []
    for index, char in enumerate(text):
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
                previous = char
            continue
        if char == '"':
            quoted = True
        elif char == "," and previous and previous not in "[{,:":
            closing = index + 1
            while closing < len(text) and text[closing] in " \r\n\t":
                closing += 1
            if closing < len(text) and text[closing] in "}]":
                removed.append(index)
        if char not in " \r\n\t":
            previous = char
    if not removed:
        return text
    boundaries = [-1, *removed, len(text)]
    return "".join(text[start + 1:end] for start, end in zip(boundaries, boundaries[1:]))


def parse_repairable_object(content: str) -> tuple[dict[str, Any], list[str]]:
    """Decode one complete report with narrowly defined, reversible packaging errors."""
    text, notes = _unwrap(content)
    if len(text) > 4_000_000:
        raise StructuredOutputError("结果超出本地格式修复大小上限。")

    def decode(text: str) -> Any:
        normalized = _without_trailing_commas(text)
        if normalized != text:
            notes.append("移除 JSON 末尾多余逗号")
        return _decode_json(normalized)

    value = decode(text)
    if isinstance(value, str):
        value = decode(value.strip())
        notes.append("解开一层 JSON 字符串包装")
    if isinstance(value, list) and len(value) == 1:
        value = value[0]
        notes.append("解开单结果数组包装")
    if not isinstance(value, dict):
        raise StructuredOutputError("本地格式修复需要一份完整的 JSON 对象。")
    return value, notes
