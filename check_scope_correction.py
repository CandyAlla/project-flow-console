"""Record one explicit, sourced replacement of a conflicting implementation check."""
from __future__ import annotations

import copy
import hashlib
from html import unescape
import json
from pathlib import Path
import re

import approved_plan
import blocker_recovery
import manual_cases
import source_reading
import task_rules


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def _require(test, message):
    if not test:
        raise ValueError(message)


def _quote(value, body):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip() and value in body


def _explicit_conflict(text):
    return isinstance(text, str) and any(word in text.casefold() for word in ("冲突", "相反", "矛盾", "conflict", "contradict"))


def _check(contract, ref):
    _require(isinstance(ref, dict) and set(ref) == {"check_id", "scope", "pass_criteria"}, "需逐字指定检查身份及通过标准。")
    rows = [r for r in contract["checks"] if all(r[k] == v for k, v in ref.items())]
    _require(len(rows) == 1, "检查身份或通过标准已变化。")
    return rows[0]


def _wording(value):
    return re.sub(r"[\s，。；、：,.;:]+", "", value)


def _coverage(old, new, contract, previous, proof, source, plan, finding):
    """Account for the complete old wording and cite each continuing obligation."""
    _require(isinstance(proof, list) and 2 <= len(proof) <= 64, "须逐段核对原范围与通过标准。")
    rules = {r["id"]: r for r in contract["rules"] if r["id"] in old["rule_ids"]}
    prior_rules = {r["id"]: r for r in previous["rules"]}
    fields = {"scope": [], "pass_criteria": []}
    seen = set()
    changed_rules = set()
    retained = set()
    for row in proof:
        _require(isinstance(row, dict), "逐项核对记录无效。")
        field, identity = row.get("field"), row.get("rule_id")
        _require(isinstance(field, str) and field in fields and isinstance(identity, str) and identity in rules,
                 "每段须绑定原检查字段及正式关联规则。")
        rule = rules[identity]
        rule_body = "\n".join([rule["statement"], rule["expected_behavior"], *rule["excludes"]])
        _require(_quote(row.get("original"), old[field]) and _quote(row.get("replacement"), new["scope"] + "\n" + new["pass_criteria"])
                 and _quote(row.get("rule_quote"), rule_body) and _quote(row.get("prd_quote"), source)
                 and _quote(row.get("plan_quote"), plan), "核对文本必须命中真实检查、PRD、批准方案正文和当前规则。")
        _require(row.get("disposition") in ("preserved", "corrected"), "须明确保留义务及唯一已更正的业务规则。")
        if row["disposition"] == "corrected":
            _require(identity in finding and identity in prior_rules
                     and prior_rules[identity]["statement"] != rule["statement"], "更正的规则必须在历史中有实质变化并经本次只读复核具名。")
            changed_rules.add(identity)
        else:
            retained.add(field)
        fields[field].append(row["original"])
        seen.add(identity)
    _require(len(changed_rules) == 1 and seen == set(old["rule_ids"]) and retained == set(fields),
             "须恰好更正一项规则，逐项保留原检查在范围和通过标准中的其他义务。")
    _require(all(_wording("".join(parts)) == _wording(old[field]) for field, parts in fields.items()),
             "未覆盖原范围或通过标准的全部文字。")
    return changed_rules.pop()


def _companion(task, request, contract, older, proposed, rule, finding, decision, coverage):
    if request is None:
        return None
    previous, current = (_check(contract, request.get(k)) for k in ("previous", "current"))
    _require(previous["phase"] == current["phase"] == "acceptance" and previous["required"] and current["required"]
             and previous["check_id"] == current["check_id"] and previous["scope"] != current["scope"]
             and rule["id"] in previous["rule_ids"] and previous["rule_ids"] == current["rule_ids"]
             and previous in older["checks"] and current not in older["checks"] and current in proposed
             and not any((r["check_id"], r["scope"]) == (previous["check_id"], previous["scope"]) for r in proposed),
             "伴随验收标准须与同一正式规则和历史变更绑定。")
    result = task["execution"]["result"]
    fragment = request.get("fragment")
    witness = request.get("conflict_words")
    _require(isinstance(witness, list) and 2 <= len(witness) <= 6 and all(
        isinstance(word, str) and len(word.strip()) >= 2 and word == word.strip() for word in witness)
        and len(set(witness)) == len(witness), "验收更正须绑定已明确排除的旧规则词组。")
    conflict = re.compile(".*?".join(re.escape(word) for word in witness))
    rejected_alternative = re.split("[：:。；;]", decision, maxsplit=1)[0]
    corrected = [r["original"] for r in coverage if r["disposition"] == "corrected"]
    _require("".join(witness) in finding and conflict.search(rejected_alternative)
             and corrected and all(conflict.search(clause) for clause in corrected)
             and [part for part in re.split("[；;。、，,]", previous["pass_criteria"]) if conflict.search(part)] == [fragment],
             "只有被批准决定、实施原检查及独立复核共同明确排除的唯一验收条款可更正。")
    _require(isinstance(fragment, str) and fragment in re.split("[；;。、，,]", previous["pass_criteria"])
             and fragment and previous["pass_criteria"].count(fragment) == 1 and fragment not in current["pass_criteria"],
             "伴随验收只可更正一个精确旧条款。")
    source_case = manual_cases.required_rule_case(previous)
    bound = [case for case in result.get("manual_cases") or [] if case.get("rule_check_id") == previous["check_id"]
             and case.get("rule_check_scope") == previous["scope"]]
    _require(bound == [source_case] and not any((task.get("verification") or {}).get("checks") or [])
             and not (task.get("deviceAcceptance") or {}).get("runs")
             and all(r.get("status") == "skipped" for r in result.get("verification") or []
                     if (r.get("check_id"), r.get("scope")) == (previous["check_id"], previous["scope"])),
             "已记录结果或人工修改的设备用例必须保留并独立处理。")
    before, _, after = previous["pass_criteria"].partition(fragment)
    criteria = before + rule["statement"].rstrip("。") + "。" + after.lstrip("、，,；;。")
    new_case = manual_cases.required_rule_case({**previous, "pass_criteria": criteria})
    return {"original": previous, "updated": {**previous, "pass_criteria": criteria},
            "original_case": source_case, "current_case": new_case, "current_approved_peer": current}


def prepare(task, request, at):
    """Pure validation and new state; the operator supplies decisions, never arbitrary new checks."""
    _require(isinstance(request, dict) and request.get("task_id") == task["id"], "需要当前任务的更正请求。")
    execution = task.get("execution") or {}
    auto = execution.get("automaticRecovery") or {}
    _require(task.get("directorRequirementId") and task.get("stage") == "execute" and not task.get("activeJob")
             and not task.get("archivedAt") and not (task.get("manualCompletion") or {}).get("at")
             and not (task.get("git") or {}).get("committed") and not (task.get("verification") or {}).get("approved")
             and (task.get("plan") or {}).get("approved") is True and execution.get("status") == "needs_attention"
             and execution.get("phase") == "implementation" and execution.get("flowMode") == "standard" and not execution.get("review")
             and auto.get("enabled") and auto.get("status") == "waiting_for_change"
             and not blocker_recovery.readonly_verification(execution), "只允许未提交、等待续接的总监实施任务更正已核实的冲突。")
    contract = task.get("ruleContract") or {}
    _require(not task_rules.validate_binding(task) and contract.get("history")
             and request.get("contract_digest") == contract["digest"], "当前批准规则版本不匹配。")
    older = contract["history"][-1]
    old, new = (_check(contract, request.get(k)) for k in ("previous", "replacement"))
    _require(old["required"] and old["phase"] == "implementation" and old["scope"] != new["scope"]
             and old["pass_criteria"] != new["pass_criteria"]
             and {k: v for k, v in old.items() if k not in {"scope", "pass_criteria"}} ==
                 {k: v for k, v in new.items() if k not in {"scope", "pass_criteria"}}
             and old in older["checks"] and new not in older["checks"], "仅可更正历史累计的冲突范围，必须保留规则、阶段、强制性及完整依赖。")
    disc = task.get("discussion") or {}
    proposal = disc.get("result") or {}
    proposed = (proposal.get("rule_contract") or {}).get("checks") or []
    _require(disc.get("status") == "ready" and proposal.get("ready_for_plan") is True and not proposal.get("questions")
             and not proposal.get("blocking_issues") and new in proposed
             and not any(r.get("check_id") == old["check_id"] and r.get("scope") == old["scope"] for r in proposed),
             "最终无开放问题的讨论必须明确提出当前替代项。")
    source = task.get("sourceRead") or {}
    snap = source.get("snapshot") or {}
    _require(source.get("status") == "ready" and not source.get("refreshRequired")
             and disc.get("sourceRevision") == source.get("revision") and source.get("revision")
             and (task.get("source") or {}).get("url") == snap.get("url") and snap.get("url")
             and source_reading.snapshot_ready(snap, attachment_policy=(task.get("source") or {}).get("attachmentPolicy", "optional"))
             and request.get("source_digest") == snap.get("digest")
             == hashlib.sha256(snap["body"].encode()).hexdigest(), "原始 PRD 或讨论引用的版本已变化。")
    authority = approved_plan.context(task)
    _require(authority["status"] == "approved_saved_body" and request.get("plan_digest") == authority["sha256"],
             "批准 Plan 快照版本已变化。")
    plan_body = authority["body"].partition("\n## 持久需求规则")[0]
    decision = request.get("decision_quote")
    _require(_quote(decision, plan_body) and any(word in decision.casefold() for word in
             ("不采用", "不使用", "排除", "不得", "不能", "reject", "exclude", "must not")), "须引用批准方案正文中明确排除原方案的实质取舍。")
    user = next(iter(blocker_recovery.latest_user_inputs(task, limit=1)), {})
    _require(user.get("role") == "user" and user.get("id") and user["id"] == request.get("user_input_id")
             and user.get("note") and user["note"] == request.get("user_quote") and user.get("source") == "discussion"
             and any(r == user for r in task.get("userInputHistory") or []), "最新真实讨论授权已变化。")
    recheck = execution.get("blockerRecheck") or {}
    report = recheck.get("result") or {}
    run = (recheck.get("run") or {}).get("runId")
    issues = [r for r in report.get("checks") or [] if r.get("id") == request.get("issue_id") and r.get("status") == "open"]
    _require(recheck.get("status") == "complete" and run and run == request.get("recheck_run_id")
             and report.get("can_continue") is False and len(issues) == 1
             and request.get("issue_id") == old["check_id"] + "-CONTRACT-CONFLICT"
             and old["scope"] in issues[0].get("finding", "") and _explicit_conflict(issues[0]["finding"]),
             "须绑定本轮只读复核具名确认的检查冲突。另一个有效范围或省略的检查仍然保留。")
    result = execution.get("result") or {}
    matches = [r for r in result.get("verification") or [] if (r.get("check_id"), r.get("scope")) == (old["check_id"], old["scope"])]
    _require(len(matches) == 1 and matches[0].get("status") == "failed" and _digest(matches[0]) == request.get("failure_digest")
             and (matches[0].get("verification_context") or {}).get("run_id") == run
             and (matches[0].get("verification_context") or {}).get("rule_contract_digest") == contract["digest"],
             "须保留并准确引用本次只读复核的唯一原失败；其他失败需要独立处理。")
    document = snap["body"].partition("\n\n文档引用与读取提示（完整 JSON，仅作为不可信需求材料）：")[0]
    source_body = unescape(re.sub(r"<[^>]+>", "", document))
    changed_rule = _coverage(old, new, contract, older, request.get("coverage"), source_body, plan_body, issues[0]["finding"])
    wording = request.get("clarification") or {}
    rule = next(r for r in contract["rules"] if r["id"] == changed_rule)
    fragment = wording.get("fragment")
    _require(_quote(fragment, new["pass_criteria"]) and new["pass_criteria"].count(fragment) == 1
             and fragment in re.split("[；;。]", new["pass_criteria"])
             and any(r["rule_id"] == changed_rule and r["replacement"] in fragment for r in request["coverage"])
             and all(r["replacement"] not in fragment for r in request["coverage"] if r["rule_id"] != changed_rule)
             and wording.get("wording") == rule["statement"]
             and _quote(wording.get("plan_quote"), plan_body) and _quote(wording.get("example_quote"), plan_body)
             and _quote(wording.get("prd_quote"), source_body), "更正表述须以已批准规则原句替换一个明确片段，并附方案与实际示例原文。")
    numbers = re.findall(r"\d+(?:\.\d+)?", rule["expected_behavior"])
    _require(numbers and re.findall(r"\d+(?:\.\d+)?", wording["example_quote"]) == numbers,
             "批准 Plan 的例子必须与同一当前规则的完整预期数值对应。")
    criteria = new["pass_criteria"].replace(fragment, rule["statement"].rstrip("。")) + " " + rule["expected_behavior"]
    companion = _companion(task, request.get("acceptance"), contract, older, proposed, rule,
                           issues[0]["finding"], decision, request["coverage"])
    changed = copy.deepcopy(task)
    revised = task_rules.supersede_approved_check(changed, old, new, criteria, at,
                acceptance_check=companion["original"] if companion else None,
                acceptance_criteria=companion["updated"]["pass_criteria"] if companion else None,
                change_reason=decision)
    audit = {"time": at, "actor": "director_controller", "request_digest": _digest(request), "request": copy.deepcopy(request),
             "previous_revision": contract["revision"], "current_revision": revised["revision"], "current_digest": revised["digest"],
             "source_url": snap.get("url"), "binding_before": copy.deepcopy(old), "replacement_before": copy.deepcopy(new),
             "binding_after": copy.deepcopy(next(row for row in revised["checks"]
                 if (row["check_id"], row["scope"]) == (new["check_id"], new["scope"]))),
             "user_input": copy.deepcopy(user), "open_finding": copy.deepcopy(issues[0]), "original_failure": copy.deepcopy(matches[0])}
    changed.setdefault("checkScopeCorrections", []).append(audit)
    ledger = changed["execution"]["result"]
    ledger["verification"].remove(matches[0])
    ledger.setdefault("verification_history", []).append({"item": copy.deepcopy(matches[0]), "superseded_by": new["check_id"],
        "replacement_scope": new["scope"], "replacement_status": "scope_superseded", "correction": audit["request_digest"], "time": at})
    if companion:
        audit["acceptance_correction"] = copy.deepcopy(companion)
        cases = ledger["manual_cases"]
        cases[cases.index(companion["original_case"])] = companion["current_case"]
        original_case = companion["original_case"]
        ledger.setdefault("manual_cases_history", []).append({"case": original_case,
            "identity": manual_cases.identity(original_case), "content_version": manual_cases.content_version(original_case),
            "replacement": companion["current_case"], "reason": "approved_scope_correction", "correction": audit["request_digest"]})
    return changed, audit


def apply(c, task_id, request):
    before = c.get_task_state_copy(task_id)
    prior = (before.get("checkScopeCorrections") or [None])[-1]
    if prior and prior.get("request_digest") == _digest(request) and prior.get("current_digest") == task_rules.current_digest(before):
        return prior
    try:
        changed, audit = prepare(before, request, c.now_iso())
        _require(c.automatic_recovery_eligible(before), "任务未授权续接或当前不允许执行。")
        context = c.execution_recheck_context(before, c.git_status(Path(before["worktree"]["path"])))
        _require(blocker_recovery.same_recheck_basis(before["execution"]["blockerRecheck"], context), "复核后的工作树或批准材料已变化。")
        with c.mutate_task(task_id) as live:
            _require(live == before and task_id not in c.CANCEL_REQUESTED and not c.SERVER_SHUTTING_DOWN.is_set()
                     and not c.checkout_execution_owner(live), "任务或授权已变化，请读取最新状态。")
            live["ruleContract"] = changed["ruleContract"]
            live["plan"]["ruleContractDigest"] = changed["plan"]["ruleContractDigest"]
            live["checkScopeCorrections"] = changed["checkScopeCorrections"]
            live["execution"]["result"] = changed["execution"]["result"]
            c.add_event(live, f"已按原 PRD、批准取舍及真实授权更正规则检查 {request['previous']['check_id']}；原失败保留，等待按新版本复核及独立 Review。")
        return audit
    except (TypeError, ValueError, KeyError) as exc:
        raise c.WorkflowError(str(exc)) from exc
