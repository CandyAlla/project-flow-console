"""Controller-issued receipts for avoiding identical checks and reviews.

Receipts are minted only alongside a completed run and its original artifact.
They never backfill old results, change provenance, clear a failure, or grant
human acceptance. A missing receipt is an ordinary cache miss.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import check_dependencies
import task_rules
import verification_results

CHECKS = "checkReuseReceipts"
REVIEW = "reviewReuseReceipt"
VERSION = 1


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def executor_revision(c):
    """Bind the implementation that interpreted/validated the original run."""
    root = Path(__file__).resolve().parent
    names = ("evidence_reuse.py", "server.py", "verification_results.py", "check_dependencies.py", "approved_plan.py",
             "task_rules.py", "review_obligations.py", "review_retry_progress.py", "commit_business_recheck.py", "commit_business_repair.py",
             "schemas/execution.schema.json", "schemas/review.schema.json")
    try:
        files = {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in names}
        binary = Path(c.CODEX_BIN).resolve()
        info = binary.stat()
        return _digest({"files": files, "executor": str(binary),
                        "executor_stat": [info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns],
                        "policy": c.VERIFICATION_POLICY})
    except (AttributeError, OSError, TypeError, ValueError):
        return ""


def _artifact(c, task, run):
    """Validate controller transport evidence; Agent prose is insufficient."""
    try:
        if (not isinstance(run, dict) or not run.get("runId") or not run.get("finishedAt")
                or type(run.get("toolCompletions")) is not int or run["toolCompletions"] <= 0):
            return None
        completed = next((row for row in (task.get("knowledgeUsage") or {}).get("runs", [])
                          if row.get("id") == run["runId"]), {})
        if (completed.get("status") != "completed" or completed.get("outputApplied") is not True
                or completed.get("transport") != "cli"
                or Path(completed.get("cwd", "")).resolve() != Path(task["worktree"]["path"]).resolve()):
            return None
        path = Path(run.get("outputPath", ""))
        if (not path.is_absolute() or path.is_symlink()
                or path.resolve().parent != c.task_dir(task["id"]).resolve()
                or path.suffix != ".json" or path.name.endswith(".schema.json")
                or not path.is_file() or path.stat().st_size > 4_000_000):
            return None
        raw = path.read_bytes()
        if run.get("reportRecovery"):
            import read_only_report_recovery
            recovered = read_only_report_recovery.recovered_artifact(run, c.task_dir(task["id"]))
            if not recovered:
                return None
            payload, raw_hash = recovered
        else:
            payload, _ = c.codex_output.parse_structured_output(raw.decode("utf-8"))
            raw_hash = hashlib.sha256(raw).hexdigest()
        if not isinstance(payload, dict) or payload.get("rule_contract_digest") != task_rules.current_digest(task):
            return None
        return payload, raw_hash
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return None


def _row(row):
    return {key: value for key, value in row.items() if key != "verification_context"}


def _identity(row):
    return check_dependencies.identity(row.get("check_id", ""), row.get("scope", ""))


def _command_passed(row, run):
    # The business worker has controller-owned read-only before/after guards.
    # A writing execution can test and then edit; its transport log alone does
    # not bind a passing command to the final bytes. Keep that a cache miss.
    if (run or {}).get("sessionSlot") != "commitBusinessChecks":
        return False
    command = row.get("command")
    if not isinstance(command, str) or not command.strip():
        return False
    observed = [item for item in (run or {}).get("commandExecutions", [])
                if isinstance(item, dict) and item.get("command") == command]
    # Exact complete command only: never split multi-line shell text or infer
    # execution from a filename, display name, prefix, or model-written result.
    return bool(observed) and all(type(item.get("exitCode")) is int and item["exitCode"] == 0
                                  for item in observed)


def _bindings(task):
    return {_identity(row): row for row in (task_rules.view(task) or {}).get("checks", [])
            if row.get("required") is True and row.get("phase") == "implementation"}


def _fresh(row, context, binding):
    current = verification_results.context_for_check(context, binding, binding=binding)
    old = row.get("verification_context") or {}
    return bool(current.get("reuse_context_revision")
                and old.get("reuse_context_revision") == current["reuse_context_revision"]
                and verification_results.evidence_freshness(old, current, require_run=True)["status"] == "current")


def capture_checks(c, task, rows, context, run):
    """Store receipts on this task/candidate for newly applied genuine rows only.

Call after merging a completed execution, before persisting the candidate.
The caller's normal before/after input guards must already have passed.
"""
    artifact, revision = _artifact(c, task, run), executor_revision(c)
    if not artifact or not revision:
        return 0
    payload, output_digest = artifact
    reported = payload.get("verification")
    if not isinstance(reported, list):
        return 0
    bindings = _bindings(task)
    receipts = task.setdefault("execution", {}).setdefault(CHECKS, {})
    count = 0
    for row in rows:
        key = _identity(row)
        binding = bindings.get(key)
        if (not binding or row.get("status") != "passed" or not row.get("command") or not row.get("evidence")
                or not _command_passed(row, run)
                or (row.get("verification_context") or {}).get("run_id") != run["runId"]
                or sum(_row(row) == item for item in reported) != 1 or not _fresh(row, context, binding)):
            continue
        receipts[key] = {"version": VERSION, "binding": _digest(binding), "row": _digest(row),
                         "executor": revision, "run": copy.deepcopy(run), "output": output_digest}
        count += 1
    return count


def select_checks(c, task, targets, context):
    """Return exact existing rows and remaining targets, preserving old run IDs."""
    execution = task.get("execution") or {}
    receipts = execution.get(CHECKS) or {}
    ledger = (execution.get("result") or {}).get("verification") or []
    pending_evidence = (execution.get("commitBusinessRecheck") or {}).get("checksEvidence") or {}
    if pending_evidence.get("sourceLedger") == _digest(ledger):
        # A batch may finish some checks and fail another. Its rows are not yet
        # the accepted delivery, but completed, guarded runs remain reusable.
        ledger = pending_evidence.get("rows") or []
        receipts = pending_evidence.get("receipts") or {}
    failed = (execution.get("commitBusinessRecheck") or {}).get("previousFailures") or []
    revision = executor_revision(c)
    reused, pending = [], []
    for binding in targets:
        key = _identity(binding)
        matches = [row for row in ledger if _identity(row) == key]
        receipt = receipts.get(key) or {}
        # Duplicate/failed/unknown rows are not hidden behind a passing record.
        row = matches[0] if len(matches) == 1 else {}
        artifact = None
        if (revision and receipt.get("version") == VERSION and receipt.get("executor") == revision
                and receipt.get("binding") == _digest(binding) and receipt.get("row") == _digest(row)
                and row.get("status") == "passed" and row.get("command") and row.get("evidence")
                and _command_passed(row, receipt.get("run"))
                and not any(_identity(item) == key for item in failed) and _fresh(row, context, binding)):
            artifact = _artifact(c, task, receipt.get("run"))
        if (artifact and artifact[1] == receipt.get("output")
                and sum(_row(row) == item for item in artifact[0].get("verification", [])) == 1):
            reused.append(copy.deepcopy(row))
        else:
            pending.append(copy.deepcopy(binding))
    return reused, pending


def save_pending_checks(task, candidate):
    """Save guarded partial evidence without replacing the accepted delivery."""
    execution = task["execution"]
    execution["commitBusinessRecheck"]["checksEvidence"] = {
        "sourceLedger": _digest((execution.get("result") or {}).get("verification") or []),
        "rows": copy.deepcopy((candidate["execution"].get("result") or {}).get("verification") or []),
        "receipts": copy.deepcopy(candidate["execution"].get(CHECKS) or {})}


def carry_check_receipts(task, candidate, rows):
    available = dict((task.get("execution") or {}).get(CHECKS) or {})
    available.update(((task.get("execution") or {}).get("commitBusinessRecheck") or {})
                     .get("checksEvidence", {}).get("receipts") or {})
    for row in rows:
        receipt = available.get(_identity(row)) or {}
        if receipt.get("row") == _digest(row):
            candidate["execution"].setdefault(CHECKS, {})[_identity(row)] = copy.deepcopy(receipt)


def merge_reused(previous, rows, history):
    """Apply actual earlier runs with their original provenance, never a new ID."""
    for row in rows:
        context = copy.deepcopy(row["verification_context"])
        if context.get("dependency_mode"):
            context["check_dependencies"] = {_identity(row): {
                "input_paths_digest": context.get("input_paths_digest"),
                "dependency_revision": context.get("dependency_revision"),
                "rule_contract_digest": context.get("rule_contract_digest"),
                "error": context.get("dependency_error")}}
        previous, history = verification_results.merge_verification(previous, [row], context=context, history=history)
    return previous, history


def _review_basis(basis):
    keys = ("worktree", "head", "full_source_revision", "plan_revision", "rule_contract_digest",
            "reuse_context_revision", "requirement_revision", "merge_context_revision")
    if not isinstance(basis, dict) or any(not basis.get(key) for key in keys):
        return None
    # Approved dependency manifests also cover ignored/local input files which
    # a whole-Git-content fingerprint intentionally cannot see.
    return {**{key: basis[key] for key in keys},
            "check_dependencies": copy.deepcopy(basis.get("check_dependencies") or {})}


def _review_result(result):
    value = {key: result.get(key) for key in ("issues", "blockers", "rule_contract_digest")}
    # A fresh, genuinely executed pass may replace only the proof text/run ID,
    # not the obligation the independent review covered. Rules and full inputs
    # are bound separately. Failed/skipped/legacy evidence remains exact.
    rows = [{"check_id": row["check_id"], "scope": row["scope"], "status": "passed",
             **({"spec": row["spec"]} if "spec" in row else {})}
            if isinstance(row, dict) and row.get("status") == "passed" and row.get("check_id") and row.get("scope")
            else copy.deepcopy(row) for row in result.get("verification") or []]
    value["verification"] = sorted(rows, key=_digest)
    return value


def capture_review(c, task, review, run, paths, basis, verification_result):
    """Bind an actually completed Review to its exact scope and checked inputs."""
    artifact, revision = _artifact(c, task, run), executor_revision(c)
    bound = _review_basis(basis)
    if (not artifact or not revision or not bound or not paths or review.get("verdict") != "pass"
            or review.get("findings") or c.current_review_binding(task, review)
            or run.get("sessionSlot") != "review" or artifact[0] != review):
        return False
    task.setdefault("execution", {})[REVIEW] = {
        "version": VERSION, "basis": bound, "paths": sorted(set(paths)), "executor": revision,
        "method": (task.get("execution") or {}).get("reviewMethod") or "standard",
        "result": _digest(_review_result(verification_result)), "review": copy.deepcopy(review),
        "reviewedEvidenceDigest": _digest(verification_result),
        "run": copy.deepcopy(run), "output": artifact[1]}
    return True


def reusable_review(c, task, paths, basis, verification_result):
    receipt = (task.get("execution") or {}).get(REVIEW) or {}
    review = receipt.get("review") or {}
    bound = _review_basis(basis)
    if (not bound or receipt.get("version") != VERSION or receipt.get("basis") != bound
            or not paths or not set(paths).issubset(set(receipt.get("paths") or []))
            or not receipt.get("executor") or receipt["executor"] != executor_revision(c)
            or receipt.get("result") != _digest(_review_result(verification_result))
            or (task.get("execution") or {}).get("review") != review
            or receipt.get("method") != ((task.get("execution") or {}).get("reviewMethod") or "standard")
            or (task.get("execution") or {}).get("requiresFreshReviewSession")
            or (task.get("execution") or {}).get("reviewBindingErrors")
            or review.get("verdict") != "pass" or review.get("findings")
            or c.current_review_binding(task, review)):
        return None
    artifact = _artifact(c, task, receipt.get("run"))
    if not artifact or artifact[1] != receipt.get("output") or artifact[0] != review:
        return None
    result = copy.deepcopy(receipt)
    result["reuseComparison"] = {"method": "same-obligations-current-passes-v1",
        "reviewedEvidenceDigest": receipt.get("reviewedEvidenceDigest"),
        "currentEvidenceDigest": _digest(verification_result),
        "currentCheckRunIds": sorted({str((row.get("verification_context") or {}).get("run_id"))
            for row in verification_result.get("verification") or [] if isinstance(row, dict)
            and (row.get("verification_context") or {}).get("run_id")})}
    return result
