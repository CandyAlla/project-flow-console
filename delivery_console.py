"""Local delivery projections. Never start a worker or synthesize a task transition."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

import delivery_handoff
import device_acceptance
import director_plan
import director_scheduler
import task_manager
import task_queue

ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,150}")
SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
VERSION = re.compile(r"(?:feature/|worktree/feature-|release/)(v?\d+\.\d+[\w.-]*)")


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def project_dir(runtime, project):
    if not isinstance(project, str) or not ID.fullmatch(project):
        raise ValueError("项目标识无效。")
    path = Path(runtime).resolve() / project
    if path.is_symlink() or (path / "tasks").is_symlink():
        raise ValueError("项目记录位置无效。")
    return path


def task_path(runtime, project, key):
    if not isinstance(key, str) or not ID.fullmatch(key):
        raise ValueError("任务标识无效。")
    path = project_dir(runtime, project) / "tasks" / key / "task.json"
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        raise ValueError("找不到当前项目的任务记录。")
    return path


def read_task(path):
    task = json.loads(path.read_bytes())
    project = path.parents[2].name
    if (not isinstance(task, dict) or task.get("id") != path.parent.name
            or task.get("projectId", project) != project):
        raise ValueError("任务与记录目录不匹配。")
    return task


def base_version(task):
    match = VERSION.fullmatch((task.get("worktree") or {}).get("base") or "")
    return re.sub(r"_(android|ios)$", "", match[1]) if match else str(task.get("version") or "")


def _classify(task, queue, decision):
    if queue in {"done", "archived"}:
        return "idle", "", ""
    if queue in {"running", "queued"}:
        return "automatic", "控制器", "上次记录为运行中" if queue == "running" else "已排队"
    if "directorDecisionPending" in task:
        return "mine", "产品", "核对已变更的业务决定"
    if decision:
        return "mine", "需求负责人", "核对方案与审批条件" if decision["stage"] == "plan" else "确认业务问题"
    if any((task.get(k) or {}).get("status") in {"interrupted", "error", "failed"}
           for k in ("sourceRead", "discussion", "plan", "worktree", "execution", "bugfix", "deviceAcceptance")):
        return "exception", "执行负责人", "检查失败或中断的环节"
    if task_queue.has_execution_blockers(task):
        return "exception", "执行负责人", "核对未关闭的检查与返修"
    if queue == "pendingTesting":
        if device_acceptance.enabled(task):
            return "external", "出包与测试负责人", "核对候选包与真机轮次"
        return "mine", "验收人", "核对提交前人工验收"
    if (task.get("verification") or {}).get("approved") and not (task.get("git") or {}).get("committed"):
        return "mine", "开发", "核对提交范围和授权"
    if task.get("stage") in {"execute", "commit", "bugfix"}:
        return "mine", "开发", "核对已有成果与审查范围"
    return "idle", "", ""


@lru_cache(maxsize=2048)
def _summary(path, stamp):
    # Cache compact immutable-by-convention projections, never raw prompts, logs or checkout data.
    task = read_task(path)
    plan = task.get("plan") or {}
    approval = (task.get("stage") == "plan" and plan.get("status") == "ready"
                and not plan.get("approved") and (not director_plan.managed(task)
                or director_plan.manual_approval_requested(task)))
    decision = delivery_handoff.pending_decision(task, approval_ready=approval)
    queue = task_queue.queue_state(task)
    category, owner, reason = _classify(task, queue, decision)
    schedule = task.get("handoffSchedule") or {}
    discussion = task.get("discussion") or {}
    publication = discussion.get("questionPublication")
    version = base_version(task)
    branch = schedule.get("buildBranch") or (task.get("worktree") or {}).get("base") or ""
    group = task["id"]
    if decision and decision["stage"] == "discuss" and publication:
        group = digest([version, publication, discussion.get("sourceRevision"), decision])
    elif category == "external" and branch:
        group = digest([version, branch, task.get("acceptancePlatforms"), schedule.get("buildWindowAt")])
    return {**{key: task.get(key) or "" for key in ("id", "title", "stage", "archivedAt", "updatedAt",
                                                    "createdAt", "activeJob", "jobState")},
            "queueState": queue, "state": "attention" if queue == "pendingTesting" else queue,
            "pendingDecision": decision, "category": category, "owner": owner, "reason": reason,
            "version": version, "group": group, "scheduledAt": schedule.get(
                "buildWindowAt" if category == "external" else "planReviewAt") or "",
            "knowledgePending": sum(1 for item in (task.get("knowledge") or {}).get("candidates") or []
                                    if isinstance(item, dict) and item.get("status") == "pending")}


def summaries(runtime, project):
    rows, errors = [], []
    for path in sorted((project_dir(runtime, project) / "tasks").glob("*/task.json")):
        try:
            path = task_path(runtime, project, path.parent.name)
            stat = path.stat()
            row = _summary(path, (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
            rows.append(copy.deepcopy(row))
        except (ValueError, OSError, TypeError, AttributeError, KeyError, IndexError):
            errors.append({"profilePath": project + "/" + path.parent.name, "error": "任务摘要读取失败，状态未知"})
    return rows, errors


def inbox(runtime, projects):
    tasks, groups, errors = [], {}, []
    for p in projects:
        try:
            rows, warnings = summaries(runtime, p["id"])
            errors.extend(warnings)
        except (ValueError, OSError):
            errors.append({"profilePath": p["id"], "error": "项目记录不可用，状态未知"})
            continue
        for row in rows:
            row.update(projectId=p["id"], projectName=p["name"])
            tasks.append(row)
            if row["category"] != "idle":
                key = (p["id"], row["category"], row["group"])
                group = groups.setdefault(key, {**row, "members": []})
                group["members"].append({"id": row["id"], "title": row["title"]})
                group["updatedAt"] = min(row["updatedAt"], group["updatedAt"])
                group["scheduledAt"] = min(filter(None, [row["scheduledAt"], group["scheduledAt"]]), default="")
    return {"ok": True, "tasks": sorted(tasks, key=lambda x: x["updatedAt"], reverse=True),
            "groups": sorted(groups.values(), key=lambda x: (-len(x["members"]), x["scheduledAt"] or "~",
                                                             x["updatedAt"] or "~", x["id"])),
            "errors": errors, "readAt": now()}


def git(repo, *args):
    if not repo or not Path(repo).is_dir():
        return None
    try:
        result = subprocess.run(["git", "--no-optional-locks", "--no-replace-objects",
                                 "-c", "core.fsmonitor=false", "-C", str(repo), *args],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                                env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"})
        if not result.returncode and len(result.stdout) <= 2**22:
            return result.stdout.decode("utf-8", "strict")
    except (UnicodeError, OSError, subprocess.SubprocessError):
        pass
    return None


def resolve(repo, name, *, ref=False):
    if not isinstance(name, str) or not name or len(name) > 255:
        return ""
    if ref:
        if name.startswith("-") or git(repo, "check-ref-format", "refs/heads/" + name) is None:
            return ""
        name = "refs/heads/" + name
    elif not SHA.fullmatch(name):
        return ""
    value = (git(repo, "rev-parse", "--verify", "--end-of-options", name + "^{commit}") or "").strip()
    return value if SHA.fullmatch(value) and (ref or name == value) else ""


def is_ancestor(repo, commit, head):
    if not (commit and head):
        return None
    base = git(repo, "merge-base", commit, head)
    if base is None:
        return None
    return base.strip() == commit


def changes(repo, base, head):
    if not head:
        return None
    raw = git(repo, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z", base, head, "--") if base else git(
        repo, "diff-tree", "--root", "-m", "--no-renames", "--no-commit-id", "--name-only", "-r", "-z", head)
    return sorted(set(filter(None, raw.split("\0")))) if raw is not None else None


def candidate(repo_root, task, branch="", version=""):
    """Local history is a lead. Only the original controller can register reviewed work."""
    wt = task.get("worktree") or {}
    state = task.get("git") or {}
    execution = task.get("execution") or {}
    version = version or base_version(task)
    selected = branch or (task.get("handoffSchedule") or {}).get("buildBranch") or ""
    source = "selected" if selected else "unknown"
    if not selected and (not version or VERSION.fullmatch(wt.get("base") or "") and base_version(task) == version
                         or wt.get("base") == version) and not SHA.fullmatch(wt.get("base") or ""):
        selected = wt.get("base") or ""
        source = "base" if selected else source
    head = resolve(repo_root, selected, ref=True)
    if not selected and version and repo_root:
        try:
            profile, head = director_scheduler.dispatch_baseline({"repoRoot": str(repo_root)}, version)
            selected, source = profile["dispatchBranch"], "version"
        except (task_manager.ManagerError, OSError):
            pass
    base = resolve(repo_root, wt.get("preparedCommit") or execution.get("initialCheckHead") or wt.get("base"))
    tip = resolve(repo_root, wt.get("branch"), ref=True)
    registered = state.get("committed") is True and bool(state.get("commitId"))
    commit = resolve(repo_root, state.get("commitId")) if registered else tip if tip and base and tip != base else ""
    included = is_ancestor(repo_root, commit, head)
    linear_base = is_ancestor(repo_root, base, commit) if base != commit else False
    paths = changes(repo_root, base if linear_base else "", commit)
    later = changes(repo_root, commit, head) if included and head != commit else []
    touched = sorted(set(paths or []) & set(later or []))
    final = changes(repo_root, base, head) if linear_base and touched else None
    reverted = sorted(set(touched) - set(final)) if final is not None else []
    issues = []
    if not head:
        issues.append("请选择可唯一确定的本地出包分支")
    if not commit:
        issues.append("本地未找到可核对的任务提交")
    elif not registered:
        issues.append("发现任务分支提交，未登记，需核对归属并补审")
    if commit and not linear_base:
        issues.append("基线缺失或历史分叉，只能核对提交本身")
    if commit and included is not True:
        issues.append("未证实目标包含原提交，压缩、挑选或等效实现需人工核对")
    if touched:
        issues.append("后续改动涉及相同路径，需检查冲突处理、撤销与组合回归")
    if reverted:
        issues.append("部分文件已恢复到任务起点的内容，请核对是否撤销或由其他实现替代")
    if linear_base and paths == []:
        issues.append("任务提交相对准备基线没有净变化，请核实实际实现")
    if commit and (paths is None or later is None):
        issues.append("路径比对不完整，请人工核对")
    review = execution.get("review") or {}
    if review.get("verdict") != "pass":
        issues.append("没有独立审查通过记录" if review.get("verdict") != "skipped" else "原审查已跳过，需补审")
    return {"branch": selected, "branchSource": source, "head": head, "base": base,
            "taskBranch": wt.get("branch") or "", "taskHead": tip, "commit": commit, "included": included,
            "registered": registered, "recordedCommit": state.get("commitId") or "", "changedPaths": paths or [],
            "overlap": touched, "returnedToBase": reverted, "issues": issues, "review": review.get("verdict") or "unknown",
            "version": version, "requirementId": "", "ruleDigest": digest([
                task.get("ruleContract"), (task.get("plan") or {}).get("ruleContractDigest"),
                task.get("directorDecisionHistory"), task.get("checkTimingAmendments"),
                task.get("sourceText"), task.get("sourceUrl"), task.get("source"),
                (task.get("sourceRead") or {}).get("revision"), task.get("supplementalMaterials"),
                (task.get("discussion") or {}).get("sourceRevision"),
                (task.get("plan") or {}).get("approved"), (task.get("plan") or {}).get("result"),
                (task.get("plan") or {}).get("markdown")])}


def task_projection(runtime_base, project_id, repo_root, task, version="", requirement_id="", branch=""):
    import release_evidence

    code = candidate(repo_root, task, branch, version)
    code["requirementId"] = requirement_id
    if requirement_id:
        # Re-read only the owning requirement. This also runs when validating a
        # shared receipt, so it must not recursively expand the shared catalog.
        import manager_delivery

        manager = task_manager.Manager(task_manager.manager_root(runtime_base), read_only=True)
        row = next((r for r in manager.state(project_id)["requirements"] if r["id"] == requirement_id), None)
        if (not row or (row.get("binding") or {}).get("taskId") != task["id"]
                or (row.get("version") or "__unassigned__") != version):
            raise ValueError("需求与任务的关联已改变，请刷新版本清单。")
        material = manager_delivery._material(row, manager_delivery._evidence(manager, project_id, version))
        code["ruleDigest"] = digest([code["ruleDigest"], material])
    release = release_evidence.view(runtime_base, project_id, task, code)
    execution = task.get("execution") or {}
    schedule = task.get("handoffSchedule") or {}
    return {**{k: task.get(k) or "" for k in ("id", "title", "stage", "archivedAt", "updatedAt")},
            "projectId": project_id, "version": code["version"], "requirementId": requirement_id,
            "approved": (task.get("verification") or {}).get("approved") is True,
            "committed": (task.get("git") or {}).get("committed") is True,
            "acceptancePlatforms": device_acceptance.required_platforms(task),
            "acceptanceMode": task.get("acceptanceMode") or device_acceptance.MANUAL,
            "workflowMode": (task.get("intake") or {}).get("workflowMode") or "",
            "buildWindowAt": schedule.get("buildWindowAt") or "", "queueState": task_queue.queue_state(task),
            "candidate": code, "release": release,
            "checks": [{"id": str(c.get("id") or c.get("check_id") or "")[:100],
                        "status": str(c.get("status") or "unknown")[:60]}
                       for c in (execution.get("checkResults") or {}).get("items") or [] if isinstance(c, dict)][:100]}


def get_catalog(runtime, project, repo):
    import manager_delivery

    return manager_delivery.catalog(runtime, project, repo_root=repo)


def task_binding(catalog, key, task):
    bound = [r for r in catalog["requirements"] if r.get("taskId") == key]
    if len(bound) > 1:
        raise ValueError("任务存在多条直接绑定，请先在个人管理核对。")
    if bound:
        return bound[0].get("version") or "__unassigned__", bound[0]["id"]
    return base_version(task), ""


def detail(runtime, project, repo, key, branch="", *, catalog=None):
    task = read_task(task_path(runtime, project, key))
    catalog = get_catalog(runtime, project, repo) if catalog is None else catalog
    version, requirement = task_binding(catalog, key, task)
    return task, task_projection(runtime, project, repo, task, version, requirement, branch)


def board(runtime, project, repo, version="", *, show_archived=False):
    import delivery_intake

    catalog = get_catalog(runtime, project, repo)
    summaries_list, errors = summaries(runtime, project)
    tasks, versions, requirements = [], set(), []
    for row in catalog["requirements"]:
        tag = row.get("version") or "__unassigned__"
        versions.add(tag)
        if not version or version == tag:
            requirements.append({k: row.get(k) for k in ("id", "title", "version", "owner", "binding",
                                                        "sourceState", "progress", "taskId", "sharedDelivery")})
    for row in summaries_list:
        try:
            tag, requirement = task_binding(catalog, row["id"], row)
            if tag:
                versions.add(tag)
            if version and tag != version:
                continue
            if row["archivedAt"] and not (show_archived or (version and requirement)):
                continue
            _, item = detail(runtime, project, repo, row["id"], catalog=catalog)
            # Keep individual event data on the task page, including revoked evidence.
            item["release"].pop("history", None)
            item["release"].pop("knowledge", None)
            for platform in item["release"]["platforms"]:
                for key in ("active", "comparisons", "install"):
                    platform.pop(key, None)
                for event in [platform.get("build"), *platform.get("releases", [])]:
                    if event:
                        event.pop("source", None)
            item["candidate"]["pathCount"] = len(item["candidate"].pop("changedPaths"))
            tasks.append(item)
        except (ValueError, TypeError, OSError, KeyError, AttributeError, IndexError):
            errors.append({"profilePath": project + "/" + row["id"], "error": "任务、代码或交付依据读取失败，状态未知"})
    referrals = delivery_intake.list_visible(runtime, project, catalog)
    versions.update(r["version"] for r in referrals if r["version"])
    return {"ok": True, **catalog, "projectId": project, "version": version, "versions": sorted(versions, reverse=True),
            "requirements": requirements, "errors": errors, "readAt": now(),
            "tasks": sorted(tasks, key=lambda item: item["updatedAt"], reverse=True),
            "intakes": [r for r in referrals if not version or r["version"] == version]}
