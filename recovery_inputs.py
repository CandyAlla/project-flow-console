"""Separate recovery intent from new evidence; never infer that a gap is closed."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path


_OPERATION = re.compile(
    r"(?:请|麻烦|帮我|请帮我)?\s*(?:继续|继续处理|继续执行|继续修复|继续检查|继续复核|继续工作|"
    r"修复并继续|按建议修复并继续|按批准范围继续|按既有授权继续|处理阻塞|复核当前阻塞|"
    r"重新核实|重新检查|重新复核|重试|再试一次|再试|恢复执行|按建议继续|好的|好|可以|确认|"
    r"continue|retry|resume|try again|ok|okay|proceed)\s*", re.I)
_OPERATION_ANSWERS = {"recovery_choice", "issueIds", "issue_ids", "selected_issue_ids"}


def operational_note(text) -> bool:
    """Only discard known operation-only clauses; unknown text may be a decision."""
    if not isinstance(text, str) or not text.strip():
        return True
    parts = [item.strip() for item in re.split(r"[。.!！,，;；\n]+", text) if item.strip()]
    return bool(parts) and all(_OPERATION.fullmatch(item) for item in parts)


def meaningful_user_inputs(task: dict) -> list[dict]:
    # Lazy import permits blocker_recovery to use this function in its own basis.
    import blocker_recovery
    values = {}
    for item in blocker_recovery.latest_user_inputs(task, limit=40):
        note = str(item.get("note") or "").strip()
        answers = {key: value for key, value in (item.get("answers") or {}).items()
                   if key not in _OPERATION_ANSWERS}
        value = {"note": "" if operational_note(note) else note, "answers": answers}
        if value["note"] or answers:
            values.setdefault(_encoded(value), value)
    return list(values.values())


def _encoded(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def pure_external_issues(execution: dict) -> list[dict]:
    """Only an accepted, complete external classification can suppress a call.

    A controller-rejected local receipt can also be labelled open. The original
    report, local routing and Review findings must agree before waiting.
    """
    recheck = execution.get("blockerRecheck") or {}
    if recheck.get("status") != "complete" or recheck.get("consumedAt"):
        return []
    accepted = (recheck.get("result") or {}).get("checks") or []
    reported = (recheck.get("reportedResult") or recheck.get("result") or {}).get("checks") or []
    issues = (execution.get("recovery") or {}).get("issues") or accepted
    if not issues or any(not isinstance(item, dict) for item in [*issues, *accepted, *reported]):
        return []
    if any(item.get("status") not in {"open", "resolved", "pending_verification"} for item in issues):
        return []
    opens = [item for item in issues if item.get("status") == "open"]
    if not opens or any(not item.get("id") for item in opens):
        return []
    accepted_by_id = {item.get("id"): item for item in accepted}
    reported_by_id = {item.get("id"): item for item in reported}
    # Retained negatives keep their prior provenance; never claim they were
    # newly reported by the model that only received the changed subset.
    retained_ids = {row.get("issueId") for row in (recheck.get("dispatch") or {}).get("reusedIssues", [])
                    if row.get("reuseKind") == "unchanged_classification"}
    for item in recheck.get("retainedChecks") or []:
        if item.get("id") in retained_ids:
            reported_by_id.setdefault(item["id"], item)
    if any(accepted_by_id.get(item["id"], {}).get("status") != "open"
           or reported_by_id.get(item["id"], {}).get("status") != "open" for item in opens):
        return []
    if any(item.get("status") == "actionable" for item in [*accepted, *reported]):
        return []
    review = execution.get("review") or {}
    if review.get("verdict") == "needs_fix" or execution.get("reviewBindingErrors"):
        return []
    for row in (execution.get("checkResults") or {}).get("items") or []:
        if row.get("route") != "blocking":
            continue
        if row.get("next_step") in {"repair", "independent_review"}:
            return []
        if (row.get("next_step") == "refresh_evidence"
                and (row.get("binding") or {}).get("executor") == "local_check"):
            return []
        if row.get("recovery_issue_id") not in {item["id"] for item in opens}:
            return []
    return opens


def external_wait_snapshot(task: dict, context: dict, feedback: str = "") -> dict:
    issues = pure_external_issues(task.get("execution") or {})
    if not issues:
        return {}
    source = task.get("source") or {}
    material = {"source": source, "sourceRead": task.get("sourceRead") or {},
                "supplementalMaterials": task.get("supplementalMaterials") or {}}
    files = {}
    if source.get("type") in {"file", "existing_file"}:
        try:
            material["fileDigest"] = hashlib.sha256(Path(source["filePath"]).read_bytes()).hexdigest()
            files["source"] = material["fileDigest"]
        except (OSError, KeyError, TypeError, ValueError):
            return {}  # Unavailable input cannot prove the old evidence unchanged.
    # An approved dependency can be a missing or ignored file. Watch its
    # content without treating arbitrary checkout edits as external evidence.
    if task.get("ruleContract") and context.get("worktree"):
        import check_dependencies
        observed = check_dependencies.observe(task, context["worktree"])
        if observed:
            if any(value.get("error") for value in observed.values()):
                return {}
            files["dependencies"] = observed
    import task_rules
    inputs = meaningful_user_inputs(task)
    extra = str(feedback or "").strip()
    # Generated recovery wrappers are operation intent; the original note is
    # already recorded above. Never append the wrapper as new product evidence.
    execution = task.get("execution") or {}
    choices = [execution.get("lastRecoveryChoice"), *(execution.get("recoveryChoiceHistory") or [])]
    generated = any(isinstance(item, dict) and item.get("instruction") == extra for item in choices)
    if extra and not generated and not operational_note(extra):
        value = {"note": extra, "answers": {}}
        if value not in inputs:
            inputs.append(value)
    basis = {
        "issues": sorted(item["id"] for item in issues),
        "inputs": inputs,
        "material": material,
        "context": {key: context.get(key) for key in ("worktree", "plan_digest", "attachment_digest")},
        "rule_contract_digest": context.get("rule_contract_digest") or task_rules.current_digest(task),
    }
    snapshot = {"version": 1, "digest": hashlib.sha256(_encoded(basis).encode()).hexdigest(),
                "issueIds": basis["issues"]}
    if files:
        snapshot["filesDigest"] = hashlib.sha256(_encoded(files).encode()).hexdigest()
    return snapshot


def should_hold_external(task: dict, context: dict, feedback: str = "", *, force: bool = False,
                         snapshot: dict | None = None) -> bool:
    if force:
        return False
    execution = task.get("execution") or {}
    saved = (execution.get("automaticRecovery") or {}).get("externalWaitBasis") or {}
    current = external_wait_snapshot(task, context, feedback) if snapshot is None else snapshot
    if current.get("filesDigest") and saved and "filesDigest" not in saved:
        # File bytes were already covered by v1's material digest. For older
        # rule-bound tasks compare the original controller observation too.
        if {k: v for k, v in current.items() if k != "filesDigest"} != saved:
            return False
        previous = (execution.get("blockerRecheck") or {}).get("dependencyObservation") or {}
        if previous.get("checks") and context.get("worktree"):
            import check_dependencies
            return previous["checks"] == check_dependencies.observe(task, context["worktree"])
        return True
    return bool(current and saved and current == saved)
