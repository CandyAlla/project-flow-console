"""Bounded continuation based on closed gates, never on elapsed time or edits.

Inputs are freshly recomputed controller projections. This module cannot pass a
check, approve acceptance, or change task state. Text rewrites and code churn do
not earn another attempt; a real reduction in unresolved checks does.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any


MAX_REPAIRS = 3
MAX_CHECKS = MAX_REPAIRS + 1
MAX_NO_PROGRESS_REPAIRS = 2


def stalled(state: dict) -> bool:
    """A completed repair/retest, never a poll or transport retry, spends a try."""
    return (state.get("policy") == "until_review_v1"
            and int(state.get("noProgressRepairs") or 0) + int(state.get("noProgressReadOnly") or 0)
            >= MAX_NO_PROGRESS_REPAIRS)


def _key(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def snapshot(task: dict, input_basis: dict) -> dict:
    execution = task.get("execution") or {}
    projection = execution.get("checkResults") or {}
    rows = projection.get("items") or []
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        if not isinstance(row, dict) or not row.get("check_id") or not row.get("scope"):
            continue
        grouped.setdefault(_key([row["check_id"], row["scope"]]), []).append(row)
    blocking, closed = [], []
    for identity, records in grouped.items():
        if any(row.get("route") == "blocking" for row in records):
            blocking.append(identity)
        elif all(row.get("route") in {"passed", "notice", "verification"}
                 and row.get("evidence") and (row.get("freshness") or {}).get("status") == "current"
                 for row in records):
            closed.append(identity)
    review = execution.get("review") or {}
    findings = review.get("findings") or []
    review_keys = [_key([item.get("file"), item.get("title")]) for item in findings
                   if isinstance(item, dict) and item.get("file") and item.get("title")]
    return {
        "input_digest": hashlib.sha256(_key(input_basis).encode()).hexdigest(),
        "blocking": sorted(blocking), "closed": sorted(closed),
        "contract_valid": not (projection.get("traceability") or {}).get("contract_errors"),
        "review": sorted(set(review_keys)), "review_verdict": review.get("verdict"),
        "review_valid": len(review_keys) == len(findings) and not execution.get("reviewBindingErrors"),
    }


def progress(before: dict, after: dict, *, review: bool = False) -> list[str]:
    if (not before.get("input_digest") or before.get("input_digest") != after.get("input_digest")
            or not before.get("contract_valid") or not after.get("contract_valid")):
        return []
    previous, current = set(before.get("blocking") or []), set(after.get("blocking") or [])
    if current - previous:
        return []
    closed = (previous - current) & set(after.get("closed") or [])
    if review and before.get("review_valid") and after.get("review_valid"):
        old, new = set(before.get("review") or []), set(after.get("review") or [])
        if (after.get("review_verdict") in {"pass", "needs_fix"} and not new - old
                and not current):
            closed.update("review:" + value for value in old - new)
    return sorted(closed)


def repair_limit(state: dict) -> int:
    if state.get("policy") == "until_review_v1":
        # Per-worker batching lives in execution_continuation; cumulative
        # attempts are history, not a new user-confirmation boundary.
        return int(state.get("repairs") or 0) + (0 if stalled(state) else 1)
    credits = state.get("progressCredits", 0)
    credits = credits if type(credits) is int and credits >= 0 else 0
    return min(MAX_REPAIRS, 1 + credits)


def check_limit(state: dict) -> int:
    if state.get("policy") == "until_review_v1":
        return int(state.get("checks") or 0) + (0 if stalled(state) else 1)
    return min(MAX_CHECKS, repair_limit(state) + 1)


def record(state: dict, before: dict, after: dict, *, at: str, review: bool = False) -> bool:
    closed = progress(before, after, review=review)
    history = state.setdefault("progressHistory", [])
    receipt = {"at": at, "repair": state.get("repairs", 0), "closed": closed,
               "before": before, "after": after}
    # Replaying the same repair receipt cannot earn additional budget.
    if any(item.get("repair") == receipt["repair"] for item in history if isinstance(item, dict)):
        return False
    history.append(receipt)
    if state.get("policy") == "until_review_v1":
        state["noProgressRepairs"] = 0 if closed else int(state.get("noProgressRepairs") or 0) + 1
        if closed:
            state["noProgressReadOnly"] = 0
        state["implementationInterruptions"] = 0
        state["completedRepairCycles"] = int(state.get("completedRepairCycles") or 0) + 1
    if closed:
        state["progressCredits"] = min(MAX_REPAIRS - 1, repair_limit(state))
        return True
    return False
