"""Collect an independent check receipt while other implementation gates remain open."""
from __future__ import annotations

import copy
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
import json
import uuid
from pathlib import Path

import approved_plan
import director_check_recovery
import execution_transport
import recheck_rejections
import reviewed_worktree_adoption
import task_queue
import task_rules
import verification_results
import workflow_review_gate
import handoff_timing
import local_repair_dispatch
import blocker_recovery


_review_request = ContextVar("evidence_review_request", default=None)


def active_checks(task_id):
    # Request-local prompt/schema scope. A process restart or an unrelated
    # Review can never use this list to authorize an implementation gate.
    request = _review_request.get()
    return request[1] if request and request[0] == task_id else []


@contextmanager
def review_scope(task_id, checks):
    """Limit independent check prompts and schemas to this one reviewer call."""
    token = _review_request.set((task_id, checks))
    try:
        yield
    finally:
        _review_request.reset(token)


def _checks(task):
    execution = task.get("execution") or {}
    rows = (execution.get("checkResults") or {}).get("items") or []
    failed = {(row.get("check_id"), row.get("scope")) for row in rows
              if row.get("route") == "blocking" and row.get("status") == "failed"}
    def valid_issues(items):
        return (isinstance(items, list)
                and all(isinstance(item, dict) and isinstance(item.get("id"), str) for item in items)
                and not blocker_recovery.execution_issue_errors(items))

    result_issues = (execution.get("result") or {}).get("issues") or []
    recovery_issues = (execution.get("recovery") or {}).get("issues") or []
    if not valid_issues(result_issues) or not valid_issues(recovery_issues):
        return []
    # Neither projection can erase a contradictory defect in the other. Only
    # a current, complete recheck below can supersede an earlier classification.
    issues = [*result_issues, *recovery_issues]
    recheck = execution.get("blockerRecheck") or {}
    original_checks = []
    if not recheck.get("consumedAt"):
        original_checks = (recheck.get("reportedResult") or {}).get("checks") or []
        updates = (recheck.get("result") or {}).get("checks") or []
        if not valid_issues(original_checks) or not valid_issues(updates):
            return []
        # A fresh accepted classification replaces the earlier same-ID issue.
        # Stale/unfinished reports can add negatives, never erase a defect.
        current_classification = False
        if recheck.get("status") == "complete" and recheck.get("baseline"):
            try:
                blocker_recovery.validate_recheck_result(recheck.get("result"), recheck.get("blockers") or [],
                    expected_rule_contract_digest=task_rules.current_digest(task))
                current_classification = blocker_recovery.same_recheck_basis(
                    recheck, (execution.get("checkResults") or {}).get("basis") or {})
            except ValueError:
                pass
        if current_classification:
            updated_ids = {item["id"] for item in updates}
            issues = [item for item in issues if item["id"] not in updated_ids] + updates
        else:
            issues.extend([*original_checks, *updates])
    review_rows = {row.get("recovery_issue_id"): row for row in rows
                   if director_check_recovery.bound_review_check(task, row)}

    def review_action(issue):
        row = review_rows.get(issue.get("id"))
        return bool(row and not director_check_recovery.review_prerequisite(issue)
                    and (director_check_recovery.requests_review_now(issue)
                         or issue.get("next_action") == row.get("next_action")))
    # Stable bytes are insufficient when classified repairs are still pending.
    # Failed sibling scans may collect review evidence independently, but an
    # explicit repair must not disappear behind a different review-gap ID.
    if any(issue.get("status") == "actionable" and not review_action(issue)
           for issue in issues):
        return []
    checks = {}
    for row in rows:
        if (row.get("route") != "blocking" or not director_check_recovery.missing_check_evidence(row)
                or (row.get("check_id"), row.get("scope")) in failed):
            continue
        binding = row.get("binding") or {}
        if (not binding.get("required") or binding.get("phase") != "implementation"
                or row.get("spec") and not director_check_recovery.separate_review_required(binding)):
            continue
        pure = workflow_review_gate.bound_required_review_check(task, row)
        if not pure and not (binding.get("executor") is None
                and binding == task_rules.check_binding(task, row.get("check_id"), row.get("scope"))
                and (director_check_recovery.bound_review_check(task, row)
                     or director_check_recovery.separate_review_required(binding))):
            continue
        if any(issue.get("id") == row.get("recovery_issue_id") and not review_action(issue)
               and (director_check_recovery.review_prerequisite(issue)
                    or local_repair_dispatch.repair_action(issue)) for issue in [*issues, *original_checks]):
            continue
        check = {key: binding[key] for key in ("check_id", "scope", "pass_criteria")}
        checks[(check["check_id"], check["scope"])] = {**check, "review_only": pure}
    return list(checks.values())


def _candidate(c, task):
    root = Path(task["worktree"]["path"])
    snapshot = c.worktree_change_snapshot(root)
    files = c.execution_delivery_paths(task, snapshot, [])
    repair = director_check_recovery.review_repair_request(task)
    if repair:
        # As in the ordinary targeted Review, only this round's controller-
        # observed delta is in scope. A no-write repair can review its feedback
        # and receipts without borrowing all earlier task-owned changes.
        paths = [c.write_ownership.relative_path(path, root) for path in repair["paths"]]
        if any(not path or path in snapshot and path not in files for path in paths):
            return None
        files = paths
    elif not files or set(files) != set(c.task_changed_files(task)):
        return None
    binding = c.required_check_review_binding(task, c.git_status(root), files)
    if not binding["evidence_context"] or not binding["source_revision"]:
        return None
    # A new check result can unblock another obligation on exactly the same
    # candidate. It belongs in the publication guard, not the deduplication key.
    for field in ("result_fingerprint", "completion_blockers"):
        binding.pop(field)
    if repair:
        binding["repair"] = copy.deepcopy(repair)
    return binding


def _active_stage(task):
    stage = task.get("stage")
    mode = (task.get("execution") or {}).get("mode", "standard")
    if stage == "bugfix":
        return (mode in {"standard", "bugfix", "acceptance_fix"}
                and (task.get("bugfix") or {}).get("status") in {"running", "review"})
    return stage == "execute" and mode in {"standard", "acceptance_fix"}


def _partial_review_recheck(c, task, candidate, checks):
    """One corrective dispatch for a skipped sibling after a fresh, bound recheck.

    A new run ID alone is not progress: each candidate/generation/check gets at
    most one such continuation, and a completed observation never needs it.
    """
    execution = task.get("execution") or {}
    generation = (execution.get("automaticRecovery") or {}).get("generation")
    records = [row for row in execution.get("evidenceReviewRuns") or []
               if row.get("taskId") == task["id"] and row.get("candidate") == candidate
               and row.get("generation") == generation]
    previous = records[-1] if records else {}
    report = previous.get("report") or {}
    receipt = previous.get("receipt") or {}
    recheck = execution.get("blockerRecheck") or {}
    run = recheck.get("run") or {}
    if (previous.get("status") != "complete" or not previous.get("observed")
            or report.get("verdict") != "pass" or report.get("findings") or previous.get("errors")
            or receipt.get("sessionSlot") != "review" or not receipt.get("runId")
            or not receipt.get("toolCompletions") or not receipt.get("finishedAt")
            or recheck.get("status") != "complete" or recheck.get("consumedAt")
            or run.get("sessionSlot") != "blockerRecheck" or not run.get("runId")
            or not run.get("finishedAt") or not run.get("toolCompletions")
            or recheck.get("acceptedResultFingerprint") != c.execution_result_fingerprint(task)
            or not blocker_recovery.same_recheck_basis(recheck, candidate["context"])):
        return None
    try:
        if datetime.fromisoformat(recheck["startedAt"]) <= datetime.fromisoformat(previous["finishedAt"]):
            return None
        for result in (recheck.get("result"), recheck.get("reportedResult")):
            blocker_recovery.validate_recheck_result(result, recheck.get("blockers") or [],
                expected_rule_contract_digest=task_rules.current_digest(task))
            if result.get("can_continue") is not True:
                return None
    except (KeyError, TypeError, ValueError):
        return None
    if not director_check_recovery._original_report(task["id"], recheck, c.task_dir(task["id"])):
        return None
    rows = {(row.get("check_id"), row.get("scope")): row
            for row in (execution.get("checkResults") or {}).get("items") or []
            if director_check_recovery.bound_review_check(task, row)}
    eligible = []
    for check in checks:
        row = rows.get((check["check_id"], check["scope"]))
        skipped = [item for item in report.get("check_reviews") or []
                   if (item.get("check_id"), item.get("scope")) == (check["check_id"], check["scope"])]
        if (not check.get("review_only") or not row or check not in previous.get("checks", [])
                or check in previous["observed"] or len(skipped) != 1 or skipped[0].get("status") != "skipped"
                or any(check in (record.get("recheckContinuation") or {}).get("checks", []) for record in records)):
            continue
        issue_id = row.get("recovery_issue_id")
        matching = [[item for item in recheck[field]["checks"] if item["id"] == issue_id]
                    for field in ("reportedResult", "result")]
        if all(len(items) == 1 and items[0].get("status") == "actionable" and items[0].get("evidence")
               and director_check_recovery.requests_review_now(items[0]) for items in matching):
            eligible.append(check)
    return {"runId": run["runId"], "reviewId": previous["id"], "checks": eligible,
            "result": copy.deepcopy(recheck["result"])} if eligible else None


def _request(c, task, *, active, current=None, interrupted=None):
    execution = task.get("execution") or {}
    if (execution.get("phase") != "implementation"
            or execution.get("status") not in ({"needs_attention", "queued"} if active else {"needs_attention"})
            or not _active_stage(task)
            or not isinstance(execution.get("result"), dict)
            or (execution.get("automaticRecovery") or {}).get("readOnlyVerification")
            or execution.get("pendingReviewChecks") or (execution.get("review") or {}).get("verdict") == "needs_fix"):
        return None
    checks = _checks(task)
    # Saved ledgers from the old service can show an author's passed row for
    # a compound check. Rebuild those contracts even when no gap was saved.
    declared = (task.get("ruleContract") or {}).get("checks") or []
    possible = checks or any(director_check_recovery.separate_review_required(item)
                             or director_check_recovery.required_review_binding(item)
                             for item in declared if isinstance(item, dict))
    if not possible or task_rules.validate_binding(task) or not c.automatic_recovery_authorized(task, active=active):
        return None
    if not checks:
        if current is None:
            current = copy.deepcopy(task)
            c.blocking_verification_checks(current, current["execution"]["result"])
        checks = _checks(current)
        if not checks:
            return None
    candidate = _candidate(c, task)
    if not candidate:
        return None
    previous = execution.get("evidenceReviewRuns") or []
    generation = (execution.get("automaticRecovery") or {}).get("generation")
    continuation = _partial_review_recheck(c, task, candidate, checks)
    retry_checks = (continuation or {}).get("checks") or []
    last = previous[-1] if previous else {}
    if (interrupted and interrupted.get("id") == last.get("id")
            and last.get("status") == "interrupted" and last.get("retryStartedAt")
            and last.get("taskId") == task["id"] and last.get("generation") == generation
            and last.get("candidate") == candidate and last.get("recheckContinuation")
            and interrupted.get("candidate") == candidate and interrupted.get("checks") == last.get("checks")):
        # Transport recovery resumes this claimed producer; it does not earn
        # a second corrective review opportunity.
        retry_checks = [*retry_checks, *last["checks"]]
    for record in previous:
        if record.get("taskId") != task["id"] or record.get("candidate") != candidate:
            continue
        # Valid evidence survives another recovery cycle. Incomplete reports
        # may be retried once on a new authorization or against a new version.
        if record.get("status") == "complete":
            checks = [item for item in checks if item not in record.get("observed", [])]
        if record.get("generation") == generation and record.get("status") in {"complete", "incomplete"}:
            checks = [item for item in checks if item not in record["checks"] or item in retry_checks]
    if not checks:
        return None
    if current is None:
        current = copy.deepcopy(task)
        c.blocking_verification_checks(current, current["execution"]["result"])
        current_checks = _checks(current)
        checks = [item for item in checks if item in current_checks]
    return (candidate, checks) if checks else None


def pending(c, task, *, active=False):
    return bool(_request(c, task, active=active))


def _adopted_request(c, task, *, active):
    execution = task["execution"]
    receipts = execution.get("reviewedWorktreeAdoptions") or []
    # launch_job changes only the saved status for its admission check.
    before_queue = ({**task, "execution": {**execution, "status": "needs_attention"}}
                    if execution.get("status") == "queued" else task)
    current = None
    if (receipts and isinstance(receipts[-1], dict)
            and receipts[-1].get("postGateDigest") == task_queue.reviewed_external_state_digest(before_queue)
            and reviewed_worktree_adoption.has_current_projection(c, task, receipts[-1])):
        current = task
    request = _request(c, task, active=active, current=current)
    if request:
        candidate, checks = request
        independent = [row for row in checks if row.get("review_only")]
        if independent:
            return candidate, independent
    return None


def _adopted_request_matches(c, task, digest, request):
    execution = task.get("execution") or {}
    records = execution.get("reviewedWorktreeAdoptions") or []
    if not request or not digest or not records:
        return False
    candidate, _ = request
    record = records[-1]
    context = candidate["context"]
    if (not isinstance(record, dict) or record.get("version") != 1
            or record.get("digest") != digest or record.get("taskId") != task["id"]
            or record.get("authorizedBy") != "user" or record.get("confirmCandidateScope") is not True
            or record.get("basis") != context or record.get("head") != context["head"]
            or record.get("branch") != task["worktree"].get("branch")
            or record.get("sourceAttemptId") != (execution.get("implementationAttempt") or {}).get("id")
            or record.get("ruleDigest") != task_rules.current_digest(task)
            or record.get("approvedPlanSha256") != approved_plan.context(task).get("sha256")
            or record.get("userInputDigest") != reviewed_worktree_adoption._digest(task.get("userInputHistory"))):
        return False
    root = Path(context["worktree"]).resolve()
    files = record.get("files")
    # run_review also reads the approved working Plan without claiming its edits.
    # Any other omitted dirty input would only be digest-bound, not reviewed.
    plan = (task.get("plan") or {}).get("finalPath")
    plan_path = None
    if plan:
        resolved_plan = (root / plan).resolve()
        if resolved_plan.is_relative_to(root):
            plan_path = resolved_plan.relative_to(root).as_posix()
    extra = set(context["changed_files"]) - set(candidate["scope"])
    return bool(files and all(isinstance(row, dict) and row.get("fingerprint")
                and candidate["scope_fingerprints"].get(row.get("path")) == row["fingerprint"] for row in files)
            and extra <= {plan_path}
            and not c.unfinished_git_operation(root)
            and record.get("snapshotDigest") == reviewed_worktree_adoption._digest(c.worktree_change_snapshot(root)))


def queue_adopted(c, task_id, adoption_digest):
    """Queue the existing independent check against this persisted adoption only."""
    try:
        task = c.get_task_state_copy(task_id)
        if c.task_has_active_work(task) or c.checkout_execution_owner(task):
            return False
        execution = task.get("execution") or {}
        records = execution.get("reviewedWorktreeAdoptions") or []
        if (not records or not isinstance(records[-1], dict) or records[-1].get("digest") != adoption_digest
                or records[-1].get("postGateDigest") != task_queue.reviewed_external_state_digest(task)):
            return False
        generation = (execution.get("automaticRecovery") or {}).get("generation")
        request = _adopted_request(c, task, active=False) if generation else None
        if not _adopted_request_matches(c, task, adoption_digest, request):
            return False
        with c.LOCK:
            if (c.TASKS.get(task_id) != task or c.task_has_active_work(task)
                    or not c.automatic_recovery_authorized(task)):
                return False
            gate = records[-1]["postGateDigest"]
            c.launch_job(task_id, "execution", lambda: run(c, task_id, generation,
                         adopted_digest=adoption_digest, expected_request=request, queued_gate=gate))
        return True
    except (c.WorkflowError, OSError, ValueError, RuntimeError):
        # Registration was already saved. Busy or unavailable queues cannot undo it.
        return False


def resume_interrupted(c, task, generation):
    """Retry the claimed producer after transport failure or service restart."""
    execution = task.get("execution") or {}
    last = (execution.get("evidenceReviewRuns") or [{}])[-1]
    if (last.get("status") not in {"interrupted", "running"} or last.get("retryStartedAt") or last.get("generation") != generation
            or execution.get("phase") != "review"):
        return False
    with c.mutate_task(task["id"]) as live:
        state = live["execution"]
        automatic = state.get("automaticRecovery") or {}
        if (automatic.get("generation") != generation or automatic.get("status") != "retrying"
                or live.get("activeJob") != "execution" or not c.automatic_recovery_authorized(live, active=True)
                or (state.get("evidenceReviewRuns") or [{}])[-1] != last):
            return True
        state["evidenceReviewRuns"][-1].update(status="interrupted", finishedAt=c.now_iso(), retryStartedAt=c.now_iso())
        state.update(status="needs_attention", phase="implementation", forceBlockerRecheck=True, recheckBlockers=True)
        automatic.update(status="armed", nextRetryAt=None)
    if last.get("adoptionDigest"):
        run(c, task["id"], generation, adopted_digest=last["adoptionDigest"],
            expected_request=(last.get("candidate"), last.get("checks")), interrupted=last)
    else:
        run(c, task["id"], generation, interrupted=last)
    return True


def _resume_thread(c, task, request, interrupted):
    """Continue only the failed read-only call, never an unbound session pointer."""
    if not interrupted or not request:
        return None
    execution = task["execution"]
    continuation = interrupted.get("continuation") or {}
    runs = (task.get("knowledgeUsage") or {}).get("runs") or []
    run = next((row for row in runs if row.get("id") == continuation.get("runId")), {})
    thread = continuation.get("threadId")
    if (interrupted.get("status") != "interrupted" or not thread
            or continuation.get("transportCode") not in {"timeout", "disconnected", "transient_service", "rate_limited"}
            or execution.get("requiresFreshReviewSession") or execution.get("reviewBindingErrors")
            or interrupted.get("taskId") != task["id"]
            or interrupted.get("generation") != (execution.get("automaticRecovery") or {}).get("generation")
            or request != (interrupted.get("candidate"), interrupted.get("checks"))
            or interrupted.get("resultFingerprint") != c.execution_result_fingerprint(task)
            or continuation.get("reviewRequest") != execution.get("reviewObligationRequest")
            or interrupted.get("previousReview") != execution.get("previousReview")
            or run.get("stage") != "review" or run.get("transport") != "cli" or run.get("status") != "failed"
            or run.get("threadId") != thread or run.get("cwd") != str(Path(task["worktree"]["path"]).resolve())
            or execution.get("reviewThreadId") != thread or (task.get("sessions") or {}).get("review") != thread):
        return None
    return thread


def _interrupted_call(task, known_runs, error):
    """Capture the actual new CLI call after a transport error, not old Review history."""
    code = getattr(error, "code", "")
    runs = [row for row in (task.get("knowledgeUsage") or {}).get("runs") or []
            if row.get("id") not in known_runs]
    if code not in {"timeout", "disconnected", "transient_service", "rate_limited"} or len(runs) != 1:
        return None
    run = runs[0]
    execution = task["execution"]
    thread = run.get("threadId")
    if (run.get("stage") != "review" or run.get("transport") != "cli" or run.get("status") != "failed"
            or not thread or execution.get("reviewThreadId") != thread
            or (task.get("sessions") or {}).get("review") != thread
            or run.get("cwd") != str(Path(task["worktree"]["path"]).resolve())):
        return None
    return {"runId": run["id"], "threadId": thread, "transportCode": code,
            "reviewRequest": copy.deepcopy(execution.get("reviewObligationRequest"))}


def _observations(report, checks, root):
    # Match each requested identity exactly once. A missing/skipped second
    # obligation need not discard a real observation on the first.
    rows = report.get("check_reviews")
    if not isinstance(rows, list):
        return []
    pairs = {(check["check_id"], check["scope"]) for check in checks}
    if any(not isinstance(row, dict) or not isinstance(row.get("check_id"), str)
           or not isinstance(row.get("scope"), str) or (row["check_id"], row["scope"]) not in pairs for row in rows):
        return []
    observations = []
    for check in checks:
        matches = [row for row in rows if (row["check_id"], row["scope"]) == (check["check_id"], check["scope"])]
        result = workflow_review_gate.review_check_results({"check_reviews": matches}, [check], root)
        if result:
            observations.append((check, result[0]))
    return observations


def _retain_negative_report(execution, record, report, receipt, errors, *, current_basis, at):
    """Rejected observations remain recheck inputs, never current Review evidence."""
    observation = recheck_rejections.diagnostic(
        execution_transport.review_candidate_checks(report), kind="review_rejected",
        message="；".join(errors) or "独立审查报告未被采用，负面发现需按当前候选逐项核实。",
        baseline=(record.get("candidate") or {}).get("context") or {},
        current_basis=current_basis, run=receipt, at=at, blockers=[])
    if not observation["negative_findings"]:
        return 0
    observation.update(errors=copy.deepcopy(errors), review_candidate=copy.deepcopy(record.get("candidate")))
    recheck_rejections.save(execution, observation, report)
    return len(observation["negative_findings"])


def run(c, task_id, generation, *, adopted_digest=None, expected_request=None, queued_gate=None, interrupted=None):
    initial = c.get_task_state_copy(task_id)
    execution = initial["execution"]
    automatic = execution.get("automaticRecovery") or {}
    repair = director_check_recovery.review_repair_request(initial) or {}
    publication = {"acceptance_fix": execution.get("mode") == "acceptance_fix",
                   "attachments": repair.get("attachments") or execution.get("attachments") or []}
    queued_review = execution.get("status") == "queued" and automatic.get("status") == "waiting_for_change"
    finished_repair = (execution.get("status") in {"needs_attention", "queued"} and automatic.get("status") == "armed"
                       and (execution.get("previousReview") or {}).get("verdict") == "needs_fix"
                       and bool((execution.get("implementationAttempt") or {}).get("reviewRepairKey")))
    initial_request = (_request(c, initial, active=True, interrupted=interrupted)
                       if adopted_digest is None else None)
    initial_continuation = _partial_review_recheck(c, initial, *initial_request) if initial_request else None
    if (interrupted is None and adopted_digest is None and queued_gate is None and initial.get("activeJob") == "execution"
            and _active_stage(initial) and automatic.get("generation") == generation
            and (queued_review or finished_repair) and initial_request and not initial_continuation
            and not automatic.get("readOnlyVerification") and c.automatic_recovery_authorized(initial, active=True)
            and c.can_handoff_required_review(copy.deepcopy(initial))):
        # A pure handoff completes in one ordinary Review. Mixed obligations
        # below may only collect evidence while separate gates remain open.
        with c.mutate_task(task_id) as live:
            direct = initial == live and c.automatic_recovery_authorized(live, active=True)
            if direct:
                live["execution"]["automaticRecovery"]["status"] = "armed"
        if direct:
            c.execution_job(task_id, "", retry_review_only=True,
                            handoff_generation=generation, **publication)
            return True
    request = (_adopted_request(c, initial, active=True) if adopted_digest is not None
               else initial_request)
    if queued_gate is not None:
        # launch_job has changed this one gate field from the admission state.
        before_queue = {**initial, "execution": {**execution, "status": "needs_attention"}}
        if execution.get("status") != "queued" or task_queue.reviewed_external_state_digest(before_queue) != queued_gate:
            request = None
    if request and request[0] != _candidate(c, initial):
        request = None
    continuation = _partial_review_recheck(c, initial, *request) if request else None
    if (request and interrupted and interrupted.get("candidate") == request[0]
            and interrupted.get("checks") == request[1]):
        continuation = continuation or interrupted.get("recheckContinuation")
    if adopted_digest is not None and (request != expected_request
            or not _adopted_request_matches(c, initial, adopted_digest, request)):
        request = None
    resume_thread = _resume_thread(c, initial, request, interrupted)
    known_runs = {row.get("id") for row in (initial.get("knowledgeUsage") or {}).get("runs") or []}
    with c.mutate_task(task_id) as task:
        execution = task["execution"]
        automatic = execution.get("automaticRecovery") or {}
        if (automatic.get("generation") != generation or task.get("activeJob") != "execution"
                or not c.automatic_recovery_authorized(task, active=True)):
            if execution.get("status") == "queued" and task.get("activeJob") == "execution" and automatic.get("generation") == generation:
                execution["status"] = "needs_attention"
            return False
        if not request or initial != task:
            if execution.get("status") == "queued":
                execution["status"] = "needs_attention"
            if (adopted_digest is not None and execution.get("phase") == "implementation"
                    and execution.get("status") == "needs_attention"):
                automatic.update(status="waiting_for_change", reason="候选或审查依据在排队期间有所变化，请按当前记录重新核对。")
            return False
        candidate, checks = request
        claim = str(uuid.uuid4())
        record = {"id": claim, "taskId": task_id, "generation": generation, "candidate": candidate,
                  "checks": checks, "startedAt": c.now_iso(), "status": "running",
                  "resultFingerprint": c.execution_result_fingerprint(task),
                  "previousReview": copy.deepcopy(execution.get("previousReview"))}
        if continuation:
            record["recheckContinuation"] = copy.deepcopy(continuation)
        if resume_thread:
            record["resumedFrom"] = interrupted["id"]
        else:
            # A fresh call satisfies the old reset request. A new reset raised
            # during this call remains set and prevents its continuation.
            execution.pop("requiresFreshReviewSession", None)
        if adopted_digest is not None:
            record["adoptionDigest"] = adopted_digest
        handoff_timing.resume(task, candidate.get("context") or {}, "review", record["startedAt"])
        handoff_timing.dispatch(task, candidate.get("context") or {}, handoff_timing.check_issues(checks),
                               "independent_reviewer", claim, record["startedAt"])
        execution.setdefault("evidenceReviewRuns", []).append(record)
        execution.update(status="running", phase="review")
        prior_run = (execution.get("lastCodexRun") or {}).get("runId")
        fingerprint = c.execution_result_fingerprint(task)
        old_recheck = copy.deepcopy(execution.get("blockerRecheck"))
        c.add_event(task, "候选改动已稳定，已将缺少的证据派给独立审查：" + "、".join(x["check_id"] for x in checks))
    report = None
    receipt = {}
    receipt_valid = False
    errors = []
    drift = False
    resume_delivery = False
    token = _review_request.set((task_id, checks))
    try:
        feedback = repair.get("feedback") or ""
        if continuation:
            feedback += ("\n本次仅续接上一轮 skipped 的独立检查。后续只读复核已定位可用资料，请按原批准范围独立核实；"
                         "复核只证明可以派审，不是检查通过证据。真实包、设备及人工验收条件继续保留。\n"
                         + json.dumps(continuation["result"], ensure_ascii=False))
        report = c.run_review(task_id, {}, changed_files=candidate["scope"],
            acceptance_feedback=feedback,
            feedback_images=repair.get("attachments") or [],
            prior_commit_findings=(initial["execution"].get("previousReview") or {}).get("findings") or [],
            timeout_seconds=c.ACCEPTANCE_FIX_REVIEW_TIMEOUT_SECONDS if repair else c.REVIEW_TIMEOUT_SECONDS,
            resume_thread=resume_thread)
        observed = c.get_task_state_copy(task_id)
        staged = copy.deepcopy(observed)
        state = staged["execution"]
        receipt = state.get("lastCodexRun") or {}
        errors = c.current_review_binding(staged, report)
        receipt_valid = bool(receipt.get("sessionSlot") == "review" and receipt.get("runId")
                             and receipt["runId"] != prior_run and receipt.get("finishedAt") and receipt.get("toolCompletions"))
        if not receipt_valid:
            errors.append("独立审查缺少本轮完整执行回执。")
        valid = not errors
        observations = (_observations(report, checks, Path(staged["worktree"]["path"]))
                        if valid and report.get("verdict") == "pass" and not report.get("findings") else [])
        results = [row for check, row in observations if check["review_only"]]
        fixes = bool(valid and report.get("verdict") == "needs_fix" and report.get("findings"))
        if not observations and not fixes and not errors:
            errors.append("独立审查未返回可登记的检查证据或有效返修发现。")
        completed = dict(status="complete" if observations or fixes else "incomplete", finishedAt=c.now_iso(),
                         report=copy.deepcopy(report), receipt=copy.deepcopy(receipt),
                         errors=copy.deepcopy(errors), observed=[check for check, _ in observations])
        if (state.get("evidenceReviewRuns") or [{}])[-1].get("id") == claim:
            state["evidenceReviewRuns"][-1].update(completed)
        if results:
            result = state["result"]
            import read_only_report_recovery
            for row in results:
                origin = read_only_report_recovery.review_row_origin(receipt, row)
                result["verification"], result["verification_history"] = verification_results.merge_verification(
                    result.get("verification"), [row], history=result.get("verification_history"),
                    context={**candidate["evidence_context"], "run_id": origin["runId"],
                             "recorded_at": origin["finishedAt"], "executor": "independent_review"})
        if observations:
            state["completionBlockers"] = c.execution_completion_blockers(
                staged, state["result"], c.worktree_change_snapshot(Path(staged["worktree"]["path"])), [])
            resume_delivery = not state["completionBlockers"]
        else:
            # The check ledger is independent of the review verdict. A finding
            # sends the task to repair while sibling scans keep their own routes.
            c.blocking_verification_checks(staged, state["result"])
        current_projection = c.check_projection_is_current(staged, candidate["context"])
        candidate_now = _candidate(c, observed)
        adoption_current = (adopted_digest is None or candidate_now == candidate
                            and _adopted_request_matches(c, observed, adopted_digest, (candidate_now, checks)))
        with c.mutate_task(task_id) as live:
            state = live["execution"]
            automatic = state.get("automaticRecovery") or {}
            if (live != observed or automatic.get("generation") != generation
                    or not c.automatic_recovery_authorized(live, active=True)
                    or live.get("activeJob") != "execution" or live.get("stage") != initial.get("stage")
                    or state.get("phase") != "review"
                    or state.get("status") != "running" or (state.get("evidenceReviewRuns") or [{}])[-1].get("id") != claim
                    or c.execution_result_fingerprint(live) != fingerprint or state.get("blockerRecheck") != old_recheck
                    or candidate_now != candidate or not adoption_current or (not current_projection and not fixes)):
                drift = True
                raise c.WorkflowError("审查期间候选或授权发生变化；旧报告已保留，按当前候选重新核实。")
            if observations:
                # All scans/projections ran outside the shared task lock. The
                # equality guard protects concurrent input, feedback and runs.
                for key in ("result", "completionBlockers", "recoveryIssueHistory"):
                    if key in staged["execution"]:
                        state[key] = staged["execution"][key]
            # A changed ancillary scan input cannot erase a valid repair
            # finding on the same reviewed source. Its projection waits.
            if current_projection:
                c.publish_check_projection(live, staged)
            saved = state["evidenceReviewRuns"][-1]
            saved.update(completed)
            rejected_count = (_retain_negative_report(state, saved, report, receipt, errors,
                current_basis=candidate_now["context"] if candidate_now else {}, at=c.now_iso())
                if receipt_valid and saved["status"] == "incomplete" else 0)
            received = [check for check, _ in observations]
            handoff_timing.ready(live, claim, handoff_timing.check_issues(received), c.now_iso())
            state.update(status="needs_attention", phase="review" if fixes else "implementation")
            if fixes:
                handoff_timing.detect(live, candidate.get("context") or {}, handoff_timing.findings(report), c.now_iso())
                state.update(review=report, reviewStatus="complete", reviewBindingErrors=[])
            else:
                state["recheckBlockers"] = state["forceBlockerRecheck"] = not resume_delivery
            automatic.update(status="armed", reason="独立审查已返回，继续核实其余证据及原检查。")
            c.add_event(live, "独立审查已返回具体发现，进入原返修流程。" if fixes else
                        f"独立审查报告未被采用，已保留 {rejected_count} 项负面发现供逐项复核。" if rejected_count else
                        f"独立审查已登记 {len(observations)} 项证据，继续核实其余检查。")
    except Exception as exc:
        with c.mutate_task(task_id) as live:
            state = live["execution"]
            saved = next((item for item in state.get("evidenceReviewRuns") or [] if item["id"] == claim), None)
            if saved and saved["status"] == "running":
                saved.update(status="rejected" if report is not None else "interrupted", finishedAt=c.now_iso())
                if report is not None:
                    rejected_errors = list(dict.fromkeys([*errors, str(exc)]))
                    saved.update(report=copy.deepcopy(report), receipt=copy.deepcopy(receipt), errors=rejected_errors)
                    if receipt_valid:
                        _retain_negative_report(state, saved, report, receipt, rejected_errors,
                                                current_basis={}, at=c.now_iso())
                elif continuation := _interrupted_call(live, known_runs, exc):
                    saved["continuation"] = continuation
                elif not resume_thread and initial["execution"].get("requiresFreshReviewSession"):
                    # No observed fresh call can satisfy an old reset.
                    state["requiresFreshReviewSession"] = True
                if (drift and state.get("phase") == "review" and state.get("status") == "running"
                        and state["evidenceReviewRuns"][-1].get("id") == claim
                        and (state.get("automaticRecovery") or {}).get("generation") == generation):
                    if c.automatic_recovery_authorized(live, active=True):
                        state.update(status="needs_attention", phase="implementation")
                        state["automaticRecovery"].update(status="armed")
                        c.add_event(live, "独立审查期间输入已变化；已保留旧报告，重新检查当前候选。", "warning")
                    elif state["automaticRecovery"].get("status") == "paused":
                        state.update(status="interrupted", phase="implementation")
                if drift:
                    return True
        raise
    finally:
        _review_request.reset(token)
    if resume_delivery:
        with c.LOCK:
            live = c.TASKS[task_id]
            if (not c.automatic_recovery_authorized(live, active=True)
                    or (live["execution"].get("automaticRecovery") or {}).get("generation") != generation):
                return True
        c.execution_job(task_id, "", retry_review_only=True, **publication)
    return True


def recheck_prompt(c, task):
    records = [row for row in (task.get("execution") or {}).get("evidenceReviewRuns") or []
               if row.get("status") == "complete" and row.get("observed") and row.get("taskId") == task["id"]]
    if not records:
        return ""
    candidate = _candidate(c, task)
    observations = []
    for record in records:
        if record.get("candidate") == candidate:
            for check, row in _observations(record["report"], record["checks"], Path(task["worktree"]["path"])):
                observations.append({"check_id": check["check_id"], "scope": check["scope"],
                                     "review_run": record["receipt"]["runId"], "result": row["result"],
                                     "references": row["evidence"], "review_only": check["review_only"]})
    if not observations:
        return ""
    return ("\n以下是当前候选已实际取得的独立审查证据。核实交接说明和其余标准；复合检查仍须取得其他部分的实际证据。\n"
            + json.dumps(observations, ensure_ascii=False))
