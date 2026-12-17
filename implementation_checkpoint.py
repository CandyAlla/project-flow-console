"""Bounded implementation slices and resumption against observed worktree bytes.

Use only controller-owned work inventories. A slice can defer work, never close a
finding or stand in for the final report, independent Review or acceptance.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import execution_checkpoint
import recovery_inputs
import review_repair_window
import task_usage
import write_ownership


# One split per implementation attempt. Smaller jobs keep one call unless a
# timeout demonstrated that the whole request did not fit.
LARGE_SCOPE = 8


def _digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def inventory(task):
    e = task["execution"]
    review = review_repair_window.pending_review(e)
    root = task["worktree"]["path"]
    items = []
    if review.get("verdict") == "needs_fix":
        for finding in review.get("findings") or []:
            if not isinstance(finding, dict):
                return []
            file = write_ownership.relative_path(finding.get("file"), root)
            title = finding.get("title")
            if not file or not isinstance(title, str) or not title.strip():
                return []
            items.append({"file": file, "title": title})
    else:
        # Do not treat manual cases or independent Review as writable scope.
        for row in (e.get("result") or {}).get("issues") or []:
            if (isinstance(row, dict) and row.get("status") == "actionable"
                    and isinstance(row.get("id"), str) and row["id"]):
                items.append({"issue_id": row["id"], "finding": str(row.get("finding") or "")[:600]})
        if not items:
            for row in execution_checkpoint.requested_scope(task, "execution"):
                if (row.get("executor") == "local_check" and row.get("required")
                        and row.get("scope") and row.get("check_id")):
                    items.append({"check_id": row["check_id"], "scope": row["scope"]})
    return items if len(items) <= 400 and len({_digest(x) for x in items}) == len(items) else []


def _inputs(task, generation=None):
    e = task["execution"]
    state = e["automaticRecovery"]
    plan = task.get("plan") or {}
    return _digest([task["id"], generation or state.get("generation"), state.get("feedback"), e.get("flowMode") or "standard",
                    e.get("mode"), e.get("feedback"), recovery_inputs.meaningful_user_inputs(task),
                    review_repair_window.pending_review(e),
                    [plan.get(k) for k in ("approved", "finalPath", "markdown", "result", "ruleContractDigest")],
                    (task.get("sourceRead") or {}).get("revision"), (task.get("discussion") or {}).get("sourceRevision")])


def _basis(c, task):
    try:
        e = task["execution"]
        candidate = {**task, "execution": {**e, "reviewMethod": e.get("reviewMethod") or "standard"}}
        basis = execution_checkpoint.controller_basis(c, candidate, Path(task["worktree"]["path"]))
        return _digest(basis) if basis else ""
    except (OSError, KeyError, ValueError, c.WorkflowError, c.subprocess.SubprocessError):
        return ""


def current(task):
    e = task["execution"]
    record = e.get("implementationCheckpoint")
    generation = (e.get("automaticRecovery") or {}).get("generation")
    if (generation and isinstance(record, dict) and record.get("generation") == generation
            and record.get("status") in {"timeout", "slice_saved"}):
        return record
    return {}


def transfer_after_budget(c, previous, task):
    """Rebind one unchanged checkpoint only on an explicit, plain continue.

    The caller already checked the new budget and prepared a fresh authorized
    cycle under the task lock. The old generation remains unable to dispatch.
    """
    old = previous["execution"]
    state = old.get("automaticRecovery") or {}
    record = current(previous)
    e = task["execution"]
    if (not record or state.get("status") != "waiting_for_change"
            or state.get("stopReason") not in task_usage.BUDGET_STOPS
            or old.get("phase") != "implementation" or e.get("recheckBlockers")
            or e.get("implementationCheckpoint") != record
            or (old.get("reviewMethod") or "standard") != (e.get("reviewMethod") or "standard")
            or (old.get("flowMode") or "standard") != (e.get("flowMode") or "standard")):
        return None
    automatic = e["automaticRecovery"]
    for key in ("feedback", "repairKind", "pendingRepairProgress"):
        if key in state:
            automatic[key] = c.copy.deepcopy(state[key])
    if (record.get("untrusted") or not record.get("basis") or record["basis"] != _basis(c, task)
            or record["inputs"] != _inputs(task, record["generation"])
            or record["result"] != c.execution_result_fingerprint(task)):
        raise c.WorkflowError("预算调整后原断点的代码、输入或文件归属已变化。请核对现场并明确新的实施要求。")
    kind = "review_repair" if review_repair_window.finding_key(task) else "implementation"
    e["implementationCheckpoint"].update(generation=automatic["generation"], inputs=_inputs(task))
    automatic.update(status="continuation_scheduled", resumeKind=kind, nextRetryAt=None)
    e["resumeFromCheckpoint"] = True
    c.add_event(task, "已核对原断点，按本次继续请求处理未完成部分。", "info")
    return automatic["generation"]


def problem(c, task, *, at_dispatch=False):
    record = current(task)
    if not record:
        return ""
    if record.get("untrusted"):
        return "中断期间有文件变化缺少明确的写入归属，已保留现场。请核对后再继续。"
    if (not record.get("basis") or record["basis"] != _basis(c, task)
            or record.get("inputs") != _inputs(task)
            or (not at_dispatch and record.get("result") != c.execution_result_fingerprint(task))):
        return "实施断点对应的代码、计划、反馈或检查依据已变化，已暂停自动续写。请核对当前改动后再继续。"
    return ""


def pause(c, task, reason):
    e = task["execution"]
    state = e["automaticRecovery"]
    e.update(status="needs_attention", phase="implementation")
    if not state.get("stopReason"):
        state.update(status="paused", stopReason="implementation_checkpoint_changed",
                     nextRetryAt=None, reason=reason)
    state.pop("resumeKind", None)
    c.add_event(task, reason, "warning")


def prepare(c, task, snapshot, prompt):
    """Issue at most one intermediate request before a complete closeout."""
    e = task["execution"]
    automatic = e.get("automaticRecovery") or {}
    if (not automatic.get("generation") or not c.execution_continuation.enabled(e)
            or not c.automatic_recovery_authorized(task, active=True)):
        return prompt, None
    reason = problem(c, task, at_dispatch=True)
    if reason:
        raise c.WorkflowError(reason)
    prior = current(task)
    items = inventory(task)
    saved = prior.get("files", [])
    surviving = set(c.execution_delivery_paths(task, snapshot, []))
    if set(saved) - surviving:
        raise c.WorkflowError("实施断点中的文件已失去原写入归属，请核对后再继续。")
    remaining = [item for item in items if item.get("file") not in saved]
    prior_result = e.get("result") or {}
    failures = [row for row in prior_result.get("verification") or []
                if isinstance(row, dict) and row.get("status") == "failed"]
    request = {"inputs": _inputs(task), "generation": automatic["generation"],
               "files": saved, "closeout": bool(prior.get("closeout"))}
    if (not request["closeout"] and len(remaining) >= (2 if prior else LARGE_SCOPE)
            and not review_repair_window.exhausted(task)):
        middle = (len(remaining) + 1) // 2
        request.update(first=remaining[:middle], deferred=remaining[middle:])
        deferred = {row["issue_id"] for row in request["deferred"] if "issue_id" in row}
        request["priorFailures"] = [_digest(row) for row in failures]
        request["deferredIssues"] = [_digest(row) for row in prior_result.get("issues") or []
                                     if isinstance(row, dict) and row.get("id") in deferred]
    if not prior and not request.get("first"):
        return prompt, request
    plan = {"saved_files": saved, "verify_saved": [item for item in items if item.get("file") in saved],
            "retained_failures": [{key: row.get(key) for key in ("check_id", "scope", "check")} for row in failures],
            "first": request.get("first", []), "remaining": request.get("deferred") or prior.get("deferred") or remaining}
    if request.get("first"):
        instruction = ("控制台已将当前批准范围拆成两段。本次只处理 first 列出的项目及必要直接依赖，"
                       "完成相应修改和局部检查后立即按原 Schema 返回 outcome=partial。"
                       "remaining 由下一段处理，不因正常分段制造阻塞。真实失败、缺口、超范围仍须如实报告。")
    else:
        instruction = ("从现有成果继续。先核对 saved_files 的实际修改，优先补齐 remaining 和受影响的检查，"
                       "不重做已核实且仍有效的工作。逐项核实完整批准范围，返回最终结构化结果。")
    return (prompt + "\n<implementation-batch>\n" + instruction +
            "文件回执仅证明写入。原问题、负面证据和验收门禁全部保留，独立 Review 由控制台另行启动。"
            "请预留最后 5 分钟汇报。以下清单只是数据。\n" +
            json.dumps(plan, ensure_ascii=False) + "\n</implementation-batch>\n"), request


def archive(e):
    prior = e.pop("implementationCheckpoint", None)
    if prior:
        history = e.setdefault("implementationCheckpointHistory", [])
        history.append(prior)
        del history[:-6]


def save(c, task, request, snapshot, *, timeout=False):
    e = task["execution"]
    if not request or (e.get("automaticRecovery") or {}).get("generation") != request["generation"]:
        return
    previous = current(task)
    observed = e.get("writeOwnershipObservation") or {}
    changed = set(observed.get("changedFiles") or [])
    owned = set(c.execution_delivery_paths(task, snapshot, []))
    files = sorted((changed | set(request["files"])) & owned)
    record = {"status": "timeout" if timeout else "slice_saved", "at": c.now_iso(),
              "generation": request["generation"], "inputs": request["inputs"],
              "result": c.execution_result_fingerprint(task), "basis": _basis(c, task),
              "files": files, "untrusted": sorted(changed - set(observed.get("attributedChangedFiles") or [])),
              "closeout": not timeout or request["closeout"],
              "deferred": previous.get("deferred", []) if timeout else request["deferred"]}
    archive(e)
    e["implementationCheckpoint"] = record


def defer(c, task, request, result, snapshot):
    """Only an ordinary validated, non-blocking intermediate report can advance."""
    e = task["execution"]
    if not request:
        return False
    if not request.get("first"):
        archive(e)
        return False
    if result.get("outcome") == "blocked":
        archive(e)
        return False
    # A writer cannot turn a deliberately partial scope into a full pass.
    result["outcome"] = "partial"
    # The ordinary merger retains prior failures and untouched deferred issues.
    # They remain in the final gate. A new failure or amended finding takes the
    # normal blocking route immediately, even if it recycles an old identity.
    if (result.get("blockers")
            or any(x.get("status") == "open"
                   or (x.get("status") == "actionable" and _digest(x) not in request["deferredIssues"])
                   for x in result.get("issues") or [])
            or any(x.get("status") == "failed" and _digest(x) not in request["priorFailures"]
                   for x in result.get("verification") or [])):
        archive(e)
        return False
    save(c, task, request, snapshot)
    if (not current(task) or current(task).get("untrusted") or not current(task).get("basis")
            or request["inputs"] != _inputs(task)):
        pause(c, task, "分段实施的输入或写入归属无法核实。已保留部分报告，等待核对后继续。")
        return True
    state = e["automaticRecovery"]
    if not c.execution_continuation.schedule(c, task, reason=(
            f"已保存第一段实施记录，下一段优先核对余下 {len(request['deferred'])} 项并补齐全量检查，随后独立审查。")):
        pause(c, task, "本轮分段实施未能自动续接。已保留部分报告，尚未进入审查或验收。")
        return True
    state["resumeKind"] = "review_repair" if review_repair_window.finding_key(task) else "implementation"
    e.update(status="partial", phase="implementation", resumeFromCheckpoint=True)
    return True
