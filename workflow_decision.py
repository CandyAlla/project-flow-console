"""Read-only next-step projection and replay keys for the existing controllers.

This module has no I/O. In particular, a recommended action grants no permission.
Consumers still validate the checkout, the authorization and the live evidence.
"""
from __future__ import annotations

import hashlib
import json

import director_plan
import recovery_inputs
import recovery_progress


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), default=str).encode()).hexdigest()


def _rows(items):
    return [row for row in items if isinstance(row, dict)] if isinstance(items, list) else []


def _freshness(row):
    value = row.get("freshness")
    return value.get("status") if isinstance(value, dict) else ""


def evidence_version(task):
    execution = task.get("execution") or {}
    checks = execution.get("checkResults") or {}
    git = task.get("git") or {}
    plan = task.get("plan") or {}
    worktree = task.get("worktree") or {}
    rows = [[r.get("check_id"), r.get("scope"), r.get("route"), r.get("status"), r.get("record_id"), _freshness(r)]
            for r in _rows(checks.get("items"))]
    return _digest([
        (task.get("sourceRead") or {}).get("revision"), (task.get("discussion") or {}).get("evidenceReviewBasis"),
        (task.get("ruleContract") or {}).get("digest"), plan.get("ruleContractDigest"),
        plan.get("localArtifactDigests"), [worktree.get(k) for k in ("path", "base", "branch", "dispatchCommit")],
        git.get("head"), git.get("digest"), git.get("commitId"),
        execution.get("taskChangedFileFingerprints"), checks.get("basis"),
        sorted(rows, key=str),
    ])


def decide(task, *, inside=False):
    """'inside' is the current worker asking about its next action, never a second worker."""
    e = task.get("execution") or {}
    state = e.get("automaticRecovery") or {}
    review = e.get("review") or {}
    rows = _rows((e.get("checkResults") or {}).get("items"))
    blocking = [r for r in rows if r.get("route") == "blocking"]
    independent = [r for r in blocking if r.get("next_step") == "independent_review"]
    recheck = e.get("blockerRecheck") or {}
    dispatch = recheck.get("dispatch") or {}
    stage = task.get("stage")
    stop = state.get("stopReason")
    managed = bool(task.get("directorRequirementId"))
    projection = {
        "evidenceVersion": evidence_version(task),
        "checkIds": sorted({r["check_id"] for r in blocking if isinstance(r.get("check_id"), str)}),
        "requiresReview": bool(independent),
        "reused": [{"id": r.get("issueId"), "kind": r.get("reuseKind")} for r in _rows(dispatch.get("reusedIssues"))],
        "lastCheck": recheck.get("finishedAt") or "",
        "unchanged": bool((e.get("recovery") or {}).get("unchanged") or recheck.get("reusedAt")),
        "changedInputs": dispatch.get("changedInputs") or [],
        "invalidated": [{"id": r.get("check_id"), "scope": r.get("scope"), "reason": r.get("reason")}
                        for r in rows if _freshness(r) in {"unknown", "stale"}],
        "pendingAcceptance": sum(r.get("route") == "verification" for r in rows),
        "controller": "总监" if managed else "普通任务",
    }

    def step(action, reason, owner="控制台", grant="无新增授权"):
        return dict(projection, action=action, reason=str(reason)[:800], owner=owner, authorization=grant)

    if task.get("archivedAt") or (task.get("manualCompletion") or {}).get("at"):
        return step("closed", "保留原检查与验收记录，停止派发。")
    if task.get("activeJob") and not inside:
        return step("running", "已有任务排队或运行，请等待当前结果。")
    if "directorDecisionPending" in task:
        return step("decision", "业务规则已改变，先复核影响范围。", "产品负责人")
    if stage == "discuss":
        source = task.get("sourceRead") or {}
        discussion = task.get("discussion") or {}
        result = discussion.get("result") or {}
        if source and (source.get("status") != "ready" or discussion.get("sourceRevision") != source.get("revision")):
            return step("source", "核对最新需求正文和附件，再继续只读分析。", "需求负责人")
        if discussion.get("error"):
            return step("attention", discussion["error"], "任务负责人")
        if result.get("questions") or result.get("blocking_issues"):
            return step("clarify", "补充影响判断的决定或材料，已核实项沿用原依据。", "需求负责人")
        unresolved = [r for r in _rows(result.get("technical_checks")) if r.get("status") == "blocked"]
        if unresolved:
            return step("clarify", unresolved[0].get("next_action") or "先补齐实施前必需的技术依据。", "技术负责人")
    if director_plan.analysis_only(task):
        return step("analysis", "查看分析结论，可继续只读提问。此任务不会实施。", "需求负责人", "只读")
    if stage == "discuss":
        grant = (task.get("manualContinuation") or {}).get("direct") or {}
        if grant.get("status") == "attention":
            return step("attention", grant.get("error") or "核对自动衔接条件。", "任务负责人")
        if managed or (director_plan.adaptive(task) and grant.get("status") in {"armed", "preparing", "full_plan"}):
            if (task.get("discussion") or {}).get("localPlanBasis"):
                return step("sheet", "局部范围与检查已核实，派发前再次核对依据。")
            return step("draft", "需要签核或尚未证明改动局限于一个职责，按完整方案处理。")
        return step("clarify", "核对讨论结果，再决定如何继续。", "需求负责人")
    if stage == "plan":
        if managed and not director_plan.manual_approval_requested(task):
            return step("plan", "总监将按托管权限和计划检查结果处理。", "总监")
        return step("plan", "核对完整方案、风险和验收要求。", "方案负责人", "批准方案")
    if stage == "worktree":
        return step("worktree", "核对基线提交、工作树路径和写入占用情况。")
    if stage == "commit":
        return step("commit", "核对本次受审改动与提交授权，或登记受审成果。", "提交负责人", "本地提交或登记")
    if stage == "verify":
        if task.get("acceptanceMode") == "device_after_commit":
            return step("device", "核对目标平台、实装包和必测用例，保留未验项。", "出包与验收负责人", "真机验收")
        return step("verify", "按本轮必测清单核对并记录实际结果。", "验收负责人", "确认验收")
    if stage != "execute":
        return step("inspect", "查看本轮交付和后续记录。", "任务负责人")
    if stop in {"no_progress", "transport_exhausted", "token_budget", "execution_budget", "report_recovery", "scope_change"} or recovery_progress.stalled(state):
        return step("stop", state.get("reason") or "本轮已停止。需要新证据或明确重试。", "任务负责人", "核对后继续")
    if state.get("status") == "paused":
        return step("pause", state.get("reason") or "已暂停执行。", "任务负责人", "恢复执行")
    if stop == "external_input" and state.get("externalWaitBasis"):
        return step("external", state.get("reason") or "等待外部输入，依据变化后再核实。", "材料负责人")
    if e.get("status") == "idle" and not state:
        return step("implement", "按已批准范围实施、自检并独立审查。", "总监" if managed else "任务负责人", "执行授权")
    if state.get("status") in {"retry_scheduled", "retrying"}:
        return step("retry", state.get("reason") or "等待服务恢复，再核对上次执行现场。")
    if e.get("reviewBindingErrors") or e.get("reviewStatus") == "error":
        return step("review", "审查报告缺项或与当前版本不匹配，需补齐审查依据。", "独立审查")
    if review.get("verdict") == "needs_fix":
        return step("repair", "按独立审查发现定向修复，再复查受影响的行为。", "执行负责人")
    if independent or e.get("pendingReviewChecks"):
        return step("review", "补齐独立审查依据，保留已确认的问题。", "独立审查")
    if blocking:
        return step("checks", blocking[0].get("next_action") or "补齐受影响的检查证据。", "执行负责人")
    if any(row.get("status") == "actionable" for row in _rows((e.get("recovery") or {}).get("issues"))):
        return step("repair", "先修复可独立处理的本地缺陷，外部待验项继续保留。", "执行负责人", "按原范围核对返修授权")
    return step("continue", e.get("error") or state.get("reason") or "按当前检查和审查结果继续。")


def input_version(task):
    plan = task.get("plan") or {}
    return _digest([task.get("source"), recovery_inputs.meaningful_user_inputs(task),
                    task.get("supplementalMaterials"), task.get("acceptanceMode"),
                    task.get("acceptancePlatforms"), plan.get("approved"), plan.get("approvedAt"),
                    task.get("directorRequirementId"), task.get("directorDecisionPending")])


def dispatch_key(project, task, action, check_ids, *, basis=None):
    """Stable identity uses the full scoped obligations, never just displayed labels."""
    recovery = (task.get("execution") or {}).get("automaticRecovery") or {}
    return _digest([project, task.get("id"), recovery.get("generation"), input_version(task),
                    evidence_version(task), action, sorted(check_ids), basis])


def reserve(project, task, run_id, at):
    """Called only under the controller task lock, after its permission checks.

    Keep separate attempts for the existing bounded transport/checkpoint retries.
    Do not synthesize a retry from display text, timestamps or a worker restart.
    """
    e = task.get("execution") or {}
    state = e.get("automaticRecovery") or {}
    if not state.get("generation") or state.get("policy") != "until_review_v1":
        return None
    step = decide(task, inside=True)
    action = state.get("resumeKind") or e.get("queuedExecutionPhase") or step["action"]
    basis = [state.get(key) for key in ("transportRetries", "continuationBatches", "implementationInterruptions",
                                       "completedRepairCycles", "noProgressReadOnly", "repairKind", "transportPhase")]
    basis.append((e.get("blockerRecheck") or {}).get("requestFingerprint"))
    key = dispatch_key(project, task, action, step["checkIds"], basis=basis)
    history = e.setdefault("dispatchHistory", [])
    if any(item.get("key") == key for item in history):
        raise ValueError("同一授权、候选与检查已派发，保留原结果。请先核对证据或使用已有的明确重试操作。")
    record = {"key": key, "action": action, "checkIds": step["checkIds"], "generation": state["generation"],
              "runId": run_id, "at": at, "status": "queued", "evidenceVersion": step["evidenceVersion"],
              "inputVersion": input_version(task),
              "attempt": 1 + sum(row.get("action") == action for row in history)}
    history.append(record)
    return record


def owns(task, claim):
    if not claim:
        return True
    history = (task.get("execution") or {}).get("dispatchHistory") or []
    return bool(history and history[-1].get("runId") == claim["runId"]
                and history[-1].get("status") in {"queued", "running"})


def start(task, claim):
    """Recheck the committed queue receipt after the worker has acquired its slot."""
    execution = task.get("execution") or {}
    state = execution.get("automaticRecovery") or {}
    records = execution.get("dispatchHistory") or []
    if (not owns(task, claim) or records[-1].get("status") != "queued"
            or state.get("generation") != claim["generation"] or not state.get("enabled")
            or state.get("status") == "paused" or task.get("archivedAt") or "directorDecisionPending" in task
            or director_plan.analysis_only(task) or (task.get("manualCompletion") or {}).get("at")):
        raise ValueError("派发或执行授权已变化，旧轮次不会启动。")
    if input_version(task) != claim["inputVersion"] or evidence_version(task) != claim["evidenceVersion"]:
        raise ValueError("排队期间输入或候选已变化，请核对最新依据后再继续。")
    records[-1]["status"] = "running"


def recover(task, when):
    """Close unfinished receipts once, without granting or scheduling another attempt."""
    changed = False
    for item in _rows((task.get("execution") or {}).get("dispatchHistory")):
        if item.get("status") in {"queued", "running"}:
            item.update(status="interrupted", finishedAt=when)
            changed = True
    return changed


def finish(task, run_id, status, when):
    for item in reversed((task.get("execution") or {}).get("dispatchHistory") or []):
        if item.get("runId") == run_id and item.get("status") in {"queued", "running"}:
            item.update(status=status, finishedAt=when)
            return
