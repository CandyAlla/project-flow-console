"""Read model for controller-observed blocker handoffs."""
from __future__ import annotations

import re
from itertools import chain

import handoff_power_history
import knowledge_usage
import recovery_issue_identity


_POINTS = ("detectedAt", "dispatchedAt", "evidenceReadyAt", "resumedAt")
_BINDING = ("head", "codeDigest", "planDigest", "checkId", "scope", "dispatchId")
_DISPATCH = "候选改动已稳定，已将缺少的证据派给独立审查："


def refresh_power_history(runtime_root):
    handoff_power_history.history(runtime_root, refresh=True)


def _basis(context):
    context = context if isinstance(context, dict) else {}
    return tuple(context.get(k) for k in ("head", "code_digest", "plan_digest"))


def _objects(items):
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _dict(value):
    return value if isinstance(value, dict) else {}


def _events(task):
    return [event for event in _objects(task.get("events")) if knowledge_usage._parse_time(event.get("time"))
            and isinstance(event.get("message"), str)]


def _rechecks(execution):
    rows = _objects(execution.get("blockerRecheckHistory"))
    current = execution.get("blockerRecheck")
    if isinstance(current, dict):
        rows.append(current)
    return rows


def _review_gap_at(task, candidate, check, at):
    """An old issue marked resolved may still have skipped evidence on the repaired candidate."""
    binding = _dict(candidate.get("evidence_context"))
    version = (binding.get("source_revision"), binding.get("plan_revision"))
    if not all(version):
        return False
    result = _dict(_dict(task.get("execution")).get("result"))
    ledger = chain((_dict(entry.get("item")) for entry in _objects(result.get("verification_history"))),
                   _objects(result.get("verification")))
    statuses = []
    for entry in ledger:
        evidence = _dict(entry.get("verification_context"))
        when = knowledge_usage._parse_time(evidence.get("recorded_at"))
        if (when and when <= at and (entry.get("check_id"), entry.get("scope")) == check
                and (evidence.get("source_revision"), evidence.get("plan_revision")) == version):
            statuses.append((when, entry.get("status")))
    if not statuses:
        return False
    latest = max(when for when, _ in statuses)
    return all(status in ("skipped", "failed") for when, status in statuses if when == latest)


def _legacy_reviews(task):
    """Join legacy receipts to controller events only within the same candidate and attempt."""
    execution = _dict(task.get("execution"))
    events = _events(task)
    issues = _objects(execution.get("recoveryIssueHistory"))
    rechecks = _rechecks(execution)
    previous = {}
    for run in _objects(execution.get("evidenceReviewRuns")):
        if run.get("taskId") != task.get("id") or not isinstance(run.get("id"), str) or not run["id"]:
            continue
        candidate = run.get("candidate")
        basis = _basis(candidate.get("context") if isinstance(candidate, dict) else None)
        start = knowledge_usage._parse_time(run.get("startedAt"))
        checks = _objects(run.get("checks"))
        if (not start or not all(isinstance(x, str) and x for x in basis) or not checks or any(
                not all(isinstance(c.get(k), str) and c[k] for k in ("check_id", "scope")) for c in checks)):
            continue
        dispatch_message = _DISPATCH + "、".join(c["check_id"] for c in checks)
        positions = [i for i, event in enumerate(events)
                     if event["time"] == run["startedAt"] and event["message"] == dispatch_message]
        after = events[positions[0] + 1:] if len(positions) == 1 else []
        # A different dispatch cannot supply registration or resumption for this one.
        after = after[:next((i for i, event in enumerate(after) if event["message"].startswith(_DISPATCH)), len(after))]
        observed = _objects(run.get("observed"))
        message = f"独立审查已登记 {len(observed)} 项证据，继续核实其余检查。"
        finish = knowledge_usage._parse_time(run.get("finishedAt"))
        registrations = [i for i, event in enumerate(after)
                         if event["message"] == message and finish and knowledge_usage._parse_time(event["time"]) >= finish]
        registered = resumed = None
        if run.get("status") == "complete" and observed and len(registrations) == 1:
            index = registrations[0]
            registered = after[index]["time"]
            following = after[index + 1:index + 2]
            if following and re.match(r"只读复核 \d+ 项阻塞", following[0]["message"]):
                at = following[0]["time"]
                if any(row.get("startedAt") == at and _basis(row.get("baseline") or {}) == basis for row in rechecks):
                    resumed = at
        # These legacy issue snapshots contain the actual head/code/plan at
        # detection. A check ID can survive a repair and is insufficient alone.
        for check in checks:
            cid, scope = check["check_id"], check["scope"]
            issue_id = recovery_issue_identity.check_identity(cid, scope)
            evidence_times = set()
            for snapshot in issues:
                at = knowledge_usage._parse_time(snapshot.get("time"))
                if not at or _basis(snapshot.get("basis")) != basis:
                    continue
                matching = [issue for issue in _objects(_dict(snapshot.get("original")).get("issues"))
                            if issue.get("id") == issue_id]
                if (any(issue.get("status") in ("open", "actionable") for issue in matching)
                        or matching and _review_gap_at(task, candidate, (cid, scope), at)):
                    evidence_times.add(snapshot["time"])
            named_scope = re.compile(r"(?<![\w-])" + re.escape(cid) + r"；(?:范围|完整scope)：" + re.escape(scope))
            key = (*basis, cid, scope)
            earlier = previous.get(key)
            detected = next((event["time"] for event in events if event["time"] in evidence_times
                             and event.get("kind") == "warning" and event["message"].startswith(("执行尚未完成：", "重新核实后仍需处理："))
                             and (issue_id + ":" in event["message"] or named_scope.search(event["message"]))
                             and (not earlier or earlier < knowledge_usage._parse_time(event["time"]))
                             and knowledge_usage._parse_time(event["time"]) <= start), None)
            previous[key] = start
            has_evidence = any((entry.get("check_id"), entry.get("scope")) == (cid, scope) for entry in observed)
            yield {"taskId": task["id"], "head": basis[0], "codeDigest": basis[1], "planDigest": basis[2],
                   "checkId": cid, "scope": scope, "issueId": issue_id, "dispatchId": run["id"],
                   "id": run["id"] + "/" + issue_id, "source": "historical", "producer": "independent_review",
                   "detectedAt": detected, "dispatchedAt": run["startedAt"],
                   "evidenceReadyAt": registered if has_evidence else None, "resumedAt": resumed if has_evidence else None}


def _legacy_corrections(task):
    """A correction audit proves registration. Dispatch requires its own observed assignment."""
    events = _events(task)
    rechecks = _rechecks(_dict(task.get("execution")))
    for audit in _objects(task.get("checkScopeCorrections")):
        request = _dict(audit.get("request"))
        check = _dict(request.get("previous"))
        cid, scope, issue = check.get("check_id"), check.get("scope"), request.get("issue_id")
        failure = _dict(audit.get("original_failure"))
        receipt = _dict(failure.get("verification_context"))
        registered = knowledge_usage._parse_time(audit.get("time"))
        if (not all(isinstance(x, str) and x for x in (cid, scope, issue, audit.get("request_digest"),
                                                        request.get("recheck_run_id"), audit.get("current_digest")))
                or request.get("task_id") != task.get("id") or not registered
                or (failure.get("check_id"), failure.get("scope")) != (cid, scope)
                or failure.get("status") != "failed" or receipt.get("run_id") != request["recheck_run_id"]):
            continue
        bound = [row for row in rechecks if _dict(row.get("run")).get("runId") == receipt["run_id"]
                 and _dict(audit.get("open_finding")).get("id") == issue
                 and audit.get("open_finding") in _objects(_dict(row.get("result")).get("checks"))]
        if len(bound) != 1:
            continue
        before = bound[0]
        version = _basis(before.get("baseline"))
        if not all(isinstance(x, str) and x for x in version) or version[2] != receipt.get("plan_revision"):
            continue
        detected = resumed = None
        for prior, event in zip(events, events[1:]):
            if (event["time"] == before.get("startedAt") and prior["message"].startswith("执行尚未完成：")
                    and issue + ":" in prior["message"]):
                detected = prior["time"]
                break
        # Applying a correction deliberately changes the approved plan. The new
        # rule digest and the original candidate identify the consuming recheck.
        next_checks = [row for row in rechecks if _basis(row.get("baseline"))[:2] == version[:2]
                       and _dict(row.get("result")).get("rule_contract_digest") == audit["current_digest"]
                       and knowledge_usage._parse_time(row.get("startedAt"))
                       and knowledge_usage._parse_time(row["startedAt"]) >= registered]
        if next_checks:
            next_start = min((row["startedAt"] for row in next_checks), key=knowledge_usage._parse_time)
            for index, event in enumerate(events):
                if event["time"] != next_start or not event["message"].startswith(("先只读核实", "只读复核 ")):
                    continue
                resumed = event["time"]
                # The pre-recheck execution job also records its actual start.
                if (index >= 3 and events[index-3]["message"] == "检测到稳定的新证据，自动核实并续接原任务。"
                        and events[index-2]["message"] == "已加入执行队列：execution"
                        and events[index-1]["message"] == "开始执行：execution"
                        and knowledge_usage._parse_time(events[index-3]["time"]) >= registered):
                    resumed = events[index-1]["time"]
                break
        yield {"taskId": task["id"], "head": version[0], "codeDigest": version[1], "planDigest": version[2],
               "checkId": cid, "scope": scope, "issueId": issue, "dispatchId": audit.get("handoffId"),
               "id": audit["request_digest"], "source": "historical", "producer": "scope_correction",
               "detectedAt": detected, "dispatchedAt": None, "evidenceReadyAt": audit["time"], "resumedAt": resumed}


def _segment(start, end, coverage, sleeps):
    result = {"wallMs": None, "sleepMs": None, "awakeMs": None}
    if start is None or end is None or end < start:
        return result
    wall = round((end - start).total_seconds() * 1000)
    result["wallMs"] = wall
    if wall == 0 or any(left <= start and end <= right for left, right in coverage):
        overlap = sum(max(0, (min(end, right) - max(start, left)).total_seconds())
                      for left, right in sleeps)
        result["sleepMs"] = min(wall, round(1000 * overlap))
        result["awakeMs"] = wall - result["sleepMs"]
    return result


def project(task, *, runtime_root=None):
    """Return compact task-local rows. Missing endpoints and power coverage remain explicit."""
    native = [dict(row, source="recorded") for row in _objects(_dict(task.get("execution")).get("blockerHandoffs"))
              if row.get("taskId") == task.get("id")]
    by_dispatch = {}
    for row in native:
        for attempt in [row.get("dispatchId"), *(a.get("id") for a in _objects(row.get("attempts")))]:
            binding = tuple(row.get(k) for k in _BINDING[:-1]) + (attempt,)
            if all(isinstance(part, str) for part in binding) and attempt:
                by_dispatch[binding] = row
    rows = native[:]
    for old in chain(_legacy_reviews(task), _legacy_corrections(task)):
        binding = tuple(old.get(k) for k in _BINDING)
        new = by_dispatch.get(binding) if all(isinstance(part, str) for part in binding) else None
        if new is None:
            rows.append(old)
            continue
        if new.get("dispatchId") == old["dispatchId"] and not new.get("detectedAt"):
            new["detectedAt"] = old.get("detectedAt")
        attempts = _objects(new.get("attempts"))
        latest = attempts[-1].get("id") if attempts else new.get("dispatchId")
        if latest == old["dispatchId"]:
            for key in ("evidenceReadyAt", "resumedAt"):
                if not new.get(key) and old.get(key):
                    new[key] = old[key]
    parsed = [tuple(knowledge_usage._parse_time(row.get(k)) for k in _POINTS) for row in rows]
    ends = [end for points in parsed for start, end in zip(points, points[1:]) if start and end and start < end]
    history = handoff_power_history.history(runtime_root, until=max(ends)) if ends else {}
    coverage, sleeps = (knowledge_usage._intervals(history.get(key, [])) for key in ("coverage", "sleep"))
    for row, points in zip(rows, parsed):
        row["codeVersion"] = row.get("codeDigest") or row.get("head") or None
        row["attemptId"] = row.get("id")
        for key in _POINTS:
            row.setdefault(key, None)
        row["segments"] = {key: _segment(first, last, coverage, sleeps)
                           for key, first, last in zip(("dispatch", "collection", "resume"), points, points[1:])}
    rows.sort(key=lambda row: max((knowledge_usage._parse_time(row.get(k)).timestamp() for k in _POINTS
                                  if knowledge_usage._parse_time(row.get(k))), default=0), reverse=True)
    return {"items": rows}
