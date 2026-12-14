"""One-time, user-granted handoffs for ordinary manually managed tasks."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import uuid

import director_plan
import supplemental_materials


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def allowed(task):
    return not (director_plan.analysis_only(task) or "directorDecisionPending" in task or task.get("directorRequirementId") or task.get("archivedAt") or
                (task.get("manualCompletion") or {}).get("at") or (task.get("git") or {}).get("committed"))


def material(task):
    return digest([task.get("title"), task.get("source"), task.get("intake"),
                   (task.get("worktree") or {}).get("base"), supplemental_materials.basis(task)])


def draft_basis(task):
    return digest([material(task), (task.get("sourceRead") or {}).get("revision", 0)])


def _source_file(task):
    path = (task.get("source") or {}).get("filePath")
    if not path:
        return None
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _draft_current(task, rec):
    revision = (task.get("sourceRead") or {}).get("revision", 0)
    return (material(task) == rec["material"] and _source_file(task) == rec.get("sourceFile")
            and (revision == rec["revision"] or rec["firstRead"] and revision == 1))


def plan_scope(task):
    plan = task.get("plan") or {}
    tree = task.get("worktree") or {}
    return digest([material(task), (task.get("sourceRead") or {}).get("revision"), task.get("userInputHistory"),
                   {key: plan.get(key) for key in ("markdown", "result", "draftPath", "htmlPath", "localArtifactDigests", "ruleContractDigest")},
                   {key: tree.get(key) for key in ("base", "branch", "path", "imported")},
                   task.get("acceptanceMode"), task.get("acceptancePlatforms"), (task.get("execution") or {}).get("connectionMode")])


def initial_execution(task):
    execution = task.get("execution") or {}
    return execution.get("status") == "idle" and not any(
        execution.get(key) for key in ("result", "review", "implementationAttempt", "lastCodexRun", "taskChangedFiles"))


def can_arm(task, kind):
    if not allowed(task):
        return False
    if kind == "direct":
        return False  # Only the explicit intake mode grants this handoff.
    if kind == "draft":
        direct = (task.get("manualContinuation") or {}).get("direct") or {}
        return (task.get("stage") == "discuss" and (task.get("intake") or {}).get("mode") != "quick_change"
                and direct.get("status") != "armed")
    plan = task.get("plan") or {}
    if task.get("activeJob") or plan.get("status") != "ready" or plan.get("mode") == "direct":
        return False
    if task.get("stage") == "plan":
        return not plan.get("approved")
    return plan.get("approved") and task.get("stage") in {"worktree", "execute"} and initial_execution(task)


def _revision(task, kind):
    rec = (task.get("manualContinuation") or {}).get(kind) or {}
    basis = [rec.get("id"), rec.get("status")]
    if history := task.get("directorDecisionHistory"):
        basis.append(history[-1]["path"])
    return digest(basis)


def _target(c, task):
    tree = task.get("worktree") or {}
    if not all(tree.get(key) for key in ("base", "path", "branch")) or not (task.get("plan") or {}).get("draftPath"):
        raise c.WorkflowError("方案路径或工作树基准不完整，请核对后继续。")
    path = Path(tree["path"])
    exists = path.exists()
    if tree.get("imported") or exists:
        checkout = c.validate_existing_worktree(str(path), tree["branch"])
        head = checkout["head"]
        changes = c.worktree_change_snapshot(path)
        relative = task.get("paths", {}).get("planRelative")
        if relative and task["plan"].get("mode") != "direct":
            destination = path / relative
            draft = Path(task["plan"]["draftPath"])
            if destination.exists() and destination.resolve() != draft.resolve():
                if task.get("stage") != "execute":
                    raise c.WorkflowError("目标已有同名方案文件，请核对工作树后手动绑定。")
                bound = destination.read_text(encoding="utf-8").split("<!-- requirement-flow-binding -->", 1)[0].rstrip()
                original = draft.read_text(encoding="utf-8").split("<!-- requirement-flow-binding -->", 1)[0].rstrip()
                if bound != original:
                    raise c.WorkflowError("工作树中的执行方案已变化，请核对后重新授权。")
            elif task.get("stage") == "execute" and not destination.is_file():
                raise c.WorkflowError("工作树中的执行方案文件已缺失。")
            changes.pop(relative, None)
    else:
        head = c.command_ok(["git", "rev-parse", "--verify", "--end-of-options", tree["base"] + "^{commit}"], c.REPO_ROOT)
        changes = {}
    plan = task["plan"]
    artifacts = {key: hashlib.sha256(Path(plan[key]).read_bytes()).hexdigest()
                 for key in ("draftPath", "htmlPath") if plan.get(key)}
    return {"artifacts": artifacts, "base": tree["base"], "branch": tree["branch"], "path": str(path), "head": head,
            "existing": exists, "changedFiles": len(changes), "changes": digest(changes)}


def offer(c, task, kind):
    if kind not in {"draft", "execute", "direct"}:
        raise c.WorkflowError("未知的续接授权。")
    state = (task.get("manualContinuation") or {}).get(kind) or {}
    result = {"id": state.get("id"), "status": state.get("status"), "revision": _revision(task, kind), "enabled": state.get("status") in {"armed", "preparing"},
              "canArm": bool(can_arm(task, kind)), "basis": draft_basis(task) if kind == "draft" else plan_scope(task)}
    if result["canArm"] and kind == "execute" and not result["enabled"]:
        try:
            result["target"] = _target(c, task)
        except (OSError, ValueError) as exc:
            raise c.WorkflowError("无法读取本次方案或工作树，请核对文件后再授权。") from exc
    return result


def client_bases(task):
    if not allowed(task):
        return {}
    if task.get("stage") == "discuss":
        return {"draft": draft_basis(task)}
    grant = (task.get("manualContinuation") or {}).get("execute") or {}
    if can_arm(task, "execute") or grant.get("status") in {"armed", "preparing"}:
        return {"execute": plan_scope(task)}
    return {}


def arm_draft(c, task):
    if not can_arm(task, "draft"):
        raise c.WorkflowError("当前任务不能授权自动起草。")
    source = task.get("sourceRead") or {}
    try:
        source_file = _source_file(task)
    except OSError as exc:
        raise c.WorkflowError("无法读取任务的需求文件，请核对后再授权。") from exc
    task.setdefault("manualContinuation", {})["draft"] = {
        "id": str(uuid.uuid4()), "status": "armed", "at": c.now_iso(), "material": material(task), "sourceFile": source_file,
        "revision": source.get("revision", 0), "firstRead": not source.get("revision")}


def _direct_settings(task):
    return digest([task.get("acceptanceMode"), task.get("acceptancePlatforms"),
                   (task.get("execution") or {}).get("connectionMode"), task.get("handoffSchedule")])


def _direct_material(task):
    # Answers may explicitly add supporting documents. The latest discussion
    # binds those; replacing the original request still invalidates this grant.
    return digest([task.get("title"), task.get("source"), task.get("intake"),
                   (task.get("worktree") or {}).get("base")])


def arm_direct(c, task):
    """Persist the user's intake choice; never infer this grant from old tasks."""
    if (not allowed(task) or task.get("stage") != "discuss"
            or (task.get("intake") or {}).get("workflowMode") not in {"direct", "adaptive"}):
        raise c.WorkflowError("当前任务不能授权澄清后直接执行。")
    source = task.get("sourceRead") or {}
    try:
        source_file = _source_file(task)
    except OSError as exc:
        raise c.WorkflowError("无法读取任务的需求文件，请核对后再授权。") from exc
    task.setdefault("manualContinuation", {})["direct"] = {
        "id": str(uuid.uuid4()), "status": "armed", "at": c.now_iso(),
        "material": _direct_material(task), "sourceFile": source_file, "settings": _direct_settings(task),
        "revision": source.get("revision", 0), "firstRead": not source.get("revision")}


def _prepare_direct(c, task, rec):
    revision = (task.get("sourceRead") or {}).get("revision", 0)
    if (task.get("stage") != "discuss" or _direct_material(task) != rec["material"]
            or _source_file(task) != rec.get("sourceFile")
            or not (revision == rec["revision"] or rec["firstRead"] and revision == 1)
            or rec.get("settings") != _direct_settings(task)):
        raise c.WorkflowError("直接执行的需求材料、基准或验收设置已变化，请核对后手动继续。")
    if not c.workflow_gates.discussion_ready(task.get("discussion") or {}) or c.task_discussion_blocking_issues(task):
        return False
    evidence_basis = (task.get("discussion") or {}).get("evidenceReviewBasis")
    if not evidence_basis:
        raise c.WorkflowError("缺少本轮澄清的核实依据，请重新讨论后继续。")
    context = c.planning_code_context(task)
    c.require_current_discussion(task, evidence_basis)
    c.require_current_director_decision(task)
    if director_plan.adaptive(task):
        bound = (task.get("discussion") or {}).get("localPlanBasis")
        if not director_plan.manual_sheet(task) or not bound or bound != c.director_local_plan_basis(task, context):
            # Transfer this one-shot grant only to drafting. Approval and
            # execution of a full plan are still separate user actions.
            c.ensure_flow_action_allowed(task, "plan")
            rec.update(status="full_plan", endedAt=c.now_iso())
            arm_draft(c, task)
            c.add_event(task, "需要人工签核或未证明改动局限于一个职责，改为完整方案，批准前不会实施。")
            c.save_task_locked(task)
            return False
    c.ensure_flow_action_allowed(task, "plan/direct")
    before = copy.deepcopy(task)
    try:
        c.prepare_direct_execution(task["id"])
        # Keep preparation and the one-time execution grant atomic to pollers.
        # A crash before this save never infers an execution grant.
        target = _target(c, task)
        if (target["head"] != context["head"]
                or context.get("changesDigest") and target["changes"] != context["changesDigest"]
                or _source_file(task) != rec.get("sourceFile")):
            raise c.WorkflowError("澄清所核实的代码或需求文件已变化，请重新核对后继续。")
    except (c.WorkflowError, OSError, ValueError):
        # Keep discussion editable when the final preparation check fails.
        task.clear()
        task.update(before)
        raise
    task["manualContinuation"]["execute"] = {
        "id": str(uuid.uuid4()), "at": c.now_iso(), "status": "armed", "origin": "direct",
        "scope": plan_scope(task), "target": target, "mode": "standard", "reviewMethod": "standard"}
    rec.update(status="handed_off", endedAt=c.now_iso())
    c.add_event(task, "直接执行模式：澄清已完成，自动准备工作树并开始实施及独立 Review。", "ok")
    c.save_task_locked(task)
    return True


def update(c, task_id, payload):
    kind = payload.get("kind")
    if kind not in ("draft", "execute", "direct") or type(payload.get("enabled")) is not bool:
        raise c.WorkflowError("请选择本次续接动作。")
    with c.mutate_task(task_id) as task:
        if payload.get("revision") != _revision(task, kind):
            raise c.WorkflowError("这份授权已经变化，请刷新后确认。")
        if not payload["enabled"]:
            rec = (task.get("manualContinuation") or {}).get(kind) or {}
            if rec.get("status") not in {"armed", "preparing"}:
                raise c.WorkflowError("当前没有待撤销的授权。")
            rec.update(status="revoked", endedAt=c.now_iso())
        else:
            c.require_current_director_decision(task)
            current = offer(c, task, kind)
            if not current["canArm"] or current["enabled"] or current["basis"] != payload.get("basis"):
                raise c.WorkflowError("任务、方案或授权已变化，请刷新后确认。")
            if kind == "draft":
                arm_draft(c, task)
            else:
                target = current["target"]
                review = payload.get("reviewMethod", "standard")
                if (payload.get("target") != target or payload.get("mode") not in ("fast", "standard")
                        or review not in ("standard", "challenge") or (review == "challenge" and payload["mode"] != "standard")):
                    raise c.WorkflowError("工作树、基准提交或执行模式已变化，请重新核对。")
                c.require_source_ready(task)
                c.require_source_applied(task)
                supplemental_materials.require_bound(c, task, "plan")
                c.require_current_plan_artifacts(task["plan"])
                task.setdefault("manualContinuation", {})[kind] = {
                    "id": str(uuid.uuid4()), "at": c.now_iso(), "status": "armed", "scope": current["basis"],
                    "target": target, "mode": payload["mode"], "reviewMethod": review}
        name = {"draft": "自动起草方案", "direct": "澄清后直接执行", "execute": "批准后准备工作树并实施"}[kind]
        c.add_event(task, ("已授权" if payload["enabled"] else "已撤销") + name + "。")
    if payload["enabled"]:
        advance(c, task_id, kind)
    return c.get_task_copy(task_id)


def ensure_target(c, task, rec, *, prepared=False):
    c.require_current_director_decision(task)
    c.require_source_ready(task)
    c.require_source_applied(task)
    supplemental_materials.require_bound(c, task, "plan")
    if rec["scope"] != plan_scope(task):
        raise c.WorkflowError("需求、方案、分支或验收设置已变化，请重新授权。")
    current = _target(c, task)
    expected = dict(rec["target"])
    if prepared:
        expected["existing"] = True
    if current != expected:
        raise c.WorkflowError("授权的基准提交、工作树或已有改动已变化，请重新核对。")
    c.require_current_plan_artifacts(task["plan"])


def revoke_pending(c, task):
    for rec in (task.get("manualContinuation") or {}).values():
        if rec.get("status") in {"armed", "preparing"}:
            rec.update(status="revoked", endedAt=c.now_iso())


def advance(c, task_id, kind):
    with c.LOCK:
        task = c.TASKS.get(task_id) or {}
        rec = (task.get("manualContinuation") or {}).get(kind) or {}
        status = rec.get("status")
        if not allowed(task) or c.SERVER_SHUTTING_DOWN.is_set() or c.task_has_active_work(task) or status not in {"armed", "preparing"}:
            return
        stage = task.get("stage")
        try:
            if kind == "direct":
                if _prepare_direct(c, task, rec):
                    advance(c, task_id, "execute")
            elif kind == "draft":
                if stage != "discuss" or not _draft_current(task, rec):
                    raise c.WorkflowError("需求材料、流程或基准已变化，请重新确认自动起草。")
                if not c.workflow_gates.discussion_ready(task.get("discussion") or {}) or c.task_discussion_blocking_issues(task):
                    return
                evidence_basis = (task.get("discussion") or {}).get("evidenceReviewBasis")
                if evidence_basis:
                    c.require_current_discussion(task, evidence_basis)
                c.require_current_director_decision(task)
                c.ensure_flow_action_allowed(task, "plan")
                c.launch_job(task_id, "plan", lambda: c.plan_job(task_id, {}, ""), plan_inputs={"answers": {}, "note": ""},
                             continuation_claim=("draft", rec["id"], "started"))
            else:
                if rec["scope"] != plan_scope(task):
                    raise c.WorkflowError("方案或执行范围已变化，请重新授权。")
                if stage == "plan" and not task["plan"].get("approved"):
                    return
                if not task["plan"].get("approved") or stage not in {"worktree", "execute"}:
                    raise c.WorkflowError("本轮方案或执行阶段已变化。")
                if stage == "worktree":
                    if status == "preparing":
                        raise c.WorkflowError("上一次准备工作树未结束，请核对工作树后重新授权。")
                    c.ensure_flow_action_allowed(task, "worktree")
                    ensure_target(c, task, rec)
                    c.launch_job(task_id, "worktree", lambda: c.worktree_job(task_id, continuation_id=rec["id"]),
                                 continuation_claim=("execute", rec["id"], "preparing"))
                else:
                    if task["worktree"].get("status") != "ready" or not initial_execution(task):
                        raise c.WorkflowError("工作树或执行状态已变化，请核对后继续。")
                    if c.checkout_execution_owner(task):
                        return
                    ensure_target(c, task, rec, prepared=True)
                    c.start_ordinary_execution(task_id, {"mode": rec["mode"], "reviewMethod": rec.get("reviewMethod", "standard")}, continuation_id=rec["id"])
        except (c.WorkflowError, OSError, ValueError) as exc:
            saved = task["manualContinuation"][kind]
            if saved["id"] != rec["id"]:
                return
            saved.update(status="attention", error=str(exc), endedAt=c.now_iso())
            c.add_event(task, "手动任务自动续接暂停：" + str(exc), "warning")
            c.save_task_locked(task)


def poll(c):
    with c.LOCK:
        pending = [(task["id"], kind) for task in c.TASKS.values() if allowed(task)
                   for kind, rec in (task.get("manualContinuation") or {}).items()
                   if isinstance(rec, dict) and rec.get("status") in {"armed", "preparing"}]
    for task_id, kind in pending:
        advance(c, task_id, kind)

def validate_dispatched(c, task, job, claim):
    kind, grant_id, phase = claim
    rec = (task.get("manualContinuation") or {}).get(kind) or {}
    if not allowed(task) or rec.get("id") != grant_id or rec.get("status") != phase:
        raise c.WorkflowError("任务续接授权已失效。")
    if job == "plan":
        c.require_current_director_decision(task)
        if not _draft_current(task, rec):
            raise c.WorkflowError("起草方案所依据的材料已变化。")
        c.ensure_flow_action_allowed(task, "plan")
    elif job == "execution":
        ensure_target(c, task, rec, prepared=True)
