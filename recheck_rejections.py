"""Retain rejected observations without treating an old candidate as current proof."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import uuid

MAX_SOURCE_RETRIES = 2
STABLE_SAMPLE_DELAY = 1.0
MAX_STABILITY_SAMPLES = 4
RETRYABLE_KINDS = frozenset({"source_changed", "material_changed"})


def legacy_report(execution, directory, validate):
    """Recover an owned old output only as untrusted candidate diagnostics."""
    if execution.get("recheckDiagnostics"):
        return None
    rejected = execution.get("blockerRecheck") or {}
    run = rejected.get("run") or {}
    if (rejected.get("status") != "error" or run.get("sessionSlot") != "blockerRecheck"
            or not run.get("finishedAt") or not run.get("runId")):
        return None
    try:
        uuid.UUID(run["runId"])
        path = Path(run.get("outputPath", ""))
        if (not path.is_absolute() or path.is_symlink() or path.parent.resolve() != Path(directory).resolve()
                or not path.name.startswith("blocker-recheck-") or path.suffix != ".json"
                or not path.is_file() or path.stat().st_size > 4 * 1024 * 1024):
            return None
        report = json.loads(path.read_text(encoding="utf-8"))
        validate(report, rejected.get("blockers") or [])
        return report
    except (OSError, ValueError, TypeError):
        return None


def diagnostic(report, *, kind, message, baseline, current_basis, run, at, blockers):
    report = copy.deepcopy(report) if isinstance(report, dict) else None
    original_ids = {row["id"] for row in blockers or [] if isinstance(row, dict) and isinstance(row.get("id"), str)}
    negative = []
    if report:
        for row in report.get("verification") if isinstance(report.get("verification"), list) else []:
            if isinstance(row, dict) and row.get("status") == "failed":
                negative.append({"check_id": row.get("check_id", ""), "scope": row.get("scope", ""),
                                 "finding": row.get("result") or row.get("check") or "候选版本检查失败",
                                 "evidence": copy.deepcopy(row.get("evidence") or ""), "status": "failed",
                                 "requires_recheck": True, "raw": copy.deepcopy(row)})
        for row in report.get("checks") if isinstance(report.get("checks"), list) else []:
            if isinstance(row, dict) and isinstance(row.get("status"), str) and row["status"] in {"open", "actionable"}:
                negative.append({"finding": row.get("finding") or "候选版本仍有未解决问题",
                                 "evidence": copy.deepcopy(row.get("evidence") or []),
                                 "status": row["status"], "requires_recheck": not isinstance(row.get("id"), str) or row["id"] not in original_ids,
                                 "raw": copy.deepcopy(row)})
    return {"status": "rejected", "kind": kind, "summary": message,
            "notice": "本轮报告未被采用：以下发现来自旧候选版本，尚未确认当前适用性；不是当前通过或验收证据。",
            "recorded_at": at, "baseline": copy.deepcopy(baseline),
            "current_basis": copy.deepcopy(current_basis), "run": copy.deepcopy(run or {}),
            "output_path": (run or {}).get("outputPath", ""), "negative_findings": negative}


def pending_checks(execution):
    """A rejected failure must be addressed in the next report, never silently lost."""
    current = execution.get("recheckDiagnostics") or {}
    if current.get("status") == "superseded":
        return []
    checks = []
    seen = set()
    for item in current.get("negative_findings") or []:
        if not item.get("requires_recheck"):
            continue
        raw = item.get("raw") or {}
        # A check pair can carry several independent failing commands/findings.
        # Each original observation must survive until this exact candidate is
        # addressed; pair-only deduplication silently loses later failures.
        identity = "rejected-check-" + hashlib.sha256(
            json.dumps(raw or item, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:20]
        if identity in seen:
            continue
        seen.add(identity)
        evidence = item.get("evidence") or []
        evidence = evidence if isinstance(evidence, list) else [evidence]
        checks.append({"id": identity, "status": "actionable",
                       "finding": "旧候选版本的负面发现待核实当前适用性：" + str(item["finding"]),
                       "evidence": ["原报告未采用，不能视为当前通过或已关闭：" + current.get("output_path", ""),
                                    *[str(value) for value in evidence]],
                       "next_action": "在当前稳定版本核实此发现；保留原失败，按实际结果继续修复或提供可定位的关闭证据。"})
    return checks


def pending_review_files(execution):
    """Candidate paths are wake inputs only, never trusted findings or proof.

    Review transport preserves the original JSON in each candidate check's
    evidence. Read only unresolved diagnostics; the caller validates every path
    against the checkout before observing any file.
    """
    current = execution.get("recheckDiagnostics") or {}
    if current.get("status") == "superseded":
        return []
    paths = set()
    for item in current.get("negative_findings") or []:
        raw = item.get("raw") or {}
        if not item.get("requires_recheck") or not str(raw.get("id") or "").startswith("unvalidated-review-"):
            continue
        for value in raw.get("evidence") or []:
            try:
                finding = json.loads(value) if isinstance(value, str) else None
            except ValueError:
                continue
            if isinstance(finding, dict) and isinstance(finding.get("file"), str) and finding["file"]:
                paths.add(finding["file"])
    return sorted(paths)


def save(execution, observation, report):
    prior = execution.get("recheckDiagnostics")
    if prior:
        execution.setdefault("recheckDiagnosticsHistory", []).append(copy.deepcopy(prior))
    # Keep unresolved candidate negatives across consecutive rejected attempts.
    if prior and prior.get("status") != "superseded":
        seen = {json.dumps(item.get("raw"), ensure_ascii=False, sort_keys=True)
                for item in observation["negative_findings"]}
        for item in prior.get("negative_findings") or []:
            if json.dumps(item.get("raw"), ensure_ascii=False, sort_keys=True) not in seen:
                observation["negative_findings"].append(copy.deepcopy(item))
    execution["recheckDiagnostics"] = observation
    current = execution.get("blockerRecheck") or {}
    current["rejectedResult"] = copy.deepcopy(report)
    current["rejection"] = copy.deepcopy(observation)


def supersede(execution, *, at, run):
    current = execution.get("recheckDiagnostics")
    if current and current.get("status") != "superseded":
        execution.setdefault("recheckDiagnosticsHistory", []).append(copy.deepcopy(current))
        current.update(status="superseded", superseded_at=at, superseded_by=copy.deepcopy(run or {}))
