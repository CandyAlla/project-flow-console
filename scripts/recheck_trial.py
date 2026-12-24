"""Evidence-only replay. Neither plan nor compare is a release decision.

Run with python3 -B -m scripts.recheck_trial [--output NEW.json].
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path

from scripts.recheck_trial_history import ROOT, _digest, _index, _require, load

BASIS = {"worktree", "head", "code_digest", "plan_digest", "attachment_digest", "rules",
         "approved", "inputs", "feedback", "checkInputs", "source_revision", "requirement_revision"}


def missing_steps(required, receipts):
    """A passed status on a partial command isn't coverage of the full contract."""
    gaps = []
    for check in required:
        if not (check["required"] and check["steps"] and check["executor"] == "local_check"):
            continue
        relevant = [v for v in receipts if (v["id"], v["scope"]) == (check["id"], check["scope"])]
        if not relevant:
            continue  # A different round's absence is not a failed local check.
        row = relevant[-1]
        if row["status"] != "passed":
            continue
        absent = sorted(set(check["steps"]) - set(row["steps"]))
        if absent:
            gaps.append({"id": check["id"], "scope": check["scope"], "missing": absent,
                         "fullSteps": check["steps"]})
    return gaps


def compare_issue(item):
    """The closest preceding dispatch, without using the current receipt."""
    last = item["prior"]
    result = {"id": item["id"], "previous": last["status"] if last else None,
              "owner": "model" if item["model"] else "retained"}
    if not last:
        return dict(result, delta=["no_previous_dispatch_item"])
    delta = [k for k in ("claim", "evidence", "basis_kind", "scope", "check_id", "records")
             if last[k] != item[k]]
    if not all(item[k] and last[k] for k in ("claim", "evidence", "basis_kind")):
        delta.append("incomplete")
    if last["rejected"]:
        delta.append("rejected")
    return dict(result, delta=delta)


def plan(before):
    """Only the pre-call view. No round ID, no outcome or no-change label."""
    prior = before["prior"] or {}
    current = before["checkpoint_basis"]
    gaps = list(before["gaps"])
    if not prior or prior["status"] != "completed" or prior["rejected"]:
        gaps.append("untrusted_previous_result")
    if not before["rule_digest"] or before["rule_digest"] != prior.get("rule_digest"):
        gaps.append("missing_or_different_rules")
    if not (before["approved"] is True and before["request_digest"] and BASIS <= current.keys()
            and current["rules"] == _digest(before["rule_digest"])):
        gaps.append("unbound_request")
    elif current != prior.get("checkpoint_basis"):
        gaps.append("previous_basis_missing_or_changed")
    if prior.get("failed") or prior.get("unknown"):
        gaps.append("previous_command_exits_need_triage")
    if not before.get("date") or before["date"] != prior.get("date"):
        gaps.append("date_changed_or_unknown")
    failures = [{k: v[k] for k in ("id", "scope", "command", "digest")}
                for v in prior.get("verification", []) if v["status"] == "failed"]
    if failures:
        gaps.append("previous_failed_verification")
    if prior.get("recovery_reports"):
        gaps.append("reported_recovery_regression")
    if before["changed_inputs"]:
        gaps.append("inputs_changed")
    if before["reasons"]:
        gaps.extend(before["reasons"])
    issues = _index(before["issues"], "id")
    items = [compare_issue(item) for item in issues.values()]
    obligations = _index(before["obligations"], "id")
    required = [c for c in before["required"] if c["required"]]
    retained = sorted(c["id"] for c in required if c["executor"] != "local_check")
    if before["stage"] == "execution":
        kind = "handoff_inventory" if prior.get("stage") == "blocker-recheck" else "implementation"
        # The absence of a code edit cannot be known until the implementation completes.
        gaps.append("no_change_unknown_before_execution")
    elif before["stage"] == "blocker-recheck":
        kind = "item_comparison" if before["dispatch"] else "contract_only"
        if not before["prior_linked"] or before["previous_request_status"] != "complete":
            gaps.append("no_link_to_completed_dispatch")
        if (not issues or len(set(before["requested"])) != len(before["requested"])
                or set(before["requested"]) != {i for i, v in issues.items() if v["model"]}):
            gaps.append("unbound_issue_set")
        if any(i["delta"] for i in items):
            gaps.append("issue_evidence_changed_or_missing")
        if any(i["previous"] != "resolved" for i in items):
            gaps.append("open_or_new_issue")
        if any(i["owner"] == "model" for i in items):
            gaps.append("model_judgment_requested")
        if any(i["owner"] == "retained" for i in items):
            gaps.append("retained_items_outside_request")
    else:
        return {"work": "outside_trial"}
    missing = missing_steps(required, prior.get("verification", []))
    if missing:
        gaps.append("partial_local_coverage")
    return {"work": kind, "gaps": sorted(set(gaps)), "items": items,
            "obligations": obligations, "retain": retained, "missingSteps": missing,
            "basis": _digest(current) if current else None, "request": before["request_digest"],
            "previousReceipt": prior.get("receipt_sha256"), "rules": before["rule_digest"],
            "previousFailures": failures, "previousRejection": prior.get("rejection"),
            "previousRecoveryReports": prior.get("recovery_reports", [])}


def reconcile(proposed, actual):
    """Post-call audit only. A changed decision can never count as a match."""
    checks = _index(actual["checks"] if actual["kind"] == "blocker-recheck" else actual["issues"], "id")
    old = proposed["obligations"]
    if proposed["work"] == "item_comparison":
        old = {i["id"]: {"status": i["previous"]} for i in proposed["items"] if i["owner"] == "model"}
    common = sorted(old.keys() & checks.keys())
    unknown = [i for i in common if not old[i]["status"]]
    transitions = [{"id": i, "from": old[i]["status"], "to": checks[i]["status"]}
                   for i in common if old[i]["status"] and old[i]["status"] != checks[i]["status"]]
    supplied = []
    for gap in proposed["missingSteps"]:
        supplied.append(dict(gap, reportedFull=any(
            v["id"] == gap["id"] and v["scope"] == gap["scope"] and v["status"] == "passed"
            and v["steps"] == gap["fullSteps"] for v in actual["verification"])))
    flags = []
    if actual["status"] != "completed" or actual["rejected"]:
        flags.append("rejected_or_incomplete")
    if actual["rule_digest"] != proposed["rules"]:
        flags.append("rule_mismatch")
    if actual["failed"] or actual["unknown"]:
        flags.append("command_exits_need_triage")
    if actual["changed_files"]:
        flags.append("changed_files")
    commands = actual["command_evidence"]
    if (not commands or len(commands) != actual["commands"]
            or len({v["id"] for v in commands}) != len(commands)
            or any(v["freshness"] != "current" or not v["before"] or v["before"] != v["after"]
                   or not v["output"] for v in commands)):
        flags.append("command_binding_incomplete")
    if old.keys() != checks.keys() or not checks:
        flags.append("unmatched_items")
    if transitions:
        flags.append("status_changes")
    if any(v["status"] != "resolved" for v in checks.values()):
        flags.append("unresolved")
    if any(not v["reportedFull"] for v in supplied):
        flags.append("missing_local_steps")
    if unknown:
        flags.append("no_previous_status")
    reruns = []
    for failed in proposed["previousFailures"]:
        matches = [v for v in actual["verification"] if all(
            failed[k] == v[k] for k in ("id", "scope", "command"))]
        reruns.append({"prior": failed["digest"], "sameCommandStatuses": [v["status"] for v in matches]})
    if any(v["status"] == "failed" for v in actual["verification"]):
        flags.append("verification_failed")
    return {"observed": actual["decision"], "reported": actual["reported_decision"],
            "rejection": actual.get("rejection"), "priorFailureComparison": reruns,
            "receipt": actual["receipt_sha256"], "statuses": dict(Counter(c["status"] for c in checks.values())),
            "missing": sorted(old.keys() - checks.keys()), "extra": sorted(checks.keys() - old.keys()),
            "unchanged": len(common) - len(transitions) - len(unknown), "noPriorStatus": unknown,
            "transitions": transitions, "local": supplied,
            "failedExits": actual["failed"], "unknownExits": actual["unknown"], "flags": flags}


def inventory(rows):
    """Longitudinal status repetition, including rejected reports only as observations."""
    seen, counts = {}, Counter()
    for row in rows:
        for item in row["actual"]["checks"]:
            key = row["task"], item["id"]
            counts["first" if key not in seen else "same" if seen[key] == item["status"] else "changed"] += 1
            seen[key] = item["status"]
    return dict(counts)


def handoff(execution, rows, results):
    """Independent, retrospective P30–32 joins. Later records never feed plan()."""
    attempts = execution["implementationAttemptHistory"]
    a, b = execution["blockerRecheckHistory"][4:6]
    adoption = execution["adoptedIssueReconciliation"]
    review = execution["evidenceReviewRuns"][2]
    candidate = review["candidate"]
    earlier, later = attempts[4:6]
    ledger = earlier["afterSnapshot"]
    p31, p32 = results["P31"], results["P32"]
    last = rows["P32"]["actual"]
    issue_ids = set(p32["before"]["obligations"])
    _require(ledger and ledger == later["beforeSnapshot"] == later["afterSnapshot"]
             and not later["changedFiles"] and not last["changed_files"]
             and later["status"] == "completed", "handoff code changed")
    keys = {"head", "worktree", "code_digest", "plan_digest", "attachment_digest"}
    for key, entry in [("P30", a), ("P31", b)]:
        binding = entry["acceptanceBinding"]
        actual = rows[key]["actual"]
        _require(entry["status"] == "complete" and not actual["rejected"] and actual["status"] == "completed"
                 and binding["run"]["runId"] == entry["run"]["runId"]
                 and binding["baseline"] == entry["baseline"]
                 and binding["requestFingerprint"] == entry["requestFingerprint"]
                 and binding["acceptedResultFingerprint"] == entry["acceptedResultFingerprint"]
                 and binding["ruleDigest"] == actual["rule_digest"] == last["rule_digest"]
                 and all(_digest(entry["baseline"][k]) == entry["dispatch"]["basis"][k] for k in keys),
                 "inconsistent accepted binding")
        raw = {_digest(x["id"]): x["status"] for x in entry["reportedResult"]["checks"]}
        accepted = {_digest(x["id"]): x["status"] for x in entry["result"]["checks"]}
        _require(len(raw) == len(entry["reportedResult"]["checks"]) == len(entry["result"]["checks"])
                 and raw == accepted == {x["id"]: x["status"] for x in actual["checks"]},
                 "reported and retained status discrepancy")
    _require(all(a["acceptanceBinding"][k] == b["acceptanceBinding"][k] for k in
                 ("taskId", "sourceGeneration", "requestFingerprint", "acceptedResultFingerprint", "baseline",
                  "ruleDigest", "planDigest", "inputDigest", "checksDigest", "requirementRevision", "evidenceContext"))
             and a["dispatch"]["basis"] == b["dispatch"]["basis"]
             and b["dispatch"]["previousRequestFingerprint"] == a["requestFingerprint"]
             and adoption["sourceRunId"] == a["run"]["runId"]
             and adoption["adoptionFingerprint"] == b["postAdoptionReconciliation"]
             and adoption["generation"] == b["acceptanceBinding"]["sourceGeneration"],
             "adoption or revision chain changed")
    _require(all(v == b["baseline"].get(k) for k, v in candidate["context"].items())
             and keys <= candidate["context"].keys()
             and sorted(ledger) == sorted(b["baseline"]["changed_files"])
             and candidate["requirement_revision"] == b["acceptanceBinding"]["requirementRevision"]
             and candidate["evidence_context"] == b["acceptanceBinding"]["evidenceContext"]
             and b["finishedAt"] <= later["startedAt"] <= later["finishedAt"] <= review["startedAt"],
             "subsequent review cannot be bound to this handoff")
    # The independent review covers all 28 implementation files. The 29th,
    # the plan, is separately accounted for in the plan binding.
    scope = set(candidate["scope"])
    extra = set(ledger) - scope
    _require(extra == {"Doc/plans/active/2026-12-21-android-paul-ad-queue.md"}
             and len(scope) == len(candidate["scope"]) and scope <= ledger.keys()
             and {k: ledger[k] for k in scope} == candidate["scope_fingerprints"],
             "different review coverage")
    remaining = adoption["payload"]["remaining_blocking_rows"]
    _require(len(remaining) == len(review["checks"]) == len(last["verification"]) == 1
             and remaining[0]["check_id"] == review["checks"][0]["check_id"] == "I-REVIEW"
             and remaining[0]["scope"] == review["checks"][0]["scope"]
             and review["checks"][0]["review_only"] is True
             and last["verification"][0]["scope"] == _digest(remaining[0]["scope"])
             and last["verification"][0]["id"] == "I-REVIEW"
             and last["verification"][0]["status"] == "skipped",
             "independent review is still required")
    old = {x["id"]: x["status"] for x in rows["P31"]["actual"]["checks"]}
    prior_open = {x["id"] for x in rows["P28"]["actual"]["issues"] if x["status"] != "resolved"}
    _require(old.keys() | prior_open == issue_ids and len(last["issues"]) == len(issue_ids)
             and {x["id"] for x in last["issues"]} == issue_ids
             and all(x["status"] == ("resolved" if old.get(x["id"]) == "resolved" else "pending_verification")
                     for x in last["issues"]), "missing item or changed obligation status")
    _require(not p31["after"]["transitions"] and not p31["after"]["missing"] and not p31["after"]["extra"]
             and len(old) == len(p31["before"]["items"])
             and results["P30"]["before"]["basis"] == p31["before"]["basis"] == p32["before"]["basis"]
             and p31["before"]["basis"] and p31["before"]["previousReceipt"] == results["P30"]["after"]["receipt"],
             "previous request cannot be compared")
    return {"P31": {"statusMatches": len(old), "changedEvidence": sum(
                "evidence" in i["delta"] for i in p31["before"]["items"]),
                "sameInputs": sum(not i["delta"] for i in p31["before"]["items"]),
                "sameRequestBody": results["P30"]["before"]["request"] == p31["before"]["request"],
                "requiresFreshReview": "fresh_recheck_requested" in b["dispatch"]["reasons"]},
            "P32": {"sameSnapshotFiles": len(ledger), "reviewFiles": len(scope), "planBoundSeparately": True,
                    "inventoryBefore": dict(Counter(v["status"] for v in p32["before"]["obligations"].values())),
                    "observedAfter": p32["after"]["statuses"], "retained": p32["before"]["retain"],
                    "independentReviewAtHandoff": "skipped", "reviewPacketBoundAfterHandoff": True}}


def paul_evidence(root, rows, results):
    from scripts.recheck_trial_history import load_paul
    report = handoff(load_paul(root), rows, results)
    report["P09"] = {"advertising": results["P09"]["after"]["local"],
                     "status": results["P09"]["after"]["statuses"]}
    report["P16_P17"] = {"P15Reported": results["P16"]["before"]["previousRecoveryReports"],
                         "P17Rejected": results["P17"]["after"]["rejection"],
                         "directDispatchRetained": all(rows[k]["before"]["dispatch"] for k in ("P16", "P17"))}
    report["P23"] = {"P22FailedChecks": results["P23"]["after"]["priorFailureComparison"],
                     "owners": dict(Counter(i["owner"] for i in results["P23"]["before"]["items"])),
                     "rejection": results["P23"]["after"]["rejection"]}
    report["timeExposureOnlyMs"] = {k: results[k]["afterTailBudgetMs"]
                                    for k in ("P09", "P16", "P17", "P23", "P31", "P32")}
    report["sixRoundsAfterTailBudgetMs"] = sum(report["timeExposureOnlyMs"].values())
    return report


def replay(root=ROOT):
    rows = load(root)
    proposals = [plan(x["before"]) for x in rows]
    by_id = _index(rows, "id")
    results = {}
    for row, proposed in zip(rows, proposals):
        actual = row["actual"]
        if actual["kind"] not in ("blocker-recheck", "nochange"):
            continue
        results[row["id"]] = {"kind": actual["kind"], "before": proposed,
                              "after": reconcile(proposed, actual), "durationMs": actual["ms"],
                              "afterTailBudgetMs": actual["ms"] - actual["after"] + 30000
                              if actual["status"] == "completed" else actual["ms"]}
    summary = {}
    for kind in ("blocker-recheck", "nochange"):
        group = [v for v in results.values() if v["kind"] == kind]
        summary[kind] = {"calls": len(group), "originalMs": sum(x["durationMs"] for x in group),
                         "afterTailBudgetMs": sum(x["afterTailBudgetMs"] for x in group),
                         "work": dict(Counter(x["before"]["work"] for x in group))}
    dispatched = {k: v for k, v in results.items() if v["before"]["work"] == "item_comparison"}
    items = [i for v in dispatched.values() for i in v["before"]["items"]]
    summary["blocker-recheck"].update(
        dispatchedItems=dict(Counter(i["owner"] for i in items)),
        sameItemInputs=sum(not i["delta"] for i in items),
        moreThanRequested={k: len(v["after"]["extra"]) for k, v in dispatched.items() if v["after"]["extra"]},
        noDispatchReceiptCount=sum(sum(v["after"]["statuses"].values()) for v in results.values()
                                   if v["before"]["work"] == "contract_only"))
    summary["nochange"]["exactHandoffInventory"] = [
        k for k, v in results.items() if v["before"]["work"] == "handoff_inventory"
        and v["before"]["obligations"] and not v["after"]["missing"] and not v["after"]["extra"]]
    _require((len(rows), len(results), summary["nochange"]["calls"]) == (100, 34, 8), "cohort changed")
    return {"mode": "offline_only", "formalCallsSkipped": 0, "measuredSavingsMs": 0,
            "summary": summary, "preCallScreened": len(rows), "receiptHistory": inventory(rows),
            "paul": paul_evidence(root, by_id, results), "rounds": results,
            "limits": ["所有正式调用保留。按 30 秒收尾预算列出涉及的时间，不能当作净节省。",
                       "回执首次和重复统计含拒收记录，仅用于观察。命令非零退出需区分查询、负例和失败。",
                       "派发缺失时只能核对规则或事后回执。无代码变化只能事后确认。",
                       "同一项输入未变只表示上轮声明、版本证据和范围一致。仍要保留强制复核和原执行证明。",
                       "缺完整派发时，差异仅相对上次清单。回执中超出派发的项目不代表已证实的新缺陷。"]}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path)
    args = cli.parse_args()
    report = replay()
    if args.output:
        with args.output.open("x", encoding="utf8") as output:
            json.dump(report, output, indent=2, ensure_ascii=False)
            output.write("\n")
    print(json.dumps(report["summary"] if args.output else report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
