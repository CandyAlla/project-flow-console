"""Exact, server-derived identities for check recovery; never infers semantic closure."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def check_identity(check_id: Any, scope: Any) -> str:
    """Keep exact scope spelling and the existing check-gap identity format."""
    return "check-gap-" + _digest([check_id, scope])


def _evidence_gap(row: dict[str, Any]) -> bool:
    binding = row.get("binding") if isinstance(row.get("binding"), dict) else {}
    return bool(row.get("route") == "blocking" and row.get("status") in {"skipped", "passed"}
                and (row.get("reason_category") in {"missing_result", "missing_evidence", "stale_evidence"}
                     or (row.get("status") == "skipped" and binding.get("required") is True
                         and binding.get("phase") == "implementation")))


def blocker_message(row: dict[str, Any]) -> str:
    identity = _text(row.get("check_id"))
    label = _text(row.get("check")) or identity or "未命名检查"
    if row.get("source") == "required_contract":
        prefix = "必需检查缺少对应结果" if isinstance(row.get("binding"), dict) else "检查契约尚未满足"
        message = f"{prefix}：{identity or label}"
    elif row.get("status") == "failed":
        message = f"自动检查未通过：{label}"
    else:
        message = f"检查证据尚未满足要求：{identity or label}"
    scope = row.get("scope")
    if isinstance(scope, str) and scope:
        message += f"；范围：{scope}"
    if reason := _text(row.get("reason")):
        message += f"；原因：{reason}"
    return message


def annotate_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return copies with stable group identities and separate ledger occurrences.

    Missing/stale rows for one approved obligation share its recovery ID. Real
    failures keep distinct record identities; all original ledger rows remain.
    """
    annotated = copy.deepcopy(rows)
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in annotated:
        identity = check_identity(row.get("check_id"), row.get("scope"))
        row["recovery_issue_id"] = identity
        groups.setdefault(identity, []).append(row)
    for identity, members in groups.items():
        if len(members) < 2:
            continue
        used: dict[str, int] = {}
        for row in members:
            if _evidence_gap(row):
                # A new skipped result and an old stale pass describe one
                # unmet check obligation, not two independent failures.
                continue
            # Ignore the derived fields when no original ledger hash is present.
            original = {key: value for key, value in row.items()
                        if key not in {"recovery_issue_id", "reason_category"}}
            suffix = _digest(row.get("record_id") or original)
            used[suffix] = used.get(suffix, 0) + 1
            row["recovery_issue_id"] = identity + "-" + suffix
            if used[suffix] > 1:
                row["recovery_issue_id"] += "-" + str(used[suffix])
    return annotated


def _legacy_id(message: str) -> str:
    return "legacy-" + hashlib.sha256(re.sub(r"\s+", " ", message.strip()).encode()).hexdigest()[:20]


def _closeable(row: dict[str, Any], rows: list[dict[str, Any]]) -> bool:
    """Whether one current row can close an issue for its exact check+scope.

    Mirrors the closure proof below: current freshness, real evidence, a
    passed/observed route, and no independent failure of the same pair.
    """
    if not isinstance(row, dict):
        return False
    if (row.get("freshness") or {}).get("status") != "current":
        return False
    evidence = row.get("evidence")
    evidence = evidence if isinstance(evidence, list) else [evidence]
    if not any(_text(value) for value in evidence):
        return False
    if row.get("route") not in {"passed", "notice"}:
        return False
    if not (row.get("status") == "passed" or row.get("source") == "observed"):
        return False
    pair = (row.get("check_id"), row.get("scope"))
    return not any(other.get("route") == "blocking" for other in rows
                   if (other.get("check_id"), other.get("scope")) == pair)


def _base_identity(identity: str) -> str:
    """Split one historical record ID from its (check_id, scope) group.

    ``annotate_rows`` appends a record digest to independent failures so they
    stay separate. Once that exact record is gone from the active ledger, the
    suffix names nothing; the group prefix still names the one check+scope.
    """
    match = re.fullmatch(r"(check-gap-[0-9a-f]{64})-[0-9a-f]{64}(?:-[0-9]+)?", identity)
    return match.group(1) if match else ""


def _exact_scoped_server_finding(finding: str, row: dict[str, Any]) -> bool:
    """Require the full server envelope without guessing a scope boundary.

    Scope text can itself contain punctuation, including a reason delimiter.
    An arbitrary trailing explanation cannot prove where that scope ends.
    """
    labels = {_text(row.get("check_id")), _text(row.get("check"))} - {""}
    for label in labels:
        for prefix in ("必需检查缺少对应结果", "检查契约尚未满足", "自动检查未通过", "检查证据尚未满足要求"):
            expected = f"{prefix}：{label}；范围：{row.get('scope', '')}"
            reason = _text(row.get("reason"))
            if finding == expected or (reason and finding == expected + "；原因：" + reason):
                return True
    return False


def _exact_scoped_check_finding(finding: str, row: dict[str, Any]) -> bool:
    """Read the historical explicit check/scope envelope, never fuzzy prose.

    A colon alone cannot separate an unquoted scope from prose: historical
    scope A：B must never be interpreted as scope A plus finding B. Accept the
    complete scope alone or an explicit reason field with the exact server
    reason; leave all ambiguous prose untouched, including during routing.
    """
    identity, scope = row.get("check_id"), row.get("scope")
    if not isinstance(identity, str) or not identity or not isinstance(scope, str) or not scope:
        return False
    for separator in ("；", ";"):
        for marker in ("scope=", "scope：", "scope:"):
            prefix = identity + separator + marker
            if not finding.startswith(prefix):
                continue
            remainder = finding[len(prefix):]
            if remainder == scope:
                return True
            reason = _text(row.get("reason"))
            if reason and any(remainder == scope + boundary + reason
                              for boundary in ("；原因：", ";reason=", "；reason=")):
                return True
    return False


class RowIndex:
    """Private copy of one observed ledger for repeated lookups in one decision.

    A refreshed ledger must get a new index. Never attach this object to the
    task or reuse it across observations, even if the code digest is unchanged.
    """

    def __init__(self, rows):
        self.rows = annotate_rows([row for row in rows or [] if isinstance(row, dict)])
        self.aliases: dict[str, list[dict[str, Any]]] = {}
        self.by_check: dict[str, list[dict[str, Any]]] = {}
        for row in self.rows:
            self.aliases.setdefault(row["recovery_issue_id"], []).append(row)
            self.aliases.setdefault(_legacy_id(blocker_message(row)), []).append(row)
            # Previous completion gates used this exact unscoped failure string.
            if row.get("status") == "failed":
                label = _text(row.get("check")) or _text(row.get("check_id")) or "未命名检查"
                self.aliases.setdefault(_legacy_id("自动检查未通过：" + label), []).append(row)
            self.by_check.setdefault(_text(row.get("check_id")), []).append(row)


def reconcile(issues: Any, check_rows: Any, *, close_current: bool = False) -> list[dict[str, Any]]:
    """Normalize proven aliases using a freshly computed server projection.

    The caller owns freshness, locking and preservation of the original report.
    Neither model-supplied check metadata nor a resolved label is closure proof.
    Unknown/ambiguous aliases remain untouched. A current passed sibling cannot
    close an independent failed row of the same pair.
    """
    index = check_rows if isinstance(check_rows, RowIndex) else RowIndex(check_rows)
    rows, aliases, by_check = index.rows, index.aliases, index.by_check
    normalized: dict[str, dict[str, Any]] = {}
    ranks = {"resolved": 0, "pending_verification": 1, "actionable": 2, "open": 3}
    for original in issues or []:
        if not isinstance(original, dict) or not _text(original.get("id")):
            continue
        item = copy.deepcopy(original)
        identity = item["id"]
        matches = aliases.get(identity, [])
        finding = _text(item.get("finding"))
        if not matches and identity == _legacy_id(finding):
            matches = [row for row in rows if _exact_scoped_server_finding(finding, row)]
        if not matches and (identity.startswith("legacy-") or identity in by_check):
            matches = [row for row in rows if _exact_scoped_check_finding(finding, row)
                       and (identity.startswith("legacy-") or identity == row.get("check_id"))]
        # Raw CHK IDs are only aliases with an exact server finding; mentioning
        # a check ID in a separate business defect must not bind that defect.
        if not matches:
            matches = [row for row in by_check.get(identity, [])
                       if finding and (finding == blocker_message(row)
                                       or _exact_scoped_server_finding(finding, row))]
        if not matches and _base_identity(identity):
            # This exact historical record no longer exists in the active
            # ledger. Bind the stale label only when exactly one current row
            # owns the same check+scope and that row is itself closeable. Two
            # rows stay ambiguous, and an unresolved row is never rebound: an
            # orphan label must not keep or clear a real failure.
            group = aliases.get(_base_identity(identity)) or []
            if len(group) == 1 and _closeable(group[0], rows):
                matches = group
        unique = {}
        for candidate in matches:
            key = candidate["recovery_issue_id"]
            existing = unique.get(key)
            if existing is None or (candidate.get("route") == "blocking" and existing.get("route") != "blocking"):
                unique[key] = candidate
        row = next(iter(unique.values())) if len(unique) == 1 else None
        if row:
            item["id"] = row["recovery_issue_id"]
            if row.get("route") == "blocking" and item.get("status") in {"resolved", "pending_verification"}:
                item.update(status="actionable", next_action=_text(row.get("next_action")) or "完成当前检查并保留实际证据。")
            same_pair = [other for other in rows if all(other.get(key) == row.get(key) for key in ("check_id", "scope"))]
            current = (row.get("freshness") or {}).get("status") == "current"
            evidence = row.get("evidence")
            evidence = evidence if isinstance(evidence, list) else [evidence]
            evidence = [_text(value) for value in evidence if _text(value)]
            can_close = (current and evidence and row.get("route") in {"passed", "notice"}
                         and (row.get("status") == "passed" or row.get("source") == "observed")
                         and not any(other.get("route") == "blocking" for other in same_pair))
            # Route only a pure, unambiguous diagnostic. A separate defect may
            # quote the same check ID and still require implementation.
            can_defer = (current and evidence and len(same_pair) == 1 and row.get("route") == "verification"
                         and row.get("source") == "observed" and row.get("status") == "failed"
                         and row.get("reason_category") == "pending_acceptance" and _text(row.get("next_action"))
                         and (finding == "自动检查未通过：" + (_text(row.get("check")) or _text(row.get("check_id")))
                              or _exact_scoped_server_finding(finding, row) or _exact_scoped_check_finding(finding, row)))
            if close_current and (can_close or can_defer) and "status" in item:
                if can_defer:
                    item.update(status="pending_verification", next_action=row["next_action"])
                else:
                    item.update(status="resolved", next_action="按原流程继续 Review 和人工验收。")
                proof = (f"服务端当前检查账本：{row.get('check_id')}；scope：{row.get('scope')}；"
                         f"record_id：{row.get('record_id', '')}；route：{row.get('route')}。")
                item["evidence"] = list(dict.fromkeys([*(item.get("evidence") or []), proof, *evidence]))
        existing = normalized.get(item["id"])
        if existing is None:
            normalized[item["id"]] = item
        else:
            evidence = list(dict.fromkeys([*(existing.get("evidence") or []), *(item.get("evidence") or [])]))
            if ranks.get(item.get("status"), 4) > ranks.get(existing.get("status"), 4):
                normalized[item["id"]] = item
            normalized[item["id"]]["evidence"] = evidence
    return list(normalized.values())
