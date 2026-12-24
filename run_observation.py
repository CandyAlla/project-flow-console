"""Local, non-authoritative per-call timings. Never store messages or command text."""
from __future__ import annotations

import contextlib
import contextvars
import functools
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import re
import statistics
import threading
import time

import shadow_observation as shadow

_active = contextvars.ContextVar("runner_observer", default=None)
_job = contextvars.ContextVar("job_observer", default=None)


def notify_shadow(callback, *args, **kwargs):
    """A diagnostic failure must never replace the runner's result or error."""
    try:
        callback(*args, **kwargs)
    except Exception:
        pass


def shadow_event(callback, run_id, *args):
    trace = _active.get()
    if trace and run_id and trace.shadow_id == run_id:
        with span("shadowWrite"):
            notify_shadow(callback, trace.directory, run_id, *args)


def _ms(ns):
    return round(ns / 1_000_000, 3)


def _write(directory, record):
    # Keep diagnostics independent of task.json. Missing telemetry is never
    # treated as a fast call. In particular this cannot affect a runner verdict.
    try:
        path = Path(directory) / "run-timing.jsonl"
        data = (json.dumps(record, ensure_ascii=True, separators=(",", ":")) + "\n").encode()
        fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NONBLOCK
                     | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
    except (OSError, ValueError, TypeError):
        pass


def _label(value):
    return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,96}", value) else None


class Notifications(queue.Queue):
    """Timestamp admission on the producer thread, before consumption can lag."""
    def __init__(self, maxsize=0):
        super().__init__(maxsize)
        self.trace = _active.get()
        self.turn = None

    def _preview(self, event, at):
        # Only preview a known current turn. The normal consumer observes
        # messages buffered before turn/start returns, using their read times.
        trace = self.trace
        if trace is None or not isinstance(event, dict):
            return
        if trace.data["transport"] == "cli":
            if event.get("type") != "item.completed":
                return
            item = event.get("item")
        else:
            if self.turn is None or event.get("method") != "item/completed":
                return
            params = event.get("params") or {}
            if (params.get("threadId"), params.get("turnId")) != self.turn:
                return
            item = params.get("item")
        if _is_reply(item):
            trace.mark_reply(item, at)

    def put(self, item, block=True, timeout=None):
        at = time.monotonic_ns()
        notify_shadow(self._preview, item, at)
        super().put((at, item), block, timeout)

    def put_received(self, item, received_ns, *, timeout=None):
        notify_shadow(self._preview, item, received_ns)
        super().put((received_ns, item), timeout=timeout)

    def _put(self, pair):
        super()._put((*pair, time.monotonic_ns(), self._qsize() + 1))

    def _get(self):
        self.received, item, self.queued, self.depth = super()._get()
        return item


def _is_reply(item):
    return (isinstance(item, dict) and item.get("type") in ("agent_message", "agentMessage")
            and item.get("phase") != "commentary" and isinstance(item.get("text"), str) and bool(item["text"].strip()))


class Trace:
    def __init__(self, transport):
        self.start = time.monotonic_ns()
        self.cpu_start = time.thread_time_ns()
        self.lock = threading.Lock()
        self.messages = {}
        self.preview_ns = None
        self.directory = None
        self.reply_ns = None
        self.edge = None
        self.shadow_id = None
        self.receipt = None
        self.persisted = None
        self.checkpoint = None
        self.data = {"v": 1, "kind": "run", "transport": transport, "startUnixMs": time.time_ns() // 1000000,
                     "events": 0, "spans": {}, "points": {}, "snapshots": {}}

    def mark_reply(self, item, at):
        # Never retain raw text. A duplicate including a delayed replay of
        # an earlier item cannot advance the clock. Conflicting IDs are unsafe.
        body = hashlib.sha256(item["text"].encode(errors="replace")).digest()
        key = item.get("id")
        key = key if isinstance(key, str) and key else body
        with self.lock:
            if key in self.messages:
                timestamp, original = self.messages[key]
                if original != body:
                    self.data["replyConflict"] = True
                return timestamp == at
            self.messages[key] = at, body
            if self.preview_ns is None or at > self.preview_ns:
                self.preview_ns = at
                self.data["tailSpansMs"] = {}
            _write(self.directory, {"v": 1, "kind": "reply", "runId": self.data.get("runId"),
                                    "replyReceivedUnixMs": self.data["startUnixMs"] + _ms(at - self.start)})
        return True

    def point(self, name, at=None):
        now = at if at is not None else time.monotonic_ns()
        self.data["points"][name] = _ms(now - self.start)
        if name == "lastReplyReceived":
            self.reply_ns = now
        if name in {"turnAccepted", "processSpawned"}:
            last_reply = (_job.get() or {}).get("reply")
            self.data["previousReplyToLaunchMs"] = _ms(now - last_reply) if last_reply is not None else None

    def sample(self, name, ns, *, ended=None):
        with self.lock:
            self._sample(name, ns)
            # Only the part of observed work overlapping the final reply
            # belongs to the tail. Nested and parallel spans are not additive.
            if ended and self.preview_ns and ended > self.preview_ns:
                overlap = min(ns, ended - self.preview_ns)
                totals = self.data["tailSpansMs"]
                totals[name] = round(totals.get(name, 0) + _ms(overlap), 3)

    def _sample(self, name, ns):
        row = self.data["spans"].setdefault(name, {"count": 0, "totalMs": 0, "maxMs": 0})
        row["count"] += 1
        row["totalMs"] = round(row["totalMs"] + _ms(ns), 3)
        row["maxMs"] = max(row["maxMs"], _ms(ns))
        if self.edge is not None and name in ("observeEvent", "checkpointLockWait", "eventLockWait", "eventSave"):
            self.edge[name + "Ms"] = _ms(ns)
            if name == "eventSave":
                self.edge = None

    def emit_output(self, path=None):
        if self.receipt is not None:
            original, metadata = self.receipt
            self.receipt = None
            notify_shadow(shadow.output, self.directory, self.shadow_id, path or original, **metadata)

    def close(self, outcome):
        if self.directory is None:
            return
        # CLI may save completion twice, or fail after saving an initial result.
        # Emit once, after persistence. An unwind without a saved terminal state
        # is never evidence that the controller accepted the result.
        if self.shadow_id:
            self.emit_output()
            status = self.persisted or "interrupted"
            if status == "completed" and outcome != "returned":
                status = "interrupted"
            notify_shadow(shadow.finish, self.directory, self.shadow_id, status,
                          checkpoint=self.checkpoint if self.persisted else None)
        self.point("runnerReturned")
        points = self.data["points"]
        self.data.update(outcome=outcome, localTailMs=None, workerCpuMs=_ms(time.thread_time_ns() - self.cpu_start),
                         returnedUnixMs=time.time_ns() // 1000000)
        if "lastReplyReceived" in points:
            self.data["localTailMs"] = round(points["runnerReturned"] - points["lastReplyReceived"], 3)
        _write(self.directory, self.data)
        job = _job.get()
        if job is not None:
            job["last"] = self.data["runId"]
            job["reply"] = self.reply_ns
            job["pending"] = self if self.shadow_id and self.persisted else None
            job.pop("saved", None)


def monitored(transport):
    def decorate(fn):
        @functools.wraps(fn)
        def run(*args, **kwargs):
            trace = Trace(transport)
            with shadow.recording():
                token = _active.set(trace)
                outcome = "error"
                try:
                    value = fn(*args, **kwargs)
                    outcome = "returned"
                    if trace.shadow_id and isinstance(value, tuple) and value and isinstance(value[0], dict):
                        notify_shadow(shadow.validated, trace.directory, trace.shadow_id, value[0])
                    return value
                finally:
                    _active.reset(token)
                    trace.close(trace.data.get("terminal", outcome) if outcome == "error" else outcome)
        return run
    return decorate


def bind(directory, run_id, stage, task, *, project=None):
    trace = _active.get()
    if trace is None:
        return
    trace.directory = directory
    active = (task.get("runtimeObservability") or {}).get("active") or {}
    job = _job.get() or {}
    if job and job.get("directory") == directory and job["id"] == active.get("id"):
        _confirm(job, "next_call", run_id)
    trace.data.update(runId=_label(run_id), stage=_label(stage), jobId=_label(active.get("id") or job.get("id")),
                      previousRunInJob=job.get("last"),
                      queueMs=None if job.get("last") else (active.get("segments") or {}).get("queue_wait_ms"),
                      providerEndUnixMs=None)
    trace.point("admitted")
    trace.data["shadowExpected"] = bool(project and task.get("id") and run_id
                                        and os.environ.get("PROJECT_FLOW_SHADOW", "1") != "0")
    _write(directory, {k: trace.data[k] for k in ("v", "runId", "jobId", "transport", "stage", "startUnixMs")} |
           {"kind": "admitted", "shadowExpected": trace.data["shadowExpected"]})
    if trace.data["shadowExpected"]:
        trace.shadow_id = run_id
        notify_shadow(shadow.begin, directory, project, task["id"], run_id, trace.data["jobId"],
                      trace.data["transport"], stage)


def capture_checkpoint(run_id, execution):
    """Copy only immutable command fields while the controller owns its lock."""
    trace = _active.get()
    if trace is None or trace.shadow_id != run_id:
        return
    try:
        row = next(item for item in execution["runCheckpoints"].values() if item.get("runId") == run_id)
        record = {k: row[k] for k in ("version", "runId", "stage", "status", "omittedCommands") if k in row}
        keys = ("runId", "eventId", "command", "exitCode", "outputDigest", "freshness")
        record["commands"] = [{k: item[k] for k in keys if k in item} for item in row["commands"]]
        trace.checkpoint = record
    except (KeyError, TypeError, AttributeError, StopIteration):
        trace.checkpoint = None


def persisted(run_id, status):
    trace = _active.get()
    if trace and trace.shadow_id == run_id and status in {"completed", "cancelled", "failed", "interrupted"}:
        trace.persisted = status


def terminal(run_id, status):
    trace = _active.get()
    if trace and trace.data.get("runId") == run_id and status in {"cancelled", "failed", "interrupted"}:
        trace.data["terminal"] = status


def point(name, at=None):
    trace = _active.get()
    if trace:
        trace.point(name, at)


def output_file(path, **receipt):
    trace = _active.get()
    if trace:
        if receipt and trace.shadow_id:
            trace.receipt = path, receipt
        try:
            trace.data["outputMtimeUnixMs"] = path.stat().st_mtime_ns // 1000000
        except OSError:
            trace.data["outputMtimeUnixMs"] = None
        trace.point("outputObserved")


def emit_output(path=None):
    trace = _active.get()
    if trace:
        trace.emit_output(path)


def snapshot(phase, result):
    trace = _active.get()
    if trace:
        trace.data["snapshots"][phase] = {k: _label(result.get(k))
            for k in ("status", "snapshot_id", "content_id", "base", "reason")}


@contextlib.contextmanager
def span(name):
    trace = _active.get()
    if trace is None:
        yield
        return
    start = time.monotonic_ns()
    try:
        yield
    finally:
        end = time.monotonic_ns()
        trace.sample(name, end - start, ended=end)


def received(event, received_ns=None, *, queued_ns=None, queue_depth=0):
    trace = _active.get()
    if trace is None:
        return
    now = time.monotonic_ns()
    at = now if received_ns is None else received_ns
    queued = queued_ns if queued_ns is not None and at <= queued_ns <= now else now
    if received_ns is not None:
        if trace.data["transport"] == "app-server":
            trace.sample("notificationQueue", now - at)
        trace.sample("lineDecode", queued - at)
        if queued_ns is not None:
            trace.sample("ingressQueue", now - queued)
            trace.data["peakQueueDepth"] = max(trace.data.get("peakQueueDepth", 0), queue_depth)
    if not trace.data["events"]:
        trace.point("firstEvent", at)
    trace.data["events"] += 1
    trace.point("lastEvent", at)
    params = event.get("params") if isinstance(event.get("params"), dict) else {}
    kind = event.get("type") or event.get("method")
    if kind in ("turn.started", "turn/started") and "turnStarted" not in trace.data["points"]:
        trace.point("turnStarted", at)
    item = event.get("item") or params.get("item") or {}
    trace.edge = None
    if (kind in ("item.started", "item.completed", "item/started", "item/completed")
            and isinstance(item, dict) and item.get("type") in ("command_execution", "commandExecution")):
        edges = trace.data.setdefault("commandEdges", [])
        if len(edges) < 2000:
            key = item.get("id")
            code = item.get("exit_code", item.get("exitCode"))
            trace.edge = {"seq": trace.data["events"], "event": kind, "receivedMs": _ms(at - trace.start),
                          "itemDigest": hashlib.sha256(key.encode(errors="replace")).hexdigest()
                          if isinstance(key, str) and key else None,
                          "exitCode": code if type(code) is int else None}
            edges.append(trace.edge)
        else:
            trace.data["omittedEdges"] = trace.data.get("omittedEdges", 0) + 1
    if (kind in ("item/agentMessage/delta", "item.agent_message.delta")
            and "firstText" not in trace.data["points"]):
        trace.point("firstText", at)
    if kind in ("item.completed", "item/completed") and _is_reply(item):
        if not trace.mark_reply(item, at):
            return
        trace.point("lastReplyReceived", at)
        trace.point("replyProcessing", now)
        trace.data.update(replyQueueMs=_ms(now - queued), replyDecodeMs=_ms(queued - at),
                          replyReceivedUnixMs=trace.data["startUnixMs"] + _ms(at - trace.start))
        end = item.get("completedAtMs", item.get("completed_at_ms"))
        trace.data["providerReplyUnixMs"] = end if type(end) is int and 10**12 <= end < 10**13 else None
    if kind in ("turn.completed", "turn/completed", "turn.failed"):
        trace.point("turnEndReceived", at)
        # Only trust explicitly labelled millisecond timestamps. Local pipe
        # receipt and file mtime must not stand in for a provider-side clock.
        turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
        end = turn.get("completedAtMs", event.get("completed_at_ms"))
        if type(end) is int and 10**12 <= end < 10**13:
            trace.data["providerEndUnixMs"] = end


@contextlib.contextmanager
def job(directory, identity):
    token = _job.set({"id": identity, "directory": directory, "last": None})
    try:
        yield
    finally:
        _job.reset(token)


def state_saved(task):
    """After successful task replacement, under LOCK. Copy only the decision
    boundary for this job, never arbitrary intermediate saves or another task.
    The actual journal write runs after releasing the controller lock.
    """
    point("stateSaved")
    current = _job.get()
    previous = (current or {}).get("pending")
    if not previous:
        return
    try:
        state = task["runtimeObservability"]
        if task["id"] != Path(current["directory"]).name:
            return
        active = state.get("active")
        record = active or state["history"][-1]
        ids = record["runIds"]
        if record["id"] != current["id"] or previous.data["jobId"] != record["id"]:
            return
        if active:
            if len(ids) < 2 or ids[-2] != previous.shadow_id:
                return
            status, successor = "next_call", ids[-1]
        else:
            if ids[-1] != previous.shadow_id:
                return
            status, successor = record["state"], None
        saved = next(r for r in reversed(task["knowledgeUsage"]["runs"]) if r["id"] == previous.shadow_id)
        if saved["status"] != previous.persisted:
            return
        execution = task.get("execution") or {}
        recovery = execution.get("automaticRecovery") or {}
        now = time.monotonic_ns()
        current["saved"] = (status, successor, {
            "job": _label(record["id"]), "run": previous.shadow_id, "terminal": previous.persisted,
            "status": _label(status), "next": _label(successor), "stage": _label(task.get("stage")),
            "execution": _label(execution.get("status")), "review": _label(execution.get("reviewStatus")),
            "recovery": _label(recovery.get("status")), "savedUnixMs": time.time_ns() // 1000000,
            "clockNs": now, "replyToDecisionMs": _ms(now - previous.reply_ns) if previous.reply_ns else None})
    except (AttributeError, IndexError, KeyError, TypeError, StopIteration, ValueError):
        # Missing or stale evidence must not prevent the original save.
        current.pop("saved", None)


def _confirm(current, status, successor=None):
    previous = current.get("pending")
    saved = current.get("saved")
    if previous and saved and saved[:2] == (status, successor):
        current.pop("pending", None)
        notify_shadow(shadow.decision, previous.directory, previous.shadow_id, saved[2])


def job_saved(status):
    current = _job.get()
    if current and current["last"]:
        _confirm(current, status)
        last = current.get("reply")
        _write(current["directory"], {"v": 1, "kind": "jobSaved", "jobId": current["id"],
               "lastRunId": current["last"], "status": status, "atUnixMs": time.time_ns() // 1000000,
               "replyToJobSavedMs": _ms(time.monotonic_ns() - last) if last is not None else None})


def _distribution(values):
    samples = sorted(x for x in values if type(x) in (int, float) and math.isfinite(x) and x >= 0)
    return {"count": len(samples), "missing": len(values) - len(samples),
            "medianMs": statistics.median(samples) if samples else None,
            "p95Ms": samples[math.ceil(len(samples) * .95) - 1] if samples else None,
            "maxMs": samples[-1] if samples else None}


def summarize(lines):
    """Group by transport and outcome. Never convert missing data to a zero."""
    admitted, completed, saved, groups = set(), set(), {}, {}
    invalid = 0
    for line in lines:
        try:
            row = json.loads(line)
            if (not isinstance(row, dict) or row.get("v") != 1
                    or not _label(row.get("lastRunId" if row.get("kind") == "jobSaved" else "runId"))):
                raise ValueError
            if row["kind"] == "admitted":
                admitted.add(row["runId"])
            elif row["kind"] == "reply":
                continue
            elif row["kind"] == "jobSaved":
                saved[row["lastRunId"]] = row.get("replyToJobSavedMs")
            elif row["kind"] == "run" and isinstance(row.get("points"), dict):
                group = (row["transport"], row["outcome"])
                if row["runId"] in completed or not all(isinstance(x, str) for x in group):
                    raise ValueError
                completed.add(row["runId"])
                groups.setdefault(group, []).append(row)
            else:
                raise ValueError
        except (TypeError, KeyError, ValueError):
            invalid += 1
    results = []
    followed = {r["previousRunInJob"] for rows in groups.values() for r in rows
                if _label(r.get("previousRunInJob"))}
    finals = {r["runId"] for rows in groups.values() for r in rows
              if r.get("jobId") and r["runId"] not in followed}
    for (transport, outcome), rows in sorted(groups.items()):
        results.append({
            "transport": transport, "outcome": outcome, "runs": len(rows),
            "queue": _distribution([r.get("queueMs") for r in rows if not r.get("previousRunInJob")]),
            "toReply": _distribution([r["points"].get("lastReplyReceived") for r in rows]),
            "replyToRunnerReturn": _distribution([r.get("localTailMs") for r in rows]),
            "previousReplyToLaunch": _distribution([r.get("previousReplyToLaunchMs") for r in rows
                                                     if r.get("previousRunInJob")]),
            "replyToJobSaved": _distribution([saved.get(r["runId"]) for r in rows if r["runId"] in finals]),
            "missingProviderEnd": sum(r.get("providerEndUnixMs") is None for r in rows),
        })
    return {"groups": results, "unfinished": sorted(admitted - completed),
            "unconfirmedJobSave": sorted(finals - saved.keys()), "invalidLines": invalid}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Summarize one task's local runner timings.")
    parser.add_argument("timing", type=Path, help="path to run-timing.jsonl")
    with parser.parse_args().timing.open(encoding="utf-8") as stream:
        print(json.dumps(summarize(stream), indent=2))
