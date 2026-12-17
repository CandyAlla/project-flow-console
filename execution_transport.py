"""Classify errors at trusted runner boundaries, never business check text."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path

import blocker_recovery
import codex_output
import review_obligations

INTERNAL_PAUSE_REASONS = frozenset({
    "本轮执行中断，已保留结果；不会自动重复失败的调用。",
    "自动续接中断，已有结果保留；不会自动重试同一失败。",
    "服务重启中断了本轮；尚不能安全自动重放，执行断点已保留。",
})


def service_error_code(message: str) -> str | None:
    value = str(message)
    status = re.search(r"(?:HTTP(?:/\d(?:\.\d)?)?\s*|(?:unexpected\s+)?status(?:\s+code)?\s*[:=]?\s*)(429|502|503|504)\b", value, re.I)
    if status:
        return "rate_limited" if status[1] == "429" else "transient_service"
    if re.search(r"stream disconnected|connection (?:reset|closed)|broken pipe|server (?:disconnected|closed)|连接已断开", value, re.I):
        return "disconnected"
    if re.search(r"request timed out|connection timeout|请求超时", value, re.I):
        return "timeout"
    return None


def resolve_service_failure(execution: dict, expected: dict, run: dict, *, phase: str, at: str) -> bool:
    """A successful owned runner resolves its old transport error, never checks.

    The controller must guard lifecycle/run ownership before calling. A newer
    failure or success from a different phase cannot consume this record.
    Retry counters and transport history remain untouched.
    """
    slots = {"implementation": "execution", "review": "review", "blocker_recheck": "blockerRecheck"}
    if (phase not in slots or not expected or execution.get("serviceFailure") != expected
            or expected.get("phase") != phase or execution.get("phase") != phase
            or run.get("sessionSlot") != slots.get(phase)
            or not run.get("runId") or not run.get("finishedAt")):
        return False
    execution.setdefault("serviceFailureHistory", []).append({
        **copy.deepcopy(expected), "status": "resolved", "resolvedAt": at,
        "resolvedByRun": {key: copy.deepcopy(run.get(key)) for key in ("runId", "sessionSlot", "finishedAt")},
    })
    execution.pop("serviceFailure", None)
    return True


def structured_output_retry_prompt(task: dict, digest: str) -> str:
    failure = (task.get("execution") or {}).get("serviceFailure") or {}
    phase = (task.get("execution") or {}).get("phase")
    if failure.get("code") != "structured_output" or phase not in {"blocker_recheck", "review"}:
        return ""
    return ("\n\n上次只读调用的输出未通过结构校验，不是业务检查已经失败或通过。"
            "先核对控制台提供的断点，仅补查尚无有效证据的范围；"
            "格式修复及漏项补查由控制台单独处理，已有回执保留原来源，不得冒充本轮重新执行。"
            "最终仅输出一个符合当前Schema的JSON对象，补齐必填字段，不添加额外正文。"
            "rule_contract_digest如为必填，须逐字复制下列当前服务端值，不要自行缩写、计算或改写。\n"
            + json.dumps({"previous_format_error": str(failure.get("message") or "")[:2000],
                          "current_rule_contract_digest": digest,
                          "previous_raw_output": (failure.get("failedRun") or {}).get("outputPath", ""),
                          "previous_final_message": (failure.get("failedRun") or {}).get("messagePath", "")}, ensure_ascii=False))


def candidate_reports(candidates, parse, *, repairable=False):
    """Decode complete unambiguous objects only as rejected candidates."""
    reports = []
    for source, content in candidates:
        try:
            report, _ = parse(content, None)
        except ValueError:
            if not repairable:
                continue
            try:
                report, _ = codex_output.parse_repairable_object(content)
            except ValueError:
                continue
        if isinstance(report, dict):
            reports.append({"source": source, "report": report})
    return reports


def has_negative_report(report):
    verification = report.get("verification") if isinstance(report.get("verification"), list) else []
    checks = report.get("checks") if isinstance(report.get("checks"), list) else []
    resolutions = report.get("finding_resolutions") if isinstance(report.get("finding_resolutions"), list) else []
    knowledge = report.get("knowledge_review") if isinstance(report.get("knowledge_review"), list) else []
    return (any(isinstance(row, dict) and row.get("status") == "failed" for row in verification)
            or any(isinstance(row, dict) and isinstance(row.get("status"), str)
                   and row["status"] in {"open", "actionable"} for row in checks)
            or report.get("verdict") == "needs_fix"
            or any(isinstance(row, dict) and row.get("status") in ("needs_fix", "needs_review")
                   for row in resolutions)
            or any(isinstance(row, dict) and row.get("verdict") in ("needs_fix", "pending_verification")
                   for row in knowledge)
            or bool(review_candidate_checks(report)["checks"]))


def read_only_report(content, schema, slot, *, blockers=None, rule_digest=""):
    """Normalize complete facts using the effective schema of this original run."""
    if schema is None or slot not in {"review", "blockerRecheck"}:
        payload, notes = codex_output.parse_structured_output(content, schema)
        return payload, notes, None
    parse = codex_output.parse_structured_output
    validate_recheck = slot == "blockerRecheck" and blockers
    try:
        payload, notes = parse(content, schema)
        if validate_recheck:
            combined = blocker_recovery.combine_repeated_checks(payload)
            if combined:
                try:
                    parse(json.dumps(combined), schema)
                    blocker_recovery.validate_recheck_result(combined, blockers,
                        expected_rule_contract_digest=rule_digest)
                except ValueError:
                    # A missing obligation may still be supplemented under its
                    # exact identity. Never accept an incomplete combined file.
                    return payload, notes, None
                return combined, notes, {"validationError": "复核 ID 重复。",
                    "changes": ["相同复核项仅合并证据，保留所有原始输出。"]}
        return payload, notes, None
    except codex_output.StructuredOutputError as original:
        if str(original).startswith("结构化输出 Schema"):
            raise
        try:
            payload, notes = codex_output.parse_repairable_object(content)
            repairs = list(notes)
            repairs.extend(_normalize_report_fields(payload, schema, slot))
            normalized = json.dumps(payload, ensure_ascii=False)
            if validate_recheck:
                payload, derived = blocker_recovery.parse_recheck_output(
                    normalized, schema, blockers, expected_rule_contract_digest=rule_digest)
                blocker_recovery.validate_recheck_result(payload, blockers, expected_rule_contract_digest=rule_digest)
                repairs.extend(derived)
            else:
                payload, _ = parse(normalized, schema)
                if slot == "review" and (review_obligations.semantic_errors(payload)
                                          or payload.get("verdict") == "pass" and payload.get("findings")):
                    raise ValueError("Review 结论与发现不一致。")
            if not repairs:
                raise ValueError("无可恢复的格式问题。")
        except ValueError:
            raise original from None
        return payload, notes, {"validationError": str(original), "changes": repairs}


def _normalize_report_fields(report, schema, slot):
    repairs = []
    fields = schema.get("properties", {})
    if slot == "blockerRecheck":
        checks = report.get("checks")
        if isinstance(checks, list):
            display = fields.get("checks", {}).get("items", {}).get("required", [])
            for index, check in enumerate(checks):
                if not isinstance(check, dict):
                    continue
                path = f"checks[{index}]"
                if check.get("evidence_note") == "":
                    del check["evidence_note"]
                    repairs.append(path + ".evidence_note：移除空的额外展示字段")
                for field in ("title", "plain_finding"):
                    if field in display and field not in check:
                        check[field] = ""
                        repairs.append(f"{path}.{field}：补齐空的展示字段")
                _wrap_single_text(check, "evidence", path, repairs)
        return repairs

    _wrap_single_text(report, "verification_gaps", "", repairs)
    for field in ("findings", "check_reviews", "finding_resolutions", "source_resolutions", "knowledge_review"):
        rows = report.get(field)
        if not isinstance(rows, list):
            continue
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            path = f"{field}[{index}]"
            _wrap_single_text(row, "evidence_refs", path, repairs)
            if field != "findings":
                continue
            # These are standard naming variants of the same explicit
            # finding fields. Multiple spellings leave the report ambiguous.
            for name, aliases in (("detail", ("body", "description")), ("severity", ("priority",))):
                present = [alias for alias in aliases if alias in row]
                if name not in row and len(present) == 1:
                    alias = present[0]
                    row[name] = row.pop(alias)
                    repairs.append(f"{path}.{alias}：原值移入 {name}")
            line = row.get("line")
            if isinstance(line, str) and re.fullmatch(r"[1-9][0-9]{0,8}", line):
                row["line"] = int(line)
                repairs.append(path + ".line：转成同值整数")
    return repairs


def _wrap_single_text(row, field, path, repairs):
    value = row.get(field)
    if isinstance(value, str) and value.strip():
        row[field] = [value]
        repairs.append(f"{path + '.' if path else ''}{field}：保留原文作为单项列表")


def report_repair_receipt(run_id, source, content, schema_content, repairs):
    return {
        "version": 1, "runId": run_id, "source": source,
        "rawSha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "schemaSha256": hashlib.sha256(schema_content.encode("utf-8")).hexdigest(),
        **repairs,
    }


def review_candidate_checks(report):
    """Unvalidated findings become questions for recheck, never ledger evidence."""
    import hashlib
    checks = []
    for row in report.get("findings") if isinstance(report.get("findings"), list) else []:
        if not isinstance(row, dict):
            continue
        finding = row.get("detail") or row.get("body") or row.get("description") or row.get("title")
        if not isinstance(finding, str) or not finding.strip():
            continue
        title = row.get("title")
        if isinstance(title, str) and title.strip() and title.strip() not in finding:
            finding = title.strip() + " · " + finding
        identity = hashlib.sha256(json.dumps(row, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:20]
        checks.append({"id": "unvalidated-review-" + identity, "status": "open", "finding": finding,
                       "evidence": [json.dumps(row, ensure_ascii=False, sort_keys=True)],
                       "next_action": "按当前源码和批准规则独立核实未采纳 Review 的候选发现。"})
    return {"checks": checks, "verification": report.get("verification")}


def known_invalid_output(execution: dict, directory: Path, parse) -> bool:
    """Recognize only a stored owned format failure for one legacy migration.

    The actual output is revalidated with its saved request schema. An error
    string alone, a business finding, or an unowned path is never enough.
    """
    error = str(execution.get("error") or "")
    if not error.startswith(("Codex 结构化结果为空", "Codex 结构化结果校验失败", "后台执行 Thread 结果校验失败")):
        return False
    if "没有工具完成记录" in error or "没有命令执行" in error:
        return False
    phase = execution.get("phase")
    slot = {"blocker_recheck": "blockerRecheck", "review": "review"}.get(phase)
    run = ((execution.get("blockerRecheck") or {}).get("run")
           if phase == "blocker_recheck" else execution.get("lastCodexRun")) or {}
    if (not slot or run.get("sessionSlot") != slot or not run.get("runId")
            or not run.get("finishedAt") or not run.get("toolCompletions")):
        return False
    try:
        path = Path(run.get("outputPath") or "")
        schema = path.with_name(path.stem + ".schema.json")
        root = directory.resolve()
        for candidate in (path, schema):
            if (not candidate.is_absolute() or candidate.is_symlink() or candidate.parent.resolve() != root
                    or not candidate.is_file() or candidate.stat().st_size > 4_000_000):
                return False
        saved_schema = json.loads(schema.read_text(encoding="utf-8"))
        raw = path.read_text(encoding="utf-8")
        # The caller supplies the real parser and a specific validation error;
        # unrelated file/schema failures are not evidence of invalid output.
        try:
            parse(raw, saved_schema)
        except ValueError as exc:
            return not str(exc).startswith("结构化输出 Schema")
    except (OSError, ValueError, TypeError):
        return False
    return False
