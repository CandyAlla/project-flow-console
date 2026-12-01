"""Shared presentation classification for the task queue and project hub.

The persisted workflow state remains owned by ``server.task_state``.  This
module only derives the queue bucket shown to a user, so the hub and the
single-project task console cannot disagree about whether a task is waiting
for acceptance or still needs implementation work.
"""

from __future__ import annotations

from typing import Any


ACTIVE_STATES = {"running", "queued"}
ERROR_STATUSES = {"blocked", "error", "interrupted", "partial", "needs_attention"}


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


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


def has_execution_blockers(task: dict[str, Any]) -> bool:
    """Return whether implementation/review evidence still blocks acceptance."""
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


__all__ = ["has_execution_blockers", "queue_state"]
