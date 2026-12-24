"""Persist observable work across interrupted execution, Review and rechecks.

The controller owns locking, source observations and result validation. These
records are continuation context, never authority to pass a check, publish a
Review, claim file ownership or bypass an acceptance gate.
"""
from __future__ import annotations

import copy
import hashlib
import json

import commit_business_recheck
import event_ingress
import recheck_evidence
import recovery_inputs
import task_rules
import verification_results
import write_ownership
import run_observation


VERSION = 2
READABLE_VERSIONS = (1, VERSION)
STAGES = frozenset({"execution", "review", "blockerRecheck"})
MAX_RECEIPTS = 200
MAX_HISTORY = 6
MAX_PROMPT_COMMANDS = 24
MAX_PROMPT_OUTPUT = 1200
_BASIS_FIELDS = ("worktree", "head", "code_digest", "plan_digest", "attachment_digest")


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def input_basis(task, context):
    """Bind the full observed candidate and meaningful user input; fail closed."""
    if (not isinstance(context, dict)
            or any(not isinstance(context.get(key), str) or not context[key] for key in _BASIS_FIELDS)
            or task_rules.validate_binding(task)):
        return {}
    execution = task.get("execution") or {}
    return {**{key: context[key] for key in _BASIS_FIELDS},
            "rules": task_rules.current_digest(task),
            "approved": (task.get("plan") or {}).get("approved") is True,
            "inputs": _digest(recovery_inputs.meaningful_user_inputs(task)),
            "feedback": _digest({"mode": execution.get("mode"),
                                  "reviewMethod": execution.get("reviewMethod"),
                                  "feedback": execution.get("feedback") or ""})}


def _identity(row):
    if not isinstance(row, dict):
        return ""
    for field in ("id", "finding_id", "source_id"):
        if isinstance(row.get(field), str) and row[field].strip():
            return _digest([field, row[field]])
    if all(isinstance(row.get(key), str) and row[key].strip() for key in ("check_id", "scope")):
        return _digest(["check", row["check_id"], row["scope"]])
    return ""


def requested_scope(task, stage, *, checks=None):
    """Build a controller-owned inventory, without guessing a scope from prose."""
    execution = task.get("execution") or {}
    if checks is not None:
        rows = checks
    elif stage == "blockerRecheck":
        recheck = execution.get("blockerRecheck") or {}
        rows = recheck.get("modelBlockers", recheck.get("blockers", []))
    else:
        rules = task_rules.view(task) or {}
        rows = [row for row in rules.get("checks") or []
                if row.get("phase") == "implementation" and
                (row.get("executor") != "independent_review" if stage == "execution"
                 else row.get("executor") == "independent_review")]
        if stage == "review":
            request = execution.get("reviewObligationRequest") or {}
            rows = [*rows, *(request.get("obligations") or []), *(request.get("source_rechecks") or [])]
    if not isinstance(rows, list) or len(rows) > 400:
        return []
    result, seen = [], set()
    for row in rows:
        identity = _identity(row)
        if not identity or identity in seen:
            # Ambiguous inventory must not turn into apparent complete coverage.
            return []
        seen.add(identity)
        result.append(copy.deepcopy(row))
    return result


def start(execution, run_id, stage, basis, requested, at):
    """Create the record before the call; a running record also survives crashes."""
    if (stage not in STAGES or not isinstance(run_id, str) or not run_id
            or not isinstance(basis, dict) or not basis or not isinstance(requested, list)
            or any(not _identity(row) for row in requested)
            or len({_identity(row) for row in requested}) != len(requested)):
        return False
    records = execution.setdefault("runCheckpoints", {})
    previous = records.get(stage)
    if isinstance(previous, dict) and previous.get("runId") == run_id:
        return False
    if isinstance(previous, dict):
        history = execution.setdefault("runCheckpointHistory", [])
        history.append(copy.deepcopy(previous))
        del history[:-MAX_HISTORY]
    records[stage] = {"version": VERSION, "runId": run_id, "stage": stage,
                      "status": "running", "startedAt": at, "updatedAt": at,
                      "basis": copy.deepcopy(basis), "requested": copy.deepcopy(requested),
                      "requestDigest": _digest(requested), "commands": [], "coverage": [],
                      "startedCommands": {}}
    return True


def _record(execution, run_id):
    return next((row for row in (execution.get("runCheckpoints") or {}).values()
                 if isinstance(row, dict) and row.get("version") in READABLE_VERSIONS
                 and row.get("runId") == run_id), None)


def running(execution, run_id):
    return (_record(execution, run_id) or {}).get("status") == "running"


def _command_item(event):
    if not isinstance(event, dict):
        return None, False
    started = event.get("type") == "item.started" or event.get("method") == "item/started"
    if started:
        item = event.get("item") if event.get("type") == "item.started" else (event.get("params") or {}).get("item")
    else:
        item = write_ownership.completed_item(event)
    return (item if isinstance(item, dict) else None), started


def observe(execution, run_id, event, basis, at):
    """Save both successful and failed CLI/AppServer command receipts immediately."""
    record = _record(execution, run_id)
    item, started = _command_item(event)
    if (not record or record.get("status") != "running" or not basis or not item
            or item.get("type") not in {"command_execution", "commandExecution"}
            or not isinstance(item.get("id"), str) or not item["id"]):
        return False
    command = recheck_evidence.command_text(item.get("command"))
    if started:
        if not command or item["id"] in record["startedCommands"]:
            return False
        if len(record["startedCommands"]) >= MAX_RECEIPTS:
            record["startedCommands"].pop(next(iter(record["startedCommands"])))
        record["startedCommands"][item["id"]] = {"basis": copy.deepcopy(basis), "command": command}
        record["updatedAt"] = at
        return True
    if item.get("status") not in (None, "completed", "failed"):
        return False
    code = item.get("exit_code", item.get("exitCode"))
    if not command or len(command) > 16000 or type(code) is not int:
        return False
    if any(row.get("eventId") == item["id"] for row in record["commands"]):
        return False
    output = item.get("aggregated_output", item.get("aggregatedOutput"))
    output = output if isinstance(output, str) else ""
    before = record["startedCommands"].pop(item["id"], {})
    current = before.get("command") == command and before.get("basis") == basis
    record["commands"].append({"runId": run_id, "eventId": item["id"],
        "command": command, "exitCode": code, "outputDigest": hashlib.sha256(output.encode()).hexdigest(),
        "outputExcerpt": output[-4000:], "outputTruncated": len(output) > 4000,
        "basis": copy.deepcopy(basis) if current else {}, "observedBasis": copy.deepcopy(basis),
        "freshness": "current" if current else "unknown", "at": at})
    if len(record["commands"]) > MAX_RECEIPTS:
        record["omittedCommands"] = int(record.get("omittedCommands") or 0) + 1
        del record["commands"][:-MAX_RECEIPTS]
    record["updatedAt"] = at
    return True


def record_coverage(execution, run_id, rows, basis, at, *, receipt):
    """Save scope validated by the caller, bound to the original completed run.

    Call only after ordinary schema, coverage, freshness and provenance gates.
    Missing items remain missing; a command completion alone never enters here.
    """
    record = _record(execution, run_id)
    if (not record or not basis or not isinstance(rows, list)
            or not isinstance(receipt, dict) or receipt.get("runId") != run_id
            or receipt.get("sessionSlot") != record["stage"]
            or not receipt.get("finishedAt") or not receipt.get("toolCompletions")):
        return False
    required = {_identity(row) for row in record["requested"]}
    ids = [_identity(row) for row in rows]
    if not rows or any(not value or value not in required for value in ids) or len(set(ids)) != len(ids):
        return False
    # A contradictory same-run report cannot silently replace an earlier failure.
    existing = {row["identity"]: row for row in record["coverage"]}
    if any(identity in existing and existing[identity]["value"] != row
           for row, identity in zip(rows, ids)):
        return False
    # Run-local references keep the snapshot self-contained. Keep old runs in
    # their original format. Older controllers ignore v2 on interrupted resume.
    reference = {"receipt": receipt}
    if record["version"] == VERSION:
        digest = _digest(receipt)
        receipts = record.setdefault("receipts", {})
        if not isinstance(receipts, dict) or digest in receipts and receipts[digest] != receipt:
            return False
        if digest not in receipts:
            receipts[digest] = copy.deepcopy(receipt)
        reference = {"receiptDigest": digest}
    for row, identity in zip(rows, ids):
        existing[identity] = {"identity": identity, "value": copy.deepcopy(row), "basis": copy.deepcopy(basis),
                              "runId": run_id, "at": at, **copy.deepcopy(reference)}
    record.update(coverage=list(existing.values()), updatedAt=at)
    return True


def finish(execution, run_id, status, at, *, reason=""):
    record = _record(execution, run_id)
    if not record or record.get("status") != "running" or status not in {"completed", "interrupted", "cancelled", "failed"}:
        return False
    record.update(status=status, finishedAt=at, updatedAt=at, reason=str(reason)[:2000], startedCommands={})
    return True


def resume_view(execution, stage, basis, requested):
    """Retain matching observations only; changes return the full pending scope."""
    empty = {"stage": stage, "commands": [], "reviewed": [], "remaining": copy.deepcopy(requested),
             "sourceRunIds": [], "staleRunIds": [], "scopeKnown": bool(requested),
             "omittedHistoricalCommands": 0}
    if stage not in STAGES or not basis or not isinstance(requested, list):
        return empty
    current = (execution.get("runCheckpoints") or {}).get(stage)
    # A completed or cancelled call is not an interrupted resume target.
    if not isinstance(current, dict) or current.get("status") not in {"running", "interrupted", "failed"}:
        return empty
    request_digest = _digest(requested)
    candidates = [*execution.get("runCheckpointHistory", []), current]
    commands, coverage = {}, {}
    for record in reversed(candidates):
        if not isinstance(record, dict) or record.get("stage") != stage:
            continue
        if (record.get("version") not in READABLE_VERSIONS or record.get("requestDigest") != request_digest
                or record.get("status") not in {"running", "interrupted", "failed"}):
            break  # Never reach through a changed request or completed/cancelled attempt.
        empty["omittedHistoricalCommands"] += int(record.get("omittedCommands") or 0)
        current_receipt = False
        for row in reversed(record.get("commands") or []):
            if (row.get("basis") != basis or row.get("runId") != record.get("runId")
                    or not row.get("eventId") or type(row.get("exitCode")) is not int):
                continue
            command = row.get("command")
            if command:
                # Deduplicate repeated identical observations, preserving an
                # earlier failure even when a later run returned exit code 0.
                key = (command, row["exitCode"], row.get("outputDigest"))
                commands.setdefault(key, copy.deepcopy(row))
                current_receipt = True
        verified = {}
        for row in record.get("coverage") or []:
            if row.get("basis") == basis and row.get("runId") == record.get("runId"):
                if record["version"] == VERSION:
                    digest = row.get("receiptDigest")
                    receipts = record.get("receipts")
                    if not isinstance(digest, str) or not isinstance(receipts, dict):
                        return empty
                    if digest not in verified:
                        receipt = receipts.get(digest)
                        if (not isinstance(receipt, dict) or _digest(receipt) != digest
                                or receipt.get("runId") != record["runId"] or receipt.get("sessionSlot") != stage
                                or not receipt.get("finishedAt") or not receipt.get("toolCompletions")):
                            return empty
                        verified[digest] = copy.deepcopy(receipt)
                    row = copy.deepcopy(row)
                    row["receipt"] = verified[digest]
                    del row["receiptDigest"]
                else:
                    row = copy.deepcopy(row)
                coverage.setdefault(row["identity"], row)
                current_receipt = True
        if current_receipt:
            empty["sourceRunIds"].append(record["runId"])
        elif record.get("basis") != basis:
            empty["staleRunIds"].append(record["runId"])
    unresolved = {identity for identity, row in coverage.items()
                  if row["value"].get("status") not in {"passed", "resolved", "not_applicable", "pending_verification"}}
    empty.update(commands=list(commands.values()), reviewed=list(coverage.values()),
                 remaining=[copy.deepcopy(row) for row in requested
                            if _identity(row) not in coverage or _identity(row) in unresolved])
    return empty


def resume_prompt(execution, stage, basis, requested):
    view = resume_view(execution, stage, basis, requested)
    if not view["commands"] and not view["reviewed"]:
        return ""
    # Keep the full durable ledger on the task, but do not re-inject hundreds
    # of shell outputs into every retry. Failed receipts take priority.
    all_commands = view["commands"]
    ordered = [row for row in all_commands if row["exitCode"] != 0] + [
        row for row in all_commands if row["exitCode"] == 0]
    view["commands"] = ordered[:MAX_PROMPT_COMMANDS]
    view["omittedCommandCount"] = max(0, len(all_commands) - len(view["commands"]))
    view["omittedFailedCommandCount"] = sum(row["exitCode"] != 0 for row in ordered[MAX_PROMPT_COMMANDS:])
    for row in view["commands"]:
        if len(row.get("outputExcerpt") or "") > MAX_PROMPT_OUTPUT:
            row.update(outputExcerpt=row["outputExcerpt"][-MAX_PROMPT_OUTPUT:], outputTruncated=True)
        row.pop("basis", None)
        row.pop("observedBasis", None)
    return ("\n<execution-checkpoint>\n上次调用中断，以下为控制台保存且与当前依据一致的工作记录。"
            "先核对这些记录，继续剩余范围，避免重放已完成且仍适用的操作。命令回执只证明命令执行及退出码，"
            "不等于检查通过；失败不得覆盖为通过。输出截断或不足以判断时，只补取缺少证据。"
            "提示中省略的回执仍在任务断点记录；省略不表示检查通过或失败已消失。"
            "已核实范围保留原运行来源，不得伪装为本轮重新执行。未知范围仍须按原要求检查，"
            "所有原有缺陷、独立 Review、验收和结果发布门禁继续有效。\n"
            + json.dumps(view, ensure_ascii=False) + "\n</execution-checkpoint>\n")


def controller_basis(c, task, cwd, *, command_edge=False):
    """Use the same file/requirement observations as normal execution gates."""
    def source_revision():
        with run_observation.span("sourceFingerprint"):
            if command_edge:
                # A caller's projection cache must never connect distinct edges.
                with verification_results.source_snapshot_scope():
                    return verification_results.source_fingerprint(cwd, batch_dirty=True)
            return verification_results.source_fingerprint(cwd)

    # Only the content digest is independent of the task, Git status/plan
    # projection and dependency declarations. Each edge waits for its own read.
    with event_ingress.alongside(source_revision, enabled=command_edge) as revision:
        return _observed_basis(c, task, cwd, revision)


def _observed_basis(c, task, cwd, revision):
    with run_observation.span("gitAndPlan"):
        context = c.execution_recheck_context(task, c.git_status(cwd))
    basis = input_basis(task, context)
    if basis:
        # Complete declared inputs include ignored/new files and dependencies
        # outside a Git diff. Unknown declarations keep full-candidate freshness.
        with run_observation.span("dependencies"):
            observed = c.check_dependencies.observe(task, cwd, checkpoint=True)
        if any(not isinstance(row, dict) or not row.get("dependency_revision") for row in observed.values()):
            return {}
        basis["checkInputs"] = observed
        basis["source_revision"] = revision()
        with run_observation.span("requirements"):
            basis["requirement_revision"] = commit_business_recheck.requirement_revision(c.DEVICE_CONTROLLER, task)
    return basis


def prepare(c, task_id, stage, prompt, cwd, *, checks=None):
    """Prepare before launch; return immutable state for controller_start."""
    if stage not in STAGES:
        return prompt, None
    task = c.get_task_state_copy(task_id)
    try:
        basis = controller_basis(c, task, cwd)
        requested = requested_scope(task, stage, checks=checks)
    except (OSError, KeyError, ValueError, c.WorkflowError, c.subprocess.SubprocessError):
        return prompt, None
    if not basis:
        return prompt, None
    state = {"basis": basis, "requested": requested, "stage": stage}
    return prompt + resume_prompt(task.get("execution") or {}, stage, basis, requested), state


def controller_start(c, task_id, run_id, state):
    if not state:
        return False
    with c.mutate_task(task_id) as task:
        return start(task.setdefault("execution", {}), run_id, state["stage"],
                     state["basis"], state["requested"], c.now_iso())


def event_basis(c, task_id, run_id, event, cwd):
    item, _ = _command_item(event)
    if (not item or item.get("type") not in {"command_execution", "commandExecution"}
            or not isinstance(item.get("id"), str) or not item["id"]):
        return None
    with run_observation.span("checkpointCopy"):
        task = c.checkpoint_inputs(task_id, run_id)
    if task is None:
        return None
    try:
        return controller_basis(c, task, cwd, command_edge=True)
    except (OSError, KeyError, ValueError, c.WorkflowError, c.subprocess.SubprocessError):
        return None


def controller_event(c, task_id, run_id, event, cwd):
    basis = event_basis(c, task_id, run_id, event, cwd)
    if not basis:
        return False
    with c.mutate_task(task_id) as live:
        return observe(live.setdefault("execution", {}), run_id, event, basis, c.now_iso())
