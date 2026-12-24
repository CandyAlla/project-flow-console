"""Read-only local timing monitor. Never launches a worker or evaluates release."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import sqlite3
import time

from run_observation import _distribution, _label
from scripts.shadow_replay import inspect

LIMIT = 30_000


def _ms(value):
    return round(value, 3) if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


def _delta(end, start):
    if _ms(end) is not None and _ms(start) is not None:
        return _ms(end - start)


def _phases(points, saved, result):
    """Partition the critical path. Overlapping CPU spans are *not* additive."""
    start = points.get("lastReplyReceived")
    if _ms(start) is None:
        return {}
    last = start
    phases = {}
    for name, point in (("ingress", "replyProcessing"), ("turn", "turnEndReceived"),
                        ("exit", "processExited"), ("output", "outputObserved"),
                        ("state", "stateSaved"), ("runner", "runnerReturned")):
        value = _ms(points.get(point))
        if value is not None:
            phases[name] = _ms(max(0, value - last))
            last = max(last, value)
    phases["decision"] = _delta(saved, last - start)
    ready = result.get("ready") or {}
    remaining = _ms(ready.get("decisionToReadyMs"))
    # The slot wait is already part of queueMs. A prefix may have been
    # queued before the decision, so only count its overlap with this tail.
    if remaining is not None:
        for name, cost in (("commit", ready.get("commitMs")), ("verify", result.get("verifyMs")),
                           ("queue", result.get("queueMs"))):
            if _ms(cost) is not None:
                phases[name] = min(remaining, _ms(cost))
                remaining = round(remaining - phases[name], 3)
        phases["journal"] = remaining
    return {k: v for k, v in phases.items() if v is not None}


def measure(identity, timing, result, reply, duplicate, now):
    result = result or {}
    notice = result.get("notice") or {}
    ready = result.get("ready") or {}
    points = timing.get("points") or {}
    spans = timing.get("spans") or {}
    reply = _ms(timing.get("replyReceivedUnixMs", reply))
    saved = _ms(notice.get("replyToDecisionMs"))
    local = _ms(timing.get("localTailMs"))
    after = _ms(ready.get("decisionToReadyMs"))
    reason = None
    if duplicate or result.get("issues") or timing.get("replyConflict"):
        reason = "duplicate" if duplicate else "conflict"
    elif timing.get("kind") != "run":
        reason = "runner" if timing else "timing"
    elif reply is None or local is None:
        reason = "reply"
    elif not result.get("terminal"):
        reason = "verification"
    elif not notice:
        reason = "decision"
    elif saved is None or saved < local - .002 or after is None:
        reason = "clock" if ready else "commit"
    elif (notice.get("run") != timing.get("runId") or notice.get("job") != timing.get("jobId")
          or _ms(points.get("lastReplyReceived")) is None):
        reason = "identity"
    duration = _ms(saved + after) if reason is None else None
    status = result.get("observed")
    if status not in ("cancelled", "interrupted", "failed", "rejected"):
        if notice.get("status") in ("superseded", "cancelled", "failed"):
            status = notice["status"]
        elif notice.get("status") != "next_call" and notice.get("recovery") == "paused":
            status = "paused"
        elif timing.get("outcome") in ("error", "failed", "interrupted", "cancelled"):
            status = timing["outcome"]
        else:
            status = "completed" if timing.get("outcome") == "returned" or result.get("terminal") == "completed" else "pending"
    phases = _phases(points, saved, result)
    # A pending call never enters a duration percentile. Lower bounds still
    # surface on the slow list without assigning missing time to a phase.
    elapsed = (_delta(now, reply) if reason in ("runner", "verification", "decision")
               and status in ("pending", "completed") and not ready else None)
    bound = max(x or 0 for x in (local, saved, elapsed)) or None
    slow = (duration if duration is not None else bound or 0) > LIMIT
    if slow and duration is None:
        cause = "pending_" + reason
    elif slow:
        cause = max(phases, key=phases.get, default="unknown")
    else:
        cause = None
    transport = timing.get("transport")
    app = transport == "app-server"
    launch = points.get("turnAccepted" if app else "processSpawned")
    submitted = points.get("turnSubmitting" if app else "processSubmitting")
    accepted = points.get("turnAccepted" if app else "turnStarted")
    backend = _delta(accepted, launch)
    previous = _ms(timing.get("previousReplyToLaunchMs"))
    provider = _ms(timing.get("providerReplyUnixMs"))
    lag = _delta(reply, provider)
    ingress = spans.get("ingressQueue") or {}
    return {"id": identity, "transport": transport if transport in ("cli", "app-server") else "unknown",
            "stage": _label(timing.get("stage")), "startUnixMs": _ms(timing.get("startUnixMs")),
            "returnedUnixMs": _ms(timing.get("returnedUnixMs")),
            "outcome": status, "pending": reason, "slow": cause, "phasesMs": phases,
            "evidence": result.get("evidence", "pending"), "gaps": sorted(set(result.get("gaps", []))),
            "issues": sorted(set(result.get("issues", []))),
            "tailSpansMs": {k: _ms(v) for k, v in timing.get("tailSpansMs", {}).items() if _label(k)},
            "peakDepth": _ms(timing.get("peakQueueDepth")), "commands": _ms(result.get("commands")),
            "providerReplyUnixMs": provider, "providerEndUnixMs": _ms(timing.get("providerEndUnixMs")),
            "replyReceivedUnixMs": reply, "readyUnixMs": _ms(ready.get("readyUnixMs")),
            "ms": {"replyToReady": duration, "replyToRunnerReturn": local, "replyToDecision": saved,
                   "decisionToReady": after, "pendingElapsed": elapsed, "providerToReceipt": lag,
                   "providerToReady": _ms(duration + lag) if lag is not None and duration is not None else None,
                   "startToReply": _ms(points.get("lastReplyReceived")), "prepare": _ms(submitted),
                   "launch": _delta(launch, submitted), "firstText": _delta(points.get("firstText"), launch),
                   "jobQueue": _ms(timing.get("queueMs")), "previousReplyToLaunch": previous,
                   "previousReplyToBackend": _ms(previous + backend) if backend is not None and previous is not None else None,
                   "ingressQueueMax": _ms(ingress.get("maxMs")), "workerCpu": _ms(timing.get("workerCpuMs")),
                   "verifyCpu": _ms(result.get("verifyCpuMs")), "verificationQueue": _ms(result.get("queueMs")),
                   "slotWait": _ms(result.get("slotWaitMs")), "verify": _ms(result.get("verifyMs")),
                   "commit": _ms(ready.get("commitMs"))},
            "spansMs": {k: _ms(v.get("totalMs")) for k, v in spans.items() if _label(k) and isinstance(v, dict)}}


def summarize(rows, counters=None):
    counters = counters or {}
    rows = sorted(rows, key=lambda r: (r["startUnixMs"] or 0, r["id"]))
    done = sorted((r for r in rows if r["outcome"] == "completed"),
                  key=lambda r: (r["returnedUnixMs"] or math.inf, r["id"]))
    window = done[-100:]  # Never replace an untimed completion with a faster measured one.
    # A job's final call has no outgoing handoff. Count only applicable
    # records for optional metrics, while keeping unknown durations missing.
    metrics = {k: _distribution([r["ms"][k] for r in done if k in r["ms"]])
               for k in sorted({k for r in rows for k in r["ms"]})}
    tail = _distribution([r["ms"]["replyToReady"] for r in window])
    incomplete = (tail["count"] != 100 or any(r["returnedUnixMs"] is None for r in window)
                  or any(counters.get(k) for k in ("readErrors", "invalidTimingLines", "lossMarkers",
                                                  "missingCalls", "missingLogs")))
    summary = {**counters, "calls": len(rows), "completed": len(done),
               "outcomes": dict(Counter(r["outcome"] for r in rows)),
               "connections": dict(Counter(r["transport"] for r in rows)),
               "awaiting": dict(Counter(r["pending"] for r in rows if r["pending"])),
               "missingProviderReply": sum(r["ms"]["providerToReceipt"] is None for r in done),
               "evidence": dict(Counter(r["evidence"] for r in rows)),
               "gaps": dict(Counter(g for r in rows for g in r["gaps"])),
               "issues": dict(Counter(g for r in rows for g in r["issues"])),
               "peakDepth": max((r["peakDepth"] or 0 for r in rows), default=0),
               "slow": [r["id"] for r in rows if r["slow"]], "metricsMs": metrics,
               "byTransport": {t: _distribution([r["ms"]["replyToReady"] for r in done if r["transport"] == t])
                               for t in ("cli", "app-server")},
               "last100": {"completed": len(window), "replyToReadyMs": tail,
                           "transports": dict(Counter(r["transport"] for r in window)),
                           "over30s": [r["id"] for r in window if (r["ms"]["replyToReady"] or 0) > LIMIT],
                           "localBudget": "unverified" if incomplete
                           else ("within" if tail["p95Ms"] <= 20000 and tail["maxMs"] <= LIMIT else "exceeded")}}
    return {"authority": "none", "summary": summary, "calls": rows}


def snapshot(roots, *, only=None):
    rows, counters = [], Counter()
    now = time.time_ns() // 1000000
    for tasks in roots:
        for directory in ([only] if only is not None else sorted(tasks.iterdir())):
            if directory.is_symlink() or not directory.is_dir():
                continue
            observations = {}
            try:
                report = inspect(tasks, only=directory, observations=observations)
                for key in ("storageBytes", "invalidTimingLines", "lossMarkers", "missingCalls", "missingLogs"):
                    counters[key] += report["summary"][key]
                current = {identity: measure(identity, *parts, now) for identity, parts in observations.items()}
                # Only link a confirmed, same-job successor. External and
                # manual gaps must never look like automatic handoffs.
                keyed = {parts[0].get("runId"): identity for identity, parts in observations.items()
                         if parts[0].get("runId")}
                for identity, (timing, result, _, _) in observations.items():
                    notice = (result or {}).get("notice") or {}
                    source = current[identity]
                    target = keyed.get(notice.get("next"))
                    if notice.get("status") != "next_call":
                        continue
                    source["ms"]["decisionToNextBackend"] = None
                    if not target or source["pending"]:
                        continue
                    other = observations[target][0]
                    if (other.get("previousRunInJob") == timing.get("runId")
                            and other.get("jobId") == notice.get("job")):
                        source["ms"]["decisionToNextBackend"] = _delta(
                            current[target]["ms"]["previousReplyToBackend"], source["ms"]["replyToDecision"])
                rows.extend(current.values())
            except (OSError, ValueError, TypeError, AttributeError, KeyError, sqlite3.Error):
                counters["readErrors"] += 1
    return summarize(rows, dict(counters))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", type=Path, action="append", help="repeat to combine project task directories")
    parser.add_argument("--watch", type=float, help="refresh interval in seconds (minimum 2)")
    parser.add_argument("--json", action="store_true", help="redacted per-call detail as JSON")
    args = parser.parse_args()
    roots = args.tasks or [Path(".runtime/jambus/tasks"), Path(".runtime/pawdoku/tasks")]
    if any(not r.is_dir() for r in roots) or len(set(r.resolve() for r in roots)) != len(roots):
        parser.error("expected distinct, existing task directories")
    if args.watch is not None and (not math.isfinite(args.watch) or args.watch < 2):
        parser.error("--watch must be at least 2 seconds")
    try:
        while True:
            result = snapshot(roots)
            s = result["summary"]
            if args.json:
                print(json.dumps(result, ensure_ascii=False, allow_nan=False), flush=True)
            else:
                tail = s["last100"]["replyToReadyMs"]
                print(time.strftime("%H:%M:%S"), "完成", s["completed"], "本地收尾样本", tail["count"],
                      "P95 / 最大 (ms)", tail["p95Ms"], "/", tail["maxMs"], "待核", s["awaiting"],
                      "超时", len(s["slow"]), "读取错误", s.get("readErrors", 0), flush=True)
                for row in result["calls"]:
                    if row["slow"]:
                        print(row["id"][:12], row["transport"], row["slow"], row["phasesMs"], flush=True)
            if args.watch is None:
                break
            time.sleep(args.watch)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
