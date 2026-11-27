"""Separate a narrowly identified Review handoff from implementation defects.

This adapter does not run or approve Review. Callers must supply the current
server-observed blocking checks and honor ``requires_standard_review`` by
executing the normal independent Review, even when the task used fast mode.
The input issue ledger and all original check statuses remain untouched.
"""
from __future__ import annotations

import copy
import re
from typing import Any

import director_check_recovery
import task_rules
from blocker_recovery import normalize_blockers

ISSUE_ID = "standard_independent_review"
KIND = "required_standard_review_step"
REASON = "仅待执行标准独立 Review，作为实施阻塞不适用；Review 尚未执行或通过。"


def director_review_requirements(task, checks):
    """Allow the read-only review explicitly required by a locally recoverable check.

    Opening a review does not consume any failed or skipped verification row.
    Both the current server projection and the director's exact accepted claim
    must identify the same unresolved issues.
    """
    execution = task.get("execution") or {}
    claim = execution.get("directorCheckRecovery") or {}
    auto = execution.get("automaticRecovery") or {}
    run = (execution.get("blockerRecheck") or {}).get("run") or {}
    if (claim.get("attempted") is not True or not claim.get("basis")
            or task.get("activeJob") != "execution" or auto.get("status") != "checking"
            or not claim.get("generation") or claim["generation"] != auto.get("generation")
            or not claim.get("runId") or claim["runId"] != run.get("runId")
            or not task.get("directorRequirementId") or task.get("stage") != "execute"
            or execution.get("phase") != "implementation" or execution.get("flowMode", "standard") != "standard"
            or execution.get("mode", "standard") != "standard" or not (task.get("plan") or {}).get("approved")
            or not task_rules.current_digest(task) or task_rules.validate_binding(task)):
        return []
    rows = director_check_recovery.local_checks(execution, review_task=task)
    ids = sorted(row["recovery_issue_id"] for row in rows)
    aliases = director_check_recovery.review_handoff_ids(execution, rows, checks)
    if (not ids or ids != claim.get("issues")
            or ids != sorted(c["id"] for c in checks if c.get("status") in {"actionable", "open"} and c["id"] not in aliases)):
        return []
    obligations = []
    reported = {check["id"]: check for check in execution["blockerRecheck"]["reportedResult"]["checks"]}
    for row in rows:
        binding = row.get("binding") or {}
        if director_check_recovery.bound_review_check(task, row):
            if not director_check_recovery.requests_review_now(reported[row["recovery_issue_id"]]):
                return []
            obligations.append({key: binding[key] for key in ("check_id", "scope", "pass_criteria")})
    return obligations


def _canonical(value: str) -> str:
    return re.sub(r"\s+", "", value).casefold().translate(str.maketrans({
        "，": ",", "；": ";", "。": ".",
    })).rstrip(".")


# This is a legacy administrative-record adapter, not a general natural-language
# defect classifier. Unknown descriptions, mixed repairs, and new IDs stay open.
_FINDINGS = {_canonical(value) for value in (
    "索引阻塞已解除，可以进入标准独立 Review；本轮本身不是 Review 通过。",
    "实施阻塞已解除，可以进入标准独立 Review；本轮本身不是 Review 通过。",
    "仅剩标准独立 Review 待执行；尚未 Review 通过。",
)}
_ACTIONS = {_canonical(value) for value in (
    "按标准独立 Review 门禁复核当前源码、检查证据和剩余 pending_verification，再进入人工验收。",
    "执行标准独立 Review，通过后再进入人工验收。",
)}
_EVIDENCE = {_canonical(value) for value in (
    "用户最新决定为“已修复，检查后恢复验收”。",
    "当前无 open 状态阻塞项；静态预填检查通过，范围外 failed 已完成适用性区分。",
    "本轮未提交、合并、编译、运行 Unity 或自动批准人工验收。",
    "标准独立 Review 尚未执行。",
    "本轮未执行独立 Review。",
    "已完成实施范围核实，下一步是标准独立 Review。",
)}


def _eligible_task(task: dict[str, Any]) -> bool:
    if (task.get("stage") not in {"execute", "bugfix"} or task.get("archived") or task.get("archivedAt")
            or (task.get("verification") or {}).get("approved")
            or (task.get("git") or {}).get("committed")
            or not (task.get("plan") or {}).get("approved")):
        return False
    execution = task.get("execution") or {}
    for field in ("review", "previousReview"):
        review = execution.get(field) or {}
        if not isinstance(review, dict) or review.get("verdict") == "needs_fix" or review.get("findings"):
            return False
    return True


def _administrative_issue(issue: Any) -> bool:
    if (not isinstance(issue, dict)
            or set(issue) != {"id", "status", "finding", "evidence", "next_action"}
            or issue.get("id") != ISSUE_ID
            or issue.get("status") not in {"open", "actionable", "pending_verification"}):
        return False
    finding, action, evidence = issue.get("finding"), issue.get("next_action"), issue.get("evidence")
    return bool(
        isinstance(finding, str) and _canonical(finding) in _FINDINGS
        and isinstance(action, str) and _canonical(action) in _ACTIONS
        and isinstance(evidence, list) and evidence
        and all(isinstance(value, str) and _canonical(value) in _EVIDENCE for value in evidence)
    )


def _conflicting_original(task: dict[str, Any]) -> bool:
    """A new administrative sentence must not reuse an existing defect's ID."""
    execution = task.get("execution") or {}
    result = execution.get("result") or {}
    originals = [*list(execution.get("completionBlockers") or []),
                 *list(result.get("blockers") or []), *list(result.get("issues") or []),
                 *list((execution.get("blockerRecheck") or {}).get("blockers") or [])]
    # Check each source separately; coalescing duplicate IDs could hide a defect
    # behind another record that happens to have the administrative wording.
    for original in originals:
        for item in normalize_blockers([original]):
            if item["id"] != ISSUE_ID:
                continue
            if isinstance(original, dict) and (
                    set(original) - {"id", "status", "finding", "evidence", "next_action"}
                    or "status" in original and original["status"] not in {"open", "actionable", "pending_verification", "resolved"}):
                return True
            if _canonical(item["finding"]) not in _FINDINGS:
                return True
            if any(_canonical(value) not in _EVIDENCE for value in item.get("evidence") or []):
                return True
            if item.get("next_action") and _canonical(item["next_action"]) not in _ACTIONS:
                return True
    return False


def normalize(
    task: dict[str, Any], issues: Any, *, blocking_checks: list[Any] | None = None,
) -> dict[str, Any]:
    """Return a derived issue ledger and an explicit, mandatory Review handoff.

    ``blocking_checks`` must be the current server gate result. Missing, unknown,
    or nonempty checks never grant an administrative exception. The caller must
    still enforce delivery, freshness, actual Review, and manual acceptance.
    """
    output = {"issues": copy.deepcopy(issues), "observations": [], "requires_standard_review": False}
    if not isinstance(blocking_checks, list) or blocking_checks or not isinstance(issues, list):
        return output
    if not _eligible_task(task) or _conflicting_original(task):
        return output
    ids = [issue.get("id") for issue in issues if isinstance(issue, dict)]
    if len(ids) != len(issues) or any(not isinstance(value, str) or not value for value in ids) or len(ids) != len(set(ids)):
        return output
    for index, issue in enumerate(issues):
        if not _administrative_issue(issue):
            continue
        original = copy.deepcopy(issue)
        output["observations"].append({
            "kind": KIND, "id": ISSUE_ID, "source": "server", "reason": REASON,
            "original": original, "required_step": "standard_independent_review",
        })
        output["issues"][index] = {
            **copy.deepcopy(issue), "status": "resolved", "finding": REASON,
            "evidence": [
                *issue["evidence"],
                f"原分类 {issue['status']}：{issue['finding']}",
                "服务端仅移除本项对实施阶段的阻塞；必须实际执行标准独立 Review，未批准 Review 或人工验收。",
            ],
        }
        output["requires_standard_review"] = True
    return output
