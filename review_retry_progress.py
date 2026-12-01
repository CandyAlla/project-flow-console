"""Bound repeated invalid Reviews without waiving findings or acceptance.

The controller supplies current input fingerprints and unique attempt IDs.
Only validated coverage earns progress; changes to summaries/error prose do not.
"""
from __future__ import annotations

import copy
import hashlib
import json

import review_obligations

MAX_UNCHANGED_ATTEMPTS = 2


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def coverage(payload, request, basis, *, rule_digest=""):
    if not isinstance(payload, dict):
        return []
    result = {"structured_report"}
    if rule_digest and payload.get("rule_contract_digest") != rule_digest:
        return sorted(result)
    result.add("current_rules")
    if (not review_obligations.required(request) or request.get("errors")
            or request.get("basis") != basis
            or payload.get("finding_resolution_digest") != request.get("request_digest")):
        return sorted(result)
    rows = payload.get("finding_resolutions")
    if not isinstance(rows, list):
        return sorted(result)
    for item in request.get("obligations", []):
        matching = [row for row in rows if isinstance(row, dict) and row.get("finding_id") == item["finding_id"]]
        single = review_obligations.request({"findings": [item["finding"]]}, basis)
        report = {**payload, "finding_resolution_digest": single["request_digest"], "finding_resolutions": matching}
        if not review_obligations.validate(report, single, basis):
            result.add(item["finding_id"])
    return sorted(result)


def record(execution, *, attempt, generation, basis, errors, covered=(), obligation_ids=(), source_errors=(), at=""):
    previous = execution.get("reviewRetryProgress") or {}
    if previous.get("attempt") == attempt:
        return previous
    same = previous.get("basis") == basis and previous.get("generation") == generation
    # Freeze the scoring scope for this actual input generation. Newly reported
    # findings still block and require coverage, but cannot extend retries forever.
    scope = (set(previous["progressScope"]) if same and "progressScope" in previous else
             {"structured_report", "current_rules", *obligation_ids})
    best = set(previous.get("covered") or []) if same else set()
    current = set(covered) & scope
    improved = current > best
    failures = (int(previous.get("unchangedAttempts") or 0) + 1
                if same and not improved else 1) if errors else 0
    # Regressions do not earn more attempts. Keep the best proven coverage.
    if improved or not same:
        best = current
    stopped = bool(errors and (source_errors or failures >= MAX_UNCHANGED_ATTEMPTS))
    reason = ("原审查记录不完整，重复补审无法补回原始依据；请核对保存的原报告和定位信息后继续。"
              if source_errors else
              "同一代码和输入连续两次补审未增加有效覆盖，已停止重复调用；请核对下列报告缺口，修正后继续。") if stopped else ""
    record = {"attempt": attempt, "generation": generation, "basis": basis,
              "covered": sorted(best), "progressScope": sorted(scope), "unchangedAttempts": failures, "stopped": stopped,
              "errors": list(errors), "sourceErrors": list(source_errors), "reason": reason, "at": at}
    if previous:
        execution.setdefault("reviewRetryHistory", []).append(copy.deepcopy(previous))
    execution["reviewRetryProgress"] = record
    return record


def stopped(execution):
    return bool((execution.get("reviewRetryProgress") or {}).get("stopped"))


def hold(c, task):
    """Called under the controller lock; pausing never changes original reports."""
    execution = task.get("execution") or {}
    state = execution.get("automaticRecovery") or {}
    progress = execution.get("reviewRetryProgress") or {}
    if (not progress.get("stopped") or not c.execution_continuation.enabled(execution)
            or execution.get("phase") != "review"
            or progress.get("generation") != state.get("generation")
            or not c.automatic_recovery_authorized(task, active=True)):
        return False
    try:
        if progress.get("basis") != c.review_retry_basis(task):
            return False
        fingerprint = c.automatic_recovery_fingerprint(task)
    except (KeyError, OSError, ValueError, c.WorkflowError, c.subprocess.SubprocessError):
        return False
    reason = progress["reason"] + " " + "；".join(progress.get("errors") or [])
    changed = state.get("stopReason") != "review_no_progress" or state.get("status") != "waiting_for_change"
    execution.update(status="needs_attention", error=reason)
    state.update(status="waiting_for_change", stopReason="review_no_progress", nextRetryAt=None,
                 reason=reason, fingerprint=fingerprint)
    if changed:
        c.add_event(task, reason, "warning")
    return True
