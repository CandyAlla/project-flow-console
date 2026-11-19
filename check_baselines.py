"""Generic, approved exclusion of unchanged optional local check inputs.

No command is executed and no failure becomes a pass. The approved contract
must explicitly declare complete deterministic file inputs and exclude an
unchanged baseline from delivery. Required checks never use this route.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import baseline_log_checks
import check_dependencies
import task_rules
import verification_results
from blocker_recovery import latest_user_inputs


KIND = "approved_unchanged_check_baseline"


def _signature(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _user_inputs_digest(task):
    values, seen = [], set()
    for event in latest_user_inputs(task, limit=40):
        value = {"note": str(event.get("note") or "").strip(), "answers": event.get("answers") or {}}
        signature = _signature(value)
        if signature not in seen and (value["note"] or value["answers"]):
            seen.add(signature)
            values.append(value)
    return _signature(values)


def _eligible(binding):
    return (isinstance(binding, dict) and binding.get("required") is False
            and binding.get("phase") == "implementation"
            and binding.get("baseline_policy") == "record_if_unchanged"
            and check_dependencies.declaration(binding))


def capture(task: dict, head: str, *, input_basis: dict | None = None) -> dict | None:
    """Called before the first implementation, never retroactively for a retry."""
    if task_rules.validate_binding(task) or not task_rules.current_digest(task):
        return None
    root = Path(task["worktree"]["path"]).resolve()
    checks = []
    for binding in (task_rules.view(task) or {}).get("checks", []):
        paths = _eligible(binding)
        if not paths:
            continue
        try:
            baseline = check_dependencies.fingerprint(root, paths, revision=head)
            if baseline != check_dependencies.fingerprint(root, paths):
                continue
        except (OSError, ValueError):
            continue
        checks.append({"check_id": binding["check_id"], "scope": binding["scope"],
                       "paths": paths, "revision": baseline})
    if not checks:
        return None
    return {"version": 1, "task_id": task["id"], "worktree": str(root), "head": head,
            "rule_contract_digest": task_rules.current_digest(task), "checks": checks,
            "plan_digest": (input_basis or {}).get("plan_digest"),
            "user_inputs_digest": _user_inputs_digest(task)}


def scope_requires_checks(task: dict) -> bool:
    record = (task.get("execution") or {}).get("checkBaseline") or {}
    return bool(not (task.get("plan") or {}).get("approved") or task_rules.validate_binding(task)
                or not record or record.get("version") != 1 or record.get("task_id") != task.get("id")
                or record.get("rule_contract_digest") != task_rules.current_digest(task)
                or record.get("user_inputs_digest") != _user_inputs_digest(task)
                or record.get("worktree") != str(Path((task.get("worktree") or {}).get("path") or "").resolve()))


def classify(task: dict, result: dict, context: dict, round_paths=()) -> dict | None:
    if scope_requires_checks(task):
        return None
    baseline = task["execution"]["checkBaseline"]
    if not baseline.get("plan_digest") or baseline["plan_digest"] != context.get("plan_digest"):
        return None
    root = Path(baseline["worktree"])
    rows = []
    current = check_dependencies.observe(task, root)
    for check in result.get("verification") or []:
        if (not isinstance(check, dict) or check.get("status") != "failed"
                or not isinstance(check.get("evidence"), str) or not check["evidence"].strip()):
            continue
        binding = task_rules.check_binding(task, check.get("check_id"), check.get("scope"))
        paths = _eligible(binding)
        entry = next((row for row in baseline.get("checks", []) if row.get("check_id") == check.get("check_id")
                      and row.get("scope") == check.get("scope") and row.get("paths") == paths), None)
        if not paths or not entry:
            continue
        recorded = check.get("verification_context") or {}
        now = verification_results.context_for_check({"worktree": str(root),
            "plan_revision": context.get("plan_digest"), "rule_contract_digest": task_rules.current_digest(task),
            "check_dependencies": current}, check, binding=binding)
        if (recorded.get("rule_contract_digest") != task_rules.current_digest(task)
                or recorded.get("dependency_mode") != "approved-inputs-v1"
                or verification_results.evidence_freshness(recorded, now, require_run=True)["status"] != "current"):
            continue
        try:
            if (check_dependencies.fingerprint(root, paths) != entry["revision"]
                    or check_dependencies.fingerprint(root, paths, revision=baseline["head"]) != entry["revision"]):
                continue
        except (OSError, ValueError):
            continue
        rows.append({**copy.deepcopy(entry), "signature": _signature(check)})
    if not rows:
        return None
    return {"kind": KIND, "task_id": task["id"], "basis": {key: str(context.get(key) or "") for key in baseline_log_checks.BASIS_KEYS},
            "checks": rows, "baseline": copy.deepcopy(baseline), "route": "notice",
            "evidence": ["服务端核对完整本地依赖与实施前基线内容一致；按已批准的可选检查范围保留历史失败。",
                         "未重新执行该检查，原 failed 未改写；本观察不证明功能通过，也不代替必需检查或人工验收。"]}


def current_inputs_match(assessment: dict, root: Path) -> bool:
    try:
        return all(check_dependencies.fingerprint(root, row["paths"]) == row["revision"]
                   and check_dependencies.fingerprint(root, row["paths"], revision=assessment["baseline"]["head"]) == row["revision"]
                   for row in assessment.get("checks") or []) and bool(assessment.get("checks"))
    except (KeyError, OSError, ValueError):
        return False


def matches(check: dict, assessment: dict, context: dict) -> bool:
    return bool(check.get("status") == "failed" and assessment.get("kind") == KIND
                # Current-input validation already reads the complete approved
                # dependency set. An unrelated edit/commit must not invalidate
                # this scoped observation through the global Git digest again.
                and all((assessment.get("basis") or {}).get(key) == str(context.get(key) or "")
                        for key in ("worktree", "plan_digest", "attachment_digest"))
                and any(row.get("check_id") == check.get("check_id") and row.get("scope") == check.get("scope")
                        and row.get("signature") == _signature(check) for row in assessment.get("checks") or []))
