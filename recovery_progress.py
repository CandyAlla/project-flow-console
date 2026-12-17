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


def stop_reason(state: dict) -> str:
    reason = {
        "reopened": "之前关闭的问题再次出现，重复关闭同一问题不计入新进展。",
        "returned": "此前已有的待修问题仍全部存在，只解决了后来出现的问题。",
    }.get(state.get("noProgressCause"), "")
    return (reason + "连续两轮没有有效进展，已停止自动执行。"
            "请核对保留的问题和复测证据，处理后使用“核对后重新尝试”。")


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
    review_keys = [_key([item["file"].strip(), item["title"].strip()]) for item in findings
                   if isinstance(item, dict) and all(isinstance(item.get(k), str) and item[k].strip()
                                                    for k in ("file", "title"))]
    return {
        "input_digest": hashlib.sha256(_key(input_basis).encode()).hexdigest(),
        "blocking": sorted(blocking), "closed": sorted(closed),
        "contract_valid": not (projection.get("traceability") or {}).get("contract_errors"),
        "review": sorted(set(review_keys)), "review_verdict": review.get("verdict"),
        "review_valid": (len(review_keys) == len(findings) and not execution.get("reviewBindingErrors")
                         and (review.get("verdict") != "needs_fix" or bool(review_keys))
                         and (review.get("verdict") != "pass" or not review_keys)),
    }


def progress(before: dict, after: dict, *, review: bool = False) -> list[str]:
    if (not before.get("input_digest") or before.get("input_digest") != after.get("input_digest")
            or not before.get("contract_valid") or not after.get("contract_valid")):
        return []
    previous, current = set(before.get("blocking") or []), set(after.get("blocking") or [])
    if current - previous:
        return []
    closed = (previous - current) & set(after.get("closed") or [])
    if (review and before.get("review_valid") and before.get("review_verdict") == "needs_fix"
            and after.get("review_valid")):
        old, new = set(before.get("review") or []), set(after.get("review") or [])
        if (after.get("review_verdict") == ("needs_fix" if new else "pass")
                and not new - old and not current):
            closed.update("review:" + value for value in old - new)
    return sorted(closed)


def _open_items(view: dict) -> set[str]:
    items = set(view.get("blocking") or [])
    if view.get("review_valid") and view.get("review_verdict") == "needs_fix":
        items.update("review:" + key for key in view.get("review") or [])
    return items


def _same_scope(view: dict, digest: str) -> bool:
    if not (isinstance(view, dict) and digest and view.get("input_digest") == digest
            and view.get("contract_valid") is True):
        return False
    for key in ("blocking", "closed", "review"):
        values = view.get(key, [])
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            return False
    return True


def _account(state: dict, receipt: dict, *, readonly: bool) -> bool:
    """Measure net progress on the same approved inputs across both worker paths.

    Keep observed closures for audit even when they cannot earn another attempt.
    Derive history from saved receipts so a batch, restart, or retry cannot erase it.
    """
    before, after = receipt["before"], receipt["after"]
    digest = before.get("input_digest", "")
    comparable = _same_scope(before, digest) and _same_scope(after, digest)
    current, previous = (_open_items(after), _open_items(before)) if comparable else (set(), set())
    seen, closed_once = set(), set()
    returned = False
    for key in ("progressHistory", "readOnlyProgressHistory"):
        for row in state.get(key) or []:
            if not isinstance(row, dict) or not comparable:
                continue
            start, end = row.get("before"), row.get("after")
            if not _same_scope(start, digest) or not _same_scope(end, digest):
                continue
            for view in (start, end):
                prior = _open_items(view)
                seen.update(prior)
                # B -> B,C -> B is still a loop even if C gets a new name each time.
                if prior and prior <= current:
                    returned = True
            if isinstance(row.get("closed"), list):
                closed_once.update(item for item in progress(start, end, review=True) if item in row["closed"])
    closed = set(receipt["closed"])
    repeated = closed & closed_once
    credited = set() if returned or not comparable else closed - closed_once
    receipt.update(introduced=sorted(current - previous - seen),
                   reopened=sorted((current | previous) & closed_once),
                   repeatedClosures=sorted(repeated), returnedToPrevious=returned,
                   credited=sorted(credited))
    if credited:
        state.update(noProgressRepairs=0, noProgressReadOnly=0)
        state.pop("noProgressCause", None)
    else:
        counter = "noProgressReadOnly" if readonly else "noProgressRepairs"
        state[counter] = int(state.get(counter) or 0) + 1
        if repeated or receipt["reopened"]:
            state["noProgressCause"] = "reopened"
        elif closed and returned:
            state["noProgressCause"] = "returned"
    return bool(credited)


def record_readonly(state: dict, before: dict, after: dict, *, at: str) -> bool:
    receipt = {"at": at, "before": before, "after": after, "closed": progress(before, after, review=True)}
    earned = _account(state, receipt, readonly=True)
    state.setdefault("readOnlyProgressHistory", []).append(receipt)
    return earned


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
    earned = bool(closed)
    if state.get("policy") == "until_review_v1":
        earned = _account(state, receipt, readonly=False)
        state["implementationInterruptions"] = 0
        state["completedRepairCycles"] = int(state.get("completedRepairCycles") or 0) + 1
    history.append(receipt)
    if earned:
        state["progressCredits"] = min(MAX_REPAIRS - 1, repair_limit(state))
        return True
    return False
