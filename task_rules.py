"""Versioned task rules and check intent, separate from execution evidence.

Models may propose rules. Only the controller's explicit Plan/direct approval
calls ``confirm``. A rule binding never passes, waives or rewrites a check.
"""
from __future__ import annotations

import copy
import hashlib
import html
import json
import re
from typing import Any

from codex_output import parse_structured_output
import check_dependencies
import check_specs
import review_obligations


_ID = {"type": "string", "pattern": r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"}
_TEXT = {"type": "string", "minLength": 1, "maxLength": 4000}
_STRINGS = {"type": "array", "maxItems": 32, "items": _TEXT}
_RULE_FIELDS = {"id", "statement", "applies_to", "excludes", "expected_behavior", "source"}
_CHECK_FIELDS = {"check_id", "rule_ids", "scope", "phase", "required", "pass_criteria"}


class RuleChangeNeedsSource(ValueError):
    """A valid proposal changes existing rules without explaining the change."""

    def __init__(self, conflicts: list[dict]):
        self.conflicts = copy.deepcopy(conflicts)
        identities = "、".join(item["rule_id"] for item in self.conflicts)
        super().__init__("规则内容有变化，但缺少本次调整依据：" + identities)


def _rule_comparison(rule: dict) -> dict:
    """Normalize only outer whitespace and already unordered rule conditions.

    Keep stored text and the historical digest algorithm unchanged. Identifiers
    still pass the strict schema before this comparison; wording is not inferred
    to be equivalent merely because it looks similar.
    """
    value = {key: rule[key].strip() for key in ("id", "statement", "expected_behavior", "source")}
    for key in ("applies_to", "excludes", "supersedes"):
        value[key] = sorted(item.strip() for item in rule.get(key, []))
    return value


def proposal_schema() -> dict:
    """Stored-output schema; status, digest and approval are server-owned."""
    return copy.deepcopy({
        "type": "object", "additionalProperties": False, "required": ["rules", "checks"],
        "description": "Proposed cumulative task rules and check intent, never confirmation or execution evidence. Preserve previous IDs; omitted rules/checks carry forward. Replacing a rule requires supersedes and a source explanation; changing the same ID requires an updated source explanation.",
        "properties": {
            "rules": {"type": "array", "maxItems": 100, "items": {
                "type": "object", "additionalProperties": False, "required": sorted(_RULE_FIELDS),
                "properties": {"id": _ID, "statement": _TEXT, "applies_to": _STRINGS,
                    "excludes": _STRINGS, "expected_behavior": _TEXT,
                    "source": {**_TEXT, "description": "User wording or code/source reference and any change explanation. This is provenance, not server-observed verification evidence."},
                    "supersedes": {"type": "array", "maxItems": 100, "items": _ID}},
            }},
            "checks": {"type": "array", "maxItems": 200, "items": {
                "type": "object", "additionalProperties": False, "required": sorted(_CHECK_FIELDS),
                "properties": {"check_id": _ID,
                    "rule_ids": {"type": "array", "minItems": 1, "maxItems": 100, "items": _ID},
                    "scope": _TEXT, "phase": {"type": "string", "enum": ["implementation", "acceptance"]},
                    "required": {"type": "boolean"}, "pass_criteria": _TEXT,
                    "executor": {"anyOf": [{"type": "string",
                        "enum": ["local_check", "independent_review", "manual_acceptance"]}, {"type": "null"}],
                        "description": "Who must produce the evidence: local_check for implementation checks, independent_review for a mandatory separate reviewer, manual_acceptance for runtime/device acceptance. null preserves legacy routing. This declaration never proves completion or waives failures."},
                    "supersedes": {"type": "array", "maxItems": 32, "items": {
                        "type": "object", "additionalProperties": False,
                        "required": ["check_id", "scope"],
                        "properties": {"check_id": _ID, "scope": _TEXT}},
                        "description": "List only distinct old (check_id, scope) pairs retired by this proposal. For a new check or an update to the same pair, use []. Give the source of a changed criterion in change_reason. A replacement requires change_reason, preserves requiredness, phase and covered rules, and awaits approval."},
                    "change_reason": {"anyOf": [{"type": "string", "maxLength": 4000}, {"type": "null"}],
                        "description": "Existing user decision or source explaining a changed criterion or the replacement of an old check. Use null when unchanged. Not approval or execution evidence."},
                    "input_dependencies": {"anyOf": [{
                        "type": "object", "additionalProperties": False,
                        "required": ["paths", "complete"],
                        "properties": {
                            "paths": {"type": "array", "minItems": 1, "maxItems": 128,
                                      "items": {"type": "string", "minLength": 1, "maxLength": 1024}},
                            "complete": {"type": "boolean"}}}, {"type": "null"}],
                        "description": "Complete approved file/directory dependencies of this check, including its checker, configuration, resources and consumers. Paths are exact repository-relative paths; directories include ignored and new files recursively. null or complete=false keeps whole-worktree freshness. Never narrow inputs merely to avoid a failing/stale result."},
                    "preflight_spec": {"anyOf": [{
                        "type": "object", "additionalProperties": False, "required": ["type", "args"],
                        "properties": {"type": {"type": "string", "enum": [check_specs.LOG_TYPE]},
                                       "args": {"type": "object", "additionalProperties": False,
                                                "required": ["scope"], "properties": {
                                                    "scope": {"type": "string", "enum": ["all"]}}}}}, {"type": "null"}],
                        "description": "Optional controller preflight for a repository-wide maintenance log scan. Requires approved optional local implementation check, record_if_unchanged, and complete inputs including Doc and the pinned scanner. Use null for other checks."},
                    "historical_sources": {"anyOf": [{"type": "object", "additionalProperties": False,
                        "required": ["revisions", "paths"], "properties": {
                            "revisions": {"type": "array", "minItems": 1, "maxItems": 16,
                                "items": {"type": "string", "pattern": "^(task_start|[0-9a-f]{40}|[0-9a-f]{64})$"}},
                            "paths": {"type": "array", "minItems": 1, "maxItems": 32, "items": _TEXT}}},
                        {"type": "null"}], "description": "Historical source comparison required by this implementation check. Declare exact repository-relative inputs and full Git commit IDs (or task_start). Null when inapplicable. This only collects source evidence, never a passing check."},
                    "baseline_policy": {"type": "string", "enum": ["block", "record_if_unchanged"],
                        "description": "Default block. record_if_unchanged applies only to optional deterministic local checks with complete approved input_dependencies, including the checker and every input. Server comparison against the fixed pre-implementation baseline may record unchanged failures separately, never as passed. Required implementation and acceptance checks cannot use this exclusion; external/runtime inputs are not covered."}},
            }},
        },
    })


def schema_for_rules(schema: dict, *, enabled: bool, discussion: bool = False,
                     digest: str = "") -> dict:
    """Make new request fields native-strict without changing stored schemas."""
    result = copy.deepcopy(schema)
    properties = result.get("properties", {})
    if discussion and "rule_contract" in properties:
        # One owner for stored proposals and generated requests. Inline copies
        # must not silently keep an older check contract after a rule update.
        properties["rule_contract"] = proposal_schema()
    required = list(result.get("required", []))
    if discussion and "local_check_input_reviews" in properties:
        required = list(dict.fromkeys([*required, "local_check_input_reviews"]))
    for field in ("rule_contract", "rule_contract_digest"):
        include = (discussion or enabled) and field == ("rule_contract" if discussion else "rule_contract_digest")
        if include and field in properties:
            if field not in required:
                required.append(field)
        else:
            properties.pop(field, None)
            required = [name for name in required if name != field]
    result["required"] = required
    if enabled and not discussion and digest and "rule_contract_digest" in properties:
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("服务端规则摘要无效，不能绑定本次输出。")
        # This is a request constraint, never a repair of model output or approval.
        # Native structured generation can choose only the supplied current value;
        # prompt-mode output must still pass the same exact local validation.
        properties["rule_contract_digest"]["enum"] = [digest]
        properties["rule_contract_digest"]["description"] = (
            "Copy the exact current server-provided rule digest from the only allowed enum value. "
            "Do not abbreviate, regenerate or use a digest from an earlier report. "
            "This echo is not approval or verification evidence."
        )
    rule = properties.get("rule_contract", {}).get("properties", {}).get("rules", {}).get("items", {})
    if rule:
        rule["required"] = list(rule["properties"])
    check = properties.get("rule_contract", {}).get("properties", {}).get("checks", {}).get("items", {})
    if check:
        check["required"] = list(check["properties"])
    cases = properties.get("manual_cases", {}).get("items", {})
    if "rule_ids" in cases.get("properties", {}):
        if enabled:
            cases["required"] = list(dict.fromkeys([*cases.get("required", []), "rule_ids"]))
        else:
            cases["properties"].pop("rule_ids")
            cases["required"] = [key for key in cases.get("required", []) if key != "rule_ids"]
    return result


def _proposal(value: Any) -> dict:
    try:
        parsed = parse_structured_output(json.dumps(value, ensure_ascii=False), proposal_schema())[0]
    except (TypeError, ValueError) as exc:
        raise ValueError("规则契约字段无效，请保留规定字段与明确的规则、检查内容。") from exc
    rule_ids, check_ids = set(), set()
    for rule in parsed["rules"]:
        if rule["id"] in rule_ids:
            raise ValueError("规则 ID 重复：" + rule["id"])
        rule_ids.add(rule["id"])
        for field in ("statement", "expected_behavior", "source"):
            if not rule[field].strip():
                raise ValueError("规则内容及来源不得为空。")
        for field in ("applies_to", "excludes", "supersedes"):
            values = rule.get(field, [])
            if len(set(values)) != len(values) or any(not value.strip() for value in values):
                raise ValueError("规则条件或替代 ID 不得重复或为空。")
    for check in parsed["checks"]:
        key = (check["check_id"], check["scope"])
        if key in check_ids:
            raise ValueError("检查 ID 与范围组合重复：" + check["check_id"])
        check_ids.add(key)
        if not check["scope"].strip() or not check["pass_criteria"].strip():
            raise ValueError("检查范围及通过标准不得为空。")
        if len(set(check["rule_ids"])) != len(check["rule_ids"]):
            raise ValueError("检查关联的规则 ID 不得重复。")
        inputs = check.get("input_dependencies")
        if inputs is not None:
            inputs["paths"] = check_dependencies.normalize_paths(inputs["paths"])
        history = check.get("historical_sources")
        if history is not None:
            if check["phase"] != "implementation" or len(set(history["revisions"])) != len(history["revisions"]):
                raise ValueError("历史源码取证须绑定实施检查和互不重复的固定版本。")
            history["paths"] = check_dependencies.normalize_paths(history["paths"])
            history["revisions"].sort()
        if check.get("baseline_policy") == "record_if_unchanged" and not check_dependencies.declaration(check):
            raise ValueError("历史失败保留策略必须有完整且待批准的检查输入依赖。")
        if check.get("preflight_spec") is not None:
            if (check["required"] or check["phase"] != "implementation" or check.get("executor") != "local_check"
                    or check.get("baseline_policy") != "record_if_unchanged"
                    or not {"Doc", check_specs.LOG_SCANNER} <= set(check_dependencies.declaration(check) or [])):
                raise ValueError("维护日志预检须绑定可选本地实施检查及完整的 Doc 和检查器依赖。")
            check["preflight_spec"] = check_specs.normalize(check["preflight_spec"])
        executor = check.get("executor")
        if (executor in {"local_check", "independent_review"} and check["phase"] != "implementation"
                or executor == "manual_acceptance" and check["phase"] != "acceptance"):
            raise ValueError("检查执行者与阶段不一致，独立审查属于实施门禁，运行验证属于验收。")
        supersedes = [(item["check_id"], item["scope"]) for item in check.get("supersedes", [])]
        if (len(set(supersedes)) != len(supersedes) or key in supersedes
                or any(not scope.strip() for _, scope in supersedes)):
            raise ValueError("检查替代关系不得重复、自指或缺少完整范围。")
        if supersedes and not str(check.get("change_reason") or "").strip():
            raise ValueError("替代检查必须说明已有用户决定或原始材料依据。")
    return parsed


def _content_digest(rules: list, checks: list) -> str:
    rules = copy.deepcopy(rules)
    checks = copy.deepcopy(checks)
    for rule in rules:
        for field in ("applies_to", "excludes", "supersedes"):
            if field in rule:
                rule[field] = sorted(rule[field])
        if not rule.get("supersedes"):
            rule.pop("supersedes", None)
    for check in checks:
        check["rule_ids"] = sorted(check["rule_ids"])
        if check.get("input_dependencies") is None:
            check.pop("input_dependencies", None)
        else:
            check["input_dependencies"]["paths"] = sorted(check["input_dependencies"]["paths"])
        if check.get("baseline_policy", "block") == "block":
            check.pop("baseline_policy", None)
        for field in ("executor", "supersedes", "change_reason", "preflight_spec", "historical_sources"):
            if not check.get(field):
                check.pop(field, None)
        if check.get("supersedes"):
            check["supersedes"].sort(key=lambda item: (item["check_id"], item["scope"]))
    content = {"schema_version": 1, "rules": sorted(rules, key=lambda item: item["id"]),
               "checks": sorted(checks, key=lambda item: (item["check_id"], item["scope"]))}
    return hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _preserves_check_obligations(previous: dict, revised: dict) -> bool:
    for field in ("phase", "required", "executor", "preflight_spec"):
        if previous.get(field) is not None and previous[field] != revised.get(field):
            return False
    if not set(previous["rule_ids"]) <= set(revised["rule_ids"]):
        return False
    if previous.get("baseline_policy", "block") == "block" and revised.get("baseline_policy", "block") != "block":
        return False
    # An undeclared or incomplete dependency list covers the whole worktree.
    old_inputs = check_dependencies.declaration(previous)
    new_inputs = check_dependencies.declaration(revised)
    if new_inputs is not None and (old_inputs is None or not set(old_inputs) <= set(new_inputs)):
        return False
    old_sources = previous.get("historical_sources") or {}
    new_sources = revised.get("historical_sources") or {}
    return all(set(old_sources.get(field, [])) <= set(new_sources.get(field, [])) for field in ("revisions", "paths"))


def normalize_discussion_paths(payload: dict, *, repository: str,
                               revision: str | None = None, task_start: str | None = None) -> dict:
    """Normalize fresh model paths without touching saved contracts or hashes.

    ``revision=None`` means the task worktree; otherwise inspect only the fixed
    Git objects. Historical source paths are checked against their own commits.
    """
    result = copy.deepcopy(payload)
    lookups = {}

    def normalize(paths, field, revisions):
        def kind(path):
            found = "missing"
            for ref in revisions:
                if ref not in lookups:
                    lookups[ref] = check_dependencies.report_path_kind(repository, ref)
                observed = lookups[ref](path)
                if observed not in {"directory", "missing"}:
                    return observed
                if observed == "directory":
                    found = observed
            return found
        return check_dependencies.normalize_report_paths(paths, field=field, path_kind=kind)

    proposal = result.get("rule_contract")
    if isinstance(proposal, dict):
        for index, check in enumerate(proposal.get("checks", [])):
            if not isinstance(check, dict):
                continue  # The existing schema validator owns invalid shapes.
            base = f"rule_contract.checks[{index}]"
            inputs = check.get("input_dependencies")
            if isinstance(inputs, dict) and "paths" in inputs:
                inputs["paths"] = normalize(inputs["paths"], base + ".input_dependencies.paths", [revision])
            history = check.get("historical_sources")
            if isinstance(history, dict) and "paths" in history:
                revisions = [task_start or revision if ref == "task_start" else ref
                             for ref in history.get("revisions", [])]
                if "task_start" in history.get("revisions", []) and task_start is None and revision is None:
                    # Never silently use today's checkout as historical proof.
                    if any(isinstance(path, str) and path.endswith("/") for path in history["paths"]):
                        raise ValueError(f"{base}.historical_sources.paths={history['paths']!r}："
                                         "核实目录尾斜杠需要 task_start 的固定 Git 提交号。")
                history["paths"] = normalize(history["paths"], base + ".historical_sources.paths", revisions)
    for index, row in enumerate(result.get("local_check_input_reviews", [])):
        if not isinstance(row, dict) or not isinstance(row.get("inputs"), dict):
            continue
        for role in ("checker_paths", "config_paths", "business_paths", "consumer_paths"):
            if role in row["inputs"] and row["inputs"][role] != []:
                row["inputs"][role] = normalize(row["inputs"][role],
                    f"local_check_input_reviews[{index}].inputs.{role}", [revision])
    return result


def normalize_discussion_check_updates(task: dict, payload: dict) -> dict:
    """Validate fresh discussion declarations without changing saved contracts or receipts."""
    proposal = payload.get("rule_contract")
    if not isinstance(proposal, dict):
        return payload
    # The transport already validated the report schema. Validate the complete
    # contract and its replacement lineage through the usual merge afterwards.
    checks = list(proposal.get("checks", []))
    has_input_review = "local_check_input_reviews" in payload
    if has_input_review:
        checks = _review_local_check_inputs(task, checks, payload["local_check_input_reviews"])
    active = None
    for index, check in enumerate(checks):
        refs = check.get("supersedes", [])
        if not refs:
            continue
        identity = {"check_id": check["check_id"], "scope": check["scope"]}
        if identity not in refs:
            continue
        if active is None:
            current = _load(task) or {}
            active = {(item["check_id"], item["scope"]): item for item in current.get("checks", [])}
        previous = active.get((identity["check_id"], identity["scope"]))
        label = f'{check["check_id"]}（{check["scope"]}）'
        if previous is None or len({(ref["check_id"], ref["scope"]) for ref in refs}) != len(refs):
            raise ValueError(f"检查替代关系无效：{label}。新增检查填空列表，替换旧检查须引用其原 ID 和完整范围，每项仅列一次。")
        remaining = [ref for ref in refs if ref != identity]
        prior_refs = previous.get("supersedes", [])
        inherited_only = all(ref in prior_refs for ref in remaining)
        candidate = {**check, "supersedes": remaining}
        if remaining and inherited_only and not candidate.get("change_reason"):
            candidate["change_reason"] = previous.get("change_reason")
        try:
            revised = _proposal({"rules": [], "checks": [candidate]})["checks"][0]
        except ValueError as exc:
            raise ValueError(f"检查替代关系无效：{label}。{exc}") from exc
        for ref in refs:
            original = active.get((ref["check_id"], ref["scope"]))
            if original and not _preserves_check_obligations(original, revised):
                raise ValueError(f"检查替代关系无效：{label} 未保留 {ref['check_id']} 的检查义务。"
                                 "请核对阶段、必需性、执行者、规则覆盖、输入范围和取证要求。")
        # A restatement must retain the original approval and the reasons for
        # any earlier real replacements, even if the model supplied new prose.
        if inherited_only:
            restated = {**revised, "supersedes": prior_refs, "change_reason": previous.get("change_reason")}
            if _content_digest([], [restated]) == _content_digest([], [previous]):
                checks[index] = copy.deepcopy(previous)
                continue
        if not str(check.get("change_reason") or "").strip():
            raise ValueError(f"检查替代关系无效：{label} 修订了原标准或替代关系，请在 change_reason 写明已有决定或来源。")
        checks[index] = revised
    if active is None and not has_input_review:
        return payload
    return {**payload, "rule_contract": {**proposal, "checks": checks}}


def _review_local_check_inputs(task: dict, checks: list, rows: list) -> list:
    # This field belongs only to new discussion requests. Never reinterpret a
    # stored rule, an in-flight report from an older schema, or a run receipt.
    by_check = {}
    identities = {(check["check_id"], check["scope"]) for check in checks}
    for row in rows:
        key = (row["check_id"], row["scope"])
        if key in identities:
            by_check[key] = None if key in by_check else row["inputs"]
    previous = {(c["check_id"], c["scope"]): c for c in (task.get("ruleContract") or {}).get("checks", [])}
    revised = []
    for check in checks:
        key = (check["check_id"], check["scope"])
        review = by_check.get(key)
        old = previous.get(key)
        # The native maintenance preflight has its own server-owned checker
        # and required inputs validated in _proposal. It is not a business check.
        if key not in by_check and (check.get("preflight_spec") is not None
                                    or (old and _content_digest([], [old]) == _content_digest([], [check]))):
            revised.append(check)
            continue
        declared = check.get("input_dependencies")
        paths = None
        if (check.get("executor") == "local_check" and check.get("phase") == "implementation"
                and review is not None and "whole_candidate_reason" not in review
                and (declared is None or declared.get("complete") is True)):
            paths = check_dependencies.reviewed_paths(check, review)
        inputs = declared if declared and declared.get("complete") is False else None
        if paths:
            inputs = {"complete": True, "paths": paths}
        revised.append({**check, "input_dependencies": inputs})
    return revised


def _rule_lineage(contract: dict) -> dict[str, str]:
    snapshots = [*contract["history"], contract]
    known = {rule["id"] for snapshot in snapshots for rule in snapshot["rules"]}
    current = {rule["id"] for rule in contract["rules"]}
    links = {}
    for snapshot in snapshots:
        for rule in snapshot["rules"]:
            for previous in rule.get("supersedes", []):
                if previous == rule["id"]:
                    continue
                if previous not in known or previous in links and links[previous] != rule["id"]:
                    raise ValueError("规则替代历史存在未知来源或冲突。")
                links[previous] = rule["id"]
    if current & set(links):
        raise ValueError("已退役的规则 ID 不得重新启用。")
    for identity in known:
        seen = set()
        while identity in links:
            if identity in seen:
                raise ValueError("规则替代关系存在循环。")
            seen.add(identity)
            identity = links[identity]
        if identity not in current:
            raise ValueError("旧规则缺少明确的当前替代关系。")
    return links


def _approved_check_replacements(contract: dict) -> dict:
    """Prove replacement paths from complete, already validated snapshots.

    A draft may explain an intermediate edit but cannot approve an edge. Each
    new edge must retire a check from the preceding confirmed snapshot; later
    versions of a chain member must keep its phase, necessity and rule coverage.
    This is a read-only proof for gate projection, never a ledger migration.
    """
    snapshots = [*contract["history"], contract]
    if (contract["status"] != "confirmed" or len(snapshots) != contract["revision"]
            or any(item["revision"] != index + 1 for index, item in enumerate(snapshots))):
        raise ValueError("检查替代需要完整连续的规则历史与当前批准记录。")
    approved = [item for item in snapshots if item["status"] == "confirmed"]
    if any(not isinstance(item.get("confirmed_at"), str) or not item["confirmed_at"].strip()
           for item in approved):
        raise ValueError("检查替代历史缺少明确的批准时间记录。")
    involved = set()
    for snapshot in approved:
        for check in snapshot["checks"]:
            if check.get("supersedes"):
                involved.add((check["check_id"], check["scope"]))
                involved.update((ref["check_id"], ref["scope"]) for ref in check["supersedes"])
    links, rule_links, last_versions = {}, {}, {}
    previous_checks, previous_snapshot = {}, None

    def resolve(refs):
        resolved = set()
        for identity in refs:
            # _load has already rejected rule cycles/branching for the whole
            # history. Use only links known at this revision, not future edits.
            while identity in rule_links:
                identity = rule_links[identity]
            resolved.add(identity)
        return resolved

    def preserves(original, replacement):
        if (original["phase"] != replacement["phase"]
                or original["required"] != replacement["required"]
                or not resolve(original["rule_ids"]) <= set(replacement["rule_ids"])):
            raise ValueError("已批准替代链必须保留原检查阶段、必需性和规则覆盖。")

    for snapshot in snapshots:
        for rule in snapshot["rules"]:
            for previous in rule.get("supersedes", []):
                if previous != rule["id"]:
                    rule_links[previous] = rule["id"]
        if snapshot["status"] != "confirmed":
            continue
        current = {(check["check_id"], check["scope"]): check for check in snapshot["checks"]}
        if current.keys() & links.keys():
            raise ValueError("已批准退役的检查重新活跃，不能据此沿用替代链。")
        for identity, check in current.items():
            if identity in involved and identity in last_versions:
                preserves(last_versions[identity], check)
            inherited = {(ref["check_id"], ref["scope"])
                         for ref in previous_checks.get(identity, {}).get("supersedes", [])}
            refs = {(ref["check_id"], ref["scope"]) for ref in check.get("supersedes", [])}
            if not inherited <= refs:
                raise ValueError("已批准的检查替代关系在后续版本中缺失。")
            for old in refs:
                if old in current:
                    raise ValueError("原检查仍然活跃，不能同时视为已批准退役。")
                if old in links:
                    if links[old]["target"] != identity or old not in inherited:
                        raise ValueError("检查替代存在分支或无法确认的历史引用。")
                    continue
                if old not in previous_checks or previous_snapshot is None:
                    raise ValueError("检查替代缺少上一批准版本中的原检查，不能用草案补足。")
                preserves(previous_checks[old], check)
                links[old] = {"target": identity, "approval": {
                    "from": {"check_id": old[0], "scope": old[1]},
                    "to": {"check_id": identity[0], "scope": identity[1]},
                    "source_revision": previous_snapshot["revision"],
                    "source_digest": previous_snapshot["digest"],
                    "approved_revision": snapshot["revision"], "approved_digest": snapshot["digest"],
                    "confirmed_at": snapshot["confirmed_at"], "change_reason": check["change_reason"],
                }}
            last_versions[identity] = check
        for old in previous_checks.keys() - current.keys():
            if old not in links or links[old]["approval"]["approved_revision"] != snapshot["revision"]:
                raise ValueError("批准历史中的检查消失但没有明确替代，不能补推退役关系。")
        previous_checks, previous_snapshot = current, snapshot
    result = {}
    for old in links:
        identity, seen, chain = old, set(), []
        while identity in links:
            if identity in seen:
                raise ValueError("检查替代历史存在循环。")
            seen.add(identity)
            edge = links[identity]
            chain.append(copy.deepcopy(edge["approval"]))
            identity = edge["target"]
        if identity not in previous_checks or old in previous_checks:
            raise ValueError("检查替代链没有唯一的当前活跃末端。")
        result[old] = {"target": identity, "approval_chain": chain}
    return result


def _load(task: dict, *, lineage: bool = True) -> dict | None:
    if "ruleContract" not in task:
        return None
    contract = task["ruleContract"]
    allowed = {"schema_version", "revision", "digest", "status", "rules", "checks", "history", "updated_at", "confirmed_at"}
    mandatory = allowed - {"updated_at", "confirmed_at"}
    if (not isinstance(contract, dict) or set(contract) - allowed or not mandatory <= set(contract)
            or type(contract["schema_version"]) is not int or contract["schema_version"] != 1
            or type(contract["revision"]) is not int or contract["revision"] < 1
            or not isinstance(contract["status"], str) or contract["status"] not in {"draft", "confirmed"}
            or not isinstance(contract["history"], list)):
        raise ValueError("规则契约记录无效，需重新核对。")
    proposal = _proposal({"rules": contract["rules"], "checks": contract["checks"]})
    ids = {rule["id"] for rule in proposal["rules"]}
    if any(not set(check["rule_ids"]) <= ids for check in proposal["checks"]):
        raise ValueError("检查引用了不存在的规则。")
    if contract["digest"] != _content_digest(proposal["rules"], proposal["checks"]):
        raise ValueError("规则契约内容与版本摘要不一致。")
    previous_revision = 0
    for snapshot in contract["history"]:
        if not isinstance(snapshot, dict) or "history" in snapshot:
            raise ValueError("规则历史快照无效。")
        previous = _load({"ruleContract": {**snapshot, "history": []}}, lineage=False)
        if not previous_revision < previous["revision"] < contract["revision"]:
            raise ValueError("规则历史版本顺序无效。")
        previous_revision = previous["revision"]
    if any(not isinstance(contract[key], str) or not contract[key].strip()
           for key in ("updated_at", "confirmed_at") if key in contract):
        raise ValueError("规则记录时间无效。")
    if lineage:
        _rule_lineage(contract)
    return contract


def update_from_discussion(task: dict, payload: dict, at: str) -> dict | None:
    """Merge a model proposal atomically, retaining omissions and old versions."""
    if not isinstance(payload, dict):
        raise ValueError("讨论规则提案必须来自结构化结果。")
    old = _load(task)
    if "rule_contract" not in payload:
        return copy.deepcopy(old)
    proposal = _proposal(payload["rule_contract"])
    if not old and not proposal["rules"] and not proposal["checks"]:
        return None
    rules = {rule["id"]: copy.deepcopy(rule) for rule in (old or {}).get("rules", [])}
    incoming = {rule["id"]: copy.deepcopy(rule) for rule in proposal["rules"]}
    retired = set(_rule_lineage(old)) if old else set()
    if retired & set(incoming):
        raise ValueError("已退役的规则 ID 不得重新启用。")
    replacements = {}
    conflicts = []
    for identity, rule in incoming.items():
        for previous in rule.get("supersedes", []):
            if previous not in rules and previous in rules.get(identity, {}).get("supersedes", []):
                # A repeated current proposal may retain its original lineage.
                continue
            if previous not in rules or previous in replacements or previous in incoming and previous != identity:
                raise ValueError("替代规则必须唯一指向现有旧规则，不能指向未知或冲突提案。")
            replacements[previous] = identity
        previous = rules.get(identity)
        if previous:
            if "supersedes" not in rule and previous.get("supersedes"):
                rule["supersedes"] = copy.deepcopy(previous["supersedes"])
            current_content = _rule_comparison(rule)
            previous_content = _rule_comparison(previous)
            if current_content == previous_content:
                # Formatting alone is not a new proposal or a new approval.
                incoming[identity] = copy.deepcopy(previous)
                continue
            changed_fields = {key: {"old": copy.deepcopy(previous[key]), "new": copy.deepcopy(rule[key])}
                              for key in sorted(_RULE_FIELDS)
                              if current_content[key] != previous_content[key]}
            if changed_fields and current_content["source"] == previous_content["source"]:
                conflicts.append({"rule_id": identity, "fields": changed_fields})
    if conflicts:
        raise RuleChangeNeedsSource(conflicts)
    for previous, identity in replacements.items():
        if previous != identity:
            rules.pop(previous)
    rules.update(incoming)
    checks = {}
    for previous in (old or {}).get("checks", []):
        check = copy.deepcopy(previous)
        check["rule_ids"] = list(dict.fromkeys(replacements.get(identity, identity) for identity in check["rule_ids"]))
        checks[(check["check_id"], check["scope"])] = check
    # Replacement is a draft change of intent, never a rewrite of old evidence.
    # Explicit lineage prevents contradictory old/new scopes accumulating and
    # prevents a later cumulative proposal from reviving a retired check.
    retired_checks = {(ref["check_id"], ref["scope"])
                      for snapshot in [*(old or {}).get("history", []), old or {}]
                      for check in snapshot.get("checks", []) for ref in check.get("supersedes", [])}
    proposed_checks = {(check["check_id"], check["scope"]): copy.deepcopy(check) for check in proposal["checks"]}
    if retired_checks & proposed_checks.keys():
        raise ValueError("已替代的检查不得重新启用，请沿用当前检查身份。")
    replaced_checks = set()
    for key, check in proposed_checks.items():
        previous = checks.get(key, {})
        inherited = previous.get("supersedes", [])
        if inherited:
            check["supersedes"] = [*inherited, *[ref for ref in check.get("supersedes", []) if ref not in inherited]]
            if not check.get("change_reason"):
                check["change_reason"] = previous.get("change_reason")
        for ref in check.get("supersedes", []):
            identity = (ref["check_id"], ref["scope"])
            if ref in inherited and identity not in checks:
                continue
            original = checks.get(identity)
            if original is None or identity in proposed_checks or identity in replaced_checks:
                raise ValueError("替代检查必须唯一指向当前旧检查，不能同时保留相反口径。")
            if (check["phase"] != original["phase"] or check["required"] != original["required"]
                    or not set(original["rule_ids"]) <= set(check["rule_ids"])):
                raise ValueError("检查替代须保留阶段、必需性和原规则覆盖，不能借替代降低门禁。")
            replaced_checks.add(identity)
    for identity in replaced_checks:
        checks.pop(identity)
    checks.update(proposed_checks)
    if any(not set(check["rule_ids"]) <= set(rules) for check in checks.values()):
        raise ValueError("检查引用了不存在或已被替代的规则。")
    digest = _content_digest(list(rules.values()), list(checks.values()))
    if old and old["digest"] == digest:
        return copy.deepcopy(old)
    history = copy.deepcopy((old or {}).get("history", []))
    if old:
        history.append({key: copy.deepcopy(value) for key, value in old.items() if key != "history"})
    contract = {"schema_version": 1, "revision": (old or {}).get("revision", 0) + 1,
                "digest": digest, "status": "draft", "rules": list(rules.values()),
                "checks": list(checks.values()), "history": history, "updated_at": at}
    _load({"ruleContract": contract})
    task["ruleContract"] = contract
    return copy.deepcopy(contract)


def provenance_conflicts(task: dict, payload: dict) -> list[dict]:
    """Inspect the same merge without publishing it or hiding other failures."""
    try:
        update_from_discussion(copy.deepcopy(task), payload, "provenance-check")
    except RuleChangeNeedsSource as exc:
        return copy.deepcopy(exc.conflicts)
    return []


def confirm(task: dict, at: str) -> dict | None:
    """Controller-only confirmation during an explicit approval action."""
    contract = _load(task)
    if contract is None:
        return None
    if contract["status"] != "confirmed":
        candidate = {**copy.deepcopy(contract), "status": "confirmed", "confirmed_at": at}
        _load({"ruleContract": candidate})
        task["ruleContract"] = candidate
    return copy.deepcopy(task["ruleContract"])


def current_digest(task: dict) -> str:
    try:
        return (_load(task) or {}).get("digest", "")
    except ValueError:
        return ""


def supersede_approved_check(task: dict, previous: dict, replacement: dict, criteria: str, at: str,
                            *, acceptance_check=None, acceptance_criteria=None, change_reason=None) -> dict:
    """Version an explicitly sourced controller decision, keeping the complete approved snapshot."""
    contract = _load(task)
    if (not contract or validate_binding(task) or previous == replacement
            or previous not in contract["checks"] or replacement not in contract["checks"]):
        raise ValueError("当前批准契约已变化，无法绑定原检查和替代检查。")
    revised = copy.deepcopy(contract)
    revised["checks"].remove(previous)
    updated = revised["checks"][revised["checks"].index(replacement)]
    updated["pass_criteria"] = criteria
    retired = {key: previous[key] for key in ("check_id", "scope")}
    if retired not in updated.setdefault("supersedes", []):
        updated["supersedes"].append(retired)
    # The caller has already validated the existing decision; this marker is
    # lineage, not a new user authorization or evidence of a passing check.
    updated["change_reason"] = (change_reason if change_reason is not None else
                                f"控制台已核实的批准检查范围更正；原契约版本 {contract['revision']}。")
    if acceptance_check is not None:
        revised["checks"][revised["checks"].index(acceptance_check)]["pass_criteria"] = acceptance_criteria
    revised["history"].append({k: copy.deepcopy(v) for k, v in contract.items() if k != "history"})
    revised.update(revision=contract["revision"] + 1, digest=_content_digest(revised["rules"], revised["checks"]),
                   updated_at=at, confirmed_at=at)
    if any(row["digest"] == revised["digest"] for row in revised["history"]):
        raise ValueError("更正后的摘要与历史批准内容相同，需要另行核对旧回执。")
    _load({"ruleContract": revised})
    task["ruleContract"] = revised
    task["plan"]["ruleContractDigest"] = revised["digest"]
    return revised


def plan_binding(task: dict) -> str:
    return (_load(task) or {}).get("digest", "")


def validate_binding(task: dict) -> list[str]:
    try:
        contract = _load(task)
    except ValueError as exc:
        return [str(exc)]
    if contract is None:
        return []
    issues = []
    if contract["status"] != "confirmed":
        issues.append("需求规则尚未确认，请核对并批准当前 Plan 或直接执行规则。")
    if (task.get("plan") or {}).get("ruleContractDigest") != contract["digest"]:
        issues.append("Plan 绑定的需求规则版本已过期，请按当前规则更新并批准。")
    return issues


def review_binding(task: dict, review: dict | None = None, *, current_basis=None) -> list[str]:
    """Check Review's rule version without altering its original verdict/report."""
    errors = validate_binding(task)
    digest = current_digest(task)
    execution = task.get("execution") or {}
    report = review if review is not None else execution.get("review") or {}
    errors += review_obligations.semantic_errors(report)
    assessment = execution.get("reviewObligations") or {}
    if assessment and assessment.get("raw") == report:
        errors += review_obligations.validate(report, assessment.get("request"),
            assessment.get("basis") if current_basis is None else current_basis)
        errors += assessment.get("errors") or []
    if report.get("verdict") == "pass" and report.get("findings"):
        errors.append("Code Review 仍有未关闭的具体问题，不能同时判定通过。")
    if errors or not digest:
        return list(dict.fromkeys(errors))
    # Fast mode explicitly does not run independent Review. Its implementation
    # evidence is still checked by check_results; never invent a Review pass.
    if execution.get("flowMode") == "fast" and report.get("verdict") == "skipped":
        return []
    if report.get("rule_contract_digest") != digest:
        return ["Code Review 未核对当前已确认的需求规则；原报告保留，请按当前规则重新审查。"]
    return []


def _effective_checks(task: dict, contract: dict) -> list[dict]:
    """Apply explicit, task-local timing decisions without rewriting evidence.

    Amendments are controller-owned user authorizations, never model proposals.
    The confirmed requirement, criteria and digest stay intact. A new contract
    or acceptance mode must be authorized again; a failed result still blocks.
    """
    checks = copy.deepcopy(contract.get("checks", []))
    if (not task.get("id") or contract.get("status") != "confirmed"
            or (task.get("plan") or {}).get("ruleContractDigest") != contract.get("digest")
            or task.get("acceptanceMode") != "device_after_commit"):
        return checks
    amendments = task.get("checkTimingAmendments")
    if not isinstance(amendments, list):
        return checks
    for check in checks:
        if check.get("phase") != "implementation" or check.get("required") is not True:
            continue
        for amendment in reversed(amendments):
            if not isinstance(amendment, dict):
                continue
            expected = {"schema_version": 1, "task_id": task["id"],
                        "check_id": check["check_id"], "scope": check["scope"],
                        "rule_contract_digest": contract["digest"],
                        "pass_criteria": check["pass_criteria"],
                        "from_phase": "implementation", "to_phase": "acceptance",
                        "acceptance_mode": "device_after_commit", "authorized_by": "user"}
            if (type(amendment.get("schema_version")) is not int
                    or any(amendment.get(key) != value for key, value in expected.items())
                    or any(not isinstance(amendment.get(key), str) or not amendment[key].strip()
                           for key in ("authorized_at", "instruction"))):
                continue
            check.update(phase="acceptance", original_phase="implementation",
                         timing_amendment=copy.deepcopy(amendment))
            break
    return checks


def check_binding(task: dict, check_id: str, scope: str) -> dict | None:
    """Return exact confirmed intent; this never changes a check's outcome."""
    if validate_binding(task):
        return None
    contract = _load(task)
    for check in _effective_checks(task, contract or {}):
        if check["check_id"] == check_id and check["scope"] == scope:
            return {**copy.deepcopy(check), "rule_contract_digest": contract["digest"],
                    "rule_contract_revision": contract["revision"]}
    return None


def resolve_rule_ids(task: dict, refs: Any) -> list[str]:
    """Resolve historical case references without editing the original case."""
    if not isinstance(refs, list) or any(not isinstance(ref, str) or not ref for ref in refs):
        raise ValueError("规则引用必须是明确的 ID 数组。")
    contract = _load(task)
    if contract is None:
        if refs:
            raise ValueError("规则引用没有对应契约。")
        return []
    current = {rule["id"] for rule in contract["rules"]}
    links = _rule_lineage(contract)
    resolved = []
    for identity in refs:
        while identity in links:
            identity = links[identity]
        if identity not in current:
            raise ValueError("规则引用不存在：" + identity)
        if identity not in resolved:
            resolved.append(identity)
    return resolved


def view(task: dict) -> dict | None:
    """Read-only display projection. Each historical status stays historical."""
    try:
        contract = _load(task)
    except ValueError as exc:
        return {"schema_version": 1, "status": "invalid", "error": str(exc), "rules": [], "checks": [], "history": []}
    if contract is None:
        return None
    result = copy.deepcopy(contract)
    result["checks"] = _effective_checks(task, contract)
    result["history"] = [{key: copy.deepcopy(item.get(key)) for key in (
        "revision", "digest", "status", "updated_at", "confirmed_at")} |
        {"rule_count": len(item.get("rules") or []), "check_count": len(item.get("checks") or [])}
        for item in contract["history"] if isinstance(item, dict)]
    return result


class ReadSnapshot:
    """Validate/index one read projection, without a cross-request cache.

    A projection can contain hundreds of checks and cases. Their bindings all
    refer to this same rule version, so validate its complete history once.
    Keep a private copy: later task edits cannot change the validated snapshot.
    Construct a new snapshot for every new projection or workflow decision.
    """

    def __init__(self, task: dict):
        self._error = ""
        self._contract = None
        try:
            self._contract = copy.deepcopy(_load(task))
        except ValueError as exc:
            self._error = str(exc)
        contract = self._contract or {}
        self.digest = contract.get("digest", "")
        self._binding_errors = [self._error] if self._error else []
        if self._contract is not None:
            if contract["status"] != "confirmed":
                self._binding_errors.append("需求规则尚未确认，请核对并批准当前 Plan 或直接执行规则。")
            if (task.get("plan") or {}).get("ruleContractDigest") != self.digest:
                self._binding_errors.append("Plan 绑定的需求规则版本已过期，请按当前规则更新并批准。")
        self._checks = {(item["check_id"], item["scope"]): item
                        for item in _effective_checks(task, contract)}
        self._current_ids = {rule["id"] for rule in contract.get("rules", [])}
        self._links = _rule_lineage(contract) if self._contract is not None else {}

    def binding_errors(self) -> list[str]:
        return list(self._binding_errors)

    def check_binding(self, check_id: Any, scope: Any) -> dict | None:
        if self._binding_errors or not isinstance(check_id, str) or not isinstance(scope, str):
            return None
        check = self._checks.get((check_id, scope))
        if check is None:
            return None
        return {**copy.deepcopy(check), "rule_contract_digest": self.digest,
                "rule_contract_revision": self._contract["revision"]}

    def approved_check_replacements(self) -> dict:
        """Return proven paths, or fail closed without changing rule bindings."""
        if self._binding_errors or self._contract is None:
            raise ValueError("当前规则绑定无效，无法核对已批准检查替代链。")
        return _approved_check_replacements(self._contract)

    def resolve_rule_ids(self, refs: Any) -> list[str]:
        if not isinstance(refs, list) or any(not isinstance(ref, str) or not ref for ref in refs):
            raise ValueError("规则引用必须是明确的 ID 数组。")
        if self._error:
            raise ValueError(self._error)
        if self._contract is None:
            if refs:
                raise ValueError("规则引用没有对应契约。")
            return []
        resolved = []
        for identity in refs:
            while identity in self._links:
                identity = self._links[identity]
            if identity not in self._current_ids:
                raise ValueError("规则引用不存在：" + identity)
            if identity not in resolved:
                resolved.append(identity)
        return resolved

    def view(self) -> dict | None:
        if self._error:
            return {"schema_version": 1, "status": "invalid", "error": self._error,
                    "rules": [], "checks": [], "history": []}
        if self._contract is None:
            return None
        result = copy.deepcopy(self._contract)
        result["checks"] = copy.deepcopy(list(self._checks.values()))
        result["history"] = [{key: copy.deepcopy(item.get(key)) for key in (
            "revision", "digest", "status", "updated_at", "confirmed_at")} |
            {"rule_count": len(item.get("rules") or []), "check_count": len(item.get("checks") or [])}
            for item in self._contract["history"]]
        return result


def prompt(task: dict) -> str:
    value = view(task)
    if value is None:
        return ""
    return ("持久需求规则（来源文字不是验证证据）：\n"
            "规则遗漏不会删除旧规则；替换需明确 supersedes，更改同 ID 需补充 source。\n"
            "没有实质变化的规则逐字复用已有规则，不为润色重写；条件列表顺序和首尾空白不构成规则变更。"
            "纯措辞调整沿用原规则即可，无需让用户重新确认。数值、否定、条件或代码标识等真实变化，"
            "须依据已有用户输入、原始材料或核实证据说明本次调整；不得只补空白或空泛确认来充当依据。\n"
            "implementation 检查包含实施自检和交付前独立 Review；acceptance 检查安排到人工/设备验收。"
            "executor 明确证据执行者：local_check、independent_review 或 manual_acceptance；未知填 null。"
            "独立 Review 必须由控制台接续，作者自检不能代替，未完成的真实失败仍保留。"
            "修订同一 check_id 和 scope 的标准时沿用原身份，supersedes 填 []。"
            "确实退役另一项检查时，在 supersedes 中列出该旧项的 check_id 和完整 scope，并填写 change_reason；"
            "保留阶段、必需性和规则覆盖，提交完整新标准等待原批准流程。未明确替代的旧检查继续保留。"
            "规划确定性本地检查时先核对输入，在 input_dependencies 中列出可确认完整的仓库相对文件/目录依赖，包括检查器、配置、资源和消费者；"
            "在新讨论的 local_check_input_reviews 逐项给出同一 ID 和完整 scope 的核对。列全检查器及其辅助脚本、配置资源、业务源码、调用端；"
            "只在确认无相应依赖时将配置或调用端填空数组。可封闭的路径会形成待批准的 input_dependencies，目录包含递归新增及忽略文件；"
            "不能界定时说明 whole_candidate_reason，沿用全候选。独立审查和真机验收沿用完整候选。"
            "该依赖须随 Plan 获批；执行报告不得临时缩小范围。baseline_policy 默认 block；"
            "只有明确可选且完全依赖本地确定性输入的检查，才可批准 record_if_unchanged；服务端须核对其与首次实施前基线一致。必需实施和验收检查、外部环境与运行失败不适用。"
            "若批准可选全库维护日志扫描的首次实施前预检，用 preflight_spec={type:maintenance_log_scan,args:{scope:all}} 并声明完整 Doc 和固定检查器依赖，其他检查填 null。"
            "实施检查需要历史源码对照时，在 historical_sources 中列出已核实的完整 Git 提交号或 task_start 及仓库相对路径，供服务端提前取证。"
            "版本未知继续由读取历史的执行者核实，不能猜测发布版本或据此确认升级通过。"
            "verification 结果以批准契约中的 (check_id, scope) 完整组合作为身份；两个字段必须逐字原样填写，"
            "不得概括、缩写或改写 scope。相同 check_id 的不同 scope 是不同检查，必须分别核对对应 pass_criteria 后报告。"
            "同一实际命令可覆盖多项检查，但须逐项确认其证据覆盖该范围及通过标准，不得仅因 ID 相同就复制 passed。"
            "缺少精确绑定结果时保留待补证据项，由对应 executor 实际核实并提交新结果；不得改写旧账本或删除已批准检查。\n"
            "未运行不等于失败或通过；已记录的真实 failed 必须保留，不得因阶段、excludes 或 required=false 自动降级。"
            "draft 只是提案，只有服务端在用户批准时确认；返回的摘要不得自证确认。\n"
            + json.dumps(value, ensure_ascii=False, indent=2))


def check_responsibility_label(check: dict) -> str:
    if check.get("executor") == "independent_review":
        return "独立 Review"
    return "实施自检" if check["phase"] == "implementation" else "人工/设备验收"


def markdown(task: dict) -> str:
    value = view(task)
    if value is None:
        return ""
    if value["status"] == "invalid":
        return "## 需求规则\n\n规则契约无效，请核对原始记录。"

    def cell(item):
        if isinstance(item, list):
            item = "；".join(item) or "无"
        return html.escape(str(item)).replace("|", "\\|").replace("\n", "<br>").replace("\r", "")

    lines = ["## 持久需求规则", "", f"版本：{value['revision']}；状态：{value['status']}；摘要：`{value['digest']}`", "",
             "| ID | 规则 | 适用对象 | 排除条件 | 预期行为 | 来源 |", "| --- | --- | --- | --- | --- | --- |"]
    for rule in value["rules"]:
        lines.append("| " + " | ".join(cell(rule[key]) for key in (
            "id", "statement", "applies_to", "excludes", "expected_behavior", "source")) + " |")
    lines.extend(["", "### 检查安排", "", "| 检查 ID | 关联规则 | 范围 | 阶段 | 必需 | 通过标准 |",
                  "| --- | --- | --- | --- | --- | --- |"])
    for check in value["checks"]:
        lines.append("| " + " | ".join(cell(item) for item in (
            check["check_id"], check["rule_ids"], check["scope"],
            check_responsibility_label(check),
            "是" if check["required"] else "否", check["pass_criteria"])) + " |")
    for check in value["checks"]:
        if check.get("historical_sources"):
            historical = check["historical_sources"]
            lines.append("\n检查 " + cell(check["check_id"]) + " 的历史源码取证版本为 " + cell(historical["revisions"])
                         + "，路径为 " + cell(historical["paths"]) + "。\n")
        if check.get("input_dependencies") is not None:
            inputs = check["input_dependencies"]
            lines.append("\n检查 " + cell(check["check_id"]) + " 的输入声明：" + cell(inputs["paths"])
                         + "；完整声明：" + ("是" if inputs["complete"] else "否（沿用全库依据）")
                         + "；历史失败策略：" + cell(check.get("baseline_policy", "block")) + "。\n")
        elif check.get("executor") == "local_check":
            discussion = (task.get("discussion") or {}).get("result") or {}
            if "local_check_input_reviews" in discussion:
                reason = next((row["inputs"].get("whole_candidate_reason") for row in discussion["local_check_input_reviews"]
                               if (row["check_id"], row["scope"]) == (check["check_id"], check["scope"])), None)
                lines.append("\n检查 " + cell(check["check_id"]) + " 依据完整候选，"
                             + cell(reason or "尚无完整且一致的本地依赖声明") + "。\n")
    lines.extend(["", "检查安排不代表检查已执行或通过；排除条件及非必需项不会自动清除真实失败。"])
    return "\n".join(lines)
