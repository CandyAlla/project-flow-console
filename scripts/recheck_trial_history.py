"""Frozen JamBus inputs for offline blocker and handoff trials.

load(root) returns [{id, task, before, actual}] in historical order. Only
`before` goes to the policy. IDs and task letters belong to the evaluator.
The nochange label is post-call information and only appears in actual.

before: stage, prompt_hash, dispatch, basis, changed_inputs, reasons,
request_fingerprint, previous_request_fingerprint, previous_request_status,
prior_linked, issues, checkpoint_basis, approved, request_digest, requested,
rule_digest, required, prior, obligations and gaps. All version fields under
checkpoint_basis are hashed separately, including the worktree location.
Dispatch issues carry id, claim, evidence, basis_kind, check_id, scope,
records, step, responsibility, reasons, model, retained and prior (the last
available dispatch's comparable issue with status and rejected). A missing
claim digest is distinct from an unchanged one. prior_linked is required to
attribute the earlier dispatch even when the issue ID stayed unchanged.
prior is the last finished receipt summary in this task, including checks,
issues, verification, decision, rejected, rejection, receipt_sha256 and checkpoint_basis.
obligations unites its checks with the previous accepted review's findings.
No future outcome is applied to an obligation. required contains the earlier
rule contract's checks. Only the two archived L-ADS steps have interpreted
labels (ads, ad_events). Other command texts are represented by hashes only.

actual: kind, ms, after (original tail), status, decision, reported_decision, rejected,
rejection (kind, reason code, summary_digest and full diagnostic digest, or None),
receipt_sha256, checks, issues, verification, checkpoint, checkpoint_count,
commands, failed, unknown, command_evidence and adoptions. Checks and issues
use hashed id, status and digest. Verification and required use check_id as
id, hashed scope and steps. command_evidence uses checkpoint-local IDs,
before/after basis hashes, freshness, exit and output digests. No assumption
is made that desensitized ledger ordinals are checkpoint command IDs.
"""
from __future__ import annotations

import copy
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re

from review_obligations import finding_id
from shadow_history import load_history
from task_rules import _content_digest

ROOT = Path(__file__).resolve().parents[1]
# The protocol pins activity ledgers and receipts, but not the mutable task
# documents. Bind these observations to the particular archived files read.
_TASK_SHA = {
    "D": "b63219513fd8d250fb4e0eedb0f5dac74df5eca99fe0fc1f7100f8c20182bb3f",
    "R": "b5148680e4c66116b9a6648a50d8accfb62667c9264e7c5357a7eae5404642e3",
    "P": "dcf121f6e157228ce13321c2bb838b795420b4669076bf08f5a30bd29bf40581",
    "C": "c47c196c306bab4cea6dc030630503dbac434b8aaec34349d5182b56b49ebc4d",
}
_RUNS_SHA = "661100829af7ca923dcc6283859114e146b93dc3170dfbdfb2ffd9c56770569d"
_HANDOFF_SHA = "25093a94975a943ce435572e67dab4b15cdb2b02a7556cf8665ecfda757a6dfc"


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _digest(value):
    return _sha(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())


def _load(path, expected, *, cancelled=False):
    _require(path.is_file() and not path.is_symlink() and not path.parent.is_symlink(), "unsafe source")
    raw = path.read_bytes()
    _require(_sha(raw) == expected, "historical source hash mismatch")
    return {} if cancelled and not raw else json.loads(raw)


def _index(rows, key):
    result = {}
    for row in rows:
        identity = row[key]
        _require(identity and identity not in result, "ambiguous identity")
        result[identity] = row
    return result


def load_paul(root=ROOT):
    """Return the pinned raw execution archive strictly for local post-call audit.

    This contains confidential command and result text. Never use as a
    decision input or serialize into the anonymized trial report.
    """
    tasks = Path(root) / ".runtime/jambus/tasks"
    paths = list(tasks.glob("7e2af27d-*/task.json"))
    _require(len(paths) == 1, "ambiguous Paul source")
    return _load(paths[0], _TASK_SHA["P"])["execution"]


def _rejections(execution):
    sources = [*execution.get("recheckDiagnosticsHistory", []), execution.get("recheckDiagnostics")]
    for entry in [*execution.get("blockerRecheckHistory", []), execution.get("blockerRecheck")]:
        if entry:
            sources.append(entry.get("rejection"))
    result = {}
    for item in sources:
        if not item or item.get("status") != "rejected":
            continue
        run = item["run"]["runId"]
        reason = "unclassified"
        if "不得替换本次未派发的项目" in item["summary"]:
            reason = "outside_dispatched_scope"
        elif "审查期间候选或授权发生变化" in item["summary"]:
            reason = "candidate_or_authorization_changed"
        detail = {"kind": item["kind"], "reason": reason,
                  "summary_digest": _digest(item["summary"]), "digest": _digest(item)}
        value = datetime.fromisoformat(item["recorded_at"]), detail
        _require(run not in result or result[run] == value, "conflicting rejection diagnostics")
        result[run] = value
    return result


def _check(row):
    return {"id": _digest(row["id"]), "status": row["status"], "digest": _digest(row)}


def _recovery_reports(checks):
    """Recognize explicit observations in old reports, never infer an execution or a pass."""
    cases = []
    for row in checks:
        evidence = row.get("evidence", [])
        if not isinstance(evidence, list):
            continue
        for text in evidence:
            if not isinstance(text, str) or "first=true" not in text or "date=2" not in text:
                continue
            for phrase, case in (("当天晚成功样本", "day_one"), ("隔日才恢复的样本", "next_day")):
                if phrase in text:
                    cases.append({"case": case, "evidence": _digest(text), "id": _digest(row["id"]),
                                  "observedFirst": True, "observedDay": 2, "status": row["status"]})
    return cases


def _steps(command):
    names = {"python3 -B Tools/Checks/check_android_paul.py --only ads": "ads",
             "python3 -B Tools/Checks/check_ad_events.py": "ad_events"}
    if not isinstance(command, str) or not command:
        return []
    # Only recognize exact recorded invocations. Comments, alternatives,
    # pipes and command substrings are not evidence of performing a step.
    words = [part.strip() for part in command.split("&&")]
    return [names[word] for word in words] if all(word in names for word in words) else []


def _requirements(contract, plan_text):
    out = []
    for check in contract.get("checks", []):
        inputs = check.get("input_dependencies") or {}
        paths = inputs.get("paths") or []
        steps = []
        if (check["check_id"] == "L-ADS" and inputs.get("complete") is True
                and "复跑现有广告事件检查" in check["pass_criteria"]
                and "Tools/Checks/check_ad_events.py" in paths
                and "Tools/Checks/check_android_paul.py" in paths
                and "`python3 -B Tools/Checks/check_ad_events.py`" in plan_text):
            steps = ["ads", "ad_events"]
        out.append({"id": check["check_id"], "scope": _digest(check["scope"]),
                    "executor": check.get("executor", ""), "phase": check["phase"],
                    "required": check["required"], "steps": steps,
                    "dependencies": _digest(inputs) if inputs.get("complete") is True else ""})
    return out


def _request_id(value):
    for key in ("id", "finding_id", "source_id"):
        if value.get(key):
            return _digest(value[key])
    return _digest([value["check_id"], value["scope"]])


def _checkpoint(cp, start):
    if not cp:
        return {}, None, "", []
    _require(datetime.fromisoformat(cp["startedAt"]) <= start, "late checkpoint")
    _require(cp["requestDigest"] == _digest(cp["requested"]), "request digest mismatch")
    basis = cp["basis"]
    requested = [_request_id(v) for v in cp["requested"]]
    _require(len(requested) == len(set(requested)), "duplicate requested identity")
    return ({k: _digest(v) for k, v in basis.items()}, basis.get("approved"),
            cp["requestDigest"], requested)


def _issue(row, evidence, model, retained, previous):
    identity = row["issueId"]
    check = row.get("check") or {}
    _require((identity in model) != (identity in retained), "ambiguous model/retained ownership")
    snapshot = evidence.get(identity, {})
    kind = snapshot.get("basisKind", "")
    if snapshot.get("version") == 3:
        _require(snapshot.get("check_id") and snapshot["check_id"] == check.get("check_id")
                 and snapshot.get("scope") and snapshot["scope"] == check.get("scope"),
                 "check snapshot outside dispatched scope")
        kind = "check_dependencies"
    return {
        "id": _digest(identity), "model": identity in model, "retained": identity in retained,
        "claim": _digest(row["claimDigests"]) if row.get("claimDigests") else "",
        "evidence": snapshot.get("digest", ""), "basis_kind": kind,
        "check_id": check.get("check_id", ""), "scope": _digest(check["scope"]) if check.get("scope") else "",
        "records": [_digest(v) for v in check.get("record_ids", [])],
        "reasons": list(row.get("reasons", [])), "step": row.get("nextStep", ""),
        "responsibility": row.get("responsibility", ""),
        "prior": copy.deepcopy(previous.get(_digest(identity))),
    }


def _dispatch(record, cp, start, previous, last_fingerprint):
    if not record:
        return {"dispatch": False, "basis": {}, "changed_inputs": [], "reasons": [],
                "request_fingerprint": "", "previous_request_fingerprint": "",
                "previous_request_status": "", "prior_linked": False, "issues": []}
    _require(datetime.fromisoformat(record["startedAt"]) <= start, "late dispatch")
    facts = record["dispatch"]
    basis = facts["basis"]
    for key in ("worktree", "head", "code_digest", "plan_digest", "attachment_digest"):
        _require(basis[key] == _digest(record["baseline"][key]), "dispatch basis mismatch")
        if cp:
            _require(basis[key] == _digest(cp["basis"][key]), "checkpoint basis mismatch")
    if cp:
        _require(cp["requested"] == record["modelBlockers"], "request inventory mismatch")
    model = _index(record["modelBlockers"], "id")
    retained = _index(record["retainedChecks"], "id")
    rows = [*facts["issues"], *facts.get("reusedIssues", [])]
    ids = _index(rows, "issueId").keys()
    _require(ids == _index(record["blockers"], "id").keys() == (model.keys() | retained.keys()),
             "dispatch inventory mismatch")
    previous_id = facts.get("previousRequestFingerprint", "")
    return {
        "dispatch": True, "basis": dict(basis), "changed_inputs": list(facts.get("changedInputs") or []),
        "reasons": list(facts["reasons"]), "request_fingerprint": record["requestFingerprint"],
        "previous_request_fingerprint": previous_id, "previous_request_status": facts["previousRequestStatus"],
        "prior_linked": bool(previous_id and previous_id == last_fingerprint),
        "issues": [_issue(q, facts.get("issueEvidence", {}), model, retained, previous) for q in rows],
    }


def _actual(row, run, body, cp, record):
    if record:
        _require((record.get("reportedResult") or record.get("rejectedResult")) == body,
                 "archived report differs from raw receipt")
    commands = []
    for item in (cp or {}).get("commands", []):
        _require(item["runId"] == row["run"], "foreign command evidence")
        commands.append({"id": _digest(item["eventId"]), "command": _digest(item["command"]),
                         "exit": item.get("exitCode"), "output": item.get("outputDigest") or "",
                         "freshness": item.get("freshness", "unknown"),
                         "before": _digest(item["basis"]) if item.get("basis") else "",
                         "after": _digest(item["observedBasis"]) if item.get("observedBasis") else ""})
    _require(len(commands) == row["checkpoint_count"], "checkpoint command count changed")
    verification = [{"id": v.get("check_id", ""), "scope": _digest(v.get("scope")),
                     "steps": _steps(v.get("command")), "command": _digest(v.get("command")),
                     "status": v["status"], "digest": _digest(v)}
                    for v in body.get("verification") or []]
    return {
        "kind": run["kind"], "ms": run["ms"], "after": run["after"], "status": row["status"],
        "decision": row["decision"], "reported_decision": row["reported_decision"],
        "rejected": row["rejected"], "receipt_sha256": row["receipt_sha256"],
        "checks": [_check(v) for v in body.get("checks", [])],
        "recovery_reports": _recovery_reports(body.get("checks", [])),
        "issues": [_check(v) for v in body.get("issues", [])],
        "verification": verification, "checkpoint": row["checkpoint"],
        "checkpoint_count": len(commands), "command_evidence": commands,
        "commands": len(row["commands"]), "failed": row["expected_failed"],
        "unknown": row["expected_unknown"], "adoptions": copy.deepcopy(row["adoptions"]),
        "changed_files": len(body.get("changed_files", [])), "rule_digest": body.get("rule_contract_digest", ""),
        "findings": list(row["findings"]), "resolutions": list(row["resolutions"]),
        "external_chain": bool(body.get("external_chain_review")),
        "manual_cases": len(body.get("manual_cases") or []),
    }


def _obligations(prior, review):
    # Preserve rejected candidates as leads. They are never closure evidence.
    seen = {c["id"]: {"id": c["id"], "status": c["status"], "origin": "check"}
            for c in (prior or {}).get("checks", [])}
    for identity in review:
        seen[identity] = {"id": identity, "status": "needs_fix", "origin": "review"}
    return list(seen.values())


def _task_rows(task, history, runs):
    """Build decision inputs before accessing the current outcome.

    Only inputs fixed at dispatch or checkpoint start may cross this boundary.
    Current command observations and final status are available to scoring only.
    """
    execution = task.get("execution") or {}
    rejections = _rejections(execution)
    archive = _index(task["knowledgeUsage"]["runs"], "id")
    checkpoints = _index([*execution.get("runCheckpointHistory", []),
                          *execution.get("runCheckpoints", {}).values()], "runId")
    dispatches = {}
    for record in [*execution.get("blockerRecheckHistory", []), execution.get("blockerRecheck")]:
        if not record or not record.get("run"):
            continue
        identity = record["run"]["runId"]
        _require(identity not in dispatches, "duplicate dispatch")
        dispatches[identity] = record
    prior = prior_end = None
    review, previous, contract = [], {}, {}
    last_fingerprint = rule_digest = plan_text = ""
    for row in history:
        key, run_id = row["id"], row["run"]
        run = runs[key]
        start = datetime.fromisoformat(run["started"])
        _require(not prior_end or prior_end <= start, "overlapping task intervals")
        _require(row["task"] == task["id"] and not row["issues"] and row["decision"] != "unknown",
                 "incomplete frozen cohort")
        prompt = archive[run_id]["promptHash"]
        _require(re.fullmatch(r"[0-9a-f]{64}", prompt), "invalid prompt hash")
        cp = checkpoints.get(run_id)
        record = dispatches.get(run_id)
        basis, approved, request_digest, requested = _checkpoint(cp, start)
        current = _dispatch(record, cp, start, previous, last_fingerprint)
        gaps = []
        if row["stage"] == "blocker-recheck" and not record:
            gaps.append("dispatch_not_retained")
        if not cp:
            gaps.append("checkpoint_not_retained")
        if record and current["previous_request_fingerprint"] and not current["prior_linked"]:
            gaps.append("prior_dispatch_not_retained")
        if cp and rule_digest:
            _require(cp["basis"].get("rules") == rule_digest, "rule binding changed")
        before = {
            **current, "stage": row["stage"], "prompt_hash": prompt, "date": start.date().isoformat(),
            "checkpoint_basis": basis, "approved": approved, "request_digest": request_digest,
            "requested": requested, "rule_digest": rule_digest,
            "required": _requirements(contract, plan_text), "prior": copy.deepcopy(prior),
            "obligations": _obligations(prior, review), "gaps": gaps,
        }

        # From here on, all values are for scoring or *subsequent* calls.
        body = _load(Path(row["receipt"]), row["receipt_sha256"], cancelled=row["status"] == "cancelled")
        actual = _actual(row, run, body, cp, record)
        rejected_at, actual["rejection"] = rejections.get(run_id, (None, None))
        _require(row["rejected"] == bool(actual["rejection"]), "missing rejection diagnostics")
        if row["stage"] == "blocker-recheck":
            statuses = _index(actual["checks"], "id")
            previous = {}
            for issue in current["issues"]:
                result = statuses.get(issue["id"])
                previous[issue["id"]] = {
                    **{k: issue[k] for k in ("claim", "evidence", "basis_kind", "scope", "check_id", "records")},
                    "status": result["status"] if result else "", "rejected": row["rejected"],
                }
            last_fingerprint = current["request_fingerprint"]
        if row["status"] == "completed" and not row["rejected"]:
            if row["stage"] == "review":
                references = [finding_id(f) for f in body["findings"]]
                _require(all(references), "invalid review finding")
                review = [_digest(ref) for ref in references]
            if row["stage"].startswith("discussion") and body.get("ready_for_plan") is True:
                contract = body["rule_contract"]
                rule_digest = _content_digest(contract["rules"], contract["checks"])
                plan_text = ""
            if row["stage"] == "plan":
                _require(rule_digest and rule_digest == body["rule_contract_digest"], "unbound plan")
                plan_text = body["markdown"]
        prior = {k: copy.deepcopy(actual[k]) for k in (
            "decision", "reported_decision", "rejected", "rejection", "status", "receipt_sha256", "checks",
            "issues", "verification", "checkpoint", "checkpoint_count", "rule_digest",
            "failed", "unknown", "adoptions", "manual_cases")}
        prior.update(stage=row["stage"], checkpoint_basis=copy.deepcopy(basis),
                     date=start.date().isoformat(), recovery_reports=copy.deepcopy(actual["recovery_reports"]))
        prior_end = datetime.fromisoformat(run["ended"])
        if rejected_at:
            prior_end = max(prior_end, rejected_at)
        yield {"id": key, "task": key[0], "before": before, "actual": actual}


def load(root=ROOT) -> list[dict]:
    """Only use archived evidence. Never run a historical check or query a live project."""
    root = Path(root)
    study, tasks = root / "Diagnostics/WeeklyCallStudy-20261223", root / ".runtime/jambus/tasks"
    _load(study / "handoff-replay/protocol.json", _HANDOFF_SHA)
    runs = _index(_load(study / "runs.json", _RUNS_SHA), "id")
    history = load_history(study, tasks)
    _require(len(history) == len(runs) and {row["id"] for row in history} == runs.keys(),
             "inconsistent study size")
    groups = {}
    for row in history:
        groups.setdefault(row["task"], []).append(row)
    result = []
    for task_id, entries in groups.items():
        prefix = entries[0]["id"][0]
        _require(all(v["id"][0] == prefix for v in entries), "ambiguous task tag")
        task = _load(tasks / task_id / "task.json", _TASK_SHA[prefix])
        entries.sort(key=lambda r: runs[r["id"]]["started"])
        result.extend(_task_rows(task, entries, runs))
        del task
    return sorted(result, key=lambda r: runs[r["id"]]["started"])
