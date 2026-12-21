"""Explicit local resolution of a rejected discussion's conflicting rules.

The raw output, previous rules and all evidence stay untouched. Only the normal
discussion publisher may commit a result after rechecking its preview revision.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import re

import codex_output
import discussion_handoffs
import discussion_presentation
import discussion_report_controller as reports
import discussion_report_recovery as recovery
import discussion_rule_repair
import task_rules
import workflow_gates


_STALE = "讨论依据或报告已变化，请重新核对本轮差异。"
_UNAVAILABLE = "本轮没有可沿用原规则的讨论报告，原记录已保留。"
_RECEIPT = re.compile(r"(discussion(?:-followup)?-\d{12})\.report-rejected\.json")


def eligible(task):
    """Cheap presentation hint. All authority comes from a fresh preview and replay."""
    discussion = task.get("discussion") or {}
    state = discussion.get("reportRecovery") or {}
    if not isinstance(state, dict):
        return False
    error = state.get("error")
    return bool(task.get("stage") == "discuss" and not task.get("archivedAt")
                and not (task.get("manualCompletion") or {}).get("at")
                and not task.get("activeJob") and task.get("jobState") not in {"queued", "running"}
                and not (task.get("plan") or {}).get("approved") and task.get("ruleContract")
                and discussion.get("status") == "error" and discussion.get("threadId")
                and discussion.get("generation") and discussion.get("result")
                and state.get("status") == "unrepairable" and state.get("attempted") is False
                and isinstance(error, str) and error.startswith(discussion_rule_repair.RETENTION_ERRORS)
                and discussion.get("error") == error)


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _required(path, limit=4_000_000):
    text = reports._read(path, limit)
    if not text:
        raise ValueError("Missing report material")
    return text


def _snapshot(c, task):
    if not eligible(task) or c.task_has_active_work(task):
        raise c.WorkflowError(_UNAVAILABLE)
    c.require_source_ready(task)
    discussion = task["discussion"]
    state = discussion["reportRecovery"]
    folder = c.task_dir(task["id"])
    receipt = Path(state["receiptPath"])
    match = _RECEIPT.fullmatch(receipt.name)
    if not match or folder.is_symlink() or receipt.parent != folder:
        raise c.WorkflowError(_STALE)
    stem = match[1]
    evidence = {"receipt": _required(receipt),
                "inputs": _required(folder / (stem + ".inputs.json")),
                "provenance": _required(folder / (stem + ".provenance-rejected.json")),
                "storedSchema": _required(c.SCHEMA_ROOT / "discussion.schema.json")}
    effective = folder / (stem + ".schema.json")
    # Match _schema for older runners using the unmodified stored contract.
    evidence["schema"] = (_required(effective, 256 * 1024) if effective.exists() or effective.is_symlink()
                          else evidence["storedSchema"])
    candidates = {folder / (stem + suffix) for suffix in (".json", ".message.txt")}
    output = Path(state["outputPath"])
    if output not in candidates:
        raise c.WorkflowError(_STALE)
    evidence["raw"] = _required(output, recovery.MAX_CONTENT_BYTES)
    other, = candidates - {output}
    if other.exists() or other.is_symlink():
        text = reports._read(other, recovery.MAX_CONTENT_BYTES)
        if text is None or text.strip() and text.strip() != evidence["raw"].strip():
            raise c.WorkflowError(_STALE)
        evidence["alternative"] = text
    files = {key: _digest(text) for key, text in evidence.items()}
    if (files["raw"] != state["contentHash"]
            or state.get("receiptHash", files["receipt"]) != files["receipt"]):
        raise c.WorkflowError(_STALE)
    inputs = codex_output.parse_structured_output(evidence["inputs"])[0]
    c.require_current_discussion(task, inputs["generationBasis"])
    if (inputs["taskId"] != task["id"] or inputs["basis"] != state["basis"]
            or reports.input_basis(c, task, inputs["context"]) != inputs["basis"]):
        raise c.WorkflowError(_STALE)
    revision = _digest(_json([task["id"], discussion["threadId"], task["ruleContract"],
                              task.get("userInputHistory"), files, state]))
    return revision, inputs, evidence


def _check_retained_obligations(c, previous, merged, ids):
    # A same-ID draft update need not explicitly retire its old check. Even
    # then the user's decision to keep a rule must not weaken its obligations.
    checks = {(row["check_id"], row["scope"]): row for row in merged["checks"]}
    for row in merged["checks"]:
        for ref in row.get("supersedes", []):
            checks[(ref["check_id"], ref["scope"])] = row
    for row in previous["checks"]:
        if not set(ids).intersection(row["rule_ids"]):
            continue
        current = checks.get((row["check_id"], row["scope"]))
        if not current or not task_rules._preserves_check_obligations(row, current):
            raise c.WorkflowError("原规则关联的检查义务有变化，请先核实检查范围和依据。")


def _replay(c, task):
    revision, inputs, files = _snapshot(c, task)
    state = task["discussion"]["reportRecovery"]
    receipt = codex_output.parse_structured_output(files["receipt"])[0]
    schema = codex_output.parse_structured_output(files["schema"])[0]
    stored = codex_output.parse_structured_output(files["storedSchema"])[0]
    raw = files["raw"]
    if (receipt.get("version") != 1 or receipt.get("repairable") is not False or "schemaError" in receipt
            or any(receipt[key] != state[key] for key in ("basis", "contentHash", "outputPath", "error"))
            or receipt["taskId"] != task["id"] or receipt["raw"] != raw
            or receipt["schemaHash"] != _digest(json.dumps(schema, sort_keys=True))
            or _json(receipt["schema"]) != _json(schema)):
        raise c.WorkflowError(_STALE)

    # Older provenance files have no independent content digest. Reconstruct
    # the proposal from the controller-bound raw output, never from a sidecar.
    proposal = codex_output.parse_structured_output(raw, schema)[0]
    proposal = reports.normalize_paths(c, task, inputs["context"], proposal)
    proposal = discussion_handoffs.preserve_conditional_choices(task["discussion"], proposal)
    proposal = task_rules.normalize_discussion_check_updates(task, workflow_gates.normalize_discussion_result(proposal))
    recorded = codex_output.parse_structured_output(files["provenance"])[0]
    if _json(proposal) != _json(recorded["payload"]):
        # Replay only the original strictly bounded display rewrite, if any.
        paths = discussion_presentation.readability_issues(proposal)
        display = discussion_presentation.display_fields(recorded["payload"])
        rewrite = {"replacements": [{"path": path, "text": display[path]} for path in paths]}
        proposal = discussion_presentation.apply_rewrite(proposal, rewrite, paths, stored)
    conflicts = task_rules.provenance_conflicts(task, proposal)
    origin = {"taskId": task["id"], "generation": task["discussion"]["generation"],
              "ruleDigest": task_rules.current_digest(task)}
    expected = {"basis": inputs["generationBasis"], "origin": origin, "payload": proposal, "conflicts": conflicts}
    ids = [item["rule_id"] for item in conflicts]
    rejected_id = state["error"].split("：", 1)[1].split("；", 1)[0]
    if rejected_id not in ids or _json(expected) != _json(recorded):
        raise c.WorkflowError(_STALE)

    old = {rule["id"]: rule for rule in task["ruleContract"]["rules"]}
    rules = proposal["rule_contract"]["rules"]
    for index, row in enumerate(rules):
        if row["id"] in ids:
            original = old[row["id"]]
            if sorted(row.get("supersedes", [])) != sorted(original.get("supersedes", [])):
                raise c.WorkflowError("规则替代关系有变化，请先核实新旧规则范围。")
            rules[index] = copy.deepcopy(original)
    # Validate stored shape (legacy rules may omit optional fields), original
    # check lineage and the normal slug gate. No approval or verification here.
    stored["properties"]["rule_contract"] = task_rules.proposal_schema()
    codex_output.parse_structured_output(_json(proposal), stored)
    merged = task_rules.update_from_discussion(copy.deepcopy(task), proposal, "local-rule-replay")
    _check_retained_obligations(c, task["ruleContract"], merged, ids)
    c.validate_worktree_slug(proposal.get("worktree_slug"))
    return {"revision": revision, "ruleIds": ids, "conflicts": conflicts}, proposal


def _checked(c, action, task):
    try:
        return action(c, task)
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError) as exc:
        raise c.WorkflowError("报告、规则或检查未通过本地复核，原记录已保留。") from exc


def preview(c, task):
    return _checked(c, _replay, task)[0]


def restore(c, task, *, revision, rule_ids):
    """Only an explicit choice covering every displayed conflict can restore it."""
    view, proposal = _checked(c, _replay, task)
    if revision != view["revision"]:
        raise c.WorkflowError(_STALE)
    if (not isinstance(rule_ids, list) or not all(isinstance(value, str) for value in rule_ids)
            or sorted(rule_ids) != sorted(view["ruleIds"])):
        raise c.WorkflowError("请逐项核对本轮全部冲突规则，确认保留原文。")
    return proposal


def require_current(c, task, revision):
    """Final check on the authoritative locked task, without a second rule merge."""
    current, inputs, _ = _checked(c, _snapshot, task)
    if current != revision:
        raise c.WorkflowError(_STALE)
    return inputs["context"]
