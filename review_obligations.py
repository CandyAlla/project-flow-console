"""Keep previous Review findings visible until the next Review accounts for each.

The controller supplies and rechecks the candidate basis and independent run.
This module validates coverage and evidence references; it cannot establish that
a cited command ran or that a source claim is true. It never changes a verdict,
approves acceptance, or reopens a stored legacy task merely for being viewed.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any


_FIELDS = {"finding_id", "status", "detail", "evidence_refs"}
_STATES = {"resolved", "needs_fix", "needs_review"}
_EMPTY_FINDINGS_ERROR = "上一轮 Review 要求返修但缺少具体发现，需补齐原审查记录。"
_SOURCE_FIELDS = {"source_id", "status", "detail", "evidence_refs"}


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2).encode()).hexdigest()


def finding_id(finding: Any) -> str:
    """Match the existing blocker ID; moving a line does not create a new issue."""
    if not isinstance(finding, dict):
        return ""
    identity = {key: _text(finding.get(key)) for key in ("title", "detail", "file")}
    if not all(identity.values()):
        return ""
    identity["severity"] = finding.get("severity") or finding.get("priority")
    if identity["severity"] not in {"P0", "P1", "P2", "P3"}:
        return ""
    return "review-finding-" + _digest(identity)[:20]


def empty_failure(report: Any) -> bool:
    return (isinstance(report, dict) and report.get("verdict") == "needs_fix"
            and isinstance(report.get("findings"), list) and not report["findings"])


def semantic_errors(payload: Any) -> list[str]:
    """A newly returned empty repair verdict is a retryable report failure."""
    return (["Review 要求返修但未给出具体 finding；缺少复核证据应只重试审查。"]
            if empty_failure(payload) else [])


def request(previous_review: Any, basis: dict, prior_findings: Any = None, *, pending_request: Any = None) -> dict:
    """Freeze only the findings actually supplied to this new independent Review.

    Do not scan all history: doing so would reopen issues a newer Review closed.
    An invalid previous finding is kept as a coverage error, never silently lost.
    A caller retrying an unresolved request must pass ``pending_request``. Its
    coverage errors survive even if the latest report says pass with no findings.
    A saved, exactly empty repair report can instead request a new full-scope
    independent review. Its raw source and explicit evidence-backed receipt
    remain required; other input damage and real findings cannot be discarded.
    """
    previous = previous_review if isinstance(previous_review, dict) else {}
    findings = previous.get("findings") or []
    errors = []
    if not isinstance(findings, list):
        findings = []
        errors.append("上一轮 Review 的发现列表无效，需先补齐原审查记录。")
    else:
        findings = list(findings)
    if prior_findings is not None:
        if isinstance(prior_findings, list):
            findings = [*findings, *prior_findings]
        else:
            errors.append("提交复核的原发现列表无效，需先补齐原审查记录。")
    if pending_request is not None:
        if not isinstance(pending_request, dict):
            errors.append("待续接的 Review 逐项复核请求无效，不能丢弃原问题后重新判定通过。")
        else:
            unsigned = {key: value for key, value in pending_request.items() if key != "request_digest"}
            if pending_request.get("request_digest") != _digest(unsigned):
                errors.append("待续接的 Review 逐项复核请求已变化，需先核实原审查记录。")
            inherited_errors = pending_request.get("errors")
            inherited_obligations = pending_request.get("obligations")
            if (not isinstance(inherited_errors, list)
                    or any(not _text(error) for error in inherited_errors)
                    or not isinstance(inherited_obligations, list)):
                errors.append("待续接的 Review 原发现或错误记录不完整，不能按空列表关闭。")
            else:
                errors.extend(inherited_errors)
                for item in inherited_obligations:
                    if (not isinstance(item, dict) or not finding_id(item.get("finding"))
                            or item.get("finding_id") != finding_id(item["finding"])):
                        errors.append("待续接的 Review 包含无法识别的原发现，需先补齐原审查记录。")
                    else:
                        findings.append(copy.deepcopy(item["finding"]))
    obligations = []
    seen = set()
    for finding in findings:
        identity = finding_id(finding)
        if not identity:
            errors.append("上一轮 Review 有无法识别的发现，不能按空列表判定已全部关闭。")
            continue
        if identity not in seen:
            obligations.append({"finding_id": identity, "finding": copy.deepcopy(finding)})
            seen.add(identity)
    if previous.get("verdict") == "needs_fix" and not obligations and not errors:
        errors.append(_EMPTY_FINDINGS_ERROR)
    result = {"schema_version": 1, "basis": copy.deepcopy(basis),
              "obligations": obligations, "errors": list(dict.fromkeys(errors))}
    # Malformed findings cannot fit an obligation. Keep their original input
    # beside the error so later empty passes do not leave an untraceable blocker.
    sources = copy.deepcopy(pending_request.get("source_records") or []) if isinstance(pending_request, dict) else []
    if not isinstance(sources, list):
        sources = [{"origin": "invalid_pending_sources", "value": sources}]
    for origin, value in (("previous_review", previous), ("prior_findings", prior_findings)):
        items = value.get("findings") if origin == "previous_review" else value
        malformed = (items is not None and (not isinstance(items, list)
                     or any(not finding_id(item) for item in items)))
        if origin == "previous_review" and previous.get("verdict") == "needs_fix" and not items:
            malformed = True
        if errors and malformed:
            source = {"origin": origin, "value": copy.deepcopy(value)}
            if source not in sources:
                sources.append(source)
    if sources:
        result["source_records"] = sources
    # Migrate only the precisely known empty-verdict error. Corrupt requests,
    # malformed findings and unidentified errors continue to fail closed.
    empty_sources = [source for source in sources if isinstance(source, dict)
                     and source.get("origin") == "previous_review" and empty_failure(source.get("value"))]
    if empty_sources:
        result["errors"] = [error for error in result["errors"] if error != _EMPTY_FINDINGS_ERROR]
        result["source_rechecks"] = [
            {"source_id": "review-source-" + _digest(source)[:20], "source": copy.deepcopy(source)}
            for source in empty_sources]
    result["request_digest"] = _digest(result)
    return result


def required(value: Any) -> bool:
    return isinstance(value, dict) and bool(value.get("obligations") or value.get("errors") or value.get("source_rechecks"))


def full_review_required(value: Any) -> bool:
    """The controller must use fresh, complete task scope for an empty source."""
    return isinstance(value, dict) and bool(value.get("source_rechecks"))


def schema_for_review(schema: dict, value: Any) -> dict:
    """Require complete coverage only for a new request with previous findings."""
    result = copy.deepcopy(schema)
    properties = result.get("properties", {})
    fields = ("finding_resolutions", "finding_resolution_digest")
    must = list(result.get("required", []))
    if not full_review_required(value):
        properties.pop("source_resolutions", None)
        must = [field for field in must if field != "source_resolutions"]
    if not required(value):
        for field in fields:
            properties.pop(field, None)
        result["required"] = [field for field in must if field not in fields]
        return result
    result["required"] = list(dict.fromkeys([*must, *fields]))
    if "finding_resolution_digest" in properties:
        properties["finding_resolution_digest"]["enum"] = [value["request_digest"]]
    if "finding_resolutions" in properties:
        identities = [item["finding_id"] for item in value.get("obligations", [])]
        rows = properties["finding_resolutions"]
        rows.update(minItems=len(identities), maxItems=len(identities))
        if identities:
            rows["items"]["properties"]["finding_id"]["enum"] = identities
    if full_review_required(value):
        source_ids = [item["source_id"] for item in value["source_rechecks"]]
        properties["source_resolutions"] = {
            "type": "array", "minItems": len(source_ids), "maxItems": len(source_ids),
            "items": {"type": "object", "additionalProperties": False,
                "properties": {
                    "source_id": {"type": "string", "enum": source_ids},
                    "status": {"type": "string", "enum": ["rechecked"]},
                    "detail": {"type": "string", "minLength": 1, "maxLength": 4000},
                    "evidence_refs": {"type": "array", "minItems": 1, "maxItems": 16,
                                      "items": {"type": "string", "minLength": 1, "maxLength": 4000}}},
                "required": sorted(_SOURCE_FIELDS)}}
        result["required"].append("source_resolutions")
    return result


def prompt(value: Any) -> str:
    if not required(value):
        return ""
    return (
        "\n<previous-review-obligations>\n"
        + json.dumps(value, ensure_ascii=False, indent=2)
        + "\n</previous-review-obligations>\n"
        "逐项核对上列既有发现，不得仅返回总体 pass。finding_resolution_digest 原样填写 request_digest；"
        "finding_resolutions 必须覆盖全部 finding_id，每项恰好一次。"
        "请求中的 errors 是原审查记录尚未补齐的输入缺口；重试或空 findings 不会清除它们，"
        "需控制台核实并明确更正原记录，不能声称整体通过。"
        "source_rechecks 保存曾要求返修却没有具体 finding 的原报告；它们不表示已有代码缺陷已证实。"
        "存在此字段时，必须全新读取当前任务完整批准范围，重新检查需求和实现，不能只复用旧通过或只检查局部修复。"
        "source_resolutions 对每个 source_id 恰好记录一次 status=rechecked、实际核实的范围/原报告问题和具体证据引用。"
        "无新证据的空 pass 不能关闭该记录；发现实际缺陷时在 findings 中完整给出并返回 needs_fix。"
        "resolved 表示本轮独立核对确认已解决或原发现不成立，detail 说明结论与原触发条件，"
        "evidence_refs 引用本轮实际读取的源码位置或实际命令/输出；作者自报、文件存在及摘要相同不能单独关闭问题。"
        "needs_fix 表示原问题仍存在，将原 finding 保留在 findings（保留原 title/file/detail/severity，"
        "可更新 line；最新依据放在本项 detail），verdict=needs_fix。"
        "needs_review 表示本轮未覆盖或证据不足，包括严格白名单不含原发现文件；保持待复审，不假报已修复。"
        "不得将既有确认缺陷仅移到 verification_gaps 后给出整体 pass。"
        "新发现仍照常放在 findings；设备、编译、后台和升级等待继续放在 verification_gaps，"
        "不能仅因未运行就新增代码缺陷。所有结论仍受当前输入版本、只读范围和独立审查回执约束。"
    )


def _has_reference(values: Any) -> bool:
    """Reject empty claims; source/command references remain subject to Review."""
    if not isinstance(values, list) or not values or len(values) > 16:
        return False
    if any(not _text(value) or len(value) > 4000 for value in values):
        return False
    # Source locations or actual command/output references. No file/network read
    # is performed here, and matching a reference does not prove its contents.
    return any(re.search(r"(?:[\w./\\-]+\.[\w-]+(?::\d+|#L\d+)|"
                         r"(?:python3?|node|git|dotnet|pytest|npm|bash|sh)\s+\S+|"
                         r"[\w./\\-]+\.(?:log|json|txt)(?:\s|$|:))", value)
               for value in values)


def validate(payload: Any, value: Any, current_basis: Any) -> list[str]:
    """Return coverage errors for the *current request*, never rewrite reports."""
    if not required(value):
        return semantic_errors(payload)
    errors = [*list(value.get("errors") or []), *semantic_errors(payload)]
    unsigned = {key: val for key, val in value.items() if key != "request_digest"}
    if value.get("request_digest") != _digest(unsigned):
        errors.append("Review 逐项复核请求记录已变化，需按当前候选重新审查。")
    if not isinstance(current_basis, dict) or not current_basis or value.get("basis") != current_basis:
        errors.append("Review 逐项复核对应的源码、规则或输入版本已变化，不能沿用旧关闭记录。")
    if not isinstance(payload, dict):
        return [*errors, "Review 报告无效，原发现继续保留。"]
    if payload.get("finding_resolution_digest") != value.get("request_digest"):
        errors.append("Review 未绑定本轮逐项复核请求，请只重试审查并保留原发现。")
    rows = payload.get("finding_resolutions")
    if not isinstance(rows, list):
        return [*errors, "Review 缺少既有发现的逐项复核记录，整体通过不能关闭原问题。"]
    expected = {item["finding_id"]: item["finding"] for item in value.get("obligations", [])}
    actual = []
    current_findings = payload.get("findings") or []
    if not isinstance(current_findings, list):
        current_findings = []
        errors.append("Review findings 结构无效，无法核对未关闭问题。")
    current_ids = {finding_id(finding) for finding in current_findings}
    for row in rows:
        if (not isinstance(row, dict) or set(row) != _FIELDS or not _text(row.get("finding_id"))
                or row.get("status") not in _STATES or not _text(row.get("detail"))
                or len(row["detail"]) > 4000 or not isinstance(row.get("evidence_refs"), list)
                or len(row["evidence_refs"]) > 16
                or any(not _text(ref) or len(ref) > 4000 for ref in row["evidence_refs"])):
            errors.append("Review 逐项复核记录结构不完整，需补齐状态、依据与证据引用。")
            continue
        identity = row["finding_id"]
        actual.append(identity)
        if identity not in expected:
            continue
        name = expected[identity]["title"]
        if row["status"] == "resolved":
            if not _has_reference(row["evidence_refs"]):
                errors.append(f"原问题“{name}”缺少本轮具体源码或执行证据，不能仅凭已解决声明关闭。")
            if identity in current_ids:
                errors.append(f"原问题“{name}”同时声明已解决和仍需返修，需统一审查结论。")
        elif row["status"] == "needs_fix":
            if identity not in current_ids or payload.get("verdict") != "needs_fix":
                errors.append(f"原问题“{name}”仍需返修，必须保留 finding 和 needs_fix 结论。")
        else:
            errors.append(f"原问题“{name}”尚未覆盖或复核，需继续独立审查；不据此重复实施。")
    if len(actual) != len(set(actual)) or set(actual) != set(expected):
        errors.append("Review 逐项复核存在遗漏、重复或未知问题 ID，原发现不能被整体通过覆盖。")
    if full_review_required(value):
        expected_sources = {item["source_id"] for item in value["source_rechecks"]}
        source_rows = payload.get("source_resolutions")
        covered_sources = []
        for row in source_rows if isinstance(source_rows, list) else []:
            if (not isinstance(row, dict) or set(row) != _SOURCE_FIELDS
                    or row.get("status") != "rechecked" or not _text(row.get("source_id"))
                    or not _text(row.get("detail")) or len(row["detail"]) > 4000
                    or not _has_reference(row.get("evidence_refs"))):
                errors.append("空发现原报告缺少完整范围的新审查说明与具体证据，不能沿用整体通过。")
            else:
                covered_sources.append(row["source_id"])
        if len(covered_sources) != len(set(covered_sources)) or set(covered_sources) != expected_sources:
            errors.append("空发现原报告尚未由新的完整范围独立审查核实，需补齐 source_resolutions。")
    if payload.get("verdict") == "pass" and current_findings:
        errors.append("Review 仍有具体 finding，不能同时判定通过。")
    if payload.get("verdict") == "needs_fix" and not current_findings:
        errors.append("Review 要求返修但未给出具体 finding；缺少复核证据应只重试审查。")
    return list(dict.fromkeys(errors))


def assessment(payload: Any, value: Any, current_basis: Any, run: Any = None) -> dict:
    """Store a derived audit beside the unchanged raw independent report."""
    return {"schema_version": 1, "request": copy.deepcopy(value), "raw": copy.deepcopy(payload),
            "basis": copy.deepcopy(current_basis), "run": copy.deepcopy(run or {}),
            "errors": validate(payload, value, current_basis)}


def view(task: dict) -> dict:
    """Read-only projection; missing legacy records never reopen a task."""
    execution = task.get("execution") or {}
    report = execution.get("review") or {}
    record = execution.get("reviewObligations") or {}
    bound = bool(record and record.get("raw") == report)
    value = record.get("request") if bound else None
    if not required(value):
        value = request(execution.get("previousReview"), {})
    errors = copy.deepcopy(record.get("errors") or []) if bound else []
    rows = (report.get("finding_resolutions") or []) if bound else []
    resolutions = {row["finding_id"]: row for row in rows if isinstance(row, dict) and row.get("finding_id")}
    items = []
    for obligation in value.get("obligations", []):
        finding = obligation["finding"]
        row = resolutions.get(obligation["finding_id"]) or {}
        status = row.get("status") if bound and not errors else "unverified"
        items.append({"finding_id": obligation["finding_id"], "status": status or "unverified",
                      "reported_status": row.get("status") or "", "title": finding["title"],
                      "file": finding["file"], "line": finding.get("line"),
                      "detail": row.get("detail") or "历史报告未提供可核对的逐项关闭记录。",
                      "evidence_refs": copy.deepcopy(row.get("evidence_refs") or [])})
    return {"items": items, "errors": errors, "legacy": bool(items and not bound),
            "requires_review": bool(bound and errors),
            "scope": "独立审查的逐项覆盖记录；不代表编译、设备、后台或升级验收通过。"}
