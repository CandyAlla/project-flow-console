"""One bounded closeout turn for a repeatedly interrupted independent Review repair."""
import hashlib
import json
import re
import shlex
from datetime import datetime
from pathlib import Path

import review_obligations
import task_rules
import verification_results
import write_ownership


_HARD_TIMEOUT = re.compile(r"Review 定向修复达到 [0-9]+ 分钟绝对上限，已自动停止；已有结果与 Worktree 改动均已保留。")


def hard_timeout(message):
    return bool(_HARD_TIMEOUT.fullmatch(str(message)))


def _finding_key(review, *, stable=False):
    if review.get("verdict") != "needs_fix" or not review.get("findings"):
        return ""
    findings = review["findings"]
    if not all(isinstance(f, dict) and f.get("file") and f.get("title") for f in findings):
        return ""
    if stable:
        # File/title identify the issue across shifted line numbers and rewritten
        # supporting evidence. Exact finding details still bind the failed turns.
        findings = [(f["file"], f["title"]) for f in findings]
    rows = [json.dumps(f, sort_keys=True, ensure_ascii=False) for f in findings]
    return hashlib.sha256(json.dumps([review.get("rule_contract_digest"), sorted(rows)]).encode()).hexdigest()


def reserve(task, attempt_id, snapshot, default_seconds):
    """Called under the task's mutation lock before the new attempt replaces the old one."""
    try:
        return _reserve(task, attempt_id, snapshot, default_seconds)
    except (KeyError, TypeError, ValueError, AttributeError):
        # A legacy/partial ledger is insufficient evidence for extra time. The
        # usual bounded repair remains available.
        return None


def _reserve(task, attempt_id, snapshot, default_seconds):
    execution = task["execution"]
    review = execution.get("review") or {}
    key = _finding_key(review)
    group = _finding_key(review, stable=True)
    seconds = min(3600, default_seconds + 900)
    digest = task_rules.current_digest(task)
    if (not key or seconds <= default_seconds or group in (execution.get("reviewRepairWindows") or {})
            or task.get("ruleContract") and not digest
            or digest and digest != review.get("rule_contract_digest")):
        return None
    worktree = (task.get("worktree") or {}).get("path")
    runs = [r for r in (task.get("knowledgeUsage") or {}).get("runs") or []
            if r.get("stage") in {"execution", "review"}]
    last_review = next((r for r in reversed(runs) if r["stage"] == "review"), {})
    binding = execution.get("lastCodexRun") or {}
    if (not worktree or not last_review.get("id")
            or last_review.get("cwd") != worktree or last_review.get("status") != "completed"
            or last_review.get("outputApplied") is not True
            or binding.get("sessionSlot") != "review" or binding.get("runId") != last_review.get("id")):
        return None
    after_review = runs[runs.index(last_review) + 1:]
    attempts = [*execution.get("implementationAttemptHistory", []), execution.get("implementationAttempt") or {}][-2:]
    if len(after_review) < 2 or len(attempts) != 2:
        return None
    ledgers = {r.get("attemptId"): r for r in [*execution.get("writeOwnershipHistory", []),
                                               execution.get("writeOwnership") or {}]}
    old_review = (execution.get("reviewRepairHistory") or [{}])[-1]
    for attempt, run in zip(attempts, after_review[-2:]):
        ledger = ledgers.get(attempt.get("id"), {})
        if (attempt.get("status") != "interrupted" or attempt.get("mode") != "standard"
                or attempt.get("worktree") != worktree or ledger.get("worktree") != worktree
                or ledger.get("version") != write_ownership.VERSION or not run.get("id")
                or ledger.get("runId") != run["id"] or run.get("cwd") != worktree
                or run.get("transport") != "cli" or run.get("status") != "failed"
                or not hard_timeout(run.get("error"))):
            return None
        if attempt.get("reviewRepairKey"):
            if attempt["reviewRepairKey"] != key or attempt.get("reviewRepairHardTimeout") is not True:
                return None
        else:
            # Older attempt records had no finding key. Their controller's saved
            # Review must identify the same findings before both failed runs.
            if (_finding_key(old_review.get("review") or {}) != key
                    or datetime.fromisoformat(old_review["time"]) > datetime.fromisoformat(attempt["startedAt"])):
                return None
        receipts = ledger.get("receipts") or {}
        bound = {p: receipts[p]["fingerprint"] for p in attempt.get("attributedChangedFiles") or []
                 if p in receipts and receipts[p].get("eventId") and receipts[p].get("fingerprint")
                 and receipts[p]["fingerprint"] == (attempt.get("afterSnapshot") or {}).get(p)}
        if not bound:
            return None
    # Earlier repair steps can update the same file. Confirm the most recent
    # attempt still contributed an owned change to this candidate.
    if not any(snapshot.get(p) == fingerprint for p, fingerprint in bound.items()):
        return None
    receipt = {"attemptId": attempt_id, "reviewRunId": last_review["id"],
               "priorRunIds": [r["id"] for r in after_review[-2:]], "hardSeconds": seconds}
    execution.setdefault("reviewRepairWindows", {})[group] = receipt
    return receipt


def pending_review(execution):
    review = execution.get("review") or {}
    if not review and (execution.get("automaticRecovery") or {}).get("repairKind") == "review":
        review = execution.get("previousReview") or {}
    return review if isinstance(review, dict) else {}


def finding_key(task):
    return _finding_key(pending_review(task.get("execution") or {}))


def matching_checks(execution, command):
    """Use an exact ledger command, allowing the CLI's shell wrapper."""
    if not isinstance(command, str) or not command.strip() or len(command) > 16000:
        return []
    try:
        parts = shlex.split(command)
    except ValueError:
        return []
    if len(parts) == 3 and Path(parts[0]).name in {"bash", "sh", "zsh"} and parts[1] == "-lc":
        command = parts[2]
    if not command.strip():
        return []
    return [{"check_id": verification_results.verification_identity(row), "scope": row.get("scope") or ""}
            for row in (execution.get("result") or {}).get("verification") or []
            if isinstance(row, dict) and row.get("command") == command
            and isinstance(row.get("scope") or "", str) and verification_results.verification_identity(row)]


def command_receipt(execution, run_id, item, basis, at):
    """Save a runner observation during the turn so a restart keeps it."""
    attempt = execution.get("implementationAttempt") or {}
    ledger = execution.get("writeOwnership") or {}
    if (attempt.get("status") != "running" or not attempt.get("reviewRepairKey")
            or ledger.get("attemptId") != attempt.get("id") or ledger.get("runId") != run_id
            or type(item.get("exit_code")) is not int or not isinstance(item.get("id"), str)):
        return
    checks = matching_checks(execution, item.get("command"))
    receipts = attempt.setdefault("reviewRepairCommands", [])
    if checks and not any(receipt["eventId"] == item["id"] for receipt in receipts):
        receipts.append({"runId": run_id, "eventId": item["id"], "checks": checks,
                         "exitCode": item["exit_code"], "basis": basis, "at": at,
                         "outputDigest": hashlib.sha256(str(item.get("aggregated_output") or "").encode()).hexdigest()})
        del receipts[:-24]


def observed_files(attempt, ledger, snapshot, worktree):
    if (not ledger.get("runId") or ledger.get("attemptId") != attempt.get("id")
            or ledger.get("worktree") != str(Path(worktree).resolve())):
        return {}
    before = attempt.get("beforeSnapshot") or {}
    return {path: receipt["fingerprint"] for path, receipt in (ledger.get("receipts") or {}).items()
            if isinstance(receipt, dict) and receipt.get("eventId") and receipt.get("fingerprint")
            and write_ownership.relative_path(path, worktree) == path
            and snapshot.get(path) == receipt["fingerprint"] != before.get(path)}


def resume_scope_problem(c, task):
    """Check current finding targets with only verifiable interrupted writes."""
    candidate = c.copy.deepcopy(task)
    execution = candidate["execution"]
    review = pending_review(execution)
    attempt = execution.get("implementationAttempt") or {}
    key = _finding_key(review)
    if not key or attempt.get("reviewRepairKey") != key:
        return "Review 定向修复依据已变化，请核对当前发现。"
    execution["review"] = review
    root = Path(candidate["worktree"]["path"])
    if (attempt.get("status") == "running" and attempt.get("worktree") == str(root)
            and attempt.get("reviewRepairBasis")
            and attempt["reviewRepairBasis"] == c.review_repair_basis(candidate, root).get("inputs")):
        # A restart may precede final ownership capture. Simulate the same
        # receipt-backed reconciliation without modifying the saved ledger.
        observed = observed_files(attempt, execution.get("writeOwnership") or {},
                                  c.worktree_change_snapshot(root), root)
        before = attempt.get("beforeSnapshot") or {}
        c.record_task_change_delta(candidate, {path: before[path] for path in observed if path in before},
                                   observed, attempt_id=attempt["id"])
    return c.review_repair_scope_problem(candidate)


def resume_instruction(task, review, snapshot, basis):
    """Resume against surviving work and receipts without closing any finding."""
    execution = task.get("execution") or {}
    key = _finding_key(review)
    worktree = (task.get("worktree") or {}).get("path")
    attempt = execution.get("implementationAttempt") or {}
    if (not key or not worktree or attempt.get("reviewRepairKey") != key
            or attempt.get("status") not in {"interrupted", "running"} or attempt.get("worktree") != worktree):
        return ""
    ledgers = {row.get("attemptId"): row for row in [*execution.get("writeOwnershipHistory", []),
                                                     execution.get("writeOwnership") or {}]}
    attempts = [*execution.get("implementationAttemptHistory", []), attempt]
    changes, commands = {}, {}
    for row in reversed(attempts):
        if (row.get("reviewRepairKey") != key or row.get("worktree") != worktree
                or row.get("status") not in {"interrupted", "running"}
                or row.get("reviewRepairBasis") != basis.get("inputs")):
            break
        ledger = ledgers.get(row.get("id"), {})
        if not ledger.get("runId") or ledger.get("worktree") != str(Path(worktree).resolve()):
            continue
        changes = {**observed_files(row, ledger, snapshot, worktree), **changes}
        for receipt in reversed(row.get("reviewRepairCommands") or []):
            if receipt.get("runId") != ledger["runId"] or receipt.get("basis") != basis:
                continue
            for check in receipt["checks"]:
                commands.setdefault((check["check_id"], check["scope"]), {**check, **{
                    field: receipt[field] for field in ("runId", "eventId", "exitCode", "outputDigest")}})
    findings = []
    for finding in review["findings"]:
        path = write_ownership.relative_path(finding["file"], worktree)
        findings.append({"finding_id": review_obligations.finding_id(finding), "file": finding["file"],
                         "title": finding["title"], "saved_fingerprint": changes.get(path)})
    return ("\n<review-repair-checkpoint>\n上次 Review 定向返修已中断。从当前文件和 diff 核对以下发现及直接依赖。"
            "有保存指纹的文件先核实已有修复，只修改仍可复现的部分。未取得有效回执、输入变化或仍失败的检查按原标准执行。"
            "命令回执保留实际退出码及输出指纹，仍须按对应 scope 核对通过标准。完成剩余工作后立即提交结构化实施报告，"
            "预留最后 5 分钟整理报告。完整原发现由独立 Review 复核。\n"
            + json.dumps({"findings": findings, "saved_files": changes,
                          "current_command_receipts": list(commands.values())}, ensure_ascii=False)
            + "\n</review-repair-checkpoint>\n")


def exhausted(task):
    execution = task.get("execution") or {}
    key = (execution.get("implementationAttempt") or {}).get("reviewRepairKey")
    review = pending_review(execution)
    return bool(key and key == _finding_key(review)
                and _finding_key(review, stable=True) in (execution.get("reviewRepairWindows") or {}))


def instruction(seconds):
    return (f"\n本次定向修复有一次 {seconds // 60} 分钟的收口窗口。沿用当前工作树，"
            "先逐项核对原独立 Review 发现，只修仍可复现的问题并运行受影响的必需检查。"
            "请至少留出最后 5 分钟整理报告，完成核对后立即返回本轮正式结构化实施结果，"
            "准确记录实际命令、结果、未完成项和待真机项目。独立 Review 仍由控制台另行启动。")
