"""Read local delivery coverage and journal human decisions in the opt-in manager.

A relation never edits the source task, a direct binding, or an approval. The
scheduler and the board replay the same checks against the latest local evidence.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from functools import lru_cache
from pathlib import Path

import device_case_platforms
import task_rules
import verification_results
from task_manager import Manager, ManagerError, _json, _now, _project, _text, bound_task_versions, enabled, manager_root

_TASK = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


@lru_cache(maxsize=2048)
def _task_state(path, stamp):
    """Only cache the small persisted inputs. Worktree tips can change independently."""
    from delivery_console import activity_summary, read_task
    from delivery_status import snapshot
    task = read_task(path)
    plan = task.get("plan") or {}
    execution = task.get("execution") or {}
    discussion = (task.get("discussion") or {}).get("result") or {}

    def first(items):
        return [str(items[0])[:500]] if isinstance(items, list) and items else []

    facts = snapshot(task)
    return facts, {
        **{key: task.get(key) for key in ("id", "stage", "title", "archivedAt", "updatedAt", "activeJob", "jobState",
                                         "acceptanceMode", "acceptancePlatforms")},
        **activity_summary(task, facts["queue"]),
        "queueState": facts["queue"],
        "execution": {"status": execution.get("status"), "phase": execution.get("phase"),
                      "error": str(execution.get("error") or "")[:500],
                      "result": {"summary": str((execution.get("result") or {}).get("summary") or "")[:500]}},
        "plan": {"approved": plan.get("approved"), "blockingIssues": first(plan.get("blockingIssues"))},
        "discussion": {"result": {"blocking_issues": first(discussion.get("blocking_issues"))}},
        "bugfix": {"status": (task.get("bugfix") or {}).get("status")},
        "git": {"committed": (task.get("git") or {}).get("committed")},
        "verification": {"approved": (task.get("verification") or {}).get("approved")},
    }


def upstream(runtime_base, project, task_id, version="", *, repo_root=None):
    """Supply reviewed predecessor heads as display hints. Admission rechecks the full gate."""
    from delivery_console import read_task, task_path
    from delivery_status import for_task
    from director_execution import overlap_commit
    from director_store import bound_predecessors
    matches = []
    for key, original in bound_predecessors(manager_root(runtime_base), project, task_id, version):
        try:
            previous = read_task(task_path(runtime_base, project, key))
            current = overlap_commit(previous)
            if current and not for_task(previous, repo_root, version)["hold"]:
                matches.append((original, current))
        except (OSError, ValueError, AttributeError, IndexError, KeyError, TypeError):
            continue
    return matches


def _observe(runtime, project, key, repo_root, version):
    from delivery_console import task_path
    from delivery_status import present
    path = task_path(runtime, project, key)
    stat = path.stat()
    facts, row = _task_state(path, (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
    return {**row, "deliveryStatus": present(facts, repo_root, version, context=(runtime, project))}


def task_states(runtime, project, repo_root=""):
    """The manager is an observer. No project worker or follow-up job is started."""
    from delivery_console import project_dir
    versions = bound_task_versions(runtime, project)
    rows, errors = [], []
    for path in sorted((project_dir(runtime, project) / "tasks").glob("*/task.json")):
        key = path.parent.name
        try:
            rows.append(_observe(runtime, project, key, repo_root, versions.get(key, "")))
        except (OSError, ValueError, AttributeError, IndexError, KeyError, TypeError):
            errors.append(key)
    return {"ok": True, "projectId": project, "tasks": rows, "unreadable": errors}


def attach_director_delivery(runtime, state, repo_root):
    """Overlay current evidence on a queue snapshot. Never write it back or acquire a lease."""
    for item in state["items"]:
        if not item.get("selected") or not item.get("taskId"):
            continue
        try:
            task = _observe(runtime, state["projectId"], item["taskId"], repo_root, state["version"])
        except (OSError, ValueError, AttributeError, IndexError, KeyError, TypeError):
            item["deliveryError"] = "执行任务暂不可读，请核对关联及任务记录。"
            continue
        item["deliveryStatus"] = task["deliveryStatus"]
        if item["deliveryStatus"]["hold"] and item["status"] in {"waiting", "queued"}:
            # Keep the original dependency visible as a scheduling condition.
            item["queueReason"] = item["reason"]
            item["reason"] = item["deliveryStatus"]["next"]
            item["analysisRunId"] = ""


def _task(base, project, key):
    if not isinstance(key, str) or not _TASK.fullmatch(key):
        return {}
    path = Path(base) / project / "tasks" / key / "task.json"
    try:
        if path.resolve() != path.absolute():
            return {}
        task = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(task, dict) and task.get("id") == key and task.get("projectId", project) == project:
            return task
    except (OSError, ValueError, RuntimeError):
        pass
    return {}


def _analysis(root, project, version):
    """Only local completed materials. Never start a reader, model, or worker."""
    latest = {}
    for path in (root / "analysis").glob("*.json"):
        if path.is_symlink():
            continue
        try:
            run = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (isinstance(run, dict) and run.get("projectId") == project and run.get("version") == version
                and run.get("status") in {"completed", "partial"}
                and run.get("createdAt", "") > latest.get("createdAt", "")):
            latest = run
    return latest


def _decisions(manager, project, version):
    with manager._connection() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='director_decision_publications'").fetchone():
            return []
        row = db.execute("SELECT answers FROM director_decision_publications WHERE project_id=? AND version=?",
                         (project, version)).fetchone()
        return list(json.loads(row["answers"]).values()) if row else []


def _evidence(manager, project, version):
    return _analysis(manager.root, project, version), _decisions(manager, project, version)


def _material(row, evidence):
    run, answers = evidence
    data = {k: row.get(k) for k in ("id", "sourceId", "sourceState", "title", "version", "description", "prdUrl")}
    docs = [{k: d.get(k) for k in ("body", "digest", "coverage", "missingSections", "missingAttachments", "error")}
            for d in run.get("documents", []) if d.get("url") == row.get("prdUrl") and row["id"] in d.get("requirementIds", [])]
    from director_decision_revision import meaning
    relevant = [d for d in answers if row["id"] in d.get("requirementIds", [])]
    return _digest([data, docs, meaning(relevant)])


def _pair(rows, key, task_id):
    row = rows.get(key)
    source = next((r for r in rows.values() if (r.get("binding") or {}).get("taskId") == task_id), None)
    if not task_id or not row or not source or row is source or not row.get("version") or row["version"] != source.get("version"):
        raise ManagerError("请选择同项目、同版本中由另一条需求直接关联的任务。", 409)
    if any(r.get("sourceState") != "current" for r in (row, source)):
        raise ManagerError("需求来源有变化，请核对材料后重新确认。", 409)
    return row, source


def _preview(rows, key, task, evidence, repo_root):
    row, source = _pair(rows, key, task.get("id"))
    execution = task.get("execution") or {}
    contract = task.get("ruleContract") or {}
    cases = (execution.get("result") or {}).get("manual_cases") or []
    platforms = task.get("acceptancePlatforms") or (["android", "ios"]
                if task.get("acceptanceMode") == "device_after_commit" else ["manual"])
    from delivery_console import candidate
    revision = candidate(repo_root, task, version=row["version"]) if repo_root else {}
    code = {k: revision.get(k) for k in ("branch", "head", "commit", "registered", "included", "issues", "ruleDigest")}
    material = [_material(r, evidence) for r in (row, source)]
    facts = {"sourceRequirementId": source["id"], "requirementId": key, "taskId": task["id"],
             "version": row["version"], "materialVersions": material, "candidate": code,
             "ruleDigest": contract.get("digest", ""), "caseDigest": _digest(cases)}
    # Dynamic execution counters and polling timestamps are not coverage evidence.
    basis = _digest([facts, contract.get("rules"), task.get("acceptanceMode"), platforms,
                     (task.get("plan") or {}).get("ruleContractDigest"), task.get("sourceText"),
                     task.get("sourceUrl"), (task.get("git") or {}).get("commitId"), execution.get("review")])
    suggestions = [f.get("title", "") for f in ((evidence[0].get("report") or {}).get("findings") or [])
                   if f.get("kind") == "code_overlap" and {key, source["id"]} <= set(f.get("requirementIds", []))]
    if row.get("prdUrl") and row.get("prdUrl") == source.get("prdUrl"):
        suggestions.append("两条需求使用同一份 PRD。")
    return {**facts, "overlapHints": suggestions, "basis": basis, "platforms": platforms, "rules": [
                {"id": r["id"], "statement": r.get("statement", "")} for r in contract.get("rules", [])],
            "cases": [{"index": i, "id": c.get("case_id") or c.get("id") or "", "title": c.get("title", ""),
                       "ruleIds": c.get("rule_ids") or [], "platforms": list(scope)}
                      for i, (c, scope) in enumerate(zip(cases, device_case_platforms.matrix(task)))]}


def _select(values, allowed, label, kind=str):
    if (not isinstance(values, list) or not values or any(type(v) is not kind or v not in allowed for v in values)
            or len(values) != len(set(values))):
        raise ManagerError("请核对" + label + "，至少选择一项有效且不重复的内容。")
    return values


def _ready(task, view):
    execution = task.get("execution") or {}
    result = execution.get("result") or {}
    code = view["candidate"]
    return (code["registered"] is True and code["included"] is True and code["branch"] and code["head"]
            and not code["issues"]
            and code["commit"] and code["commit"] == (task.get("git") or {}).get("commitId")
            and task.get("git", {}).get("committed") is True and not task.get("activeJob")
            and execution.get("status") == "complete" and (execution.get("review") or {}).get("verdict") == "pass"
            and not any(row.get("route") == "blocking" for row in (execution.get("checkResults") or {}).get("items") or [])
            and not execution.get("reviewBindingErrors") and not execution.get("pendingReviewChecks")
            and not execution.get("completionBlockers") and not result.get("blockers")
            and not any(i.get("status") in {"open", "actionable"} for i in result.get("issues") or [])
            and not task.get("manualCompletion") and "directorDecisionPending" not in task
            and (task.get("ruleContract") or {}).get("status") == "confirmed"
            and view["ruleDigest"] and view["ruleDigest"] == task_rules.current_digest(task)
            and not task_rules.review_binding(task))


def _receipt(runtime_base, project, repo_root, task, record):
    """A separate confirmation can reuse only the selected, currently approved evidence."""
    verification = task.get("verification") or {}
    if verification.get("approved") is not True or not verification.get("approvedAt"):
        return ""
    cases = task["execution"]["result"]["manual_cases"]
    if task.get("acceptanceMode") != "device_after_commit":
        if (verification.get("case_digest") != verification_results.manual_cases_digest(cases, record["ruleDigest"])
                or verification.get("ruleContractDigest") != record["ruleDigest"]):
            return ""
        checks = verification.get("checks") or []
        if any(i >= len(checks) or checks[i] is not True for i in record["cases"]):
            return ""
        return _digest([record["basis"], verification])
    if verification.get("source") != "device_acceptance" or not isinstance(verification.get("runIds"), list):
        return ""
    from delivery_console import task_projection
    projected = task_projection(runtime_base, project, repo_root, task, version=record["version"],
                                requirement_id=record["sourceRequirementId"], branch=record["candidate"]["branch"])
    projection = projected.get("release") or {}
    selected = set(record["cases"])
    covered = set()
    runs = []
    for platform in record["platforms"]:
        row = next((r for r in projection.get("platforms", []) if r.get("platform") == platform), {})
        device = row.get("device") or {}
        if (row.get("packageTested") is not True or row.get("scenarioPending")
                or device.get("failures") or not device.get("runId")
                or device["runId"] not in verification["runIds"] or device.get("subset")
                or any(e.get("kind") in {"upgrade", "regression"} and e.get("data", {}).get("result") == "failed"
                       for e in row.get("active", []))
                or projected.get("candidate", {}).get("head") != record["candidate"]["head"]):
            return ""
        applicable = selected.intersection(device_case_platforms.indexes(device_case_platforms.matrix(task), platform))
        passed = {c.get("index") for c in device.get("cases", []) if c.get("status") == "passed"
                  and c.get("evidence") is True}
        if not applicable or not applicable <= passed:
            return ""
        # A newer test (including a later revocation) requires explicit reuse
        # of its new evidence, even if the build still has the same identity.
        revisions = [[event["id"], event.get("state")] for event in projection.get("history", [])
                     if event["platform"] == platform and event["kind"] in {"regression", "upgrade"}]
        runs.append([platform, device["runId"], device.get("caseDigest"), row.get("build"), row.get("install"),
                     revisions])
        covered.update(applicable)
    return _digest([record["basis"], verification, runs]) if covered == selected else ""


def _record(payload, task, view):
    action = payload["action"]
    if payload.get("basis") != view["basis"]:
        raise ManagerError("需求材料、规则、平台、用例或代码有变化，请重新打开核对。", 409)
    record = {k: view[k] for k in ("basis", "taskId", "version", "sourceRequirementId", "requirementId",
                                   "materialVersions", "ruleDigest", "caseDigest", "candidate")}
    record.update(status=action, scope=_text(payload.get("scope", ""), "覆盖范围"), platforms=[], cases=[],
                  ruleIds=[], gaps="", dispatchGaps=False)
    if action == "proposed":
        return record
    if not _ready(task, view):
        raise ManagerError("共同实现需要可核对的规则、独立审查、已登记提交和版本代码。可先记录待核对关系。", 409)
    record["ruleIds"] = _select(payload.get("ruleIds"), {r["id"] for r in view["rules"]}, "规则")
    record["platforms"] = _select(payload.get("platforms"), view["platforms"], "平台")
    record["cases"] = _select(payload.get("cases"), {c["index"] for c in view["cases"]}, "用例", int)
    if not record["scope"]:
        raise ManagerError("请写明适用人群、触发条件、预期和排除范围。")
    chosen = [view["cases"][i] for i in record["cases"]]
    if not set(record["ruleIds"]) <= {rule for c in chosen for rule in c["ruleIds"]}:
        raise ManagerError("已选规则缺少对应的必测用例。")
    if task.get("acceptanceMode") == "device_after_commit":
        for platform in record["platforms"]:
            if not set(record["ruleIds"]) <= {r for c in chosen if platform in c["platforms"] for r in c["ruleIds"]}:
                raise ManagerError("所选平台未覆盖全部规则，请补齐用例或分开确认。")
    if action == "partial":
        record["gaps"] = _text(payload.get("gaps", ""), "剩余工作")
        if not record["gaps"]:
            raise ManagerError("部分覆盖时，请明确填写仍要完成的规则和工作。")
        record["dispatchGaps"] = payload.get("dispatchGaps") is True
    return record


def preview(manager, project, key, task_id, repo_root):
    state = manager.state(project)
    rows = {r["id"]: r for r in state["requirements"]}
    target, _ = _pair(rows, key, task_id)
    task = _task(manager.root.parent.parent, project, task_id)
    if not task:
        raise ManagerError("没有读到该项目的本地任务记录。", 409)
    view = _preview(rows, key, task, _evidence(manager, project, target["version"]), repo_root)
    with manager._connection() as db:
        history = [dict(revision=r["revision"], **json.loads(r["record"])) for r in db.execute(
            "SELECT revision,record FROM shared_deliveries WHERE requirement_id=? AND project_id=? ORDER BY revision DESC",
            (key, project))]
    return {"ok": True, **view, "ready": bool(_ready(task, view)), "history": history, "revision": state["revision"]}


def save(manager, project, payload, repo_root):
    action = payload.get("action")
    if action not in ("proposed", "confirmed", "partial", "revoked", "accept"):
        raise ManagerError("请选择共同交付的操作。")
    key = _text(payload.get("requirementId"), "需求")
    actor = _text(payload.get("actor"), "确认人", 120)
    note = _text(payload.get("evidence"), "核对依据", 2000)
    if not actor or not note or type(payload.get("revision")) is not int:
        raise ManagerError("请填写确认人和核对依据，并核对清单版本。")
    state = manager.state(project)
    rows = {r["id"]: r for r in state["requirements"]}
    target = rows.get(key)
    if not target or state["revision"] != payload["revision"]:
        raise ManagerError("清单已变化，请刷新后再操作。", 409)
    prior = target.get("sharedDelivery") or {}
    if action == "revoked":
        if not prior or prior["status"] == "revoked":
            raise ManagerError("当前没有可撤销的共同交付关系。", 409)
        record = {**prior, "status": "revoked"}
        record.pop("revision", None)
        record.pop("receipt", None)
    else:
        if target.get("binding"):
            raise ManagerError("已有直接关联的需求应在原任务处理，不能覆盖关联。", 409)
        task_id = _text(payload.get("taskId"), "任务")
        _pair(rows, key, task_id)
        task = _task(manager.root.parent.parent, project, task_id)
        if not task:
            raise ManagerError("任务不可用，不能确认共同交付。", 409)
        view = _preview(rows, key, task, _evidence(manager, project, target["version"]), repo_root)
        if action == "accept":
            if (prior.get("status") != "confirmed" or prior.get("basis") != view["basis"]
                    or payload.get("basis") != view["basis"] or not _ready(task, view)):
                raise ManagerError("须先确认当前版本的完整覆盖范围。", 409)
            receipt = _receipt(manager.root.parent.parent, project, repo_root, task, prior)
            if not receipt:
                raise ManagerError("尚无匹配范围、平台、用例、候选及审批的有效验收记录。", 409)
            record = {**prior, "receipt": receipt}
            record.pop("revision", None)
        else:
            if not target.get("description") and not target.get("prdUrl"):
                raise ManagerError("只有标题无法确认业务范围，请先补齐需求材料。")
            record = _record(payload, task, view)
    record.update(actor=actor, evidence=note, at=_now(), action=action)
    with manager._write(project, payload["revision"]) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='director_entries'").fetchone():
            lease = db.execute("SELECT lease,lease_until FROM director_entries WHERE requirement_id=? AND version=?",
                               (key, target.get("version", ""))).fetchone()
            if lease and lease["lease"] and lease["lease_until"] > time.time():
                raise ManagerError("总监正在处理该需求，请待本轮完成后核对。", 409)
        db.execute("INSERT INTO shared_deliveries(requirement_id,project_id,task_id,record) VALUES(?,?,?,?)",
                   (key, project, record["taskId"], _json(record)))
    return manager.state(project)


def resolve(manager, project, rows, *, repo_root="", tasks=None):
    """Update a private state copy. Preserve historical confirmation and its receipt."""
    observations = {}
    for key, row in rows.items():
        prior = row.get("sharedDelivery")
        if not prior:
            continue
        record = row["sharedDelivery"] = {**prior, "accepted": False}
        if prior["status"] == "revoked":
            continue
        try:
            task = (tasks.get(record["taskId"]) if tasks is not None else
                    _task(manager.root.parent.parent, project, record["taskId"]))
            if (not task or not repo_root or task.get("id") != record["taskId"]
                    or task.get("projectId", project) != project):
                raise ManagerError("无法核对当前任务或代码。")
            version = row["version"]
            if version not in observations:
                observations[version] = _evidence(manager, project, version)
            view = _preview(rows, key, task, observations[version], repo_root)
            if record["basis"] != view["basis"] or (record["status"] != "proposed" and not _ready(task, view)):
                raise ManagerError("共同交付的材料、决定、规则、审查、用例或代码已有变化。")
            if record.get("receipt"):
                record["accepted"] = record["receipt"] == _receipt(
                    manager.root.parent.parent, project, repo_root, task, record)
                if not record["accepted"]:
                    record["reason"] = "原验收证据已变化，请重新核对。"
        except (ValueError, OSError, KeyError, TypeError, RuntimeError, AttributeError):
            record.update(status="stale", reason="共同交付证据已变化或不可用，请重新确认。")


def catalog(runtime_base, project_id, version="", repo_root=""):
    root = manager_root(runtime_base)
    if not enabled(root):
        return {"enabled": False, "requirements": []}
    project_id = _project(project_id)
    if not (root / "manager.sqlite3").is_file():
        return {"enabled": True, "revision": 0, "refreshedAt": "", "requirements": []}
    manager = Manager(root, read_only=True)
    state = manager.state(project_id)
    rows = {r["id"]: r for r in state["requirements"] if not version or (r.get("version") or "__unassigned__") == version}
    resolve(manager, project_id, rows, repo_root=repo_root)
    for row in rows.values():
        row["taskId"] = (row.get("binding") or {}).get("taskId", "")
        if row.get("sharedDelivery"):
            row["sharedDelivery"].pop("receipt", None)
    return {"enabled": True, "revision": state["revision"],
            "refreshedAt": max((r.get("refreshedAt", "") for r in state["sources"]), default=""),
            "requirements": list(rows.values())}
