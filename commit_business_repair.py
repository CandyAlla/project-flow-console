"""Explicitly return a failed commit check to the existing repair workflow.

Failures are transferred into the normal evidence ledger before the read-only
receipt is archived. A new standard execution and independent Review must close
every required check; this module never commits or approves device acceptance.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import subprocess

import blocker_recovery
import commit_business_recheck as recheck
import task_rules
import verification_results


FIELD = "commitBusinessRepair"
INSTRUCTION = "修复最近提交业务复核中的未通过项，完成实施检查后交由控制台独立 Review。"


def state(task):
    return (task.get("execution") or {}).get(FIELD) or {}


def require_standard(c, task, flow_mode):
    if state(task) and state(task).get("status") != "complete" and flow_mode != "standard":
        raise c.WorkflowError("提交业务返修必须完成标准执行与独立 Review，不能切换快速模式跳过审查。")


def completion_instruction(task):
    record = state(task)
    if record.get("status") != "pending" or record.get("startClean") is not True:
        return ""
    return ("本轮核实的是已有提交上的业务失败。确有缺陷时必须实际修复；若以当前源码和批准规则证实原报告误判，"
            "允许零写入返回 outcome=completed、changed_files=[]，不得制造文档或代码改动。"
            "零写入仍要求起点 HEAD 及源码保持不变、工作区干净、全部必需实施检查有新轮次真实通过证据、"
            "原问题以证据关闭，再由控制台独立审查已提交实现；Agent 自述不能放行。运行验收继续保留。")


def prompt(task):
    record = state(task)
    if not record or record.get("status") == "complete":
        return ""
    return ("\n这是提交业务复核后的定向返修，不是重新实施整份 Plan。仅核实并修复下列问题及其直接回归；"
            "既有报告是调查线索，必须以当前源码、原批准规则和用户后续输入判定。"
            "保留未解决项及运行验收；不得清空检查、弱化规则或把未运行写成通过。"
            "required implementation 检查须保留原 check_id+scope；只允许服务端凭完整执行凭证确认仍有效的项免于重跑，"
            "缺失、失效或失败项须执行并报告实际 command/evidence，不得自行声称旧 passed 仍有效。"
            "Review 问题的稳定 issue id 须逐项以证据关闭。"
            "本会话负责实施及实施检查；后续独立 Review 由控制台在收到实施结果后另启只读会话执行，"
            "不要为完成独立 Review 自行启动子代理或 Review 会话。"
            "若实施、必需实施检查及本轮应修问题都已完成，返回 outcome=completed；"
            "仅因控制台尚未执行后续 Review，不得返回 partial/blocked 或新增 open/actionable 问题。"
            "在 summary/risks 如实记录“独立 Review 尚未运行，由控制台继续”，不能声称 Review 已通过；"
            "已有真实 Review 缺陷和检查失败仍须逐项保留，不能按待执行步骤忽略。"
            "不要 Commit、Push、Merge、扩大到无关修改或执行未经授权的 Unity/设备操作。\n"
            + json.dumps({"checks": record["checks"], "reviewFindings": record["reviewFindings"],
                          "reviewIssues": record["reviewIssues"]}, ensure_ascii=False, indent=2)
            + merge_prompt(task))


def merge_prompt(task):
    packet = state(task).get("mergeContext")
    if not packet:
        return ""
    return ("\n以下是返修起点已核实的合并批准依据；保留两侧已批准能力，修复交互问题。"
            "这是历史起点，不是本轮修复后源码或检查通过的证据；须读取当前文件并重新验证。\n"
            + recheck.commit_merge_context.prompt(packet))


def review_prompt(task):
    record = state(task)
    if not record or record.get("status") == "complete":
        return ""
    return ("\n这是提交业务失败返修的独立 Review。逐项核对原失败是否以当前代码及新检查证据关闭，"
            "并核对本轮修改的直接回归，保留未运行验收。原失败及 Review 发现：\n"
            + json.dumps({"checks": record["checks"], "findings": record["reviewFindings"]}, ensure_ascii=False)
            + merge_prompt(task))


def _validate(c, task, payload):
    committed_repair = (task.get("stage") == "verify"
                        and task.get("acceptanceMode") == "device_after_commit"
                        and (task.get("git") or {}).get("committed") is True
                        and bool((task.get("git") or {}).get("commitId"))
                        and (task.get("bugfix") or {}).get("status") not in {"running", "review"})
    if committed_repair:
        c.ensure_task_open(task)
    else:
        c.ensure_flow_action_allowed(task, "commit/confirm-manual")
    if (task.get("activeJob") or task.get("jobState") in {"queued", "running"}
            or task.get("archivedAt") or (task.get("git") or {}).get("committed") and not committed_repair):
        raise c.WorkflowError("任务正在运行、已归档或已确认提交，不能启动提交业务返修。")
    if c.SERVER_SHUTTING_DOWN.is_set() or c.checkout_execution_owner(task):
        raise c.WorkflowError("服务正在停止或当前 Worktree 正被使用，请稍后重试。")
    if (task.get("worktree") or {}).get("status") != "ready":
        raise c.WorkflowError("Worktree 尚未准备完成，不能返修。")
    record = recheck.state(task)
    if (record.get("status") != "needs_attention" or not record.get("runId")
            or payload.get("runId") != record["runId"]):
        raise c.WorkflowError("最近复核报告已变化或没有可返修的失败，请刷新后重新选择。")
    root = Path(task["worktree"]["path"])
    status = c.git_status(root)
    if not payload.get("digest") or payload["digest"] != status["digest"]:
        raise c.WorkflowError("Git 状态已变化，未启动返修；请刷新后重新核对。")
    if c.unfinished_git_operation(root):
        raise c.WorkflowError("存在未完成的 Git 操作，不能启动返修。")
    if committed_repair:
        if status["entries"]:
            raise c.WorkflowError("已提交任务的返修须从干净工作区开始；请先处理当前未提交改动。")
        if c.run_command(["git", "merge-base", "--is-ancestor", task["git"]["commitId"], status["head"]], root).returncode:
            raise c.WorkflowError("当前 HEAD 不包含原关联提交，不能直接启动该提交的返修。")
    c.require_plan_unblocked(task)
    if task_rules.validate_binding(task) or not task_rules.current_digest(task):
        raise c.WorkflowError("任务规则未正确绑定，请先核实当前规则。")
    if (record.get("sourceSignature") != recheck.signature(task)
            or record.get("basis") != recheck.basis(c, task)):
        raise c.WorkflowError("复核报告依据已变化，请先重新检查业务并 Review，再按当前报告返修。")
    if record.get("mergeContext"):
        recheck.commit_merge_context.validate_packet(c, task, record["mergeContext"])
    if record.get("mode") == "working_tree":
        recheck.commit_repair_scope.validate(c, task, record["repairScope"])
    if status["entries"]:
        decorated = c.decorate_git_status_for_task(task, status)
        if (decorated.get("taskChangeOwnershipKnown") is not True
                or decorated.get("mixedEntries") or decorated.get("foreignEntries")
                or {row["path"] for row in decorated.get("taskEntries", [])}
                != {row["path"] for row in status["entries"]}):
            raise c.WorkflowError("工作区含未确认归属的改动，请先分开处理，不能直接纳入自动返修。")
    checks = recheck._check_output(c, task, record.get("checksReport"))
    review = record.get("review") or {}
    findings = []
    for saved in (record.get("previousReviewFindings") or [], review.get("findings") or []):
        if not isinstance(saved, list) or any(not isinstance(row, dict) for row in saved):
            raise c.WorkflowError("Review 问题记录无效，请重新复核。")
        for finding in saved:
            if finding not in findings:
                findings.append(copy.deepcopy(finding))
    if not any(row["status"] != "passed" for row in checks) and not findings:
        raise c.WorkflowError("本轮没有可定向返修的业务失败或 Review 问题，请先核实完整报告。")
    return status, checks, findings


def start(c, task_id, payload):
    """Validate, transfer every failure, and queue one standard execution."""
    with c.LOCK:
        original = copy.deepcopy(c.TASKS.get(task_id))
        if original is None:
            raise c.WorkflowError("任务不存在或本地状态已被清理。")
        status, checks, findings = _validate(c, original, payload)
        candidate = copy.deepcopy(original)
        execution = candidate["execution"]
        receipt = execution[recheck.FIELD]
        context = copy.deepcopy(receipt["basis"])
        context.update({"run_id": (receipt.get("checksRun") or {}).get("runId") or receipt["runId"],
                        "recorded_at": receipt.get("finishedAt") or receipt.get("startedAt") or c.now_iso()})
        result = execution["result"]
        previous_runs = {str((row.get("verification_context") or {}).get("run_id") or "")
                         for row in result.get("verification") or [] if isinstance(row, dict)}
        previous_runs.add(context["run_id"])
        # Transfer the failures too: merely archiving a receipt would resurrect
        # the older successful result that the read-only recheck left untouched.
        reused, _ = recheck.evidence_reuse.select_checks(c, original, recheck._targets(original), context)
        reused_ids = {(row["check_id"], row["scope"]) for row in reused}
        fresh_checks = [row for row in checks if (row["check_id"], row["scope"]) not in reused_ids]
        result["verification"], result["verification_history"] = verification_results.merge_verification(
            result.get("verification"), fresh_checks, context=context, history=result.get("verification_history"))
        result["verification"], result["verification_history"] = recheck.evidence_reuse.merge_reused(
            result["verification"], reused, result["verification_history"])
        recheck.evidence_reuse.carry_check_receipts(original, candidate, reused)
        issues = []
        for index, finding in enumerate(findings):
            identity = hashlib.sha256(f"{receipt['runId']}:{index}".encode()).hexdigest()[:16]
            issues.append({"id": "commit-review-" + identity,
                           "finding": "：".join(str(finding.get(key) or "") for key in ("title", "body")).strip("：") or "提交 Review 问题",
                           "status": "actionable", "evidence": [json.dumps(finding, ensure_ascii=False)],
                           "next_action": "核实并修复本项，以实际证据关闭，然后重新独立 Review。"})
        result["issues"] = blocker_recovery.merge_recheck_checks(result.get("issues"), issues)
        if isinstance(execution.get("review"), dict):
            execution["previousReview"] = copy.deepcopy(execution["review"])
        execution["review"] = copy.deepcopy(receipt.get("review")) if findings else None
        execution[FIELD] = {"status": "pending", "sourceRunId": receipt["runId"],
                            "startedAt": c.now_iso(), "head": status["head"],
                            "startClean": not bool(status["entries"]), "startBasis": copy.deepcopy(receipt["basis"]),
                            "reviewPaths": copy.deepcopy(c.task_changed_files(candidate)),
                            "checks": copy.deepcopy(checks), "reviewFindings": copy.deepcopy(findings),
                            "reviewIssues": copy.deepcopy(issues), "sourceEvidenceRunId": context["run_id"],
                            "previousEvidenceRunIds": sorted(previous_runs - {""}),
                            "mergeContext": copy.deepcopy(receipt.get("mergeContext")),
                            "ruleContractDigest": task_rules.current_digest(candidate),
                            "requiredChecks": copy.deepcopy(recheck._targets(candidate))}
        execution.setdefault(recheck.FIELD + "History", []).append(copy.deepcopy(receipt))
        execution.pop(recheck.FIELD)
        execution.update({"status": "needs_attention", "phase": "implementation", "mode": "standard",
                          "flowMode": "standard", "transport": "exec", "recheckBlockers": False,
                          "completionBlockers": [], "error": "", "requiresFreshReviewSession": True})
        c.archive_execution_blocker_recheck(execution)
        if (original.get("git") or {}).get("committed"):
            # Preserve the confirmed delivery and every failed check before
            # starting the same Bug cycle used for other post-commit repairs.
            previous = candidate.get("bugfix") or {}
            history = copy.deepcopy(previous.get("history") or [])
            if previous.get("status") not in {None, "idle"}:
                history.append({key: copy.deepcopy(value) for key, value in previous.items() if key != "history"})
            registered = original["git"]
            candidate["bugfix"] = {
                "status": "running", "description": INSTRUCTION, "attachments": [],
                "fromCommit": {"commitId": registered["commitId"], "message": registered.get("message", ""),
                               "source": registered.get("commitSource", ""),
                               "confirmedAt": registered.get("confirmedAt", ""), "startHead": status["head"]},
                "startedAt": c.now_iso(), "completedAt": "", "resultCommit": "",
                "history": history[-20:], "executionMode": "standard", "sourceBusinessRecheck": receipt["runId"],
            }
            candidate["stage"] = "bugfix"
            candidate["maxStageIndex"] = c.STAGE_INDEX["bugfix"]
            execution["mode"] = "bugfix"
            execution["taskChangedFiles"] = []
            execution.pop("taskMixedChangedFiles", None)
            execution.pop("taskChangedFileFingerprints", None)
            if (candidate.get("knowledge") or {}).get("candidates"):
                candidate["knowledge"] = c.default_knowledge()
        elif candidate.get("stage") == "bugfix":
            candidate["bugfix"]["status"] = "running"
        else:
            candidate["stage"] = "execute"
        candidate["verification"] = {"approved": False, "checks": [], "note": "",
                                     "revision": int((candidate.get("verification") or {}).get("revision") or 0) + 1}
        candidate["git"] = {**c.decorate_git_status_for_task(candidate, status), "committed": False, "commitId": ""}
        try:
            with c.mutate_task(task_id) as live:
                live.clear()
                live.update(candidate)
            # This controller instruction is not a new user/product decision.
            # The worker still receives it below, without polluting merge inputs.
            c.prepare_execution_request(task_id, False, feedback="", flow_mode="standard")
            c.launch_job(task_id, "execution", lambda: c.execution_job(task_id, INSTRUCTION))
        except Exception:
            thread = c.ACTIVE_THREADS.get(task_id)
            if thread is None or not thread.is_alive():
                c.ACTIVE_THREADS.pop(task_id, None)
                with c.mutate_task(task_id) as live:
                    live.clear()
                    live.update(original)
            raise
    return c.get_task_copy(task_id)


def _original_requirement_revision(c, task):
    record = state(task)
    revision = (record.get("startBasis") or {}).get("requirement_revision")
    if isinstance(revision, str) and revision:
        return revision
    # The first repair version did not copy startBasis into its marker, but
    # archived the exact validated recheck receipt. Recover only that recorded
    # origin; never certify old evidence with today's document contents.
    origins = {(row.get("basis") or {}).get("requirement_revision")
               for row in (task.get("execution") or {}).get(recheck.FIELD + "History", [])
               if isinstance(row, dict) and row.get("runId") == record.get("sourceRunId")
               and record.get("sourceRunId")}
    origins = {value for value in origins if isinstance(value, str) and value}
    if len(origins) != 1:
        raise c.WorkflowError("返修缺少可核对的原始需求版本，请重新复核；不能用当前材料补写旧证据。")
    return origins.pop()


def _checks_evidence(c, task, *, expected_requirement=None):
    record = state(task)
    execution = task.get("execution") or {}
    if record.get("ruleContractDigest") != task_rules.current_digest(task):
        raise c.WorkflowError("返修期间规则已变化，请重新核实规则与失败范围。")
    expected_requirement = expected_requirement or _original_requirement_revision(c, task)
    try:
        requirement = recheck.requirement_revision(c, task)
    except (KeyError, OSError, ValueError, c.WorkflowError) as exc:
        raise c.WorkflowError("原始需求材料缺失或已损坏，旧返修证据不能用于当前提交。") from exc
    if requirement != expected_requirement:
        raise c.WorkflowError("原始需求材料已变化，请按当前材料重新检查业务并 Review，不能沿用旧返修通过。")
    current = c.verification_evidence_context(task)
    if not current or c.blocking_verification_checks(task, execution.get("result") or {}):
        raise c.WorkflowError("提交业务返修仍有失败或过期检查，不能恢复提交。")
    ledger = (execution.get("result") or {}).get("verification") or []
    reusable, _ = recheck.evidence_reuse.select_checks(c, task, record["requiredChecks"], current)
    for required in record["requiredChecks"]:
        matches = [row for row in ledger if (row.get("check_id"), row.get("scope"))
                   == (required["check_id"], required["scope"])]
        if not matches or any(row.get("status") != "passed" for row in matches):
            raise c.WorkflowError("提交业务返修未重新通过全部必需检查。")
        for row in matches:
            context = row.get("verification_context") or {}
            observed = verification_results.context_for_check(current, required, binding=required)
            if (not context.get("run_id")
                    or context["run_id"] in record["previousEvidenceRunIds"] and row not in reusable
                    or not str(row.get("command") or "").strip() or not str(row.get("evidence") or "").strip()
                    or verification_results.evidence_freshness(context, observed, require_run=True)["status"] != "current"):
                raise c.WorkflowError("提交业务返修缺少本轮实际执行的检查证据，不能复用旧通过记录。")
    issue_rows = (execution.get("result") or {}).get("issues") or []
    if (blocker_recovery.execution_issue_errors(issue_rows)
            or any(row.get("status") in {"open", "actionable"} for row in issue_rows)):
        raise c.WorkflowError("提交业务返修仍有未关闭问题或缺少关闭证据，不能恢复提交。")
    issues = {row.get("id"): row for row in issue_rows}
    for expected in record["reviewIssues"]:
        issue = issues.get(expected["id"], {})
        if issue.get("status") != "resolved" or not issue.get("evidence"):
            raise c.WorkflowError("提交 Review 原问题尚无关闭证据，不能恢复提交。")
    return {**current, "requirement_revision": requirement}


def review_handoff_ready(c, task, *, queued=False):
    """Recheck completed implementation before the controller starts Review.

    Stale derived completion blockers may have become nonblocking after a fixed
    observer update. Recompute every gate without rewriting those old records,
    adopting files, closing issues, or treating the handoff as a Review pass.
    """
    execution = task.get("execution") or {}
    result = execution.get("result") or {}
    recheck_record = execution.get("blockerRecheck") or {}
    status_allowed = execution.get("status") == "needs_attention" or (
        queued and execution.get("status") == "queued" and task.get("activeJob") == "execution")
    if (state(task).get("status") != "pending" or not status_allowed
            or execution.get("phase") != "implementation" or execution.get("flowMode") != "standard"
            or task.get("stage") not in {"execute", "bugfix"} or task.get("archivedAt") or task.get("archived")
            or (task.get("verification") or {}).get("approved") or (task.get("git") or {}).get("committed")
            or not isinstance(result, dict) or result.get("outcome") not in {"completed", "ready_for_verification"}
            or recheck_record and not recheck_record.get("consumedAt")):
        return False
    try:
        candidate = copy.deepcopy(task)
        c.require_plan_unblocked(candidate)
        if task_rules.validate_binding(candidate):
            return False
        root = Path(candidate["worktree"]["path"])
        if c.unfinished_git_operation(root):
            return False
        _checks_evidence(c, candidate)
        return not c.execution_completion_blockers(candidate, candidate["execution"]["result"],
                                                   c.worktree_change_snapshot(root), [])
    except (KeyError, TypeError, ValueError, OSError, c.WorkflowError, subprocess.SubprocessError):
        return False


def committed_review_context(c, task, *, result=None):
    """Recognize unchanged committed delivery, never invent a new file delta."""
    if result is not None:
        task = copy.deepcopy(task)
        task["execution"]["result"] = result
    record = state(task)
    if (record.get("status") != "pending" or record.get("startClean") is not True
            or not record.get("reviewPaths") or task.get("archivedAt")
            or (task.get("git") or {}).get("committed")):
        return {}
    try:
        root = Path(task["worktree"]["path"])
        status = c.git_status(root)
        if status["entries"] or status["head"] != record["head"] or c.unfinished_git_operation(root):
            return {}
        current = _checks_evidence(c, task)
        start = record.get("startBasis") or {}
        if (any(start.get(key) != value for key, value in current.items())
                or start.get("full_source_revision") != verification_results.source_fingerprint(root)):
            return {}
        return {"changed_files": copy.deepcopy(record["reviewPaths"]), "committed_head": status["head"],
                "merge_context": copy.deepcopy(record.get("mergeContext")),
                "verification_result": copy.deepcopy(task["execution"]["result"])}
    except (KeyError, TypeError, ValueError, OSError, c.WorkflowError, subprocess.SubprocessError):
        return {}


def _evidence(c, task, *, expected_requirement=None):
    execution = task.get("execution") or {}
    review = execution.get("review") or {}
    if (execution.get("flowMode") != "standard" or review.get("verdict") != "pass"
            or review.get("findings") or c.current_review_binding(task)):
        raise c.WorkflowError("提交业务返修尚未完成当前规则的独立 Review，不能恢复提交。")
    return _checks_evidence(c, task, expected_requirement=expected_requirement)


def complete(c, task):
    record = state(task)
    if not record:
        return
    current = _evidence(c, task)
    root = Path(task["worktree"]["path"])
    if (not c.execution_delivery_paths(task, c.worktree_change_snapshot(root),
                                       task["execution"].get("roundChangedFiles") or [])
            and not committed_review_context(c, task)):
        raise c.WorkflowError("零写入返修的已提交基线已变化，未采用本轮 Review。")
    record.update({"status": "complete", "completedAt": c.now_iso(), "basis": current,
                   "review": copy.deepcopy(task["execution"]["review"])})


def require_ready(c, task):
    record = state(task)
    if not record:
        return
    if record.get("status") != "complete":
        raise c.WorkflowError("提交业务返修尚未完成检查与独立 Review，不能提交。")
    # A later explicit read-only business recheck can supersede this receipt
    # with new checks and Review; never make the old repair another dead end.
    fresh_recheck = recheck.current(c, task)
    current = _evidence(c, task, expected_requirement=(recheck.state(task).get("basis") or {}).get("requirement_revision")
                        if fresh_recheck else None)
    if fresh_recheck:
        return
    recorded_basis = copy.deepcopy(record.get("basis") or {})
    if "requirement_revision" not in recorded_basis:
        recorded_basis["requirement_revision"] = _original_requirement_revision(c, task)
    if recorded_basis != current or record.get("review") != task["execution"].get("review"):
        raise c.WorkflowError("提交业务返修的代码或审查依据已变化，请按当前版本重新复核。")


def archive_completed(execution):
    record = execution.get(FIELD)
    if isinstance(record, dict) and record.get("status") == "complete":
        execution.setdefault(FIELD + "History", []).append(copy.deepcopy(record))
        execution.pop(FIELD)
