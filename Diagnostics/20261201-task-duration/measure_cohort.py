"""Measure a fixed Pawdoku intake window from task receipts and local macOS power events.

Usage: python3 measure_cohort.py START END [--limit N]
Both timestamps require UTC offsets. END bounds both intake and evidence.
Only handed-off tasks with full power-log coverage and call timestamps enter
the medians. excludedTasks lists all unmeasured IDs and reasons.
waitingBreakdownMs partitions only awake time outside AI calls. dispatch,
collection and resume are disjoint intervals with exactly that stage active.
overlappingStages covers multiple distinct stages and unattributed has no
complete matching pair. Zero means no attributed milliseconds were observed.
Totals sum across tasks, including concurrent tasks.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import statistics
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import knowledge_usage
import handoff_power_history
import handoff_timing_view

HANDOFFS = {
    "实施与 Review 完成，进入 Commit；真机验收将在打包后执行。",
    "Plan 执行与 Code Review 已完成，等待人工验收。",
    "已恢复 Commit 阶段；原问题将在打包后真机复验。",
    "已恢复人工验收；原待复验问题仍未关闭。",
}


def timestamp(raw):
    value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if value.utcoffset() is None:
        raise ValueError("时间戳须包含时区")
    return value


WAIT_STAGES = {"dispatch": ("detectedAt", "dispatchedAt"),
               "collection": ("dispatchedAt", "evidenceReadyAt"),
               "resume": ("evidenceReadyAt", "resumedAt")}
WAIT_BUCKETS = (*WAIT_STAGES, "overlappingStages", "unattributed")


def partition_waiting(task, start, end, exclusions, waiting_ms):
    """Intersect timestamp pairs with the same task-local wait used by the headline."""
    boundaries = defaultdict(Counter, {start: Counter(), end: Counter()})

    def add(left, right, label):
        if left is None or right is None:
            return
        left, right = max(left, start), min(right, end)
        if right > left:
            boundaries[left][label] += 1
            boundaries[right][label] -= 1

    for left, right in knowledge_usage._intervals(exclusions, start, end):
        add(left, right, "excluded")
    for row in handoff_timing_view.project(task)["items"]:
        for stage, (first, last) in WAIT_STAGES.items():
            add(knowledge_usage._parse_time(row.get(first)), knowledge_usage._parse_time(row.get(last)), stage)

    active = Counter()
    micros = dict.fromkeys(WAIT_BUCKETS, 0)
    times = sorted(boundaries)
    for left, right in zip(times, times[1:]):
        active.update(boundaries[left])
        if active["excluded"]:
            continue
        stages = [stage for stage in WAIT_STAGES if active[stage]]
        bucket = "unattributed"
        if len(stages) == 1:
            bucket = stages[0]
        elif stages:
            bucket = "overlappingStages"
        micros[bucket] += round((right - left).total_seconds() * 1_000_000)

    # Preserve the report's millisecond rounding of the whole wait. Assign the
    # residual milliseconds to the largest fractional buckets once per task.
    parts = {bucket: value // 1000 for bucket, value in micros.items()}
    residual = waiting_ms - sum(parts.values())
    # A fractional-millisecond task endpoint can round the historical total
    # one millisecond lower than the sum of per-bucket floors.
    if residual < 0:
        ranked = sorted((key for key in parts if parts[key]), key=lambda key: micros[key] % 1000)
        for bucket in ranked[:abs(residual)]:
            parts[bucket] -= 1
    else:
        ranked = sorted((key for key in micros if micros[key]), key=lambda key: micros[key] % 1000, reverse=True)
        for bucket in ranked[:residual]:
            parts[bucket] += 1
    if sum(parts.values()) != waiting_ms:
        raise ValueError("交接分摊与原等待区间不一致")
    return parts


def read_power_history(runtime_root):
    """Merge the Worker's retained windows with a read-only probe of the same host log."""
    saved = handoff_power_history._load(runtime_root / "handoff-power-history.json")
    at = datetime.now().astimezone()
    try:
        raw = subprocess.run(["/usr/bin/pmset", "-g", "log"], capture_output=True, text=True,
                             errors="replace", timeout=8, check=True)
        current = handoff_power_history._snapshot(raw.stdout, at)
    except (OSError, ValueError, subprocess.SubprocessError):
        return saved
    return {key: handoff_power_history._merge(saved[key] + current[key]) for key in ("coverage", "sleep")}


def coverage_gaps(coverage, start, end):
    cursor = start
    gaps = []
    for first, last in knowledge_usage._intervals(coverage, start, end):
        if cursor < first:
            gaps.append({"startedAt": cursor.isoformat(), "endedAt": first.isoformat()})
        cursor = last
    if cursor < end:
        gaps.append({"startedAt": cursor.isoformat(), "endedAt": end.isoformat()})
    return gaps


def measure(task, cutoff, power_history):
    start = timestamp(task["createdAt"])
    row = {"id": task["id"], "title": task["title"], "createdAt": task["createdAt"],
           "sourceType": (task.get("source") or {}).get("type"),
           "directorManaged": bool(task.get("directorRequirementId")),
           "planMode": task["plan"].get("mode") or ("full" if task["plan"].get("approved") else "undecided")}
    events = [event for event in task["events"] if timestamp(event["time"]) <= cutoff]
    ends = [timestamp(event["time"]) for event in events
            if event["kind"] == "ok" and event["message"] in HANDOFFS]
    if not ends:
        return dict(row, status="no_recorded_handoff")
    end = min(ends)
    row["handoffAt"] = end.isoformat()
    if end < start:
        return dict(row, status="incomplete_timeline")
    gaps = coverage_gaps(power_history["coverage"], start, end)
    if gaps:
        return dict(row, status="incomplete_power_coverage", powerCoverageGaps=gaps)
    sleeps = power_history["sleep"]
    calls = []
    for run in (task.get("knowledgeUsage") or {}).get("runs", []):
        if timestamp(run["createdAt"]) >= end:
            continue
        if run["status"] not in {"completed", "failed"} or not run.get("updatedAt"):
            return dict(row, status="incomplete_call_timestamps")
        calls.append({"startedAt": run["createdAt"], "endedAt": run["updatedAt"]})
    if not calls or not any(event["message"].startswith("任务已创建") for event in events):
        return dict(row, status="incomplete_timeline")
    wall = (end - start).total_seconds()

    def seconds(rows):
        return knowledge_usage._duration(knowledge_usage._intervals(rows, start, end)) / 1000

    # A suspended interval that overlaps an AI run must be removed only once.
    exclusions = sleeps + calls
    waiting = round(wall - seconds(exclusions), 3)
    return dict(row, status="measured", awakeSeconds=round(wall - seconds(sleeps), 3),
                waitingSeconds=waiting, waitingBreakdownMs=partition_waiting(
                    task, start, end, exclusions, round(waiting * 1000)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("start", type=timestamp)
    parser.add_argument("end", type=timestamp)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if args.start >= args.end or args.end > datetime.now().astimezone() or (args.limit is not None and args.limit <= 0):
        parser.error("请给出已观测的时间范围及正整数样本数")
    tasks = []
    for file in (ROOT / ".runtime/pawdoku/tasks").glob("*/task.json"):
        task = json.loads(file.read_text())
        intake = task.get("intake") or {}
        if (args.start <= timestamp(task["createdAt"]) < args.end and intake.get("mode") == "new"
                and intake.get("deliveryKind") == "implementation"
                and (task.get("execution") or {}).get("flowMode", "standard") == "standard"):
            tasks.append(task)
    tasks.sort(key=lambda task: (timestamp(task["createdAt"]), task["id"]))
    tasks = tasks[:args.limit]
    power = read_power_history(ROOT / ".runtime/pawdoku") if tasks else {"coverage": [], "sleep": []}
    rows = [measure(task, args.end, power) for task in tasks]
    measured = [r for r in rows if r["status"] == "measured"]
    summary = {k: None for k in ("medianWaitMinutes", "medianAwakeMinutes", "totalAwakeMinutes")}
    if measured:
        summary.update(medianWaitMinutes=round(statistics.median(r["waitingSeconds"] for r in measured)/60, 2),
                       medianAwakeMinutes=round(statistics.median(r["awakeSeconds"] for r in measured)/60, 2),
                       totalAwakeMinutes=round(sum(r["awakeSeconds"] for r in measured)/60, 2))
    summary["totalWaitingBreakdownMs"] = ({
        key: sum(row["waitingBreakdownMs"][key] for row in measured) for key in WAIT_BUCKETS
    } if measured else None)
    print(json.dumps({"from": args.start.isoformat(), "cutoff": args.end.isoformat(), "limit": args.limit,
                      "eligible": len(rows), "measured": len(measured),
                      "excludedTasks": [{"id": row["id"], "reason": row["status"]} for row in rows
                                        if row["status"] != "measured"],
                      **summary, "tasks": rows},
                     indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
