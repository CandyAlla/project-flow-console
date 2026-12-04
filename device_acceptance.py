"""Task-local, post-commit device acceptance and its durable evidence ledger.

The controller is passed in explicitly so the same code works with server.py
running as __main__, in the Hub, and in isolated tests. Nothing starts on import.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import re
import subprocess
import uuid
import task_rules
import commit_business_recheck
from pathlib import Path
from urllib.parse import quote, urlparse

import device_case_platforms

MANUAL = "manual_before_commit"
DEVICE = "device_after_commit"
PLATFORMS = device_case_platforms.PLATFORMS
ACTIVE = {"queued", "running"}


def enabled(task: dict) -> bool:
    return task.get("acceptanceMode", MANUAL) == DEVICE


def normalize_mode(value) -> str:
    if value not in (MANUAL, DEVICE):
        raise ValueError("验收模式必须是提交前人工验收或提交后真机自动验收。")
    return value


def normalize_platforms(value=None) -> list[str]:
    if value is None:
        return list(PLATFORMS)
    if not isinstance(value, list) or not value or any(item not in PLATFORMS for item in value) or len(set(value)) != len(value):
        raise ValueError("至少选择一个目标平台，且只能选择 Android、iOS 各一次。")
    return [platform for platform in PLATFORMS if platform in value]


def required_platforms(task: dict) -> list[str]:
    return normalize_platforms(task.get("acceptancePlatforms"))


def cases_for(task: dict) -> list:
    return copy.deepcopy(((task.get("execution") or {}).get("result") or {}).get("manual_cases") or [])


def require_cases(c, task: dict) -> None:
    if not cases_for(task):
        raise c.WorkflowError("缺少测试用例，请先补齐提交后的真机验收范围。")


def case_digest(task: dict) -> str:
    cases = cases_for(task)
    revisions = task.get("directorDecisionHistory") or []
    if revisions:
        return hashlib.sha256(json.dumps({"cases": cases, "rules": task_rules.current_digest(task),
                                         "decisionRevision": Path(revisions[-1]["path"]).name},
                                        ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    if task.get("ruleContract"):
        return hashlib.sha256(json.dumps({"cases": cases, "rules": task_rules.current_digest(task)},
                                         ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return hashlib.sha256(json.dumps(cases, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def pending(task: dict) -> bool:
    return enabled(task) and bool((task.get("git") or {}).get("committed")) and not (task.get("verification") or {}).get("approved")


def route_completed_execution(task: dict) -> bool:
    """A new mode must never inherit the old verify-before-commit routing."""
    if not enabled(task) or (task.get("execution") or {}).get("status") != "complete":
        return False
    execution = task["execution"]
    review = execution.get("review") or {}
    if not (review.get("verdict") == "pass" or execution.get("flowMode") == "fast" and review.get("verdict") == "skipped"):
        return False
    if task_rules.review_binding(task):
        return False
    before = (task.get("stage"), (task.get("bugfix") or {}).get("status"), task.get("maxStageIndex"))
    if (task.get("git") or {}).get("committed"):
        if pending(task):
            task["stage"] = "verify"
        # Accepted tasks may already be viewing knowledge. Never rewind them.
    elif task.get("stage") in {"execute", "verify", "commit", "bugfix"}:
        if execution.get("mode") == "bugfix" and isinstance(task.get("bugfix"), dict):
            task["bugfix"]["status"] = "commit"
            task["stage"] = "bugfix"
        else:
            task["stage"] = "commit"
        task["maxStageIndex"] = max(int(task.get("maxStageIndex") or 0), 6)
    return before != (task.get("stage"), (task.get("bugfix") or {}).get("status"), task.get("maxStageIndex"))


def after_commit(task: dict, now: str) -> None:
    task["stage"] = "verify"
    task["maxStageIndex"] = max(int(task.get("maxStageIndex") or 0), 6)
    task.setdefault("verification", {}).update({"approved": False, "approvedAt": "", "checks": [],
        "revision": int((task.get("verification") or {}).get("revision") or 0) + 1})
    state = task.setdefault("deviceAcceptance", {"runs": []})
    state.update({"status": "waiting_build", "error": "", "requiredPlatforms": required_platforms(task)})
    if (task.get("bugfix") or {}).get("status") in {"running", "verify", "commit"}:
        task["bugfix"].update({"status": "verify", "resultCommit": task["git"]["commitId"]})


def set_mode(c, task_id: str, mode: str, platforms=None, *, return_task: bool = True) -> dict | None:
    try:
        mode = normalize_mode(mode)
        if platforms is not None:
            platforms = normalize_platforms(platforms)
    except ValueError as exc:
        raise c.WorkflowError(str(exc)) from exc
    with c.mutate_task(task_id) as task:
        if task.get("activeJob") or task.get("archivedAt") or (task.get("git") or {}).get("committed"):
            raise c.WorkflowError("任务正在执行、已归档或已提交，不能切换验收模式。")
        if (task.get("deviceAcceptance") or {}).get("runs"):
            raise c.WorkflowError("此任务已有真机验收历史，返修时继续沿用原模式。")
        selected = required_platforms(task) if platforms is None else platforms
        if task.get("acceptanceMode", MANUAL) == mode and selected == required_platforms(task):
            return copy.deepcopy(task) if return_task else None
        task["acceptanceMode"] = mode
        task["acceptancePlatforms"] = selected
        verification = task.setdefault("verification", {})
        verification.update({"approved": False, "approvedAt": "", "checks": [],
                             "revision": int(verification.get("revision") or 0) + 1})
        if mode == DEVICE:
            task.setdefault("deviceAcceptance", {"status": "waiting_commit", "runs": []})["requiredPlatforms"] = selected
            route_completed_execution(task)
        elif task.get("stage") in {"verify", "commit"}:
            task["stage"] = "verify"
        elif task.get("stage") == "bugfix" and (task.get("bugfix") or {}).get("status") == "commit":
            task["bugfix"]["status"] = "verify"
        c.add_event(task, "验收模式已切换为：" + ("提交后真机自动验收。" if mode == DEVICE else "提交前人工验收。"))
    return c.get_task_copy(task_id) if return_task else None


def require_implementation(c, task: dict, *, for_device: bool = False, for_result: bool = False) -> dict | None:
    """Return the check results rebuilt by this gate, when it performs that check."""
    if for_device:
        # A newer failed/read-only review must block device acceptance even
        # though the previous delivery and Review remain in the history.
        commit_business_recheck.require_current(c, task)
        if (task.get("git") or {}).get("commitSource") == "reviewed_external":
            import external_commit_registration
            if not external_commit_registration.authorized_for_device(c, task):
                raise c.WorkflowError("暂不能开始真机验收，当前提交、用例或阻塞记录与受审提交登记时的依据不符。")
            require_cases(c, task)
            return
    execution = task.get("execution") or {}
    review = execution.get("review") or {}
    result = execution.get("result") or {}
    operation = "提交或确认人工提交"
    next_action = "提交"
    if for_device:
        operation = "批准任务验收" if for_result else "开始真机验收"
        next_action = "重新核实验收结果" if for_result else "开始验收"

    def brief(value, limit=240):
        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False, default=str)
        value = " ".join(str(value or "").split())
        return value if len(value) <= limit else value[:limit - 1] + "…"

    def reject(items):
        # Toasts give a short cause and next step; the unchanged ledger and
        # Review retain every result, observation and acceptance requirement.
        message = f"暂不能{operation}，当前阻塞项："
        for item in items[:3]:
            message += "\n- " + brief(item, 170)
        if len(items) > 3:
            message += f"\n另有 {len(items) - 3} 项阻塞。"
        message += "\n详情见本页检查列表、Review 和实施记录。"
        raise c.WorkflowError(message)

    blockers = []
    rule_errors = c.current_review_binding(task)
    if rule_errors:
        blockers.extend(rule_errors)
    implementation_ready = execution.get("status") == "complete"
    review_ready = (review.get("verdict") == "pass" or
                    execution.get("flowMode") == "fast" and review.get("verdict") == "skipped")
    if not implementation_ready:
        blockers.append(f"实施状态：{brief(execution.get('status') or '未开始', 80)}。"
                        f"处理：先完成实施与自检，处理实施记录中的阻塞后再{next_action}。")
    if not review_ready:
        detail = brief(review.get("summary") or review.get("findings"))
        blockers.append(f"Code Review：{brief(review.get('verdict') or '未完成', 80)}"
                        + (f"；{detail}" if detail else "")
                        + "。处理：完成当前版本的 Code Review，处理未通过项后重新检查。")
    for label, values in (("实施完成阻塞", execution.get("completionBlockers")),
                          ("执行结果阻塞", result.get("blockers"))):
        for value in values if isinstance(values, list) else [values] if values else []:
            blockers.append(f"{label}：{brief(value, 360)}。处理：核对该项的原因，处理后重新执行相关自检。")
    for issue in result.get("issues") or []:
        if issue.get("status") in {"open", "actionable"}:
            blockers.append(f"实施问题 [{brief(issue.get('id') or '未提供 ID', 80)}]："
                            f"{brief(issue.get('finding') or '未提供问题说明')}。处理："
                            f"{brief(issue.get('next_action') or '处理该问题并补充当前版本的验证证据。')}")
    if not implementation_ready or not review_ready or rule_errors:
        reject(blockers)

    previous_projection = execution.get("checkResults")
    blocking_checks = c.blocking_verification_checks(task, result) or []
    projection = execution.get("checkResults")
    # Old controllers may have no projection, or leave an old one untouched.
    fresh_projection = projection if isinstance(projection, dict) and projection is not previous_projection else None
    rows = (fresh_projection or {}).get("items") or []
    ledger = result.get("verification") or []
    stale_checks = []
    for check in blocking_checks:
        projected = next((row for row in rows if isinstance(row, dict) and row.get("route") == "blocking"
                          and isinstance(row.get("verification_index"), int)
                          and 0 <= row["verification_index"] < len(ledger)
                          and ledger[row["verification_index"]] == check), {})
        if (check.get("status") == "passed"
                and (projected.get("freshness") or {}).get("status") in {"stale", "unknown"}):
            stale_checks.append(check)
            continue
        label = brief(check.get("check") or "未命名检查", 100)
        identity = brief(check.get("check_id"), 80)
        detail = brief(check.get("result"), 55).rstrip("。；")
        reason = brief(projected.get("reason"), 55).rstrip("。；")
        explanation = "；".join(value for value in dict.fromkeys([detail, reason]) if value)
        blockers.append(f"检查 {f'[{identity}] ' if identity else ''}{label}"
                        f"（{brief(check.get('status') or '未记录', 40)}）"
                        + f"：{explanation or '缺少当前有效检查结果'}。请按检查列表中的处理建议，对当前版本重跑相关检查。")
    if stale_checks:
        action = ("请先对当前版本重新检查业务并 Review。" if for_device else
                  "请点击“重新检查业务并 Review”，通过后再确认人工提交。")
        blockers.insert(0, f"{len(stale_checks)} 项检查证据已过期或缺少有效依据；历史 passed 保留。{action}")
    if blockers:
        reject(blockers)
    require_cases(c, task)
    return fresh_projection


def latest_runs(task: dict, device_kind="real") -> dict:
    # A newer attempt supersedes an older pass even if that attempt was stopped.
    current = (task.get("git") or {}).get("commitId")
    digest = case_digest(task)
    latest = {}
    for run in (task.get("deviceAcceptance") or {}).get("runs", []):
        if (run.get("commitId") == current and run.get("caseDigest") == digest
                and run.get("deviceKind", "real") == device_kind):
            latest[run.get("platform")] = run
    return latest


def current_run(task: dict, run_id) -> dict | None:
    # Both kinds can be reviewed, but a newer run only supersedes its own kind.
    return next((run for kind in ("real", "emulator") for run in latest_runs(task, kind).values()
                 if run.get("id") == run_id), None)


def partial_run(run: dict) -> bool:
    selected = run.get("selectedCaseIndexes")
    applicable = run.get("applicableCaseIndexes", list(range(len(run.get("cases") or []))))
    return (run.get("caseScope") == "subset" or
            selected is not None and (not isinstance(selected, list) or
                any(type(index) is not int for index in selected) or
                sorted(selected) != applicable))


def run_passes(run: dict, required: list[int]) -> bool:
    if (run.get("deviceKind", "real") != "real" or partial_run(run) or run.get("status") != "passed"
            or not run.get("finishedAt") or run.get("cleanupError")):
        return False
    rows = {item.get("index"): item for item in run.get("cases", [])}
    return bool(required) and all(index in rows and rows[index].get("status") == "passed"
        and any(isinstance(item, dict) and item.get("type") == "screenshot" for item in rows[index].get("evidence", []))
        for index in required)


def unresolved_device_failures(task: dict) -> dict:
    """A partial rerun can resolve only the individual real-device observations it covers."""
    state = task.get("deviceAcceptance") or {}
    runs = state.get("runs") or []
    if not runs:
        return {("", None): "本轮真机验收"} if state.get("status") == "failed" else {}
    commit = (task.get("git") or {}).get("commitId")
    digest = case_digest(task)
    cases = cases_for(task)
    scopes = device_case_platforms.matrix(task)
    applicable = {p: device_case_platforms.indexes(scopes, p) for p in required_platforms(task)}
    failures = {}
    for run in runs:
        platform = run.get("platform")
        if (platform not in applicable or run.get("deviceKind", "real") != "real"
                or not commit or run.get("commitId") != commit or run.get("caseDigest") != digest):
            continue
        indexes = applicable[platform]
        subset = run.get("caseScope") == "subset" or run.get("status") == "partial"
        selected = run.get("selectedCaseIndexes", [] if subset else indexes)
        finished = (run.get("finishedAt") and not run.get("cleanupError")
                    and run.get("status") in {"passed", "partial", "failed", "needs_review"}
                    and run.get("applicableCaseIndexes", indexes) == indexes
                    and isinstance(selected, list) and all(type(i) is int and i in indexes for i in selected))
        failed = set()
        recorded_failure = False
        for row in run.get("cases") or []:
            index = row.get("index")
            if type(index) is not int or not 0 <= index < len(cases):
                continue
            if row.get("status") == "failed":
                recorded_failure = True
            if index not in indexes:
                continue
            if finished and index in selected and row.get("status") == "passed" and _screenshot_entries(row):
                failures.pop((platform, index), None)
            elif (row.get("status") == "failed" or row.get("automaticStatus") == "failed"
                  or any(review.get("decision") == "failed" for review in row.get("reviewHistory") or [])):
                failed.add(index)
        for index in sorted(failed):
            case = cases[index]
            title = case.get("title") if isinstance(case, dict) else case
            failures[platform, index] = " ".join(str(title or f"用例 {index + 1}").split())
        # An older aggregate failure without case detail needs a complete rerun.
        if run.get("status") == "failed" and not recorded_failure:
            failures[platform, None] = "整轮验收（未记录失败用例）"
        elif (platform, None) in failures and finished and run_passes(run, indexes):
            failures.pop((platform, None))
    return failures


def failure_handoff(failures: dict) -> str:
    labels = {"android": "Android ", "ios": "iOS ", "": ""}
    cases = [f"{labels[platform]}「{title[:80]}」" for (platform, _), title in failures.items()]
    if not cases:
        return ""
    summary = "、".join(cases[:3]) + (f" 等 {len(cases)} 项" if len(cases) > 3 else "")
    reason = f"验收负责人处理仍未解决的真机失败项：{summary}。"
    if any(index is not None for _, index in failures):
        reason += "请定向复测失败用例。若本轮已执行该项，可依据本轮设备证据复核。"
    if any(index is None for _, index in failures):
        reason += "缺少失败用例明细的平台需完整复测。"
    return reason


def platform_runs_pass(task: dict, latest: dict, required: list[int]) -> bool:
    scopes = device_case_platforms.matrix(task)
    platforms = required_platforms(task)
    if not required or any(type(i) is not int or not 0 <= i < len(scopes) or not set(platforms).intersection(scopes[i])
                           for i in required):
        return False
    for platform in platforms:
        run = latest.get(platform) or {}
        applicable = device_case_platforms.indexes(scopes, platform)
        if "applicableCaseIndexes" in run and run["applicableCaseIndexes"] != applicable:
            return False
        if not run_passes(run, [i for i in required if i in applicable] or applicable):
            return False
    return True


def result_binding(task: dict) -> dict:
    latest = latest_runs(task)
    return {"commitId": (task.get("git") or {}).get("commitId"), "caseDigest": case_digest(task),
            "runIds": [latest.get(p, {}).get("id") for p in required_platforms(task)],
            "revision": (task.get("verification") or {}).get("revision") or 0}


def recompute(c, task: dict, device_kind="real", *, require_finished=False) -> None:
    state = task.setdefault("deviceAcceptance", {"runs": []})
    if device_kind == "emulator":
        # Emulator smoke tests cannot approve, revoke or resolve physical-device
        # acceptance, including when a user manually reviews an emulator result.
        latest_emulator = latest_runs(task, "emulator")
        state["emulatorStatus"] = ("running" if any(run.get("status") in ACTIVE for run in latest_emulator.values())
                                   else "completed" if latest_emulator else "idle")
        return
    latest = latest_runs(task)
    required = c.required_manual_case_indexes(task)
    business_origin = commit_business_recheck.matched_signature(task)
    platforms = required_platforms(task)
    scopes = device_case_platforms.matrix(task)
    passed = platform_runs_pass(task, latest, required)
    if require_finished and not passed:
        raise c.WorkflowError("当前各目标平台缺少完整、已通过的真机记录，请核对最新设备证据。")
    external = (task.get("git") or {}).get("commitSource") == "reviewed_external"
    receipt = task.get("reviewedExternalRegistration") if external else None
    hold = ""
    if passed:
        try:
            c.require_current_director_decision(task)
        except c.WorkflowError as exc:
            passed, hold, state["error"] = False, "waiting_decision", str(exc)
    if passed:
        try:
            if external:
                import external_commit_registration
                external_commit_registration.require_result(c, task, [latest[p]["id"] for p in platforms])
            else:
                require_implementation(c, task, for_device=True, for_result=True)
        except c.WorkflowError as exc:
            passed, hold = False, "waiting_implementation"
            state["error"] = "设备用例已通过，任务验收待核实。" + str(exc)
    if passed:
        verification = task.get("verification") or {}
        run_ids = [latest[p]["id"] for p in platforms]
        already_approved = (verification.get("approved") and verification.get("source") == "device_acceptance"
                            and verification.get("runIds") == run_ids and state.get("status") == "passed")
        proposed = copy.deepcopy(task)
        proposed.setdefault("verification", {}).update({"approved": True,
            "approvedAt": verification.get("approvedAt") if already_approved else c.now_iso(),
            "checks": [bool(set(platforms).intersection(scope)) and all(
                next((row for row in latest[p]["cases"] if row.get("index") == i), {}).get("status") == "passed"
                for p in platforms if p in scope) for i, scope in enumerate(scopes)],
            "source": "device_acceptance", "runIds": run_ids})
        try:
            c.require_knowledge_usage(proposed, "commit")
        except c.WorkflowError as exc:
            passed, hold = False, "waiting_implementation"
            state["error"] = str(exc)
        else:
            if already_approved and verification.get("checks") == proposed["verification"]["checks"]:
                return
            task["verification"] = proposed["verification"]
            if "knowledgeUsage" in proposed:
                task["knowledgeUsage"] = proposed["knowledgeUsage"]
            verified_issues = {case.get("issue_id") for index, case in enumerate(cases_for(task))
                               if task["verification"]["checks"][index] and case.get("issue_id")}
            for issue in ((task.get("execution") or {}).get("result") or {}).get("issues") or []:
                if issue.get("id") in verified_issues and issue.get("status") == "pending_verification":
                    issue["status"] = "resolved"
                    issue["next_action"] = ""
                    issue["evidence"] = list(issue.get("evidence") or []) + ["当前 Commit 的目标平台真机验收已通过；运行记录：" + ", ".join(task["verification"]["runIds"])]
            if not already_approved or task.get("stage") != "knowledge":
                task["stage"] = "bugfix"
            task["maxStageIndex"] = max(int(task.get("maxStageIndex") or 0), 7)
            c.complete_bugfix_cycle(task, task["git"]["commitId"])
            resume = state.pop("resumeKnowledgeAfterRecheck", None)
            if resume == {"commitId": task["git"]["commitId"], "caseDigest": case_digest(task), "runIds": run_ids}:
                task["stage"] = "knowledge"
            state.update({"status": "passed", "error": ""})
            if receipt:
                import task_queue
                state.pop("suspendedExternalApproval", None)
                receipt["acceptedRequiredCaseIndexes"] = list(required)
                receipt["acceptedStateDigest"] = task_queue.reviewed_external_state_digest(task)
    if not passed:
        previous = task.get("verification") or {}
        if hold and previous.get("approved") and previous.get("source") == "device_acceptance":
            if receipt and receipt.get("acceptedStateDigest"):
                state["suspendedExternalApproval"] = copy.deepcopy(previous)
            if task.get("stage") == "knowledge":
                state["resumeKnowledgeAfterRecheck"] = {"commitId": task["git"]["commitId"],
                    "caseDigest": case_digest(task), "runIds": list(previous.get("runIds") or [])}
        task.setdefault("verification", {}).update({"approved": False, "approvedAt": "", "checks": []})
        task["stage"] = "verify"
        state["status"] = hold or ("running" if any(run.get("status") in ACTIVE for run in latest.values())
                                   else "needs_review" if latest else "waiting_build")
    task["verification"]["revision"] = int(task["verification"].get("revision") or 0) + 1
    if business_origin and enabled(task):
        commit_business_recheck.state(task)["deviceAcceptanceTransition"] = {
            "origin": business_origin, "commitId": task["git"]["commitId"],
            "signature": commit_business_recheck.signature(task)}


def recheck_result(c, task_id: str, binding: dict, *, authorized=None) -> dict:
    """Re-evaluate finished evidence without starting a run or changing the linked commit."""
    task = c.get_task_state_copy(task_id)
    git = task.get("git") or {}
    repair = task.get("bugfix") or {}
    if (not enabled(task) or not git.get("committed") or not git.get("commitId")
            or task.get("archivedAt") or c.manual_completion_active(task) or task.get("activeJob")
            or task.get("jobState") in ACTIVE or task.get("stage") not in {"verify", "bugfix", "knowledge"}
            or repair.get("status", "idle") not in {"idle", "complete", "verify"}
            or repair.get("status") == "verify" and (task.get("stage") != "verify" or repair.get("resultCommit") != git["commitId"])):
        raise c.WorkflowError("仅可重新核实空闲、未关闭且已提交的设备验收任务。")
    if type(binding.get("revision")) is not int or binding != result_binding(task) or not all(binding["runIds"]):
        raise c.WorkflowError("当前提交、用例、验收版本或设备证据已变化，请刷新任务并核对各目标平台的最新完整记录。")
    verification = task.get("verification") or {}
    state = task["deviceAcceptance"].get("status")
    if verification.get("approved"):
        if (verification.get("source") != "device_acceptance" or state != "passed"
                or verification.get("runIds") != binding["runIds"]):
            raise c.WorkflowError("现有批准未绑定这组设备轮次，请核对原验收记录。")
    elif state not in {"waiting_implementation", "waiting_decision"} or task.get("stage") != "verify":
        raise c.WorkflowError("当前没有等待重新核实的设备验收结果。")
    candidate = copy.deepcopy(task)
    recompute(c, candidate, require_finished=True)
    with c.LOCK:
        if c.TASKS.get(task_id) != task:
            raise c.WorkflowError("核实期间任务状态或检查依据已变化，请刷新后重试。")
        if (candidate["deviceAcceptance"] == task["deviceAcceptance"]
                and candidate["verification"].get("approved") == verification.get("approved")
                and candidate["verification"].get("checks") == verification.get("checks")
                and candidate.get("stage") == task.get("stage")):
            return task
        if authorized is not None and not authorized():
            raise c.WorkflowError("托管已暂停，保留原验收记录。")
        with c.mutate_task(task_id) as live:
            live.update(candidate)
            c.add_event(live, "已重新核实现有设备结果。" + (live["deviceAcceptance"].get("error") or "当前任务验收已通过。"))
        return c.get_task_state_copy(task_id)


def require_startable(c, task: dict, payload: dict) -> dict | None:
    c.require_current_director_decision(task)
    if not enabled(task) or not (task.get("git") or {}).get("committed") or task.get("stage") != "verify":
        raise c.WorkflowError("请先选择提交后真机验收模式并完成 Commit。")
    if task.get("activeJob") or task.get("archivedAt"):
        raise c.WorkflowError("任务正在执行或已归档，不能启动真机验收。")
    if payload.get("commitId") != task["git"].get("commitId"):
        raise c.WorkflowError("验收记录的 Commit 与当前任务不一致，请刷新任务后重试。")
    worktree = Path((task.get("worktree") or {}).get("path", ""))
    head = c.command_ok(["git", "rev-parse", "HEAD"], worktree)
    if head != task["git"]["commitId"]:
        raise c.WorkflowError("暂不能开始真机验收：提交版本已变化。任务关联 "
            + task["git"]["commitId"][:12] + "，工作目录当前为 " + (head[:12] or "无法读取")
            + "。请点击“核实并关联当前提交”，重新核对当前版本后再开始；原检查和历史验收记录会保留。")
    import device_case_plan
    if device_case_plan.maintenance_recheck_required(task):
        raise c.WorkflowError("用例整理后，原维护核实证据已过期。请点击“核实并关联当前提交”重新核实后开始；原失败及历史验收记录保留。")
    return require_implementation(c, task, for_device=True)


def recheck_committed(c, task_id: str, payload: dict) -> dict:
    """Rebind an existing descendant commit after fresh, fixed maintenance checks.

    This explicit recovery never writes Git or starts a phone run. Historical
    failures, original ownership and Review remain unchanged.
    """
    import blocker_recovery
    import commit_check_recheck
    with c.GIT_WRITE_LOCK, c.checkout_git_operation(task_id):
        task = c.get_task_copy(task_id)
        if (not enabled(task) or task.get("stage") != "verify" or not (task.get("git") or {}).get("committed")
                or task.get("activeJob") or task.get("archivedAt")):
            raise c.WorkflowError("仅空闲、未归档且已提交的真机验收任务可以核实当前提交。")
        old_commit = task["git"]["commitId"]
        if payload.get("commitId") != old_commit:
            raise c.WorkflowError("任务关联提交已变化，请刷新页面后重新核实。")
        worktree = Path(task["worktree"]["path"])
        status = c.git_status(worktree)
        if not payload.get("digest") or payload.get("digest") != status["digest"] or payload.get("head") != status["head"]:
            raise c.WorkflowError("Git 状态已变化，未更新验收关联；请刷新当前版本后重试。")
        if c.unfinished_git_operation(worktree):
            raise c.WorkflowError("存在未完成的 Git 操作，请先处理后再核实验收提交。")
        ancestry = c.run_command(["git", "merge-base", "--is-ancestor", old_commit, status["head"]], worktree)
        if ancestry.returncode:
            raise c.WorkflowError("当前 HEAD 不包含原关联提交，不能自动关联；请先核对任务分支与提交历史。")
        source = commit_check_recheck.source_signature(task)
        scope_inputs = {"title": task.get("title"),
                        "inputs": copy.deepcopy(blocker_recovery.latest_user_inputs(task, limit=40))}
        context = c.execution_recheck_context(task, status)
        try:
            fingerprints = commit_check_recheck.committed_fingerprints(task, context)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            raise c.WorkflowError("无法核实当前已提交版本：" + str(exc)) from exc
        receipt = {"kind": commit_check_recheck.KIND, "taskId": task_id, "at": c.now_iso(),
                   "basis": context, "sourceSignature": source, "fingerprints": fingerprints}
        task["execution"]["commitCheckRecheck"] = receipt
        require_implementation(c, task, for_device=True)
        c.require_knowledge_usage(task, "execution")
        message = c.command_ok(["git", "show", "-s", "--format=%s", status["head"]], worktree)
        with c.mutate_task(task_id) as live:
            if (live.get("activeJob") or live.get("archivedAt") or live.get("stage") != "verify"
                    or not enabled(live) or not (live.get("git") or {}).get("committed")
                    or live["git"].get("commitId") != old_commit
                    or required_platforms(live) != required_platforms(task)
                    or live.get("verification") != task.get("verification")
                    or {"title": live.get("title"), "inputs": blocker_recovery.latest_user_inputs(live, limit=40)} != scope_inputs
                    or commit_check_recheck.source_signature(live) != source):
                raise c.WorkflowError("核实期间任务状态或检查结果已变化，未更新验收关联。")
            latest = c.execution_recheck_context(live, c.git_status(worktree))
            if not blocker_recovery.same_recheck_basis({"baseline": context}, latest):
                raise c.WorkflowError("核实期间代码、Plan 或附件变化，未更新验收关联；请重新核实。")
            execution = live["execution"]
            if execution.get("commitCheckRecheck"):
                execution.setdefault("commitCheckRecheckHistory", []).append(copy.deepcopy(execution["commitCheckRecheck"]))
            execution["commitCheckRecheck"] = receipt
            for field, _, _, _ in c.BASELINE_CHECK_ASSESSORS:
                execution.pop(field, None)
                if task["execution"].get(field):
                    execution[field] = copy.deepcopy(task["execution"][field])
            execution["checkResults"] = copy.deepcopy(task["execution"]["checkResults"])
            live.setdefault("deviceAcceptance", {"runs": []}).setdefault("commitHistory", []).append(
                {"from": old_commit, "to": status["head"], "at": c.now_iso(), "source": "existing_commit_recheck"})
            live["git"] = {**c.decorate_git_status_for_task(live, status), "committed": True,
                           "commitId": status["head"], "message": message, "commitSource": "manual",
                           "confirmedAt": c.now_iso()}
            after_commit(live, c.now_iso())
            c.add_event(live, f"已核实并关联已有提交 {old_commit[:12]} → {status['head'][:12]}；"
                        "仅更新任务关联与维护检查证据，原失败、Review、文件归属及历史验收均保留；未提交 Git、未启动手机测试。")
    return c.get_task_copy(task_id)


def discover_devices(c, task_id: str) -> dict:
    import device_discovery
    task = c.get_task_copy(task_id)
    try:
        return device_discovery.list_devices(c, task)
    except (ValueError, RuntimeError) as exc:
        raise c.WorkflowError(str(exc)) from exc


def prepare_device(c, task_id: str, payload: dict) -> dict:
    """Read device metadata only; never create an Appium session or task run."""
    import device_discovery
    task = c.get_task_copy(task_id)
    if not enabled(task) or task.get("archivedAt"):
        raise c.WorkflowError("请在未归档的提交后真机验收任务中选择手机。")
    if payload.get("platform") not in required_platforms(task):
        raise c.WorkflowError("所选手机的平台不在本任务的验收范围内。")
    try:
        return device_discovery.prepare(c, task, payload)
    except (ValueError, RuntimeError) as exc:
        raise c.WorkflowError(str(exc)) from exc


def validate_request(c, task: dict, payload: dict) -> dict:
    require_startable(c, task, payload)
    import device_case_plan
    try:
        selected, targeted = device_case_plan.selection(task, payload)
    except ValueError as exc:
        raise c.WorkflowError(str(exc)) from exc
    import device_discovery
    try:
        backend = device_discovery.automation_backend(payload.get("automationBackend", "appium"))
        kind = device_discovery.normalize_device_kind(payload.get("deviceKind", "real"), payload.get("platform"))
    except ValueError as exc:
        raise c.WorkflowError(str(exc)) from exc
    if backend == "mobile_mcp" and payload.get("logSource") != "logviewer":
        raise c.WorkflowError("Mobile MCP 方式需要选择 LogViewer 采集日志，请在高级设置选择 LogViewer。")
    mode = payload.get("selectionMode", "manual")
    if not isinstance(mode, str) or mode not in {"manual", "connected"}:
        raise c.WorkflowError("设备选择方式无效，请刷新页面后重试。")
    observed = None
    if mode == "connected":
        if payload.get("platform") not in required_platforms(task):
            raise c.WorkflowError("所选手机的平台不在本任务的验收范围内。")
        try:
            # Re-read the physical device instead of trusting preview/client metadata.
            observed = device_discovery.prepare(c, task, payload)
        except (ValueError, RuntimeError) as exc:
            raise c.WorkflowError(str(exc)) from exc
    source = observed if observed is not None else payload
    if observed is not None and observed.get("automationBackend", "appium") != backend:
        raise c.WorkflowError("识别结果的设备操作方式与当前选择不一致，请重新识别手机。")
    if observed is not None and observed.get("deviceKind", "real") != kind:
        raise c.WorkflowError("识别结果的设备类型与当前选择不一致，请刷新设备列表；模拟器不能作为真机验收。")
    values = {"automationBackend": backend, "deviceKind": kind}
    for name in ("platform", "deviceId", "appId", "packageVersion") + (("appiumUrl",) if backend == "appium" else ()):
        value = source.get(name)
        if not isinstance(value, str) or not value.strip() or len(value) > 1200 or any(ord(ch) < 32 for ch in value):
            raise c.WorkflowError(f"请填写有效的 {name}。")
        values[name] = value.strip()
    if backend == "mobile_mcp":
        values["appiumUrl"] = "http://127.0.0.1:4723"  # Compatibility field; never contacted by this backend.
        try:
            device_discovery.require_mobile_mcp_available()
        except RuntimeError as exc:
            raise c.WorkflowError(str(exc)) from exc
    if values["platform"] not in PLATFORMS:
        raise c.WorkflowError("平台必须是 Android 或 iOS。")
    if values["platform"] not in required_platforms(task):
        raise c.WorkflowError("此平台不在本任务提交前选定的验收范围内。")
    if mode == "manual" and values["platform"] == "android":
        try:
            device_discovery.verify_device_kind("android", values["deviceId"], kind)
        except (ValueError, RuntimeError) as exc:
            raise c.WorkflowError(str(exc)) from exc
    link = payload.get("buildUrl", "")
    if not isinstance(link, str) or len(link) > 1200 or any(ord(ch) < 32 for ch in link):
        raise c.WorkflowError("测试包链接格式无效。")
    values["buildUrl"] = link.strip()
    if values["buildUrl"] or mode == "manual":
        try:
            parsed = urlparse(values["buildUrl"])
            parsed.port
        except ValueError as exc:
            raise c.WorkflowError("测试包链接格式无效。") from exc
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            raise c.WorkflowError("请填写不含账号密码的测试包或分发链接。")
    if mode == "manual" and payload.get("installedBuildConfirmed") is not True:
        raise c.WorkflowError("请先安装指定构建，并确认包版本及 Commit；此记录是人工确认，不是自动证明。")
    values.update({"selectionMode": mode, "buildIdentitySource": "device_observed" if observed is not None else "user_confirmed",
                   "packageCommitVerified": False})
    if observed is not None:
        values["installedApp"] = copy.deepcopy(observed.get("installedApp") or {})
        for key in ("deviceName", "deviceModel"):
            if observed.get(key):
                values[key] = observed[key]
    values["selectedCaseIndexes"] = selected
    # Explicit selection is a targeted run, even if every checkbox was selected.
    # Only the default whole-suite request can close task acceptance.
    values["caseScope"] = "subset" if targeted else "all"
    values["logSource"] = source.get("logSource", "appium")
    if not isinstance(values["logSource"], str) or values["logSource"] not in {"appium", "logviewer"}:
        raise c.WorkflowError("日志来源必须是 Appium 或 LogViewer。")
    if backend == "mobile_mcp" and values["logSource"] != "logviewer":
        raise c.WorkflowError("Mobile MCP 的识别结果未保留 LogViewer，未启动验收；请重新识别手机。")
    if values["logSource"] == "logviewer":
        from device_logviewer import validate_base_url
        try:
            values["logviewerUrl"] = validate_base_url(source.get("logviewerUrl"))
        except (ValueError, TypeError) as exc:
            raise c.WorkflowError("LogViewer 地址无效：" + str(exc)) from exc
    import device_automation
    config = {"automation_backend": backend, "device_kind": kind, "appium_url": values["appiumUrl"], "platform": values["platform"], "device_id": values["deviceId"],
              "app_id": values["appId"], "installed_app_confirmed": True}
    config["log_source"] = values["logSource"]
    if values.get("logviewerUrl"):
        config["logviewer_url"] = values["logviewerUrl"]
    if observed is not None:
        config["device_selection"] = {key: values[key] for key in
            ("automationBackend", "deviceKind", "platform", "deviceId", "appId", "packageVersion", "appiumUrl", "logSource", "logviewerUrl") if key in values}
    elif values["platform"] == "android":
        config["device_identity"] = {"platform": "android", "deviceId": values["deviceId"], "deviceKind": kind}
    try:
        device_automation.validate_config(config)
    except (ValueError, RuntimeError) as exc:
        raise c.WorkflowError(str(exc)) from exc
    return {**values, "config": config}


def start(c, task_id: str, payload: dict) -> dict:
    # Discovery can wait on USB; keep it outside the global task mutation lock.
    snapshot = c.get_task_copy(task_id)
    values = validate_request(c, snapshot, payload)
    with c.LOCK:
        task = c.get_task_copy(task_id)
        current_checks = require_startable(c, task, payload)
        if (case_digest(snapshot) != case_digest(task) or required_platforms(snapshot) != required_platforms(task)
                or device_case_platforms.matrix(snapshot) != device_case_platforms.matrix(task)):
            raise c.WorkflowError("识别手机期间测试用例或平台范围已变化，请刷新任务后重试。")
        run_id = uuid.uuid4().hex
        run = {key: value for key, value in values.items() if key != "config"}
        applicable = device_case_platforms.indexes(device_case_platforms.matrix(task), values["platform"])
        run["applicableCaseIndexes"] = applicable
        required_indexes = [i for i in c.required_manual_case_indexes(task) if i in applicable] or applicable
        run.update({"id": run_id, "commitId": task["git"]["commitId"], "caseDigest": case_digest(task),
            "status": "queued", "startedAt": c.now_iso(), "finishedAt": "",
            "cases": [{"index": i, "title": case.get("title", ""), "required": i in required_indexes,
                       "status": "not_applicable" if i not in applicable else "pending" if i in values["selectedCaseIndexes"] else "not_run",
                       "reason": "此用例不适用于本平台。" if i not in applicable else "" if i in values["selectedCaseIndexes"] else
                           ("待准备：" + "；".join(case["automation"]["missingPrerequisites"])
                            if (case.get("automation") or {}).get("missingPrerequisites") else "本轮未选择此用例，尚未测试。"),
                       "caseId": case.get("id", ""), "automation": copy.deepcopy(case.get("automation")),
                       "definition": copy.deepcopy(case),
                       "evidence": [], "steps": []} for i, case in enumerate(cases_for(task))]})
        with c.mutate_task(task_id) as live:
            if current_checks is not None:
                c.publish_check_projection(live, task)
            live.setdefault("deviceAcceptance", {"runs": []})["runs"].append(run)
            recompute(c, live, values["deviceKind"])
            if values["deviceKind"] == "real":
                live["deviceAcceptance"]["error"] = ""
            target_label = "模拟器测试（不计真机通过）" if values["deviceKind"] == "emulator" else "真机验收"
            c.add_event(live, f"准备 {values['platform']} {target_label}：本轮 {len(values['selectedCaseIndexes'])}/{len(cases_for(task))} 条；"
                        + ("已读取手机安装版本；当前 Commit 仅用于关联任务，未自动证明包的构建提交。"
                           if values["buildIdentitySource"] == "device_observed" else "构建身份由用户确认，逐条保存实际执行证据。")
                        + ("本次部分用例，尚非整套验收。" if values["caseScope"] == "subset" else ""))
        try:
            c.launch_job(task_id, "deviceAcceptance", lambda: run_job(c, task_id, run_id, values["config"], cases_for(task), values["selectedCaseIndexes"]))
        except Exception:
            with c.mutate_task(task_id) as live:
                live["deviceAcceptance"]["runs"][-1].update({"status": "error", "finishedAt": c.now_iso()})
                recompute(c, live, values["deviceKind"])
            raise
    return c.get_task_copy(task_id)


@contextlib.contextmanager
def device_lock(c, device_id: str):
    if c.fcntl is None:
        raise c.WorkflowError("当前主机不支持跨进程设备锁；请在 macOS 上运行双端真机验收。")
    root = c.RUNTIME_BASE / "_device-acceptance-locks"
    root.mkdir(parents=True, exist_ok=True)
    path = root / (hashlib.sha256(device_id.encode()).hexdigest() + ".lock")
    with path.open("a+") as handle:
        try:
            c.fcntl.flock(handle.fileno(), c.fcntl.LOCK_EX | c.fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise c.WorkflowError("这台手机已有任务正在验收，请等待结束后重试。") from exc
        try:
            yield
        finally:
            c.fcntl.flock(handle.fileno(), c.fcntl.LOCK_UN)


def run_job(c, task_id: str, run_id: str, config: dict, cases: list, case_indexes: list[int] | None = None) -> None:
    import device_automation
    import device_model
    root = c.task_dir(task_id) / "device-acceptance" / run_id
    root.mkdir(parents=True, exist_ok=True)
    selected = list(range(len(cases))) if case_indexes is None else list(case_indexes)
    def merge_row(run, row):
        if not isinstance(row, dict) or type(row.get("index")) is not int or not 0 <= row["index"] < len(selected):
            return
        index = selected[row["index"]]
        original = run["cases"][index]
        run["cases"][index] = {**copy.deepcopy(row), "index": index, "suiteIndex": row["index"],
                               "title": original["title"], "required": original["required"],
                               **{key: copy.deepcopy(original[key]) for key in ("caseId", "automation", "definition") if key in original}}
    def cancelled():
        return task_id in c.CANCEL_REQUESTED or c.SERVER_SHUTTING_DOWN.is_set()
    def update(event):
        with c.mutate_task(task_id) as live:
            run = next(item for item in live["deviceAcceptance"]["runs"] if item["id"] == run_id)
            run["status"] = "running"
            live["deviceAcceptance"]["emulatorStatus" if run.get("deviceKind", "real") == "emulator" else "status"] = "running"
            merge_row(run, event.get("case"))
    result = None
    error = ""
    log_cleanup_error = ""
    try:
        with device_lock(c, config["device_id"]):
            if cancelled():
                raise c.WorkflowError("用户已停止，未准备设备或日志会话。")
            if config.get("device_selection"):
                import device_discovery
                selection = config["device_selection"]
                observed = device_discovery.prepare(c, c.get_task_copy(task_id), selection)
                if any(observed.get(key) != selection.get(key) for key in ("platform", "deviceId", "appId", "packageVersion")):
                    raise c.WorkflowError("等待执行期间手机或已安装应用版本发生变化，请重新选择手机后开始验收。")
                if observed.get("automationBackend", "appium") != selection.get("automationBackend", "appium"):
                    raise c.WorkflowError("等待执行期间设备操作方式发生变化，请重新识别手机后开始验收。")
                if observed.get("deviceKind", "real") != selection.get("deviceKind", "real"):
                    raise c.WorkflowError("等待执行期间设备类型发生变化，请重新选择设备；模拟器不能作为真机验收。")
                if cancelled():
                    raise c.WorkflowError("用户已停止，未开始设备操作。")
            elif config.get("device_identity"):
                import device_discovery
                identity = config["device_identity"]
                device_discovery.verify_device_kind(identity["platform"], identity["deviceId"], identity["deviceKind"])
                if cancelled():
                    raise c.WorkflowError("用户已停止，未开始设备操作。")
            source = None
            try:
                if config.get("log_source") == "logviewer":
                    from device_logviewer import LogViewerSource
                    source = LogViewerSource(config["logviewer_url"], config["platform"], config["device_id"], config["app_id"])
                    metadata = source.prepare()
                    with c.mutate_task(task_id) as live:
                        run = next(item for item in live["deviceAcceptance"]["runs"] if item["id"] == run_id)
                        run["logCapture"] = copy.deepcopy(metadata)
                if cancelled():
                    raise c.WorkflowError("用户已停止，未开始设备操作。")
                decide = device_model.Decider(c, task_id, root)
                kwargs = {"log_source": source} if source is not None else {}
                result = device_automation.run_suite(config, [cases[i] for i in selected], root, decide, update, cancelled, **kwargs)
            finally:
                if source is not None:
                    try:
                        source.close()
                    except Exception as exc:
                        log_cleanup_error = c.safe_log(exc, 1200)
    except Exception as exc:
        error = c.safe_log(exc, 2400)
    finally:
        with c.mutate_task(task_id) as live:
            run = next(item for item in live["deviceAcceptance"]["runs"] if item["id"] == run_id)
            if result:
                run.update({key: copy.deepcopy(result[key]) for key in ("status", "reason") if key in result})
                if isinstance(result.get("timings"), dict):
                    run["timings"] = copy.deepcopy(result["timings"])
                for row in result.get("cases") or []:
                    merge_row(run, row)
                run["automaticStatus"] = result.get("status")
                if result.get("status") not in {"cancelled", "interrupted", "error"} and not result.get("fatal_error"):
                    required = [i for i in c.required_manual_case_indexes(live) if i in selected] or selected
                    if required and all(run["cases"][i].get("status") == "passed" for i in required):
                        run["status"] = "partial" if partial_run(run) else "passed"
            run["cleanupError"] = "; ".join(str(value) for value in ((result or {}).get("cleanup_error"), log_cleanup_error) if value)
            if run["cleanupError"]:
                run.update({"status": "blocked", "reason": "设备或日志会话未正常关闭：" + run["cleanupError"]})
            if cancelled() or error:
                run.update({"status": "cancelled" if cancelled() else "blocked", "reason": error or "用户已停止。"})
                for row in run["cases"]:
                    if row.get("status") in {"pending", "running"}:
                        row.update({"status": "blocked", "reason": run["reason"]})
            run["finishedAt"] = c.now_iso()
            recompute(c, live, run.get("deviceKind", "real"))
            target_label = "模拟器测试（不计真机通过）" if run.get("deviceKind", "real") == "emulator" else "真机验收"
            c.add_event(live, f"{run['platform']} {target_label}结束：{run['status']}。" + (" " + error if error else ""),
                        "ok" if run["status"] == "passed" else "warning")


def review(c, task_id: str, payload: dict) -> dict:
    note = str(payload.get("note") or "").strip()
    if not note or len(note) > 8000 or payload.get("decision") not in {"passed", "failed"}:
        raise c.WorkflowError("复核需选择通过或失败，并填写实际操作、结果与证据依据。")
    with c.mutate_task(task_id) as task:
        c.require_current_director_decision(task)
        if not enabled(task) or task.get("activeJob") or task.get("archivedAt") or not (task.get("git") or {}).get("committed"):
            raise c.WorkflowError("当前任务不能复核真机验收结果。")
        run = current_run(task, payload.get("runId"))
        if not run or not run.get("finishedAt") or run.get("status") in ACTIVE | {"cancelled", "interrupted", "error"} or run.get("cleanupError"):
            raise c.WorkflowError("只能复核当前 Commit 和当前用例版本的最新已结束测试轮次。")
        index = payload.get("caseIndex")
        if type(index) is not int or not 0 <= index < len(run.get("cases", [])):
            raise c.WorkflowError("复核用例无效。")
        row = run["cases"][index]
        if run.get("selectedCaseIndexes") is not None and index not in run["selectedCaseIndexes"]:
            raise c.WorkflowError("本轮未选择此用例，必须实际执行后才能复核。")
        if row.get("status") not in {"failed", "blocked", "needs_review"}:
            raise c.WorkflowError("只能复核失败、受阻或无法判断的异常用例。")
        # A failed environment/connection has no case observation to review.
        if not _screenshot_entries(row):
            raise c.WorkflowError("这条用例没有采集到设备证据，请先重新执行，不能直接改为通过。")
        if payload["decision"] == "passed" and not has_review_screenshot(c, task_id, run, row):
            raise c.WorkflowError("当前轮次没有可读取的该用例截图，请重新执行用例后再复核通过。")
        row.setdefault("reviewHistory", []).append({"decision": payload["decision"], "note": note,
            "at": c.now_iso(), "automaticStatus": row.get("automaticStatus", row["status"])})
        row.setdefault("automaticStatus", row["status"])
        row["review"] = row["reviewHistory"][-1]
        row["status"] = payload["decision"]
        row["reason"] = note
        selected = run.get("selectedCaseIndexes", list(range(len(run["cases"]))))
        required = [i for i in c.required_manual_case_indexes(task) if i in selected] or selected
        run["status"] = ("partial" if partial_run(run) else "passed") if all(run["cases"][i].get("status") == "passed" for i in required) else "needs_review"
        recompute(c, task, run.get("deviceKind", "real"))
        label = "模拟器" if run.get("deviceKind", "real") == "emulator" else "真机"
        c.add_event(task, f"已复核 {run['platform']} {label}用例 {index + 1}：{payload['decision']}。")
    return c.get_task_copy(task_id)


def recover(task: dict, now: str) -> None:
    if not enabled(task):
        return
    for run in (task.get("deviceAcceptance") or {}).get("runs", []):
        if run.get("status") in ACTIVE:
            run.update({"status": "interrupted", "finishedAt": now, "reason": "服务重启中断了本轮；请重新执行，未推断通过。"})
            for row in run.get("cases", []):
                if row.get("status") in {"pending", "running"}:
                    row.update({"status": "blocked", "reason": run["reason"]})
            if run.get("deviceKind", "real") == "emulator":
                task["deviceAcceptance"]["emulatorStatus"] = "needs_review"
            else:
                task.setdefault("verification", {})["approved"] = False
                task["deviceAcceptance"]["status"] = "needs_review"


def _run_artifact_file(c, task_id: str, run_id: str, stored_path: str) -> tuple[Path, Path] | None:
    if (not isinstance(run_id, str) or not run_id or run_id in {".", ".."} or Path(run_id).name != run_id
            or not isinstance(stored_path, str) or not stored_path):
        return None
    try:
        root = c.task_dir(task_id).resolve() / "device-acceptance" / run_id
        if root.resolve() != root:
            return None
        target = (root / stored_path).resolve()
        relative = target.relative_to(root)
        if target.suffix in {".png", ".txt", ".log"} and target.is_file():
            return target, relative
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def _screenshot_entries(row: dict) -> list[dict]:
    evidence = row.get("evidence")
    if not isinstance(evidence, list):
        return []
    return [item for item in evidence if isinstance(item, dict) and item.get("type") == "screenshot"]


def has_review_screenshot(c, task_id: str, run: dict, row: dict) -> bool:
    suite_index = row.get("suiteIndex", row.get("index"))
    for item in _screenshot_entries(row):
        artifact = _run_artifact_file(c, task_id, run.get("id"), item.get("path"))
        if not artifact:
            continue
        path, relative = artifact
        if path.suffix != ".png" or Path(item["path"]).suffix != ".png":
            continue
        # Subset runs write the runner's local case number. Older receipts can
        # name an image in the run root directly.
        if (re.fullmatch(r"case-\d+", relative.parts[0])
                and (type(suite_index) is not int or relative.parts[0] != f"case-{suite_index + 1:03d}")):
            continue
        try:
            with path.open("rb") as stream:
                header = stream.read(24)
                length = stream.seek(0, 2)
                if length < 45:
                    continue
                stream.seek(-8, 2)
                end = stream.read(8)
            # Match the PNG signature, dimensions and end marker required by
            # both device capture backends.
            if (header[:8] == b"\x89PNG\r\n\x1a\n" and header[12:16] == b"IHDR" and end[:4] == b"IEND"
                    and 1 <= int.from_bytes(header[16:20], "big") <= 16000
                    and 1 <= int.from_bytes(header[20:24], "big") <= 16000):
                return True
        except OSError:
            continue
    return False


def artifact_path(c, task_id: str, run_id: str, relative: str) -> Path:
    task = c.get_task_state_copy(task_id)
    if not any(run.get("id") == run_id for run in (task.get("deviceAcceptance") or {}).get("runs", [])):
        raise c.WorkflowError("验收轮次不存在。")
    artifact = _run_artifact_file(c, task_id, run_id, relative)
    if not artifact:
        raise c.WorkflowError("验收证据不存在或路径无效。")
    return artifact[0]


def decorate(c, task: dict) -> None:
    if enabled(task):
        state = task.setdefault("deviceAcceptance", {"status": "waiting_commit", "runs": []})
        scopes = device_case_platforms.matrix(task)
        state.update({"currentCaseDigest": case_digest(task), "requiredPlatforms": required_platforms(task),
                      "casePlatforms": [list(scope) for scope in scopes]})
        if state.get("casePlan"):
            import device_case_plan
            state["currentDefinitionsDigest"] = device_case_plan.digest(cases_for(task))
            state["casePlan"]["maintenanceRecheckRequired"] = device_case_plan.maintenance_recheck_required(task)
    for run in (task.get("deviceAcceptance") or {}).get("runs", []):
        run.setdefault("deviceKind", "real")
        root = (c.task_dir(task["id"]) / "device-acceptance" / run["id"]).resolve()
        for row in run.get("cases", []):
            for evidence in row.get("evidence", []):
                if not isinstance(evidence, dict) or not isinstance(evidence.get("path"), str) or not evidence["path"]:
                    continue
                try:
                    path = (root / evidence["path"]).resolve()
                except (OSError, RuntimeError, ValueError):
                    continue
                if path.is_relative_to(root) and path.suffix in {".png", ".txt", ".log"}:
                    evidence["url"] = f"/api/tasks/{task['id']}/device-acceptance/artifacts/{run['id']}/{quote(str(path.relative_to(root)), safe='/')}"
