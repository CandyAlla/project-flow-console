"""Dispatch local check work rejected by the controller's evidence gate."""

from __future__ import annotations

from pathlib import Path
import json
import re

import blocker_recovery
import execution_transport
import recovery_issue_identity
import recovery_progress
import save_upgrade_checks
import task_usage
import task_rules


# Chinese text can immediately follow the English word in an approved rule.
_REVIEW_NAME = r"(?:独立\s*(?:(?:代码|code)\s*)?(?:review(?![a-z0-9_])|审查|评审)|independent\s+(?:code\s+)?review\b)"
REQUIRED_REVIEW = re.compile(
    r"(?:^|[。；;.!?\n])\s*(?:(?:(?:必须|应当|应|须|需要)\s*)?(?:先)?(?:完成|执行|开展|进行)"
    r"\s*(?:一次)?\s*(?:标准)?|(?:must\s+)?(?:complete|perform|conduct|run)\s+(?:an?\s+)?)"
    + _REVIEW_NAME + r"\s*(?:[，,]\s*才能(?:提交|交付|验收|合并|进入验收)"
    r"|(?:并|且)\s*(?:关闭|记录|处理|解决|修复)(?:所有|审查|范围内|检查|本轮|实际)*(?:发现|问题|缺陷|结果|证据)"
    r"|and\s+(?:resolve|record|address)\s+(?:(?:all|any|review|in[- ]scope)\s+)*(?:findings|issues|results))?"
    r"\s*(?=$|[。；;.!！\n])",
    re.IGNORECASE)

# Older approved contracts sometimes put the executor declaration in the scope
# and reserve pass_criteria for what the reviewer must verify. Recognize only
# this complete affirmative declaration, never a name containing "Review".
_REVIEW_SCOPE_DECLARATION = re.compile(
    r"(?:^|[。；;.!?\n])\s*" + _REVIEW_NAME
    + r"\s*属于人工语义检查\s*[，,]\s*依赖为\s*null\s*(?=$|[。；;.!?\n])", re.I)
_REVIEW_SCOPE_DISQUALIFIER = re.compile(
    r"(?:无需|不(?:得|应|要)?|若|如果|只有|才|条件|仅供参考|不执行|建议)", re.I)


def _legacy_review_scope(scope):
    """Recognize the exact legacy declaration without accepting caveats."""
    if not isinstance(scope, str) or _REVIEW_SCOPE_DISQUALIFIER.search(scope):
        return False
    return bool(_REVIEW_SCOPE_DECLARATION.search(scope))


def bound_review_check(task, row):
    binding = task_rules.check_binding(task, row.get("check_id"), row.get("scope"))
    return bool(binding and row.get("binding") == binding and binding.get("required") is True
                and binding.get("phase") == "implementation"
                and (binding.get("executor") == "independent_review"
                     or binding.get("executor") is None
                     and (REQUIRED_REVIEW.search(binding["pass_criteria"])
                          or _legacy_review_scope(binding["scope"]))))


def required_review_binding(binding):
    """Identify reviewer-owned checks without changing an approved contract.

    The older Director matcher also accepts a Review clause within a mixed
    check. That is sufficient to request advice, but not to register the whole
    check from a Review receipt. Only the exact legacy executor declaration is
    accepted here; executable/dependency declarations keep their existing gate.
    """
    if (not isinstance(binding, dict) or binding.get("required") is not True
            or binding.get("phase") != "implementation"):
        return False
    executor = binding.get("executor")
    if executor is not None:
        return executor == "independent_review"
    return bool(_legacy_review_scope(binding.get("scope"))
                and binding.get("input_dependencies") is None
                and not binding.get("preflight_spec"))


_AUTHOR_REVIEW = re.compile(r"(?:^|[。；;])\s*不得以作者自查冒充独立\s*(?:Review|审查)\s*(?=$|[，。；;,])", re.I)


def separate_review_required(binding):
    """A compound check can explicitly require an independent report as well as business evidence."""
    return bool(binding and binding.get("required") and binding.get("phase") == "implementation"
                and binding.get("executor") is None and not required_review_binding(binding)
                and isinstance(binding.get("pass_criteria"), str)
                and (REQUIRED_REVIEW.search(binding["pass_criteria"]) or _AUTHOR_REVIEW.search(binding["pass_criteria"])))


def review_repair_request(task):
    execution = task.get("execution") or {}
    mode = execution.get("mode", "standard")
    if mode == "standard" and task.get("stage") != "bugfix":
        return None
    bug = task.get("bugfix") or {}
    return {"mode": mode, "bugfix": task.get("stage") == "bugfix",
            "feedback": (execution.get("feedback") if mode == "acceptance_fix" else bug.get("description")) or "",
            "attachments": (execution.get("attachments") if mode == "acceptance_fix" else
                            bug.get("attachments") or execution.get("attachments")) or [],
            "paths": execution.get("roundChangedFiles") or []}


def missing_separate_review(task, binding, recorded, current):
    if not separate_review_required(binding) or recorded.get("executor") == "independent_review":
        return False
    execution = task.get("execution") or {}
    runs = execution.get("evidenceReviewRuns") or []
    if not runs and (task.get("stage") not in {"execute", "bugfix"} or task.get("archivedAt")
                     or task.get("stage") == "bugfix" and execution.get("status") == "complete"
                     or (task.get("git") or {}).get("committed") or (task.get("verification") or {}).get("approved")):
        return False  # Historical deliveries predate the check-level receipts.
    check = {key: binding[key] for key in ("check_id", "scope", "pass_criteria")}
    for run in runs:
        if (run.get("taskId") == task.get("id") and run.get("status") == "complete"
                and (run.get("candidate") or {}).get("evidence_context") == current and current
                and (task.get("stage") not in {"execute", "bugfix"}
                     or (run.get("candidate") or {}).get("repair") == review_repair_request(task))
                and {**check, "review_only": False} in (run.get("observed") or [])):
            return False
    # The pre-existing director worker records its exact mixed obligations
    # beside the full review's input binding. An unrelated overall pass,
    # self-report or unbound historical output cannot supply this receipt.
    audit = execution.get("reviewBeforeRequiredCheck") or {}
    review = audit.get("reviewResult") or {}
    return not (audit.get("passed") is True and audit.get("finishedAt") and review.get("verdict") == "pass"
                and not review.get("findings") and review.get("rule_contract_digest") == current.get("rule_contract_digest")
                and check in (audit.get("directorReviewRequirements") or [])
                and (audit.get("inputBinding") or {}).get("evidence_context") == current and current)


def missing_check_evidence(row):
    """An expired pass needs evidence work; it is not a newly failed implementation."""
    return bool(row.get("status") == "skipped" or row.get("status") == "passed"
                and row.get("reason_category") in {"stale_evidence", "missing_evidence"}
                and (row.get("freshness") or {}).get("status") in {"stale", "unknown"})


def sole_review_check(task, rows):
    """Check only the current approved obligation. This does not admit any execution."""
    execution = task.get("execution") or {}
    return bool(task.get("directorRequirementId") and task.get("stage") == "execute"
                and (task.get("plan") or {}).get("approved") and execution.get("phase") == "implementation"
                and not blocker_recovery.readonly_verification(execution)
                and (execution.get("review") or {}).get("verdict") != "needs_fix"
                and execution.get("mode", "standard") == execution.get("flowMode", "standard") == "standard"
                and len(rows) == 1 and missing_check_evidence(rows[0]) and bound_review_check(task, rows[0]))


# Re-review is a dispatch instruction for a current candidate, not a new
# declaration of who owns a legacy check in the approved contract.
_DISPATCH_REVIEW_NAME = r"(?:" + _REVIEW_NAME + r"|独立\s*复审)"
_DISPATCH_REVIEW = re.compile(
    r"(?:(?:由)?(?:控制台|系统|工作流|总监)\s*)?(?:现在|立即|先|下一步)?(?:自动)?(?:安排|启动|派发|委托|接续|进行|执行|完成)"
    r"\s*(?:一次)?(?:既定|标准)?\s*(?:" + _DISPATCH_REVIEW_NAME + r"|independent_review\b)" +
    r"|(?:由)?(?:控制台|系统|工作流|总监)对当前候选执行" + _DISPATCH_REVIEW_NAME +
    r"|(?:start|schedule|perform|complete|run)\s+(?:an?\s+)?" + _REVIEW_NAME +
    r"|独立\s*(?:reviewer|审查者)\s*按批准范围复核(?:源码|改动|证据|选题|恢复|多版本兼容|、|和|与)+", re.I)
_REVIEW_FOLLOWUP = re.compile(
    r"(?:按原完整范围审查|(?:处理|关闭|解决)(?:审查|范围内)发现(?:后补齐该检查结果)?"
    r"|记录(?:本次|多版本|审查|检查)*(?:证据|结果)|补齐(?:该|完整)?检查结果|完整检查通过前保留交付门禁)"
    r"|(?:设备|真机|真实安装包|编译|人工)(?:验证|验收|证据|升级)?(?:继续|按原计划)?"
    r"(?:留在|留到|留待|保留至|保留到|归入|纳入)(?:提交后|发布前)?验收"
    r"|无需先取得(?:编译|设备|真实包升级|、|或|和|与)+结果|也无需因此再次修改业务代码"
    r"|后续按既定验收流程验证(?:双端)?真实覆盖升级|无需再次决定平台或玩家范围"
    r"|验收执行者随后用(?:Android|iOS|与|及|和|\s)+真实旧包完成覆盖升级|留存证据"
    r"|按原检查身份登记结果|按(?:原|批准)(?:完整)?(?:scope|范围)(?:及|和)通过标准登记当前候选结果"
    r"|作者自检不替代该结果|你无需操作"
    r"|(?:device|upgrade|manual|build) (?:testing|validation|checks|evidence) "
    r"(?:remains?|is deferred) (?:for|until) post[- ]commit acceptance", re.I)
_PREREQUISITE = re.compile(
    r"(?:暂缓|暂不|无需|禁止|跳过)\s*" + _DISPATCH_REVIEW_NAME
    + r"|(?<!无需)(?<!不必)(?<!不用)(?:必须先|需要先|仍需先|须先|先取得|等待|等候|待取得)"
    r"[^，,。；;.!?\n]{0,24}(?:产品|策划|负责人|客户|QA|权限|同意|批准|真机|设备|真实包|人工验收)"
    r"|(?:awaiting|requires first) (?:product approval|a device|permission)", re.I)


def review_prerequisite(issue):
    return any(_PREREQUISITE.search(text) or re.search(
        r"(?:产品|策划|负责人|QA|权限|真机|设备)[^。；;\n]{0,32}(?:之后|后)[^。；;\n]{0,18}" + _DISPATCH_REVIEW_NAME
        + r"|" + _DISPATCH_REVIEW_NAME + r"(?:不需要|暂不|不应|不得)执行"
        r"|(?:必须先|须先|先)(?:获|获得)[^。；;\n]{0,16}(?:授权|批准|同意)", text, re.I)
        for text in (issue.get("finding") or "", issue.get("next_action") or ""))


def requests_review_now(issue):
    """An immediate instruction can be followed only by review evidence or explicitly deferred acceptance."""
    clauses = [part.strip() for part in re.split(r"[，,。；;.!?\n]|并(?:且)?", issue.get("next_action") or "") if part.strip()]
    return bool(clauses and not review_prerequisite(issue)
                and _DISPATCH_REVIEW.fullmatch(clauses[0])
                and all(_REVIEW_FOLLOWUP.fullmatch(part) for part in clauses[1:]))


def _statuses(rows):
    if not isinstance(rows, list) or any(not isinstance(row, dict) or not isinstance(row.get("id"), str)
                                        or not row["id"] or not isinstance(row.get("status"), str) for row in rows):
        return {}
    values = {row["id"]: row.get("status") for row in rows}
    return values if len(values) == len(rows) else {}


def review_handoff_ids(execution, rows, projected_checks=()):
    """A legacy free-text copy is an alias only for this complete administrative statement."""
    if len(rows) != 1:
        return set()
    row = rows[0]
    key = row.get("check_id") or ""
    if not key or sum(r.get("check_id") == key for r in (execution.get("checkResults") or {}).get("items") or []) != 1:
        return set()
    statement = (key + "尚缺原通过标准要求的独立Review结果。已核实控制台execution.review=null；"
                 "本轮本地实现检查已完成，没有因此新增业务代码修复要求，需控制台接续既定独立审查。")
    sources = [*(execution.get("result") or {}).get("blockers", []), *execution.get("completionBlockers", [])]
    if statement not in sources:
        return set()
    alias = blocker_recovery.normalize_blockers([statement])[0]["id"]
    recheck = execution.get("blockerRecheck") or {}
    for checks in (projected_checks, (recheck.get("reportedResult") or {}).get("checks") or [],
                   (recheck.get("result") or {}).get("checks") or []):
        by_id = {item["id"]: item for item in checks}
        alias_check = by_id.get(alias) or {}
        if alias_check.get("status") in {"open", "actionable"}:
            target = by_id.get(row.get("recovery_issue_id")) or {}
            if any(alias_check.get(k) != target.get(k) for k in (alias_check.keys() | target.keys()) - {"id"}):
                return set()
    return {alias}


def local_checks(execution, *, review_task=None):
    """Identify controller-rejected check closures. An actual external decision stays open."""
    recheck = execution.get("blockerRecheck") or {}
    accepted = recheck.get("result") or {}
    report = recheck.get("reportedResult") or {}
    run = recheck.get("run") or {}
    ledger = execution.get("checkResults") or {}
    if (recheck.get("status") != "complete" or recheck.get("consumedAt")
            or run.get("sessionSlot") != "blockerRecheck" or not run.get("finishedAt") or not run.get("runId")
            or not blocker_recovery.same_recheck_basis(recheck, ledger.get("basis") or {})):
        return []
    reported = _statuses(report.get("checks"))
    effective = _statuses(accepted.get("checks"))
    if (not effective or reported.keys() != effective.keys()
            or effective != _statuses((execution.get("recovery") or {}).get("issues"))):
        return []
    blockers = [row for row in ledger.get("items") or [] if row.get("route") == "blocking"]
    ids = {row.get("recovery_issue_id") for row in blockers}
    if not ids or None in ids or len(ids) != len(blockers):
        return []
    sole = review_task is not None and sole_review_check(review_task, blockers)
    aliases = review_handoff_ids(execution, blockers) if sole else set()
    unresolved = {key for key, value in effective.items() if value in {"open", "actionable"}}
    if ids != unresolved - aliases:
        return []
    correction = (report.get("can_continue") is True and accepted.get("can_continue") is False
                  and not set(reported.values()) - {"resolved", "pending_verification", "actionable"}
                  and any(effective[key] == "open" and reported[key] in {"resolved", "pending_verification"} for key in ids))
    may_continue = "open" not in effective.values()
    explicit_review = (sole and {k: v for k, v in reported.items() if v in {"open", "actionable"}}
                       == {k: effective[k] for k in unresolved}
                       and not (set(reported.values()) | set(effective.values())) - {"resolved", "pending_verification", "actionable", "open"}
                       and accepted.get("can_continue") is may_continue
                       and report.get("can_continue") is accepted["can_continue"])
    if not correction and not explicit_review:
        return []
    # For a single required Review, even a server correction of the status must
    # have the reporter's positive dispatch instruction. The controller's generic
    # missing-evidence action may legitimately replace that instruction.
    if sole and any(not requests_review_now(issue) for issue in report["checks"] if issue["id"] in ids):
        return []
    if explicit_review and any(not requests_review_now(issue) for issue in accepted["checks"] if issue["id"] in ids):
        return []
    for row in blockers:
        binding = row.get("binding") or {}
        if (binding and binding.get("phase") != "implementation"
                or not row.get("check_id") or not row.get("scope") or
                not (row.get("status") == "failed" or missing_check_evidence(row)
                     and binding.get("required") is True and binding.get("phase") == "implementation")):
            return []
    result = execution.get("result") or {}
    if any(issue.get("status") == "open" and not explicit_review
           or issue.get("status") in {"open", "actionable"} and issue.get("id") not in ids
           for issue in result.get("issues") or []):
        return []
    originals = list(execution.get("completionBlockers") or []) + list(result.get("blockers") or [])
    current = ledger.get("items") or []
    original = blocker_recovery.normalize_blockers(originals, check_rows=current if sole else blockers)
    allowed = ids | aliases
    if sole:
        # Historical completion text can still list stale receipt gaps after
        # their exact check/scope received a current, successful receipt.
        for item in blocker_recovery.reconcile_check_issues(
                [{**i, "status": "actionable"} for i in original], current, close_current=True):
            if item.get("status") == "resolved" and effective.get(item["id"]) == "resolved":
                allowed.add(item["id"])
    if any(issue["id"] not in allowed for issue in original):
        return []
    return blockers


def wait_for_required_review(c, task, generation):
    """Release this job to the director's claimed review path; never start work here."""
    execution = task.get("execution") or {}
    if not task.get("directorRequirementId"):
        return False
    rows = local_checks(execution, review_task=task)
    if not sole_review_check(task, rows):
        return False
    recheck = execution["blockerRecheck"]
    digest = task_rules.current_digest(task)
    if (not digest or recheck["result"].get("rule_contract_digest") != digest
            or recheck["reportedResult"].get("rule_contract_digest") != digest
            or recheck.get("acceptedResultFingerprint") != c.execution_result_fingerprint(task)
            or not blocker_recovery.same_recheck_basis(recheck, c.execution_recheck_context(
                task, c.git_status(Path(task["worktree"]["path"]))))):
        return False
    with c.mutate_task(task["id"]) as live:
        e = live["execution"]
        auto = e.get("automaticRecovery") or {}
        if (auto.get("generation") != generation or not c.automatic_recovery_authorized(live, active=True)
                or e.get("phase") != "implementation" or blocker_recovery.readonly_verification(e)
                or e.get("blockerRecheck") != recheck or c.execution_result_fingerprint(live) != recheck["acceptedResultFingerprint"]):
            return False
        e["status"] = "needs_attention"
        auto.update(status="waiting_for_change", stopReason="local_check_evidence",
                    fingerprint=c.automatic_recovery_fingerprint(live), reason="已批准的实施检查须先完成独立审查，等待总监派发。")
    return True


def _original_report(task_id, recheck, source_dir):
    run = recheck.get("run") or {}
    if (source_dir is None or run.get("sessionSlot") != "blockerRecheck"
            or not run.get("runId") or not run.get("finishedAt") or not run.get("outputPath")):
        return False
    path = Path(run["outputPath"])
    try:
        directory = Path(source_dir).resolve()
        if run.get("reportRecovery"):
            import read_only_report_recovery
            if directory.name != task_id:
                return False
            recovered = read_only_report_recovery.recovered_artifact(run, directory)
            return bool(recovered and recovered[0] == (recheck.get("reportedResult") or {}))
        if (directory.name != task_id or not path.is_absolute() or path.parent != directory
                or not re.fullmatch(r"blocker-recheck-\d+\.json", path.name)
                or not path.is_file() or path.resolve() != path or path.stat().st_size > 4_000_000):
            return False
        reported = recheck.get("reportedResult") or {}
        receipt = run.get("reportRepair")
        if receipt is not None:
            if not isinstance(receipt, dict):
                return False
            artifact, source = path, receipt.get("source")
            if source == "最终消息":
                message = Path(run.get("messagePath") or "")
                if message not in {path, path.with_name(path.stem + ".message.txt")}:
                    return False
                artifact = message
            elif source != "输出文件":
                return False
            schema_path = path.with_suffix(".schema.json")
            if any(not item.is_file() or item.resolve() != item or item.stat().st_size > 4_000_000
                   for item in (artifact, schema_path)):
                return False
            raw = artifact.read_bytes().decode("utf-8")
            schema_content = schema_path.read_bytes().decode("utf-8")
            schema = json.loads(schema_content)
            blockers = recheck.get("blockers")
            if not isinstance(schema, dict) or not isinstance(blockers, list) or not blockers:
                return False
            original, _, repairs = execution_transport.read_only_report(
                raw, schema, "blockerRecheck", blockers=blockers, rule_digest=reported.get("rule_contract_digest", ""))
            return bool(repairs) and receipt == execution_transport.report_repair_receipt(
                run["runId"], source, raw, schema_content, repairs) and json.dumps(
                    original, sort_keys=True) == json.dumps(reported, sort_keys=True)
        raw = path.read_text(encoding="utf-8")
        original = json.loads(raw)
        if not isinstance(original, dict):
            return False
        if "can_continue" not in original:
            blockers = recheck.get("blockers")
            if not isinstance(blockers, list) or not blockers:
                return False
            schema_path = path.with_suffix(".schema.json")
            if (schema_path.resolve() != schema_path or not schema_path.is_file()
                    or schema_path.stat().st_size > 4_000_000):
                return False
            schema = json.loads(schema_path.read_bytes())
            if not isinstance(schema, dict):
                return False
            original, repairs = blocker_recovery.parse_recheck_output(
                raw, schema, blockers, expected_rule_contract_digest=reported.get("rule_contract_digest", ""))
            if blocker_recovery.RECHECK_ROUTING_REPAIR not in repairs:
                return False
        return json.dumps(original, sort_keys=True) == json.dumps(reported, sort_keys=True)
    except (OSError, TypeError, ValueError):
        return False


def restore_pending_upgrade(task, checks, rows, *, source_dir=None):
    """Restore only the recorded upgrade obligation covered by a freshly recomputed scanner assessment."""
    execution = task.get("execution") or {}
    claim = execution.get("directorCheckRecovery") or {}
    recheck = execution.get("blockerRecheck") or {}
    assessment = execution.get("saveUpgradeAssessment") or {}
    ledger = execution.get("checkResults") or {}
    report, accepted_result = recheck.get("reportedResult") or {}, recheck.get("result") or {}
    auto = execution.get("automaticRecovery") or {}
    if (claim.get("attempted") is not True or not claim.get("basis") or not claim.get("issues")
            or not task.get("directorRequirementId") or task.get("activeJob") != "execution"
            or auto.get("status") != "checking" or not claim.get("generation")
            or claim["generation"] != auto.get("generation") or not claim.get("runId")
            or claim["runId"] != (recheck.get("run") or {}).get("runId")
            or recheck.get("status") != "complete" or recheck.get("consumedAt")
            or report.get("can_continue") is not True or accepted_result.get("can_continue") is not False
            or assessment.get("task_id") != task["id"] or not assessment
            or not save_upgrade_checks.manual_cases_match(task, assessment)
            or not blocker_recovery.same_recheck_basis(recheck, ledger.get("basis") or {})
            or not _original_report(task["id"], recheck, source_dir)):
        return
    reported = _statuses(report.get("checks"))
    accepted = _statuses(accepted_result.get("checks"))
    if not reported or set(reported) != set(accepted) or set(reported) != set(_statuses(checks)):
        return
    originals = (execution.get("result") or {}).get("verification") or []
    for issue in checks:
        key = issue["id"]
        if (issue.get("status") != "open" or accepted.get(key) != "open" or reported.get(key) != "pending_verification"
                or key not in claim["issues"]):
            continue
        matched = [row for row in rows if row.get("recovery_issue_id") == key]
        if len(matched) != 1:
            continue
        row = matched[0]
        if ((row.get("source"), row.get("status"), row.get("route"), row.get("reason_category"))
                != ("observed", "failed", "verification", "pending_acceptance")
                or recovery_issue_identity.check_identity(row.get("check_id"), row.get("scope")) != key
                or (row.get("freshness") or {}).get("status") != "current" or not row.get("evidence")):
            continue
        pair = row["check_id"], row["scope"]
        originals_for_pair = [entry for entry in originals if isinstance(entry, dict)
                              and (entry.get("check_id"), entry.get("scope")) == pair]
        if (len(originals_for_pair) != 1 or not save_upgrade_checks.matches(
                originals_for_pair[0], assessment, ledger["basis"])):
            continue
        issue.update(status="pending_verification", next_action=row["next_action"],
                     evidence=list(dict.fromkeys([*issue.get("evidence", []), *row["evidence"]])))


def handle(c, task, authorized, launch):
    execution = task["execution"]
    automatic = execution.get("automaticRecovery") or {}
    if (task.get("stage") != "execute" or execution.get("status") != "needs_attention"
            or execution.get("phase") != "implementation" or execution.get("mode", "standard") != "standard"
            or execution.get("flowMode", "standard") != "standard" or automatic.get("policy") != "until_review_v1"
            or automatic.get("status") != "waiting_for_change"
            or automatic.get("stopReason") not in {"external_input", "local_check_evidence"}
            or recovery_progress.stalled(automatic)
            or blocker_recovery.readonly_verification(execution)
            or (execution.get("review") or {}).get("verdict") == "needs_fix"):
        return None
    rows = local_checks(execution, review_task=task)
    if not rows or not c.automatic_recovery_authorized(task) or task_rules.validate_binding(task):
        return None
    local_rows = [row for row in rows
                  if not (bound_review_check(task, row) and required_review_binding(row.get("binding")))]
    if not local_rows:
        # The dedicated evidence dispatcher owns pure Review obligations. If
        # it declined (for example after an incomplete attempt), do not fall
        # through to script retries or another implementation writer.
        return "blocked", "独立审查仍缺当前检查回执；等待新的可核实资料或明确续接。"
    recheck = execution["blockerRecheck"]
    digest = task_rules.current_digest(task)
    result_digest = c.execution_result_fingerprint(task)
    if (not digest or recheck["result"].get("rule_contract_digest") != digest
            or recheck["reportedResult"].get("rule_contract_digest") != digest
            or recheck.get("acceptedResultFingerprint") != result_digest):
        return None
    root = Path(task["worktree"]["path"])
    if not blocker_recovery.same_recheck_basis(recheck, c.execution_recheck_context(task, c.git_status(root))):
        return None
    basis = c.automatic_recovery_fingerprint(task)
    ids = sorted(row["recovery_issue_id"] for row in rows)
    previous = execution.get("directorCheckRecovery") or {}
    if previous.get("attempted") and previous.get("basis") == basis and previous.get("issues") == ids:
        return "blocked", "总监已核对本地检查，仍需补齐执行记录中列出的证据。"
    task_id = task["id"]
    generation = automatic["generation"]
    names = "、".join(row["check_id"] for row in local_rows)

    def prepare():
        with c.mutate_task(task_id) as live:
            state = live["execution"]
            state.update(recheckBlockers=True, directorCheckRecovery={
                "basis": basis, "issues": ids, "attempted": False,
                "generation": generation, "runId": recheck["run"]["runId"]})
            state["automaticRecovery"].update(status="checking", reason="总监正在核对本地检查和独立审查依据。")
            c.add_event(live, "总监接手本地检查：" + names)

    def current(live):
        return (c.automatic_recovery_authorized(live, active=True)
                and live["execution"]["automaticRecovery"].get("generation") == generation
                and c.automatic_recovery_fingerprint(live) == basis)

    def wait_for_fresh_evidence():
        with c.mutate_task(task_id) as saved:
            entry = saved["execution"]
            state = entry.get("automaticRecovery") or {}
            if (state.get("generation") == generation and state.get("status") == "checking"
                    and c.automatic_recovery_authorized(saved, active=True)
                    and entry.get("phase") == "implementation"
                    and (entry.get("directorCheckRecovery") or {}).get("basis") == basis):
                entry["status"] = "needs_attention"
                state.update(status="waiting_for_change", fingerprint=basis,
                             reason="核对期间输入、报告或代码变化，按最新阻塞记录重新判断。")

    def recover():
        live = c.get_task_state_copy(task_id)
        if (not current(live) or c.execution_result_fingerprint(live) != result_digest
                or live["execution"].get("blockerRecheck") != recheck
                or not blocker_recovery.same_recheck_basis(recheck, c.execution_recheck_context(live, c.git_status(root)))):
            wait_for_fresh_evidence()
            return
        with c.mutate_task(task_id) as saved:
            if saved != live or not c.automatic_recovery_authorized(saved, active=True):
                wait_for_fresh_evidence()
                return
            saved["execution"]["directorCheckRecovery"]["attempted"] = True
            saved["execution"]["status"] = "needs_attention"
            if c.baseline_ic50_checks.supplement_upgrade_cases(saved):
                c.add_event(saved, "已按批准的升级要求补充必测用例，等待实际包验收。")
            prepared_result = c.execution_result_fingerprint(saved)
        # Recompute the authoritative ledger and enter the normal independent Review when allowed.
        resumed = c.resume_rechecked_verification(task_id)
        now = c.get_task_state_copy(task_id)
        state = now["execution"]
        if not current(now):
            wait_for_fresh_evidence()
            return
        if not resumed and (state.get("blockerRecheck") != recheck or c.execution_result_fingerprint(now) != prepared_result):
            wait_for_fresh_evidence()
            return
        if resumed and state.get("phase") == "review" and state.get("reviewStatus") == "complete":
            with c.mutate_task(task_id) as saved:
                if saved == now:
                    saved["execution"]["automaticRecovery"]["status"] = "armed"
            return
        audit = state.get("reviewBeforeRequiredCheck") or {}
        reviewed_requirements = resumed and audit.get("passed") and audit.get("directorReviewRequirements")
        if resumed and not reviewed_requirements:
            return
        local_ids = {row["recovery_issue_id"] for row in local_rows}
        actionable = {item["id"] for item in recheck["reportedResult"]["checks"]
                      if item["status"] == "actionable" and item["id"] in local_ids}
        if reviewed_requirements or (actionable and not sole_review_check(task, rows)):
            # Work on the specific already-approved check. Carry all unresolved rows into the
            # implementation, whose fresh report and full review must pass the original gates.
            prompt = ("总监续接批准范围内的本地检查：" + names + "。保留历史失败，逐项对照固定起点和当前代码。"
                      "旧断言只在批准范围内按有效规则适配，运行完整检查及反例，保留尚未执行的断言。"
                      "结合实际独立审查和批准标准补齐实施证据。设备、编译及真实包升级按原验收安排执行。")
            if task_usage.blocked(now):
                c.require_task_token_budget(task_id)
            progress_before = c.automatic_recovery_progress_snapshot(task_id)
            with c.mutate_task(task_id) as saved:
                if saved != now or not c.automatic_recovery_authorized(saved, active=True):
                    return
                active = saved["execution"]
                active.update(recheckBlockers=False)
                active.pop("forceBlockerRecheck", None)
                automatic = active["automaticRecovery"]
                automatic.pop("stopReason", None)
                automatic.update(status="repairing", repairs=int(automatic.get("repairs") or 0) + 1)
                automatic["pendingRepairProgress"] = {"before": progress_before, "repair": automatic["repairs"]}
                c.add_event(saved, prompt)
            c.execution_job(task_id, prompt)
            c.record_automatic_recovery_progress(task_id, generation, progress_before, review=True)
            return
        with c.mutate_task(task_id) as saved:
            if saved == now:
                saved["execution"]["status"] = "needs_attention"
                saved["execution"]["automaticRecovery"].update(status="waiting_for_change", stopReason="local_check_evidence",
                    fingerprint=basis, reason="本地检查已重跑，尚缺服务端可核实的复测或归属证据。")
                c.add_event(saved, saved["execution"]["automaticRecovery"]["reason"], "warning")

    launch(c, task, authorized, "execution", recover, prepare)
    return "running", "总监正在重新核对本地检查：" + names
