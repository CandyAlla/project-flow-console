"""Read models for the inbox, the worker, management and delivery.

A recommendation never grants a write. Keep only small, immutable-by-convention
inputs in the summary cache. Re-observe Git outside the task lock, even when
task.json has not changed. Neither the observation nor the view is persisted.
"""
from __future__ import annotations

import copy
import subprocess

import device_acceptance
import device_case_plan
import task_queue
import task_rules


_UNSET = object()


def _device_checks(task, blocked):
    """Cheap, deterministic part of device_acceptance.require_startable.

    An empty list is not permission to start. Only a worker can also re-observe
    the review, repository, rule and current director bindings.
    """
    execution = task.get("execution") or {}
    result = execution.get("result") or {}
    verdict = (execution.get("review") or {}).get("verdict")
    if (task.get("git") or {}).get("commitSource") == "reviewed_external":
        return ["已登记的受审提交依据有变化，需重新核对"] if blocked else []
    issues = []
    if execution.get("status") != "complete":
        issues.append("实施尚未完成核实")
    if verdict != "pass" and not (execution.get("flowMode") == "fast" and verdict == "skipped"):
        issues.append("独立审查要求返修" if verdict == "needs_fix" else "缺少本次独立审查通过记录")
    elif execution.get("reviewBindingErrors") or execution.get("pendingReviewChecks") or task_rules.review_binding(task):
        issues.append("审查与当前规则或检查依据不一致")
    if (execution.get("completionBlockers") or result.get("blockers") or execution.get("blockers")
            or any(isinstance(row, dict) and row.get("status") in {"open", "actionable"}
                   for row in result.get("issues") or [])):
        issues.append("实施记录仍有未关闭项")
    if blocked and not issues:
        issues.append("核对未关闭的实施检查或返修")
    if device_case_plan.maintenance_recheck_required(task):
        issues.append("整理用例后需重新核实维护检查")
    if not result.get("manual_cases"):
        issues.append("需补齐真机验收用例")
    return issues


def eligible_upstream(task):
    execution = task.get("execution") or {}
    return bool(task.get("directorRequirementId") and task.get("stage") == "execute"
                and (task.get("worktree") or {}).get("dispatchCommit")
                and not (task.get("git") or {}).get("committed")
                and execution.get("status") in {None, "idle"} and not execution.get("result")
                and not execution.get("implementationAttempt")
                and (execution.get("automaticRecovery") or {}).get("status") != "paused")


def snapshot(task, *, decision=_UNSET, state=None):
    """Capture presentation inputs without I/O or copying prompts and histories."""
    stage = task.get("stage", "")
    queue = task_queue.queue_state(task, state)
    facts = {"stage": stage, "queue": queue}
    if queue in {"archived", "done"}:
        return facts
    execution = task.get("execution") or {}
    review = execution.get("review") or {}
    recovery = execution.get("automaticRecovery") or {}
    recheck = execution.get("commitBusinessRecheck") or {}
    git = task.get("git") or {}
    device = task.get("deviceAcceptance") or {}
    wt = task.get("worktree") or {}
    blocked = task_queue.has_execution_blockers(task)
    pending = device_acceptance.pending(task)
    committed = bool(git.get("committed"))
    phase = device.get("status")
    paused = (recovery.get("status") == "paused" and not recovery.get("enabled")
              and execution.get("status") not in {"error", "failed"}) or (
                  execution.get("status") == "interrupted" and bool(execution.get("cancelledFromPhase")))
    # Upstream failures are historical after a valid transition to a later stage.
    current = {"discuss": ("sourceRead", "discussion"), "plan": ("plan",),
               "worktree": ("worktree",), "execute": ("execution",),
               "bugfix": ("bugfix", "execution"), "commit": ("commitOperation",)}.get(stage, ())
    failed = any((task.get(key) or {}).get("status") in {"failed", "error", "interrupted"}
                 for key in current)
    target = (task.get("handoffSchedule") or {}).get("buildBranch") or ""
    probe = {"worktree": {key: wt.get(key) for key in ("branch", "base", "path", "preparedCommit", "status")},
             "git": {"committed": committed, "commitId": git.get("commitId")},
             "execution": {"initialCheckHead": execution.get("initialCheckHead")},
             "handoffSchedule": {"buildBranch": target}, "version": task.get("version")}
    if queue in {"running", "queued"}:
        return dict(facts, probe=probe)
    failed_device = pending and (phase in {"error", "interrupted"}
                                 or bool(device_acceptance.unresolved_device_failures(task)))
    if pending and phase == "failed" and not failed_device:
        phase = "needs_review" if device_acceptance.latest_runs(task) else "waiting_build"
    if stage == "bugfix":
        start = ((task.get("bugfix") or {}).get("fromCommit") or {}).get("startHead")
        probe.update(stage=stage, bugfix={"fromCommit": {"startHead": start}})
    old_receipt = False
    if (committed and stage == "verify" and recheck.get("status") == "complete"
            and recheck.get("mode") == "handoff" and not recheck.get("pendingRegistration")):
        import commit_business_recheck
        old_receipt = not commit_business_recheck.matched_signature(task)
    plan_state = ""
    if stage in {"discuss", "plan"}:
        import delivery_handoff
        plan_state = delivery_handoff.approval_status(None, task)
        if decision is _UNSET:
            decision = delivery_handoff.pending_decision(task, approval_ready=plan_state == "ready")
    return dict(facts, probe=probe, decision=decision.get("stage") if isinstance(decision, dict) else None,
                changed="directorDecisionPending" in task, failed=failed, blocked=blocked, planState=plan_state,
                reviewHead=recheck.get("head") or "",
                committed=committed, pending=pending, device=device_acceptance.enabled(task),
                manualReceipt=git.get("commitSource") == "manual",
                acceptance=phase, failedDevice=failed_device, paused=paused,
                budgetWait=recovery.get("status") == "waiting_for_change" and recovery.get("stopReason") in
                           {"token_budget", "execution_budget"},
                budgetReady=recovery.get("budgetReady") is True,
                approved=(task.get("verification") or {}).get("approved") is True,
                analysis=(task.get("intake") or {}).get("workflowMode") == "analysis",
                override=bool(task.get("userCommitOverride")),
                retry=recovery.get("status") in {"retry_scheduled", "retrying", "continuation_scheduled"}
                      and recovery.get("enabled") is not False,
                waiting=recovery.get("stopReason") == "external_input" and bool(recovery.get("externalWaitBasis")),
                interrupted=execution.get("status") == "interrupted",
                needsFix=review.get("verdict") == "needs_fix", execution=execution.get("status"),
                checks=_device_checks(task, blocked) if pending and stage == "verify" and execution else [],
                reviewed=recheck.get("mode") == "handoff" and recheck.get("status") == "complete"
                         and bool(recheck.get("pendingRegistration")),
                oldReceipt=old_receipt, recheckFailed=recheck.get("status") in {"failed", "error", "interrupted", "needs_attention"},
                freshDirector=eligible_upstream(task), taskId=task.get("id"),
                analysisReady=(task.get("discussion") or {}).get("status") == "ready")


def uncertain_checkout(probe, code):
    wt = probe["worktree"]
    return (wt.get("status") == "ready" and wt.get("branch") and
            (wt.get("preparedCommit") or probe["execution"].get("initialCheckHead")
             or len(wt.get("base") or "") in {40, 64}) and
            (not code.get("base") or not code.get("taskHead") or
             wt.get("path") and code.get("checkoutHead") != code.get("taskHead")))


def review_before_recovery(task, repo):
    """A silent retry cannot claim commits that appeared while the job was idle."""
    wt = task.get("worktree") or {}
    execution = task.get("execution") or {}
    if (task.get("stage") not in {"execute", "bugfix"} or (task.get("git") or {}).get("committed")
            or wt.get("status") != "ready" or not wt.get("branch")
            or not (wt.get("preparedCommit") or execution.get("initialCheckHead")
                    or ((task.get("bugfix") or {}).get("fromCommit") or {}).get("startHead")
                    or len(wt.get("base") or "") in {40, 64})):
        return False
    import delivery_console
    refs = delivery_console.references(repo, task)
    return bool(refs.get("commit") or uncertain_checkout(task, refs))


def _verify(controller, task):
    """Reuse the real start gate on private data, without starting USB discovery or a job."""
    try:
        device_acceptance.require_startable(controller, copy.deepcopy(task),
                                             {"commitId": task["git"]["commitId"]})
        return True, ""
    except controller.WorkflowError as exc:
        return False, " ".join(str(exc).split())[:360] or "验收前置检查未通过"
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return None, "无法核实当前验收依据，请刷新后重试"


def _device_gate(f, code, reviewed, verify):
    """Apply the same start checks for a first run and for a retest."""
    saved = f["probe"]["git"]["commitId"]
    blockers = list(f["checks"])
    if f["oldReceipt"]:
        blockers.append("登记后的审查依据已变化")
    if code.get("checkoutHead") and code["checkoutHead"] != saved:
        blockers.insert(0, "任务工作树与登记提交不一致")
    elif code.get("taskHead") and saved and code["taskHead"] != saved:
        blockers.insert(0, "任务分支与登记提交不一致")
    if f["acceptance"] == "waiting_implementation" and not blockers:
        blockers.append("验收要求重新核实实施与审查")
    if f["recheckFailed"] or f["reviewed"]:
        blockers.append("复核后尚未完成登记" if reviewed else
                        "补审版本已变化，请重新补审" if f["reviewed"] else "业务复核未通过")
    if f["blocked"] and not blockers:
        blockers.append("仍有未关闭的实施检查")
    if blockers:
        return False, blockers
    if not saved:
        return None, ["缺少登记提交编号，核对原任务后再出包"]
    if verify is not None:
        ready, reason = _verify(*verify)
        return ready, [reason] if reason else []
    return None, []


def _upstream_only(repo, code, upstream):
    """A successor's first checkout can receive a reviewed predecessor update.

    Containment alone is insufficient. The current tree must have no net
    changes beyond the verified predecessor. The director still validates
    every prerequisite and the checkout again on admission.
    """
    import delivery_console as dc
    tip = code.get("taskHead")
    if (not repo or not tip or code.get("checkoutHead") != tip
            or not code.get("linearBase") or not upstream):
        return False
    for original, current in upstream:
        if (original != code["base"] or not dc.resolve(repo, current)
                or not dc.is_ancestor(repo, original, current)
                or not dc.is_ancestor(repo, current, tip)):
            continue
        if dc.changes(repo, current, tip) == []:
            return True
    return False


def present(facts, repo_root=None, version="", *, candidate=None, observe=True, verify=None, upstream=(), context=None):
    """Resolve the next responsible party. Preserve significant failures separately."""
    f = facts
    q = f["queue"]
    stage = f["stage"]
    risks = []
    preflight = {"ready": None, "blockers": []}
    value = {"observed": observe, "queueState": q, "risks": risks, "preflight": preflight}

    def choose(category, progress, action, owner, instruction, *, hold=False):
        # Keep legacy list filters independent from who can take action.
        return dict(value, category=category, progress=progress, action=action, owner=owner,
                    next=instruction, hold=hold)

    if q in {"done", "archived"}:
        return choose("idle", "已归档" if q == "archived" else "已完成", "closed", "", "查看历史记录")
    if q in {"queued", "running"}:
        return choose("automatic", "排队中" if q == "queued" else "执行中", "running", "控制台", "等待本轮结果")
    if f["changed"]:
        if f["pending"]:
            preflight.update(ready=False, blockers=["需先复核变更的业务决定"])
        return choose("mine", "业务决定已变更", "decision", "产品负责人", "核对变更的业务决定", hold=True)
    if f["decision"]:
        plan = f["decision"] == "plan"
        return choose("mine", "待批准方案" if plan else "待答复", "plan" if plan else "clarify",
                      "需求负责人", "核对方案与审批条件" if plan else "确认业务问题")
    if f["planState"] == "blocked":
        return choose("mine", "方案待补齐", "inspect", "方案负责人", "核对补充材料与方案阻塞项后再审批")
    if f["analysis"] and f["analysisReady"] and not f["failed"]:
        return choose("idle", "分析完成", "analysis", "需求负责人", "查看分析结论")

    probe = f["probe"]
    wt = probe["worktree"]
    saved = probe["git"]["commitId"]
    committed = f["committed"]
    handoff = f["pending"] and stage == "verify"
    eligible = stage in {"execute", "commit", "verify", "bugfix"} and not f["analysis"]
    manual = (not f["device"] and f["manualReceipt"] and stage == "verify"
              and committed and not f["approved"])
    can_probe = (eligible and (handoff or manual or not committed)
                 and (wt.get("branch") or wt.get("path") or saved))
    code = candidate or {}
    if can_probe and candidate is None and observe and repo_root:
        import delivery_console
        code = delivery_console.references(repo_root, probe, version=version)
    included = code.get("included")
    commit = code.get("commit")
    value.update(commit=commit or saved or "", included=included, registered=committed,
                 taskHead=code.get("taskHead") or "", checkoutHead=code.get("checkoutHead") or "",
                 branch=code.get("branch") or "", head=code.get("head") or "")
    if f["override"]:
        risks.append("曾一次性放行提交，验收仍需单独核实")
    if f["interrupted"]:
        risks.append("保留上次实施中断记录")
    if f["needsFix"]:
        risks.append("上次独立审查要求返修")
    if f["recheckFailed"]:
        risks.append("最近一次复核未通过或已中断")
    if f["oldReceipt"]:
        risks.append("登记后的审查依据已变化")
    if stage == "bugfix" and not committed and commit:
        return choose("mine", "已发现返修提交 · 待核对", "inspect_commit", "开发负责人",
                      "核对本轮返修范围和原提交，再按返修流程复核", hold=True)

    reviewed = f["reviewed"]
    if reviewed and code and (not f["reviewHead"] or code.get("taskHead") != f["reviewHead"]
                              or wt.get("path") and code.get("checkoutHead") != f["reviewHead"]):
        reviewed = False
        risks.append("补审后任务提交或工作树已变化，需重新核对")

    if commit and f["freshDirector"] and context and not upstream:
        import manager_delivery
        upstream = manager_delivery.upstream(*context, f["taskId"], version, repo_root=repo_root)
    if (eligible and not committed and commit and f["freshDirector"] and
            _upstream_only(repo_root, code, upstream)):
        return choose("automatic", "已同步前置提交", "upstream", "总监", "核对依赖和固定基线后再派发")
    if eligible and not committed and commit:
        if code.get("linearBase") is False:
            risks.append("任务分支与基线存在分叉，需核对改动归属")
        if f["blocked"]:
            risks.append("保留未关闭的检查与审查记录")
        if f["device"]:
            preflight.update(ready=False, blockers=["提交尚未登记"])
        instruction = "核对补审范围及提交后登记" if reviewed else "核对提交归属与基线，补审后登记"
        if stage == "commit":
            instruction = "核对既有审查范围与当前提交，按原提交流程登记"
        if not f["device"] and not f["approved"]:
            instruction += "，再单独完成人工验收"
        return choose("mine", "已发现合入成果 · 待登记" if included else "已发现提交 · 待登记",
                      "reconcile", "开发负责人", instruction, hold=True)

    if manual:
        actual = code.get("checkoutHead") or code.get("taskHead")
        moved = bool(actual and saved and actual != saved)
        if moved:
            risks.append("任务工作树与登记提交不一致")
        if f["blocked"] or moved or f["reviewed"] or f["recheckFailed"] or f["oldReceipt"]:
            if f["blocked"]:
                risks.append("原实施或审查仍有未关闭项")
            return choose("mine", "已登记 · 人工验收前待核对", "preflight", "开发负责人",
                          "核对当前提交，完成补审登记后再人工验收", hold=True)
        return choose("mine", "已登记 · 待人工验收", "verify", "验收负责人", "按当前提交逐项核对并单独批准")

    if handoff:
        ready, blockers = _device_gate(f, code, reviewed, verify)
        preflight.update(ready=ready, blockers=blockers)
    if f["failedDevice"]:
        risks.append("当前提交仍有未解决的真机失败或中断")
        return choose("exception", "真机验收有未解决的失败", "repair_device", "验收负责人",
                      "核对失败用例与返修范围，保留原真机记录", hold=True)
    if handoff:
        progress = ("已合入" if included else "已提交") + (" · 待出包" if f["acceptance"] in
                    {None, "", "waiting_build"} else " · 待验收")
        if f["acceptance"] == "waiting_implementation":
            progress = "已有真机记录 · 实施与审查待复核"
        if f["acceptance"] == "waiting_decision":
            progress = "已有真机记录 · 业务决定待复核"
        actual = code.get("checkoutHead")
        if ready is None and blockers and (repo_root or verify):
            return choose("mine", progress, "inspect_commit", "开发负责人", blockers[0], hold=True)
        if ready is False:
            risks.extend(blockers)
            reason = ("按原真机记录重新核实实施检查和独立审查" if f["acceptance"] == "waiting_implementation" else
                      "核对已补审范围并登记当前提交" if reviewed else
                      "核对登记版本，补齐实施检查与独立审查" if len(blockers) > 1 else blockers[0])
            return choose("mine", progress, "preflight", "开发负责人", reason, hold=True)
        if observe and code and ((wt.get("path") and wt.get("status") == "ready" and not actual) or (saved and not commit)):
            preflight.update(ready=None, blockers=["暂时无法核对任务工作树或登记提交"])
            return choose("mine", progress, "inspect_commit", "开发负责人", "核对工作树和登记版本后再准备验收", hold=True)
        if code and saved and included is not True:
            message = "目标分支未包含登记提交" if included is False else "目标分支与提交包含关系待核实"
            preflight.update(ready=None, blockers=[message])
            risks.append(message)
            return choose("mine", progress, "integrate", "整合负责人", message)
        if f["acceptance"] in {"needs_review", "waiting_decision", "passed"}:
            return choose("mine", "待复核验收结果", "review_device", "验收负责人", "核对当前平台用例和验收证据")
        return choose("external", progress, "device", "出包与测试负责人", "核对候选包、实际安装与真机验收")

    if eligible and not committed and code and uncertain_checkout(probe, code):
        risks.append("无法确认当前基线、任务分支和工作树对应同一份代码")
        return choose("mine", "待核对工作树", "inspect_commit", "开发负责人", "核对工作树与已有成果后再继续", hold=True)
    if f.get("budgetWait") and stage in {"execute", "bugfix"}:
        if f.get("budgetReady"):
            return choose("mine", "预算已调整 · 待继续", "budget", "任务负责人", "核对上轮结果后手动继续", hold=True)
        return choose("mine", "待核对执行预算", "budget", "任务负责人", "核对累计用量和未完成项，调整预算后手动继续", hold=True)
    if f["retry"] and stage in {"execute", "bugfix"}:
        return choose("automatic", "等待自动续接", "retry", "控制台", "等待下一轮核实")
    if f["paused"] and stage in {"execute", "bugfix"}:
        return choose("mine", "执行已暂停", "pause", "任务负责人", "核对已有成果后决定是否恢复执行", hold=True)
    if f["waiting"] and stage in {"execute", "bugfix"}:
        return choose("external", "等待外部输入", "external", "材料负责人", "等待缺失材料，更新后再核实")
    if stage == "bugfix" and (f["failed"] or f["blocked"]):
        return choose("exception", "返修受阻", "repair", "执行负责人", "核对本轮返修与审查结果")
    if f["failed"] or f["blocked"] and stage in {"execute", "verify", "commit", "bugfix"}:
        return choose("exception", "当前执行受阻", "repair", "执行负责人", "检查失败或中断的环节与未关闭项")
    if q == "pendingTesting":
        return choose("mine", "待验收", "verify", "验收负责人", "核对验收范围和必测项")
    if stage in {"execute", "commit", "bugfix"} or (f["approved"] and not committed):
        return choose("mine", "待提交" if stage == "commit" else "待核对实施", "commit" if stage == "commit" else "inspect",
                      "开发负责人", "核对提交范围和授权" if stage == "commit" else "核对已有成果与审查范围")
    if stage == "discuss":
        return choose("idle", "需求讨论", "inspect", "需求负责人", "核对需求材料和讨论结论")
    if stage == "plan":
        director = f["planState"] == "director"
        return choose("idle", "方案准备", "plan", "总监" if director else "方案负责人", "核对完整方案和执行条件")
    if stage == "worktree":
        return choose("idle", "准备工作树", "worktree", "开发负责人", "核对基线提交和工作树路径")
    return choose("idle", "尚未开始", "inspect", "", "查看当前任务")


def for_task(task, repo_root=None, version="", *, candidate=None, decision=_UNSET, state=None,
             observe=True, controller=None, upstream=(), context=None):
    facts = snapshot(task, decision=decision, state=state)
    verify = (controller, task) if controller and observe else None
    return present(facts, repo_root, version, candidate=candidate, observe=observe, verify=verify,
                   upstream=upstream, context=context)
