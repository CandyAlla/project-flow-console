"""Replay frozen calls or inspect already recorded diagnostics, without a controller."""
from __future__ import annotations

import argparse
import collections
from concurrent.futures import ThreadPoolExecutor
import contextlib
import json
import math
from pathlib import Path
import random
import sys
import tempfile
import threading
import time

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from shadow_history import load_history
from shadow_verification import Journal, digest, edge_digest, encode, receipt_info, slot, verify


def freeze_call(row):
    """Join the independent archived observations to the redacted event tape."""
    meta = {k: row[k] for k in ("run", "task", "transport", "stage", "job")}
    meta.update(mode="history", phase="begin", project="jambus", source_total=True)
    scope = digest(meta)
    ref = {k: row[k] for k in ("status", "decision", "issues", "checkpoint", "findings", "resolutions",
                                 "receipt_sha256", "expected_commands", "expected_failed", "expected_unknown")}
    edges = []
    for command in row["commands"]:
        common = {"item": command["id"], "scope": scope, "source": command["redacted_digest"]}
        edges.append(dict(common, phase="start", at=command["start"]))
        edges.append(dict(common, phase="end", at=command["end"], exit=command["exit"], status=command["status"]))
    ref["edge_digest"] = edge_digest(edges)
    tape = [meta, *edges]
    if row["checkpoint"]:
        ref["checkpoint_digest"] = row["checkpoint_digest"]
        tape.append({"phase": "checkpoint", "digest": row["checkpoint_digest"]})
    if row["adoptions"]:
        ref["adoptions"] = row["adoptions"]
        tape.append({"phase": "adoptions", "entries": row["adoptions"]})
    try:
        receipt = receipt_info(Path(row["receipt"])) if row["receipt"] else {}
    except (OSError, ValueError):
        receipt = {}
    tape.append({"phase": "output", "scope": scope, "receipt": receipt})
    if row["rejected"]:
        tape.append({"phase": "disposition", "decision": "rejected"})
    tape.append({"phase": "finish", "scope": scope, "status": row["status"], "reference": ref})
    return tape


def faults(tape):
    """Every failed command and every finding is challenged individually."""
    packed = [encode(e) for e in tape]
    tests = collections.Counter()

    def challenge(index, key, replacement=None):
        changed = packed[:index] + ([] if replacement is None else [encode(replacement)]) + packed[index+1:]
        result = verify(changed)
        if key not in result["issues"] or result["evidence"] != "conflict":
            raise AssertionError("undetected replay fault: " + key)
        tests[key] += 1

    first = next((i for i, event in enumerate(tape) if event["phase"] == "start"), None)
    if first is not None:
        challenge(first, "missing_edge")
        challenge(first, "foreign_run", dict(tape[first], run="other-run"))
    challenge(0, "scope_mismatch", dict(tape[0], job="other-job"))
    for i, e in enumerate(tape):
        if e["phase"] == "output":
            raw = e["receipt"]
            challenge(i, "receipt_mismatch", dict(e, receipt=dict(raw, sha256="invalid")))
            found = raw.get("findings", [])
            for j in range(len(found)):
                challenge(i, "findings_mismatch", dict(e, receipt=dict(raw, findings=found[:j]+found[j+1:])))
        if e["phase"] == "end" and e["status"] == "failed":
            challenge(i, "failed_count_mismatch", dict(e, status="completed", exit=0))
    return tests


def _check(root, run, gate, queued):
    gate.wait(timeout=10)
    with slot(root) as (reader, lock):
        started = time.monotonic_ns()
        with contextlib.closing(Journal(root, readonly=True)) as source:
            snapshot = source.freeze(run)
        result = verify(snapshot[2])
        return snapshot, result, {"slot": reader, "queueMs": (started-queued)/1e6,
                                  "lockMs": lock, "readVerifyMs": (time.monotonic_ns()-started)/1e6}


def _distribution(values):
    ordered = sorted(values)
    if not ordered:
        return {"count": 0}
    return {"count": len(values), **{name: round(ordered[math.ceil(len(values)*p)-1], 3)
                                    for name, p in (("median", .5), ("p95", .95), ("max", 1))}}


def _rounds(rows):
    by_task = collections.defaultdict(collections.deque)
    for row in rows:
        by_task[row["task"]].append(row["id"])
    while any(by_task.values()):
        current = [queue.popleft() for queue in by_task.values() if queue]
        for start in range(0, len(current), 4):
            yield current[start:start+4]


def replay_once(rows, tapes, mode):
    """One transaction per call. Each task stays ordered even under duplicate delivery."""
    start = time.monotonic()
    costs, io, results = [], [], {}
    deliveries, inserted = 0, 0
    with tempfile.TemporaryDirectory(prefix="shadow-replay-") as tmp:
        folder = Path(tmp)
        with contextlib.closing(Journal(folder)) as log, ThreadPoolExecutor(max_workers=4) as readers:
            for group in _rounds(rows):
                for identity in group:
                    tape = list(tapes[identity])
                    if mode == "reverse":
                        tape.reverse()
                    elif mode == "shuffle_duplicate":
                        tape *= 2
                        random.Random(identity).shuffle(tape)
                    deliveries += len(tape)
                    tick = time.monotonic_ns()
                    inserted += log.append(identity, tape)
                    io.append((time.monotonic_ns()-tick)/1e6)
                # Synchronise a wave of distinct tasks to exercise concurrent
                # reads of the same WAL, even for very short historical calls.
                gate = threading.Barrier(len(group))
                pending = {key: readers.submit(_check, folder, key, gate, time.monotonic_ns()) for key in group}
                for identity, check in pending.items():
                    snapshot, result, cost = check.result()
                    costs.append(cost)
                    if not log.save(identity, snapshot, result):
                        raise ValueError("unsettled_replay")
            wal_bytes = sum(p.stat().st_size for p in folder.glob("evidence.sqlite3*"))
        # Validate the committed version after closing and reopening the log.
        with contextlib.closing(Journal(folder, readonly=True)) as saved:
            for run in saved.runs():
                results[run] = saved.latest(run)
                if results[run] is None:
                    raise ValueError("missing_committed_result")
    timing = {"order": mode, "elapsedMs": round(1000 * (time.monotonic()-start), 3),
              "deliveredFacts": deliveries, "uniqueFacts": inserted, "databaseAndWalBytes": wal_bytes,
              "appendMs": _distribution(io), "readSlotsUsed": len({m["slot"] for m in costs}),
              **{k: _distribution([c[k] for c in costs]) for k in ("readVerifyMs", "queueMs", "lockMs")}}
    return results, timing


def replay(rows):
    tapes = {row["id"]: freeze_call(row) for row in rows}
    if not rows or len(tapes) != len(rows):
        raise ValueError("empty_or_ambiguous_cohort")
    reference, passes = None, []
    for mode in ("forward", "reverse", "shuffle_duplicate"):
        results, measurements = replay_once(rows, tapes, mode)
        if set(results) != set(tapes) or (reference is not None and reference != results):
            raise ValueError("inconsistent_replay")
        reference = results
        passes.append(measurements)
    changes, anomalies, checks = {}, {}, collections.Counter()
    for row in rows:
        key = row["id"]
        result = results[key]
        if result["issues"]:
            anomalies[key] = result["issues"]
        else:
            checks.update(faults(tapes[key]))
        if result["observed"] != row["baseline_decision"]:
            changes[key] = {"oldSummary": row["baseline_decision"], "fromArchive": result["observed"]}
        result.update(archivedObservation=row["decision"], transport=row["transport"], stage=row["stage"],
                      jobStatus=row["job_status"], checkpointCommands=row["checkpoint_count"],
                      evidenceDigest=digest(tapes[key]))
    summary = {"calls": len(rows), "tasks": len({r["task"] for r in rows}),
               "jobs": len({r["job"] for r in rows if r["job"]}),
               "transports": dict(collections.Counter(r["transport"] for r in rows)),
               "evidence": dict(collections.Counter(r["evidence"] for r in results.values())),
               "gaps": dict(collections.Counter(g for r in results.values() for g in r["gaps"])),
               "matchedRetainedRecords": len(rows) - len(anomalies),
               "reportedVerdicts": dict(collections.Counter(r["reported"] for r in results.values()
                                                           if r["reported"] in ("pass", "needs_fix"))),
               "receipts": sum(bool(v["receiptBytes"]) for v in results.values()),
               "outcomes": dict(collections.Counter(v["observed"] for v in results.values())),
               "states": dict(collections.Counter(v["terminal"] for v in results.values())),
               "adoptions": dict(collections.Counter(d["disposition"] for r in rows for d in r["adoptions"])),
               **{k: sum(r[k] for r in results.values()) for k in
                  ("commands", "edges", "unknownExit", "failed", "checkpoint", "checkpointCommands",
                   "findings", "resolutions")}}
    return {"mode": "offline", "authority": "none", "summary": summary, "archivedDifferences": changes,
            "conflicts": anomalies, "faultsDetected": dict(checks), "passes": passes, "calls": results}


def _live_compare(directory, run, facts, latest, task, receipts, timing):
    """Compare again with saved controller facts; no decision feeds back to it."""
    start = next((e for e in facts if e["phase"] == "begin"), {})
    output = next((e for e in facts if e["phase"] == "output"), {})
    issues, gaps = set(latest["issues"]), set(latest["gaps"])
    if start.get("task") != directory.name or start.get("run") != run:
        issues.add("journal_identity_mismatch")
    if start.get("project") and start.get("project") != directory.parent.parent.name:
        issues.add("journal_project_mismatch")
    if (directory / ".shadow-verification" / ("loss-" + digest(run))).exists():
        issues.add("capture_failed")
    if not timing or timing.get("kind") != "run":
        gaps.add("runner_timing_missing")
    elif timing.get("replyConflict"):
        issues.add("conflicting_reply")
    elif timing.get("omittedEdges"):
        gaps.add("timing_edges_truncated")
    else:
        if any(timing.get(src) != start.get(key) for src, key in
               (("transport", "transport"), ("jobId", "job"), ("stage", "stage"))):
            issues.add("timing_identity_mismatch")
        recorded = {(e["phase"], e["item"], e.get("exit")) for e in facts if e["phase"] in ("start", "end")}
        timed = {("start" if e["event"].endswith("started") else "end",
                  e.get("itemDigest"), None if e["event"].endswith("started") else e.get("exitCode"))
                 for e in timing.get("commandEdges", [])}
        if any(not key for _, key, _ in timed):
            gaps.add("timing_ids_missing")
        elif timed != recorded:
            issues.add("timing_edge_mismatch")
    archive = [r for r in (task.get("knowledgeUsage") or {}).get("runs", []) if r.get("id") == run]
    if len(archive) != 1:
        gaps.add("controller_record_unavailable")
    elif task.get("id") != start.get("task") or any(archive[0].get(k) != start.get(k) for k in ("stage", "transport")):
        issues.add("controller_identity_mismatch")
    elif latest["terminal"] and archive[0].get("status") != latest["terminal"]:
        issues.add("controller_status_mismatch")
    execution = task.get("execution") or {}
    diagnostics = [*(execution.get("recheckDiagnosticsHistory") or []), execution.get("recheckDiagnostics")]
    for entry in [*(execution.get("blockerRecheckHistory") or []), execution.get("blockerRecheck")]:
        if entry:
            diagnostics.append(entry.get("rejection"))
    if any(d and d.get("status") == "rejected" and (d.get("run") or {}).get("runId") == run
           for d in diagnostics) and latest["observed"] not in ("rejected", "failed", "cancelled", "interrupted"):
        issues.add("unobserved_rejection")
    if output.get("file"):
        path = receipts.get(output["file"])
        try:
            if not path or receipt_info(path) != output.get("receipt"):
                issues.add("receipt_drift")
        except (OSError, ValueError):
            issues.add("unreadable_receipt")
    result = dict(latest, issues=sorted(issues), gaps=sorted(gaps), transport=start.get("transport"))
    if issues:
        result["evidence"] = "conflict"
    return result


def inspect(tasks, *, only=None, observations=None):
    """Read one snapshot. Optional internal observations never leave the local reporter."""
    rows, lost, errors, storage = [], 0, 0, 0
    tails, invalid, missing = [], 0, 0
    for directory in ([only] if only is not None else sorted(tasks.iterdir())):
        if directory.is_symlink() or not directory.is_dir():
            continue
        where = directory / ".shadow-verification"
        if where.is_symlink():
            raise ValueError("unsafe_journal_path")
        timing, replies, duplicates = {}, {}, set()
        source = directory / "run-timing.jsonl"
        if source.is_file() and not source.is_symlink():
            with source.open(encoding="utf-8") as stream:
                for line in stream:
                    try:
                        entry = json.loads(line)
                        key = entry.get("runId")
                        if entry.get("kind") == "reply" and isinstance(key, str):
                            replies[key] = entry.get("replyReceivedUnixMs")
                        if entry.get("shadowExpected") and isinstance(key, str) and key:
                            if key in timing and (timing[key].get("kind"), entry.get("kind")) != ("admitted", "run"):
                                duplicates.add(key)
                            timing[key] = entry
                    except (ValueError, TypeError, AttributeError):
                        invalid += 1
        if observations is not None:
            for key, entry in timing.items():
                identity = digest([directory.name, key])
                observations[identity] = (entry, None, replies.get(key), key in duplicates)
        if not where.exists():
            missing += len(timing)
            continue
        lost += sum(1 for flag in where.glob("loss-*"))
        storage += sum(p.stat().st_size for p in where.glob("evidence.sqlite3*") if not p.is_symlink())
        if not (where / "evidence.sqlite3").exists():
            errors += 1
            missing += len(timing)
            continue
        receipts = {digest(path.name): path for path in directory.iterdir() if not path.is_symlink()}
        state = directory / "task.json"
        task = json.loads(state.read_bytes()) if state.is_file() and not state.is_symlink() else {}
        with contextlib.closing(Journal(where, readonly=True)) as log:
            # Keep the comparisons on one SQLite snapshot while runners append.
            log.db.execute("BEGIN")
            runs = log.runs()
            missing += len(set(timing) - set(runs))
            for run in runs:
                latest = log.latest(run)
                if latest:
                    facts = [json.loads(body) for body in log.freeze(run)[2]]
                    latest = _live_compare(directory, run, facts, latest, task, receipts, timing.get(run))
                    tail = timing.get(run, {}).get("localTailMs")
                    if latest["terminal"] == "completed" and type(tail) in (float, int) and tail >= 0:
                        tails.append(tail)
                identity = digest([directory.name, run])
                if observations is not None:
                    observations[identity] = (timing.get(run, {}), latest, replies.get(run), run in duplicates)
                if latest and "notice" in latest:
                    latest = dict(latest, notice={k: latest["notice"].get(k)
                                                 for k in ("status", "savedUnixMs", "replyToDecisionMs", "authority")})
                rows.append({"id": identity, "result": latest})
    checked = [r["result"] for r in rows if r["result"]]
    summary = {"recorded": len(rows), "pending": sum(not (r["result"] or {}).get("terminal") for r in rows),
               "sample": "observations_only" if rows else "no_samples",
               "conflicts": sum(bool(r["issues"]) for r in checked),
               "lossMarkers": lost, "missingLogs": errors, "storageBytes": storage,
               "missingCalls": missing, "invalidTimingLines": invalid,
               "replyToRunnerReturnMs": _distribution(tails),
               "evidence": dict(collections.Counter(r["evidence"] for r in checked)),
               "gaps": dict(collections.Counter(key for r in checked for key in r["gaps"])),
               "transports": dict(collections.Counter(r.get("transport") or "unknown" for r in checked))}
    for key in ("queueMs", "slotWaitMs", "verifyMs"):
        summary[key] = _distribution([r[key] for r in checked if key in r])
    return {"mode": "live", "authority": "none", "calls": rows, "summary": summary}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("replay", "inspect"))
    parser.add_argument("--study", type=Path, default=Path("Diagnostics/WeeklyCallStudy-20261223"))
    parser.add_argument("--tasks", type=Path, default=Path(".runtime/jambus/tasks"))
    parser.add_argument("--report", type=Path, help="create a new redacted report without overwriting files")
    args = parser.parse_args()
    if not args.tasks.is_dir():
        parser.error("task directory missing")
    result = replay(load_history(args.study, args.tasks)) if args.mode == "replay" else inspect(args.tasks)
    if args.report:
        with args.report.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, indent=2, ensure_ascii=False, sort_keys=True)
            stream.write("\n")
    print(encode({k: v for k, v in result.items() if k not in ("calls", "passes")}))
    summary = result["summary"]
    if result.get("conflicts") or any(summary.get(k) for k in
                                      ("conflicts", "lossMarkers", "missingLogs", "missingCalls", "invalidTimingLines")):
        return 1
    if args.mode == "inspect" and (not summary["recorded"] or summary["pending"] or summary["evidence"].get("incomplete")):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
