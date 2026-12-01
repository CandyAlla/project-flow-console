"""Conservative, pure consolidation of manual acceptance obligations.

An identity names an obligation; a content version names what must be tested.
Neither a matching title nor a caller-supplied case_id proves equivalent tests.
Changed content stays active beside the old obligation. Only an explicitly
authorized workflow may retire it; this module never approves or retires work.
"""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any


_PRIORITIES = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
_EMPTY_LIST_FIELDS = ("log_filters", "expected_logs", "failure_signals")
PENDING_BINDING = "controller_pending_case"


def required_rule_case(check):
    """Construct the controller's mandatory case for one exact acceptance binding."""
    intent = {k: v for k, v in check.items() if k not in {"original_phase", "timing_amendment"}}
    identity = hashlib.sha256(json.dumps(intent, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:20]
    return {"case_id": "rule-check-" + identity, "title": "规则验收：" + check["check_id"],
            "priority": "P0", "required": True, "precondition": check["scope"],
            "steps": ["按当前版本验证：" + check["pass_criteria"]], "expected": check["pass_criteria"],
            "log_filters": [], "rule_ids": list(check["rule_ids"]),
            "rule_check_id": check["check_id"], "rule_check_scope": check["scope"]}


def merge_generated_pending(previous, generated, *, context=None, history=None):
    """Union future controller-generated variants of the same bound incident.

    No legacy case acquires today's identity. Every distinct instruction remains
    visible, and changed content invalidates the existing acceptance checkbox.
    Callers must strip this controller-only field from model-supplied updates.
    """
    keys = ("worktree", "source_revision", "plan_revision", "rule_contract_digest", "reuse_context_revision")
    if not isinstance(context, dict) or any(not context.get(key) for key in keys):
        return normalize([*(previous or []), *generated], history=history)
    binding = {key: context[key] for key in keys}
    active = copy.deepcopy(previous or [])
    retained = copy.deepcopy(history or [])
    def compatible(value, other):
        if value.get("case_id") or other.get("case_id"):
            return False
        omitted = {"title", "steps", "required", "priority", "rule_ids", PENDING_BINDING, *_EMPTY_LIST_FIELDS}
        return ({key: item for key, item in value.items() if key not in omitted}
                == {key: item for key, item in other.items() if key not in omitted})
    for incoming in generated:
        if not isinstance(incoming, dict) or not incoming.get("issue_id"):
            active.append(copy.deepcopy(incoming))
            continue
        definition = copy.deepcopy(incoming)
        definition.pop(PENDING_BINDING, None)
        matches = [index for index, case in enumerate(active) if isinstance(case, dict)
                   and case.get("issue_id") == incoming["issue_id"]
                   and isinstance(case.get(PENDING_BINDING), dict)
                   and case[PENDING_BINDING].get("version") == 1
                   and case[PENDING_BINDING].get("binding") == binding
                   and compatible(case, incoming)
                   and all(compatible(value, incoming) for value in case[PENDING_BINDING].get("definitions") or [])]
        variants = []
        for index in matches:
            variants.extend(active[index][PENDING_BINDING].get("definitions") or [])
        variants.append(definition)
        variants = list({_encoded(value): value for value in variants}.values())
        # A single card is merely a presentation union, never a relaxation.
        merged = copy.deepcopy(definition)
        for value in variants:
            merged = _combine(merged, value)
        merged["steps"] = list(dict.fromkeys(
            f"{value.get('title', '')}：{step}" for value in variants for step in value.get("steps") or []))
        for field in _EMPTY_LIST_FIELDS:
            merged[field] = list(dict.fromkeys(item for value in variants for item in value.get(field) or []))
        merged[PENDING_BINDING] = {"version": 1, "binding": binding, "definitions": variants}
        for index in matches:
            old = active[index]
            if old != merged:
                record = {"case": copy.deepcopy(old), "identity": identity(old),
                          "content_version": content_version(old), "reason": "pending_instructions_unioned"}
                if record not in retained:
                    retained.append(record)
        if matches:
            first = matches[0]
            active = [case for index, case in enumerate(active) if index not in matches or index == first]
            active[first] = merged
        else:
            active.append(merged)
    return normalize(active, history=retained)


def _encoded(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_encoded(value).encode("utf-8")).hexdigest()


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _complete(case: Any) -> bool:
    return (isinstance(case, dict) and isinstance(case.get("precondition"), str)
            and isinstance(case.get("steps"), list) and bool(case["steps"])
            and all(_text(step) for step in case["steps"]) and _text(case.get("expected")))


def _rule(case: dict) -> bool:
    return _text(case.get("rule_check_id")) and _text(case.get("rule_check_scope"))


def _rule_ids(value: Any) -> list[str] | None:
    if value is None:
        return []
    if not isinstance(value, list) or not all(_text(item) for item in value):
        return None
    return sorted(set(value))


def _known_priority(value: Any) -> bool:
    return isinstance(value, str) and value in _PRIORITIES


def _semantics(case: dict) -> dict:
    """Exclude only known presentation/provenance fields; unknown data matters."""
    value = copy.deepcopy(case)
    # IDs do not prove that title-only platform/cohort scope is redundant.
    # Only the server's exact generated rule title repeats an independently
    # preserved check ID; ordinary and incident titles remain test semantics.
    if (_complete(case) and _rule(case)
            and case.get("title") == "规则验收：" + case["rule_check_id"]):
        value.pop("title", None)
    if _text(case.get("case_id")):
        value.pop("case_id", None)
    if _rule_ids(case.get("rule_ids")) is not None:
        value.pop("rule_ids", None)
    if "required" not in case or isinstance(case["required"], bool):
        value.pop("required", None)
    if _known_priority(case.get("priority")):
        value.pop("priority", None)
    else:
        value.setdefault("priority", None)
    for field in _EMPTY_LIST_FIELDS:
        value.setdefault(field, [])
    return value


def identity(case: Any) -> str:
    """Stable family identity, retaining exact full scope and case-sensitive IDs."""
    if not isinstance(case, dict):
        return ""
    if _rule(case):
        family = ["rule", case["rule_check_id"], case["rule_check_scope"]]
    elif _text(case.get("issue_id")):
        family = ["issue", case["issue_id"], case.get("case_id")]
    elif _text(case.get("case_id")):
        family = ["case", case["case_id"]]
    else:
        family = ["semantic", _semantics(case)]
    return _digest(family)


def _merge_key(case: Any) -> tuple[str, str] | None:
    if not isinstance(case, dict):
        return None
    return identity(case), _digest(_semantics(case))


def content_version(case: Any) -> str:
    """Approval version, including obligation strength and rule associations."""
    if not isinstance(case, dict):
        return ""
    return _digest({"semantics": _semantics(case),
                    "required": case.get("required") is not False,
                    "priority": case.get("priority"),
                    "rule_ids": _rule_ids(case.get("rule_ids"))})


def _combine(current: dict, other: dict) -> dict:
    # current is the newest description. The older obligation may only make it
    # stronger, never optional or lower priority.
    value = copy.deepcopy(current)
    if all("required" not in item or isinstance(item["required"], bool) for item in (current, other)):
        value["required"] = current.get("required") is not False or other.get("required") is not False
    if _known_priority(current.get("priority")) and _known_priority(other.get("priority")):
        value["priority"] = min((current["priority"], other["priority"]), key=_PRIORITIES.__getitem__)
    left, right = _rule_ids(current.get("rule_ids")), _rule_ids(other.get("rule_ids"))
    if left is not None and right is not None and ("rule_ids" in current or "rule_ids" in other):
        value["rule_ids"] = sorted(set(left + right))
    return value


def merge(previous: Any, updates: Any, *, history: Any = None) -> tuple[list[Any], list[Any]]:
    """Return active cases and deduplicated definition history, without mutation.

    Newest cases keep presentation/order. Changed behavior, scope, log evidence,
    or unknown metadata stays as a separate active version. History holds exact
    definitions affected by consolidation; it is not an acceptance record.
    Non-dict legacy rows are retained and can never inherit checked status.
    """
    old = previous if isinstance(previous, list) else []
    new = updates if isinstance(updates, list) else []
    kept: list[Any] = []
    positions: dict[tuple[str, str], int] = {}
    originals: dict[tuple[str, str], list[dict]] = {}
    retained_history = copy.deepcopy(history) if isinstance(history, list) else []
    recorded = {_encoded(row) for row in retained_history}

    def remember(case: dict, reason: str) -> None:
        record = {"case": copy.deepcopy(case), "identity": identity(case),
                  "content_version": content_version(case), "reason": reason}
        signature = _encoded(record)
        if signature not in recorded:
            recorded.add(signature)
            retained_history.append(record)

    for case in new + old:
        key = _merge_key(case)
        if key is None:
            kept.append(copy.deepcopy(case))
            continue
        originals.setdefault(key, []).append(case)
        if key not in positions:
            positions[key] = len(kept)
            kept.append(copy.deepcopy(case))
        else:
            kept[positions[key]] = _combine(kept[positions[key]], case)

    for key, values in originals.items():
        combined = kept[positions[key]]
        for case in values:
            if case != combined:
                remember(case, "consolidated_definition")
    update_keys: dict[str, set[str]] = {}
    for case in new:
        if (key := _merge_key(case)) is not None:
            update_keys.setdefault(key[0], set()).add(key[1])
    for case in old:
        key = _merge_key(case)
        if key is not None and any(version != key[1] for version in update_keys.get(key[0], ())):
            remember(case, "retained_content_version")
    return kept, retained_history


def normalize(cases: Any, *, history: Any = None) -> tuple[list[Any], list[Any]]:
    """Consolidate one existing list; callers must persist the returned history."""
    return merge([], cases, history=history)


def remap_checks(previous_cases: Any, previous_checks: Any, merged_cases: Any,
                 affected_cases: Any = None) -> list[bool]:
    """Keep only unanimous, unchanged prior approvals; never turn missing into pass.

    Every old duplicate must be explicitly True. Incomplete legacy dictionaries
    may carry only an exact, full-definition match; no semantic substitutions
    or omitted fields are accepted for those historical user records.
    A new version, stronger
    obligation, new rule association or affected family resets acceptance.
    Positional booleans have no authority without matching case definitions.
    """
    old = previous_cases if isinstance(previous_cases, list) else []
    checks = previous_checks if isinstance(previous_checks, list) else []
    merged = merged_cases if isinstance(merged_cases, list) else []
    affected = {identity(case) for case in (affected_cases if isinstance(affected_cases, list) else [])
                if isinstance(case, dict)}

    def approval_key(case: Any) -> tuple[str, str] | None:
        if not isinstance(case, dict):
            return None
        return _merge_key(case) if _complete(case) else ("legacy_exact", _digest(case))

    def approval_version(case: dict) -> str:
        return content_version(case) if _complete(case) else _digest(case)

    observations: dict[tuple[str, str], list[tuple[str, bool]]] = {}
    for index, case in enumerate(old):
        if (key := approval_key(case)) is not None:
            observations.setdefault(key, []).append((approval_version(case),
                                                     index < len(checks) and checks[index] is True))
    result = []
    for case in merged:
        key = approval_key(case)
        records = observations.get(key, [])
        result.append(bool(key and identity(case) not in affected and records
                           and all(checked and version == approval_version(case) for version, checked in records)))
    return result
