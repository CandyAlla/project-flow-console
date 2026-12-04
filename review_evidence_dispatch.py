"""Collect an independent check receipt while other implementation gates remain open."""
from __future__ import annotations

import copy
from contextvars import ContextVar
import json
import uuid
from pathlib import Path

import approved_plan
import director_check_recovery
import reviewed_worktree_adoption
import task_queue
import task_rules
import verification_results
import workflow_review_gate
import handoff_timing


_review_request = ContextVar("evidence_review_request", default=None)


def active_checks(task_id):
    # Request-local prompt/schema scope. A process restart or an unrelated
    # Review can never use this list to authorize an implementation gate.
    request = _review_request.get()
    return request[1] if request and request[0] == task_id else []


def _checks(task):
    execution = task.get("execution") or {}
    rows = (execution.get("checkResults") or {}).get("items") or []
    failed = {(row.get("check_id"), row.get("scope")) for row in rows
              if row.get("route") == "blocking" and row.get("status") == "failed"}
    issues = [*((execution.get("result") or {}).get("issues") or []),
              *((execution.get("recovery") or {}).get("issues") or [])]
    recheck = execution.get("blockerRecheck") or {}
    if not recheck.get("consumedAt"):
        for field in ("reportedResult", "result"):
            issues.extend((recheck.get(field) or {}).get("checks") or [])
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
        if any(issue.get("status") in {"open", "actionable"} and issue.get("id") == row.get("recovery_issue_id")
               and director_check_recovery.review_prerequisite(issue) for issue in issues):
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


def _request(c, task, *, active, current=None):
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
    for record in previous:
        if record.get("taskId") != task["id"] or record.get("candidate") != candidate:
            continue
        # Valid evidence survives another recovery cycle. Incomplete reports
        # may be retried once on a new authorization or against a new version.
        if record.get("status") == "complete":
            checks = [item for item in checks if item not in record.get("observed", [])]
        if record.get("generation") == generation and record.get("status") in {"complete", "incomplete"}:
            checks = [item for item in checks if item not in record["checks"]]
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
            expected_request=(last.get("candidate"), last.get("checks")))
    else:
        run(c, task["id"], generation)
    return True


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


def run(c, task_id, generation, *, adopted_digest=None, expected_request=None, queued_gate=None):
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
    if (adopted_digest is None and queued_gate is None and initial.get("activeJob") == "execution"
            and _active_stage(initial) and automatic.get("generation") == generation
            and (queued_review or finished_repair and _request(c, initial, active=True))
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
               else _request(c, initial, active=True))
    if queued_gate is not None:
        # launch_job has changed this one gate field from the admission state.
        before_queue = {**initial, "execution": {**execution, "status": "needs_attention"}}
        if execution.get("status") != "queued" or task_queue.reviewed_external_state_digest(before_queue) != queued_gate:
            request = None
    if request and request[0] != _candidate(c, initial):
        request = None
    if adopted_digest is not None and (request != expected_request
            or not _adopted_request_matches(c, initial, adopted_digest, request)):
        request = None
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
                  "checks": checks, "startedAt": c.now_iso(), "status": "running"}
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
    drift = False
    resume_delivery = False
    token = _review_request.set((task_id, checks))
    try:
        report = c.run_review(task_id, {}, changed_files=candidate["scope"],
            acceptance_feedback=repair.get("feedback") or "",
            feedback_images=repair.get("attachments") or [],
            prior_commit_findings=(initial["execution"].get("previousReview") or {}).get("findings") or [],
            timeout_seconds=c.ACCEPTANCE_FIX_REVIEW_TIMEOUT_SECONDS if repair else c.REVIEW_TIMEOUT_SECONDS)
        observed = c.get_task_state_copy(task_id)
        staged = copy.deepcopy(observed)
        state = staged["execution"]
        receipt = state.get("lastCodexRun") or {}
        errors = c.current_review_binding(staged, report)
        valid = (not errors and receipt.get("sessionSlot") == "review" and receipt.get("runId")
                 and receipt["runId"] != prior_run and receipt.get("finishedAt") and receipt.get("toolCompletions"))
        observations = (_observations(report, checks, Path(staged["worktree"]["path"]))
                        if valid and report.get("verdict") == "pass" and not report.get("findings") else [])
        results = [row for check, row in observations if check["review_only"]]
        fixes = bool(valid and report.get("verdict") == "needs_fix" and report.get("findings"))
        completed = dict(status="complete" if observations or fixes else "incomplete", finishedAt=c.now_iso(),
                         report=copy.deepcopy(report), receipt=copy.deepcopy(receipt),
                         observed=[check for check, _ in observations])
        if (state.get("evidenceReviewRuns") or [{}])[-1].get("id") == claim:
            state["evidenceReviewRuns"][-1].update(completed)
        if results:
            result = state["result"]
            result["verification"], result["verification_history"] = verification_results.merge_verification(
                result.get("verification"), results, history=result.get("verification_history"),
                context={**candidate["evidence_context"], "run_id": receipt["runId"],
                         "recorded_at": receipt["finishedAt"], "executor": "independent_review"})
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
                        f"独立审查已登记 {len(observations)} 项证据，继续核实其余检查。")
    except Exception:
        with c.mutate_task(task_id) as live:
            state = live["execution"]
            saved = next((item for item in state.get("evidenceReviewRuns") or [] if item["id"] == claim), None)
            if saved and saved["status"] == "running":
                saved.update(status="rejected" if report is not None else "interrupted", finishedAt=c.now_iso())
                if report is not None:
                    saved["report"] = copy.deepcopy(report)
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
