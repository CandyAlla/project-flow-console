"""Evidence contract for an explicitly selected challenge-style Review.

This uses the existing independent, read-only Review. Shape validation cannot
establish that a cited check ran or that a finding is correct; the main agent
still verifies it, and all existing version/acceptance gates remain applicable.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from codex_output import parse_structured_output


_FINDING_FIELDS = ("evidence_kind", "requirement", "trigger", "impact", "evidence_refs")
_CHECK_TEXT = ("requirement", "expected", "counterexample", "observation")


def schema_for_review(schema: dict, enabled: bool) -> dict:
    """Keep stored reports compatible while making each request native-strict."""
    result = copy.deepcopy(schema)
    properties = result.get("properties", {})
    required = list(result.get("required", []))
    if enabled and "challenge" in properties:
        required = list(dict.fromkeys([*required, "challenge"]))
    else:
        properties.pop("challenge", None)
        required = [field for field in required if field != "challenge"]
    result["required"] = required
    finding = properties.get("findings", {}).get("items", {})
    finding_properties = finding.get("properties", {})
    finding_required = list(finding.get("required", []))
    for field in _FINDING_FIELDS:
        if enabled and field in finding_properties:
            finding_required = list(dict.fromkeys([*finding_required, field]))
        else:
            finding_properties.pop(field, None)
            finding_required = [item for item in finding_required if item != field]
    if finding:
        finding["required"] = finding_required
    return result


def prompt() -> str:
    return """本轮显式选择有依据的挑战审查，沿用这一位独立 Review，不额外启动第二套审查。
先读原始需求材料、当前已确认规则和本轮真实增量，从需求独立推导预期，再设计高风险路径的反例；作者说明只作为线索，不用作者的生成映射证明其自身正确。
只在已授权的运行范围和适当隔离条件下复现；严格保持本轮只读及文件白名单，不启动未授权的编译、设备、外部写入或外部测试库检索。
在 challenge.scope 写清覆盖与排除范围。challenge.checks 逐项记录原需求/规则引用 requirement、独立预期 expected、反例触发 counterexample、实际观察 observation、证据类别 evidence_kind 和可追溯 evidence_refs。
source_confirmed 表示源码与调用链可以确定的事实；runtime_reproduced 仅表示本轮真实运行复现且有实际命令/日志/结果引用；未运行或依据不足使用 unverified，并同时写入 verification_gaps 与 challenge.limitations，不能声称已复现。
已确认缺陷仍使用现有 findings/needs_fix，每条提供 requirement、trigger、impact、准确 file/line、detail、evidence_kind 与 evidence_refs；待验证风险使用 verification_gaps，不另建状态，不因无法运行就删除风险。没有已确认缺陷时可 pass，但 pass 不等于运行或人工验收通过。
主代理须逐项核对原始意见与证据，保留确认、否定或待核实的理由；多数赞同、退出码或审查者自报均不能代替证据，也不能关闭现有未解决问题或绕过版本检查、人工验收。
只输出 Schema 字段；若无法完成审查，保留缺口，不伪造证据。"""


def validate(payload: Any) -> list[str]:
    """Validate an opted-in report, without modifying or independently approving it.

    The caller invokes this only for ``reviewMethod == 'challenge'``. Ordinary
    stored Review reports may omit all new fields and use the existing schema.
    """
    try:
        schema_path = Path(__file__).resolve().parent / "schemas" / "review.schema.json"
        schema = schema_for_review(json.loads(schema_path.read_text(encoding="utf-8")), True)
        parsed = parse_structured_output(json.dumps(payload, ensure_ascii=False), schema)[0]
    except (TypeError, ValueError, OSError, RecursionError):
        return ["挑战审查报告结构无效或缺少证据字段，请仅重试 Review；原始报告保留。"]

    errors: list[str] = []
    challenge = parsed["challenge"]
    if not challenge["scope"].strip():
        errors.append("挑战审查缺少实际覆盖与排除范围。")
    if not parsed["summary"].strip():
        errors.append("挑战审查缺少结论说明。")
    for index, check in enumerate(challenge["checks"], 1):
        if any(not check[field].strip() for field in _CHECK_TEXT):
            errors.append(f"反例 {index} 缺少原始需求、独立预期、触发条件或实际观察。")
        if any(not value.strip() for value in check["evidence_refs"]):
            errors.append(f"反例 {index} 含空白证据引用。")
        if check["evidence_kind"] != "unverified" and not check["evidence_refs"]:
            errors.append(f"反例 {index} 已声明源码确认或运行复现，但未提供证据引用。")
        if check["evidence_kind"] == "unverified" and (
                not parsed["verification_gaps"] or not challenge["limitations"]):
            errors.append(f"反例 {index} 尚未验证，必须在 verification_gaps 与 limitations 保留缺口。")

    findings = parsed["findings"]
    if bool(findings) != (parsed["verdict"] == "needs_fix"):
        errors.append("挑战审查的 verdict 与已确认 findings 不一致，不能把已确认缺陷报告为通过。")
    for index, finding in enumerate(findings, 1):
        if any(not finding[field].strip() for field in (
                "title", "file", "detail", "requirement", "trigger", "impact")):
            errors.append(f"发现 {index} 缺少准确位置、需求依据、触发、影响或说明。")
        if finding["line"] < 1:
            errors.append(f"发现 {index} 缺少有效源码行号。")
        if any(not value.strip() for value in finding["evidence_refs"]):
            errors.append(f"发现 {index} 含空白证据引用。")
    for field, values in (("verification_gaps", parsed["verification_gaps"]),
                          ("limitations", challenge["limitations"])):
        if any(not value.strip() for value in values):
            errors.append(f"挑战审查的 {field} 不能使用空白占位代替缺口说明。")
    return errors
