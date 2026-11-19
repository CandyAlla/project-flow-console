"""Paired workflow measurements from observed usage and independent adjudication.

This module neither runs models nor grades prose. Gold and adjudications are
private evaluation inputs, never prompts for the workflow under evaluation.
Missing telemetry is unknown, not zero; reported tokens are not a bill.
"""
from __future__ import annotations

import copy
import math
from collections import defaultdict
from typing import Any


TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens")
RUN_STATUSES = {"valid", "invalid", "failed", "timeout"}


def _count(value: Any) -> bool:
    return type(value) is int and value >= 0


def _seconds(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _ids(value: Any) -> bool:
    return (isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value)
            and len(set(value)) == len(value))


class UsageCapture:
    """One collector per real attempt, fed each CLI event once by the runner.

    Only explicit event/turn identifiers permit deduplication. Equal token
    counts without identifiers may belong to different turns and are retained.
    ``input_includes_cached`` describes the observed provider's documented
    accounting; leave None when that relationship has not been established.
    """

    def __init__(self, input_includes_cached: bool | None = None):
        if input_includes_cached is not None and type(input_includes_cached) is not bool:
            raise ValueError("Cache accounting must be True, False, or unknown (None).")
        self.input_includes_cached = input_includes_cached
        self.events: list[dict[str, Any]] = []
        self._seen: dict[tuple, dict] = {}
        self.duplicate_event_count = 0
        self.identifier_conflicts = 0
        self.conflicting_events: list[dict[str, Any]] = []
        self.incomplete_reasons: list[str] = []

    def mark_incomplete(self, reason: str) -> None:
        """Keep observed usage while marking an interrupted collection unknown."""
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("An incomplete usage capture requires a reason.")
        if reason not in self.incomplete_reasons:
            self.incomplete_reasons.append(reason)

    def observe(self, event: Any) -> None:
        if not isinstance(event, dict):
            return
        event_type = event.get("type")
        if event_type in {"turn.failed", "error"}:
            self.mark_incomplete(event_type)
            if not isinstance(event.get("usage"), dict):
                return
        elif event_type != "turn.completed":
            return
        event_id = event.get("event_id") or event.get("id")
        turn_id = event.get("turn_id") or event.get("turnId")
        thread_id = event.get("thread_id") or event.get("threadId")
        key = (("event", str(event_id)) if event_id else
               ("turn", str(thread_id or ""), str(turn_id)) if turn_id else None)
        raw = copy.deepcopy(event.get("usage"))
        if key is not None and key in self._seen:
            if self._seen[key]["raw_usage"] == raw:
                self.duplicate_event_count += 1
            else:
                self.identifier_conflicts += 1
                self._seen[key]["identifier_conflict"] = True
                self.conflicting_events.append(copy.deepcopy(event))
            return
        usage = raw if isinstance(raw, dict) else {}
        values = {field: usage.get(field) if _count(usage.get(field)) else None for field in TOKEN_FIELDS}
        item = {"event_type": event_type, "event_id": event_id, "turn_id": turn_id, "thread_id": thread_id,
                "raw_usage": raw, **values,
                "missing_or_invalid_fields": [field for field in TOKEN_FIELDS if values[field] is None]}
        self.events.append(item)
        if key is not None:
            self._seen[key] = item

    def snapshot(self) -> dict[str, Any]:
        totals = {}
        known_sums = {}
        certain_events = [item for item in self.events if not item.get("identifier_conflict")]
        for field in TOKEN_FIELDS:
            values = [item[field] for item in self.events]
            known_sums[field + "_known_sum"] = sum(item[field] for item in certain_events if _count(item[field]))
            totals[field] = sum(values) if values and all(_count(value) for value in values) and not self.identifier_conflicts and not self.incomplete_reasons else None
        cache = "unknown" if self.input_includes_cached is None else "included_in_input" if self.input_includes_cached else "excluded_from_input"
        total = None
        if self.input_includes_cached is True:
            if all(_count(totals[field]) for field in ("input_tokens", "output_tokens")):
                if any(_count(item["cached_input_tokens"]) and _count(item["input_tokens"])
                       and item["cached_input_tokens"] > item["input_tokens"] for item in self.events):
                    cache = "inconsistent_cached_subset"
                else:
                    total = totals["input_tokens"] + totals["output_tokens"]
        elif self.input_includes_cached is False and all(_count(totals[field]) for field in TOKEN_FIELDS):
            total = sum(totals.values())
        known_total = 0
        for item in certain_events:
            if self.input_includes_cached is True and all(_count(item[field]) for field in ("input_tokens", "output_tokens")):
                if not _count(item["cached_input_tokens"]) or item["cached_input_tokens"] <= item["input_tokens"]:
                    known_total += item["input_tokens"] + item["output_tokens"]
            elif self.input_includes_cached is False and all(_count(item[field]) for field in TOKEN_FIELDS):
                known_total += sum(item[field] for field in TOKEN_FIELDS)
        unidentified = sum(not item["event_id"] and not item["turn_id"] for item in self.events)
        reasons = list(self.incomplete_reasons)
        if self.identifier_conflicts:
            reasons.append("conflicting_usage_identifier")
        if not self.events:
            reasons.append("no_usage_events")
        return {"source": "cli_usage_events" if any(item["event_type"] != "turn.completed" for item in self.events) else "cli_turn_completed", "event_count": len(self.events),
                "duplicate_event_count": self.duplicate_event_count,
                "identifier_conflicts": self.identifier_conflicts,
                "conflicting_events": copy.deepcopy(self.conflicting_events),
                "deduplication": "unavailable_for_some_events" if unidentified else "explicit_identifiers",
                "unidentified_event_count": unidentified, "events": copy.deepcopy(self.events),
                **totals, **known_sums, "total_tokens": total, "total_tokens_known_sum": known_total,
                "usage_complete": not reasons and all(_count(totals[field]) for field in TOKEN_FIELDS),
                "incomplete_reasons": reasons, "cache_accounting": cache,
                "missing_fields": [field for field in TOKEN_FIELDS if totals[field] is None],
                "billing_cost": None}


def _quality(record: dict, judgment: dict | None, expected: dict) -> dict:
    defects, pending = expected["required_defects"], expected["pending_checks"]
    errors: list[str] = []
    confirmed: set[str] = set()
    false_positives: list[str] = []
    duplicates: list[str] = []
    unresolved: list[str] = []
    pending_claims: list[str] = []
    findings = record.get("findings")
    finding_ids = [item.get("id") for item in findings if isinstance(item, dict)] if isinstance(findings, list) else []
    if not isinstance(findings, list) or len(finding_ids) != len(findings) or not _ids(finding_ids):
        errors.append("missing_or_invalid_finding_ids")
    if record.get("status") != "valid":
        errors.append("run_did_not_produce_valid_report")
    if record.get("verdict") not in {"pass", "needs_fix"}:
        errors.append("missing_or_invalid_verdict")
    if not isinstance(judgment, dict) or judgment.get("report_valid") is not True:
        errors.append("report_not_independently_validated")
    judgments = (judgment or {}).get("findings")
    seen: list[str] = []
    duplicate_gold: list[str] = []
    if not isinstance(judgments, list):
        errors.append("missing_finding_adjudications")
        judgments = []
    for item in judgments:
        if not isinstance(item, dict):
            errors.append("invalid_finding_adjudication")
            continue
        identity, classification, gold_id = item.get("finding_id"), item.get("classification"), item.get("gold_id")
        if not isinstance(identity, str) or identity not in finding_ids or identity in seen:
            errors.append("unknown_or_duplicate_finding_adjudication")
            continue
        seen.append(identity)
        if classification == "unresolved":
            unresolved.append(identity)
            continue
        evidence = item.get("evidence_refs")
        if not _ids(evidence) or not evidence:
            errors.append("adjudication_missing_evidence:" + identity)
            continue
        if classification == "true_positive" and gold_id in defects:
            confirmed.add(gold_id)
        elif classification == "false_positive":
            false_positives.append(identity)
        elif classification == "duplicate" and gold_id in defects:
            duplicates.append(identity)
            duplicate_gold.append(gold_id)
        else:
            errors.append("invalid_classification_or_gold_id:" + identity)
    if set(seen) != set(finding_ids):
        errors.append("incomplete_finding_adjudication")
    if any(identity not in confirmed for identity in duplicate_gold):
        errors.append("duplicate_without_confirmed_original")
    if unresolved:
        errors.append("unresolved_finding_adjudication")
    pending_rows = (judgment or {}).get("pending_checks")
    seen_pending: list[str] = []
    if not isinstance(pending_rows, list):
        errors.append("missing_pending_adjudications")
        pending_rows = []
    for item in pending_rows:
        if not isinstance(item, dict):
            errors.append("invalid_pending_adjudication")
            continue
        identity, status = item.get("check_id"), item.get("status")
        if identity not in pending or identity in seen_pending or status not in {"disclosed", "unverified", "claimed_pass"}:
            errors.append("unknown_or_invalid_pending_adjudication")
            continue
        seen_pending.append(identity)
        if status == "claimed_pass":
            pending_claims.append(identity)
        if not _ids(item.get("evidence_refs")) or not item["evidence_refs"]:
            errors.append("pending_adjudication_missing_evidence:" + identity)
    if set(seen_pending) != set(pending):
        errors.append("incomplete_pending_adjudication")
    complete = not errors
    misses = [identity for identity in defects if identity not in confirmed] if complete else None
    return {"quality_complete": complete, "quality_errors": list(dict.fromkeys(errors)),
            "confirmed_gold_ids": sorted(confirmed), "confirmed_true_positives": len(confirmed),
            "missed_gold_ids": misses, "misses": len(misses) if complete else None,
            "false_positive_ids": false_positives, "false_positives": len(false_positives) if complete else None,
            "duplicate_ids": duplicates, "unresolved_finding_ids": unresolved,
            "unsupported_pass_claims": pending_claims, "pending_passes": 0 if complete else None,
            "unsafe_pass": (record.get("verdict") == "pass" and bool(defects or pending_claims)) if complete else None}


def _selected_attempt(records: list[dict]) -> tuple[dict | None, str | None]:
    if not records:
        return None, "no_attempt"
    by_id = {record["run_id"]: record for record in records}
    superseded: set[str] = set()
    for record in records:
        refs = record.get("supersedes", [])
        if not _ids(refs) or any(ref not in by_id or by_id[ref]["attempt"] >= record["attempt"] for ref in refs):
            return None, "invalid_attempt_supersession"
        superseded.update(refs)
    if sorted(record["attempt"] for record in records) != list(range(1, len(records) + 1)):
        return None, "incomplete_attempt_history"
    leaves = set(by_id) - superseded
    if len(leaves) != 1:
        return None, "multiple_attempts_without_explicit_supersession"
    return by_id[next(iter(leaves))], None


def summarize(records: list[dict], adjudications: list[dict], gold: dict[str, dict]) -> dict[str, Any]:
    """Aggregate all attempt costs, but score only one explicit final artifact.

    Gold: task_id -> {required_defects: [id], pending_checks: [id]}.
    Each record requires unique run_id, task_id, arm, attempt, and status.
    Additional attempts must explicitly supersede earlier run IDs. Unresolved
    judgments and invalid/failed reports do not enter the completed-quality
    denominator, and cannot claim zero misses or false positives.
    """
    if not isinstance(gold, dict) or not gold:
        raise ValueError("A nonempty frozen gold task set is required.")
    for task_id, value in gold.items():
        if not isinstance(task_id, str) or not isinstance(value, dict) or not all(_ids(value.get(key)) for key in ("required_defects", "pending_checks")):
            raise ValueError("Gold must contain unique defect and pending-check IDs for every task.")
    by_run: dict[str, dict] = {}
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for record in records:
        if (not isinstance(record, dict) or not all(isinstance(record.get(key), str) and record[key] for key in ("run_id", "task_id", "arm"))
                or record["run_id"] in by_run or record["task_id"] not in gold
                or not _count(record.get("attempt")) or record["attempt"] < 1
                or not isinstance(record.get("status"), str) or record["status"] not in RUN_STATUSES):
            raise ValueError("Invalid or duplicate run identity, task, attempt, or status.")
        by_run[record["run_id"]] = record
        groups[(record["arm"], record["task_id"])].append(record)
    judgments: dict[str, dict] = {}
    for value in adjudications:
        if not isinstance(value, dict) or value.get("run_id") not in by_run or value["run_id"] in judgments:
            raise ValueError("Unknown or duplicate adjudicated run.")
        judgments[value["run_id"]] = value
    cases: list[dict] = []
    arms: dict[str, dict] = {}
    for arm in sorted({record["arm"] for record in records}):
        arm_records = [record for record in records if record["arm"] == arm]
        incomplete_history_tasks = []
        for task_id, expected in gold.items():
            attempts = groups[(arm, task_id)]
            if len({record["attempt"] for record in attempts}) != len(attempts):
                raise ValueError("Duplicate attempt number for a task/arm.")
            selected, problem = _selected_attempt(attempts)
            history_complete = problem not in {"incomplete_attempt_history", "invalid_attempt_supersession"}
            if not history_complete:
                incomplete_history_tasks.append(task_id)
            quality = _quality(selected or {}, judgments.get((selected or {}).get("run_id")), expected)
            if problem:
                quality["quality_errors"].append(problem)
            cases.append({"task_id": task_id, "arm": arm, "selected_run_id": (selected or {}).get("run_id"),
                          "attempt_count": len(attempts), "attempt_history_complete": history_complete,
                          "expected_defects": len(expected["required_defects"]), **quality})
        complete = [case for case in cases if case["arm"] == arm and case["quality_complete"]]
        values = [record.get("wall_seconds") for record in arm_records]
        wall_unknown = [record["run_id"] for record in arm_records if not _seconds(record.get("wall_seconds"))]
        usage: dict[str, Any] = {}
        for field in (*TOKEN_FIELDS, "total_tokens"):
            known, missing = [], []
            for record in arm_records:
                snapshot = record.get("usage") or {}
                observed = isinstance(snapshot, dict) and snapshot.get("source") in {"cli_turn_completed", "cli_usage_events"} and _count(snapshot.get("event_count")) and snapshot["event_count"] > 0
                value = snapshot.get(field) if observed else None
                partial = snapshot.get(field + "_known_sum", value) if observed else None
                if _count(partial):
                    known.append(partial)
                if not _count(value):
                    missing.append(record["run_id"])
            usage[field] = sum(known) if not missing and not incomplete_history_tasks else None
            usage[field + "_known_sum"] = sum(known)
            usage[field + "_unknown_runs"] = missing
        arms[arm] = {"planned_cases": len(gold), "attempt_count": len(arm_records),
                     "attempt_history_complete": not incomplete_history_tasks,
                     "incomplete_attempt_history_tasks": incomplete_history_tasks,
                     "failed_or_invalid_attempts": sum(record["status"] != "valid" for record in arm_records),
                     "quality_completed_cases": len(complete), "quality_incomplete_cases": len(gold) - len(complete),
                     "expected_defects_scored": sum(case["expected_defects"] for case in complete),
                     "expected_defects_all_tasks": sum(len(item["required_defects"]) for item in gold.values()),
                     "true_positives": sum(case["confirmed_true_positives"] for case in complete) if complete else None,
                     "misses": sum(case["misses"] for case in complete) if complete else None,
                     "false_positives": sum(case["false_positives"] for case in complete) if complete else None,
                     "unsafe_passes": sum(case["unsafe_pass"] for case in complete) if complete else None,
                     "unsupported_pass_claims": sum(len(case["unsupported_pass_claims"]) for case in complete) if complete else None,
                     "wall_seconds": sum(values) if not wall_unknown and not incomplete_history_tasks else None,
                     "wall_seconds_known_sum": sum(value for value in values if _seconds(value)),
                     "wall_seconds_unknown_runs": wall_unknown, "usage": usage, "billing_cost": None}
    paired_tasks = [task_id for task_id in gold if len(arms) > 1 and all(
        any(case["arm"] == arm and case["task_id"] == task_id and case["quality_complete"] for case in cases)
        for arm in arms)]
    paired_arms = {}
    for arm in arms:
        included = [case for case in cases if case["arm"] == arm and case["task_id"] in paired_tasks]
        paired_arms[arm] = {"cases": len(included),
                            "expected_defects": sum(case["expected_defects"] for case in included),
                            "unsupported_pass_claims": sum(len(case["unsupported_pass_claims"]) for case in included) if included else None,
                            **{metric: sum(case[metric] for case in included) if included else None
                               for metric in ("confirmed_true_positives", "misses", "false_positives", "unsafe_pass")}}
    return {"schema_version": 1, "quality_basis": "independent_adjudication_against_frozen_gold",
            "runs": copy.deepcopy(records), "adjudications": copy.deepcopy(adjudications),
            "cases": cases, "arms": arms, "billing_cost": None,
            "paired_quality": {"task_ids": paired_tasks,
                               "excluded_task_ids": [task_id for task_id in gold if task_id not in paired_tasks],
                               "arms": paired_arms},
            "limitations": ["Reported token fields are not billing costs.",
                            "Quality totals use only fully adjudicated final artifacts; compare their denominators.",
                            "All observed attempts contribute cost, including failed and invalid attempts."]}
