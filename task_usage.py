"""Observed task token usage and a gate before the next model invocation.

The controller owns locking and persistence. Cached input is part of input,
and reasoning output is part of output. Neither is added a second time.
Missing provider receipts are unknown, never estimates or zero-cost claims.
"""
from __future__ import annotations

from typing import Any

FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens")
CAMEL_FIELDS = dict(zip(FIELDS, ("inputTokens", "cachedInputTokens", "outputTokens")))
MAX_BUDGET = 9_007_199_254_740_991  # Shared with JavaScript's safe integer range.


class BudgetExceeded(ValueError):
    pass


def _state(task: dict) -> dict:
    state = task.setdefault("tokenUsage", {})
    state.setdefault("schemaVersion", 1)
    state.setdefault("threadCursors", {})
    return state


def _run(task: dict, run_id: str) -> dict | None:
    return next((row for row in (task.get("knowledgeUsage") or {}).get("runs", [])
                 if isinstance(row, dict) and row.get("id") == run_id), None)


def _tokens(value: Any, *, camel: bool = False) -> dict:
    if not isinstance(value, dict):
        return {}
    values = {key: item for key in FIELDS
              if type(item := value.get(CAMEL_FIELDS[key] if camel else key)) is int and item >= 0}
    if values.get("cached_input_tokens", 0) > values.get("input_tokens", 0):
        values.pop("cached_input_tokens", None)
    return values


def bind_run(task: dict, run_id: str, thread_id: str, *, new_thread: bool = False) -> None:
    """Bind a new App Server invocation; only a proven new thread starts at zero."""
    run = _run(task, run_id)
    if not run or not isinstance(thread_id, str) or not thread_id:
        return
    run["threadId"] = thread_id
    if new_thread:
        _state(task)["threadCursors"].setdefault(thread_id, {"total": dict.fromkeys(FIELDS, 0)})


def _save(run: dict, values: dict, *, source: str, partial: bool = False) -> None:
    if not values and not partial:
        return
    run["reportedTokens"] = values
    run["tokenUsageReceipt"] = {"source": source, "partial": partial,
                                "complete": all(key in values for key in ("input_tokens", "output_tokens")) and not partial}


def record_event(task: dict, run_id: str, event: dict) -> bool:
    """Record provider observations idempotently; return whether a receipt changed."""
    run = _run(task, run_id)
    if not run or not isinstance(event, dict):
        return False
    previous = (dict(run.get("reportedTokens") or {}), dict(run.get("tokenUsageReceipt") or {}))
    if run.get("transport") == "cli":
        if event.get("type") == "thread.started" and isinstance(event.get("thread_id"), str):
            run["threadId"] = event["thread_id"]
        if event.get("type") != "turn.completed":
            return False
        values = _tokens(event.get("usage"))
        if not values:
            return False
        # A CLI invocation reports one turn total. Identical/replayed completion
        # notifications overwrite that receipt; they never add another charge.
        old = _tokens(run.get("reportedTokens"))
        _save(run, {key: max(old.get(key, 0), values.get(key, 0)) for key in old.keys() | values.keys()},
              source="cli.turn.completed")
    elif run.get("transport") == "app-server" and event.get("method") == "thread/tokenUsage/updated":
        params = event.get("params") or {}
        if (not isinstance(params, dict) or not run.get("threadId") or not run.get("turnId")
                or params.get("threadId") != run["threadId"] or params.get("turnId") != run["turnId"]):
            return False
        usage = params.get("tokenUsage") or {}
        if not isinstance(usage, dict):
            return False
        total = _tokens(usage.get("total"), camel=True)
        if not all(key in total for key in ("input_tokens", "output_tokens")):
            return False
        observed = run.setdefault("tokenUsageCounters", [])
        counter = [total.get(key) for key in FIELDS]
        if counter in observed:
            return False
        observed.append(counter)
        cursors = _state(task)["threadCursors"]
        cursor = cursors.get(run["threadId"]) or {}
        before = cursor.get("total")
        values = _tokens(run.get("reportedTokens"))
        partial = bool((run.get("tokenUsageReceipt") or {}).get("partial"))
        if not isinstance(before, dict):
            # A resumed thread may have arbitrary history outside this task's
            # observed runs. Charge only the known last request, then establish
            # the cumulative baseline for following notifications.
            delta = _tokens(usage.get("last"), camel=True)
            partial = True
        elif any(total[key] < before.get(key, 0) for key in ("input_tokens", "output_tokens")):
            # Compaction can reset cumulative counters. Preserve observed costs,
            # establish the reset baseline, then count later positive deltas.
            # The reset itself cannot prove a billable delta, so mark coverage.
            delta, partial = {}, True
        else:
            delta = {key: value - before[key] for key, value in total.items()
                     if key in before and value >= before[key]}
            if not all(key in before for key in ("input_tokens", "output_tokens")):
                partial = True
        values = {key: values.get(key, 0) + delta.get(key, 0) for key in values.keys() | delta.keys()}
        cursors[run["threadId"]] = {"total": total, "turnId": run["turnId"], "runId": run_id}
        _save(run, values, source="app-server.thread/tokenUsage/updated", partial=partial)
    else:
        return False
    return previous != (run.get("reportedTokens") or {}, run.get("tokenUsageReceipt") or {})


def set_budget(task: dict, value: Any) -> dict:
    if value is not None and (type(value) is not int or value < 0 or value > MAX_BUDGET):
        raise ValueError("任务 token 预算须为非负整数；0 或空值表示不设上限。")
    _state(task)["budgetTokens"] = value or None
    return view(task)


def view(task: dict) -> dict:
    """Summarize existing receipts without mutating historical task records."""
    rows = (task.get("knowledgeUsage") or {}).get("runs") or []
    stages: dict[str, dict] = {}
    totals = dict.fromkeys(FIELDS, 0)
    seen, missing, partial, cached_unknown = set(), 0, 0, 0
    for run in rows:
        if not isinstance(run, dict) or not run.get("id") or run["id"] in seen:
            continue
        seen.add(run["id"])
        values = _tokens(run.get("reportedTokens"))
        complete = all(key in values for key in ("input_tokens", "output_tokens"))
        is_partial = bool(values) and (bool((run.get("tokenUsageReceipt") or {}).get("partial")) or not complete)
        missing += not values
        partial += is_partial
        cached_unknown += "cached_input_tokens" not in values
        stage = str(run.get("stage") or "unknown")
        group = stages.setdefault(stage, {"stage": stage, **dict.fromkeys(FIELDS, 0),
                                          "runs": 0, "missingRuns": 0, "partialRuns": 0})
        group["runs"] += 1
        group["missingRuns"] += not values
        group["partialRuns"] += is_partial
        for key, value in values.items():
            totals[key] += value
            group[key] += value
    for group in stages.values():
        group["totalTokens"] = group["input_tokens"] + group["output_tokens"]
    total = totals["input_tokens"] + totals["output_tokens"]
    budget = (task.get("tokenUsage") or {}).get("budgetTokens")
    budget = budget if type(budget) is int and 0 < budget <= MAX_BUDGET else None
    return {**totals, "totalTokens": total, "runs": len(seen), "missingRuns": missing,
            "partialRuns": partial, "cachedUnknownRuns": cached_unknown,
            "coverage": "partial" if missing or partial else "complete",
            "stages": list(stages.values()), "budgetTokens": budget,
            "remainingTokens": max(0, budget - total) if budget is not None else None,
            "hasBudgetReached": budget is not None and total >= budget,
            "exceeded": budget is not None and total > budget,
            "budgetPolicy": "before_next_run"}


def require_budget(task: dict) -> None:
    usage = view(task)
    if usage["hasBudgetReached"]:
        raise BudgetExceeded(f"本任务已报告用量 {usage['totalTokens']:,} tokens，达到预算 {usage['budgetTokens']:,}；已停止启动下一轮。请调整任务预算后继续。")
