"""Retry a single implementation check whose reported pass lacked an exact command receipt."""
from __future__ import annotations

import blocker_recovery
import recheck_evidence
import task_rules


def _statuses(rows):
    if not isinstance(rows, list) or any(not isinstance(row, dict) or not isinstance(row.get("id"), str)
                                         or not row["id"] or not isinstance(row.get("status"), str) for row in rows):
        return {}
    statuses = {row["id"]: row.get("status") for row in rows}
    return statuses if len(statuses) == len(rows) else {}


def _receipt_gap(task):
    execution = task["execution"]
    recheck = execution.get("blockerRecheck") or {}
    report = recheck.get("reportedResult") or {}
    result = recheck.get("result") or {}
    run = recheck.get("run") or {}
    if (recheck.get("status") != "complete" or recheck.get("consumedAt")
            or report.get("can_continue") is not True or result.get("can_continue") is not False
            or run.get("sessionSlot") != "blockerRecheck" or not run.get("runId") or not run.get("finishedAt")
            or not run.get("toolCompletions") or not any(isinstance(item, dict) and item.get("command")
                 and type(item.get("exitCode")) is int and item["exitCode"] == 0
                 for item in run.get("commandExecutions") or [])):
        return None

    diagnostics = recheck.get("verificationAdoptionDiagnostics") or []
    if any(not isinstance(item, dict) for item in diagnostics):
        return None
    refused = [item for item in diagnostics if item.get("disposition") not in {"adopted", "adopted_failure"}]
    if len(refused) != 1:
        return None
    gap = refused[0]
    if (gap.get("disposition"), gap.get("code"), gap.get("status")) != ("rejected", "missing_current_receipt", "passed"):
        return None
    check_id, scope = gap.get("check_id"), gap.get("scope")
    binding = task_rules.check_binding(task, check_id, scope)
    if (not binding or binding.get("required") is not True or binding.get("phase") != "implementation"
            or report.get("rule_contract_digest") != binding["rule_contract_digest"]
            or result.get("rule_contract_digest") != binding["rule_contract_digest"]):
        return None
    index = gap.get("index")
    rows = report.get("verification") or []
    if type(index) is not int or not 0 <= index < len(rows):
        return None
    row = rows[index]
    if (not isinstance(row, dict) or (row.get("check_id"), row.get("scope"), row.get("status")) != (check_id, scope, "passed")
            or not isinstance(row.get("evidence"), str) or not row["evidence"].strip()):
        return None
    command = recheck_evidence.command_text(row.get("command"))
    if not command or any(isinstance(receipt, dict) and type(receipt.get("exitCode")) is int
                          and recheck_evidence.command_text(receipt.get("command")) == command
                          for receipt in run["commandExecutions"]):
        return None

    ledger = execution.get("checkResults") or {}
    blocking = [item for item in ledger.get("items") or [] if item.get("route") == "blocking"]
    if len(blocking) != 1 or not blocker_recovery.same_recheck_basis(recheck, ledger.get("basis") or {}):
        return None
    item = blocking[0]
    if ((item.get("check_id"), item.get("scope"), item.get("status")) != (check_id, scope, "passed")
            or item.get("binding") != binding or item.get("reason_category") != "stale_evidence"):
        return None
    issue_id = item.get("recovery_issue_id")
    reported = _statuses(report.get("checks"))
    if (reported.get(issue_id) != "resolved" or set(reported.values()) - {"resolved", "pending_verification"}):
        return None
    expected = {**reported, issue_id: "open"}
    recovery = execution.get("recovery") or {}
    if (_statuses(result.get("checks")) != expected or _statuses(recovery.get("issues")) != expected
            or any(issue.get("status") in {"open", "actionable"} and issue.get("id") not in reported
                   for issue in (execution.get("result") or {}).get("issues") or [])):
        return None
    return check_id, scope


def handle(c, task, authorized, launch):
    execution = task["execution"]
    automatic = execution["automaticRecovery"]
    previous = execution.get("directorReceiptRetry") or {}
    if (execution.get("status") != "needs_attention" or execution.get("phase") != "implementation"
            or execution.get("flowMode", "standard") != "standard" or execution.get("mode", "standard") != "standard"
            or (execution.get("review") or {}).get("verdict") == "needs_fix"
            or automatic.get("stopReason") not in {None, "external_input"}
            or (blocker_recovery.readonly_verification(execution) and previous.get("generation") != automatic.get("generation"))
            or not c.automatic_recovery_authorized(task)):
        return None
    gap = _receipt_gap(task)
    if not gap:
        return None
    check_id, scope = gap
    basis = c.automatic_recovery_fingerprint(task)
    if (previous.get("attempted")
            and (previous.get("basis"), previous.get("checkId"), previous.get("scope")) == (basis, check_id, scope)):
        return "blocked", f"{check_id} 已只读重核一次，仍缺与本轮实际执行命令一致的成功回执。"

    prompt = (f"总监只读重核实施检查 {check_id}，范围为「{scope}」。上一轮通过报告的命令未匹配实际回执。"
              "请在当前工作树执行能够验证该范围的只读检查，将本轮实际运行的完整命令原样复制到 verification.command，"
              "保留参数、引号、换行和脚本正文，并在 evidence 记录实际输出。检查失败或证据不足时请如实保留缺口。"
              "保留其他检查、独立 Review 和真机验收要求。")
    generation = None

    def prepare():
        nonlocal generation
        with c.mutate_task(task["id"]) as live:
            if not c.automatic_recovery_authorized(live):
                raise c.WorkflowError("执行授权已更新，本次未启动回执重核。")
            current = live["execution"]
            c.arm_automatic_recovery(current, automatic.get("feedback", ""), continuous=False)
            state = current["automaticRecovery"]
            generation = state["generation"]
            state.update(readOnlyVerification=True, status="checking", reason=f"总监正在只读重核 {check_id} 的命令回执。")
            current.update(recheckBlockers=True, forceBlockerRecheck=True, directorReceiptRetry={
                "basis": basis, "checkId": check_id, "scope": scope, "generation": generation, "attempted": False})
            c.add_event(live, state["reason"], "info")

    def recheck():
        live = c.get_task_state_copy(task["id"])
        state = live["execution"].get("automaticRecovery") or {}
        if state.get("generation") != generation or not blocker_recovery.readonly_verification(live["execution"]):
            return
        # The dispatch lease ends on enqueue. The queued execution owns its
        # generation and observes the task's cancellation and input guards.
        if not c.automatic_recovery_authorized(live, active=True) or c.automatic_recovery_fingerprint(live) != basis:
            c.hold_readonly_verification(task["id"], generation=generation)
            return
        with c.LOCK:
            if c.TASKS.get(task["id"]) != live or not c.automatic_recovery_authorized(live, active=True):
                c.hold_readonly_verification(task["id"], generation=generation)
                return
            with c.mutate_task(task["id"]) as current:
                current["execution"]["directorReceiptRetry"]["attempted"] = True
        if c.recheck_execution_blockers(task["id"], prompt):
            c.resume_rechecked_verification(task["id"])

    launch(c, task, authorized, "execution", recheck, prepare)
    return "running", f"已派发一次只读重核，核对 {check_id} 的实际命令回执。"
