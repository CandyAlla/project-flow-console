"""Shared presentation classification for the task queue and project hub.

The persisted workflow state remains owned by ``server.task_state``.  This
module only derives the queue bucket shown to a user, so the hub and the
single-project task console cannot disagree about whether a task is waiting
for acceptance or still needs implementation work.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import device_acceptance

ACTIVE_STATES = {"running", "queued"}
ERROR_STATUSES = {"blocked", "error", "interrupted", "partial", "needs_attention"}


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def reviewed_external_state_digest(task: dict[str, Any]) -> str:
    """Bind the persisted execution, checks and acceptance scope at external registration.

    Git identity is checked separately. GET may rebuild checkResults from result.verification,
    decorate business rechecks, and strip cached views from a snapshot. None of these reads
    should invalidate the registration.
    """
    execution = _mapping(task.get("execution"))
    plan = _mapping(task.get("plan"))
    business = _mapping(execution.get("commitBusinessRecheck"))
    material = {key: task.get(key) for key in (
        "id", "ruleContract", "checkTimingAmendments", "userInputHistory", "acceptancePlatforms",
    )}
    material["plan"] = {key: plan.get(key) for key in ("approved", "result", "markdown", "ruleContractDigest")}
    material["execution"] = {key: execution.get(key) for key in (
        "status", "phase", "mode", "flowMode", "result", "review", "previousReview", "reviewStatus",
        "completionBlockers", "blockers", "recovery", "blockerRecheck", "commitCheckRecheck",
        "evidenceReviewRuns", "reviewBindingErrors", "reviewInputDigest", "taskChangedFileFingerprints",
    )}
    material["businessRecheck"] = {key: value for key, value in business.items()
                                   if key not in {"current", "deviceAcceptanceTransition"}}
    material["bugfixStatus"] = _mapping(task.get("bugfix")).get("status")
    verification = _mapping(task.get("verification"))
    if verification.get("approved") is True:
        # Actual device approval seals a second digest. The corresponding run evidence
        # is checked with the same run_passes predicate used by the device controller.
        material["deviceApproval"] = {key: verification.get(key) for key in ("source", "approvedAt", "runIds", "checks")}
    payload = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def _is_acceptance_handoff(task: dict[str, Any]) -> bool:
    """Whether persisted check rows are historical evidence for this stage.

    Manual commit registration deliberately preserves the old implementation
    report.  Once the task is at the commit/verify handoff, those rows must not
    keep the task in ``attention``; current execution status, completion
    blockers and Review evidence remain authoritative.
    """
    git = _mapping(task.get("git"))
    if not git.get("committed") or git.get("commitSource") != "manual":
        return False
    stage = str(task.get("stage") or "")
    if stage in {"commit", "verify"}:
        return True
    if stage == "bugfix" and _mapping(task.get("bugfix")).get("status") in {"commit", "verify"}:
        return True
    return False


def _reviewed_external_handoff(task: dict[str, Any]) -> bool:
    git = _mapping(task.get("git"))
    receipt = _mapping(task.get("reviewedExternalRegistration"))
    stage = task.get("stage")
    verification = _mapping(task.get("verification"))
    device = _mapping(task.get("deviceAcceptance"))
    if (not device_acceptance.enabled(task) or git.get("committed") is not True or not receipt.get("head")
            or receipt["head"] != git.get("commitId") or receipt["head"] != git.get("head")
            or _mapping(task.get("bugfix")).get("status", "idle") not in {"idle", "complete"} or device.get("error")):
        return False
    try:
        latest = device_acceptance.latest_runs(task)
        platforms = device_acceptance.required_platforms(task)
    except (TypeError, ValueError):
        return False
    if stage == "verify" and not verification.get("approved"):
        failed = {"failed", "error", "blocked", "interrupted", "cancelled", "needs_review"}
        return (receipt.get("stateDigest") == reviewed_external_state_digest(task)
                and not any(run.get("status") in failed or run.get("cleanupError")
                            or any(case.get("status") in failed for case in run.get("cases", []))
                            for platform, run in latest.items() if platform in platforms))
    if (stage not in {"bugfix", "knowledge"} or verification.get("approved") is not True
            or verification.get("source") != "device_acceptance" or device.get("status") != "passed"
            or receipt.get("acceptedStateDigest") != reviewed_external_state_digest(task)):
        return False
    run_ids = [latest.get(platform, {}).get("id") for platform in platforms]
    required = receipt.get("acceptedRequiredCaseIndexes")
    return bool(isinstance(required, list) and required and all(type(i) is int and i >= 0 for i in required)
                and all(run_ids) and verification.get("runIds") == run_ids
                and device_acceptance.platform_runs_pass(task, latest, required))


def has_execution_blockers(task: dict[str, Any]) -> bool:
    """Return whether implementation/review evidence still blocks acceptance."""
    if device_acceptance.pending(task) and _mapping(task.get("deviceAcceptance")).get("status") == "waiting_implementation":
        return True
    if _mapping(task.get("git")).get("commitSource") == "reviewed_external":
        return not _reviewed_external_handoff(task)
    execution = _mapping(task.get("execution"))
    if any(execution.get(key) for key in ("completionBlockers", "blockers")):
        return True
    review = _mapping(execution.get("review"))
    if review.get("verdict") == "needs_fix":
        return True
    if not _is_acceptance_handoff(task):
        checks = _mapping(execution.get("checkResults"))
        counts = _mapping(checks.get("counts"))
        if counts.get("blocking") or any(
                isinstance(item, dict) and item.get("route") == "blocking"
                for item in checks.get("items") or []):
            return True
    return any(execution.get(key) in ERROR_STATUSES for key in ("status", "phase"))


def queue_state(task: dict[str, Any], state: str | None = None) -> str:
    """Classify a task as ``running``, ``attention``, ``pendingTesting`` or ``done``.

    ``state`` is the controller's authoritative runtime state.  Passing it is
    important because active threads, processes and Git operations are not
    represented in task.json.  A task with unresolved implementation evidence
    is kept in ``attention`` before the committed/verification shortcut is
    considered, preserving visibility of failed acceptance repairs.
    """
    if task.get("archivedAt"):
        return "archived"
    if state in ACTIVE_STATES:
        return state
    if (task.get("activeJob") or task.get("jobState") in ACTIVE_STATES
            or _mapping(task.get("deviceAcceptance")).get("status") in ACTIVE_STATES):
        return "queued" if task.get("jobState") == "queued" else "running"
    completed_at = _mapping(task.get("manualCompletion")).get("at")
    if isinstance(completed_at, str) and completed_at.strip():
        return "done"
    if "directorDecisionPending" in task:
        return "attention"

    bugfix = _mapping(task.get("bugfix"))
    stage = str(task.get("stage") or "")
    verification = _mapping(task.get("verification"))
    approved = verification.get("approved") is True
    committed = bool(_mapping(task.get("git")).get("committed"))

    # A failed/interrupted implementation or Review takes precedence over a
    # previous commit marker.  This covers post-commit acceptance repairs.
    bugfix_verify = stage == "bugfix" and bugfix.get("status") == "verify"
    manual_verify = stage == "verify" or bugfix_verify
    if state == "error" or has_execution_blockers(task):
        return "attention"
    if approved:
        return "done" if state == "done" or state is None and committed else "attention"

    # Verify is the human/device test handoff.  Manual mode reaches verify
    # before Commit; device mode reaches it after Commit.  Both are pending
    # testing while unapproved and idle.
    if manual_verify and task.get("acceptanceMode") != "device_after_commit":
        return "pendingTesting"
    if committed:
        return "pendingTesting"
    return "attention"


__all__ = ["has_execution_blockers", "queue_state", "reviewed_external_state_digest"]
