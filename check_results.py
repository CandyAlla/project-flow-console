"""One server-owned projection of check evidence and workflow routing.

The verification ledger and its history remain untouched. Model-reported route,
source and claims of inapplicability are not authority. Callers provide only
server-observed assessments whose current checkout/Plan/input freshness they
have verified; cached or model-supplied task fields are never read as evidence.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import baseline_log_checks
import baseline_daily3_checks
import baseline_skill_checks
import baseline_ending_checks
import save_upgrade_checks
import baseline_ab_split_checks
import baseline_reordered_bank_checks
import baseline_coin_wallet_checks
import baseline_c210_compound_checks
import baseline_host_projection_checks
import baseline_country_floor_checks
import baseline_ic50_checks
import baseline_r4h_legacy_checks
import baseline_hrx_structure_checks
import check_specs
import verification_results
import task_rules
import recovery_issue_identity
import check_baselines
import check_dependencies
import director_check_recovery


SCHEMA_VERSION = 1
_ASSESSORS = {
    check_baselines.KIND: check_baselines,
    baseline_log_checks.KIND: baseline_log_checks,
    baseline_daily3_checks.KIND: baseline_daily3_checks,
    baseline_skill_checks.KIND: baseline_skill_checks,
    baseline_ending_checks.KIND: baseline_ending_checks,
    save_upgrade_checks.KIND: save_upgrade_checks,
    baseline_ab_split_checks.KIND: baseline_ab_split_checks,
    baseline_reordered_bank_checks.KIND: baseline_reordered_bank_checks,
    baseline_coin_wallet_checks.KIND: baseline_coin_wallet_checks,
    baseline_c210_compound_checks.KIND: baseline_c210_compound_checks,
    baseline_host_projection_checks.KIND: baseline_host_projection_checks,
    baseline_country_floor_checks.KIND: baseline_country_floor_checks,
    baseline_ic50_checks.KIND: baseline_ic50_checks,
    baseline_r4h_legacy_checks.KIND: baseline_r4h_legacy_checks,
    baseline_hrx_structure_checks.KIND: baseline_hrx_structure_checks,
}
_ROUTES = ("blocking", "verification", "notice", "passed")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def _evidence(value: Any) -> list[str]:
    values = value if isinstance(value, list) else [value]
    return list(dict.fromkeys(text for item in values if (text := _text(item))))


def blocker_message(row: dict[str, Any]) -> str:
    """Describe the gate's actual reason without collapsing distinct scopes."""
    return recovery_issue_identity.blocker_message(row)


def approved_criteria_instruction() -> str:
    """Guidance only: approved contracts and evidence gates remain unchanged."""
    return (
        "逐项按已批准的check_id、完整scope、pass_criteria、适用规则及项目验证政策核对义务。"
        "检查展示名称、历史finding、后续报告或新增样本名称不能扩大通过标准。"
        "批准标准是静态核对或源码语义Review时，以本轮实际允许的源码审查和逻辑验证提供证据，"
        "不得额外把C#编译、Unity运行、真实序列化或设备操作加成该静态检查的必需实施前提。"
        "若原pass_criteria明确要求实际实例结果，则样本已编写、静态脚本PASS或文档完成不能替代；"
        "未满足时保留原检查skipped/failed及完整身份，不修改phase、required或通过标准。"
        "若剩余动作按项目政策须由用户或专用执行器完成，明确现成入口、参数、预期输出和执行者；"
        "不要把等待该执行结果写成再次修改业务代码的理由，也不得擅自执行未授权编译。"
        "原标准已明确将缺历史包或人工结果留到acceptance时，分别完成并记录允许的静态Review，"
        "将真实包、运行和覆盖升级继续留在对应验收义务，不能反向添加为静态Review的缺口。"
        "只有实际证据满足本项原通过标准才可报告passed；此提示不会自动通过检查或批准人工验收。"
    )


def recovery_prompt(task: dict[str, Any], *, issue_ids=None) -> str:
    """Expose all recorded blocking identities as guidance, never new evidence.

    This projection neither scans nor changes a result or gate. Callers refresh
    checkResults when current observations are required; normal gates still
    recompute their own evidence before continuing.
    """
    execution = task.get("execution")
    execution = execution if isinstance(execution, dict) else {}
    contract = execution.get("checkResults")
    contract = contract if isinstance(contract, dict) else {}
    rows = contract.get("items")
    if not isinstance(rows, list):
        return ""
    gaps = []
    by_identity = {}
    for row in recovery_issue_identity.annotate_rows([row for row in rows if isinstance(row, dict)]):
        if issue_ids is not None and row.get("recovery_issue_id") not in issue_ids:
            continue
        if not isinstance(row, dict) or row.get("route") != "blocking":
            continue
        gap = {key: copy.deepcopy(row.get(key)) for key in (
            "check_id", "scope", "source", "status", "reason", "next_action")}
        binding = row.get("binding")
        gap["binding"] = ({key: copy.deepcopy(binding.get(key)) for key in (
            "phase", "required", "pass_criteria")} if isinstance(binding, dict) else None)
        gap["recovery_issue_id"] = row["recovery_issue_id"]
        if row.get("reason_category"):
            gap["reason_category"] = row["reason_category"]
        record = {key: copy.deepcopy(row.get(key)) for key in (
            "record_id", "verification_index", "status", "reason_category", "reason")}
        previous = by_identity.get(gap["recovery_issue_id"])
        if previous is None:
            by_identity[gap["recovery_issue_id"]] = (gap, record)
            gaps.append(gap)
        else:
            # Only nonfailed evidence gaps share an ID. Keep each source row
            # visible while asking the model to repair the obligation once.
            existing, first_record = previous
            existing.setdefault("ledger_records", [first_record]).append(record)
    if not gaps:
        return ""
    return (
        "服务端记录的检查缺口（完整身份；继续前仍按当前证据重算门禁）：\n"
        "check_id 与 scope 必须逐字原样保留；同 ID 的多个范围分别核对，不合并或自动删除。"
        "复核 checks[].id 与实施 verification 的 (check_id, scope) 是两种身份："
        "新增缺口的 checks[].id 必须逐字使用下列 recovery_issue_id，不能直接用 check_id 代替。"
        "旧阻塞清单中的所有原 id 仍须原样输出，每个 id 仅出现一次，不得改名、遗漏或用新 ID 替换；"
        "若旧项已使用同一 recovery_issue_id，则复用该 id 一次；服务端已归一的别名不得再次新增。"
        "未由服务端确认归属的旧 id 仍保留，不按相似措辞猜测归并或关闭。"
        "不同缺口不能合并，checks[].id 不得重复；finding/evidence 中写明原 check_id 与完整 scope。"
        "实施 verification 继续使用原 check_id 和 scope，不得把 recovery_issue_id 写入 verification.check_id。"
        "source=required_contract 且有 binding 表示该精确检查尚缺对应结果，不表示专项脚本已失败。"
        "此类检查在取得满足原 pass_criteria 的本轮实际证据前保持 actionable；"
        "可在当前授权允许的只读核实或实施中完成检查，并通过 verification 提交精确绑定、"
        "带当前执行证据的新结果；仅把只读复核状态写成 resolved 不能替代账本。"
        "仅有同 ID 的其他 scope、脚本总 PASS 或源码说明不能自动覆盖此缺口；"
        "同一命令覆盖多个范围也须逐项证明覆盖，禁止复制通过结论。"
        "reason_category 区分实际失败、缺结果、缺证据及证据过期；它只决定处理路径，不代表通过。"
        "同一完整范围的非failed缺证据行可共享一个恢复ID，ledger_records保留各原记录；"
        "这是同一检查的一项补证工作，不删除账本，也不合并独立真实failed。"
        "missing_result/missing_evidence/stale_evidence 优先按批准范围实际检查并补齐本项账本，"
        "不要只重复描述同一缺口，也不要把它自动转成人工验收。"
        "其他 blocking 行按 reason 和 next_action 处理；真实 failed、旧账本及失败历史保留，"
        "不得把失败改为缺项或用模型 resolved 豁免。人工/设备验收仍按原批准门禁执行，不由此提示放行。\n"
        + json.dumps(gaps, ensure_ascii=False, indent=2)
    )


def recheck_evidence_prompt(task: dict[str, Any], *, issue_ids=None) -> str:
    """Expose current required-check records beside historical recovery issues.

    Callers refresh the server projection and protect its snapshot. This helper
    does no scanning, freshness recomputation, issue closure or state mutation.
    A ledger row is attached only when its index, full identity and content
    digest agree with the projection; unrelated records cannot supply proof.
    """
    execution = task.get("execution")
    execution = execution if isinstance(execution, dict) else {}
    contract = execution.get("checkResults")
    contract = contract if isinstance(contract, dict) else {}
    rows = contract.get("items")
    if not isinstance(rows, list):
        return ""
    result = execution.get("result")
    result = result if isinstance(result, dict) else {}
    ledger = result.get("verification")
    ledger = ledger if isinstance(ledger, list) else []
    projected = []
    for row in recovery_issue_identity.annotate_rows([row for row in rows if isinstance(row, dict)]):
        if issue_ids is not None and row.get("recovery_issue_id") not in issue_ids:
            continue
        if not isinstance(row, dict):
            continue
        binding = row.get("binding")
        if (not isinstance(binding, dict) or binding.get("required") is not True
                or binding.get("phase") != "implementation"):
            continue
        item = {key: copy.deepcopy(row.get(key)) for key in (
            "check_id", "scope", "check", "status", "route", "source", "freshness",
            "reason", "next_action", "binding",
            "verification_index", "record_id")}
        index = row.get("verification_index")
        original = ledger[index] if type(index) is int and 0 <= index < len(ledger) else None
        exact = (isinstance(original, dict) and bool(row.get("record_id"))
                 and row["record_id"] == _digest(original)
                 and all(original.get(key) == row.get(key) == binding.get(key)
                         for key in ("check_id", "scope")))
        item["ledger_match"] = ("exact" if exact else "missing"
                                if row.get("source") == "required_contract" and index is None
                                else "mismatch")
        item["verification_record"] = ({key: copy.deepcopy(original.get(key)) for key in (
            "check_id", "scope", "check", "status", "command", "evidence", "result",
            "verification_context")} if exact else None)
        projected.append(item)
    if not projected:
        return ""
    traceability = contract.get("traceability")
    traceability = traceability if isinstance(traceability, dict) else {}
    payload = {"basis": copy.deepcopy(contract.get("basis")),
               "counts": copy.deepcopy(contract.get("counts")),
               "contract_errors": copy.deepcopy(traceability.get("contract_errors") or []),
               "required_implementation_checks": projected}
    return (
        "当前服务端必需实施检查与原始账本证据（包括已补齐的检查；用于实施收尾及复核旧阻塞）：\n"
        "旧阻塞中的“缺少对应结果”及此前反馈描述的是历史状态，必须对照下列当前完整账本重新判断，"
        "不能无视已补齐记录而继续判定缺项。完整身份是精确 (check_id, scope)，同 ID 的不同范围分别核对。"
        "verification_record 是与投影索引、完整身份及记录摘要一致的原始检查记录；"
        "专项脚本 stdout 是否打印 scope，与实施 verification 账本是否具有完整 scope 是两回事，"
        "不得仅因脚本输出只有短 ID 就认定账本缺少 scope。"
        "关闭旧缺项须逐原阻塞 ID 给出 resolved 的具体依据：对应完整身份存在，ledger_match=exact，"
        "route=passed、freshness.status=current，且实际 evidence/command/result 及 verification_context "
        "支持当前 pass_criteria；按所在阶段授权核对引用的源码或执行输出，"
        "不因历史缺项描述而重复实施已具备当前有效证据的工作。"
        "这些状态本身不能代替证据，source=reported 仍是执行记录，不冒称服务端独立实测或运行验收。"
        "ledger_match=missing/mismatch、陈旧或未知 freshness、缺少有效证据、仍然 failed/blocking "
        "及契约错误均须保留并说明下一步；不把缺口写成 resolved，不用另一 scope 或脚本总 PASS 代替。"
        "每个旧阻塞 ID 原样保留且只输出一次；同 ID 多 scope 不合并，新增缺口按 recovery_issue_id 规则输出。"
        "本投影不直接关闭任何 issue、不改原状态、旧账本或失败历史；"
        "Review、编译、设备、SDK/Firebase 和升级人工验收仍按原批准门禁继续。\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
    )


def _traceability(task: dict[str, Any], contract: dict[str, Any],
                  rows: list[dict[str, Any]], cases: list[Any], errors: list[str],
                  current_context: Any, rules: task_rules.ReadSnapshot) -> dict[str, Any]:
    digest = rules.digest
    approval = task.get("verification")
    approval = approval if isinstance(approval, dict) else {}
    checked = approval.get("checks")
    checked = checked if isinstance(checked, list) else []
    expected_case_digest = verification_results.manual_cases_digest(cases, digest)
    manual = []
    for index, case in enumerate(cases):
        if not isinstance(case, dict):
            continue
        try:
            rule_ids = rules.resolve_rule_ids(case.get("rule_ids", []))
        except ValueError:
            rule_ids = []
        recorded = approval.get("approved") is True and index < len(checked) and checked[index] is True
        freshness = {"status": "not_run", "reasons": []}
        if recorded:
            freshness = verification_results.evidence_freshness(approval.get("verification_context"), current_context)
            if approval.get("ruleContractDigest") != digest:
                freshness = {"status": "stale", "reasons": ["人工验收未绑定当前需求规则版本", *freshness["reasons"]]}
            if not approval.get("case_digest"):
                freshness["reasons"].append("人工验收缺少用例版本记录")
                if freshness["status"] == "current":
                    freshness["status"] = "unknown"
            elif approval["case_digest"] != expected_case_digest:
                freshness = {"status": "stale", "reasons": ["人工验收用例已变化", *freshness["reasons"]]}
        manual.append({"index": index, "title": _text(case.get("title")),
                       "expected": _text(case.get("expected")), "required": case.get("required") is not False,
                       "rule_ids": rule_ids, "approval_recorded": recorded,
                       "status": "pending" if not recorded else "approved" if freshness["status"] == "current"
                                 else "stale" if freshness["status"] == "stale" else "unverified",
                       "source": _text(approval.get("source")) or "manual",
                       "evidence": _evidence(approval.get("note")) if recorded else [],
                       "freshness": freshness})
    rules = []
    mapped_rows = set()
    for rule in contract.get("rules", []):
        linked_checks, gaps = [], []
        for check in contract.get("checks", []):
            if rule["id"] not in check["rule_ids"]:
                continue
            matches = [row for row in rows if row["check_id"] == check["check_id"] and row["scope"] == check["scope"]]
            mapped_rows.update(row["record_id"] for row in matches)
            projections = [{key: copy.deepcopy(row.get(key)) for key in (
                "record_id", "verification_index", "status", "source", "route", "reason", "evidence", "freshness")}
                for row in matches]
            linked_checks.append({**copy.deepcopy(check), "row_ids": [row["record_id"] for row in matches],
                                  "rows": projections})
            if not matches:
                kind = "必需" if check["required"] else "可选"
                gaps.append(f"{check['check_id']} / {check['scope']}：{kind}检查缺少当前结果。")
            for row in matches:
                if row["route"] in {"blocking", "verification"}:
                    gaps.append(f"{check['check_id']} / {check['scope']}：{row['reason']}")
        linked_manual = [copy.deepcopy(case) for case in manual if rule["id"] in case["rule_ids"]]
        for case in linked_manual:
            if case["status"] != "approved":
                reasons = "；".join(case["freshness"]["reasons"]) or "尚无当前版本的验收通过记录"
                kind = "必需" if case["required"] else "可选"
                gaps.append(f"{kind}人工用例 {case['index'] + 1}：{reasons}。")
        if not linked_checks and not linked_manual:
            gaps.append("本规则尚未关联检查或人工验收用例，不能由需求文字推断已有验证。")
        routes = {row["route"] for check in linked_checks for row in check["rows"]}
        state = ("blocked" if errors or "blocking" in routes else "unmapped" if not linked_checks and not linked_manual
                 else "pending" if gaps else "recorded")
        rules.append({"rule_id": rule["id"], "statement": rule["statement"],
                      "expected_behavior": rule["expected_behavior"], "source": rule["source"],
                      "applies_to": copy.deepcopy(rule["applies_to"]), "excludes": copy.deepcopy(rule["excludes"]),
                      "checks": linked_checks, "manual_cases": linked_manual,
                      "gaps": list(dict.fromkeys(gaps)), "state": state})
    return {"rule_contract_digest": digest, "status": contract.get("status", "legacy"),
            "rules": rules, "contract_errors": list(dict.fromkeys(errors)),
            "unmapped_check_ids": [row["record_id"] for row in rows
                                   if row["record_id"] not in mapped_rows and row["verification_index"] is not None],
            "unmapped_manual_case_indexes": [case["index"] for case in manual if not case["rule_ids"]]}


def _rule_requirements(task: dict[str, Any], result: dict[str, Any]):
    rules = task_rules.ReadSnapshot(task)
    binding_errors = rules.binding_errors()
    contract_errors = list(binding_errors)
    rule_digest = rules.digest
    if rule_digest and result.get("rule_contract_digest") != rule_digest:
        contract_errors.append("实施结果未关联当前需求规则版本，需按当前规则重新核实已有实现；原结果保留。")
    # Never traverse unvalidated persisted rules. A damaged/legacy record gets
    # an explicit contract error above, not an exception or invented binding.
    rule_contract = rules.view() or {}
    manual_cases = result.get("manual_cases") or []
    if not isinstance(manual_cases, list):
        contract_errors.append("人工验收用例记录无效，需核对当前结果；原记录保留。")
        manual_cases = []
    for case in manual_cases:
        refs = case.get("rule_ids", []) if isinstance(case, dict) else []
        try:
            rules.resolve_rule_ids(refs)
        except ValueError:
            contract_errors.append("人工验收用例引用了无效需求规则，需核对关联；原用例保留。")
            break
    return rules, rule_contract, manual_cases, contract_errors


def _required_rows(task_id, basis, checks, rules, rule_contract, contract_errors):
    rows = []
    # Contract issues are server-created rows, not fabricated ledger failures.
    # Keep raw results intact and expose missing required work to every gate.
    def required_row(identity, scope, reason, route, binding=None):
        check = {"check_id": identity, "scope": scope, "check": identity,
                 "status": "skipped", "command": "", "result": reason, "evidence": ""}
        rows.append({"verification_index": None, "record_id": _digest(check),
                     "identity": _digest([task_id, identity, scope]), "task_id": task_id,
                     **check, "source": "required_contract", "route": route, "reason": reason,
                     "next_action": (binding or {}).get("pass_criteria") or reason,
                     "evidence": [], "spec": None, "binding": binding,
                     "freshness": {"status": "missing", "reasons": [reason]},
                     "reason_category": ("pending_acceptance" if route == "verification" else
                                         "missing_result" if binding else "contract_invalid"),
                     "context": {"task_id": task_id, "current": copy.deepcopy(basis), "reported": {}}})
    for index, message in enumerate(dict.fromkeys(contract_errors)):
        required_row(f"task_rules.contract.{index}", "需求规则与结果关联", message, "blocking")
    if not rules.binding_errors():
        seen = {(item["check_id"], item["scope"]) for item in checks if isinstance(item, dict)
                and isinstance(item.get("check_id"), str) and isinstance(item.get("scope"), str)}
        for check in rule_contract.get("checks", []):
            if not check["required"] or (check["check_id"], check["scope"]) in seen:
                continue
            binding = rules.check_binding(check["check_id"], check["scope"])
            route = "blocking" if check["phase"] == "implementation" else "verification"
            required_row(check["check_id"], check["scope"],
                         "已确认的必需检查尚无结果；未执行不代表通过。", route, binding)
    return rows


def required_contract_rows(task: dict[str, Any], result: dict[str, Any], context: dict[str, Any]) -> list[dict[str, Any]]:
    """Recompute synthetic requirements without projecting the full ledger twice.

    Used to reject omitted/forged/stale synthetic rows during manual-case
    routing. Rule schema, history, lineage, result version and case references
    are freshly validated on every call, exactly as in the complete projection.
    """
    rules, contract, _, errors = _rule_requirements(task, result)
    checks = result.get("verification")
    checks = checks if isinstance(checks, list) else []
    basis = {key: str(context.get(key) or "") for key in baseline_log_checks.BASIS_KEYS}
    rows = _required_rows(_text(task.get("id")), basis, checks, rules, contract, errors)
    return _annotate_recovery_rows(rows)


def recovery_step(row: dict[str, Any]) -> str:
    """Explain the current server gate without reclassifying its raw result."""
    route, reason = row.get("route"), row.get("reason_category")
    if route == "passed":
        return "complete"
    if route == "verification":
        return "acceptance"
    if route == "notice":
        return "history" if reason == "superseded_check" else "maintenance"
    if reason in {"contract_invalid", "invalid_result"}:
        return "check_contract"
    if row.get("status") == "failed":
        return "repair"
    if (director_check_recovery.required_review_binding(row.get("binding")) and not row.get("spec")
            or row.get("missing_executor") == "independent_review"
            and director_check_recovery.separate_review_required(row.get("binding"))):
        return "independent_review"
    if reason in {"missing_result", "missing_evidence", "stale_evidence"}:
        return "refresh_evidence"
    return "investigate"


def _annotate_recovery_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = recovery_issue_identity.annotate_rows(rows)
    for row in rows:
        row["next_step"] = recovery_step(row)
        if row["next_step"] == "independent_review":
            row["next_action"] = "接续独立审查并登记本项当前证据；未审查不代表业务代码需要重复实现。"
    return rows


def _retire_replaced_rows(rows, checks, rules, contract, contract_errors, current_context):
    """Project proven approved replacement chains without merging identities.

    Only the current validated contract grants replacement authority. A model
    row's ``supersedes``/route fields, or a pass elsewhere in the same scope,
    cannot retire anything. Each historical edge needs its own approval proof.
    """
    if contract_errors or contract.get("status") != "confirmed" or rules.binding_errors():
        return
    current_context = current_context if isinstance(current_context, dict) else {}
    reuse_revision = _text(current_context.get("reuse_context_revision"))
    # Ordinary full-source freshness predates external-material fingerprints.
    # Retiring a different failed identity requires that stronger current basis.
    if not reuse_revision:
        return
    try:
        replacements = rules.approved_check_replacements()
    except ValueError:
        return  # Missing or ambiguous approval history cannot release old gates.
    by_identity = {}
    for row in rows:
        index = row.get("verification_index")
        original = checks[index] if type(index) is int and 0 <= index < len(checks) else None
        if (not isinstance(original, dict)
                or not isinstance(original.get("check_id"), str)
                or not isinstance(original.get("scope"), str)):
            continue
        # Use the explicit raw pair; display identities may normalize text or
        # generate a legacy ID, neither of which establishes replacement scope.
        identity = (original["check_id"], original["scope"])
        by_identity.setdefault(identity, []).append((row, original))
    for old, proof in replacements.items():
        identity = proof["target"]
        candidates = by_identity.get(identity, [])
        # Ambiguous/conflicting duplicate results must first be reconciled by
        # the ledger's existing evidence rules, never selected for convenience.
        if len(candidates) != 1:
            continue
        replacement, original = candidates[0]
        binding = rules.check_binding(*identity)
        recorded = original.get("verification_context")
        if (not binding or replacement.get("binding") != binding
                or original.get("status") != "passed" or replacement.get("route") != "passed"
                or replacement.get("freshness", {}).get("status") != "current"
                or not _text(original.get("evidence")) or not isinstance(recorded, dict)
                or not _text(recorded.get("run_id"))
                or recorded.get("rule_contract_digest") != rules.digest
                or recorded.get("reuse_context_revision") != reuse_revision):
            continue
        for row, old_original in by_identity.get(old, []):
            if old_original.get("status") not in ("passed", "failed", "skipped"):
                continue
            row["route"] = "notice"
            row["reason_category"] = "superseded_check"
            path = [proof["approval_chain"][0]["from"],
                    *[edge["to"] for edge in proof["approval_chain"]]]
            description = " → ".join(f"{item['check_id']}（{item['scope']}）" for item in path)
            row["reason"] = (
                f"当前批准契约及完整历史已确认替代链：{description}；"
                "替代检查具有当前有效的通过证据。原状态与失败记录保留，不再作为当前门禁。")
            row["next_action"] = (
                f"按替代检查 {identity[0]}（{identity[1]}）的当前证据继续；"
                "保留原账本，不把原失败记为修复或通过。")
            row["superseded_by"] = {
                "check_id": identity[0], "scope": identity[1],
                "record_id": replacement["record_id"],
                "verification_index": replacement["verification_index"],
                "rule_contract_digest": rules.digest,
                "evidence": copy.deepcopy(replacement["evidence"]),
                "approval_chain": copy.deepcopy(proof["approval_chain"]),
            }


def build(task: dict[str, Any], result: dict[str, Any], context: dict[str, Any], *,
          assessments: Any = (), verification_context: Any = None) -> dict[str, Any]:
    """Project every ledger row independently; this function does no scanning.

    ``assessments`` is a trusted server argument, not a field from an Agent
    result. Callers must perform current scope and ignored-input freshness
    checks before supplying it (the existing baseline assessors provide those
    checks). Exact basis, task (when recorded) and full-row signatures are
    checked again here. A typed spec alone never changes a failed row's route.
    ``verification_context`` is a separately observed content revision from the
    same runner-owned helper that recorded each check, not the Git-status digest.
    """
    task_id = _text(task.get("id"))
    basis = {key: str(context.get(key) or "") for key in baseline_log_checks.BASIS_KEYS}
    if isinstance(assessments, dict):
        observations = [assessments] if "kind" in assessments else list(assessments.values())
    elif isinstance(assessments, (list, tuple)):
        observations = list(assessments)
    else:
        observations = []
    observations = [item for item in observations if isinstance(item, dict)
                    and isinstance(item.get("kind"), str) and item["kind"] in _ASSESSORS
                    and (not item.get("task_id") or item.get("task_id") == task_id)]
    checks = result.get("verification")
    checks = checks if isinstance(checks, list) else []
    rows = []
    rules, rule_contract, manual_cases, contract_errors = _rule_requirements(task, result)
    rule_digest = rules.digest
    for index, original in enumerate(checks):
        # Malformed entries also stay visible and blocking; they cannot silently
        # disappear merely because the old result did not obey the schema.
        item = original if isinstance(original, dict) else {}
        identity = verification_results.verification_identity(item)
        scope = item.get("scope") if isinstance(item.get("scope"), str) else ""
        label = _text(item.get("check")) or identity
        status = item.get("status", "unknown")
        missing_review_receipt = False
        source = "reported"
        evidence = _evidence(item.get("evidence"))
        matched = next((observed for observed in observations
                        if _ASSESSORS[observed["kind"]].matches(item, observed, basis)), None)
        binding = rules.check_binding(item.get("check_id"), item.get("scope"))
        # An approved implementation requirement outranks observations about
        # baseline scope or manual diagnostics. Its exact obligation remains.
        if (binding and binding["required"]
                and (binding["phase"] == "implementation" or binding.get("original_phase") == "implementation")):
            matched = None
        elif (matched and matched["kind"] == check_baselines.KIND
              and (not binding or binding.get("required") is not False)):
            matched = None
        current_context = dict(verification_context) if isinstance(verification_context, dict) else {}
        if rule_digest:
            current_context.setdefault("rule_contract_digest", rule_digest)
        check_context = verification_results.context_for_check(current_context, item, binding=binding)
        freshness = verification_results.evidence_freshness(item.get("verification_context"),
                                                             check_context, require_run=True)
        if status == "failed" and (binding or {}).get("preflight_spec"):
            invalidation = check_baselines.preflight_problem(task, binding, item, basis, freshness)
            if invalidation:
                evidence.append("首次实施前回执未复用：" + invalidation)
                matched = None
            elif matched and matched["kind"] != check_baselines.KIND:
                matched = None
            elif matched:
                evidence.append("已复用同一检查器与完整输入的首次实施前回执。")
        if matched and matched["kind"] == check_baselines.KIND:
            # Classification can precede other scans. A dependency (including
            # an ignored file) may change without changing the Git basis; the
            # latest runner-owned input observation must still certify this row.
            try:
                eligible = bool(binding and binding.get("required") is False
                                and binding.get("phase") == "implementation"
                                and binding.get("baseline_policy") == "record_if_unchanged"
                                and check_dependencies.declaration(binding))
            except (TypeError, ValueError):
                eligible = False
            if not eligible or freshness["status"] != "current" or not _text(item.get("evidence")):
                matched = None
        if status == "failed" and matched:
            assessor = _ASSESSORS[matched["kind"]]
            route = assessor.route(item, matched) if hasattr(assessor, "route") else "notice"
            source = "observed"
            if route == "verification":
                reason_category = "pending_acceptance"
                reason = "服务端实际复跑确认该诊断要求人工升级验证；原 failed、风险命中与必需验收门禁保留。"
                next_action = "完成详细用例、多版本升级 Review 和候选包覆盖升级验证；记录真实结果后由人工验收。"
            else:
                reason_category = "out_of_scope"
                reason = ("服务端核对批准依赖与实施前基线一致，按批准范围保留为历史问题；原失败记录保留。"
                          if matched["kind"] == check_baselines.KIND else
                          "服务端实际复跑及范围核对确认属于本任务范围外的既有失败；原失败记录保留。")
                next_action = "继续本任务的 Review 与人工验收；范围外的问题单独保留，不视为已修复。"
            evidence += _evidence(matched.get("evidence"))
            freshness = {"status": "current", "reasons": []}
        elif status == "failed":
            reason_category = "failed"
            route = "blocking"
            reason = "检查仍有失败，尚无当前服务端证据可解除它对本任务的阻塞。"
            next_action = f"核对“{label}”的首个失败及适用范围，处理后重跑并保留新的执行证据。"
        elif status == "skipped":
            freshness = {"status": "not_run", "reasons": []}
            required_now = bool(binding and binding["required"] and binding["phase"] == "implementation")
            route = "blocking" if required_now else "verification"
            reason_category = "missing_result" if required_now else "pending_acceptance"
            reason = ("这是已确认规则要求的实施自检，尚未完成；不能当成普通待验收。" if required_now else
                      "这项检查尚未执行，需要按任务验收要求复测；未执行不代表通过。")
            next_action = (f"完成“{label}”并记录结果；通过标准：{binding['pass_criteria']}" if required_now else
                           f"执行“{label}”对应的验收步骤，记录当前版本、实际结果和异常。")
            if binding and binding.get("timing_amendment"):
                reason = "用户已明确将此项安排到提交后必需验收；原 skipped 和未验证记录保留，不代表通过。"
                next_action = f"提交并绑定候选包后执行“{label}”；通过标准：{binding['pass_criteria']}"
        elif status == "passed":
            recorded = item.get("verification_context")
            recorded = recorded if isinstance(recorded, dict) else {}
            stale_required = bool(binding and binding["required"]
                                  and recorded.get("rule_contract_digest") != rule_digest)
            if stale_required:
                reason_category = "stale_evidence"
                freshness = {"status": "stale" if recorded.get("rule_contract_digest") else "unknown",
                             "reasons": ["检查未绑定当前需求规则版本", *freshness["reasons"]]}
                route = "blocking" if binding["phase"] == "implementation" else "verification"
                reason = "原通过记录未绑定当前需求规则版本，不能用本轮结果的整体版本替代该项执行证据；原 passed 保留。"
                next_action = f"按当前规则重新核实“{label}”并记录本项结果；通过标准：{binding['pass_criteria']}"
            elif binding and binding["required"] and not _text(item.get("evidence")):
                reason_category = "missing_evidence"
                # A command or a reported pass cannot stand in for an actual
                # result. Manual/source checks need evidence, not a shell command.
                route = "blocking" if binding["phase"] == "implementation" else "verification"
                reason = "必需检查的通过记录缺少有效执行证据，不能仅凭 passed 或命令视为通过；原 passed 保留。"
                next_action = f"核实“{label}”并记录实际检查结果或人工观察证据；通过标准：{binding['pass_criteria']}"
            elif binding and binding["required"] and freshness["status"] != "current":
                reason_category = "stale_evidence" if freshness["status"] == "stale" else "missing_evidence"
                route = "blocking" if binding["phase"] == "implementation" else "verification"
                reason = "原通过记录缺少当前有效的源码/执行依据：" + "；".join(freshness["reasons"]) + "；原 passed 保留。"
                next_action = f"按当前源码重新核实“{label}”并记录本项结果；通过标准：{binding['pass_criteria']}"
            elif (director_check_recovery.required_review_binding(binding)
                  and recorded.get("executor") != "independent_review"
                  or director_check_recovery.missing_separate_review(task, binding, recorded, current_context)):
                missing_review_receipt = True
                reason_category = "missing_evidence"
                route = "blocking"
                freshness = {"status": "unknown", "reasons": ["缺少独立 Review 执行回执"]}
                reason = "原结果缺少独立 Review 执行回执，原通过记录保留。"
                next_action = "由独立 Reviewer 按本项批准标准提供当前证据。"
            else:
                reason_category = "passed"
                route = "passed"
                reason = "当前执行记录报告通过；来源仍标为 reported，不冒称服务端独立实测。"
                next_action = "按本任务验收清单继续，仍需完成尚未验证的必测项。"
        else:
            reason_category = "invalid_result"
            route = "blocking"
            reason = "检查结果缺失或状态无效，不能据此继续。"
            next_action = f"为“{label}”补齐有效的检查结果与执行证据，保留原记录。"
        raw_context = item.get("verification_context")
        reported_context = copy.deepcopy(raw_context) if isinstance(raw_context, dict) else {}
        root = Path(basis["worktree"]) if basis["worktree"] else None
        rows.append({
            "verification_index": index, "record_id": _digest(original),
            "identity": _digest({"task_id": task_id, "check_id": identity, "scope": scope}),
            "task_id": task_id, "check_id": identity, "scope": scope, "check": label,
            "status": copy.deepcopy(status), "source": source, "route": route,
            "reason_category": reason_category,
            "reason": reason, "next_action": next_action,
            "evidence": list(dict.fromkeys(evidence)), "command": _text(item.get("command")),
            "freshness": freshness,
            **({"missing_executor": "independent_review"} if missing_review_receipt else {}),
            "spec": check_specs.request(item, root),
            "binding": binding,
            "context": {"task_id": task_id, "current": copy.deepcopy(basis), "reported": reported_context},
        })
    _retire_replaced_rows(rows, checks, rules, rule_contract, contract_errors, verification_context)
    rows.extend(_required_rows(task_id, basis, checks, rules, rule_contract, contract_errors))
    rows = _annotate_recovery_rows(rows)
    counts = {route: sum(row["route"] == route for row in rows) for route in _ROUTES}
    return {"schema_version": SCHEMA_VERSION, "task_id": task_id, "basis": basis,
            "items": rows, "counts": counts, "can_continue": counts["blocking"] == 0,
            "traceability": _traceability(task, rule_contract, rows, manual_cases,
                                           contract_errors, verification_context, rules)}
