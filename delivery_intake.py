"""Append-only referrals for chat outcomes. Never confer an approval, job or Git permission."""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

import delivery_console as console
import task_manager


def _local(runtime, project):
    path = console.project_dir(runtime, project) / "delivery-intakes.sqlite3"
    if path.is_symlink():
        raise ValueError("接入记录位置无效。")
    return path


def _read_rows(db, project):
    rows = [json.loads(row[0]) for row in db.execute(
        "SELECT body FROM delivery_intakes WHERE project=? ORDER BY seq", (project,))]
    if any(not isinstance(row, dict) or row.get("project") != project or row.get("schema") != 1 for row in rows):
        raise ValueError("接入记录项目或格式不符，请核对来源。")
    return rows


def _records(path, project):
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='delivery_intakes'").fetchone():
            return []
        return _read_rows(db, project)


def _active(records):
    removed = {r["revoke"] for r in records if r.get("revoke")}
    return [r for r in records if not r.get("revoke") and r["id"] not in removed]


def pending(runtime_base, project_id, requirement_id):
    root = task_manager.manager_root(runtime_base)
    if not task_manager.enabled(root):
        return False
    try:
        return any(r.get("requirement") == requirement_id
                   for r in _active(_records(root / "manager.sqlite3", project_id)))
    except (sqlite3.Error, OSError, ValueError, KeyError) as exc:
        raise task_manager.ManagerError("聊天成果待核对，暂缓派发。") from exc


def list_visible(runtime, project, catalog, version=""):
    records = _records(_local(runtime, project), project)
    if catalog["enabled"]:
        records += _records(task_manager.manager_root(runtime) / "manager.sqlite3", project)
    return sorted([row for row in _active(records) if not version or row["version"] == version],
                  key=lambda r: r["at"], reverse=True)


def draft(runtime, project, repo, record_id):
    catalog = console.get_catalog(runtime, project, repo)
    record = next((r for r in list_visible(runtime, project, catalog) if r["id"] == record_id), None)
    if not record or record.get("task"):
        raise ValueError("待办已撤销或已有任务，请返回清单核实。")
    current = preview(runtime, project, repo, record)
    if current["blocked"] or any(current[k] != record.get(k) for k in (
            "base", "head", "commit", "goal", "expected", "version", "tree", "paths", "chain", "materialDigest")):
        raise ValueError("材料、目标或本地成果已变化，请从清单重新核对归属。")
    return {key: record[key] for key in ("id", "goal", "expected", "branch", "base", "commit", "requirement",
                                         "note", "tree", "sourceBranch")}


def worktrees(repo):
    raw = console.git(repo, "worktree", "list", "--porcelain", "-z") or ""
    result = []
    for record in raw.split("\0\0"):
        fields = dict(i.split(" ", 1) for i in record.split("\0") if " " in i)
        name, path = fields.get("branch", ""), fields.get("worktree")
        if path and name.startswith("refs/heads/") and "prunable" not in fields and Path(path).is_dir():
            result.append({"branch": name[11:], "path": path, "head": fields.get("HEAD", "")})
    return result


def sources(repo):
    trees = worktrees(repo)
    seen = {w["branch"] for w in trees}
    names = console.git(repo, "for-each-ref", "--format=%(refname:strip=2)", "refs/heads/")
    return trees + [{"branch": name, "path": ""} for name in (names or "").splitlines() if name not in seen]


def _text(request, key, length=255):
    value = request.get(key, "")
    if not isinstance(value, str) or len(value) > length or "\0" in value:
        raise ValueError("请核对接入信息的格式和长度。")
    return value.strip()


def _range(repo, base, commit):
    if base == commit:
        return [], [], []
    if console.is_ancestor(repo, base, commit) is not True:
        return [], [], ["起点与成果历史分叉，请重新核对基线"]
    raw = console.git(repo, "rev-list", "--parents", "--max-count=65", commit, "^" + base)
    if not raw or len(raw.splitlines()) > 64:
        return [], [], ["提交链无法完整读取或超过 64 笔，请分段核对"]
    chain, touched, warnings = [], set(), []
    for line in reversed(raw.splitlines()):
        sha, *parents = line.split()
        if len(parents) != 1:
            warnings.append("包含合并提交，需核查冲突处理和目标分支实际内容")
        changed = console.changes(repo, parents[0] if parents else "", sha)
        if changed is None:
            warnings.append("无法完整读取提交路径")
        chain.append({"commit": sha, "paths": changed or []})
        touched.update(changed or [])
    return chain, sorted(touched), list(dict.fromkeys(warnings))


def _ownership(runtime, project, key, paths, checkout):
    rows, errors = console.summaries(runtime, project)
    other, writers = {}, []
    for row in rows:
        if row["archivedAt"]:
            continue
        task = console.read_task(console.task_path(runtime, project, row["id"]))
        wt = task.get("worktree") or {}
        if row["queueState"] in {"queued", "running"} and (row["id"] == key or (
                checkout and wt.get("path") and Path(wt["path"]).resolve() == Path(checkout).resolve())):
            writers.append(row["title"] or row["id"])
        if row["id"] != key:
            owned = (task.get("execution") or {}).get("taskChangedFiles") or []
            for path in sorted(set(owned) & set(paths)):
                other.setdefault(path, []).append(row["title"] or row["id"])
    return other, writers, bool(errors)


def preview(runtime, project, repo, request):
    key, requirement = _text(request, "task"), _text(request, "requirement")
    goal, expected = _text(request, "goal", 2000), _text(request, "expected", 2000)
    catalog = console.get_catalog(runtime, project, repo)
    task = console.read_task(console.task_path(runtime, project, key)) if key else {}
    version = _text(request, "version", 100)
    if key:
        tag, bound = console.task_binding(catalog, key, task)
        if requirement and bound != requirement:
            raise ValueError("请先在个人管理核对任务与原需求的直接绑定。")
        requirement, version = bound, tag
        goal = task.get("title") or goal
    material = ""
    if requirement:
        import manager_delivery

        row = next((r for r in catalog["requirements"] if r["id"] == requirement), None)
        if not row or row.get("sourceState") != "current" or (row.get("taskId") and row["taskId"] != key):
            raise ValueError("该需求不可用或已有直接绑定，请从原任务核对。")
        if (row.get("sharedDelivery") or {}).get("status") in {"confirmed", "full"}:
            raise ValueError("该需求已有共同交付，请先核实已有成果。")
        goal, version = row["title"], row.get("version") or "__unassigned__"
        reader = task_manager.Manager(task_manager.manager_root(runtime), read_only=True)
        material = manager_delivery._material(row, manager_delivery._evidence(reader, project, version))
    if not goal or (not key and not requirement and not expected):
        raise ValueError("请选已有任务、需求，或补充目标与验收预期。")
    target = _text(request, "branch")
    branch = _text(request, "sourceBranch")
    base = console.resolve(repo, _text(request, "base"))
    head = console.resolve(repo, target, ref=True)
    commit = console.resolve(repo, branch, ref=True) if branch else console.resolve(repo, _text(request, "commit"))
    if not base or not head or not commit:
        raise ValueError("本地找不到基线、成果或目标分支，请填完整 SHA 或选择本机工作树。")
    task_tree = task.get("worktree") or {}
    # An alias at the same commit must not hide the task's own worktree.
    selected = task_tree.get("branch") or branch
    available = sources(repo)
    tree = next((w["path"] for w in available if w["branch"] == selected), "")
    chain, paths, blocked = _range(repo, base, commit)
    if branch and not any(w["branch"] == branch for w in available):
        blocked.append("所选分支已变化，请刷新列表")
    if task:
        if branch and branch != selected:
            blocked.append("来源分支与原任务工作树不一致，请选择原分支核对")
        if task_tree.get("path") and (not tree or Path(tree).resolve() != Path(task_tree["path"]).resolve()):
            blocked.append("任务工作树路径已变化或无法读取，请核对占用与未提交改动")
        reference = console.candidate(repo, task, target, version)
        if reference["base"] != base or reference["taskHead"] != commit:
            blocked.append("起点或成果与原任务的准备基线、工作树分支头不一致，请先在原任务核对")
    if not console.changes(repo, base, commit):
        blocked.append("起点与成果之间无净变化或无法核实，逐笔变更仅供查阅")
    dirty = []
    source_tree = next((w["path"] for w in available if branch and w["branch"] == branch), "")
    for checkout in dict.fromkeys([tree, source_tree]):
        if not checkout:
            continue
        status = console.git(checkout, "status", "--porcelain=v1", "--no-renames", "--untracked-files=normal", "-z")
        dirty.extend(s[3:] for s in (status or "").split("\0") if s)
        if status is None:
            blocked.append("无法确认工作树状态，请核对文件归属")
    if dirty:
        blocked.append("工作树存在未提交改动，请从原工作树入口核对文件归属")
    if not paths:
        blocked.append("没有可核对的提交差异")
    all_paths = sorted(set(paths + dirty))
    overlapping, writers, unknown = _ownership(runtime, project, key, all_paths, tree)
    if writers or unknown:
        blocked.append("存在后台占用或无法读取的任务，请先核实")
    execution = task.get("execution") or {}
    owned = set(execution.get("taskChangedFiles") or [])
    mixed = sorted(set(execution.get("taskMixedChangedFiles") or []) & set(all_paths))
    unattributed = sorted(set(all_paths) - owned) if key else all_paths
    if mixed or overlapping or key and unattributed:
        blocked.append("存在混合、跨任务或归属不明的文件，先核实范围")
    if task.get("archivedAt") or (task.get("intake") or {}).get("workflowMode") == "analysis":
        blocked.append("归档或只分析任务不可接入")
    if (execution.get("automaticRecovery") or {}).get("enabled") or task.get("directorRequirementId"):
        blocked.append("已有自动执行或托管授权，请在原任务暂停并核对成果，避免双重写入")
    if task.get("git", {}).get("committed"):
        blocked.append("该任务已登记提交，请在交付页核对后续变动")
    subsequent = console.changes(repo, commit, head)
    data = {"schema": 1, "project": project, "task": key, "requirement": requirement,
            "version": version, "goal": goal, "expected": expected, "branch": target, "head": head,
            "base": base, "commit": commit, "included": console.is_ancestor(repo, commit, head),
            "sourceBranch": branch, "tree": tree, "chain": chain, "paths": all_paths, "dirty": dirty,
            "unattributed": unattributed, "mixed": mixed, "overlapping": overlapping, "writers": writers,
            "later": sorted(set(paths) & set(subsequent or [])), "blocked": blocked,
            "review": (execution.get("review") or {}).get("verdict") or "unknown",
            "materialDigest": material, "revision": catalog.get("revision") if requirement else None}
    data["basis"] = console.digest([data, task])
    return data


@contextmanager
def _write(runtime, project, item):
    if item["requirement"]:
        root = task_manager.manager_root(runtime)
        if not task_manager.enabled(root):
            raise ValueError("个人版本管理未启用。")
        with task_manager.Manager(root)._write(project, item["revision"]) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='director_entries'").fetchone():
                lease = db.execute("SELECT lease,lease_until FROM director_entries WHERE requirement_id=? AND version=?",
                                   (item["requirement"], item["version"])).fetchone()
                if lease and lease["lease"] and lease["lease_until"] > time.time():
                    raise ValueError("总监正在派发，请等派发结束后刷新。")
            yield db
    else:
        path = _local(runtime, project)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=3)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db


def record(runtime, project, repo, request):
    actor, note = _text(request, "actor", 80), _text(request, "note", 500)
    if not actor or not note:
        raise ValueError("请填写核对人与依据。")
    revoke = _text(request, "revoke")
    if revoke:
        catalog = console.get_catalog(runtime, project, repo)
        selected = next((r for r in list_visible(runtime, project, catalog) if r["id"] == revoke), None)
        if not selected or request.get("basis") != selected["basis"]:
            raise ValueError("接入记录已发生变化，请刷新。")
        item = {k: selected[k] for k in ("schema", "project", "requirement", "version", "basis")}
        item.update(revoke=revoke, revision=catalog.get("revision"))
    else:
        item = preview(runtime, project, repo, request)
        if item["blocked"] or item["basis"] != request.get("basis"):
            raise ValueError("提交链、任务、工作树或归属已变化，请重新比对。")
    item.update(id=uuid.uuid4().hex, at=console.now(), actor=actor, note=note)
    with _write(runtime, project, item) as db:
        db.execute("CREATE TABLE IF NOT EXISTS delivery_intakes (seq INTEGER PRIMARY KEY, project TEXT, body TEXT)")
        active = _active(_read_rows(db, project))
        if revoke:
            if not any(r["id"] == revoke for r in active):
                raise ValueError("已经撤销，请刷新。")
        elif any((item["requirement"] and item["requirement"] == r["requirement"])
                 or (item["task"] and item["task"] == r["task"])
                 or (not item["task"] and not item["requirement"] and item["commit"] == r["commit"]) for r in active):
            raise ValueError("已接入待核对的成果，请勿重复提交。")
        db.execute("INSERT INTO delivery_intakes(project,body) VALUES(?,?)",
                   (project, json.dumps(item, ensure_ascii=False)))
    return item
