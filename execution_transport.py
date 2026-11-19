"""Classify errors at trusted runner boundaries, never business check text."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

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
            "本轮完整重新执行当前批准范围内的只读复核/Review，使用本轮真实工具证据；"
            "旧输出及工具回执仅为历史，不得沿用为本轮通过。"
            "最终仅输出一个符合当前Schema的JSON对象，补齐必填字段，不添加额外正文。"
            "rule_contract_digest如为必填，须逐字复制下列当前服务端值，不要自行缩写、计算或改写。\n"
            + json.dumps({"previous_format_error": str(failure.get("message") or "")[:2000],
                          "current_rule_contract_digest": digest,
                          "previous_raw_output": (failure.get("failedRun") or {}).get("outputPath", ""),
                          "previous_final_message": (failure.get("failedRun") or {}).get("messagePath", "")}, ensure_ascii=False))


def candidate_reports(candidates, parse):
    """Decode complete unambiguous objects only as rejected candidates."""
    reports = []
    for source, content in candidates:
        try:
            report, _ = parse(content, None)
        except ValueError:
            continue
        if isinstance(report, dict):
            reports.append({"source": source, "report": report})
    return reports


def has_negative_report(report):
    verification = report.get("verification") if isinstance(report.get("verification"), list) else []
    checks = report.get("checks") if isinstance(report.get("checks"), list) else []
    return (any(isinstance(row, dict) and row.get("status") == "failed" for row in verification)
            or any(isinstance(row, dict) and isinstance(row.get("status"), str)
                   and row["status"] in {"open", "actionable"} for row in checks)
            or bool(review_candidate_checks(report)["checks"]))


def review_candidate_checks(report):
    """Unvalidated findings become questions for recheck, never ledger evidence."""
    import hashlib
    checks = []
    for row in report.get("findings") if isinstance(report.get("findings"), list) else []:
        if not isinstance(row, dict):
            continue
        finding = row.get("body") or row.get("description") or row.get("title")
        if not isinstance(finding, str) or not finding.strip():
            continue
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
