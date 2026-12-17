"""Continue an explicitly started task through independent Review.

Each worker owns a small batch. Further local work is queued automatically,
without approving a result, refreshing user authorization, or resetting history.
Legacy tasks keep their existing policy until the user starts execution again.
"""
from __future__ import annotations

import director_check_recovery
import director_scope_correction
import implementation_checkpoint
import review_evidence_dispatch
import review_repair_window
import recovery_inputs
import recovery_progress
import task_usage
import workflow_decision

POLICY = "until_review_v1"
BATCH_STEPS = 6
MAX_IMPLEMENTATION_INTERRUPTS = 3


def enabled(execution: dict) -> bool:
    return (execution.get("automaticRecovery") or {}).get("policy") == POLICY


def external_gap(execution: dict) -> bool:
    return bool(recovery_inputs.pure_external_issues(execution))


def hold_no_progress(c, task_id: str, generation: str) -> bool:
    """Stop repeated successful calls with no verified closure, keeping all gates."""
    current = c.get_task_copy(task_id)
    state = (current.get("execution") or {}).get("automaticRecovery") or {}
    if state.get("generation") != generation or not recovery_progress.stalled(state):
        return False
    if ((current.get("execution") or {}).get("status") == "complete"
            or not c.automatic_recovery_authorized(current, active=True)):
        return False
    with c.mutate_task(task_id) as live:
        automatic = live["execution"].get("automaticRecovery") or {}
        if (automatic.get("generation") != generation or not recovery_progress.stalled(automatic)
                or automatic.get("stopReason") not in {None, "", "no_progress"}
                or live["execution"].get("status") == "complete"
                or not c.automatic_recovery_authorized(live, active=True)):
            return False
        automatic.update(status="waiting_for_change", stopReason="no_progress", nextRetryAt=None,
            fingerprint=c.automatic_recovery_fingerprint(live),
            reason=recovery_progress.stop_reason(automatic))
        live["execution"]["status"] = "needs_attention"
        c.add_event(live, automatic["reason"], "warning")
    return True


def record_readonly_progress(c, task_id: str, generation: str, before: dict) -> None:
    """Bound malformed report and reclassification loops separately from transport."""
    current = c.get_task_copy(task_id)
    execution = current.get("execution") or {}
    state = execution.get("automaticRecovery") or {}
    if (state.get("generation") != generation or not c.automatic_recovery_authorized(current, active=True)
            or state.get("status") in {"retry_scheduled", "retrying", "retry_exhausted", "paused"}):
        return
    after = c.automatic_recovery_progress_snapshot(task_id)
    with c.mutate_task(task_id) as live:
        automatic = live["execution"].get("automaticRecovery") or {}
        if (automatic.get("generation") != generation or not c.automatic_recovery_authorized(live, active=True)
                or automatic.get("status") in {"retry_scheduled", "retrying", "retry_exhausted", "paused"}
                or automatic.get("stopReason") in {"execution_budget", "token_budget"}):
            return
        recovery_progress.record_readonly(automatic, before, after, at=c.now_iso())


def finish_resumed_repair(c, task_id: str, generation: str) -> None:
    """Only a resumed repair with a saved start can complete a progress receipt."""
    state = c.get_task_copy(task_id)["execution"].get("automaticRecovery") or {}
    pending = state.get("pendingRepairProgress") or {}
    if (state.get("generation") == generation and pending.get("repair") == state.get("repairs")
            and isinstance(pending.get("before"), dict)):
        c.record_automatic_recovery_progress(task_id, generation, pending["before"], review=True)


def clean_review_target(c, root, value: str) -> bool:
    """An untouched consumer may need repair; other work's edits remain protected.

    Read bytes/mode as well as the index, including assume-unchanged files.
    This permits investigation/repair, never staging or claiming ownership.
    """
    relative = c.write_ownership.relative_path(value, root)
    if not relative:
        return False
    try:
        observed = c.check_dependencies.manifest(root, [relative])
        baseline = c.check_dependencies.manifest(root, [relative], revision="HEAD")
        if observed != baseline or baseline.get(relative, ("",))[0] not in {"100644", "100755"}:
            return False
        def git(*args):
            return c.subprocess.run(["git", "--no-optional-locks", "--literal-pathspecs", *args],
                cwd=root, check=True, capture_output=True, timeout=30).stdout
        index = git("ls-files", "--stage", "-z", "--", relative).split(b"\0")
        tree = git("ls-tree", "-z", "HEAD", "--", relative).split(b"\0")
        if len(index) != 2 or len(tree) != 2 or index[-1] or tree[-1]:
            return False
        imeta, ipath = index[0].split(b"\t", 1)
        tmeta, tpath = tree[0].split(b"\t", 1)
        mode, blob, stage = imeta.split()
        tmode, kind, tblob = tmeta.split()
        return stage == b"0" and kind == b"blob" and (mode, blob, ipath) == (tmode, tblob, tpath)
    except (OSError, ValueError, c.subprocess.SubprocessError):
        return False


def schedule(c, task: dict, *, reason: str = "") -> bool:
    execution = task.get("execution") or {}
    if (not enabled(execution) or not c.automatic_recovery_authorized(task, active=True)
            or recovery_progress.stalled(execution.get("automaticRecovery") or {})):
        return False
    state = execution["automaticRecovery"]
    batch = int(state.get("continuationBatches") or 0) + 1
    delay = min(300, 30 * (2 ** min(batch - 1, 4)))
    state.update(status="continuation_scheduled", continuationBatches=batch,
                 nextRetryAt=c.time.time() + delay,
                 reason=reason or f"本批处理已保存，约 {delay} 秒后自动继续检查、修复及独立 Review；无需再次确认。")
    c.add_event(task, state["reason"], "info")
    return True


def recover_interrupted_implementation(c, task: dict, exc: Exception) -> bool:
    execution = task.get("execution") or {}
    retryable = isinstance(exc, c.PartialWorkflowError) or (
        isinstance(exc, c.ExecutionServiceError)
        and exc.code in {"transient_service", "timeout", "disconnected", "rate_limited"})
    if execution.get("phase") != "implementation" or not retryable:
        return False
    if (isinstance(exc, c.ExecutionServiceError) and exc.code == "timeout"
            and review_repair_window.exhausted(task) and review_repair_window.hard_timeout(exc)
            and enabled(execution) and c.automatic_recovery_authorized(task, active=True)):
        reason = "定向修复的收口窗口已用完，尚未取得完整实施报告。已保留修改和原审查问题，等待新修改或明确续接。"
        # Reopen the original needs-fix Review, never create a new Review result.
        execution.update(status="needs_attention", phase="review", reviewStatus="complete",
                         review=review_repair_window.pending_review(execution))
        execution["automaticRecovery"].update(status="waiting_for_change", nextRetryAt=None,
            reason=reason, fingerprint=c.automatic_recovery_fingerprint(task))
        c.add_event(task, reason, "warning")
        return True
    review_repair = bool(review_repair_window.finding_key(task)
                         and (execution.get("implementationAttempt") or {}).get("reviewRepairKey"))
    automatic = execution.get("automaticRecovery") or {}
    if enabled(execution) and c.automatic_recovery_authorized(task, active=True):
        attempts = int(automatic.get("implementationInterruptions") or 0) + 1
        automatic["implementationInterruptions"] = attempts
        if attempts >= MAX_IMPLEMENTATION_INTERRUPTS:
            automatic.update(status="waiting_for_change", stopReason="transport_exhausted", nextRetryAt=None,
                fingerprint=c.automatic_recovery_fingerprint(task),
                reason="实施连续中断，自动续接次数已用完；当前修改和失败记录保留，等待恢复连接后明确重试。")
            execution["status"] = "needs_attention"
            c.add_event(task, automatic["reason"], "warning")
            return True
    if not schedule(c, task, reason=("Review 定向修复中断；稍后核对已保存的改动和命令回执，继续处理剩余问题。"
                                    if review_repair else "实施调用中断，已保留实际改动；稍后从当前文件重新核对并续修，不重放已完成步骤。")):
        return False
    execution["automaticRecovery"]["resumeKind"] = "review_repair" if review_repair else "implementation"
    execution["resumeFromCheckpoint"] = True
    return True


def restore(c, task: dict) -> bool:
    """Recover a service restart, never a user's paused or legacy task."""
    execution = task.get("execution") or {}
    state = execution.get("automaticRecovery") or {}
    if state.get("stopReason") in task_usage.BUDGET_STOPS:
        return False
    if director_scope_correction.restore(c, task):
        return True
    if (not enabled(execution) or not state.get("enabled")
            or state.get("status") == "paused" and not state.get("interruptedByShutdown")
            or execution.get("status") not in {"queued", "running", "interrupted"}):
        return False
    candidate = c.copy.deepcopy(task)
    automatic = candidate["execution"]["automaticRecovery"]
    automatic.update(status="armed")
    automatic.pop("interruptedByShutdown", None)
    candidate["execution"]["status"] = "interrupted"
    error = c.ExecutionServiceError("本地服务重启，继续核对已保存的执行现场。", code="disconnected")
    recovered = (c.schedule_execution_transport_retry(candidate, error)
                 or recover_interrupted_implementation(c, candidate, error))
    if not recovered:
        return False
    task.update(candidate)
    return True


def run(c, task_id: str) -> None:
    initial = c.get_task_copy(task_id)
    state = (initial.get("execution") or {}).get("automaticRecovery") or {}
    generation = state.get("generation")
    if state.get("status") in {"continuation_scheduled", "waiting_for_change", "retry_scheduled", "retrying"}:
        return
    if (state.get("pendingRepairProgress") and initial["execution"].get("phase") == "review"
            and initial["execution"].get("reviewStatus") == "complete"):
        finish_resumed_repair(c, task_id, generation)
    for _ in range(BATCH_STEPS):
        task = c.get_task_copy(task_id)
        execution = task.get("execution") or {}
        state = execution.get("automaticRecovery") or {}
        if (state.get("generation") != generation
                or not c.automatic_recovery_authorized(task, active=True)
                or execution.get("status") == "complete"
                or c.hold_delivery_recovery(task_id, generation)):
            return
        if hold_no_progress(c, task_id, generation) or c.hold_stalled_review(task_id):
            return
        if task_usage.blocked(task):
            # Stop before consuming a repair, archiving a review or creating a
            # new attempt. The runner also checks under lock at admission.
            c.require_task_token_budget(task_id)
        decision = workflow_decision.decide(task, inside=True)
        if decision["action"] in {"stop", "pause", "closed", "analysis", "decision"}:
            return
        if decision["action"] == "external":
            context = c.execution_recheck_context(task, c.git_status(c.Path(task["worktree"]["path"])))
            if recovery_inputs.should_hold_external(task, context):
                return
        feedback = str(state.get("feedback") or "")
        if c.automatic_rule_review_recovery_eligible(task, active=True):
            progress_before = c.automatic_recovery_progress_snapshot(task_id)
            # A malformed/mismatched review is still review work. Retain every
            # original report while allowing a fresh read-only attempt.
            with c.mutate_task(task_id) as live:
                if (live["execution"]["automaticRecovery"].get("generation") != generation
                        or not c.automatic_recovery_authorized(live, active=True)):
                    return
                live["execution"]["automaticRecovery"]["ruleReviewRetries"] = 0
            c.run_automatic_rule_review_recovery(task_id)
            record_readonly_progress(c, task_id, generation, progress_before)
            continue
        if execution.get("phase") == "review" and execution.get("reviewStatus") == "complete":
            findings = (execution.get("review") or {}).get("findings") or []
            if (not findings and (execution.get("review") or {}).get("verdict") != "pass") or any(not isinstance(item, dict) or not all(isinstance(item.get(key), str) and item[key].strip()
                       for key in ("file", "title", "detail"))
                   or type(item.get("line")) is not int or item["line"] < 1 for item in findings):
                progress_before = c.automatic_recovery_progress_snapshot(task_id)
                # Missing review coordinates are a report defect, not a new
                # product decision. Ask the independent reviewer to complete it.
                with c.mutate_task(task_id) as live:
                    if (live["execution"]["automaticRecovery"].get("generation") != generation
                            or not c.automatic_recovery_authorized(live, active=True)):
                        return
                    live["execution"].setdefault("reviewRepairHistory", []).append({
                        "time": c.now_iso(), "generation": generation, "review": c.copy.deepcopy(execution["review"]),
                        "reason": "补齐审查发现的文件与行号，保留原问题，不修改业务范围。"})
                    live["execution"]["requiresFreshReviewSession"] = True
                current = c.get_task_copy(task_id)
                basis = c.execution_recheck_context(current, c.git_status(c.Path(current["worktree"]["path"])))
                guard = {"generation": generation, "basis": basis, "feedback": "",
                         "resultFingerprint": c.execution_result_fingerprint(current),
                         "fingerprint": c.blocker_recovery.recheck_fingerprint(current, basis, "")}
                c.execution_job(task_id, "", retry_review_only=True,
                    acceptance_fix=execution.get("mode") == "acceptance_fix",
                    attachments=execution.get("attachments") or [], transport_guard=guard)
                record_readonly_progress(c, task_id, generation, progress_before)
                continue
        if c.automatic_review_recovery_eligible(task, active=True):
            c.run_automatic_review_recovery(task_id)
            current = c.get_task_copy(task_id)
            if (current["execution"]["automaticRecovery"].get("reviewRepairBlockedReason")):
                return  # Real ownership/scope uncertainty still needs evidence.
            continue
        if not c.automatic_recovery_eligible(task, active=True):
            return
        if director_scope_correction.handoff(c, task, generation):
            return
        if decision["requiresReview"]:
            if c.can_handoff_required_review(c.copy.deepcopy(task)):
                c.execution_job(task_id, "", retry_review_only=True,
                    acceptance_fix=execution.get("mode") == "acceptance_fix",
                    attachments=execution.get("attachments") or [])
                continue
        if director_check_recovery.wait_for_required_review(c, task, generation):
            return
        if review_evidence_dispatch.pending(c, task, active=True):
            if review_evidence_dispatch.run(c, task_id, generation):
                continue
        direct = c.prepare_direct_check_recovery(task_id, generation)
        if not direct:
            with c.mutate_task(task_id) as live:
                automatic = live["execution"]["automaticRecovery"]
                if automatic.get("generation") != generation or not c.automatic_recovery_authorized(live, active=True):
                    return
                automatic["checks"] = int(automatic.get("checks") or 0) + 1
                automatic.update(status="checking", reason="自动核实当前问题；按已批准范围继续实施或进入 Review。")
                live["execution"]["recheckBlockers"] = True
            recheck_before = c.automatic_recovery_progress_snapshot(task_id)
            if not c.recheck_execution_blockers(task_id, feedback):
                current = c.get_task_copy(task_id)
                state = current["execution"].get("automaticRecovery") or {}
                if (state.get("generation") != generation or not c.automatic_recovery_authorized(current, active=True)
                        or state.get("stopReason") in {"report_recovery", "execution_budget", "token_budget"}
                        or state.get("status") in {"retry_scheduled", "retrying", "retry_exhausted", "paused"}):
                    return
                if director_scope_correction.handoff(c, current, generation):
                    return
                if review_evidence_dispatch.pending(c, current, active=True):
                    if review_evidence_dispatch.run(c, task_id, generation):
                        continue
                recheck_after = c.automatic_recovery_progress_snapshot(task_id)
                with c.mutate_task(task_id) as live:
                    automatic = live["execution"]["automaticRecovery"]
                    if automatic != state or not c.automatic_recovery_authorized(live, active=True):
                        return
                    if director_check_recovery.local_checks(current["execution"]):
                        automatic.update(status="waiting_for_change", stopReason="local_check_evidence",
                            fingerprint=c.automatic_recovery_fingerprint(live),
                            reason="检查仍缺本地复测或归属证据，保留原门禁并等待核对。")
                    elif external_gap(current["execution"]):
                        automatic.update(status="waiting_for_change", stopReason="external_input",
                            fingerprint=c.automatic_recovery_fingerprint(live),
                            reason="仍缺本地无法取得的必要输入；已保留具体缺口，其余工作和已确认决定不重做。")
                        context = c.execution_recheck_context(live, c.git_status(c.Path(live["worktree"]["path"])))
                        basis = recovery_inputs.external_wait_snapshot(live, context, feedback)
                        if basis:
                            automatic["externalWaitBasis"] = basis
                    else:
                        recovery_progress.record_readonly(automatic, recheck_before, recheck_after, at=c.now_iso())
                        if not recovery_progress.stalled(automatic):
                            schedule(c, live)
                hold_no_progress(c, task_id, generation)
                return
        task = c.get_task_copy(task_id)
        if ((task["execution"].get("automaticRecovery") or {}).get("generation") != generation
                or not c.automatic_recovery_authorized(task, active=True)
                or c.hold_delivery_recovery(task_id, generation)):
            return
        execution = task["execution"]
        if not direct and director_check_recovery.wait_for_required_review(c, task, generation):
            return
        if c.resume_rechecked_verification(task_id, fast=execution.get("flowMode") == "fast"):
            continue  # A Review finding can return to implementation in this batch.
        # A model-based recheck can spend the last call in this same iteration.
        # Let local verification above finish before admitting another writer.
        c.require_task_token_budget(task_id)
        progress_before = c.automatic_recovery_progress_snapshot(task_id)
        with c.mutate_task(task_id) as live:
            automatic = live["execution"]["automaticRecovery"]
            if automatic.get("generation") != generation or not c.automatic_recovery_authorized(live, active=True):
                return
            automatic["repairs"] = int(automatic.get("repairs") or 0) + 1
            automatic["pendingRepairProgress"] = {"before": progress_before, "repair": automatic["repairs"]}
            automatic.update(status="repairing", reason="继续修复并重跑受影响检查，之后执行独立 Review。")
        worker = c.quick_execution_job if execution.get("flowMode") == "fast" else c.execution_job
        worker(task_id, feedback, acceptance_fix=execution.get("mode") == "acceptance_fix",
               attachments=execution.get("attachments") or [])
        current = c.get_task_copy(task_id)
        current_state = current["execution"].get("automaticRecovery") or {}
        if current_state.get("status") not in {"retry_scheduled", "retrying", "retry_exhausted", "continuation_scheduled", "paused"}:
            c.record_automatic_recovery_progress(task_id, generation, progress_before, review=True)
    if hold_no_progress(c, task_id, generation) or c.hold_stalled_review(task_id):
        return
    with c.mutate_task(task_id) as live:
        if (live["execution"]["automaticRecovery"].get("generation") == generation
                and (c.automatic_recovery_eligible(live, active=True)
                     or (live["execution"].get("status") == "needs_attention"
                         and live["execution"].get("phase") == "review"
                         and live["execution"].get("reviewStatus") == "complete"))):
            schedule(c, live)


def resume(c, task_id: str, generation: str) -> None:
    if c.hold_delivery_recovery(task_id, generation):
        return
    with c.mutate_task(task_id) as task:
        state = task["execution"].get("automaticRecovery") or {}
        if (state.get("generation") != generation or state.get("status") != "continuation_scheduled"
                or not c.automatic_recovery_authorized(task, active=True)):
            return
        kind = state.get("resumeKind", "")
        if kind == "review_repair":
            reason = review_repair_window.resume_scope_problem(c, task)
            if reason:
                execution = task["execution"]
                execution.update(status="needs_attention", phase="review", reviewStatus="complete",
                                 review=review_repair_window.pending_review(execution))
                state.update(status="waiting_for_change", nextRetryAt=None, reason=reason,
                             reviewRepairBlockedReason=reason, fingerprint=c.automatic_recovery_fingerprint(task))
                state.pop("resumeKind", None)
                c.add_event(task, reason, "warning")
                return
        if kind in {"implementation", "review_repair"}:
            reason = implementation_checkpoint.problem(c, task)
            if reason:
                implementation_checkpoint.pause(c, task, reason)
                return
        state.pop("resumeKind", None)
        implementation = kind in {"implementation", "review_repair"}
        task["execution"]["status"] = "partial" if implementation else "needs_attention"
        state.update(status="armed", nextRetryAt=None)
        execution = c.copy.deepcopy(task["execution"])
    feedback = str(execution["automaticRecovery"].get("feedback") or "")
    if kind == "review_repair":
        current = c.get_task_copy(task_id)
        c.execution_job(task_id, feedback, acceptance_fix=execution.get("mode") == "acceptance_fix",
                        attachments=execution.get("attachments") or [],
                        repair_guard={"generation": generation, "fingerprint": c.review_repair_input_fingerprint(current)})
    elif implementation:
        worker = c.quick_execution_job if execution.get("flowMode") == "fast" else c.execution_job
        worker(task_id, feedback,
               acceptance_fix=execution.get("mode") == "acceptance_fix",
               attachments=execution.get("attachments") or [])
    if implementation:
        finish_resumed_repair(c, task_id, generation)
    # launch_job invokes the common driver after this target returns.


def poll(c) -> None:
    with c.LOCK:
        candidates = [(task["id"], task["execution"]["automaticRecovery"].get("generation"))
                      for task in c.TASKS.values()
                      if (task.get("execution", {}).get("automaticRecovery") or {}).get("status") == "continuation_scheduled"]
    for task_id, generation in candidates:
        try:
            if c.hold_idle_task_token_budget(task_id) or c.hold_delivery_recovery(task_id):
                continue
            with c.LOCK:
                task = c.TASKS.get(task_id) or {}
                state = (task.get("execution") or {}).get("automaticRecovery") or {}
                due = state.get("nextRetryAt")
                if (state.get("generation") != generation or state.get("status") != "continuation_scheduled"
                        or not isinstance(due, (float, int)) or due > c.time.time()
                        or not c.automatic_recovery_authorized(task)):
                    continue
                c.launch_job(task_id, "execution", lambda identity=task_id, epoch=generation:
                             resume(c, identity, epoch))
        except (OSError, ValueError, c.WorkflowError):
            # Keep the durable due record if the checkout or queue is busy.
            continue
