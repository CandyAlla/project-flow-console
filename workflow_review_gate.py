"""Separate a narrowly identified Review handoff from implementation defects.

This adapter does not run or approve Review. Callers must supply the current
server-observed blocking checks and honor ``requires_standard_review`` by
executing the normal independent Review, even when the task used fast mode.
The input issue ledger and all original check statuses remain untouched.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import re
from typing import Any

import check_results
import director_check_recovery
import recovery_issue_identity
import task_rules
from blocker_recovery import normalize_blockers

ISSUE_ID = "standard_independent_review"
KIND = "required_standard_review_step"
REASON = "仅待执行标准独立 Review，作为实施阻塞不适用；Review 尚未执行或通过。"


def bound_required_review_check(task, row):
    binding = task_rules.check_binding(task, row.get("check_id"), row.get("scope"))
    return bool(binding and row.get("binding") == binding
                and director_check_recovery.required_review_binding(binding)
                and not row.get("spec"))


def _scoped_review_request(issue, row):
    """A pending request may name the bound review instead of its executor."""
    check_id = row.get("check_id")
    if (not check_id or not issue.get("evidence") or director_check_recovery.review_prerequisite(issue)
            or (row.get("binding") or {}).get("executor") != "independent_review"):
        return False
    action = issue.get("next_action") or ""
    # Only one review focus may follow the exact, full-scope dispatch. Do
    # not consume a second instruction, decision, or implementation step.
    match = re.fullmatch(r"控制台接续\s*" + re.escape(check_id) +
                         r"\s*的完整批准范围[，,]\s*核对([\w、 ]{1,96}(?:行为|顺序|路径|时序|逻辑))[。.]?", action)
    return bool(match and not re.search(
        r"先|再|须|需要|待|等待|授权|权限|批准|确认|产品|策划|负责人|QA|真机|设备|验收|修复|修正|返修|修改|补齐|提交|合并|跳过|暂缓|禁止",
        match[1], re.I))


def review_gap_issue(task, issue, row):
    """A shared ID alone cannot turn a prerequisite into a Review request."""
    if director_check_recovery.review_prerequisite(issue):
        return False
    if issue.get("finding") == recovery_issue_identity.blocker_message(row):
        return not issue.get("next_action") or issue["next_action"] == row.get("next_action")
    if issue.get("next_action"):
        if director_check_recovery.requests_review_now(issue):
            return True
        if (row.get("next_step") == "independent_review" and issue["next_action"] == row.get("next_action")
                and not director_check_recovery.review_prerequisite(issue)):
            # Reconciliation replaces an author's pending action with the
            # runner's instruction. Require the original explicit handoff too.
            execution = task.get("execution") or {}
            for entry in reversed(execution.get("recoveryIssueHistory") or []):
                if entry.get("basis") != (execution.get("checkResults") or {}).get("basis"):
                    continue
                originals = [item for item in (entry.get("original") or {}).get("issues") or []
                             if item.get("id") == issue.get("id") and item.get("finding") == issue.get("finding")]
                if originals:
                    return all(item.get("status") == "pending_verification"
                               and (director_check_recovery.requests_review_now(item)
                                    or _scoped_review_request(item, row)) for item in originals)
        return False
    # Completion messages retain the ID and finding but omit the action.
    # Recover it only from the exact current structured issue, never a stale
    # report or another issue that happens to reuse the same ID.
    sources = ((task.get("execution") or {}).get("result") or {}).get("issues") or []
    matching = [source for source in sources if isinstance(source, dict)
                and source.get("id") == issue.get("id")
                and source.get("finding") == issue.get("finding")]
    return bool(matching and all(source.get("status") == "actionable"
                                 and source.get("next_action") and review_gap_issue(task, source, row)
                                 for source in matching))


def pending_review_checks(task, blockers):
    """Recognize a handoff only when every current blocker is a declared Review gap."""
    rows = [row for row in (task["execution"].get("checkResults") or {}).get("items", [])
            if row.get("route") == "blocking"]
    if not rows or not blockers or task_rules.validate_binding(task):
        return []
    # The same gap can appear as a check-gap issue or a generated ledger
    # message. Compare exact server-bound identities, retaining unknown text
    # as a separate blocker rather than relying on its display wording.
    expected = {row["recovery_issue_id"] for row in rows}
    normalized = normalize_blockers(blockers, check_rows=rows)
    if not normalized or {item["id"] for item in normalized} != expected:
        return []
    by_id = {row["recovery_issue_id"]: row for row in rows}
    if any(not review_gap_issue(task, item, by_id[item["id"]]) for item in normalized):
        return []
    # Validate occurrences before coalescing their shared ID: a second issue
    # can carry an external prerequisite that merging would otherwise erase.
    for original in ([blockers] if isinstance(blockers, str) else blockers):
        for item in normalize_blockers([original], check_rows=rows):
            if item["id"] in by_id and not review_gap_issue(task, item, by_id[item["id"]]):
                return []
    checks = {}
    for row in rows:
        if (not director_check_recovery.missing_check_evidence(row)
                or not bound_required_review_check(task, row)):
            return []
        binding = row["binding"]
        checks[binding["check_id"], binding["scope"]] = {
            key: binding[key] for key in ("check_id", "scope", "pass_criteria")}
    return list(checks.values())


def review_check_prompt(checks):
    if not checks:
        return ""
    mixed = ("对 review_only=false 的复合检查，check_reviews 的状态只评价独立审查部分，记录其余待执行项。"
             if any(check.get("review_only") is False for check in checks) else "")
    return ("\n以下已批准检查由本轮独立 Review 执行。逐项保留精确 check_id 和 scope，"
            "在 check_reviews 中记录覆盖标准的实际观察。evidence_refs 每项使用工作树内的相对文件路径:行号。"
            "证据不足填 skipped，有具体缺陷写入 findings；运行验收按原安排执行。\n"
            + mixed + json.dumps(checks, ensure_ascii=False))


def schema_for_review(schema, *, checks_pending=False):
    result = copy.deepcopy(schema)
    if checks_pending:
        result["required"].append("check_reviews")
    else:
        result["properties"].pop("check_reviews", None)
    return result


def _source_reference(ref, root, line_counts):
    match = re.fullmatch(r"([^\r\n]+):([1-9][0-9]{0,8})", ref) if isinstance(ref, str) else None
    if not match:
        return False
    relative = Path(match[1])
    if relative.is_absolute() or ".." in relative.parts or ".git" in relative.parts:
        return False
    path = root / relative
    try:
        if path not in line_counts:
            if path.resolve() != path or not path.is_file() or path.stat().st_size > 4_000_000:
                return False
            with path.open("rb") as source:
                data = source.read(4_000_001)
            if len(data) > 4_000_000 or b"\x00" in data:
                return False
            line_counts[path] = len(data.splitlines())
        return int(match[2]) <= line_counts[path]
    except (OSError, ValueError, RuntimeError):
        return False


def review_check_results(report, checks, worktree):
    """Validate exact coverage before converting independent observations to ledger rows."""
    rows = report.get("check_reviews")
    if not isinstance(rows, list):
        return []
    expected = {(item["check_id"], item["scope"]) for item in checks}
    root = Path(worktree).resolve()
    line_counts = {}
    adopted = {}
    for row in rows:
        if not isinstance(row, dict) or any(not isinstance(row.get(field), str) or not row[field].strip()
                                           for field in ("check_id", "scope", "result")):
            return []
        pair = row["check_id"], row["scope"]
        refs = row.get("evidence_refs")
        if (pair not in expected or pair in adopted or row.get("status") != "passed"
                or not isinstance(refs, list) or not refs
                or any(not _source_reference(ref, root, line_counts) for ref in refs)):
            return []
        adopted[pair] = {"check_id": pair[0], "scope": pair[1], "check": pair[0],
                         "status": "passed", "result": row["result"], "command": "", "evidence": "\n".join(refs)}
    return list(adopted.values()) if adopted.keys() == expected else []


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
