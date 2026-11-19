"""One status-only pass after server-observed verification progress.

This module never guesses an alias, changes a ledger row, or grants closure.
The controller owns authorization, budget, fresh observations and concurrency.
"""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

import recovery_issue_identity


def _pair(row: dict) -> tuple[str, str]:
    return row.get("check_id", ""), row.get("scope", "")


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def closed_checks(previous: list[dict], current: list[dict], updates: list[dict]) -> list[list[str]]:
    """Record actual blocked-to-current transitions for this adopted update."""
    old = {_pair(row) for row in previous if row.get("route") == "blocking"}
    adopted = {_pair(row) for row in updates if row.get("status") == "passed"}
    closed = []
    for pair in sorted(old & adopted):
        rows = [row for row in current if _pair(row) == pair]
        if (rows and all(row.get("route") == "passed" and row.get("status") == "passed"
                         and (row.get("freshness") or {}).get("status") == "current"
                         and row.get("evidence") for row in rows)):
            closed.append(list(pair))
    return closed


def _row_view(row: dict) -> dict:
    return {key: copy.deepcopy(row.get(key)) for key in (
        "check_id", "scope", "record_id", "recovery_issue_id", "route", "status", "reason_category",
        "reason", "next_action", "binding", "freshness", "evidence")}


def proposal(task: dict) -> dict | None:
    execution = task.get("execution") or {}
    automatic = execution.get("automaticRecovery") or {}
    generation = automatic.get("generation")
    prior = execution.get("adoptedIssueReconciliation") or {}
    report = execution.get("blockerRecheck") or {}
    adoption = report.get("adoptedVerification") or {}
    if (not generation or prior.get("generation") == generation or report.get("status") != "complete"
            or report.get("consumedAt") or not adoption.get("runId") or not adoption.get("closedChecks")
            or prior.get("sourceRunId") == adoption.get("runId")):
        return None
    rows = recovery_issue_identity.annotate_rows((execution.get("checkResults") or {}).get("items") or [])
    closed = {tuple(pair) for pair in adoption["closedChecks"]}
    recorded = (execution.get("result") or {}).get("verification") or []
    adopted_rows = []
    for row in rows:
        if (_pair(row) in closed and row.get("route") == "passed" and row.get("status") == "passed"
                and (row.get("freshness") or {}).get("status") == "current" and row.get("evidence")
                and (row.get("binding") or {}).get("phase") == "implementation"
                and not any(_pair(other) == _pair(row) and other.get("route") == "blocking" for other in rows)
                and any(_pair(item) == _pair(row) and item.get("status") == "passed"
                        and (item.get("verification_context") or {}).get("run_id") == adoption["runId"]
                        for item in recorded)):
            adopted_rows.append(_row_view(row))
    if not adopted_rows:
        return None
    known = {row["recovery_issue_id"] for row in rows}
    checks = (report.get("result") or {}).get("checks") or []
    unknown = []
    for check in checks:
        if check.get("status") != "actionable":
            continue
        normalized = recovery_issue_identity.reconcile([check], rows)
        if normalized and normalized[0]["id"] not in known:
            unknown.append(copy.deepcopy(check))
    if not unknown:
        return None
    histories = [*(execution.get("blockerRecheckHistory") or []), report]
    originals = []
    for issue in unknown:
        original = next((blocker for history in histories for blocker in history.get("blockers", [])
                         if blocker.get("id") == issue["id"]), issue)
        originals.append({"id": issue["id"], "original": copy.deepcopy(original), "latest": issue})
    payload = {"adopted_current_rows": adopted_rows,
               "remaining_blocking_rows": [_row_view(row) for row in rows if row.get("route") == "blocking"],
               "unmapped_original_issues": originals}
    return {"generation": generation, "sourceRunId": adoption["runId"],
            "sourceRequestFingerprint": report.get("requestFingerprint"),
            "adoptionFingerprint": _digest([adoption, payload]), "payload": payload}


def supplement(task: dict) -> dict | None:
    execution = task.get("execution") or {}
    state = execution.get("adoptedIssueReconciliation") or {}
    report = execution.get("blockerRecheck") or {}
    initial = (state.get("sourceRunId")
               and state["sourceRunId"] == (report.get("adoptedVerification") or {}).get("runId")
               and state.get("sourceRequestFingerprint") == report.get("requestFingerprint"))
    retry = (report.get("status") == "error" and state.get("adoptionFingerprint")
             and report.get("postAdoptionReconciliation") == state["adoptionFingerprint"])
    if state.get("generation") == (execution.get("automaticRecovery") or {}).get("generation") and (initial or retry):
        current = copy.deepcopy(state)
        rows = (execution.get("checkResults") or {}).get("items") or []
        pairs = {_pair(row) for row in state["payload"]["adopted_current_rows"]}
        current["payload"]["adopted_current_rows"] = [
            _row_view(row) for row in rows if _pair(row) in pairs and row.get("route") == "passed"
            and (row.get("freshness") or {}).get("status") == "current"
            and not any(_pair(other) == _pair(row) and other.get("route") == "blocking" for other in rows)]
        current["payload"]["remaining_blocking_rows"] = [_row_view(row) for row in rows if row.get("route") == "blocking"]
        return current
    return None


def prompt(state: dict | None) -> str:
    if not state:
        return ""
    return (
        "\n\n本轮是服务端实际采纳新检查后的单次只读状态收口，不是新一轮实施或重跑检查。"
        "以下adopted_current_rows已经凭当前工具回执登记为有效结果，不要再要求实施登记，"
        "不要重跑这些检查，不修改文件。本轮verification必须为null。"
        "逐个保留输入旧ID，结合original原文、latest主张和当前账本核实它现在是否仍成立。"
        "若旧项只要求已有检查登记/刷新，且当前证据逐项满足该原始主张，可将同一旧ID标resolved，"
        "evidence明确引用当前check_id、完整scope、record_id与实际证据；不要生成别名或新ID替代。"
        "不能仅凭相似名称或scope前缀推断同一义务，无法证明关联则保留旧项及具体下一步。"
        "独立真实缺陷仍actionable；必要外部缺口仍open；尚未运行的人工验收仍pending_verification。"
        "remaining_blocking_rows仍是当前阻塞，尤其真实failed不得因其它通过项或本轮分类消失。"
        "同ID不同scope分别保留。没有实际代码缺陷时不要要求重复修改实现；"
        "检查尚缺证据应明确写出该检查的下一步。Review和人工验收仍由原门禁决定。\n"
        + json.dumps(state["payload"], ensure_ascii=False, indent=2)
    )


def validate_report(report: dict, state: dict | None) -> None:
    if state and report.get("verification") is not None:
        raise ValueError("证据入账后的状态收口只允许分类旧问题，verification必须为null；原检查账本保留。")
