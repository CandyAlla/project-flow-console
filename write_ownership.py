"""Attribute writes separately from merely observing a changed worktree.

The controller owns locking, process/attempt lifecycle checks and persistence.
Completed, schema-validated reports may declare their write scope. Interrupted
or invalid reports need explicit tool write receipts; a time-window delta alone
never grants staging rights. No function here writes a worktree file.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

VERSION = 1


def _strings(value):
    return list(dict.fromkeys(x for x in value if isinstance(x, str) and x)) if isinstance(value, list) else []


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def relative_path(value, root):
    """Reject traversal and symlinks, including deleted targets below symlinks."""
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
        return None
    directory = Path(root).resolve()
    raw = Path(value)
    if ".." in raw.parts:
        return None
    try:
        relative = raw.relative_to(directory) if raw.is_absolute() else raw
        if not relative.parts or relative.as_posix() == ".":
            return None
        current = directory
        for part in relative.parts:
            current /= part
            if current.is_symlink():
                return None
        current.resolve().relative_to(directory)
    except (OSError, ValueError):
        return None
    return relative.as_posix()


def begin(execution, attempt_id, worktree, at):
    previous = execution.get("writeOwnership")
    if isinstance(previous, dict):
        execution.setdefault("writeOwnershipHistory", []).append(copy.deepcopy(previous))
    execution["writeOwnership"] = {
        "version": VERSION, "attemptId": attempt_id, "runId": "",
        "worktree": str(Path(worktree).resolve()), "startedAt": at,
        "receipts": {}, "events": [],
    }


def start(execution, run_id, worktree, at):
    state = execution.get("writeOwnership") or {}
    directory = str(Path(worktree).resolve())
    if not state or state.get("worktree") != directory or state.get("runId"):
        begin(execution, run_id, directory, at)
        state = execution["writeOwnership"]
    state["runId"] = run_id


def completed_item(event):
    if not isinstance(event, dict):
        return None
    if event.get("type") == "item.completed":
        item = event.get("item")
    elif event.get("method") == "item/completed":
        params = event.get("params")
        item = params.get("item") if isinstance(params, dict) else None
    else:
        return None
    return item if isinstance(item, dict) else None


def write_paths(event, root):
    item = completed_item(event)
    if (not item or item.get("type") not in ("file_change", "fileChange")
            or item.get("status") not in (None, "completed", "applied", "success")):
        return []
    changes = item.get("changes")
    if not isinstance(changes, list):
        return []
    paths = []
    for change in changes:
        if not isinstance(change, dict):
            continue
        for value in (change.get("path"), change.get("move_path"),
                      (change.get("kind") or {}).get("movePath") if isinstance(change.get("kind"), dict) else None):
            path = relative_path(value, root)
            if path and path not in paths:
                paths.append(path)
    return paths


def record(execution, run_id, event, snapshot, at):
    """Record trusted runner events, independently of knowledge usage IDs.

    snapshot is read after a completed file-change event, using the controller's
    normal dirty-file fingerprint format. Commands are retained as digest/type
    receipts only: their text is not parsed to guess paths or execute anything.
    """
    state = execution.get("writeOwnership") or {}
    if not run_id or state.get("runId") != run_id:
        return False
    item = completed_item(event)
    if not item or item.get("type") not in ("file_change", "fileChange", "command_execution", "commandExecution"):
        return False
    identity = item.get("id") if isinstance(item.get("id"), str) else _hash(item)
    if any(row.get("id") == identity for row in state.get("events", [])):
        return False
    paths = write_paths(event, state["worktree"])
    code = item.get("exit_code", item.get("exitCode"))
    row = {"id": identity, "kind": item["type"], "paths": paths,
           "exitCode": code if type(code) is int else None, "at": at}
    if isinstance(item.get("command"), str):
        row["commandDigest"] = hashlib.sha256(item["command"].encode()).hexdigest()
    state["events"].append(row)
    for path in paths:
        state["receipts"][path] = {"fingerprint": snapshot.get(path), "eventId": identity, "at": at}
    return True


def reconcile(task, before, after, *, reported_files=None, attempt_id=None, at=""):
    execution = task.setdefault("execution", {})
    root = (task.get("worktree") or {}).get("path") or "."
    actual = sorted(path for path in set(before) | set(after) if before.get(path) != after.get(path))
    declared = {path for value in _strings(reported_files) if (path := relative_path(value, root))}
    state = execution.get("writeOwnership") or {}
    observed = set()
    if (state.get("runId") and state.get("worktree") == str(Path(root).resolve())
            and (attempt_id is None or state.get("attemptId") == attempt_id)):
        for path, receipt in state.get("receipts", {}).items():
            if (relative_path(path, root) == path and isinstance(receipt, dict)
                    and receipt.get("fingerprint") == after.get(path)):
                observed.add(path)
    owned = set(_strings(execution.get("taskChangedFiles")))
    mixed = set(_strings(execution.get("taskMixedChangedFiles")))
    unknown = set(_strings(execution.get("taskUnattributedChangedFiles")))
    fingerprints = dict(execution.get("taskChangedFileFingerprints") or {})
    attributed, unattributed = [], []
    for path in actual:
        safe_before = path not in before or (path in owned and fingerprints.get(path) == before.get(path))
        has_evidence = path in declared or path in observed
        if path not in mixed and safe_before and has_evidence:
            attributed.append(path)
            unknown.discard(path)
            if path in after:
                owned.add(path)
                fingerprints[path] = after[path]
            else:
                # Returning a file to clean HEAD is not an owned deletion.
                owned.discard(path)
                fingerprints.pop(path, None)
        else:
            owned.discard(path)
            fingerprints.pop(path, None)
            mixed.add(path)
            if not has_evidence:
                unknown.add(path)
                unattributed.append(path)
    execution.update(taskChangedFiles=sorted(owned), taskMixedChangedFiles=sorted(mixed),
                     taskUnattributedChangedFiles=sorted(unknown),
                     taskChangedFileFingerprints={p: fingerprints[p] for p in sorted(owned) if fingerprints.get(p)})
    observation = {"at": at, "runId": state.get("runId", ""), "attemptId": attempt_id,
                   "changedFiles": actual, "attributedChangedFiles": attributed,
                   "unattributedChangedFiles": unattributed,
                   "reportedChangedFiles": _strings(reported_files) if reported_files is not None else None}
    execution["writeOwnershipObservation"] = observation
    return observation


def legacy_empty_report_repair(task, directory, current, parse, *, at):
    """Withdraw legacy temporal-only ownership; never invent an author or pass.

    Only a narrowly proven mismatch between an immutable empty raw report and
    the controller's corresponding terminal attempt is repaired automatically.
    A changed file/report, a newer run, active work or approved/committed task
    must be handled by the normal explicit review path instead.
    """
    execution = task.get("execution") or {}
    attempt = execution.get("implementationAttempt") or {}
    run = execution.get("lastCodexRun") or {}
    if (task.get("activeJob") or task.get("archivedAt")
            or (task.get("verification") or {}).get("approved") or (task.get("git") or {}).get("committed")
            or attempt.get("status") != "completed" or attempt.get("ownershipVersion")
            or not attempt.get("id") or run.get("sessionSlot") != "execution" or not run.get("runId")
            or attempt.get("finishedAt") != run.get("finishedAt")
            or attempt.get("worktree") != (task.get("worktree") or {}).get("path")):
        return []
    before, after = attempt.get("beforeSnapshot"), attempt.get("afterSnapshot")
    if not isinstance(before, dict) or not isinstance(after, dict):
        return []
    actual = sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))
    if (not actual or sorted(_strings(attempt.get("changedFiles"))) != actual
            or sorted(_strings((execution.get("result") or {}).get("changed_files"))) != actual
            or any(not isinstance(after.get(p), str) or not re.fullmatch(r"[a-f0-9]{64}", after[p])
                   or current.get(p) != after[p]
                   or (execution.get("taskChangedFileFingerprints") or {}).get(p) != after[p]
                   or p not in _strings(execution.get("taskChangedFiles")) for p in actual)):
        return []
    try:
        source = Path(run.get("outputPath") or "")
        schema = source.with_name(source.stem + ".schema.json")
        root = Path(directory).resolve()
        if (not source.name.startswith("execution-") or source.suffix != ".json"
                or any(not p.is_absolute() or p.parent.resolve() != root or p.is_symlink()
                       or not p.is_file() or p.stat().st_size > 4_000_000 for p in (source, schema))):
            return []
        usage = next((x for x in (task.get("knowledgeUsage") or {}).get("runs", [])
                      if x.get("id") == run["runId"]), {})
        started, finished = (datetime.fromisoformat(attempt[key]) for key in ("startedAt", "finishedAt"))
        created = datetime.fromisoformat(usage.get("createdAt", ""))
        if usage.get("stage") != "execution" or usage.get("status") != "completed" or not started <= created <= finished:
            return []
        raw_text = source.read_text(encoding="utf-8")
        saved_schema = json.loads(schema.read_text(encoding="utf-8"))
        report = parse(raw_text, saved_schema)[0]
        if report.get("changed_files") != []:
            return []
    except (OSError, ValueError, TypeError, KeyError):
        return []
    # A new receipt ledger overrides this legacy, evidence-poor migration path.
    if any((x or {}).get("runId") == run["runId"] for x in
           [execution.get("writeOwnership"), *execution.get("writeOwnershipHistory", [])]):
        return []
    record = {"version": VERSION, "at": at, "attemptId": attempt["id"], "runId": run["runId"],
              "source": str(source), "sourceDigest": hashlib.sha256(raw_text.encode()).hexdigest(),
              "paths": actual, "previousFingerprints": {p: after[p] for p in actual},
              "previousReportedFiles": copy.deepcopy(execution["result"]["changed_files"]),
              "reason": "legacy_time_window_delta_outside_empty_report", "action": "quarantined_unattributed"}
    execution.setdefault("writeOwnershipRepairs", []).append(record)
    execution["taskChangedFiles"] = sorted(set(_strings(execution.get("taskChangedFiles"))) - set(actual))
    execution["taskMixedChangedFiles"] = sorted(set(_strings(execution.get("taskMixedChangedFiles"))) | set(actual))
    execution["taskUnattributedChangedFiles"] = sorted(set(_strings(execution.get("taskUnattributedChangedFiles"))) | set(actual))
    for path in actual:
        execution["taskChangedFileFingerprints"].pop(path, None)
    execution["result"]["changed_files"] = []
    attempt["ownershipVersion"] = VERSION
    attempt["unattributedChangedFiles"] = actual
    return actual
