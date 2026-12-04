"""Transfer an already reviewed Git commit to device testing under explicit user authorization."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import commit_business_recheck
import commit_operations
import device_acceptance
import reviewed_external_commit
import task_queue
import task_rules


def _digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def _open_diagnostics(task, rows):
    """Only supplemental failed diagnostics can be carried. All contract checks keep their gates."""
    import reviewed_external_diagnostics

    execution = task["execution"]
    result = execution["result"]
    if result.get("outcome") != "ready_for_verification" or result.get("blockers"):
        return []
    if any(item.get("status") in {"open", "actionable"} for item in result.get("issues") or []):
        return []
    recheck = execution.get("blockerRecheck") or {}
    if recheck.get("status") != "complete" or not recheck.get("finishedAt"):
        return []
    pending = {}
    for row in rows:
        if row.get("route") != "blocking":
            continue
        key = row.get("recovery_issue_id")
        if (not key or key in pending or not row.get("record_id") or row.get("status") != "failed"
                or row.get("reason_category") != "failed" or not row.get("scope") or not row.get("evidence")
                or task_rules.check_binding(task, row["check_id"], row["scope"])):
            return []
        pending[key] = {"id": key, "recordId": row["record_id"], "checkId": row["check_id"],
                        "scope": row["scope"], "label": row.get("check") or row["check_id"],
                        "evidence": copy.deepcopy(row["evidence"])}
    if not pending:
        return []
    messages = execution.get("completionBlockers") or []
    if {message.partition(":")[0] for message in messages} != pending.keys():
        return []
    for issues in ((execution.get("recovery") or {}).get("issues"), (recheck.get("result") or {}).get("checks")):
        outstanding = [issue for issue in issues or [] if issue.get("status") not in {"resolved", "pending_verification"}]
        if ({issue.get("id") for issue in outstanding} != pending.keys()
                or any(issue.get("status") != "open" for issue in outstanding)):
            return []
    if not reviewed_external_diagnostics.qualifies(task, rows):
        return []
    return [pending[key] for key in sorted(pending)]


def _eligible(task, *, registered):
    execution = task.get("execution") or {}
    git = task.get("git") or {}
    if ("directorDecisionPending" in task or not device_acceptance.enabled(task) or not task.get("plan", {}).get("approved")
            or not task.get("ruleContract") or task_rules.validate_binding(task)
            or not device_acceptance.cases_for(task) or task.get("archivedAt") or task.get("manualCompletion")
            or execution.get("status") != "needs_attention" or task.get("verification", {}).get("approved")):
        return False
    if registered:
        return task.get("stage") == "verify" and git.get("committed") is True
    return (task.get("stage") == "execute" and not git.get("committed") and not task.get("activeJob")
            and task.get("jobState") not in {"queued", "running"}
            and not (task.get("deviceAcceptance") or {}).get("runs"))


def _registered_case_digest(task):
    current = device_acceptance.case_digest(task)
    receipt = task.get("reviewedExternalRegistration") or {}
    preparation = receipt.get("casePreparation")
    if preparation is None:
        return current
    plan = (task.get("deviceAcceptance") or {}).get("casePlan")
    if (isinstance(preparation, dict) and plan and preparation.get("preparedCases") == current
            and preparation.get("planDigest") == _digest(plan)):
        return preparation.get("registeredCases")
    return None


def _restore_registered_cases(observed, expected_digest):
    """Use only byte-equivalent original requirements for diagnostics, on the caller's private copy."""
    device = observed["deviceAcceptance"]
    result = observed["execution"]["result"]
    for plan in [device.get("casePlan"), *reversed(device.get("casePlanHistory") or [])]:
        if isinstance(plan, dict) and isinstance(plan.get("originalCases"), list):
            result["manual_cases"] = plan["originalCases"]
            if device_acceptance.case_digest(observed) == expected_digest:
                return True
    return False


def case_preparation_source(c, task):
    """A normal case reorganization can only carry an authorization that is still current."""
    if not authorized_for_device(c, task):
        raise c.WorkflowError("登记的提交、检查或用例已变化，请先核对原登记依据，再整理设备用例。")
    return _registered_case_digest(task)


def record_case_preparation(task, registered_cases):
    # Called by the validated case-plan transaction immediately after installing
    # its normalized cases. Preserve the original decision and scope across later preparations.
    receipt = task["reviewedExternalRegistration"]
    receipt.setdefault("registeredStateDigest", receipt["stateDigest"])
    receipt["casePreparation"] = {"registeredCases": registered_cases,
                                  "preparedCases": device_acceptance.case_digest(task),
                                  "planDigest": _digest(task["deviceAcceptance"]["casePlan"])}
    receipt["stateDigest"] = task_queue.reviewed_external_state_digest(task)


def candidate(c, task, *, registered=False):
    if not _eligible(task, registered=registered):
        return None
    return _observe(c, task, registered=registered, state_digest=task_queue.reviewed_external_state_digest(task))


def _observe(c, task, *, registered, state_digest):
    root = Path(task["worktree"]["path"])
    status = c.git_status(root)
    if status["entries"] or c.unfinished_git_operation(root):
        return None
    review = reviewed_external_commit.find_review(c, task, status)
    if not review:
        return None
    c.require_plan_unblocked(task)
    commit_business_recheck.require_current(c, task)
    case_digest = _registered_case_digest(task) if registered else device_acceptance.case_digest(task)
    if not case_digest:
        return None
    # Recompute on a copy. The immutable receipt must never depend on a stale UI projection.
    observed = copy.deepcopy(task)
    if (registered and (task.get("reviewedExternalRegistration") or {}).get("casePreparation")
            and not _restore_registered_cases(observed, case_digest)):
        return None
    execution = observed["execution"]
    c.blocking_verification_checks(observed, execution["result"])
    rows = execution["checkResults"]["items"]
    blockers = _open_diagnostics(observed, rows)
    if not blockers:
        return None
    if registered:
        state_digest = (task.get("reviewedExternalRegistration") or {}).get("registeredStateDigest", state_digest)
    basis = {"task": task["id"], "git": status["digest"], "review": review["id"], "blockers": blockers,
             "cases": case_digest, "platforms": device_acceptance.required_platforms(task),
             "recheck": execution["blockerRecheck"]["finishedAt"], "state": state_digest}
    return {"head": status["head"], "digest": _digest(basis), "reviewId": review["id"], "blockers": blockers,
            "blockerIds": [item["id"] for item in blockers]}


def _matches(payload, view):
    return bool(view and all(view.get(key) and payload.get(key) == view[key] for key in ("digest", "head", "reviewId", "blockerIds")))


def register(c, task_id, payload):
    reason = payload.get("reason")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 4000:
        raise c.WorkflowError("请说明为何保留所列失败并转入真机验收。")
    with c.GIT_WRITE_LOCK, c.checkout_git_operation(task_id):
        task = c.get_task_state_copy(task_id)
        c.require_current_director_decision(task)
        prior = task.get("reviewedExternalRegistration") or {}
        if (device_acceptance.pending(task) and (task.get("git") or {}).get("commitId") == prior.get("head")
                and prior.get("reason") == reason.strip() and _matches(payload, prior)):
            if not authorized_for_device(c, task):
                raise c.WorkflowError("此提交已经登记，但当前依据已变化，请重新核对任务。")
            return prior["head"]
        view = candidate(c, task)
        if not _matches(payload, view):
            raise c.WorkflowError("提交、独立审查或阻塞清单已经变化，请重新核对已有提交。")
        root = Path(task["worktree"]["path"])
        status = c.git_status(root)
        message = c.command_ok(["git", "show", "-s", "--format=%s", view["head"]], root)
        with c.mutate_task(task_id) as live:
            c.require_current_director_decision(live)
            if (not _eligible(live, registered=False) or commit_operations.task_binding(live) != commit_operations.task_binding(task)
                    or status["head"] != view["head"] or status["entries"] or c.git_status(root)["digest"] != status["digest"]
                    or c.unfinished_git_operation(root)):
                raise c.WorkflowError("登记期间任务或 Git 状态已变化，请重新核对。")
            now = c.now_iso()
            live["reviewedExternalRegistration"] = {**view, "taskId": task_id, "authorizedBy": "user",
                                                   "reason": reason.strip(), "at": now,
                                                   "stateDigest": task_queue.reviewed_external_state_digest(live)}
            live["git"] = {**status, "committed": True, "commitId": view["head"], "message": message,
                           "commitSource": "reviewed_external", "confirmedAt": now}
            device_acceptance.after_commit(live, now)
            c.add_event(live, f"已登记受审外部提交 {view['head'][:12]}，保留 {len(view['blockers'])} 项诊断，等待候选包真机验收。", "info")
        return view["head"]


def authorized_for_device(c, task):
    receipt = task.get("reviewedExternalRegistration") or {}
    if (not receipt or task.get("git", {}).get("commitSource") != "reviewed_external"
            or receipt.get("head") != task["git"].get("commitId") or receipt.get("head") != task["git"].get("head")
            or receipt.get("stateDigest") != task_queue.reviewed_external_state_digest(task)):
        return False
    return _matches(receipt, candidate(c, task, registered=True))


def require_result(c, task, run_ids):
    receipt = task.get("reviewedExternalRegistration") or {}
    verification = task.get("verification") or {}
    suspended = (task.get("deviceAcceptance") or {}).get("suspendedExternalApproval") or {}
    sealed = verification if verification.get("approved") else suspended
    # Device approval may have resolved issues. Check every current business fact against
    # the post-approval seal, then re-observe the original Git, review and diagnostic files.
    if sealed:
        observed = {**task, "verification": sealed}
        if (sealed.get("approved") is True and sealed.get("source") == "device_acceptance"
                and sealed.get("runIds") == run_ids and receipt.get("acceptedStateDigest")
                and receipt["acceptedStateDigest"] == task_queue.reviewed_external_state_digest(observed)
                and receipt.get("head") == task["git"].get("head") == task["git"].get("commitId")
                and _matches(receipt, _observe(c, task, registered=True, state_digest=receipt["stateDigest"]))):
            return receipt
    elif authorized_for_device(c, task):
        return receipt
    raise c.WorkflowError("登记的提交、审查或诊断依据已变化，请重新核实当前提交。")
