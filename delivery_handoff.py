"""Plan review appointments and the local commits awaiting a candidate build."""
from datetime import datetime, timezone
import hashlib
import json
import subprocess

import collaboration_report
import device_acceptance
import workflow_gates
import delivery_status
import director_discussion_recovery
import director_plan
import discussion_handoffs
import supplemental_materials
import task_manager


def schedule_value(c, key, value):
    if not isinstance(key, str) or key not in {"planReviewAt", "buildWindowAt", "buildBranch"} or not isinstance(value, str):
        raise c.WorkflowError("无效的交接安排。")
    if not value:
        return ""
    if key == "buildBranch":
        if len(value) > 255 or any(char.isspace() for char in value) or value.startswith("-"):
            raise c.WorkflowError("请填写本地出包分支的名称。")
        ref = "refs/heads/" + value
        if (c.run_command(["git", "check-ref-format", ref], c.REPO_ROOT).returncode
                or c.run_command(["git", "show-ref", "--verify", "--quiet", ref], c.REPO_ROOT).returncode):
            raise c.WorkflowError("指定的本地出包分支不存在。")
        return value
    try:
        at = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if at.utcoffset() is None:
            raise ValueError()
        return at.astimezone(timezone.utc).isoformat(timespec="seconds")
    except (ValueError, OverflowError):
        raise c.WorkflowError("预约时间须含日期、时间和时区。") from None


def can_schedule(task, key):
    if task.get("archivedAt") or (task.get("manualCompletion") or {}).get("at"):
        return False
    if key == "planReviewAt":
        return task.get("stage") in {"discuss", "plan"} and not (task.get("plan") or {}).get("approved")
    return device_acceptance.enabled(task) and not (task.get("verification") or {}).get("approved")


def schedule_basis(task, key):
    plan = task.get("plan") or {}
    stage = task.get("stage")
    if key == "planReviewAt":
        schedule = task.get("handoffSchedule") or {}
        details = [stage, plan.get("status"), plan.get("markdown"), plan.get("result"),
                   schedule.get("requirePlanApproval", False), schedule.get("planReviewAt", "")]
    else:
        details = [stage, (task.get("git") or {}).get("commitId"), task.get("acceptancePlatforms"),
                   (task.get("worktree") or {}).get("base")]
    encoded = json.dumps([task["id"], details], sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def update(c, task_id, payload):
    key = payload.get("field")
    value = schedule_value(c, key, payload.get("value"))
    with c.mutate_task(task_id) as task:
        if not can_schedule(task, key):
            raise c.WorkflowError("任务阶段已变化，请刷新交接清单。")
        saved = task.get("handoffSchedule") or {}
        if payload.get("previous") != saved.get(key, "") or payload.get("basis") != schedule_basis(task, key):
            raise c.WorkflowError("方案、候选提交或交接安排已更新，请刷新后重试。")
        schedule = {**saved, key: value}
        if "requirePlanApproval" in payload:
            if key != "planReviewAt" or type(payload["requirePlanApproval"]) is not bool:
                raise c.WorkflowError("人工签核选项仅适用于方案审阅。")
            schedule["requirePlanApproval"] = payload["requirePlanApproval"]
        task["handoffSchedule"] = schedule


def saved_plan_issues(plan):
    return workflow_gates.plan_blocking_issues(plan) + collaboration_report.validate(
        (plan.get("result") or {}).get("collaboration"))


def approval_status(c, task):
    if not can_schedule(task, "planReviewAt"):
        return ""
    if director_plan.managed(task) and not director_plan.manual_approval_requested(task):
        return "director"
    if (task.get("stage") != "plan" or (task.get("plan") or {}).get("status") != "ready"
            or task.get("activeJob")):
        return "preparing"
    issues = c.task_plan_blocking_issues(task) if c else saved_plan_issues(task["plan"])
    return "blocked" if supplemental_materials.binding_problem(task, "plan") or issues else "ready"


def pending_decision(task, *, approval_ready=False):
    """Project the current human decision from saved task state, including after a restart."""
    if (task.get("archivedAt") or (task.get("manualCompletion") or {}).get("at")
            or task.get("activeJob") or (task.get("git") or {}).get("committed")):
        return None
    if approval_ready:
        return {"stage": "plan", "questions": []}
    discussion = task.get("discussion") or {}
    if (task.get("stage") != "discuss" or discussion.get("status") != "ready"
            or supplemental_materials.binding_problem(task, "discussion")):
        return None
    publication = discussion.get("questionPublication")
    if publication:
        current_answers = {key for msg in discussion.get("messages") or [] if isinstance(msg, dict) and msg.get("role") == "user"
                           and msg.get("questionPublication") == publication
                           and isinstance(msg.get("answers"), dict) for key, value in msg["answers"].items()
                           if isinstance(value, str) and value.strip()}
        answered = discussion_handoffs.answered_ids(discussion, current_answers)
        questions = [q for q in (discussion.get("result") or {}).get("questions") or []
                     if isinstance(q, dict) and q.get("id") not in answered]
    else:
        questions = director_discussion_recovery.unanswered_questions(task)
    titles = [q["question"].strip() for q in questions
              if isinstance(q.get("question"), str) and q["question"].strip()
              and not (isinstance(q.get("evidence_review"), dict) and q["evidence_review"].get("remaining_lookup"))]
    return {"stage": "discuss", "questions": titles} if titles else None


def _row(c, task):
    if task.get("archivedAt") or (task.get("manualCompletion") or {}).get("at"):
        return None
    status = approval_status(c, task)
    approval = bool(status)
    build = can_schedule(task, "buildWindowAt")
    if not approval and not build:
        return None
    git = task.get("git") or {}
    platforms = []
    if (build and device_acceptance.pending(task) and
            (task.get("stage") == "verify" or task.get("stage") == "bugfix" and
             (task.get("bugfix") or {}).get("status") == "verify")):
        required = device_acceptance.required_platforms(task)
        latest = device_acceptance.latest_runs(task) if (task.get("deviceAcceptance") or {}).get("runs") else {}
        platforms = [platform for platform in required if platform not in latest]
    return {"id": task["id"], "title": task.get("title") or task["id"], "approval": approval,
            "planReady": status == "ready", "planBlocked": status == "blocked", "directorApproval": status == "director",
            "approvalBasis": schedule_basis(task, "planReviewAt") if approval else "",
            "buildBasis": schedule_basis(task, "buildWindowAt") if build else "",
            "build": build, "commit": git.get("commitId") or "", "platforms": platforms,
            "schedule": dict(task.get("handoffSchedule") or {})}


def checklist(c):
    with c.LOCK:
        rows = []
        facts = {}
        for task in c.TASKS.values():
            row = _row(c, task)
            if row:
                rows.append(row)
                facts[row["id"]] = delivery_status.snapshot(task)
    try:
        versions = task_manager.bound_task_versions(c.RUNTIME_BASE, c.PROJECT_ID) if rows else {}
    except task_manager.ManagerError as exc:
        raise c.WorkflowError(str(exc)) from exc
    import delivery_console
    for row in rows:
        identity = row["id"]
        inputs = facts[identity]
        probe = inputs.get("probe") or {}
        version = versions.get(identity) or delivery_console.base_version(probe)
        row["version"] = version
        check = None
        if (inputs.get("pending") and inputs.get("stage") == "verify" and not inputs["checks"]
                and hasattr(c, "get_task_state_copy")):
            # Only verify a consistent snapshot. No USB discovery or job start.
            snapshot = c.get_task_state_copy(identity)
            if schedule_basis(snapshot, "buildWindowAt") != row["buildBasis"] or _row(c, snapshot) is None:
                raise c.WorkflowError("交接依据已变化，请刷新清单。")
            inputs = delivery_status.snapshot(snapshot)
            check = (c, snapshot)
        # A single Git observation drives both the build group and the advice.
        refs = None
        if row["platforms"]:
            refs = delivery_console.references(c.REPO_ROOT, inputs.get("probe", probe), version=version)
            row.update({k: refs[k] for k in ("branch", "branchSource", "head", "included")})
        row["deliveryStatus"] = delivery_status.present(inputs, c.REPO_ROOT, version, candidate=refs,
                                                        verify=check, context=(c.RUNTIME_BASE, c.PROJECT_ID))
    return sorted(rows, key=lambda row: (row["version"], row.get("branch", ""), row["title"], row["id"]))


def director_device_wait(c, task, version):
    """Describe the next handoff against the same branch and platform facts as the build checklist."""
    pending = device_acceptance.pending(task)
    row = _row(c, task) if pending else None
    failures = device_acceptance.unresolved_device_failures(task) if pending else {}
    failure = device_acceptance.failure_handoff(failures)
    if not row:
        return failure or "验收负责人核对当前提交的目标平台真机验收记录。"
    missing = row["platforms"]
    if not missing and not failure:
        return "验收负责人复核当前提交各目标平台的真机用例和结果。"
    labels = {"android": "Android", "ios": "iOS"}
    failed_platforms = {platform for platform, _ in failures}
    latest = device_acceptance.latest_runs(task) if (task.get("deviceAcceptance") or {}).get("runs") else {}
    existing = [labels[platform] for platform in device_acceptance.required_platforms(task)
                if platform in latest and platform not in failed_platforms and latest[platform].get("status") != "passed"]
    review = f" {'、'.join(existing)} 的已有真机记录由验收负责人复核。" if existing else ""
    if not missing:
        return failure + review
    try:
        import delivery_console
        refs = delivery_console.references(c.REPO_ROOT, task, version=version)
        row.update(branch=refs["branch"], included=None)
        if refs["commit"] and refs["head"]:
            # Revalidate the exact observed pair through the director's Git runner.
            result = c.run_command(["git", "merge-base", "--is-ancestor", refs["commit"], refs["head"]], c.REPO_ROOT)
            if result.returncode in (0, 1):
                row["included"] = result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        row.update(branch="", included=None)
    platforms = "、".join(labels[platform] for platform in missing)
    branch = row["branch"]
    commit = row["commit"][:12]
    if row["included"] is False:
        return failure + f"整合负责人核对出包分支 {branch}，当前未包含登记提交 {commit}。{platforms} 待开始真机验收。" + review
    if row["included"] is True:
        return failure + f"出包负责人核对 {platforms} 候选包并交给验收。已核对本地分支 {branch} 包含提交 {commit}。" + review
    return failure + f"出包负责人确认 {platforms} 实际出包分支和登记提交，当前包含关系待核实。" + review
