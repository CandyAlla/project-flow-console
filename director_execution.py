"""Advance a selected requirement through its project's existing execution workflow."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import subprocess
import uuid
from pathlib import Path

import commit_handoff
import device_acceptance
import director_acceptance
import director_decision_revision
import director_device_acceptance
import director_discussion_recovery
import director_handoff
import director_plan
import workflow_decision
import director_check_recovery
import director_receipt_recovery
import director_scope_correction
import review_evidence_dispatch
import lark_source
import source_reading
import task_rules
import task_usage


ARCHIVED_DECISION_CHANGE = "业务决定已更新，原归档验收未覆盖新决定。需要继续时先恢复任务。"
DISCUSSION_RULE_REVIEW = "本轮讨论改写了已有规则。请打开任务，选择「核对原规则」保留原文，或补充变更依据。"


class _Paused(Exception):
    pass


def _permit(authorized):
    if not authorized():
        raise _Paused


def _view(task_id, status, reason):
    return {"taskId": task_id, "exists": bool(task_id), "status": status, "reason": str(reason)[:1200]}


def _version_branch(c, version):
    matches = c.version_worktrees().get(version, [])
    if matches:
        c.version_worktree(version, matches)
        return matches[0]["branch"]
    # A local release branch need not already have its own checkout.
    branches = c.project_branches_payload()["branches"]
    names = {entry["name"] for entry in branches if entry["kind"] == "local"}
    candidates = sorted(names.intersection({version, f"feature/{version}", f"worktree/feature-{version}", f"release/{version}"}))
    if not candidates and c.DEFAULT_BASE_BRANCH in {entry["name"] for entry in branches} and not any(
            re.fullmatch(r"(?:(?:feature/|worktree/feature-|release/))?v?\d+\.\d+(?:[.-].*)?", name)
            for name in names):
        return c.DEFAULT_BASE_BRANCH
    if len(candidates) != 1:
        raise c.WorkflowError(f"无法唯一确定版本 {version} 的本地分支。请准备对应版本分支，再继续派活。")
    return candidates[0]


def _reviewed_implementation(task):
    execution = task.get("execution") or {}
    result = execution.get("result") or {}
    return (execution.get("status") == "complete" and (execution.get("review") or {}).get("verdict") == "pass"
            and not execution.get("completionBlockers") and not result.get("blockers")
            and not any(issue.get("status") in {"open", "actionable"} for issue in result.get("issues") or []))


def delivery_hold(c, task, version, prerequisites=()):
    """Read the current handoff before admitting work. This must run outside the task lock."""
    if (task.get("stage") not in {"execute", "commit", "verify", "bugfix"} or task.get("archivedAt")
            or task.get("activeJob") or task.get("jobState") in {"queued", "running"}
            or (task.get("manualCompletion") or {}).get("at") or director_plan.analysis_only(task)):
        return None
    import delivery_status
    repo = getattr(c, "REPO_ROOT", None) or getattr(c, "PROJECT_PROFILE", {}).get("repoRoot")
    try:
        view = delivery_status.for_task(task, repo, version)
        if view["action"] == "decision":
            if (task.get(director_decision_revision.JOB) or {}).get("deliveryHold"):
                return "waiting", director_decision_revision.DELIVERY_WAIT
            # The amendment path can reset the execution record. A pause or
            # newly discovered commit must survive even an intervening vote.
            prior = {k: value for k, value in task.items() if k != "directorDecisionPending"}
            observed = delivery_status.for_task(prior, repo, version)
            if observed["action"] in {"pause", "reconcile", "inspect_commit"}:
                return "waiting", observed["next"]
        if view["action"] == "repair_device" and device_acceptance.unresolved_device_failures(task):
            # Keep the per-platform failure and retest instructions in director_device_wait.
            return None
        if (view["action"] == "preflight" and (task.get("deviceAcceptance") or {}).get("status") == "waiting_implementation"
                and device_acceptance.platform_runs_pass(task, device_acceptance.latest_runs(task),
                                                         c.required_manual_case_indexes(task))):
            # All target devices already passed. The existing _acceptance path
            # revalidates the exact run binding and every implementation gate.
            # It cannot start a device or release an unreviewed prerequisite.
            root = Path(task["worktree"]["path"])
            if c.command_ok(["git", "rev-parse", "HEAD"], root) == task["git"]["commitId"]:
                return None
        if view["action"] == "reconcile" and prerequisites and delivery_status.eligible_upstream(task):
            # A predecessor may have been updated in an idle successor's
            # checkout. Validate the original receipt and its current review
            # before asking the shared reader to compare the actual Git trees.
            upstream = [(row["commitId"], _overlap_revision(c, row, first_dispatch=False))
                        for row in prerequisites if isinstance(row, dict) and row.get("taskId") and row.get("commitId")]
            if upstream:
                view = delivery_status.for_task(task, repo, version, upstream=upstream)
    except c.WorkflowError as exc:
        return "blocked", str(exc)[:1000] or "交付依据待复核。"
    except (OSError, ValueError, AttributeError, TypeError, KeyError, subprocess.SubprocessError):
        return "blocked", "交付依据暂不可读，核对原任务和提交后再继续。"
    if not view["hold"] or view["action"] == "decision":
        return None
    return ("blocked" if view["category"] == "exception" else "waiting"), view["next"]


def overlap_commit(task):
    """A reviewed implementation can be used while its own device verification is pending."""
    if ("directorDecisionPending" in task or task.get("stage") != "verify" or not device_acceptance.pending(task)
            or task.get("archivedAt") or (task.get("manualCompletion") or {}).get("at")):
        return ""
    job = task.get("activeJob")
    if (job or task.get("jobState") in {"queued", "running"}) and job != "deviceAcceptance":
        return ""
    commit = task["git"].get("commitId")
    bugfix = task.get("bugfix") or {}
    repair_finished = (bugfix.get("status", "idle") in {"idle", "complete"}
                       or bugfix.get("status") == "verify" and bugfix.get("resultCommit") == commit)
    if (not repair_finished or not isinstance(commit, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", commit)
            or not _reviewed_implementation(task) or task_rules.review_binding(task)):
        return ""
    if ((task.get("deviceAcceptance") or {}).get("status") in {
            "error", "failed", "interrupted", "waiting_implementation", "waiting_decision"}
            or device_acceptance.unresolved_device_failures(task)):
        return ""
    return commit


def _committed_review_current(c, task):
    recheck = (task.get("execution") or {}).get("commitBusinessRecheck") or {}
    if recheck.get("status") == "complete":
        c.commit_business_recheck.require_current(c, copy.deepcopy(task))
    return not recheck or recheck.get("status") in {"idle", "complete"}


def _acceptance(c, task, *, authorized=None):
    device = task.get("deviceAcceptance") or {}
    bugfix = (task.get("bugfix") or {}).get("status", "idle")
    if ("directorDecisionPending" in task or task.get("activeJob") or task.get("jobState") in {"queued", "running"}
            or bugfix in {"running", "review", "error"} or device.get("status") in {"queued", "running", "failed"}):
        return ""
    verification = task.get("verification") or {}
    if device_acceptance.enabled(task):
        git = task.get("git") or {}
        if not git.get("committed") or not git.get("commitId"):
            return ""
        binding = device_acceptance.result_binding(task)
        if verification.get("approved"):
            if verification.get("source") != "device_acceptance" or verification.get("runIds") != binding["runIds"]:
                return ""
        elif authorized is None or device.get("status") not in {"waiting_implementation", "waiting_decision"}:
            return ""
        if not all(binding["runIds"]) or not device_acceptance.platform_runs_pass(
                task, device_acceptance.latest_runs(task), c.required_manual_case_indexes(task)):
            return ""
        # Archive and prerequisite evaluation can inspect evidence, but may not rewrite another task.
        if (authorized is not None and not task.get("archivedAt") and not c.manual_completion_active(task)
                and task.get("stage") in {"verify", "bugfix", "knowledge"}):
            task = device_acceptance.recheck_result(c, task["id"], binding, authorized=authorized)
        elif verification.get("approved"):
            task = copy.deepcopy(task)
            device_acceptance.recompute(c, task)
        if not (task.get("verification") or {}).get("approved"):
            raise c.WorkflowError(task["deviceAcceptance"].get("error") or "设备证据待复核。")
    if not _reviewed_implementation(task) or (task.get("bugfix") or {}).get("status") == "verify":
        return ""
    if not (task.get("verification") or {}).get("approved"):
        return director_acceptance.assess(c, copy.deepcopy(task)) if task.get("stage") == "verify" else ""
    if (task.get("git") or {}).get("committed"):
        if not device_acceptance.enabled(task) and not _committed_review_current(c, task):
            return ""
    else:
        c.require_commit_readiness(copy.deepcopy(task))
    return "独立审查和任务验收均已通过。"


def archived_status(c, task, guidance=None):
    if ("directorDecisionPending" in task or guidance is not None
            and director_decision_revision.changed(task.get("directorGuidance") or {}, guidance)):
        return "archived_unverified", ARCHIVED_DECISION_CHANGE
    try:
        accepted = _acceptance(c, task)
    except (c.WorkflowError, OSError, ValueError, subprocess.SubprocessError) as exc:
        return "archived_unverified", f"已归档，结项依据待核对。{exc}"
    if accepted:
        return "completed", accepted
    return "archived_unverified", "已归档，独立审查或验收依据未齐。"


def _ancestor(c, before, after):
    result = c.run_command(["git", "merge-base", "--is-ancestor", before, after], c.REPO_ROOT)
    if result.returncode not in (0, 1):
        raise c.WorkflowError("无法核实前置提交与工作树的包含关系。")
    return result.returncode == 0


def _overlap_revision(c, receipt, *, first_dispatch):
    previous = c.get_task_state_copy(receipt["taskId"])
    delivery = previous.get("git") or {}
    if not delivery.get("committed"):
        raise c.WorkflowError(f"代码交叉的需求「{previous['title']}」尚无可交接的实现提交。")
    if device_acceptance.pending(previous):
        ready = overlap_commit(previous)
        if ready:
            hold = delivery_hold(c, previous, "")
            if hold:
                raise c.WorkflowError("前置需求尚有交付条件待核对，暂不能使用该提交。")
            device_acceptance.require_implementation(c, previous, for_device=True)
        else:
            reason = device_acceptance.failure_handoff(device_acceptance.unresolved_device_failures(previous))
            if reason:
                raise c.WorkflowError(f"等待代码交叉的需求「{previous['title']}」完成复测。{reason}")
    else:
        ready = _acceptance(c, previous)
    if not ready:
        raise c.WorkflowError(f"等待代码交叉的需求「{previous['title']}」提供已通过独立审查的实现提交。")
    current = delivery.get("commitId")
    c.validate_director_commit(current)
    original = receipt["commitId"]
    if current != original:
        if first_dispatch:
            raise c.WorkflowError(f"代码交接期间「{previous['title']}」的提交已变化，等待重新核对后派发。")
        c.validate_director_commit(original)
        if not _ancestor(c, original, current):
            raise c.WorkflowError(f"代码交叉的需求「{previous['title']}」的当前提交未包含原交接提交，请核对版本。")
    return current


def _dispatch_base(c, version, prerequisites, successor_id, authorized, existing=None, dispatch_commit=""):
    """A successor must see the required deliveries in its own checkout."""
    prerequisites = [row for row in prerequisites if not (isinstance(row, dict) and row.get("material"))]
    worktree = (existing or {}).get("worktree") or {}
    if dispatch_commit:
        c.validate_director_commit(dispatch_commit)
        if worktree.get("dispatchCommit") and worktree["dispatchCommit"] != dispatch_commit:
            raise c.WorkflowError("关联任务已绑定另一固定版本提交，请核对后再开工。")
    actual_checkout = bool(worktree.get("imported") or worktree.get("status") == "ready"
                           or dispatch_commit and worktree.get("path") and Path(worktree["path"]).exists())
    if existing:
        if not prerequisites and not dispatch_commit:
            return worktree.get("base", ""), None
        if actual_checkout:
            validated = c.validate_existing_worktree(worktree.get("path", ""), worktree.get("branch", ""))
            base = validated["head"]
            c.require_director_checkout_base(worktree, base)
        elif dispatch_commit:
            original = str(worktree.get("base") or "")
            base = dispatch_commit
            if worktree.get("dispatchCommit"):
                base = original
            elif re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", original):
                # Older tasks may already have an immutable, accepted predecessor base.
                c.validate_director_commit(original)
                if not _ancestor(c, original, dispatch_commit):
                    base = original
            c.validate_director_commit(base)
        else:
            base = worktree.get("base")
        if dispatch_commit and not _ancestor(c, dispatch_commit, base):
            raise c.WorkflowError("关联任务工作树未包含本次固定版本提交，请核对工作树后再开工。")
    else:
        base = dispatch_commit or _version_branch(c, version)
    if not prerequisites:
        return base, None
    receipts = []
    first_dispatch = not existing or bool(dispatch_commit and not worktree.get("dispatchCommit"))
    for prerequisite in prerequisites:
        if isinstance(prerequisite, dict) and "externalCommit" in prerequisite:
            commit = prerequisite["externalCommit"]
            c.validate_director_commit(commit)
            receipts.append(commit)
            continue
        if isinstance(prerequisite, dict):
            receipts.append(_overlap_revision(c, prerequisite, first_dispatch=first_dispatch))
            continue
        task_id = prerequisite
        previous = c.get_task_state_copy(task_id)
        if delivery_hold(c, previous, version):
            raise c.WorkflowError(f"前置需求「{previous['title']}」仍有交付依据待核对。")
        if not _acceptance(c, previous):
            raise c.WorkflowError(f"等待前置需求「{previous['title']}」完成独立审查和验收。")
        delivery = previous.get("git") or {}
        if existing and director_handoff.inherited(c, existing, previous):
            continue
        if not delivery.get("committed"):
            if (actual_checkout and worktree.get("path")
                    and Path(worktree["path"]).resolve() == Path((previous.get("worktree") or {}).get("path") or ".").resolve()):
                continue
            if not existing and len(prerequisites) == 1:
                _permit(authorized)
                checkout = director_handoff.prepare(c, successor_id, previous, base, lambda: _permit(authorized))
                if c.get_task_state_copy(task_id) != previous:
                    raise c.WorkflowError("交接期间前置任务状态已更新，等待重新核实验收与成果。")
                return base, checkout
            raise c.WorkflowError(f"前置需求「{previous['title']}」已验收，隔离工作树需等待其代码具备可读取的提交。")
        commit = delivery.get("commitId", "")
        if not isinstance(commit, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", commit):
            raise c.WorkflowError(f"前置需求「{previous['title']}」缺少可核实的提交记录。")
        receipts.append(commit)
    # A single accepted revision may already contain the version and all other
    # predecessors. Branching from that exact commit avoids an implicit merge.
    choosing_base = not existing or dispatch_commit and not actual_checkout and not worktree.get("dispatchCommit")
    for candidate in [base, *(receipts if choosing_base else [])]:
        if all(_ancestor(c, ref, candidate) for ref in [base, *receipts] if ref != candidate):
            return candidate, None
    raise c.WorkflowError("当前工作树基准尚未包含全部前置成果，等待整合后继续派活。")


def active_job_status(task):
    execution = task.get("execution") or {}
    recovery = execution.get("automaticRecovery") or {}
    phase = execution.get("phase")
    if recovery.get("status") == "repairing":
        return "repair", "执行 Agent 正在按审查或检查结果返工。"
    if phase == "review" and task.get("activeJob") == "execution":
        return "review", "独立审查 Agent 正在核对交付结果。"
    if task.get("activeJob") == director_decision_revision.JOB:
        return "review", "正在核对业务决定变更对原实现及验收用例的影响。"
    if task.get("activeJob") in {"sourceRead", "discussion", "plan", "worktree"}:
        labels = {"sourceRead": "读取需求正文", "discussion": "澄清需求", "plan": "编写执行方案", "worktree": "准备隔离工作树"}
        return "preparing", labels[task["activeJob"]]
    return "running", f"执行任务正在推进（{task.get('activeJob') or '后台作业'}）。"


def _launch(c, task, authorized, job, callback, prepare=None, **job_options):
    # Compare saved data as well as the clock; two actions can land in the same
    # timestamp. Worktree/diff reads are done outside this scheduling lock.
    with c.LOCK:
        if c.TASKS.get(task["id"]) != task:
            raise c.WorkflowError("执行任务已变化，等待重新核对。")
        _permit(authorized)
        try:
            if prepare is not None:
                prepare()
                _permit(authorized)
            c.launch_job(task["id"], job, callback, **job_options)
        except Exception:
            # A declined or failed dispatch cannot consume a retry. All stage
            # updates are still under this lock; keep an already queued job.
            if prepare is not None and not c.TASKS[task["id"]].get("activeJob"):
                with c.mutate_task(task["id"]) as live:
                    live.clear()
                    live.update(copy.deepcopy(task))
            raise


def _discussion_basis(c, task, context=None):
    context = context or c.planning_code_context(task)
    inputs = [context.get("head"), context.get("changesDigest"), (task.get("sourceRead") or {}).get("revision"),
              task.get("userInputHistory")]
    if "directorGuidance" in task:
        inputs.append(task["directorGuidance"])
    return hashlib.sha256(json.dumps(inputs, sort_keys=True, default=str).encode()).hexdigest()


def _plan_retry_inputs(section):
    inputs = section.get("requestInputs")
    if isinstance(inputs, dict) and isinstance(inputs.get("answers"), dict) and isinstance(inputs.get("note"), str):
        return inputs
    return None


def _retry_stale_planning(c, task, stage, section, authorized):
    rejection = ("讨论依据已更新，旧轮次结果已保留但不会覆盖新的材料或回答。" if stage == "discuss"
                 else "生成 Plan 期间讨论规则已更新，未采用旧规则方案，请重新生成。")
    if section.get("error") != rejection:
        return None
    task_id = task["id"]
    if task_id in c.CANCEL_REQUESTED or c.SERVER_SHUTTING_DOWN.is_set():
        return "waiting", "本轮已停止，已保留原有材料和讨论。"
    discussion = task.get("discussion") or {}
    # Each new worker gets a generation. Use the publication gate's material
    # and actual checkout, without counting that scheduling detail as a change.
    material_task = {**task, "discussion": {**discussion, "generation": None}}
    material = c.discussion_input_basis(material_task, c.planning_code_context(task))
    inputs = _plan_retry_inputs(section) if stage == "plan" else None
    receipt = {"material": material, "requestInputs": inputs}
    if section.get("directorStaleRetry") == receipt:
        return "blocked", "已按当前材料重新核实一次，仍未能采用结果。" + rejection
    c.require_source_ready(task)
    job = "discussion" if stage == "discuss" else "plan"
    job_options = {}
    if stage == "plan":
        if inputs is None:
            return "blocked", "上次方案请求未保存完整的回答和补充说明，请在方案页核对后重新生成。"
        c.ensure_flow_action_allowed(task, "plan")
        job_options["plan_inputs"] = inputs
        callback = lambda: c.plan_job(task_id, inputs["answers"], inputs["note"])
    elif discussion.get("result"):
        if not discussion.get("threadId"):
            return "blocked", "已有澄清结论缺少可续接的会话，请核对讨论记录。"
        callback = lambda: c.continue_discussion_job(
            task_id, {}, "请按当前代码、原始材料和已保存的真实答复重新核实。保留仍待决定的问题。",
            user_note="", fresh_session=True)
    else:
        callback = lambda: c.initial_discussion_job(task_id)

    def record():
        with c.mutate_task(task_id) as live:
            live[job]["directorStaleRetry"] = receipt
            c.add_event(live, "上轮报告生成期间依据发生变化，总监已安排按当前材料重新核实。")

    def can_retry():
        return task_id not in c.CANCEL_REQUESTED and not c.SERVER_SHUTTING_DOWN.is_set() and authorized()

    _launch(c, task, can_retry, job, callback, record, **job_options)
    return "preparing", "上轮报告的依据已更新，正在按当前材料重新核实。"


def _retry_planning_format(c, task, stage, section, authorized):
    if stage == "discuss" and section.get("reportRecovery"):
        import discussion_report_controller
        blocked = discussion_report_controller.retry_block(c, task)
        if blocked:
            import discussion_rule_restore
            if discussion_rule_restore.eligible(task):
                return "blocked", DISCUSSION_RULE_REVIEW
            return "blocked", blocked
    error = section.get("error") or ""
    if not (error.startswith("Codex 结构化结果校验失败；") or error == "Codex 结构化结果为空。"):
        return None
    if "被拒来源含待核实负面发现" in error:
        return None
    job = "discussion" if stage == "discuss" else "plan"
    runs = (task.get("knowledgeUsage") or {}).get("runs") or []
    # The outer discussion can also fail in a rule-repair subjob. Check that
    # the actual discussion/plan runner reported this formatting error.
    run = next((r for r in reversed(runs) if isinstance(r, dict) and r.get("stage") in
                {"discussion", "plan", "discussionRuleRepair", "discussionPresentation"}), {})
    if not run.get("id") or run.get("stage") != job or run.get("status") != "failed" or run.get("error") != error:
        return None
    discussion = task.get("discussion") or {}
    inputs = _plan_retry_inputs(section) if stage == "plan" else None
    if stage == "plan" and inputs is None:
        return "blocked", "上次方案请求未保存完整的回答和补充说明，请在方案页核对后重新生成。" + error
    # Run IDs, generation counters, logs and the error wording change on a
    # second failure. None of them constitutes new planning input.
    material = [
        task.get("title"), task.get("source"), (task.get("sourceRead") or {}).get("revision"),
        discussion.get("result"), c.task_rules.current_digest(task),
        c.blocker_recovery.latest_user_inputs(task), inputs, c.planning_code_context(task),
    ]
    if "directorGuidance" in task:
        material.append(task["directorGuidance"])
    basis = hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()
    if (section.get("directorFormatRetry") or {}).get("basis") == basis:
        return "blocked", "已按同一份材料重试一次，返回的格式仍无法校验。" + error
    task_id = task["id"]
    c.require_source_ready(task)
    job_options = {}
    if stage == "plan":
        c.ensure_flow_action_allowed(task, "plan")
        job_options["plan_inputs"] = inputs
        callback = lambda: c.plan_job(task_id, inputs["answers"], inputs["note"])
    elif discussion.get("result"):
        if not discussion.get("threadId"):
            return "blocked", "已有澄清结论缺少可续接的会话，请核对讨论记录。" + error
        callback = lambda: c.continue_discussion_job(
            task_id, {}, "请重新核对上次澄清输出的格式，保留已有问题及未确认的决定。上次校验结果：" + error,
            user_note="")
    else:
        callback = lambda: c.initial_discussion_job(task_id)

    def record():
        with c.mutate_task(task_id) as live:
            live[job]["directorFormatRetry"] = {"basis": basis, "failedRunId": run["id"], "error": error}
            c.add_event(live, "总监已安排一次只读重试，原报告及校验失败记录仍可查阅。")

    _launch(c, task, authorized, job, callback, record, **job_options)
    return "preparing", "上次返回的报告格式有误，已安排只读重试。"


def _clarify(c, task, authorized):
    discussion = task.get("discussion") or {}
    result = discussion.get("result") or {}
    issues = c.task_discussion_blocking_issues(task)
    questions = []
    for item in result.get("questions") or []:
        question = (item.get("question") or item.get("title") or item.get("id")) if isinstance(item, dict) else item
        if question:
            questions.append(str(question))
    if issues or questions:
        context = c.planning_code_context(task)
        basis = _discussion_basis(c, task, context)
        scope = (c.discussion_lookup_scope(task, context, issues)
                 if discussion.get("evidenceReviewBasis") else None)
        lookups = list(dict.fromkeys([*questions, *issues])) if scope is None else scope
        # A read can publish a revised contract and generation. Only changes to its
        # actual inputs (including an edited attachment) should reopen that read.
        inputs = c.discussion_input_basis({**task, "ruleContract": None,
                                           "discussion": {**discussion, "generation": None}}, context) if lookups else None
        previous = task.get("directorClarificationInputs")
        checked = task.get("directorClarificationBasis") == basis and (not previous or previous == inputs)
        if lookups and discussion.get("threadId") and not checked:
            task_id = task["id"]
            note = ("本轮只查下列疑点，保留其余已经核实的证据和待答产品选择。先查任务中已有用户答复、PRD 正文和评论、表格适用对象及版本代码。"
                    "按各条原文的适用范围区分开发要求、背景统计和运营配置；已有明确依据的记录出处并收口。"
                    "保留现有规则的准确措辞，单独记录新查实的事实。只有真实用户回答才能作为用户决定，"
                    "不要代选推荐项；证据仍不能决定的产品取舍继续保留为可回答的问题。\n"
                    + "\n".join(lookups))
            def record():
                with c.mutate_task(task_id) as live:
                    live["directorClarificationBasis"] = basis
                    live["directorClarificationInputs"] = inputs
            _launch(c, task, authorized, "discussion", lambda: c.continue_discussion_job(task_id, {}, note, user_note=""), record)
            return "preparing", "正在用已有需求材料和用户答复核对待澄清事项。"
        if questions:
            pending = [q["question"] for q in director_discussion_recovery.unanswered_questions(task)]
            if pending:
                return "blocked", "等待产品决定：" + "；".join(pending)
            if all(isinstance(q, dict) and q.get("id") and q.get("question") for q in result["questions"]):
                return "blocked", "已有用户回答，澄清报告仍将已答事项列为待定，需要核对报告。"
            return "blocked", "澄清报告仍有未核实的问题：" + "；".join(questions)
        return "blocked", issues[0]
    c.ensure_flow_action_allowed(task, "plan")
    task_id = task["id"]
    basis = discussion.get("localPlanBasis")
    if (basis and director_plan.sheet(task)
            and basis == c.director_local_plan_basis(task, c.planning_code_context(task))):
        def authorize_sheet(live):
            if live != task:
                raise c.WorkflowError("执行任务已变化，等待重新核对轻量执行依据。")
            c.require_current_discussion(live, basis["discussion"])
            _permit(authorized)

        c.prepare_direct_execution(task_id, director_guard=authorize_sheet)
        return "preparing", "已按本轮澄清生成轻量执行单，后续实施仍须独立审查。"
    _launch(c, task, authorized, "plan", lambda: c.plan_job(task_id, {}, ""), plan_inputs={"answers": {}, "note": ""})
    return "preparing", "已派给方案 Agent。"


def _recover_acceptance(c, task, authorized):
    """Use the normal read-only review once, then expose checkable human cases."""
    task_id = task["id"]
    execution = task["execution"]
    policy = c.PROJECT_PROFILE.get("verification") or c.VERIFICATION_POLICY
    _permit(authorized)
    retry = execution.get("directorAcceptanceRetry")
    if (not retry and director_acceptance.allows_empty_cases(task, policy)
            and not (task.get("git") or {}).get("committed") and not c.checkout_execution_owner(task)):
        with c.LOCK:
            if c.TASKS.get(task_id) != task:
                return "waiting", "执行状态已更新，等待重新核实验收。"
            with c.mutate_task(task_id) as live:
                live["stage"] = "execute"
                live["execution"].update(requiresFreshReviewSession=True,
                    directorAcceptanceRetry={"startedAt": c.now_iso(), "previousReview": execution.get("review")})
                c.add_event(live, "自动验收缺少本轮完整证据，保留原审查并重新派发一次独立只读验证。")
            try:
                _permit(authorized)
                c.prepare_execution_request(task_id, False, flow_mode="standard")
                _permit(authorized)
                c.launch_job(task_id, "execution", lambda: c.execution_job(task_id, "", retry_review_only=True))
            except _Paused:
                with c.mutate_task(task_id) as live:
                    live.clear()
                    live.update(copy.deepcopy(task))
                raise
            except Exception:
                with c.mutate_task(task_id) as live:
                    if not live.get("activeJob"):
                        live["stage"] = "verify"
                raise
        return "review", "自动验收证据不完整，正在独立复跑已批准的检查。"
    cases = director_acceptance.fallback_cases(task)
    if not cases:
        return "blocked", "自动验收依据不足，缺少可转为复核用例的批准标准。"
    _permit(authorized)
    with c.mutate_task(task_id) as live:
        if live != task:
            return "waiting", "执行状态刚刚更新，等待核对验收。"
        live["execution"]["result"]["manual_cases"] = cases
        verification = live["verification"]
        verification.update(approved=False, checks=[False] * len(cases), revision=int(verification.get("revision") or 0) + 1)
        c.add_event(live, "独立运行的证据不足以自动结项，已按原批准标准恢复待核验用例，保留原测试及审查记录。")
    return "waiting", f"自动验收依据不足，已在任务验收页列出 {len(cases)} 项待核验用例。"


def _step(c, task, authorized, *, version=""):
    task_id = task["id"]
    stage = task.get("stage")
    execution = task.get("execution") or {}
    recovery = execution.get("automaticRecovery") or {}
    decision = workflow_decision.decide(task)
    if director_plan.analysis_only(task):
        return "blocked", "只分析任务不含开发授权。需要开发时请独立创建任务。"
    if task.get("activeJob") or task.get("jobState") in {"queued", "running"}:
        return active_job_status(task)
    if task.get("archivedAt"):
        return archived_status(c, task)
    if stage == "commit" and not (task.get("git") or {}).get("committed"):
        if (task.get("commitAuthorization") or {}).get("enabled"):
            _permit(authorized)
            continuation = commit_handoff.advance(c, task, authorized=authorized)
            if continuation:
                return continuation
        if execution.get("taskChangedFiles") and _reviewed_implementation(task) and not (
                task.get("archivedAt") or c.manual_completion_active(task)):
            return "waiting", "提交负责人在任务页授权本次本地提交，或核对并登记已有提交。"
    accepted = _acceptance(c, task, authorized=authorized)
    if accepted:
        return "completed", accepted
    if c.manual_completion_active(task):
        return "blocked", "任务已关闭，缺少可用于结项的独立审查或验收结果。"
    _permit(authorized)
    if stage in {"discuss", "plan", "execute"}:
        if recovery.get("stopReason") in task_usage.BUDGET_STOPS:
            return "blocked", recovery.get("reason") or "请核对任务预算后手动继续。"
        # Decline before an automatic retry can consume a planning or repair attempt.
        try:
            task_usage.require_budget(task)
        except task_usage.BudgetExceeded as exc:
            return "blocked", str(exc)
    if stage == "execute" and recovery.get("enabled") and recovery.get("status") in {
            "armed", "checking", "repairing", "continuation_scheduled", "retry_scheduled", "retrying"}:
        return ("repair" if recovery["status"] == "repairing" else "running",
                recovery.get("reason") or "已有执行续接正在核实或返工。")
    section = task.get({"discuss": "discussion", "execute": "execution"}.get(stage, stage)) or {}
    if stage == "discuss" and section.get("status") in {"ready", "error", "interrupted"}:
        recovery_step = director_discussion_recovery.handle(c, task, authorized, _launch)
        if recovery_step is not None:
            return recovery_step
    if stage in {"discuss", "plan"} and section.get("status") == "error":
        retry = (_retry_stale_planning(c, task, stage, section, authorized)
                 or _retry_planning_format(c, task, stage, section, authorized))
        if retry is not None:
            return retry
    restart_notice = "本地服务在操作期间重启，请点击对应按钮重试。"
    if section.get("status") == "interrupted" and section.get("error") == restart_notice:
        if stage == "discuss":
            if section.get("result"):
                if not section.get("threadId"):
                    return "blocked", "已有澄清结论缺少可续接的会话，请核对讨论记录。"
                _launch(c, task, authorized, "discussion", lambda: c.continue_discussion_job(
                    task_id, {}, "继续服务重启前的只读核实，保留已有结论和待答问题。", user_note=""))
            else:
                _launch(c, task, authorized, "discussion", lambda: c.initial_discussion_job(task_id))
            return "preparing", "服务重启后已重新派发需求澄清。"
        if stage == "plan":
            c.ensure_flow_action_allowed(task, "plan")
            inputs = _plan_retry_inputs(section)
            if inputs is None:
                return "blocked", "上次方案请求未保存完整的回答和补充说明，请在方案页核对后重新生成。"
            _launch(c, task, authorized, "plan", lambda: c.plan_job(
                task_id, inputs["answers"], inputs["note"]), plan_inputs=inputs)
            return "preparing", "服务重启后已继续编写方案。"
        if stage == "worktree" and (task.get("plan") or {}).get("approved"):
            c.ensure_flow_action_allowed(task, "worktree")
            _launch(c, task, authorized, "worktree", lambda: c.worktree_job(task_id))
            return "preparing", "服务重启后已重新核对工作树。"
    if section.get("status") in {"error", "blocked", "interrupted", "partial"}:
        return "blocked", section.get("error") or "任务暂停或中断，请查看执行记录。"
    if stage == "discuss":
        source = task.get("sourceRead") or {}
        discussion = task.get("discussion") or {}
        if source_reading.requires_read(task.get("source") or {}):
            if (source.get("status") == "idle"
                    or source.get("status") == "interrupted" and source.get("error") == restart_notice):
                c.start_source_read(task_id)
                return "preparing", "开始读取需求来源。"
            if source.get("status") != "ready":
                return "blocked", source.get("error") or "等待需求正文读取完成。"
            if discussion.get("sourceRevision") != source.get("revision", 0):
                c.continue_from_source(task_id)
                return "preparing", "正文已就绪，开始需求澄清。"
        if discussion.get("status") == "queued" and not discussion.get("threadId"):
            _launch(c, task, authorized, "discussion", lambda: c.initial_discussion_job(task_id))
            return "preparing", "开始需求澄清。"
        return _clarify(c, task, authorized)
    if stage == "plan":
        if section.get("status") != "ready":
            return "blocked", section.get("error") or "等待有效的执行方案。"
        issues = c.task_plan_blocking_issues(task)
        if issues:
            basis = _discussion_basis(c, task)
            if task.get("directorBlockedPlanBasis") == basis:
                return "blocked", "方案仍有实施前阻塞：" + issues[0]
            _permit(authorized)
            c.return_plan_to_discussion(task_id)
            with c.mutate_task(task_id) as live:
                live["directorBlockedPlanBasis"] = basis
            return "preparing", "方案发现实施前阻塞，已退回澄清。"
        if director_plan.manual_approval_requested(task):
            return "waiting", "等待人工批准本轮方案，请在任务的方案页签核。"
        _permit(authorized)
        c.approve_plan(task_id, director_authorized=authorized)
        return "preparing", "方案已通过门禁，等待准备工作树。"
    if stage == "worktree":
        c.ensure_flow_action_allowed(task, "worktree")
        if not (task.get("plan") or {}).get("approved"):
            return "blocked", "等待已批准的执行方案。"
        _launch(c, task, authorized, "worktree", lambda: c.worktree_job(task_id))
        return "preparing", "已派发工作树准备任务。"
    if decision["action"] == "implement":
        if (task.get("worktree") or {}).get("status") != "ready":
            return "blocked", "等待任务工作树准备完成。"
        c.ensure_flow_action_allowed(task, "execute")
        if c.checkout_execution_owner(task):
            return "waiting", "同一工作树已有其他执行任务，等待可用。"
        def start_implementation():
            # A user can commit directly while this job waits for its slot.
            # The normal queue guard verifies saved records, not local Git.
            queued = c.get_task_state_copy(task_id)
            worktree = queued["worktree"]
            expected = (queued.get("execution") or {}).get("initialCheckHead") or worktree.get("preparedCommit")
            if expected and c.validate_existing_worktree(worktree["path"], worktree["branch"])["head"] != expected:
                raise c.WorkflowError("排队期间任务提交已变化，请先核对已有成果，未启动实施。")
            c.execution_job(task_id, "")

        _launch(c, task, authorized, "execution", start_implementation,
                lambda: c.prepare_execution_request(task_id, False, flow_mode="standard"))
        return "running", "已派给执行 Agent，实施后自动独立审查和返工。"
    device_stage = stage == "commit" or (stage == "bugfix" and (task.get("bugfix") or {}).get("status") == "verify")
    if stage == "verify" or (device_acceptance.enabled(task) and device_stage):
        if device_acceptance.enabled(task):
            if not (task.get("git") or {}).get("committed") and director_device_acceptance.configured(c):
                device_acceptance.require_cases(c, task)
                return "waiting", "提交负责人核对提交清单，授权或手动提交当前实现，再交给出包负责人。"
            from delivery_handoff import director_device_wait
            return "waiting", director_device_wait(c, task, version)
        if (task.get("directorRequirementId") and execution.get("status") == "complete"
                and not (task.get("verification") or {}).get("approved")
                and (execution.get("result") or {}).get("manual_cases") == []):
            return _recover_acceptance(c, task, authorized)
        return "waiting", "独立审查后等待实际人工验收记录。"
    if stage == "execute":
        if decision["action"] in {"stop", "pause"}:
            return "blocked", decision["reason"]
        if decision["action"] == "external":
            import recovery_inputs
            context = c.execution_recheck_context(task, c.git_status(c.Path(task["worktree"]["path"])))
            if recovery_inputs.should_hold_external(task, context):
                return "waiting", recovery.get("reason") or "等待外部资料或明确决定，未重复派发执行。"
        if recovery.get("status") == "waiting_for_change":
            correction = director_scope_correction.handle(c, task, authorized, _launch)
            if correction is not None:
                return correction
            if review_evidence_dispatch.pending(c, task):
                generation = recovery.get("generation")
                _launch(c, task, authorized, "execution",
                        lambda: review_evidence_dispatch.run(c, task_id, generation))
                return "review", "已将当前候选代码和缺证的检查项派给独立审查。"
            retry = director_receipt_recovery.handle(c, task, authorized, _launch)
            if retry is not None:
                return retry
            work = director_check_recovery.handle(c, task, authorized, _launch)
            if work is not None:
                return work
        return "blocked", execution.get("error") or recovery.get("reviewRepairBlockedReason") or recovery.get("reason") or "当前实施或审查有待处理项，请查看执行记录。"
    return "waiting", "等待关联任务完成本轮执行、独立审查及验收。"


def advance(c, requirement, task_id, *, create=False, version, prerequisites=(), authorized=lambda: True, dispatch_commit=""):
    """Create or advance exactly one stable, already claimed work item."""
    requirement_id = requirement["id"]
    exists = False
    admitted = not dispatch_commit
    try:
        _permit(authorized)
        with c.LOCK:
            task = c.get_task_state_copy(task_id) if task_id in c.TASKS else None
        if task is not None and director_plan.analysis_only(task):
            return _view(task_id, "blocked", "只分析任务不会转入托管开发，请另建任务。")
        if task is not None and (create or task.get("directorRequirementId")) and task.get("directorRequirementId") != requirement_id:
            return _view("", "blocked", "该执行标识属于其他需求，已停止派发。")
        exists = task is not None
        if task is None:
            if not create:
                return _view("", "blocked", "关联执行任务不存在，请修复任务关联。")
            description = (requirement.get("description") or "").strip()
            url = (requirement.get("prdUrl") or "").strip()
            if not url and not description:
                return _view("", "blocked", "只有需求标题，等待需求说明或 PRD 正文。")
            base, checkout = _dispatch_base(c, version, prerequisites, task_id, authorized, dispatch_commit=dispatch_commit)
            payload = {"title": requirement["title"], "baseBranch": base, "workflowMode": "standard",
                       "sourceType": "link" if url else "paste", "sourceUrl": url, "sourceText": description,
                       "directorDescription": description, **director_device_acceptance.creation_fields(c, requirement)}
            if requirement.get("directorGuidance"):
                payload["directorGuidance"] = requirement["directorGuidance"]
            if requirement.get("directorAnalysisEvidence"):
                payload["directorAnalysisEvidence"] = requirement["directorAnalysisEvidence"]
            if url and all(lark_source.supports_document_url(link) for link in source_reading.parse_source_urls(url)):
                payload["sourceReader"] = "lark_cli"
            if checkout:
                payload["directorWorktree"] = checkout
            _permit(authorized)
            c.create_task(payload, director_task_id=task_id, director_requirement_id=requirement_id,
                          **({"director_dispatch_commit": dispatch_commit} if dispatch_commit else {}))
            return _view(task_id, "preparing", "已创建执行任务，正在读取需求和核实范围。")
        # Do not replay a live worker or require its base again just to observe it.
        if task.get("activeJob") or task.get("jobState") in {"queued", "running"}:
            activity = _view(task_id, *active_job_status(task))
            if dispatch_commit:
                # An existing active job can be displayed immediately. New admission
                # must wait until its worktree and predecessor receipts can be checked.
                activity["admitted"] = False
            return activity
        if task.get("archivedAt"):
            activity = _view(task_id, *archived_status(c, task, requirement.get("directorGuidance")))
            if dispatch_commit:
                activity["admitted"] = False
            return activity
        hold = delivery_hold(c, task, version, prerequisites)
        if hold:
            # Observing an existing result is not admission. Do not rewrite
            # its base or create a prerequisite receipt before human review.
            return {**_view(task_id, *hold), "admitted": False}
        worktree = task.get("worktree") or {}
        bound_commit = dispatch_commit or worktree.get("dispatchCommit", "")
        needs_base = (task.get("stage") in {"discuss", "plan", "worktree", "execute"}
                      or task.get("stage") == "commit" and prerequisites and not (task.get("git") or {}).get("committed"))
        if bound_commit and (dispatch_commit or needs_base):
            base, _ = _dispatch_base(c, version, prerequisites, task_id, authorized, existing=task, dispatch_commit=bound_commit)
            if not worktree.get("dispatchCommit"):
                with c.mutate_task(task_id) as live:
                    if live != task:
                        raise c.WorkflowError("关联任务已变化，等待重新核对固定版本提交。")
                    _permit(authorized)
                    live["worktree"].update(base=base, dispatchCommit=bound_commit)
                task = c.get_task_state_copy(task_id)
            admitted = True
        if director_device_acceptance.pending(c, requirement, task):
            director_device_acceptance.adopt(c, requirement, task_id, authorized)
            _permit(authorized)
            task = c.get_task_state_copy(task_id)
            if task.get("activeJob") or task.get("jobState") in {"queued", "running"}:
                return _view(task_id, *active_job_status(task))
        if prerequisites and not bound_commit and needs_base:
            _dispatch_base(c, version, prerequisites, task_id, authorized, existing=task)
        evidence = requirement.get("directorAnalysisEvidence")
        if (evidence and task.get("directorRequirementId") == requirement_id and task.get("stage") == "discuss"
                and not (task.get("discussion") or {}).get("report") and task.get("directorAnalysisEvidence") != evidence):
            with c.mutate_task(task_id) as live:
                if live != task:
                    raise c.WorkflowError("关联讨论已变化，请重新核对版本证据。")
                _permit(authorized)
                live["directorAnalysisEvidence"] = copy.deepcopy(evidence)
            task = c.get_task_state_copy(task_id)
        if "directorGuidance" in requirement and requirement["directorGuidance"] != task.get("directorGuidance", {}):
            updated = copy.deepcopy(task)
            previous = updated.get("directorGuidance") or {}
            updated["directorGuidance"] = copy.deepcopy(requirement["directorGuidance"])
            invalidated = (director_decision_revision.changed(previous, updated["directorGuidance"])
                           and director_decision_revision.has_work(updated))
            if invalidated:
                updated.setdefault("directorDecisionPending", previous)
                if not (updated.get(director_decision_revision.JOB) or {}).get("userPaused"):
                    updated.pop(director_decision_revision.JOB, None)
            with c.mutate_task(task_id) as live:
                if live != task:
                    raise c.WorkflowError("关联任务已变化，等待重新同步总监派发说明。")
                _permit(authorized)
                if invalidated:
                    director_decision_revision.archive(c, updated)
                    updated.pop("commitAuthorization", None)
                    c.manual_continuation.revoke_pending(c, updated)
                    old = updated.get("verification") or {}
                    if old.get("approved"):
                        updated["verification"] = {"approved": False, "checks": old.get("checks") or [], "note": "",
                            "revision": int(old.get("revision") or 0) + 1}
                live.clear()
                live.update(updated)
            task = c.get_task_state_copy(task_id)
        if "directorDecisionPending" in task:
            if task.get("archivedAt"):
                return _view(task_id, "archived_unverified", ARCHIVED_DECISION_CHANGE)
            if c.manual_completion_active(task):
                return _view(task_id, "blocked", "业务决定已更新，原验收未覆盖新决定。请在任务页重新打开后继续澄清。")
            if c.task_has_active_work(task):
                return _view(task_id, "waiting", "等待当前任务作业结束后按新的业务决定重新澄清。")
            impact = task.get(director_decision_revision.JOB) or {}
            if impact.get("userPaused") or impact.get("status") in {"error", "interrupted", "partial", "queued", "running"}:
                return _view(task_id, "blocked", "业务决定复核已中断，原证据保留。请在任务页点击「重新核对业务决定」。")
            if (not task.get(director_decision_revision.JOB) and _reviewed_implementation(task)
                    and director_decision_revision.eligible(c, task)):
                def prepare_impact():
                    with c.mutate_task(task_id) as live:
                        live[director_decision_revision.JOB] = {"status": "queued", "id": str(uuid.uuid4())}
                _launch(c, task, authorized, director_decision_revision.JOB,
                        lambda: director_decision_revision.review(c, task_id), prepare_impact)
                return _view(task_id, "review", "正在独立核对变更的业务决定，确认原实现及验收用例可否沿用。")
            candidate = copy.deepcopy(task)
            director_decision_revision.reopen(c, candidate)
            with c.mutate_task(task_id) as live:
                if live != task or c.task_has_active_work(live):
                    raise c.WorkflowError("任务已变化，等待重新核对业务决定。")
                _permit(authorized)
                live.clear()
                live.update(candidate)
            task = c.get_task_state_copy(task_id)
        status, reason = _step(c, task, authorized, version=version)
        return _view(task_id, status, reason)
    except _Paused:
        result = _view(task_id if exists else "", "waiting", "托管已暂停或本轮派单已更新。")
        if not admitted:
            result["admitted"] = False
        return result
    except (c.WorkflowError, OSError, ValueError, subprocess.SubprocessError) as exc:
        # A create can persist its task before the first source/discussion job fails.
        with c.LOCK:
            persisted = c.TASKS.get(task_id) or {}
            exists = exists or persisted.get("directorRequirementId") == requirement_id
        result = _view(task_id if exists else "", "blocked", str(exc))
        if not admitted:
            result["admitted"] = False
        return result
