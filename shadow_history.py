"""Read a frozen weekly study and join it to archived tasks without running anything.

The original comparison is an independent baseline, never the source of a
receipt verdict or a rejection. Only hashes of user-authored items leave here.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections import Counter, defaultdict
from pathlib import Path


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _digest(value) -> str:
    return _sha(json.dumps(value, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":")).encode())


def _label(value) -> str:
    return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value) else ""


def _file(root: Path, *parts: str) -> Path:
    path = root
    for part in parts:
        if not isinstance(part, str) or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", part):
            raise ValueError("unsafe_path")
        path = path / part
        if path.is_symlink():
            raise ValueError("unsafe_path")
    if not path.is_file():
        raise ValueError("missing_file")
    return path


def _read(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("invalid_history_file")
        raw = source.read(before.st_size + 1)
        after = path.lstat()
        if (not os.path.samestat(before, after) or before.st_mtime_ns != after.st_mtime_ns
                or len(raw) != before.st_size or len(raw) != after.st_size):
            raise ValueError("history_changed_during_read")
    return raw


def _json(raw: bytes, kind=dict):
    value = json.loads(raw)
    if not isinstance(value, kind):
        raise ValueError("invalid_shape")
    return value


def _index(rows, field="id"):
    index = {}
    for row in rows:
        key = row[field]
        if not key or key in index:
            raise ValueError("ambiguous_history_index")
        index[key] = row
    return index


def _commands(rows, ids):
    # ord is local to the call. The study does not contain command bodies
    # or the event IDs needed to link individual checkpoint commands.
    grouped, seen = defaultdict(list), set()
    for row in rows:
        call, ordinal = row["id"], row["ord"]
        if call not in ids or type(ordinal) is not int or (call, ordinal) in seen:
            raise ValueError("invalid_command_identity")
        seen.add((call, ordinal))
        start, end, code, status = row["b"], row["f"], row["exit"], row["status"]
        if (type(start) is not int or type(end) is not int or not 0 <= start <= end
                or (code is not None and type(code) is not int)
                or status not in {"completed", "failed", "cancelled"}):
            raise ValueError("invalid_command_record")
        grouped[call].append({
            "id": str(ordinal), "start": start, "end": end, "exit": code, "status": status,
            "redacted_digest": _digest(row),
        })
    return grouped


def _archive(path: Path, task_id: str) -> dict:
    task = _json(_read(_file(path, task_id, "task.json")))
    if task["id"] != task_id:
        raise ValueError("wrong_task")
    runs = _index(task["knowledgeUsage"]["runs"])
    jobs = defaultdict(list)
    for job in task["runtimeObservability"]["history"]:
        for run_id in job["runIds"]:
            jobs[run_id].append((_label(job["id"]), _label(job["state"])))

    execution = task.get("execution") or {}
    checkpoints = execution.get("runCheckpointHistory", []) + list(
        execution.get("runCheckpoints", {}).values())
    dispatches = list(execution.get("blockerRecheckHistory", []))
    if execution.get("blockerRecheck"):
        dispatches.append(execution["blockerRecheck"])
    diagnostics = [*execution.get("recheckDiagnosticsHistory", []),
                   execution.get("recheckDiagnostics")]
    # A rejection attached to an older dispatch can refer to a different
    # run (e.g. a rejected Review). Use the rejection's own nested run ID.
    diagnostics.extend(row.get("rejection") for row in dispatches)
    rejected = {row["run"]["runId"] for row in diagnostics
                if row and row.get("status") == "rejected"}
    dispatch = {}
    for row in dispatches:
        run_id = row["run"]["runId"]
        if not run_id or run_id in dispatch:
            raise ValueError("ambiguous_dispatch")
        dispatch[run_id] = [
            {
                "index": entry["index"], "status": _label(entry["status"]),
                "disposition": _label(entry["disposition"]), "code": _label(entry["code"]),
                "identity": _digest([entry["check_id"], entry["scope"]]),
            }
            for entry in row.get("verificationAdoptionDiagnostics", [])
        ]
    return {
        "runs": {_sha(run_id.encode()): run for run_id, run in runs.items()},
        "jobs": jobs, "checkpoints": _index(checkpoints, "runId"),
        "rejected": rejected, "dispatch": dispatch,
    }


def _apply_archive(row, archive, timeline, sample, baseline):
    issues = row["issues"]
    run = archive["runs"].get(sample["run"])
    if not run:
        issues.append("missing_run")
        return
    run_id = row["run"] = _label(run["id"])
    if (not run_id or not run_id.startswith(timeline["run"])
            or run.get("stage") != row["stage"] or run.get("transport") != row["transport"]
            or run.get("status") != row["status"] or run.get("outputApplied") != sample["applied"]):
        issues.append("archive_run_mismatch")
    jobs = archive["jobs"].get(run_id, [])
    if len(jobs) == 1 and jobs[0][0]:
        row["job"], row["job_status"] = jobs[0]
    else:
        issues.append("missing_or_ambiguous_job")
    row["rejected"] = run_id in archive["rejected"]
    row["adoptions"] = archive["dispatch"].get(run_id, [])
    if (run_id in archive["dispatch"]) != baseline["adoption_record"]:
        issues.append("dispatch_mismatch")
    checkpoint = archive["checkpoints"].get(run_id)
    if checkpoint:
        row["checkpoint"] = True
        row["checkpoint_count"] = len(checkpoint["commands"])
        row["checkpoint_digest"] = _digest(checkpoint)
        stage = "blockerRecheck" if row["stage"] == "blocker-recheck" else row["stage"]
        if checkpoint.get("stage") != stage or checkpoint.get("status") != row["status"]:
            issues.append("checkpoint_identity_mismatch")
    if (row["checkpoint"] != baseline["detail_preserved"]
            or row["checkpoint_count"] != baseline["cp_count"]):
        issues.append("checkpoint_mismatch")


def _receipt(row, tasks, name, fields):
    if not name.endswith(".json") or name == "task.json":
        raise ValueError("unsafe_receipt")
    path = _file(tasks, row["task"], name)
    raw = _read(path)
    row["receipt"] = str(path)
    if _sha(raw) != row["receipt_sha256"]:
        row["issues"].append("receipt_hash_mismatch")
        return
    if not raw and row["status"] == "cancelled":
        row["reported_decision"] = "cancelled"
        return
    body = _json(raw)
    for key, count in fields.items():
        items = body.get(key, [])
        # Older blocker reports used null when only checks were supplied.
        if key == "verification" and items is None and count == 0:
            continue
        if not isinstance(items, list) or len(items) != count:
            row["issues"].append("receipt_field_mismatch")
            return
    row["findings"] = [_digest(x) for x in body.get("findings", [])]
    row["resolutions"] = [_digest(x) for x in body.get("finding_resolutions", [])]
    verification = body.get("verification", [])
    for adoption in row["adoptions"]:
        pos = adoption["index"]
        if (type(pos) is not int or not 0 <= pos < len(verification)
                or adoption["status"] != verification[pos].get("status")
                or adoption["identity"] != _digest([verification[pos].get("check_id"),
                                                    verification[pos].get("scope")])):
            row["issues"].append("adoption_identity_mismatch")
            break
    result = body.get("verdict") or body.get("outcome")
    if result:
        row["reported_decision"] = _label(result) or "unknown"
    elif isinstance(body.get("can_continue"), bool):
        row["reported_decision"] = "can_continue" if body["can_continue"] else "hold"
    else:
        row["reported_decision"] = "record"


def load_history(study: Path, tasks: Path) -> list[dict]:
    """Return the frozen cohort in study order, without exposing receipt bodies.

    Missing or ambiguous ledgers fail the entire import. Archive and receipt
    gaps remain visible on their original rows. No later runs are added.
    """
    study, tasks = Path(study).resolve(), Path(tasks).resolve()
    date = study.name.removeprefix("WeeklyCallStudy-")
    protocol_raw = _read(_file(study, "event-replay", "protocol.json"))
    comparison_raw = _read(_file(study, "event-replay", "comparison.json"))
    protocol, comparison = _json(protocol_raw), _json(comparison_raw)
    handoff = _json(_read(_file(study, "handoff-replay", "protocol.json")))["source"]
    if comparison["protocol_sha"] != _sha(protocol_raw):
        raise ValueError("protocol_hash_mismatch")
    for name, raw in (("protocol", protocol_raw), ("comparison", comparison_raw)):
        if handoff.get(f"Diagnostics/{study.name}/event-replay/{name}.json") != _sha(raw):
            raise ValueError("handoff_hash_mismatch")

    def source(folder, name, kind=list):
        raw = _read(_file(study.parent, folder, name))
        if protocol["sources"].get(f"Diagnostics/{folder}/{name}") != _sha(raw):
            raise ValueError("history_source_hash_mismatch")
        return _json(raw, kind)

    samples, baselines = protocol["sample"], comparison["runs"]
    runs = _index(source(study.name, "runs.json"))
    events = _index(source(f"WeeklyCounterfactual-{date}", "events.json"))
    timeline = source(f"WeeklyReplay-{date}", "timeline.json", dict)["tasks"]
    if not samples or not (samples.keys() == runs.keys() == events.keys() == baselines.keys()):
        raise ValueError("inconsistent_history_cohort")
    commands = _commands(source(study.name, "commands.json"), samples)
    by_task = defaultdict(list)
    for key in samples:
        by_task[events[key]["task"]].append(key)

    result = {}
    for prefix, keys in by_task.items():
        task = timeline[prefix]
        task_id = _label(task["id"])
        traces = _index(task["runs"], "receipt")
        if not task_id or not task_id.startswith(prefix):
            raise ValueError("invalid_task_identity")
        try:
            archive = _archive(tasks, task_id)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            archive = None
        for key in keys:
            run, event = runs[key], events[key]
            sample, reference = samples[key], baselines[key]
            trace = traces[run["receipt"]]
            items = commands[key]
            issues = []
            if (run["receipt"] != event["receipt"]
                    or not run["stage"] == trace["stage"] == event["stage"]
                    or not run["status"] == trace["state"] == event["status"] == sample["terminal"]
                    or run["transport"] != reference["transport"]
                    or not run["ms"] == trace["ms"] == event["ms"] == reference["ms"]
                    or sample["items"] != reference["fields"]):
                issues.append("run_ledger_mismatch")
            hashes = {sample["receipt"]}
            if sample["receipt"] == _sha(b"") and sample["terminal"] == "cancelled":
                hashes.add(None)
            if event.get("hash") not in hashes or trace.get("sha256") not in hashes:
                issues.append("receipt_ledger_mismatch")
            failed = sum(c["status"] == "failed" for c in items)
            if (not len(items) == run["cmds"] == sample["cmd"] == reference["commands"]
                    or not failed == run["failed"] == sample["fail"] == reference["failed"]
                    or sum(c["exit"] is None for c in items) != reference["lost_exit"]):
                issues.append("command_ledger_mismatch")
            row = result[key] = {
                "id": key, "task": task_id, "run": "", "job": "", "job_status": "",
                "transport": run["transport"], "stage": run["stage"], "status": run["status"],
                "decision": "unknown", "baseline_decision": reference["record"],
                "reported_decision": "unknown", "rejected": False, "adoptions": [],
                "commands": items, "expected_commands": sample["cmd"],
                "expected_failed": sample["fail"], "expected_unknown": reference["lost_exit"],
                "receipt": "", "receipt_sha256": sample["receipt"], "issues": issues,
                "findings": [], "resolutions": [], "checkpoint": False,
                "checkpoint_count": 0, "checkpoint_digest": "",
            }
            if archive is None:
                issues.append("missing_or_invalid_task")
            else:
                _apply_archive(row, archive, trace, sample, reference)
            try:
                _receipt(row, tasks, run["receipt"], sample["items"])
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                issues.append("missing_or_invalid_receipt")
            if not issues:
                if row["status"] in {"cancelled", "failed"}:
                    row["decision"] = row["status"]
                else:
                    row["decision"] = "rejected" if row["rejected"] else row["reported_decision"]
    # Some studies retained an independent aggregate of original per-check
    # decisions. The old experiment's recomputed decisions are not historical.
    if "controls_sha" in comparison:
        raw = _read(_file(study, "event-replay", "controls.json"))
        if _sha(raw) != comparison["controls_sha"]:
            raise ValueError("controls_hash_mismatch")
        expected = Counter(_json(raw)["original"])
        actual = Counter(a["disposition"] for row in result.values() for a in row["adoptions"])
        if actual != expected:
            for key, row in result.items():
                if baselines[key]["adoption_record"] or row["adoptions"]:
                    row["issues"].append("adoption_totals_mismatch")
                    row["decision"] = "unknown"
    return [result[key] for key in samples]
