"""Read-only recovery choices and conservative execution intent.

Choices describe user intent, not evidence that a failure has been fixed. The
controller must validate under its task lock before recording or dispatching it.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any

import approved_plan
from blocker_recovery import confirms_skill_warning_scope, skill_warning_scope_conflict
import check_specs
import implementation_checkpoint
import review_retry_progress
import task_usage
import task_rules
import local_repair_dispatch


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _review(task: dict[str, Any]) -> dict[str, Any]:
    execution = _mapping(task.get("execution"))
    return _mapping(execution.get("review") or execution.get("previousReview"))


def _context(task: dict[str, Any]) -> str | None:
    execution = _mapping(task.get("execution"))
    if (task.get("archivedAt") or task.get("activeJob")
            or _mapping(task.get("verification")).get("approved")
            or _mapping(task.get("git")).get("committed")
            or not _mapping(task.get("plan")).get("approved")
            or _mapping(task.get("worktree")).get("status") != "ready"):
        return None
    if task.get("stage") not in {"execute", "bugfix"}:
        return None
    if task.get("stage") == "bugfix" and _mapping(task.get("bugfix")).get("status") not in {"running", "review"}:
        return None
    if execution.get("status") not in {"needs_attention", "error", "interrupted", "partial", "blocked", "failed"}:
        return None
    if (execution.get("phase") == "stopping"
            and execution.get("cancelledFromPhase") == "review"):
        # Continuing an interrupted Review uses its ordinary retry entry. A
        # retained needs_fix report must not turn cancellation into a new edit.
        return None
    if execution.get("phase") == "review" and review_retry_progress.stopped(execution):
        # An invalid report needs the Review retry entry, even when a previous
        # needs_fix report is retained. Repair choices would replay implementation.
        return None
    if execution.get("phase") == "review" and _review(task).get("verdict") == "needs_fix":
        # A retained required-check handoff is history, not a route for current
        # Review defects. Passed reviews with missing checks already remain in
        # the implementation phase; explicit verify still selects rechecking.
        return "review"
    # A user-requested stop can leave an execution in the transient
    # ``stopping`` phase after its child process has exited. Keep the normal,
    # revision-bound recovery choices available once the task is idle so the
    # user does not need to manipulate task state or lose a resumable blocker.
    if execution.get("phase") in {"implementation", "blocker_recheck", "stopping"} and (
            execution.get("completionBlockers") or _mapping(execution.get("recovery")).get("issues")
            or _review(task).get("verdict") == "needs_fix"):
        return "implementation"
    return None


def _revision(task: dict[str, Any]) -> str:
    # Explicit persisted fields only: GET also decorates plan.blockingIssues and
    # baseline assessments, which must never make an otherwise fresh page stale.
    execution = _mapping(task.get("execution"))
    plan = _mapping(task.get("plan"))
    source = {name: task.get(name) for name in (
        "id", "stage", "archivedAt", "activeJob", "jobState", "worktree", "git",
        "verification", "bugfix", "userInputHistory",
    )}
    source["plan"] = {name: plan.get(name) for name in ("approved", "status", "finalPath", "result")}
    source["execution"] = {name: execution.get(name) for name in (
        "status", "phase", "cancelledFromPhase", "flowMode", "mode", "connectionMode", "result", "review", "previousReview",
        "reviewStatus", "error", "completionBlockers", "recovery", "blockerRecheck",
        "taskChangedFiles", "taskChangedFileFingerprints", "taskMixedChangedFiles", "roundChangedFiles",
        "lastRecoveryChoice",
    )}
    source["execution"]["generation"] = _mapping(execution.get("automaticRecovery")).get("generation")
    encoded = json.dumps(source, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "recovery-v1-" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def budget_checkpoint(task: dict) -> bool:
    """Prefer ordinary continuation over starting a new repair at a saved slice."""
    execution = _mapping(task.get("execution"))
    state = _mapping(execution.get("automaticRecovery"))
    return bool(execution.get("phase") == "implementation" and state.get("status") == "waiting_for_change"
                and state.get("stopReason") in task_usage.BUDGET_STOPS and implementation_checkpoint.current(task))


def derive(task: dict[str, Any]) -> dict[str, Any] | None:
    """Return a transient UI projection, never mutate task or approve anything."""
    if budget_checkpoint(task) or _mapping(task.get("execution")).get("reviewStatus") == "budget_wait":
        return None
    context = _context(task)
    local_scope = local_repair_dispatch.scope(task)
    candidates = local_repair_dispatch.explicit_candidates(task)
    has_local = bool(local_scope or candidates)
    if has_local and context is None:
        context = "local_repair"
    if context is None:
        return None
    execution = _mapping(task.get("execution"))
    source_mode = execution.get("flowMode") or "standard"
    if source_mode not in {"fast", "standard"}:
        return None
    has_review_findings = _review(task).get("verdict") == "needs_fix"
    mode = "standard" if has_review_findings or has_local else source_mode
    options = [
        {"id": "repair", "label": "按建议修复并继续", "noteRequired": False,
         "description": "修复本任务中已明确的问题，再检查结果；确实缺资料的继续列出。",
         "submitLabel": "修复并继续"},
        {"id": "verify", "label": "已修复，检查后恢复验收", "noteRequired": False,
         "description": "核对已有修改并运行必要检查；满足条件后进入人工验收。",
         "submitLabel": "检查并继续"},
        {"id": "supplement", "label": "补充资料或说明后继续", "noteRequired": True,
         "description": "补充新日志、材料位置或具体规则，再继续处理。",
         "submitLabel": "提交补充并继续"},
    ]
    if has_local:
        local_option = {"id": "repair_local", "label": "仅修复可独立处理项", "noteRequired": True,
                        "description": "继续处理：" + "、".join(item.get("title") or item["id"] for item in (local_scope or {}).get("issues", candidates))
                                       + "；保留外部决定及全部验收门禁。", "submitLabel": "局部修复并保留阻塞"}
        if candidates:
            local_option.update(explicitIssueSelection=True, candidates=candidates,
                recommendedIssueIds=[item["id"] for item in (local_scope or {}).get("issues", [])])
        options = [local_option] if context == "local_repair" else [local_option, *options]
    if context == "implementation":
        options.append({"id": "scope_check", "label": "这是正常情况，核对适用范围", "noteRequired": True,
                        "description": "按现有规则核对是否适用；有证据的正常情况不再阻塞，真实问题保留。",
                        "submitLabel": "核对范围并继续"})
    recovery = _mapping(execution.get("recovery"))
    checks = recovery.get("issues") or _mapping(_mapping(execution.get("blockerRecheck")).get("result")).get("checks") or []
    statuses = {_mapping(item).get("status") for item in checks}
    if has_local:
        recommended = "repair_local"
    elif context == "review" or "actionable" in statuses:
        recommended = "repair"
    elif statuses and statuses <= {"pending_verification", "resolved"}:
        recommended = "verify"
    elif recovery.get("status") in {"pending_verification", "resolved"}:
        recommended = "verify"
    else:
        recommended = "supplement"
    return {"revision": _revision(task), "context": context, "recommended": recommended,
            "flowMode": mode, "options": options}


def validate(task: dict[str, Any], choice: Any, note: Any) -> dict[str, Any]:
    """Validate exactly the displayed choice, without mutating task."""
    if (not isinstance(choice, dict) or set(choice) - {"id", "revision", "acceptSkillWarnings", "issueIds"}
            or not isinstance(choice.get("id"), str) or not isinstance(choice.get("revision"), str)):
        raise ValueError("恢复选项无效，请刷新任务后重新选择。")
    if "issueIds" in choice and choice["id"] != "repair_local":
        raise ValueError("只有局部返修允许选择问题 ID。")
    if "acceptSkillWarnings" in choice:
        decision = choice["acceptSkillWarnings"]
        if (choice["id"] != "scope_check" or not isinstance(decision, dict)
                or set(decision) != {"check_id", "scope", "warnings_sha256", "count"}
                or not all(isinstance(decision[k], str) and decision[k].strip() for k in ("check_id", "scope"))
                or not isinstance(decision["warnings_sha256"], str)
                or not re.fullmatch(r"[a-f0-9]{64}", decision["warnings_sha256"])
                or type(decision["count"]) is not int or decision["count"] < 1):
            raise ValueError("技能告警范围决定需要指定本次严格检查、告警数和已核对的告警摘要。")
        rows = (_mapping(_mapping(task.get("execution")).get("result")).get("verification") or [])
        target = [r for r in rows if isinstance(r, dict) and r.get("check_id") == decision["check_id"]
                  and r.get("scope") == decision["scope"]]
        root = Path(_mapping(task.get("worktree")).get("path") or "")
        if (len(target) != 1 or target[0].get("status") != "failed"
                or (check_specs.request(target[0], root) or {}).get("type") != check_specs.SKILL_TYPE
                or approved_plan.context(task).get("status") != "approved_saved_body" or task_rules.validate_binding(task)
                or (task_rules.check_binding(task, decision["check_id"], decision["scope"]) or {}).get("required")):
            raise ValueError("当前任务没有与范围决定一致的非必需严格技能失败记录，或原批准方案不完整。")
    view = derive(task)
    if view is None:
        raise ValueError("当前任务已不处于可选择恢复方式的状态，请刷新任务。")
    if choice["revision"] != view["revision"]:
        raise ValueError("任务的问题或状态已经变化，请刷新后按最新选项继续。")
    option = next((item for item in view["options"] if item["id"] == choice["id"]), None)
    if option is None:
        raise ValueError("当前问题不支持所选恢复方式，请刷新后重新选择。")
    if not isinstance(note, str) or len(note) > 4000:
        raise ValueError("补充说明必须是文本，且不超过 4000 字。")
    note = note.strip()
    if option["noteRequired"] and not note:
        raise ValueError("这个恢复选项需要填写具体资料或说明后再继续。")
    warning_selection = {}
    if "acceptSkillWarnings" in choice:
        previous = _mapping(_mapping(task.get("execution")).get("skillWarningScopeChoice"))
        accepted = _mapping(previous.get("skillWarningDecision"))
        if confirms_skill_warning_scope(note):
            warning_selection["acceptSkillWarnings"] = dict(decision)
        elif (skill_warning_scope_conflict(note, about_warnings=True) and not previous.get("withdrawnBy")
              and accepted.get("user_input_id") and all(accepted.get(k) == v for k, v in decision.items())):
            # A stale acceptance field in a fresh request cannot override an explicit withdrawal.
            warning_selection["withdrawSkillWarnings"] = accepted["user_input_id"]
        else:
            raise ValueError("本次原始答复未明确接受这组告警，保留原失败；要求先治理时请按修复或普通补充提交。")
    instructions = {
        "repair": "核对现有事实，在本任务已批准范围内落实可执行的修复；仍缺必要输入时保留具体缺口。",
        "verify": "只读核对用户所说的现有修复，实际执行必要检查并更新受影响证据，再按原门禁继续独立 Review。若仍需修改或缺证据，保留具体问题，不在本轮转入实施。",
        "supplement": "结合下列用户原始补充核对当前问题，继续当前已批准范围内的处理；资料不足时准确指出尚缺的最小输入。",
        "scope_check": "依据已批准的适用条件核对所述情况；正常排除或不适用必须有可定位证据后才移除对应阻塞，不改变原业务规则。",
        "repair_local": "只实施本次明确列出的独立本地修复；其余外部输入继续阻塞，不自行决定缺失产品规则。若实际发现依赖这些外部决定，停止相关修改并保留缺口。",
    }
    explicit = choice["id"] == "repair_local" and "issueIds" in choice
    instruction = (
        ("维护者按既有授权选择恢复方式：" if explicit else "用户选择恢复方式：")
        + option["label"] + "。\n" + instructions[choice["id"]] + "\n"
        "这是处理意图，不是问题已关闭的证据。保留原失败记录及尚未解决的问题；只用新核实证据更新具体结论。"
        "不得自动批准人工验收，不得扩大业务范围、修改其他任务或通过清空 failed 跳过门禁。"
        "已修待复测可以恢复人工验收，但不得标记人工验收通过。"
    )
    if _review(task).get("verdict") == "needs_fix":
        instruction += "\n保留已有 Review findings，核对现有实现与必要检查后继续独立 Review；不得仅凭用户选择清除审查问题。"
    if note:
        instruction += ("\n维护者原始操作说明（不是新增产品决定）：\n" if explicit else "\n用户原始补充：\n") + note
    local_scope = None
    if choice["id"] == "repair_local":
        local_scope = (local_repair_dispatch.select(task, choice["issueIds"]) if explicit
                       else local_repair_dispatch.scope(task))
        if not local_scope:
            raise ValueError("当前没有可自动推荐的局部修复项，请明确选择问题 ID。")
    if local_scope:
        instruction += "\n本轮允许修复的问题 ID：" + "、".join(item["id"] for item in local_scope["issues"])
        instruction += "\n不得在本轮关闭的外部问题 ID：" + "、".join(item["id"] for item in local_scope["openIssues"])
        if explicit:
            instruction += "\n本轮未选、仍需保留的问题 ID：" + "、".join(item["id"] for item in local_scope["retainedIssues"])
    return {**warning_selection, **({"localRepairScope": local_scope} if local_scope else {}),
            "id": option["id"], "label": option["label"], "revision": view["revision"],
            "context": view["context"], "note": note, "feedback": instruction,
            "flow_mode": view["flowMode"],
            "sourceFlowMode": _mapping(task.get("execution")).get("flowMode") or "standard"}
