"""Reopen only the task whose published product answers changed."""

import copy
import hashlib
import json
import tempfile
import uuid
from pathlib import Path

import approved_plan
import commit_handoff
import manual_continuation
import task_rules


def meaning(answers):
    """Ignore presentation, option order, report revision and scheduling choices."""
    return sorted({(row.get("scenario", ""), row.get("question", ""), row.get("answer", ""),
                    row.get("consequence", ""), row.get("choice") == "defer")
                   if isinstance(row, dict) else ("", "", str(row), "", False) for row in answers})


def changed(previous, current):
    return meaning(previous.get("decisions") or []) != meaning(current.get("decisions") or [])


def has_work(task):
    return (task.get("stage") != "discuss" or bool((task.get("discussion") or {}).get("result"))
            or bool((task.get("plan") or {}).get("approved")))


def draft_name(task, stem):
    count = len(task.get("directorDecisionHistory") or [])
    return f"{stem}-revision-{count}.md" if count else stem + ".md"


def archive(c, task):
    if task.get("directorDecisionSnapshot"):
        return
    previous = task["directorDecisionPending"]
    body = {key: task[key] for key in (
        "stage", "worktree", "discussion", "plan", "execution", "verification", "git", "bugfix", "ruleContract",
        "commitAuthorization", "manualContinuation", "deviceAcceptance", "reviewedExternalRegistration") if key in task}
    body.update(priorGuidance=previous, newGuidance=task["directorGuidance"])
    data = json.dumps(body, ensure_ascii=False, sort_keys=True).encode()
    directory = c.task_dir(task["id"]) / "director-decision-history"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (hashlib.sha256(data).hexdigest() + ".json")
    if path.is_symlink() or directory.is_symlink() or path.exists() and path.read_bytes() != data:
        raise c.WorkflowError("业务决定变更快照位置或内容异常，请核对任务记录。")
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
            tmp = Path(stream.name)
            try:
                stream.write(data)
                stream.flush()
                tmp.replace(path)
            finally:
                tmp.unlink(missing_ok=True)
    task.setdefault("directorDecisionHistory", []).append({
        "at": c.now_iso(), "stage": task["stage"], "path": str(path),
        "decisionRunId": (task.get("directorGuidance") or {}).get("decisionRunId", "")})
    task["directorDecisionSnapshot"] = str(path)


def reopen(c, task):
    """Prepare a fresh clarification on the same checkout, retaining the superseded delivery."""
    checkout = task["worktree"]
    git = task.get("git") or {}
    commit = git.get("commitId") if git.get("committed") else ""
    if git.get("committed"):
        c.validate_director_commit(commit)
    existing = checkout.get("imported") or checkout.get("status") == "ready" or Path(checkout["path"]).exists()
    if existing:
        info = c.validate_existing_worktree(checkout["path"], checkout["branch"])
        c.require_director_checkout_base(checkout, info["head"])
        if commit and c.run_command(["git", "merge-base", "--is-ancestor", commit, info["head"]], c.REPO_ROOT).returncode:
            raise c.WorkflowError("业务决定已更新，请恢复包含原交付提交的任务工作树后重新核对。")
        # The normal Plan preview and binding use the existing-checkout path,
        # including for a checkout originally created by this task.
        checkout.update(imported=True, status="ready")

    execution = task.get("execution") or {}
    verification = task.get("verification") or {}
    archive(c, task)
    manual_continuation.revoke_pending(c, task)
    task.pop("commitAuthorization", None)
    task.pop("reviewedExternalRegistration", None)
    # A delivered SHA remains the minimum base for the amendment, including
    # legacy tasks first dispatched from a floating version branch.
    if commit:
        checkout.update(base=commit)
        if not checkout.get("dispatchCommit"):
            checkout["dispatchCommit"] = commit
        checkout.pop("preparedCommit", None)
    fresh_execution = {"status": "idle", "phase": "idle", "threadId": None, "review": None,
                       "result": None, "logs": [], "error": "", "taskChangedFiles": []}
    if not commit:
        # Existing uncommitted task changes keep their original ownership evidence.
        for key, value in execution.items():
            if key.startswith(("writeOwnership", "taskChanged", "taskMixed", "taskUnattributed")):
                fresh_execution[key] = value
    task.update(stage="discuss", maxStageIndex=c.STAGE_INDEX["discuss"], execution=fresh_execution,
                verification={"approved": False, "checks": [], "note": "", "revision": int(verification.get("revision") or 0) + 1},
                git={"committed": False, "commitId": "", "entries": [], "digest": ""},
                bugfix={"status": "idle", "description": "", "history": []})
    if "deviceAcceptance" in task:
        task["deviceAcceptance"].update(status="waiting_commit", error="")
    task["plan"] = {"status": "idle", "approved": False, "result": None, "markdown": "", "draftPath": "",
                    "finalPath": "", "htmlPath": "", "htmlUrl": "", "logs": [], "error": ""}
    if existing and (task.get("intake") or {}).get("mode") == "existing_plan":
        prior = Path(task["paths"]["planRelative"])
        sequence = len(task["directorDecisionHistory"])
        task["paths"]["planRelative"] = str(prior.with_name(f"{prior.stem}-revision-{sequence}{prior.suffix}"))
    old_discussion = task.get("discussion") or {}
    task["discussion"] = {"status": "queued", "threadId": None, "result": None, "error": "",
                          "messages": old_discussion.get("messages") or [], "logs": []}
    for key in ("discussion", "execution", "review"):
        (task.get("sessions") or {}).pop(key, None)
    task.pop("directorDecisionPending")
    task.pop("directorDecisionSnapshot", None)
    task.pop("directorDecisionImpact", None)
    c.add_event(task, "业务决定已更新，原方案、审查和验收已存入决定变更记录。按最新答案重新澄清并核对受影响的规则。", "warning")


JOB = "directorDecisionImpact"
DELIVERY_WAIT = "业务决定已变更，请在原任务核对现有成果并确认是否重新澄清。"


def needs_delivery_notice(task, guidance):
    return changed(task.get("directorGuidance") or {}, guidance) or (
        "directorDecisionPending" in task and not task.get(JOB))


def _delivery_notice(task, head):
    answers = [item.get("answer") for item in task["directorGuidance"].get("decisions") or []
               if isinstance(item, dict) and item.get("answer")]
    message = "、".join(map(str, answers))[:360] or "此前的业务决定已撤回"
    checkout = head[:12] if head else "尚待核对的工作树"
    return {"status": "interrupted", "id": str(uuid.uuid4()), "deliveryHold": True, "head": head,
            "error": f"最新决定为“{message}”。任务已暂停。确认后将保留原记录与工作树，"
                     f"以 {checkout} 为起点重新澄清并恢复托管。已有提交仍须审查和验收。"}


def notify_delivery(c, task_id, key, guidance, authorized):
    """A new vote cannot reset work held for owner review. Present an explicit choice."""
    task = c.get_task_state_copy(task_id)
    if (task.get("directorRequirementId") not in {None, "", key} or task.get("archivedAt")
            or c.task_has_active_work(task) or c.manual_completion_active(task)
            or not needs_delivery_notice(task, guidance)):
        raise c.WorkflowError("任务状态已变化，请重新核对业务决定。")
    updated = copy.deepcopy(task)
    updated.setdefault("directorDecisionPending", updated.get("directorGuidance") or {})
    updated["directorGuidance"] = copy.deepcopy(guidance)
    tree = task["worktree"]
    head = c.validate_existing_worktree(tree["path"], tree["branch"])["head"]
    updated[JOB] = _delivery_notice(updated, head)
    with c.mutate_task(task_id) as live:
        if live != task or not authorized():
            raise c.WorkflowError("托管或交付依据已变化，尚未调整任务。")
        archive(c, updated)
        updated.pop("commitAuthorization", None)
        manual_continuation.revoke_pending(c, updated)
        live.clear()
        live.update(updated)
        c.add_event(live, DELIVERY_WAIT, "warning")


def _confirm_delivery(c, task, record):
    """The existing retry button is the only transition out of this held vote."""
    key = task["id"]
    candidate = copy.deepcopy(task)
    tree = candidate["worktree"]
    head = c.validate_existing_worktree(tree["path"], tree["branch"])["head"]
    if c.checkout_execution_owner(task):
        raise c.WorkflowError("任务工作树仍在使用，请等待执行结束。")
    if head != record.get("head"):
        with c.mutate_task(key) as live:
            if live != task:
                raise c.WorkflowError("任务已变化，请刷新后再核对。")
            live[JOB] = _delivery_notice(task, head)
            live[JOB]["error"] = "任务提交已变化，本次未恢复。" + live[JOB]["error"]
        return c.get_task_snapshot(key)
    if not c.require_current_director_decision({k: v for k, v in task.items() if k != "directorDecisionPending"}):
        raise c.WorkflowError("原任务尚未启用托管，请先核对版本和关联。")
    reopen(c, candidate)
    if c.validate_existing_worktree(tree["path"], tree["branch"])["head"] != head:
        raise c.WorkflowError("核对期间任务提交已变化，未恢复托管。")
    # The user reviewed this exact starting point. Never infer a registered
    # submission or an acceptance result from the reopened checkout.
    tree["preparedCommit"] = head
    with c.mutate_task(key) as live:
        if live != task or c.task_has_active_work(live) or not c.require_current_director_decision(candidate):
            raise c.WorkflowError("任务或业务决定已变化，请刷新后重新核对。")
        live.clear()
        live.update(candidate)
    return c.get_task_snapshot(key)


def control(c, task_id, action, run_id):
    with c.LOCK:
        task = c.get_task_state_copy(task_id)
        record = task.get(JOB) or {}
        c.ensure_task_open(task)
        if not run_id or record.get("id") != run_id or "directorDecisionPending" not in task or task.get("archivedAt"):
            raise c.WorkflowError("业务决定复核已变化，请刷新任务后继续。")
        if action == "stop" and task.get("activeJob") == JOB:
            return c.cancel_task(task_id)
        if (action != "retry" or task.get("activeJob")
                or not (record.get("userPaused") or record.get("status") in {"error", "interrupted", "partial"})):
            raise c.WorkflowError("当前业务决定复核没有可重试的中断。")
        if not record.get("deliveryHold"):
            with c.mutate_task(task_id) as live:
                live.pop(JOB, None)
                c.add_event(live, "已请求总监在托管队列下次推进时重新核对业务决定。")
            return c.get_task_snapshot(task_id)
    return _confirm_delivery(c, task, record)


def _changes(task):
    before = set(meaning(task["directorDecisionPending"].get("decisions") or []))
    after = set(meaning(task["directorGuidance"].get("decisions") or []))
    return [{"before": list(value)} for value in sorted(before - after)] + [
        {"after": list(value)} for value in sorted(after - before)]


def eligible(c, task):
    execution = task.get("execution") or {}
    git = task.get("git") or {}
    return (task.get("stage") in {"verify", "commit", "bugfix"}
            and not any(isinstance(row, dict) and row.get("choice") == "defer"
                        for row in task["directorGuidance"].get("decisions") or [])
            and (task.get("worktree") or {}).get("status") == "ready"
            and (task.get("bugfix") or {}).get("status") in {"idle", "complete"}
            and (task.get("deviceAcceptance") or {}).get("status") not in {"failed", "running", "queued"}
            and git.get("commitSource") != "reviewed_external" and not execution.get("commitBusinessRecheck")
            and approved_plan.context(task)["status"] == "approved_saved_body"
            and task_rules.current_digest(task) and not task_rules.validate_binding(task)
            and not c.current_review_binding(task) and not c.task_plan_blocking_issues(task)
            and any(case.get("rule_ids") for case in (execution.get("result") or {}).get("manual_cases") or []
                    if isinstance(case, dict))
            and bool(c.required_manual_case_indexes(task)) and execution.get("reviewStatus") == "complete"
            and bool(execution.get("taskChangedFiles")) and not (execution.get("review") or {}).get("findings")
            and not c.blocking_verification_checks(copy.deepcopy(task), execution.get("result") or {}))


def _basis(c, task):
    execution = task["execution"]
    root = Path(task["worktree"]["path"])
    tree = c.planning_code_context(task)
    status = c.git_status(root)
    committed = (task.get("git") or {}).get("commitId")
    if committed:
        if tree.get("head") != committed or status["entries"]:
            return None
    elif execution.get("reviewInputDigest") != status["digest"]:
        return None
    return [tree, status["digest"], committed, task["stage"], approved_plan.context(task).get("sha256"),
            task_rules.current_digest(task), c.commit_business_recheck.requirement_revision(c, task),
            task.get("acceptanceMode"), task.get("acceptancePlatforms"), execution.get("review"),
            execution.get("result"), task.get("verification"), _changes(task), task["directorGuidance"]]


def review_schema(schema, task):
    if task.get("activeJob") != JOB or "verdict" not in schema.get("properties", {}):
        return schema
    props = {"change": {"type": "integer", "minimum": 0}, "case_index": {"type": "integer", "minimum": 0},
             "rule_id": {"type": "string"}, "plan_quote": {"type": "string", "minLength": 8},
             "file": {"type": "string"}, "line": {"type": "integer", "minimum": 1},
             "source_quote": {"type": "string", "minLength": 6},
             "acceptance_step": {"type": "string", "minLength": 8, "maxLength": 2000}}
    field = {"type": "array", "maxItems": 200, "items": {"type": "object", "properties": props,
             "required": list(props), "additionalProperties": False}}
    return {**schema, "properties": {**schema["properties"], "decision_impacts": field},
            "required": [*schema.get("required", []), "decision_impacts"]}


def _covered(c, task, report):
    entries = report.get("decision_impacts") or []
    required = set(c.required_manual_case_indexes(task))
    cases = task["execution"]["result"]["manual_cases"]
    plan = approved_plan.context(task)["body"]
    rules = {rule for check in task_rules.view(task)["checks"] if check["required"] and check["phase"] == "acceptance"
             for rule in check["rule_ids"]}
    root = Path(task["worktree"]["path"]).resolve()
    allowed = set(task["execution"]["taskChangedFiles"])
    covered = set()
    if (report.get("verdict") != "pass" or report.get("findings") or report.get("verification_gaps")
            or (report.get("challenge") or {}).get("limitations") or c.current_review_binding(task, report)):
        return False
    for item in entries:
        index, path = item["case_index"], item["file"]
        plan_quote = item["plan_quote"].strip()
        source_quote = item["source_quote"].strip()
        if (type(item["change"]) is not int or type(index) is not int or not 0 <= index < len(cases) or index not in required
                or not isinstance(cases[index], dict) or not isinstance(cases[index].get("steps"), list)
                or item["rule_id"] not in rules.intersection(cases[index].get("rule_ids") or [])
                or len(plan_quote) < 8 or plan_quote not in plan or path not in allowed
                or len(source_quote) < 6 or len(item["acceptance_step"].strip()) < 8):
            return False
        source = (root / path).resolve()
        if not source.is_relative_to(root) or not source.is_file() or source.stat().st_size > 4_000_000:
            return False
        try:
            lines = source.read_text().splitlines()
        except UnicodeError:
            return False
        if type(item["line"]) is not int or not 1 <= item["line"] <= len(lines) or source_quote not in lines[item["line"] - 1]:
            return False
        covered.add(item["change"])
    return bool(covered) and covered == set(range(len(_changes(task))))


def review(c, task_id):
    task = c.get_task_state_copy(task_id)
    before = _basis(c, task)
    report = {}
    if before:
        c.add_job_log(task_id, JOB, "已核对候选工作树和批准方案，开始独立核对变更决定的影响。")
        instruction = ("版本业务决定有变化。独立核对下面每项增加/撤回对批准方案、代码和验收条件的影响。"
            "仅当原批准范围与期望仍有效、当前源码已满足新决定、现有必测用例加上具体操作或取证步骤即可验收时，"
            "在 decision_impacts 按 change 的零基序号逐项绑定规则、必测用例索引、批准正文原文及交付源码的精确行和原文。"
            "给出能直接执行的验收步骤。仅使用原用例覆盖的人群、平台及场景，保留旧要求。"
            "若有新范围、实现变化、产品待定、需要不同用例或证据不足，让 decision_impacts 为空并在报告说明；"
            "本轮不执行人工或真机验收。变更和现有用例如下。\n" + json.dumps(
            {"changes": _changes(task), "cases": task["execution"]["result"]["manual_cases"]}, ensure_ascii=False))
        report = c.run_review(task_id, changed_files=task["execution"]["taskChangedFiles"],
                              acceptance_feedback=instruction, committed_head=(task.get("git") or {}).get("commitId") or "")
    current = c.get_task_state_copy(task_id)
    applicable = (before and before == _basis(c, current) and not current.get("archivedAt")
                  and not c.manual_completion_active(current) and _covered(c, current, report))
    with c.mutate_task(task_id) as live:
        if live != current or c.SERVER_SHUTTING_DOWN.is_set() or task_id in c.CANCEL_REQUESTED:
            raise c.WorkflowError("业务决定复核期间任务已变化，旧审查不作为当前依据。")
        live[JOB].update(status="complete", route="acceptance" if applicable else "clarification",
                         summary=report.get("summary") or "需按变更决定重新澄清。")
        if not applicable:
            c.add_event(live, "当前证据不足以沿用原方案及实现，将按最新业务决定重新澄清。", "warning")
            return
        archive(c, live)
        execution = live["execution"]
        execution["review"] = report
        for item in report["decision_impacts"]:
            steps = execution["result"]["manual_cases"][item["case_index"]]["steps"]
            if item["acceptance_step"] not in steps:
                steps.append(item["acceptance_step"])
        old = live["verification"]
        affected = {item["case_index"] for item in report["decision_impacts"]}
        checks = [bool(value) and index not in affected for index, value in enumerate(old.get("checks") or [])]
        live["verification"] = {"approved": False, "checks": checks, "revision": int(old.get("revision") or 0) + 1, "note": ""}
        live["stage"] = ("commit" if live.get("acceptanceMode") == "device_after_commit"
                         and not live["git"].get("committed") else "verify")
        if "deviceAcceptance" in live:
            live["deviceAcceptance"].update(status="waiting_build" if live["git"].get("committed") else "waiting_commit", error="")
        live.pop("directorDecisionPending")
        live.pop("directorDecisionSnapshot", None)
        live.pop("commitAuthorization", None)
        if not live["git"].get("committed"):
            # Bind the new independent Review and its final, amended cases to
            # the same working bytes. A future authorization must use this proof.
            root = Path(live["worktree"]["path"])
            live["reviewedCommitCandidate"] = commit_handoff.capture(
                live, c.git_status(root), c.worktree_change_snapshot(root),
                c.commit_business_recheck.requirement_revision(c, live))
        c.add_event(live, "独立审查已核实原方案和实现覆盖最新决定，保留实施检查并按补充的必测步骤重新验收。", "info")
