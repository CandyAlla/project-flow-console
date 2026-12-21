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
DEFAULT_LIMITS = {"calls": 32, "activeMinutes": 360, "additionalWrites": 8}
BUDGET_STOPS = {"token_budget", "execution_budget"}
WRITE_STAGES = {"execution", "acceptance-fix", "acceptance_fix", "bugfix"}


class BudgetExceeded(ValueError):
    def __init__(self, message: str, reason: str = "token_budget"):
        super().__init__(message)
        self.reason = reason


def _valid_limits(limits) -> bool:
    return (isinstance(limits, dict) and limits.keys() == DEFAULT_LIMITS.keys()
            and all(type(v) is int and 0 <= v <= MAX_BUDGET for v in limits.values()))


def set_execution_limits(task: dict, limits: dict) -> None:
    """Absolute task totals. A grant changes limits only, never authorizes a run."""
    if not _valid_limits(limits):
        raise ValueError("请提供调用次数、活跃分钟和追加实施次数的非负整数上限。0 表示该项不限制。")
    task["executionBudget"] = dict(limits)


def _active_call_ms(row):
    timing = row.get("timing")
    net = timing.get("netSegments") if isinstance(timing, dict) else None
    ms = net.get("active_call_ms") if isinstance(net, dict) else None
    return ms if type(ms) is int and ms >= 0 else None


def execution_budget(task: dict) -> dict:
    """Count distinct controller attempts, even if no token receipt was returned.

    A stage is durable across resets and manual retries. Historical records do
    not reliably distinguish a repair from a resumed implementation, so show
    the observable number of additional write attempts instead.
    """
    limits = task.get("executionBudget")
    if not _valid_limits(limits):
        limits = DEFAULT_LIMITS
    seen = set()
    active_ms = missing = writes = timeouts = rechecks = failed = 0
    for row in (task.get("knowledgeUsage") or {}).get("runs") or []:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"] or row["id"] in seen:
            continue
        seen.add(row["id"])
        stage = str(row.get("stage"))
        writes += stage in WRITE_STAGES
        rechecks += stage == "blocker-recheck"
        failed += row.get("status") in ("failed", "error", "interrupted", "cancelled")
        timeouts += (row.get("transportCode") == "timeout" or "分钟绝对上限" in str(row.get("error") or ""))
        ms = _active_call_ms(row)
        if ms is not None:
            active_ms += ms
        else:
            missing += 1
    additional = max(0, writes - 1)
    checks = [("calls", len(seen), "调用次数", 1), ("activeMinutes", active_ms, "活跃时长", 60000),
              ("additionalWrites", additional, "追加实施次数", 1)]
    reached = [label for key, value, label, factor in checks if limits[key] and value >= limits[key] * factor]
    near = any(limits[key] and value * 4 >= limits[key] * factor * 3 for key, value, _, factor in checks)
    recovery = (task.get("execution") or {}).get("automaticRecovery") or {}
    receipts = [r for r in recovery.get("progressHistory") or []
                if isinstance(r, dict) and isinstance(r.get("credited"), list)]
    effective = sum(bool(r["credited"]) for r in receipts)
    suggestion = ""
    if near:
        if recovery.get("noProgressCause") in ("reopened", "returned"):
            suggestion = "待解决的问题反复出现。请先核对最近一次有效进展和重新打开的问题。"
        elif timeouts >= 2:
            suggestion = f"已有 {timeouts} 次超时。请核对断点和未完成项，缩小单次处理范围。"
        elif rechecks >= 3 and rechecks * 3 >= len(seen):
            suggestion = f"已有 {rechecks} 次阻塞复核。请先核对新增证据和未关闭项。"
        elif additional >= 2:
            suggestion = "请先核对反复出现的审查问题，保留已通过的有效证据。"
        elif failed:
            suggestion = "请先检查中断和失败记录，确认上次结果能否继续使用。"
        else:
            suggestion = "请核对剩余工作和验收条件。"
    reason = ""
    if reached:
        reason = ("、".join(reached) + "达到任务上限。"
                  f"已记录 {len(seen)} 次调用、{active_ms // 60000} 分钟活跃时间、{additional} 次追加实施。"
                  + suggestion + "如需继续，请调整执行预算后手动继续。")
    return {"limits": dict(limits), "calls": len(seen), "activeMs": active_ms,
            "trackedRepairs": len(receipts), "effectiveRepairs": effective,
            "missingTiming": missing, "additionalWrites": additional, "timeouts": timeouts,
            "failedOrStopped": failed, "rechecks": rechecks, "near": near, "reached": reached,
            "suggestion": suggestion, "reason": reason}


def pacing_instruction(task: dict, stage: str) -> str:
    if stage not in WRITE_STAGES:
        return ""
    stats = execution_budget(task)
    if not stats["near"] or stats["reached"]:
        return ""
    return ("\n\n本任务已使用至少一项执行预算的四分之三。先核对已有改动和有效回执，"
            "按未关闭问题逐项完成最小修改和对应复测，及时保存可续接的结果。"
            "保持原批准范围、全部必检查项与独立审查要求，缺口必须如实列明。")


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


def observed_totals(task: dict) -> dict:
    """Read the two task counters in one pass, without computing stages or budgets."""
    usage = task.get("knowledgeUsage")
    runs = usage.get("runs") if isinstance(usage, dict) else None
    seen = set()
    tokens = active_ms = None
    missing_timing = 0
    partial = False
    for run in runs if isinstance(runs, list) else ():
        key = run.get("id") if isinstance(run, dict) else None
        if not isinstance(key, str) or not key or key in seen:
            continue
        seen.add(key)
        ms = _active_call_ms(run)
        if ms is None:
            missing_timing += 1
        else:
            active_ms = (active_ms or 0) + ms
        values = _tokens(run.get("reportedTokens"))
        if "input_tokens" in values or "output_tokens" in values:
            tokens = (tokens or 0) + values.get("input_tokens", 0) + values.get("output_tokens", 0)
        receipt = run.get("tokenUsageReceipt")
        if ("input_tokens" not in values or "output_tokens" not in values
                or isinstance(receipt, dict) and receipt.get("partial")):
            partial = True
    return {"reportedTokens": tokens, "coverage": "missing" if tokens is None else "partial" if partial else "complete",
            "activeMs": active_ms, "missingTiming": missing_timing}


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
            "budgetPolicy": "before_next_run", "executionBudget": execution_budget(task)}


def blocked(task: dict) -> bool:
    usage = view(task)
    return usage["hasBudgetReached"] or bool(usage["executionBudget"]["reached"])


def require_budget(task: dict) -> None:
    usage = view(task)
    if usage["hasBudgetReached"]:
        raise BudgetExceeded(f"本任务已报告用量 {usage['totalTokens']:,} tokens，达到预算 {usage['budgetTokens']:,}；已停止启动下一轮。请调整任务预算后继续。")
    if usage["executionBudget"]["reached"]:
        raise BudgetExceeded(usage["executionBudget"]["reason"], "execution_budget")
