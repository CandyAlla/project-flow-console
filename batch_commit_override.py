"""One-shot, task-scoped handoff from a finished execution to Commit.

This is intentionally a narrow escape hatch for the two deliveries that were
already run.  It preserves the failed Review and implementation ledger; it
only records that the user chose to continue to the normal Commit page.
"""
from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import uuid
from pathlib import Path
from typing import Any

import task_rules
import verification_results


ALLOWED_TASK_IDS = frozenset({
    "24e06fef-590c-4e20-88ec-144cbe18edc7",
    "a4ebcbbc-7cd7-4a02-bba9-87b3523d7c16",
})
FIELD = "userCommitOverride"
VERSION = 1
COMMIT_STAGE_INDEX = 6
USER_DECISION = "对于已经执行完毕的，审核不通过的话，就直接到 commit；仅限当前这批任务。"


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), default=str).encode()).hexdigest()


def _fail(c: Any, message: str):
    error = getattr(c, "WorkflowError", ValueError)
    raise error(message)


def _task_id(task: dict[str, Any]) -> str:
    return str(task.get("id") or "")


def _worktree(task: dict[str, Any]) -> Path:
    value = (task.get("worktree") or {}).get("path")
    if not isinstance(value, str) or not value.strip():
        raise ValueError("任务缺少工作树路径。")
    return Path(value).resolve()


def _git(c: Any, task: dict[str, Any]) -> dict[str, Any]:
    return c.git_status(_worktree(task))


def _artifact_paths(task: dict[str, Any]) -> list[str]:
    execution = task.get("execution") or {}
    paths = execution.get("taskChangedFiles")
    if not isinstance(paths, list):
        return []
    result = sorted({str(path) for path in paths if isinstance(path, str) and path.strip()})
    fingerprints = execution.get("taskChangedFileFingerprints")
    if not isinstance(fingerprints, dict) or any(not fingerprints.get(path) for path in result):
        return []
    return result


def _input_summary(task: dict[str, Any]) -> dict[str, Any]:
    execution = task.get("execution") or {}
    result = execution.get("result") or {}
    return {
        "result": copy.deepcopy(result),
        "review": copy.deepcopy(execution.get("review")),
        "previousReview": copy.deepcopy(execution.get("previousReview")),
        "completionBlockers": copy.deepcopy(execution.get("completionBlockers") or []),
        "executionStatus": execution.get("status"),
        "executionPhase": execution.get("phase"),
        "reviewStatus": execution.get("reviewStatus"),
        "executionInputs": {key: copy.deepcopy(execution.get(key)) for key in (
            "mode", "flowMode", "feedback", "attachments", "error", "reviewBindingErrors",
            "reviewInputDigest", "reviewObligations", "recovery", "blockerRecheck", "lastCodexRun",
            "implementationAttempt", "commitBusinessRecheck", "commitBusinessRepair",
            "taskChangedFiles", "taskChangedFileFingerprints", "taskMixedChangedFiles")},
        "userInputHistory": copy.deepcopy(task.get("userInputHistory") or []),
        "requirements": {key: copy.deepcopy(task.get(key)) for key in (
            "title", "source", "sourceRead", "supplementalMaterials", "discussion", "plan",
            "ruleContract", "worktree", "acceptanceMode", "acceptancePlatforms", "verification",
            "directorDecisionHistory", "directorDecisionPending", "checkTimingAmendments")},
    }


def _rules(task: dict[str, Any]) -> dict[str, Any]:
    digest = task_rules.current_digest(task)
    contract = (task.get("ruleContract") or {}).get("digest")
    return {"contractDigest": contract or "", "currentDigest": digest or ""}


def _basis(c: Any, task: dict[str, Any], status: dict[str, Any]) -> dict[str, Any]:
    summary = _input_summary(task)
    rules = _rules(task)
    return {
        "taskId": _task_id(task),
        "worktree": str(_worktree(task)),
        "head": str(status.get("head") or ""),
        "sourceFingerprint": verification_results.source_fingerprint(_worktree(task)),
        "artifacts": _artifact_paths(task),
        "rules": rules,
        "input": summary,
        "inputDigest": _hash(summary),
        "resultDigest": _hash(summary["result"]),
        "reviewDigest": _hash(summary["review"]),
        "previousReviewDigest": _hash(summary["previousReview"]),
        "completionBlockersDigest": _hash(summary["completionBlockers"]),
    }


def _preconditions(c: Any, task: dict[str, Any], *, creation: bool) -> dict[str, Any]:
    task_id = _task_id(task)
    if task_id not in ALLOWED_TASK_IDS:
        _fail(c, "本次一次性 Commit 放行不适用于该任务。")
    if task.get("archivedAt") or (task.get("manualCompletion") or {}).get("at"):
        _fail(c, "任务已归档或关闭，不能执行一次性 Commit 放行。")
    execution = task.get("execution") or {}
    if (task.get("activeJob") or task.get("jobState") in {"queued", "running"}
            or execution.get("status") in {"queued", "running"}):
        _fail(c, "任务仍在运行，不能执行一次性 Commit 放行。")
    if (task.get("git") or {}).get("committed"):
        _fail(c, "任务已提交，不能重用一次性 Commit 放行。")
    if "directorDecisionPending" in task:
        _fail(c, "业务决定已更新，不能沿用本次 Commit 放行。")
    if creation:
        if FIELD in task:
            _fail(c, "该任务已登记过一次性 Commit 放行，不能重复生成。")
        if task.get("stage") != "execute":
            _fail(c, "一次性放行只接受执行阶段的任务。")
        if (task.get("acceptanceMode") != "device_after_commit"
                or (task.get("plan") or {}).get("approved") is not True):
            _fail(c, "任务未采用提交后真机验收，或 Plan 尚未批准。")
        result = (task.get("execution") or {}).get("result") or {}
        if result.get("outcome") not in {"completed", "ready_for_verification"}:
            _fail(c, "执行结果尚未完成，不能一次性转入 Commit。")
        if not _artifact_paths(task):
            _fail(c, "未找到带有指纹的任务实际产物，不能一次性转入 Commit。")
        actual = c.execution_delivery_paths(task, c.worktree_change_snapshot(_worktree(task)), [])
        if not actual:
            _fail(c, "当前工作树没有与任务指纹一致的实际产物。")
    status = _git(c, task)
    if not status.get("head"):
        _fail(c, "无法确认当前 Git HEAD。")
    if c.unfinished_git_operation(_worktree(task)):
        _fail(c, "Git 操作尚未结束，不能一次性转入 Commit。")
    return status


def create(c: Any, task: dict[str, Any]) -> dict[str, Any]:
    """Build a receipt without changing ``task`` or its failure ledger."""
    status = _preconditions(c, task, creation=True)
    basis = _basis(c, task, status)
    if _git(c, task).get("head") != basis["head"]:
        _fail(c, "生成一次性 Commit 放行期间 Git HEAD 已变化。")
    return {
        "version": VERSION,
        "id": str(uuid.uuid4()),
        "status": "active",
        "authorizedBy": "user",
        "decision": USER_DECISION,
        "createdAt": c.now_iso(),
        "basis": basis,
    }


def _same_basis(c: Any, task: dict[str, Any], receipt: dict[str, Any], status: dict[str, Any]) -> tuple[bool, str]:
    basis = receipt.get("basis") if isinstance(receipt, dict) else None
    if not isinstance(basis, dict):
        return False, "缺少一次性放行依据。"
    if basis.get("taskId") != _task_id(task):
        return False, "放行依据不属于当前任务。"
    if basis.get("worktree") != str(_worktree(task)):
        return False, "工作树已变化。"
    if basis.get("head") != status.get("head"):
        return False, "Git HEAD 已变化。"
    try:
        if basis.get("sourceFingerprint") != verification_results.source_fingerprint(_worktree(task)):
            return False, "源码内容已变化。"
    except (OSError, ValueError):
        return False, "无法核对当前源码内容。"
    if basis.get("rules") != _rules(task):
        return False, "批准规则已变化。"
    current = _input_summary(task)
    if basis.get("inputDigest") != _hash(current):
        return False, "任务输入或 Review 记录已变化。"
    if _git(c, task).get("head") != status.get("head"):
        return False, "核对期间 Git HEAD 已变化。"
    return True, ""


def valid(c: Any, task: dict[str, Any]) -> bool:
    """Return whether the receipt can still route this task to Commit."""
    return view(c, task)["valid"]


def view(c: Any, task: dict[str, Any]) -> dict[str, Any]:
    """Read-only projection; a stale receipt is visible but grants no writes."""
    receipt = task.get(FIELD)
    if not receipt:
        return {"active": False, "valid": False, "reason": "未创建一次性放行。"}
    result = {"active": True, "valid": False, "reason": "一次性放行记录无效。"}
    if (not isinstance(receipt, dict) or receipt.get("version") != VERSION
            or not receipt.get("id") or receipt.get("status") != "active"
            or receipt.get("authorizedBy") != "user" or receipt.get("decision") != USER_DECISION):
        return result
    result.update({"createdAt": receipt.get("createdAt"), "id": receipt["id"]})
    try:
        if task.get("stage") != "commit":
            result["reason"] = "任务已离开本次 Commit 阶段。"
            return result
        status = _preconditions(c, task, creation=False)
        ok, reason = _same_basis(c, task, receipt, status)
        result.update(valid=ok, reason=reason or "本次任务已获一次性转入 Commit 放行；原失败记录保留。")
    except (getattr(c, "WorkflowError", ValueError), ValueError, OSError, subprocess.SubprocessError) as exc:
        result["reason"] = str(exc) or "无法核对一次性 Commit 放行依据。"
    return result


def apply(c: Any, task: dict[str, Any]) -> dict[str, Any]:
    """Stamp the one-shot route on a live task object and stop continuation."""
    receipt = create(c, task)
    task[FIELD] = receipt
    task["stage"] = "commit"
    task["maxStageIndex"] = max(int(task.get("maxStageIndex") or 0), COMMIT_STAGE_INDEX)
    execution = task.setdefault("execution", {})
    automatic = execution.get("automaticRecovery")
    if isinstance(automatic, dict):
        automatic.update({"enabled": False, "status": "paused", "nextRetryAt": None,
                          "stopReason": "user_commit_override", "reason": "用户对当前任务执行一次性转入 Commit。"})
    c.add_event(task, "用户对指定已完成任务启用一次性 Commit 放行；原 Review 失败与验收门禁保留。", "warning")
    return receipt


def route(c: Any, task: dict[str, Any]) -> dict[str, Any]:
    """Controller entry point; caller owns the Git and task-state locks."""
    return apply(c, task)

