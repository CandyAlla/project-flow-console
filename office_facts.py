"""Freeze a version meeting from local read models, without starting workers or analyses."""
from __future__ import annotations

from collections import Counter, defaultdict
import re
import time

import delivery_console as console
from director_store import DirectorStore, UNASSIGNED
import manager_delivery
import task_manager
import task_manager_analysis


_MANUAL = {
    "not_started": "未开始", "needs_confirmation": "待确认", "in_progress": "开发中",
    "partial": "部分实现", "implemented": "已实现待核对", "pending_merge": "待合入",
    "merged": "已合入待验证", "merged_inactive": "已合入未启用", "partially_merged": "部分合入",
    "not_found": "未发现实现", "verifying": "验证中", "verification_failed": "验证未通过",
    "completed": "已完成", "blocked": "阻塞", "deferred": "暂缓", "cancelled": "已取消",
    "needs_check": "待核实",
}
_DIRECTOR = {
    "preparing": "准备中", "running": "执行中", "review": "审查中", "repair": "返修中",
    "queued": "排队", "waiting": "等待条件", "blocked": "受阻", "completed": "完成",
    "archived_unverified": "归档未验收",
}
_SOURCE = {"ignored": "已保留本地内容", "missing": "来源缺失", "changed": "来源有变更", "ambiguous": "来源待核对"}
_PRIVATE = re.compile(
    r"(?i)(?:https?|file)://\S+|(?:/Users/|/home/|/private/|~/)\S+|\S+@\S+\.\S+"
    r"|(?:bearer\s+|(?:token|secret|passw(?:or)?d|api[_-]?key|密码|密钥|令牌)[\s\"'=:：]+)[^\s，。；]+"
    r"|(?:sk-|ghp_|github_pat_|eyJ)[A-Za-z0-9_.-]{8,}|[A-Za-z0-9_-]{42,}"
)


def _text(value, limit=120):
    if not isinstance(value, str):
        return ""
    text = _PRIVATE.sub("〔已隐去〕", " ".join(value[:limit + 512].split()))
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _records(runtime, project, *, observe):
    key = project["id"]
    console.project_dir(runtime, key)
    root = task_manager.manager_root(runtime)
    manager, state = None, {"versionPrefs": {}, "requirements": []}
    if task_manager.enabled(root) and (root / "manager.sqlite3").is_file():
        manager = task_manager.Manager(root, read_only=True)
        state = manager.state(key)
    if list(state["versionPrefs"].values()).count("current") > 1:
        raise ValueError("请在「我的版本任务」中重新指定一个当前版本。")
    # Binding wins over the task branch, even for an unassigned requirement.
    bound = set()
    for req in state["requirements"]:
        binding = req.get("binding")
        if binding:
            if binding["projectId"] != key or binding["taskId"] in bound:
                raise ValueError("需求与执行任务的关联不一致，请先核对。")
            bound.add(binding["taskId"])
    rows, errors = console.summaries(runtime, key, repo=project.get("repoRoot"), observe=observe)
    independent = [r for r in rows if not r["archivedAt"] and r["id"] not in bound]
    return manager, state, {r["id"]: r for r in rows}, independent, errors


def versions(runtime, project):
    """A saved current version comes first. Never infer it from a recent task."""
    _, state, _, independent, _ = _records(runtime, project, observe=False)
    prefs = state["versionPrefs"]
    counts = Counter(r["version"] for r in state["requirements"] + independent)
    named = (set(counts) | set(prefs)) - {"", None, UNASSIGNED}
    return [{"version": v, "total": counts[v], "current": prefs.get(v) == "current"}
            for v in sorted(named, key=lambda v: (prefs.get(v) == "current", v), reverse=True)]


def _queue(manager, project, version, warnings):
    # Constructing DirectorStore would create/migrate the database. Reuse only
    # its read projections, on a mode=ro connection to an existing catalog.
    try:
        with manager._connection() as db:
            db.execute("BEGIN")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='director_settings'").fetchone():
                return {}
            settings = DirectorStore._settings(db, project, version)
            now = time.time()
            items = (DirectorStore._item(r, settings, now) for r in DirectorStore._rows(db, project, version))
            return {item["requirementId"]: {**item, "enabled": settings["enabled"]}
                    for item in items if item["selected"]}
    except task_manager.ManagerError:
        warnings.append("总监队列暂不可读，需单独核对派发和依赖。")
        return {}


def _analysis(manager, state, version, refs, warnings):
    """Attach leads, never live verdicts. AnalysisService init may modify interrupted runs."""
    key = state["projectId"]
    _, scope = task_manager_analysis._material(state, version)
    if scope["pendingChangesCount"]:
        warnings.append(f"来源有 {scope['pendingChangesCount']} 条待确认变化，按现有本地清单讨论。")
    notes = defaultdict(list)
    # Previously published decisions outrank questions from an older analysis.
    for item in manager_delivery._decisions(manager, key, version):
        ids = item.get("requirementIds") or []
        if ids and all(i in refs for i in ids) and item.get("answer"):
            for i in ids:
                notes[i].append("已发布决定：" + _text(item["answer"]))
    run = manager_delivery._analysis(manager.root, key, version)
    report = run.get("report")
    if not report:
        return notes
    if (run.get("stale") or run.get("staleReasons") or (run.get("codeContext") or {}).get("changedDuringAnalysis")
            or (run.get("scope") or {}).get("inputDigest") != scope["inputDigest"]):
        warnings.append("既有版本分析与当前材料不一致或已过期，未引用。")
        return notes
    quality = "部分材料" if run["status"] == "partial" else "既有材料"
    coverage = run.get("coverage") or {}
    read = coverage.get("requirementsWithReadPrd")
    if coverage.get("totalRequirements") == len(refs) and type(read) is int and 0 <= read <= len(refs):
        quality += f"（{read}/{len(refs)} 项有已读 PRD）"
    warnings.append(f"分析线索来自 {_text(run.get('updatedAt'), 30)} 的{quality}，未复核当前代码和实测结果。")
    for dep in report.get("dependencies", []):
        before, after = dep.get("prerequisiteId"), dep.get("dependentId")
        if before in refs and after in refs:
            strength = "前置条件" if dep.get("strength") == "hard" else "协同建议"
            notes[after].append(f"分析提示{strength} {refs[before]}：" + _text(dep.get("reason"), 90))
    for issue in report.get("findings", []):
        ids = issue.get("requirementIds") or []
        if not ids or not all(i in refs for i in ids):
            continue
        related = "、".join(refs[i] for i in ids[:8]) + ("等" if len(ids) > 8 else "")
        hint = _text(issue.get("title"), 54) + "。" + _text(issue.get("impact"), 96)
        for i in ids:
            notes[i].append(f"分析风险（{related}）：" + hint)
    for q in report.get("questions", []):
        ids = q.get("requirementIds") or []
        if ids and all(i in refs for i in ids):
            for i in ids:
                notes[i].append("分析曾提问（需核对最新答复）：" + _text(q.get("question"), 86))
    return notes


def _task_status(row):
    view, queue = row["deliveryStatus"], row["queueState"]
    if queue == "archived":
        return "done" if row["office"]["finished"] else "waiting"
    if queue in {"running", "queued", "done"}:
        return queue
    if view["category"] == "exception" or view["action"] in {"repair", "preflight", "repair_device"}:
        return "blocked"
    if view["category"] in {"mine", "external"} or queue == "pendingTesting":
        return "waiting"
    return "other"


def _task_detail(runtime, project, row, status):
    view, office = row["deliveryStatus"], row["office"]
    parts = [view["progress"]]
    if row["manualCompletion"]:
        parts.append("人工标记完成")
    if row["archivedAt"]:
        parts.append("归档前已完成" if office["finished"] else "归档不代表完成，待核对")
    elif status != "done":
        parts.append("下一步：" + view["owner"] + _text(view["next"]))
    if row["stage"] in {"execute", "verify", "bugfix", "commit", "knowledge"} or status == "done":
        parts.append("独立审查通过" if office["reviewed"] else "缺有效审查通过记录")
        parts.append("已登记验收通过" if office["verified"] else "无验收通过记录")
    if row["executionPhase"] and status == "running":
        parts.append("执行阶段：" + _text(row["executionPhase"], 36))
    parts.extend(_text(r, 86) for r in view["risks"][:3])
    for question in (row.get("pendingDecision") or {}).get("questions", [])[:2]:
        parts.append("待答复：" + _text(question))
    if status == "blocked":
        # Keep raw logs, error traces, thread IDs, prompts and source text out.
        try:
            task = console.read_task(console.task_path(runtime, project, row["id"]))
            if task.get("updatedAt", "") != row["updatedAt"]:
                return parts + ["任务刚更新，阻塞详情需复核"]
            execution = task.get("execution") or {}
            review = execution.get("review") or {}
            issues = (execution.get("completionBlockers") or execution.get("blockers") or [])[:2]
            if review.get("verdict") == "needs_fix":
                issues = issues + (review.get("findings") or [])[:2]
            for issue in issues:
                title = _text(issue.get("title") if isinstance(issue, dict) else issue)
                if title:
                    parts.append("未关闭：" + title)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            parts.append("阻塞详情暂不可读")
    return parts


def _requirement(req, row, director):
    parts = []
    status = "other"
    progress = (req.get("progress") or {}).get("status")
    shared = req.get("sharedDelivery") or {}
    if req.get("binding") and not row:
        parts.append("绑定的执行任务缺失或不可读，进度未知")
    elif shared and shared.get("status") != "revoked":
        if shared.get("accepted") and shared.get("status") == "confirmed":
            parts.append("共同交付验收依据有效")
            status = "done"
        else:
            parts.append("共同交付尚缺有效验收依据")
            status = "waiting"
    elif not row:
        parts.append("未关联执行任务" + ("" if progress else "，进度未知"))
        if progress in {"verification_failed", "blocked"}:
            status = "blocked"
        elif progress in {"needs_confirmation", "implemented", "pending_merge", "merged", "needs_check"}:
            status = "waiting"
    if progress:
        parts.append("手填进度（非验收依据）：" + _MANUAL.get(progress, "待核对"))
    if director and director["taskId"] == (req.get("binding") or {}).get("taskId", ""):
        name = _DIRECTOR.get(director["status"], "待核对")
        label = "总监队列" if director["enabled"] else "总监队列已停用，记录"
        parts.append(label + name + " " + _text(director["reason"]))
        if not row and not req.get("binding") and status == "other" and director["enabled"]:
            status = {"blocked": "blocked", "queued": "queued", "waiting": "waiting"}.get(director["status"], status)
    if req["sourceState"] in _SOURCE:
        parts.append(_SOURCE[req["sourceState"]])
    if req.get("priority"):
        parts.append("优先级 " + _text(req["priority"], 22))
    if not req.get("owner"):
        parts.append("未填负责人")
    if not req.get("prdUrl"):
        parts.append("清单未附 PRD")
    return status, parts


def snapshot(runtime, project, version):
    if not isinstance(version, str) or not version.strip() or version == UNASSIGNED:
        raise ValueError("请先选择一个已命名版本。")
    manager, state, rows, independent, errors = _records(runtime, project, observe=True)
    reqs = {r["id"]: r for r in state["requirements"] if r["version"] == version}
    tasks = [r for r in independent if r["version"] == version]
    if not reqs and not tasks:
        raise ValueError("该版本暂无可读取的需求或执行任务，请核对版本和关联。")
    refs = {k: f"F{i}" for i, k in enumerate(reqs, 1)}
    warnings, queue, hints = [], {}, {}
    if reqs:
        manager_delivery.resolve(manager, project["id"], reqs, repo_root=project.get("repoRoot"))
        queue = _queue(manager, project["id"], version, warnings)
        try:
            hints = _analysis(manager, state, version, refs, warnings)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            warnings.append("版本分析或既有决定暂不可读，需另行核对。")
    unassigned = sum(not r["version"] or r["version"] == UNASSIGNED for r in state["requirements"] + independent)
    unbound = sum(not r.get("binding") and (r.get("sharedDelivery") or {}).get("status") != "confirmed"
                  for r in reqs.values())
    if unassigned:
        warnings.append(f"项目中另有 {unassigned} 项未分版，未计入。")
    if unbound:
        warnings.append(f"{unbound} 条需求未关联执行任务，不能据此判断尚未开发或已完成。")
    if errors:
        warnings.append(f"项目内 {len(errors)} 条任务记录或关联读取异常，范围可能不完整。")
    facts = []
    items = [(r, rows.get((r.get("binding") or {}).get("taskId"))) for r in reqs.values()]
    items.extend((None, t) for t in tasks)
    for req, row in items:
        key = req["id"] if req else ""
        task_id = (req.get("binding") or {}).get("taskId", "") if req else row["id"]
        status, parts = _requirement(req, row, queue.get(key)) if req else ("other", ["独立执行任务"])
        if row:
            status = _task_status(row)
            parts = _task_detail(runtime, project["id"], row, status) + parts
        parts.extend(hints.get(key, []))
        detail = "。".join(p.strip().rstrip("。") for p in parts if p.strip())
        facts.append({"id": f"F{len(facts) + 1}", "title": _text((req or row)["title"]) or "无标题",
                      "task": task_id, "requirement": key, "status": status,
                      "detail": _text(detail, 620), "updatedAt": _text((row or req)["updatedAt"], 40)})
    counts = dict.fromkeys(("done", "running", "queued", "waiting", "blocked", "other"), 0)
    for fact in facts:
        counts[fact["status"]] += 1
    # The catalog and the per-task projections use separate read transactions.
    # Don't mix them if a binding or a requirement moved during the read.
    if manager:
        with manager._connection() as db:
            if manager._revision(db, project["id"]) != state["revision"]:
                raise ValueError("读取期间需求清单或任务关联已变化，请刷新后再开会。")
    return {"version": version, "readAt": console.now(), "counts": {"total": len(facts), **counts},
            "coverage": {"requirements": len(reqs), "standalone": len(tasks), "unbound": unbound,
                         "unassigned": unassigned, "unreadable": len(errors)},
            "facts": facts, "warnings": warnings}
