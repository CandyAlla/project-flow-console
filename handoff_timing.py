"""Controller observations of blocker handoffs. These records never decide a workflow gate."""
from __future__ import annotations

import uuid

import blocker_recovery
import recovery_issue_identity


def check_issues(checks):
    return [{"issueId": row.get("recovery_issue_id") or recovery_issue_identity.check_identity(
                row["check_id"], row.get("scope")), "check": row}
            for row in checks if row.get("check_id")]


def findings(report):
    return [{"issueId": item["id"]} for item in blocker_recovery.review_finding_issues(report or {})]


def correction_issue(request):
    # Running a failed check and correcting its approved scope are separate obligations.
    return {"issueId": "scope-correction:" + request["issue_id"], "check": request["previous"]}


def discovered_issues(blockers, rows):
    checks = {issue["issueId"]: issue for issue in check_issues(rows) if issue["check"].get("route") == "blocking"}
    for issue in blocker_recovery.normalize_blockers(blockers, check_rows=rows):
        checks.setdefault(issue["id"], {"issueId": issue["id"]})
    return list(checks.values())


def implementation_started(task, basis, attempt_id, at, review=None):
    resume(task, basis, "implementation", at)
    execution = task.get("execution") or {}
    issues = findings(review)
    if (execution.get("automaticRecovery") or {}).get("repairKind") == "checks":
        projection = execution.get("checkResults") or {}
        if _basis(projection.get("basis") or {}) == _basis(basis):
            issues.extend(check_issues([r for r in projection.get("items") or [] if r.get("route") == "blocking"]))
    dispatch(task, basis, issues, "implementation", attempt_id, at)


def needs_implementation_basis(task, review_repair):
    execution = task.get("execution") or {}
    return (review_repair or (execution.get("automaticRecovery") or {}).get("repairKind") == "checks"
            or any(row.get("evidenceReadyAt") and not row.get("resumedAt") for row in _rows(task)))


def bind_repair_candidate(task, attempt_id, report, basis):
    """A repair result identifies the candidate for independent re-review, even if only partly fixed."""
    if not basis or not basis.get("code_digest"):
        return
    ids = {issue["issueId"] for issue in findings(report)}
    for row in _rows(task):
        if (row["issueId"] in ids and not row["evidenceReadyAt"] and row["attempts"]
                and row["attempts"][-1]["id"] == attempt_id):
            row.update(repairedCandidate=list(_basis(basis)), repairAttemptId=attempt_id)


def register_finding_resolutions(task, basis, report, at):
    """Call after the candidate and the formal independent Review have passed the controller's binding."""
    execution = task["execution"]
    audit = execution.get("reviewObligations") or {}
    run = audit.get("run") or {}
    if (not run.get("runId") or run != execution.get("lastCodexRun") or audit.get("errors")
            or audit.get("raw") != report):
        return
    resolved = {entry["finding_id"] for entry in report.get("finding_resolutions") or []
                if entry.get("status") == "resolved" and entry.get("evidence_refs")}
    for row in _rows(task):
        if (row["issueId"] in resolved and row.get("repairedCandidate") == list(_basis(basis))
                and not row["evidenceReadyAt"] and row["attempts"]
                and row["attempts"][-1]["id"] == row.get("repairAttemptId")):
            row.update(evidenceReadyAt=at, evidenceDispatchId=row["repairAttemptId"], evidenceRunId=run["runId"],
                       evidenceProducer="independent_reviewer", resumeBasis=row["repairedCandidate"])


def implementation_registered(task, projection, attempt_id, at):
    """Only a current, adopted verification by this implementation run can register the check."""
    execution = task["execution"]
    run_id = (execution.get("lastCodexRun") or {}).get("runId")
    if not attempt_id or not run_id:
        return
    confirmed = {(r.get("check_id"), r.get("scope")) for r in (execution.get("result") or {}).get("verification") or []
                 if isinstance(r, dict) and r.get("status") in {"failed", "passed"}
                 and (r.get("verification_context") or {}).get("run_id") == run_id}
    observed = [r for r in projection.get("items") or [] if (r.get("check_id"), r.get("scope")) in confirmed
                and (r.get("freshness") or {}).get("status") == "current"]
    ready(task, attempt_id, check_issues(observed), at, resume_basis=projection.get("basis"))


def _rows(task):
    return (task.get("execution") or {}).get("blockerHandoffs") or []


def _key(issue):
    check = issue.get("check") or {}
    return issue.get("canonicalIssueId") or issue.get("issueId"), check.get("check_id") or "", check.get("scope") or ""


def _basis(basis):
    return (basis.get("head") or "", basis.get("code_digest") or "", basis.get("plan_digest") or "")


def _episode(task, basis, issue):
    version = _basis(basis)
    issue_id, check_id, scope = _key(issue)
    if not (task.get("id") and version[0] and version[1] and issue_id):
        return None
    number = 1
    for row in reversed(_rows(task)):
        if ((row["taskId"], row["head"], row["codeDigest"], row["planDigest"], row["issueId"],
             row["checkId"], row["scope"]) != (task["id"], *version, issue_id, check_id, scope)):
            continue
        if not row["resumedAt"]:
            return row
        number = row["round"] + 1
        break
    row = {"id": str(uuid.uuid4()), "taskId": task["id"], "head": version[0], "codeDigest": version[1],
           "planDigest": version[2], "checkId": check_id, "scope": scope, "issueId": issue_id, "round": number,
           "detectedAt": None, "dispatchedAt": None, "evidenceReadyAt": None, "resumedAt": None,
           "producer": "", "dispatchId": "", "resumePhase": "", "attempts": []}
    task.setdefault("execution", {}).setdefault("blockerHandoffs", []).append(row)
    return row


def detect(task, basis, issues, at):
    for issue in issues:
        row = _episode(task, basis, issue)
        if row is not None and not row["detectedAt"] and not row["dispatchedAt"]:
            row["detectedAt"] = at


def dispatch(task, basis, issues, producer, dispatch_id, at):
    if not dispatch_id:
        return
    for issue in issues:
        key = _key(issue)
        if any((r["issueId"], r["checkId"], r["scope"]) == key and
               any(a["id"] == dispatch_id for a in r["attempts"]) for r in _rows(task)):
            continue
        row = _episode(task, basis, issue)
        if row is None or row["evidenceReadyAt"]:
            continue
        row["attempts"].append({"id": dispatch_id, "producer": producer, "at": at})
        if not row["dispatchId"]:
            row.update(dispatchedAt=at, dispatchId=dispatch_id, producer=producer)


def ready(task, dispatch_id, issues, at, *, resume_basis=None, basis=None):
    """Only the current producer's accepted, per-issue observations qualify."""
    if not dispatch_id:
        return False
    keys = {_key(issue) for issue in issues}
    registered = False
    for row in _rows(task):
        if (row["taskId"] == task["id"] and not row["evidenceReadyAt"]
                and (basis is None or (row["head"], row["codeDigest"], row["planDigest"]) == _basis(basis))
                and (row["issueId"], row["checkId"], row["scope"]) in keys
                and row["attempts"] and row["attempts"][-1]["id"] == dispatch_id):
            row.update(evidenceReadyAt=at, evidenceDispatchId=dispatch_id)
            if resume_basis:
                row["resumeBasis"] = list(_basis(resume_basis))
            registered = True
    return registered


def resume(task, basis, phase, at, *, issue_ids=None):
    """Record actual continuation on this candidate, including partial evidence followed by another check."""
    version = _basis(basis)
    for row in _rows(task):
        expected = row.get("resumeBasis") or (row["head"], row["codeDigest"], row["planDigest"])
        if (row["taskId"] == task["id"] and row["evidenceReadyAt"] and not row["resumedAt"]
                and (issue_ids is not None or not row["issueId"].startswith(("clarification:", "question:")))
                and tuple(expected) == version and (issue_ids is None or row["issueId"] in issue_ids)):
            row.update(resumedAt=at, resumePhase=phase)
