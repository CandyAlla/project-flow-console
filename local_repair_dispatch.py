"""Explicitly repair classified local work while retaining external decisions."""
from __future__ import annotations

import copy
import hashlib
import json
import re

import approved_plan
import blocker_recovery
import commit_business_recheck
import director_check_recovery
import recovery_issue_identity
import task_rules


_SUBJECT = r"(?:系统(?:自动)?(?:交(?:原)?实施者)?|控制台(?:维护者)?|总监|原实施者|实施者)"
_ROUND = r"在(?:原|本|当前)(?:实施|返修)轮"
_OBJECT = r"[^，,。；;\n]{1,80}?"
_REPAIR = re.compile(
    # Only the leading affirmative instruction grants work. A later mention
    # of a repair can instead be a prerequisite for a read-only Review.
    r"\A\s*(?:" + _SUBJECT + r"\s*)?(?:" + _ROUND + r"\s*)?(?:先)?"
    r"(?:修复|修正|修改|补齐|应用.{0,12}补丁|实现|\b(?:fix|repair|correct|implement|patch|modify)\b)"
    # Other concrete write verbs require an owner and implementation context.
    # A continuation names its existing repair scope instead of a new round.
    r"|\A\s*" + _SUBJECT + r"\s*(?:接续" + _OBJECT + r"(?:局部)?返修(?!后的|的)"
    r"|" + _ROUND + r"\s*"
    r"(?:按(?:当前|现有|原|已批准)(?:接口|方案|范围)\s*)?"
    r"(?:接入" + _OBJECT + r"|完成" + _OBJECT + r"返修(?!后的|的)"
    r"|(?:为" + _OBJECT + r")?补记" + _OBJECT
    + r"|把" + _OBJECT + r"(?:一起|一并)保存))", re.I)
_DEPENDENCY = re.compile(
    r"(?:等待|等候|待取得|先取得|待.{0,12}(?:确认|决定|批准))"
    r"|(?:产品|策划|权限|设备|外部|其他|其余).{0,24}(?:通过后|解决后|确认后|决定后|(?:批准|就绪|提供|取得|完成)(?:之)?后)"
    r"|(?:产品决定|策划确认|权限批准|设备验收|外部(?:资料|输入|证据|决定)|其他(?:问题|任务)|其余(?:阻塞|问题)).{0,12}之后"
    r"|\b(?:await|waiting|after (?:approval|confirmation|decision)|depends? on)\b", re.I)
_COMPLETED = re.compile(
    r"\A\s*(?:" + _SUBJECT + r"\s*)?(?:" + _ROUND + r"\s*)?"
    r"(?:修复|修正|修改|补齐|实现)(?:已|已经)(?:完成|落实|通过)", re.I)
_READONLY = re.compile(
    r"(?:禁止|不得|不要|不能|不允许|无需|不用|不必|暂不)[^，,。；;\n]{0,16}"
    r"(?:修改|修复|改动|写入|接入|实施|补记|接续)|(?:不|不再)补记"
    r"|\bdo not (?:modify|repair|write)\b", re.I)
_REVIEW_DEPENDENCY = re.compile(
    r"(?:必须|需要|仍需|须|等待|待|先)(?:先)?\s*(?:独立\s*)?(?:Review|审查)\s*(?:通过|完成)"
    r"|\b(?:await|after|requires?)(?:ing)? (?:an? )?(?:independent )?review (?:approval|completion)\b", re.I)
_OBSERVATION = re.compile(
    r"\A\s*(?:" + _SUBJECT + r"\s*)?(?:" + _ROUND + r"\s*)?(?:先)?"
    r"(?:只读|核对|核实|确认|检查|复测|验证|安排.*(?:审查|Review)|收集|记录(?:检查|审查|证据))"
    r"|(?:返修|修复)(?:后)?的(?:独立\s*)?(?:审查|Review)"
    r"|\A\s*(?:review|verify|retest|inspect|check|collect evidence)\b", re.I)
_EXTERNAL_ACTION = re.compile(
    r"\A\s*(?:" + _SUBJECT + r"\s*)?(?:先|请)?(?:编译|打包|部署|发布|运行\s*Unity|"
    r"(?:在|使用|用)?[^，,。；;\n]{0,16}(?:真机|设备|真实旧包|人工验收)|"
    r"(?:取得|提供|补充|确认|决定)[^，,。；;\n]{0,12}(?:产品|规则|权限|外部资料|收件能力))"
    r"|\b(?:run Unity|compile|deploy|publish|device testing|manual acceptance)\b", re.I)
_EXPLICIT_LIMITATION = re.compile(
    r"(?:需要|须|必须|尚需|仍需)[^，,。；;\n]{0,18}(?:外部|产品|权限|设备|人工)[^，,。；;\n]{0,18}(?:批准|授权|决定|提供|取得|验收)"
    r"|(?:尚未|没有|缺少|缺乏)[^，,。；;\n]{0,12}(?:权限|授权|产品决定|外部资料)"
    r"|(?:仅|只|仍|尚)(?:缺|待|需)[^，,。；;\n]{0,24}(?:Review|审查|复测|验收|验证证据|执行证据|审查回执|检查回执)"
    r"|(?:仅|只)(?:缺|待|需)(?:补齐|补充|收集)?(?:证据|回执)"
    r"|(?:本地|业务|代码)(?:实现|修复)?已(?:经)?完成"
    r"|\b(?:requires?|needs?) (?:external |product )?(?:permission|approval|input)\b"
    r"|\b(?:only|solely) (?:missing|needs?|awaiting) (?:review|evidence|receipt|verification)\b", re.I)


def _action_veto(issue):
    action = str(issue.get("next_action") or "")
    readonly_primary = bool(re.search(r"只读|\bread[- ]only\b", re.split(r"[，,。；;\n]", action, maxsplit=1)[0], re.I))
    deferred_review = any(director_check_recovery.requests_review_now({"next_action": tail})
                          for tail in re.split(r"后[，,]?\s*", action)[1:])
    return bool(_COMPLETED.search(action) or readonly_primary or _READONLY.search(action)
                or deferred_review
                or any(_DEPENDENCY.search(str(issue.get(key) or ""))
                            or _REVIEW_DEPENDENCY.search(str(issue.get(key) or ""))
                                                 for key in ("finding", "next_action"))
                or director_check_recovery.review_prerequisite(issue)
                or director_check_recovery.requests_review_now(issue))


def repair_action(issue):
    return bool(_REPAIR.search(str(issue.get("next_action") or "")) and not _action_veto(issue))


def _report(task):
    """A read-only option; the controller must revalidate its current file basis."""
    execution = task.get("execution") or {}
    recheck = execution.get("blockerRecheck") or {}
    run = recheck.get("run") or {}
    if (task.get("stage") != "execute" or not (task.get("plan") or {}).get("approved")
            or (task.get("worktree") or {}).get("status") != "ready"
            or task.get("archivedAt") or task.get("activeJob")
            or task.get("jobState") in {"queued", "running"}
            or (task.get("verification") or {}).get("approved") or (task.get("git") or {}).get("committed")
            or execution.get("mode", "standard") != "standard"
            or execution.get("status") not in {"needs_attention", "interrupted", "error", "partial"}
            or recheck.get("status") != "complete" or recheck.get("consumedAt")
            or run.get("sessionSlot") != "blockerRecheck" or not run.get("runId") or not run.get("finishedAt")
            or not recheck.get("acceptedResultFingerprint") or task_rules.validate_binding(task)):
        return None
    phase = execution.get("phase")
    if phase != "implementation":
        reviews = execution.get("evidenceReviewRuns") or []
        latest = reviews[-1] if reviews else {}
        automatic = execution.get("automaticRecovery") or {}
        if (phase != "stopping" or execution.get("cancelledFromPhase") != "review"
                or latest.get("status") != "interrupted"
                or latest.get("taskId") != task.get("id")
                or not automatic.get("generation") or latest.get("generation") != automatic.get("generation")
                or latest.get("resultFingerprint") != recheck.get("acceptedResultFingerprint")
                or automatic.get("status") != "paused" or automatic.get("enabled") is not False
                or not blocker_recovery.same_recheck_basis(recheck, (latest.get("candidate") or {}).get("context") or {})):
            return None
    result = recheck.get("result") or {}
    report = recheck.get("reportedResult") or {}
    try:
        for value in (result, report):
            blocker_recovery.validate_recheck_result(value, recheck.get("blockers") or [],
                expected_rule_contract_digest=task_rules.current_digest(task))
    except ValueError:
        return None
    reported = {item["id"]: item for item in report["checks"]}
    opens = [item for item in result["checks"] if item["status"] == "open"]
    if not opens:
        return None  # Ordinary all-local repair already has its own route.
    return recheck, result, reported, opens


def scope(task):
    report = _report(task)
    if not report:
        return None
    recheck, result, reported, opens = report
    selected = []
    for item in result["checks"]:
        original = reported.get(item["id"], {})
        if (item["status"] == original.get("status") == "actionable"
                and item.get("evidence") and original.get("evidence")
                and repair_action(item) and repair_action(original)
                and not any(other["id"] in item.get("next_action", "") for other in opens)):
            selected.append(copy.deepcopy(item))
    return {"issues": selected, "openIssues": copy.deepcopy(opens),
            "recheckRunId": recheck["run"]["runId"]} if selected else None


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _acceptance_state(task):
    """Persisted identity only; GET decorations never mint or renew a receipt."""
    execution = task.get("execution") or {}
    recheck = execution.get("blockerRecheck") or {}
    plan = task.get("plan") or {}
    return {"taskId": task.get("id"),
            "sourceGeneration": (execution.get("automaticRecovery") or {}).get("generation"),
            "run": {key: (recheck.get("run") or {}).get(key)
                    for key in ("runId", "threadId", "sessionSlot", "finishedAt")},
            "requestFingerprint": recheck.get("requestFingerprint"),
            "acceptedResultFingerprint": recheck.get("acceptedResultFingerprint"),
            "baseline": copy.deepcopy(recheck.get("baseline")),
            "reportDigest": _digest({key: recheck.get(key)
                                     for key in ("reportedResult", "result", "blockers", "dispatch")}),
            "ruleDigest": task_rules.current_digest(task),
            "planDigest": _digest({key: plan.get(key) for key in
                                   ("approved", "status", "finalPath", "result", "markdown", "ruleContractDigest")}),
            "inputDigest": _digest({"inputs": [{"note": row.get("note"), "answers": row.get("answers")}
                                               for row in blocker_recovery.latest_user_inputs(task, limit=40)],
                                    "source": task.get("source"), "sourceRead": task.get("sourceRead"),
                                    "timing": task.get("checkTimingAmendments")}),
            "checksDigest": _digest((execution.get("checkResults") or {}).get("items") or [])}


def accept_binding(c, task, *, evidence, requirement):
    """Called only after the real recheck's final in-lock adoption guards."""
    recheck = task["execution"]["blockerRecheck"]
    state = _acceptance_state(task)
    run = state["run"]
    if (recheck.get("status") != "complete" or not state["sourceGeneration"]
            or run.get("sessionSlot") != "blockerRecheck" or not run.get("runId")
            or not run.get("finishedAt") or not state["requestFingerprint"]
            or state["ruleDigest"] and (not evidence or not evidence.get("source_revision"))):
        return  # Legacy/mock/non-run reports do not acquire explicit-write scope.
    recheck["acceptanceBinding"] = {"version": 1, **state,
        "requirementRevision": requirement, "evidenceContext": copy.deepcopy(evidence)}


def _bound(task):
    recheck = (task.get("execution") or {}).get("blockerRecheck") or {}
    binding = recheck.get("acceptanceBinding") or {}
    state = _acceptance_state(task)
    return bool(binding.get("version") == 1 and state["sourceGeneration"]
                and approved_plan.context(task).get("status") == "approved_saved_body"
                and all(binding.get(key) == value for key, value in state.items())
                and binding.get("requirementRevision")
                and isinstance(binding.get("evidenceContext"), dict)
                and (not state["ruleDigest"] or binding["evidenceContext"].get("source_revision")))


def _local_obligation(task, recheck, item):
    """Server check ownership takes precedence over an author's wording."""
    rows = recovery_issue_identity.annotate_rows(
        ((task.get("execution") or {}).get("checkResults") or {}).get("items") or [])
    canonical = blocker_recovery.reconcile_check_issues([item], rows)
    identities = {item["id"], *(row["id"] for row in canonical)}
    entries = [row for row in (recheck.get("dispatch") or {}).get("issues") or []
               if row.get("issueId") in identities or row.get("canonicalIssueId") in identities]
    if any(row.get("responsibility") in {"independent_reviewer", "acceptance"}
           or row.get("nextStep") in {"independent_review", "acceptance", "refresh_evidence"}
           for row in entries):
        return False
    pairs = {(row["check"].get("check_id"), row["check"].get("scope"))
             for row in entries if row.get("check")}
    matching = [row for row in rows if row.get("recovery_issue_id") in identities
                or (row.get("check_id"), row.get("scope")) in pairs]
    if not matching:
        return not pairs and not any(identity.startswith("check-gap-") for identity in identities)
    for row in matching:
        binding = task_rules.check_binding(task, row.get("check_id"), row.get("scope"))
        if (not binding or binding != row.get("binding") or binding.get("phase") != "implementation"
                or binding.get("executor") not in {None, "local_check"}
                or director_check_recovery.required_review_binding(binding)
                or row.get("status") != "failed" or row.get("next_step") != "repair"
                or director_check_recovery.missing_check_evidence(row)):
            return False
    return True


def explicit_candidates(task):
    report = _report(task)
    if not report or not _bound(task):
        return []
    recheck, result, reported, opens = report
    candidates = []
    for item in result["checks"]:
        original = reported.get(item["id"], {})
        if (item["status"] != "actionable" or original.get("status") != "actionable"
                or not _local_obligation(task, recheck, item)):
            continue
        if all(row.get("evidence") and not _action_veto(row)
               and not _OBSERVATION.search(row.get("next_action") or "")
               and not _EXTERNAL_ACTION.search(row.get("next_action") or "")
               and not any(_EXPLICIT_LIMITATION.search(str(row.get(key) or "")) for key in ("finding", "next_action"))
               and not _READONLY.search(str(row.get("finding") or ""))
               and not re.search(r"不(?:再)?(?:为[^，,。；;]{0,12})?(?:修改|修复|写入|实施|补记)", row.get("next_action") or "")
               and not re.search(r"只读|\bread[- ]only\b", str(row.get("finding") or ""), re.I)
               and any(re.search(r"[\w.-]+\.(?:cs|py|js|ts|tsx|jsx|c|cpp|h|swift|java|kt|m|mm)\b", text, re.I)
                       for text in row["evidence"])
               and not any(other["id"] in str(row.get(key) or "") for other in opens
                           for key in ("finding", "next_action")) for row in (item, original)):
            candidates.append(copy.deepcopy(item))
    return candidates


def reconcile_retained(task):
    """Only a later accepted read-only report may retire excluded obligations."""
    execution = task.get("execution") or {}
    record = execution.get("localRepairDispatch") or {}
    recheck = execution.get("blockerRecheck") or {}
    if (record.get("selectionMode") != "explicit" or not record.get("generation")
            or record["generation"] != (execution.get("automaticRecovery") or {}).get("generation")
            or recheck.get("status") != "complete" or not _bound(task)
            or (recheck.get("run") or {}).get("runId") == record.get("recheckRunId")):
        return
    reported = {row["id"]: row for row in recheck["reportedResult"]["checks"]}
    effective = {row["id"]: row for row in recheck["result"]["checks"]}
    for retained in record.get("retainedIssues") or []:
        original, accepted = reported.get(retained["id"], {}), effective.get(retained["id"], {})
        record.setdefault("retainedIssueClosures", {}).pop(retained["id"], None)
        if (original.get("status") == accepted.get("status") == "resolved"
                and original.get("evidence") and accepted.get("evidence")):
            record.setdefault("retainedIssueClosures", {})[retained["id"]] = {
                "issue": copy.deepcopy(accepted), "sourceBinding": copy.deepcopy(recheck["acceptanceBinding"])}
        elif accepted.get("status") in {"open", "actionable", "pending_verification"}:
            retained.update(copy.deepcopy(accepted))


def _closure_current(c, task, binding):
    if c is None:
        return False
    state = _acceptance_state(task)
    if any(binding.get(key) != state[key] for key in ("taskId", "sourceGeneration", "ruleDigest", "planDigest", "inputDigest")):
        return False
    try:
        root = c.Path(task["worktree"]["path"])
        context = c.execution_recheck_context(task, c.git_status(root))
        return (blocker_recovery.same_recheck_basis({"baseline": binding.get("baseline")}, context)
                and binding.get("requirementRevision") == commit_business_recheck.requirement_revision(c, task)
                and binding.get("evidenceContext") == c.verification_evidence_context(task, root, context))
    except (OSError, ValueError, KeyError, c.WorkflowError):
        return False


def select(task, issue_ids):
    if (not isinstance(issue_ids, list) or not issue_ids
            or any(not isinstance(value, str) or not value or value != value.strip() for value in issue_ids)
            or len(set(issue_ids)) != len(issue_ids)):
        raise ValueError("局部返修需要不重复的当前问题 ID 列表。")
    candidates = {item["id"]: item for item in explicit_candidates(task)}
    if any(value not in candidates for value in issue_ids):
        raise ValueError("所选问题不是当前有完整来源证据的独立本地缺陷，请重新核实。")
    recheck = task["execution"]["blockerRecheck"]
    remaining = [copy.deepcopy(item) for item in recheck["result"]["checks"]
                 if item["id"] not in issue_ids and item["status"] != "resolved"]
    return {"selectionMode": "explicit", "issueIds": list(issue_ids),
            "issues": [candidates[value] for value in issue_ids],
            "openIssues": [item for item in remaining if item["status"] == "open"],
            "retainedIssues": remaining, "recheckRunId": recheck["run"]["runId"],
            "sourceBinding": copy.deepcopy(recheck["acceptanceBinding"])}


def validate_current(c, task, selected):
    recheck = task["execution"]["blockerRecheck"]
    explicit = selected.get("selectionMode") == "explicit"
    try:
        current = select(task, selected.get("issueIds")) if explicit else scope(task)
    except ValueError as exc:
        raise c.WorkflowError(str(exc)) from exc
    context = c.execution_recheck_context(task, c.git_status(c.Path(task["worktree"]["path"])))
    if (current != selected
            or recheck["acceptedResultFingerprint"] != c.execution_result_fingerprint(task)
            or not blocker_recovery.same_recheck_basis(recheck, context)):
        raise c.WorkflowError("局部返修的候选、问题或方案已变化，请重新核实后选择。")
    if explicit:
        binding = selected["sourceBinding"]
        if (binding["requirementRevision"] != commit_business_recheck.requirement_revision(c, task)
                or binding["evidenceContext"] != c.verification_evidence_context(
                    task, c.Path(task["worktree"]["path"]), context)):
            raise c.WorkflowError("局部返修的材料或检查依据已变化，请重新核实。")
    c.require_plan_unblocked(task)


def activate(c, task, selected, input_event):
    execution = task["execution"]
    record = {**copy.deepcopy(selected), "at": c.now_iso(), "userInputId": input_event["id"],
              "basis": copy.deepcopy(execution["blockerRecheck"]["baseline"])}
    execution["result"] = c.prior_execution_evidence(execution, task=task)
    c.archive_execution_blocker_recheck(execution)
    execution.update(phase="implementation", recheckBlockers=False)
    execution.pop("forceBlockerRecheck", None)
    execution["localRepairDispatch"] = record
    execution.setdefault("localRepairDispatchHistory", []).append(copy.deepcopy(record))
    c.add_event(task, "按明确选择仅续修 " + "、".join(item["id"] for item in selected["issues"])
                + "；外部阻塞、原失败和验收门禁全部保留。", "info")


def record_selection(c, task, selection, context):
    """Keep the submitted operator intent without changing user decisions."""
    event = {"role": "operator", "source": "authorized_local_repair", "note": selection["note"],
             "answers": {"recovery_choice": selection["label"],
                         "repair_issue_ids": json.dumps(selection["localRepairScope"]["issueIds"], ensure_ascii=False)},
             "time": c.now_iso(), "context": copy.deepcopy(context)}
    event["id"] = "operator-" + _digest(event)[:20]
    history = task.setdefault("userInputHistory", [])
    history.append(copy.deepcopy(event))
    del history[:-40]
    return event


def retain_open(task, result, *, c=None):
    """A scoped authoring round cannot resolve the excluded external decisions."""
    execution = task.get("execution") or {}
    record = execution.get("localRepairDispatch") or {}
    if not record.get("generation") or record["generation"] != (execution.get("automaticRecovery") or {}).get("generation"):
        return
    closed = {identity: closure for identity, closure in (record.get("retainedIssueClosures") or {}).items()
              if _closure_current(c, task, closure.get("sourceBinding") or {})}
    by_id = {item.get("id"): closed.get(item.get("id"), {}).get("issue", item)
             for item in record.get("retainedIssues", record.get("openIssues")) or []}
    if record.get("selectionMode") == "explicit":
        # The completion gate also runs after an independent Review receipt is
        # staged. Do not reinstate its resolved obligation as an author omission.
        review = (execution.get("evidenceReviewRuns") or [{}])[-1]
        receipt, report = review.get("receipt") or {}, review.get("report") or {}
        ledger = execution.get("checkResults") or {}
        current_review_basis = False
        if c is not None and review.get("status") == "complete":
            try:
                root = c.Path(task["worktree"]["path"])
                context = c.execution_recheck_context(task, c.git_status(root))
                candidate = review.get("candidate") or {}
                current_review_basis = (blocker_recovery.same_recheck_basis(
                    {"baseline": candidate.get("context") or {}}, context)
                    and candidate.get("evidence_context") == c.verification_evidence_context(task, root, context))
            except (OSError, ValueError, KeyError, c.WorkflowError):
                pass
        if (review.get("taskId") == task.get("id") and review.get("generation") == record["generation"]
                and current_review_basis
                and review.get("status") == "complete" and not review.get("errors")
                and report.get("verdict") == "pass" and not report.get("findings")
                and receipt.get("sessionSlot") == "review" and receipt.get("runId")
                and receipt.get("finishedAt") and receipt.get("toolCompletions")
                and blocker_recovery.same_recheck_basis(
                    {"baseline": (review.get("candidate") or {}).get("context") or {}}, ledger.get("basis") or {})):
            pairs = {(item.get("check_id"), item.get("scope")) for item in review.get("observed") or []}
            rows = [row for row in ledger.get("items") or []
                    if (row.get("check_id"), row.get("scope")) in pairs
                    and ((row.get("context") or {}).get("reported") or {}).get("run_id") == receipt["runId"]
                    and ((row.get("context") or {}).get("reported") or {}).get("executor") == "independent_review"]
            for identity, issue in list(by_id.items()):
                checked = blocker_recovery.reconcile_check_issues([issue], ledger.get("items") or [], close_current=True)
                if (checked and checked[0].get("status") == "resolved"
                        and any(row.get("recovery_issue_id") == checked[0]["id"] for row in rows)):
                    by_id[identity] = checked[0]
    issues = result.get("issues") or []
    if not isinstance(issues, list) or any(not isinstance(item, dict) for item in issues):
        return  # The existing malformed-result gate must retain its error.
    preserved = []
    for item in issues:
        retained = by_id.pop(item.get("id"), item)
        if retained.get("status") == "resolved" and item.get("status") in {"actionable", "open"}:
            # Fresh negative author evidence must never be overwritten by an
            # older independent closure; the next full check resolves it.
            retained = item
            (record.get("retainedIssueClosures") or {}).pop(item.get("id"), None)
        preserved.append(copy.deepcopy(retained))
    result["issues"] = preserved
    result["issues"].extend(copy.deepcopy(list(by_id.values())))
