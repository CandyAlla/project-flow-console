"""Read-only review of existing task commits, followed by explicit registration.

A Git match never repairs an interrupted task. The controller re-runs the
approved checks, independently reviews the full linear chain and resolves
each old blocker before it can offer a separate registration action.
"""
from __future__ import annotations

import copy
import hashlib
from pathlib import Path
import subprocess

import approved_plan
import baseline_log_checks
import blocker_recovery
import commit_merge_context
import device_acceptance
import director_check_recovery
import director_plan
import evidence_reuse
import external_chain_review as chain
import recheck_evidence
import recheck_rejections
import read_only_report_recovery
import reviewed_external_commit as external
import task_rules
import verification_results
import workflow_review_gate


def _eligibility(c, task, *, running=False):
    c.ensure_task_open(task)
    c.require_current_director_decision(task)
    execution = task.get("execution") or {}
    git = task.get("git") or {}
    device = task.get("deviceAcceptance") or {}
    manual = task.get("acceptanceMode", device_acceptance.MANUAL) == device_acceptance.MANUAL
    committed = git.get("committed") is True
    eligible_stage = (task.get("stage") == "execute" and not committed
                      or task.get("stage") == "verify" and (
                          manual and (not committed or git.get("commitSource") == "manual")
                          or device_acceptance.enabled(task) and committed))
    if (task.get("archivedAt") or director_plan.analysis_only(task)
            or not (manual or device_acceptance.enabled(task)) or (task.get("verification") or {}).get("approved")
            or (task.get("plan") or {}).get("approved") is not True
            or (task.get("bugfix") or {}).get("status") not in {None, "idle", "complete"}
            or device.get("runs") or device.get("status") not in {None, "waiting_commit", "waiting_build", "waiting_implementation"}
            or device.get("error") or task.get("reviewedExternalRegistration")
            or not eligible_stage
            or (execution.get("commitBusinessRepair") or {}).get("status") not in {None, "complete"}):
        raise c.WorkflowError("仅能核对已批准、未验收的原任务提交。已有设备轮次、返修或受审登记请在原流程核对。")
    if running:
        if task.get("activeJob") != "commit_business_recheck":
            raise c.WorkflowError("当前补审已不再持有任务。")
    elif task.get("activeJob") or task.get("jobState") in {"queued", "running"}:
        raise c.WorkflowError("任务正在执行或排队，请等待结束后再核对。")
    if not isinstance(execution.get("result"), dict) or not device_acceptance.cases_for(task):
        raise c.WorkflowError("尚缺原实施报告或验收用例，请先在原任务补齐实施记录。")
    c.require_plan_unblocked(task)


def _binding(task):
    import commit_business_recheck as business
    execution, git = task["execution"], task["git"]
    return chain.digest({
        "task": task["id"], "execution": business.signature(task),
        "prior": {k: execution.get(k) for k in ("blockers", "phase", "previousReview", "recovery",
                   "automaticRecovery", "pendingReviewChecks", "commitBusinessRepair", "blockerRecheck", "recheckDiagnostics")},
        "commit": {k: git.get(k) for k in ("commitId", "committed", "commitSource")},
        "worktree": {k: task["worktree"].get(k) for k in ("path", "branch", "base", "preparedCommit", "dispatchCommit")},
        "initialCheckHead": execution.get("initialCheckHead"), "director": task.get("directorGuidance"),
        "override": task.get("userCommitOverride"), "platforms": task.get("acceptancePlatforms"),
        "device": task.get("deviceAcceptance"), "title": task.get("title"),
    })


def _blockers(task):
    execution = task["execution"]
    result = execution["result"]
    rows = []
    for values in (execution.get("completionBlockers"), execution.get("blockers"), result.get("blockers")):
        rows.extend([values] if isinstance(values, (str, dict)) else values or [])
    for source in (result, execution.get("recovery") or {}):
        rows.extend(item for item in source.get("issues") or [] if item.get("status") in {"open", "actionable"})
    recheck = execution.get("blockerRecheck") or {}
    if not recheck.get("consumedAt"):
        for key in ("reportedResult", "result"):
            rows.extend(item for item in (recheck.get(key) or {}).get("checks") or []
                        if item.get("status") in {"open", "actionable"})
    rows.extend(recheck_rejections.pending_checks(execution))
    rejected = execution.get("recheckDiagnostics") or {}
    if rejected.get("status") != "superseded":
        rows.extend(row.get("raw") or row for row in rejected.get("negative_findings") or []
                    if not row.get("requires_recheck"))
    if result.get("outcome") not in {None, "completed", "ready_for_verification"}:
        rows.append("原报告未确认完成，核实批准的全部实施范围及未完成项。")
    return blocker_recovery.normalize_blockers(rows)


def _review_checks(c, task):
    import commit_business_recheck as business
    checks = []
    for target in business._targets(task):
        binding = task_rules.check_binding(task, target["check_id"], target["scope"])
        pure = director_check_recovery.required_review_binding(binding)
        if pure or director_check_recovery.separate_review_required(binding):
            checks.append({k: binding[k] for k in ("check_id", "scope", "pass_criteria")})
            checks[-1]["review_only"] = pure
    for pending in task["execution"].get("pendingReviewChecks") or []:
        if not isinstance(pending, dict) or not any(
                   all(check[k] == pending.get(k) for k in ("check_id", "scope", "pass_criteria"))
                   for check in checks):
            raise c.WorkflowError("原待审检查与本次批准规则不一致，请先核对规则。")
    return checks


def local_targets(task):
    import commit_business_recheck as business
    return [t for t in business._targets(task) if not director_check_recovery.required_review_binding(
            task_rules.check_binding(task, t["check_id"], t["scope"]))]


def retained_plan(task, root, entries):
    """Recognize one unchanged, already observed Plan outside the Git delivery.

    The approved body remains authoritative. A later working document can be
    retained as a reference only when both snapshots of the last controlled
    implementation agree on its exact bytes and file mode.
    """
    path = (task.get("paths") or {}).get("planRelative")
    plan = task.get("plan") or {}
    if (not path or not plan.get("finalPath") or Path(path).suffix.lower() != ".md"
            or Path(path).is_absolute() or ".." in Path(path).parts
            or len(entries) != 1 or entries[0].get("code") != "??" or entries[0].get("path") != path):
        return ""
    document = root / path
    try:
        declared = Path(task["worktree"]["path"]) / path
        if (not document.is_file() or document.resolve() != document
                or root / plan["finalPath"] not in (declared, document) or declared.resolve() != document):
            return ""
        approved = approved_plan.context(task)
        if approved.get("status") != "approved_saved_body":
            return ""
        raw = document.read_bytes()
        value = hashlib.sha256(str(document.lstat().st_mode).encode("ascii") + raw).hexdigest()
        attempt = (task.get("execution") or {}).get("implementationAttempt") or {}
        observed = [(attempt.get(k) or {}).get(path) for k in ("beforeSnapshot", "afterSnapshot")]
        if observed == [value, value] or (not any(observed) and raw == approved["body"].encode()):
            return path
    except OSError:
        pass
    return ""


def _packet(c, task):
    import commit_business_recheck as business
    _eligibility(c, task)
    if task_rules.validate_binding(task) or not task_rules.current_digest(task) or not business._targets(task):
        raise c.WorkflowError("缺少已确认的实施检查规则，请核实原任务需求与方案。")
    wt, execution, git = task["worktree"], task["execution"], task["git"]
    base = wt.get("preparedCommit") or execution.get("initialCheckHead") or wt.get("base")
    if not wt.get("path") or not chain._SHA.fullmatch(base or ""):
        raise c.WorkflowError("未记录原任务准备提交，无法自动核对已有提交范围。")
    root = Path(wt["path"]).resolve()
    status = c.git_status(root)
    head = status["head"]
    retained = retained_plan(task, root, status["entries"])
    if (not status["branch"] or status["branch"] != wt.get("branch") or not chain._SHA.fullmatch(head)
            or (status["entries"] and not retained) or c.unfinished_git_operation(root)):
        raise c.WorkflowError("请先核对任务原分支并处理未提交改动或未结束的 Git 操作。")
    # A predecessor may have advanced this checkout before the first
    # implementation. Never offer its commits as the successor's own work.
    initial = execution.get("initialCheckHead")
    if initial and initial != base:
        if not chain._SHA.fullmatch(initial) or external._git(root, "merge-base", base, initial).decode().strip() != base:
            raise c.WorkflowError("实施起点未继承工作树准备提交，请先核对基线。")
        base = initial
    history = external._git(root, "rev-list", "--first-parent", "--parents", "--max-count=65",
                            head, "^" + base).decode().splitlines()
    if not history or len(history) > 64:
        raise c.WorkflowError("没有新提交或提交超过 64 笔，请核实任务基线与实际改动范围。")
    parent, commits, paths = base, [], set()
    for line in reversed(history):
        parts = line.split()
        if len(parts) != 2 or parts[1] != parent:
            raise c.WorkflowError("原任务提交含合并或分叉，请先人工核对归属和合并结果。")
        entries = chain._entries(root, parent, parts[0])
        selected = sorted(entries)
        if not selected or any(p != p.strip() or "\\" in p or "\n" in p or "\r" in p for p in selected):
            raise c.WorkflowError("提交含空变更或无法准确审查的文件名。")
        paths.update(selected)
        commits.append({"sha": parts[0], "parent": parent, "entries": entries, "paths": selected,
                        "patchStats": chain.patch_stats(root, parent, parts[0]),
                        "reviewPaths": selected})
        commits[-1]["patchSegments"] = chain.patch_segments(root, commits[-1])
        parent = parts[0]
    if parent != head or git.get("committed") and git.get("commitId") not in {row["sha"] for row in commits}:
        raise c.WorkflowError("当前提交不包含原任务登记的提交，不能替换验收关联。")
    delta = chain._entries(root, base, head)
    if not delta or (c.execution_delivery_kind(task) == "implementation"
                     and all(c.execution_path_is_documentation(task, p) for p in delta)):
        raise c.WorkflowError("任务基线到当前 HEAD 没有要求的实际净改动。")
    if retained and retained in paths:
        raise c.WorkflowError("未跟踪的方案也被提交链改动，请先核对原方案和实际交付范围。")
    files = external.committed_snapshot(root, head, paths, retained=[retained] if retained else ())
    if not files or c.git_status(root)["digest"] != status["digest"] or c.unfinished_git_operation(root):
        raise c.WorkflowError("无法核对当前索引、提交对象和工作树内容，未采用已有提交。")
    mixed = set(execution.get("taskMixedChangedFiles") or [])
    owned = set(execution.get("taskChangedFiles") or []) - mixed
    packet = {"taskId": task["id"], "branch": status["branch"], "base": base, "head": head,
              "gitDigest": status["digest"], "handoff": True, "binding": _binding(task),
              "requirement": business.requirement_revision(c, task), "originalRun": "", "retainedPlan": retained,
              "handoffBlockers": _blockers(task), "reviewChecks": _review_checks(c, task),
              "commits": commits, "reviewPaths": sorted(paths),
              "files": [{"path": p, "committed": files[p], "role": "task_owned" if p in owned else "verify_scope"}
                        for p in sorted(paths)]}
    return {**packet, "digest": chain.digest(packet)}


def require_scope(c, task, packet, *, running):
    _eligibility(c, task, running=running)
    if (packet["taskId"] != task["id"] or packet["binding"] != _binding(task)
            or packet["digest"] != chain.digest({k: v for k, v in packet.items() if k != "digest"})):
        raise c.WorkflowError("任务、原问题或提交依据已变化，需重新核对。")


def require_checks(c, task):
    import commit_business_recheck as business
    record = business.state(task)
    run = record.get("checksRun") or {}
    report = record.get("checksReport")
    targets = local_targets(task)
    observed = business._check_output(c, task, report, targets=targets)
    if not targets:
        return
    artifact = evidence_reuse._artifact(c, task, run)
    if not artifact or run.get("sessionSlot") != "commitBusinessChecks" or artifact[0] != report:
        raise c.WorkflowError("未取得本轮业务核实的有效执行记录。")
    for row in observed:
        command = recheck_evidence.command_text(row.get("command"))
        matches = [item for item in run.get("commandExecutions") or [] if command and
                   recheck_evidence.command_text(item.get("command")) == command]
        if (row.get("status") != "passed" or row.get("supersedes") or not matches
                or any(type(item.get("exitCode")) is not int or item["exitCode"] != 0 for item in matches)):
            raise c.WorkflowError("实施检查缺少与本轮实际执行一致的成功命令，不能登记。")


def _require_review(c, task):
    import commit_business_recheck as business
    record = business.state(task)
    require_checks(c, task)
    chain.validate_review(c, task, record)
    review = record["review"]
    if review.get("verdict") != "pass" or review.get("findings") != [] or c.current_review_binding(task, review):
        raise c.WorkflowError("仍有未通过的独立审查或未关闭的发现，不能登记。")
    checks = record["externalChain"]["reviewChecks"]
    rows = workflow_review_gate.review_check_results(review, checks, task["worktree"]["path"]) if checks else []
    if checks != _review_checks(c, task) or checks and not rows:
        raise c.WorkflowError("独立审查仍缺本轮逐项检查的通过记录或有效源码引用。")
    return rows


def _record_review_checks(c, candidate, record, result, rows):
    """Register only reviewer-owned checks. Mixed checks also need a local run."""
    checks = record["externalChain"]["reviewChecks"]
    if not checks:
        return
    context = c.verification_evidence_context(candidate)
    receipt = record["reviewRun"]
    execution = candidate["execution"]
    execution.setdefault("evidenceReviewRuns", []).append({
        "id": record["runId"], "taskId": candidate["id"], "status": "complete",
        "startedAt": record["startedAt"], "finishedAt": receipt["finishedAt"],
        "candidate": {"evidence_context": context, "repair": director_check_recovery.review_repair_request(candidate)},
        "report": record["review"], "receipt": receipt, "checks": checks, "observed": checks})
    owned = {(row["check_id"], row["scope"]) for row in checks if row["review_only"]}
    for row in rows:
        if (row["check_id"], row["scope"]) not in owned:
            continue
        origin = read_only_report_recovery.review_row_origin(receipt, row)
        # A prior failure can be retired only with an actual command for
        # the cited source, as required by the standard verification ledger.
        refs = {ref.rsplit(":", 1)[0] for ref in row["evidence"].splitlines()}
        for read in origin.get("externalPatchReads") or []:
            if refs.intersection(read["paths"]):
                row["command"] = read["command"]
                break
        result["verification"], result["verification_history"] = verification_results.merge_verification(
            result.get("verification"), [row], history=result.get("verification_history"),
            context={**context, "executor": "independent_review", "run_id": origin["runId"],
                     "recorded_at": origin["finishedAt"]})
    execution.pop("pendingReviewChecks", None)


def _prepare(c, task, result):
    """Only adjust a private copy, after checking the new evidence."""
    import commit_business_recheck as business
    reviewed = _require_review(c, task)
    candidate = copy.deepcopy(task)
    execution = candidate["execution"]
    record = business.state(candidate)
    summary = record["review"]["external_chain_review"]
    evidence = {r["id"]: r["evidence"] for r in summary.get("resolutions") or []}
    result = copy.deepcopy(result)
    for item in result.get("issues") or []:
        if item.get("status") in {"open", "actionable"}:
            if item.get("id") not in evidence:
                raise c.WorkflowError("原实施问题没有逐项关闭依据，不能登记。")
            item.update(status="resolved", evidence=[evidence[item["id"]]])
    if blocker_recovery.execution_issue_errors(result.get("issues")):
        raise c.WorkflowError("原问题或待验范围不完整，需回原任务核实。")
    result.update(outcome="ready_for_verification", blockers=[], summary=summary["chain_impact"])
    fields = ["status", "phase", "error", "review", "reviewStatus", "reviewBindingErrors", "reviewInputDigest",
              "result", "checkResults",
              "blockers", "completionBlockers", "recovery", "commitCheckRecheck", "pendingReviewChecks",
              *[r[0] for r in c.BASELINE_CHECK_ASSESSORS]]
    record["previousExecution"] = {k: execution[k] for k in fields if k in execution}
    for field in ("blockerRecheck", "recheckBlockers"):
        if field in execution:
            record["previousExecution"][field] = copy.deepcopy(execution[field])
    _record_review_checks(c, candidate, record, result, reviewed)
    if not (execution.get("blockerRecheck") or {}).get("consumedAt"):
        c.consume_execution_recheck(execution)
    recheck_rejections.supersede(execution, at=c.now_iso(), run=record["reviewRun"])
    execution.update(status="complete", phase="complete", error="", result=result, blockers=[], completionBlockers=[],
                     review=copy.deepcopy(record["review"]), reviewStatus="complete", reviewBindingErrors=[],
                     reviewInputDigest=record["externalChain"]["gitDigest"],
                     recovery=blocker_recovery.recovery_state(result.get("issues")))
    if business._observe_maintenance(c, candidate) or c.pilot_delivery_errors(candidate):
        raise c.WorkflowError("业务、维护检查或协作依据尚未关闭，保留原实施记录。")
    if baseline_log_checks.conflicting_delivery_directive(candidate):
        raise c.WorkflowError("工作树方案新增的日志扫描要求与已批准范围不一致，请先核对该条款。")
    c.require_knowledge_usage(candidate, "execution")
    device_acceptance.require_implementation(c, candidate)
    return candidate


def finish(c, task, result, run_id):
    """Keep the new review separate from the original until the user confirms."""
    import commit_business_recheck as business
    _prepare(c, task, result)
    with c.mutate_task(task["id"]) as live:
        business._guard(c, task["id"], run_id)
        record = business.state(live)
        record.update(status="complete", phase="complete", finishedAt=c.now_iso(), pendingRegistration=True,
                      proposedResult=result, resultDigest=chain.digest(result),
                      summary="已有提交检查和独立补审通过。待你核对登记，尚未改变原任务或批准验收。", error="")
        c.add_event(live, record["summary"], "ok")


def registered(c, task, record):
    git = task.get("git") or {}
    packet = record["externalChain"]
    if (not record.get("registeredAt") or record.get("pendingRegistration") is not False
            or not git.get("committed") or git.get("commitId") != record.get("head")
            or packet["head"] != record["head"] or packet["taskId"] != task["id"]
            or packet["branch"] != task["worktree"].get("branch")
            or packet["digest"] != chain.digest({k: v for k, v in packet.items() if k != "digest"})):
        return False
    if packet.get("retainedPlan"):
        root = Path(task["worktree"]["path"]).resolve()
        if retained_plan(task, root, c.git_status(root)["entries"]) != packet["retainedPlan"]:
            return False
    _require_review(c, task)
    return True


def _matching(c, task, packet):
    import commit_business_recheck as business
    record = business.state(task)
    if (record.get("mode") != "handoff" or record.get("status") != "complete"
            or record.get("pendingRegistration") is not True or packet != record.get("externalChain")
            or record.get("head") != packet["head"] or record.get("sourceSignature") != business.signature(task)
            or record.get("resultDigest") != chain.digest(record.get("proposedResult"))
            or record.get("basis") != business.basis(c, task)):
        return False
    commit_merge_context.validate_packet(c, task, record["mergeContext"])
    _require_review(c, task)
    return True


def _preview_id(task, packet):
    """An old tab cannot replace a newer review, even at the same HEAD."""
    record = task["execution"].get("commitBusinessRecheck") or {}
    return chain.digest([packet["digest"], record.get("runId"), record.get("status"),
                         record.get("pendingRegistration")])


def preview(c, task_id):
    try:
        task = c.get_task_state_copy(task_id)
        if c.task_has_active_work(task) or c.checkout_execution_owner(task):
            raise c.WorkflowError("当前任务或工作树仍在使用，请等待结束后再核对。")
        packet = _packet(c, task)
        try:
            ready = _matching(c, task, packet)
        except (KeyError, ValueError, OSError, subprocess.SubprocessError, c.WorkflowError):
            # Missing or stale artifacts may never be registered. Allow a
            # separate fresh review of the newly observed checkout.
            ready = False
        record = task["execution"].get("commitBusinessRecheck") or {}
        return {**{k: packet[k] for k in ("base", "head", "branch", "retainedPlan")},
                "digest": _preview_id(task, packet),
                "paths": packet["reviewPaths"], "unconfirmedPaths": [r["path"] for r in packet["files"] if r["role"] != "task_owned"],
                "commits": [{"sha": row["sha"], "paths": row["paths"]} for row in packet["commits"]],
                "registered": bool(task["git"].get("committed")), "canRegister": ready,
                "reviewRunId": record["reviewRun"]["runId"] if ready else ""}
    except (KeyError, ValueError, OSError, subprocess.SubprocessError) as exc:
        raise c.WorkflowError("无法核实当前提交范围，请检查原任务工作树、基线和审查记录。") from exc


def _local_merge(c, root, task_head, supplied):
    """Record a direct merge into a local branch without changing the reviewed checkout."""
    if not isinstance(supplied, dict) or set(supplied) != {"branch", "commitId"}:
        raise c.WorkflowError("请提供本地目标分支和合并提交的完整 SHA。")
    branch, merge = supplied["branch"], supplied["commitId"]
    if (not isinstance(branch, str) or not branch or len(branch) > 255 or not branch.isprintable()
            or not isinstance(merge, str) or not chain._SHA.fullmatch(merge)):
        raise c.WorkflowError("本地目标分支或合并提交格式无效。")
    ref = "refs/heads/" + branch
    external._git(root, "check-ref-format", ref)
    tip = external._git(root, "show-ref", "--verify", "--hash", ref).decode().strip()
    parents = external._git(root, "rev-list", "--parents", "-1", merge).decode().split()
    if len(parents) != 3 or parents[0] != merge or parents[2] != task_head:
        raise c.WorkflowError("合并提交的第二父提交必须是本次补审的任务提交。")
    # Being reachable through another merged branch would not establish the named target.
    if tip != merge and merge not in external._git(
            root, "rev-list", "--first-parent", tip, "^" + parents[1]).decode().splitlines():
        raise c.WorkflowError("目标分支的第一父提交历史中未找到该合并。")
    return {"branch": branch, "commitId": merge, "firstParent": parents[1],
            "taskCommitId": task_head, "observedHead": tip, "recordedAt": c.now_iso()}


def _register(c, task, packet, review_run_id, local_merge=None):
    import commit_business_recheck as business
    record = business.state(task)
    if (not review_run_id or not _matching(c, task, packet) or record["reviewRun"]["runId"] != review_run_id):
        raise c.WorkflowError("当前提交、检查或独立补审依据已变化，请刷新后重新核实。")
    candidate = _prepare(c, task, record["proposedResult"])
    receipt = business.state(candidate)
    root = Path(task["worktree"]["path"])
    status = c.git_status(root)
    if status["digest"] != packet["gitDigest"]:
        raise c.WorkflowError("核对期间提交已变化，请重新核对。")
    current = task["git"]
    now = c.now_iso()
    message = c.command_ok(["git", "show", "-s", "--format=%s", status["head"]], root)
    receipt.update(previousGit=current, previousVerification=task.get("verification"), registeredAt=now,
                   pendingRegistration=False, summary="已登记补审通过的当前提交，尚未批准验收。")
    candidate["git"] = {**status, "committed": True, "commitId": packet["head"], "confirmedAt": now,
                        "message": message, "commitSource": "manual"}
    if device_acceptance.enabled(candidate):
        if current.get("committed") and current["commitId"] != packet["head"]:
            candidate.setdefault("deviceAcceptance", {}).setdefault("commitHistory", []).append(
                {"from": current["commitId"], "to": packet["head"], "at": now, "source": "handoff_review"})
        device_acceptance.after_commit(candidate, now)
    else:
        candidate["stage"] = "verify"
        candidate["maxStageIndex"] = max(candidate.get("maxStageIndex") or 0, c.STAGE_INDEX["verify"])
        candidate["verification"] = {"approved": False, "checks": [], "note": "",
                                     "revision": int((task.get("verification") or {}).get("revision") or 0) + 1}
    receipt["resultSignature"] = business.signature(candidate)
    if device_acceptance.enabled(candidate):
        device_acceptance.require_startable(c, candidate, {"commitId": packet["head"]})
    else:
        business.require_current(c, candidate)
        c.ensure_flow_action_allowed(candidate, "verification")
    with c.mutate_task(task["id"]) as live:
        if (live != task or c.SERVER_SHUTTING_DOWN.is_set() or task["id"] in c.CANCEL_REQUESTED
                or _packet(c, live) != packet or not _matching(c, live, packet)):
            raise c.WorkflowError("核对期间任务或工作树已变化，未登记。")
        if local_merge is not None:
            receipt["localMerge"] = _local_merge(c, root, packet["head"], local_merge)
        for key in ("stage", "maxStageIndex", "git", "verification", "deviceAcceptance", "execution"):
            if key in candidate:
                live[key] = candidate[key]
        c.add_event(live, receipt["summary"] + " " + packet["head"][:12], "ok")
        if local_merge is not None:
            merge = receipt["localMerge"]
            c.add_event(live, f"已核实任务提交 {packet['head']} 合入本地 {merge['branch']}，"
                        f"合并提交 {merge['commitId']}。验收仍待完成。", "ok")


def submit(c, task_id, payload):
    import commit_business_recheck as business
    try:
        action = payload.get("action")
        if action not in ("review", "retryReview", "register"):
            raise c.WorkflowError("请选择只读补审或登记当前受审提交。")
        task = c.get_task_state_copy(task_id)
        if c.task_has_active_work(task) or c.checkout_execution_owner(task):
            raise c.WorkflowError("当前任务或工作树仍在使用。")
        packet = _packet(c, task)
        if payload.get("head") != packet["head"] or payload.get("digest") != _preview_id(task, packet):
            raise c.WorkflowError("提交范围或任务已变化，请刷新后重新核对。")
        if action in ("review", "retryReview"):
            return business.start(c, task_id, {"head": packet["head"], "digest": packet["gitDigest"],
                                               "preview": payload["digest"]}, handoff=packet,
                                  retry_review=action == "retryReview")
        with c.GIT_WRITE_LOCK, c.checkout_git_operation(task_id):
            _register(c, task, packet, payload.get("reviewRunId"), payload.get("localMerge"))
        return c.get_task_snapshot(task_id)
    except (KeyError, ValueError, OSError, subprocess.SubprocessError) as exc:
        raise c.WorkflowError("已有提交的范围或证据无法核实，请刷新后重新核对。") from exc
