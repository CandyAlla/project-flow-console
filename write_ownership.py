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

import approved_plan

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


def _bound_plan_contents(task, path):
    """Reconstruct only the exact controller-created Plan, never arbitrary dirty input."""
    wt = task.get("worktree") or {}
    root, branch = wt.get("path"), wt.get("branch")
    plan = task.get("plan") or {}
    if (not root or not branch or wt.get("imported") or not path or not path.endswith(".md")
            or path != (task.get("paths") or {}).get("planRelative")
            or relative_path(plan.get("finalPath"), root) != path
            or plan.get("finalPath") != str(Path(root) / path)):
        return None
    body = approved_plan.context(task).get("body")
    marker = "<!-- requirement-flow-binding -->"
    if not body or marker in body:
        return None
    try:
        file = Path(root) / path
        info = file.lstat()
        if not file.is_file() or info.st_nlink != 1 or info.st_size > 4 * 1024 * 1024:
            return None
        raw = file.read_bytes()
        text = raw.decode("utf-8")
        if text.count(marker) != 1:
            return None
        heading = (f"{marker}\n## 控制台执行绑定\n\n- 执行目录：`{root}`\n"
                   f"- 分支：`{branch}`\n- 绑定时间：`")
        section = text[text.index(marker):]
        if not section.startswith(heading):
            return None
        stamp, separator, _ = section[len(heading):].partition("`\n\n")
        if not separator or len(stamp) > 40:
            return None
        bound = datetime.fromisoformat(stamp)
        if bound.tzinfo is None or not any(
                event.get("kind") == "ok" and event.get("message") == f"Worktree 已创建并绑定 Plan：{root}"
                and datetime.fromisoformat(event["time"]) >= bound for event in task.get("events", [])):
            return None
        initial = body.rstrip() + "\n\n" + heading + stamp + separator
        if not text.startswith(initial):
            return None
        mode = str(info.st_mode).encode("ascii")
        return {"origin": hashlib.sha256(mode + initial.encode()).hexdigest(),
                "fingerprint": hashlib.sha256(mode + raw).hexdigest(),
                "notes": range(initial.count("\n") + 1, text.count("\n") + 1 + int(not text.endswith("\n")))}
    except (ValueError, OSError, KeyError, TypeError):
        return None


def _bound_plan_origin(task, path):
    return (_bound_plan_contents(task, path) or {}).get("origin")


def bound_plan_note_lines(task, snapshot):
    """Return the one-based notes range only for an intact, attributed binding."""
    e = task["execution"]
    path = (task.get("paths") or {}).get("planRelative")
    receipt = e.get("boundPlanReceipt")
    if (not isinstance(path, str) or not isinstance(receipt, dict) or receipt.get("path") != path
            or not receipt.get("attemptId") or not snapshot.get(path)
            or any(path in (e.get(key) or []) for key in
                   ("taskChangedFiles", "taskMixedChangedFiles", "taskUnattributedChangedFiles"))):
        return None
    contents = _bound_plan_contents(task, path)
    if (not contents or receipt.get("origin") != contents["origin"]
            or receipt.get("fingerprint") != contents["fingerprint"] or snapshot[path] != contents["fingerprint"]):
        return None
    # The attempt ledger is bounded. New receipts retain the verified input
    # fingerprint too, so prior rounds need not stay in the ledger forever.
    previous = contents["origin"]
    for row in [*e.get("implementationAttemptHistory", []), e.get("implementationAttempt") or {}]:
        if row.get("id") == receipt["attemptId"]:
            if (row.get("worktree") == task["worktree"]["path"] and row.get("ownershipVersion") == VERSION
                    and row.get("status") in ("completed", "interrupted")
                    and (row.get("beforeSnapshot") or {}).get(path) == receipt.get("beforeFingerprint", previous)
                    and (row.get("afterSnapshot") or {}).get(path) == snapshot[path]
                    and path in (row.get("changedFiles") or []) and path not in (row.get("unattributedChangedFiles") or [])):
                return contents["notes"]
            return None
        previous = (row.get("afterSnapshot") or {}).get(path)
    return None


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
        if (path == (task.get("paths") or {}).get("planRelative") and path in before and path in after
                and has_evidence and path not in mixed | unknown | owned):
            prior = execution.get("boundPlanReceipt") or {}
            origin = _bound_plan_origin(task, path)
            if origin and (before[path] == origin if not prior else
                           prior.get("path") == path and prior.get("origin") == origin
                           and prior.get("fingerprint") == before[path]):
                # Execution notes are controller artifacts, not stageable source.
                execution["boundPlanReceipt"] = {"path": path, "origin": origin, "fingerprint": after[path],
                                                 "beforeFingerprint": before[path],
                                                 "attemptId": attempt_id, "at": at}
                attributed.append(path)
                continue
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


def adopt_interrupted_candidate(task, current_snapshot, paths, expected_snapshot, *, at, note, evidence):
    """Explicitly adopt reviewed current bytes; never reconstruct a lost author.

    The caller supplies user authorization and a freshly observed full snapshot
    under its task lock. An interrupted writer and a later completed execution
    are eligibility evidence only. This does not alter any check, Review,
    acceptance, commit, or writer receipt, and never writes worktree files.
    """
    execution = task.get("execution")
    if not isinstance(execution, dict):
        raise ValueError("任务缺少可核对的执行记录。")
    if (task.get("activeJob") or task.get("jobState") in {"queued", "running"}
            or task.get("archivedAt") or (task.get("verification") or {}).get("approved")
            or (task.get("git") or {}).get("committed")
            or (task.get("deviceAcceptance") or {}).get("status") in {"queued", "running"}):
        raise ValueError("采用中断候选要求任务空闲、未归档、未批准验收且未提交。")
    if (task.get("stage") != "execute" or (task.get("plan") or {}).get("approved") is not True
            or execution.get("status") not in {"needs_attention", "partial", "error", "interrupted"}):
        raise ValueError("当前任务不属于已批准范围内可恢复的执行中断。")
    if not all(isinstance(value, str) and value.strip() for value in (at, note, evidence)):
        raise ValueError("采用候选需要时间、用户授权说明和当前候选审查依据。")
    root = (task.get("worktree") or {}).get("path")
    if not isinstance(root, str) or not root or not Path(root).is_absolute():
        raise ValueError("任务缺少有效的 Worktree 路径。")
    root = str(Path(root).resolve())
    if (not isinstance(current_snapshot, dict) or not isinstance(expected_snapshot, dict)
            or current_snapshot != expected_snapshot):
        raise ValueError("工作区完整指纹已变化，请重新核对候选后再采用。")
    if (not isinstance(paths, list) or not paths
            or any(not isinstance(path, str) for path in paths) or len(paths) != len(set(paths))):
        raise ValueError("采用范围必须是非空、无重复的文件路径列表。")
    mixed = set(_strings(execution.get("taskMixedChangedFiles")))
    unknown = set(_strings(execution.get("taskUnattributedChangedFiles")))
    for path in paths:
        if relative_path(path, root) != path or path not in mixed & unknown:
            raise ValueError("只能显式采用当前待核实的安全混合路径：" + path)
        if not isinstance(current_snapshot.get(path), str) or not re.fullmatch(r"[a-f0-9]{64}", current_snapshot[path]):
            raise ValueError("候选文件缺少当前有效内容指纹：" + path)

    def stamp(value):
        value = datetime.fromisoformat(value)
        if value.tzinfo is None:
            raise ValueError("时间缺少时区")
        return value

    runs = (task.get("knowledgeUsage") or {}).get("runs")
    history = execution.get("writeOwnershipHistory", [])
    adoptions = execution.get("writeOwnershipAdoptions", [])
    if not isinstance(runs, list) or not isinstance(history, list) or not isinstance(adoptions, list):
        raise ValueError("任务执行历史或候选采用记录不完整。")
    states = [execution.get("writeOwnership"), *history]
    candidates = []
    try:
        adopted_at = stamp(at)
        for state in states:
            if (not isinstance(state, dict) or state.get("version") != VERSION
                    or state.get("worktree") != root or not state.get("attemptId") or not state.get("runId")):
                continue
            matches = [run for run in runs if isinstance(run, dict) and run.get("id") == state["runId"]]
            if len(matches) != 1:
                continue
            interrupted = matches[0]
            if (interrupted.get("stage") != "execution" or interrupted.get("cwd") != root
                    or interrupted.get("status") not in {"failed", "cancelled"}
                    or interrupted.get("outputApplied") is not False
                    or not re.search(r"timeout|timed?\s*out|达到.{0,60}上限|中断|已停止",
                                     str(interrupted.get("error") or ""), re.I)):
                continue
            started = stamp(interrupted["createdAt"])
            finished = stamp(interrupted["updatedAt"])
            if not started <= finished <= adopted_at:
                continue
            for completed in runs:
                if (not isinstance(completed, dict) or completed.get("stage") != "execution"
                        or completed.get("cwd") != root or completed.get("status") != "completed"
                        or completed.get("outputApplied") is not True or not completed.get("id")
                        or sum(isinstance(run, dict) and run.get("id") == completed["id"] for run in runs) != 1):
                    continue
                completed_start = stamp(completed["createdAt"])
                completed_end = stamp(completed["updatedAt"])
                if finished <= completed_start <= completed_end <= adopted_at:
                    candidates.append((completed_end, finished, interrupted["id"], completed["id"]))
    except (TypeError, ValueError, KeyError) as exc:
        raise ValueError("执行历史时间无效，无法确认中断后的完成轮次。") from exc
    if not candidates:
        raise ValueError("未找到同一 Worktree 的中断执行及其后已采用结果的完成轮次。")
    _, _, interrupted_id, completed_id = max(candidates)
    owned = set(_strings(execution.get("taskChangedFiles")))
    fingerprints = execution.get("taskChangedFileFingerprints", {})
    if not isinstance(fingerprints, dict):
        raise ValueError("任务归属指纹记录无效。")
    selected = set(paths)
    record = {
        "version": VERSION, "kind": "explicit_interrupted_candidate_adoption", "at": at,
        "worktree": root, "paths": sorted(selected),
        "fingerprints": {path: current_snapshot[path] for path in sorted(selected)},
        "snapshotDigest": _hash(current_snapshot), "interruptedRunId": interrupted_id,
        "completedRunId": completed_id, "note": note.strip(), "evidence": evidence.strip(),
        "previous": {name: copy.deepcopy(execution.get(name)) for name in (
            "taskChangedFiles", "taskMixedChangedFiles", "taskUnattributedChangedFiles", "taskChangedFileFingerprints")},
    }
    # All validation precedes mutation. This is a new adoption record, never a
    # manufactured fileChange receipt or a change to the original result.
    execution.update(
        taskChangedFiles=sorted(owned | selected),
        taskMixedChangedFiles=sorted(mixed - selected),
        taskUnattributedChangedFiles=sorted(unknown - selected),
        taskChangedFileFingerprints={**fingerprints, **record["fingerprints"]},
        writeOwnershipAdoptions=[*adoptions, copy.deepcopy(record)],
    )
    return record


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
