"""Copy one accepted, uncommitted delivery into a fresh successor checkout."""
from __future__ import annotations

import fcntl
import json
import re
import stat
import subprocess
import sys
from pathlib import Path

import check_dependencies
import write_ownership


def _files(c, task, root):
    owned = c.task_changed_file_fingerprints(task)
    if (not owned or set(owned) != set(c.task_changed_files(task))
            or c.task_mixed_changed_files(task) or (task.get("execution") or {}).get("taskUnattributedChangedFiles")):
        raise c.WorkflowError("前置改动缺少独立、完整的文件归属记录，等待提交后继续。")
    changes = c.worktree_change_snapshot(root)
    plan = str((task.get("paths") or {}).get("planRelative") or "")
    allowed = set(owned)
    if plan and (root / plan).resolve() == Path((task.get("plan") or {}).get("finalPath") or ".").resolve():
        allowed.add(plan)
    staged = subprocess.run(["git", "diff", "--cached", "--name-only", "--no-renames", "-z", "HEAD", "--"],
                            cwd=root, check=True, capture_output=True, timeout=60)
    staged_paths = set(staged.stdout.decode().split("\0")) - {""}
    if (set(changes) - allowed or staged_paths - allowed
            or any(changes.get(key) != value for key, value in owned.items())):
        raise c.WorkflowError("前置工作树存在外来改动，或验收后的文件指纹已变化，等待重新核对。")
    files = {path: fingerprint for path, fingerprint in owned.items() if path != plan}
    for path in files:
        leaf = root / path
        if (write_ownership.relative_path(path, root) != path or ".git" in path.lower().split("/")
                or leaf.exists() and not stat.S_ISREG(leaf.stat().st_mode)):
            raise c.WorkflowError("前置交付包含链接、特殊文件或不安全路径，等待可核实的提交。")
    if not files:
        raise c.WorkflowError("前置工作树缺少可交接的实现文件。")
    return files


def _content(root, files, revision=None):
    # This extra receipt can recognize a later commit of the same bytes.
    # An unsupported path need not prevent an exact working-tree handoff.
    try:
        return check_dependencies.fingerprint(root, list(files), revision)
    except ValueError:
        return ""


def _patch(c, root, files):
    def git_diff(*args, allowed=(0,)):
        process = subprocess.run(["git", "--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv",
                                  "--full-index", "--binary", "--no-renames", *args], cwd=root,
                                 capture_output=True, timeout=120)
        if process.returncode not in allowed:
            raise c.WorkflowError("无法导出前置工作树的已验收文件。")
        return process.stdout

    # Include regular untracked files without adding anything to the real index.
    unknown = subprocess.run(["git", "--literal-pathspecs", "ls-files", "--others", "--exclude-standard", "-z",
                              "--", *files], cwd=root, capture_output=True, check=True, timeout=60)
    paths = unknown.stdout.decode().split("\0")
    result = [git_diff("HEAD", "--", *files)]
    for path in paths:
        if path:
            result.append(git_diff("--no-index", "--", "/dev/null", path, allowed=(1,)))
    return b"".join(result)


def _receipt(c, task_id):
    return c.task_dir(task_id) / "director-handoff.json"


def recorded_predecessor(c, task_id):
    """Recover the original predecessor of an already-dispatched, older checkout."""
    receipt = _receipt(c, task_id)
    if not receipt.is_file():
        return ""
    record = json.loads(receipt.read_text())
    predecessor = record.get("predecessor") if isinstance(record, dict) else None
    with c.LOCK:
        if (not isinstance(predecessor, str) or predecessor == task_id or predecessor not in c.TASKS
                or record.get("taskId") != task_id):
            raise c.WorkflowError("原前置工作树交接记录与执行任务不匹配，请核对原任务关联。")
    return predecessor


def prepare(c, task_id, predecessor, version_base, permitted):
    """A saved handoff can be replayed after restart, but never over a dirty destination."""
    if not predecessor.get("directorRequirementId"):
        raise c.WorkflowError("前置任务尚无提交，已有外部任务的工作区不能作为自动交接来源。")
    src = predecessor["worktree"]
    source = c.validate_existing_worktree(src["path"], src["branch"])
    source_path = Path(source["path"])
    head = source["head"]
    if c.run_command(["git", "merge-base", "--is-ancestor", version_base, head], c.REPO_ROOT).returncode:
        raise c.WorkflowError("前置工作树未包含当前版本基准，等待整合后继续。")
    files = _files(c, predecessor, source_path)
    name = f"director-{task_id}"
    root = (c.WORKTREES_ROOT / name).resolve()
    branch = "worktree/" + name
    expected = {"predecessor": predecessor["id"], "taskId": task_id, "base": head, "files": files,
                "content": _content(source_path, files),
                "path": str(root), "branch": branch}
    receipt = _receipt(c, task_id)
    receipt.parent.mkdir(parents=True, exist_ok=True)
    with (receipt.parent / "director-handoff.lock").open("a+") as lock, c.GIT_WRITE_LOCK:
        fcntl.flock(lock, fcntl.LOCK_EX)
        permitted()
        if receipt.exists():
            if json.loads(receipt.read_text()) != expected:
                raise c.WorkflowError("前置成果或交接位置已变化，已保留上一次工作树。")
        else:
            branch_exists = c.run_command(["git", "show-ref", "--verify", "--quiet", "refs/heads/" + branch], c.REPO_ROOT)
            if root.exists() or branch_exists.returncode != 1:
                raise c.WorkflowError("后续任务的隔离工作树或分支已被占用，已保留现场。")
            temporary = receipt.with_suffix(".tmp")
            temporary.write_text(json.dumps(expected, ensure_ascii=False))
            temporary.replace(receipt)
        if not root.exists():
            command = [sys.executable, str(c.WORKTREE_SCRIPT), name, "--repo", str(c.REPO_ROOT),
                       "--parent", str(c.WORKTREES_ROOT), "--base", head]
            if c.INITIALIZE_SUBMODULES:
                command.append("--init-submodules")
            created = c.run_command(command, c.REPO_ROOT, timeout=900)
            if created.returncode:
                raise c.WorkflowError(c.safe_log(created.stderr or created.stdout, 1500))
        elif c.INITIALIZE_SUBMODULES:
            c.finish_existing_worktree({"worktree": {"branch": branch}}, root)
        info = c.validate_existing_worktree(str(root), branch)
        if info["head"] != head:
            raise c.WorkflowError("交接工作树的提交已变化，已保留现有成果。")
        dirty = c.worktree_change_snapshot(root)
        if dirty != files:
            if dirty:
                raise c.WorkflowError("交接工作树中已有其他改动，已保留现场。")
            patch = _patch(c, source_path, files)
            if c.validate_existing_worktree(src["path"], src["branch"])["head"] != head or _files(c, predecessor, source_path) != files:
                raise c.WorkflowError("导出期间前置工作树已变化，已停止交接。")
            permitted()
            applied = subprocess.run(["git", "apply", "--binary", "--whitespace=nowarn", "-"], cwd=root,
                                     input=patch, capture_output=True, timeout=120)
            if applied.returncode or c.worktree_change_snapshot(root) != files:
                raise c.WorkflowError("隔离工作树未能精确复现已验收字节，请查看交接工作树。")
        return {"path": str(root), "branch": branch, "head": head, "files": files}


def inherited(c, task, predecessor):
    record = _receipt(c, task["id"])
    if not record.is_file():
        return False
    saved = json.loads(record.read_text())
    checkout = task.get("worktree") or {}
    if (saved.get("predecessor") != predecessor["id"] or saved.get("taskId") != task["id"]
            or saved.get("path") != checkout.get("path") or saved.get("branch") != checkout.get("branch")):
        return False
    info = c.validate_existing_worktree(checkout["path"], checkout["branch"])
    if info["head"] != saved["base"]:
        return False  # A committed prerequisite may already be reachable from the newer HEAD.
    files = saved["files"]
    if (predecessor.get("git") or {}).get("committed"):
        commit = predecessor["git"].get("commitId")
        if not saved.get("content") or not isinstance(commit, str) or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", commit):
            return False
        changed = subprocess.run(["git", "diff", "--name-only", "--no-renames", "-z", saved["base"], commit, "--"],
                                 cwd=info["path"], check=True, capture_output=True, timeout=60)
        plan = (predecessor.get("paths") or {}).get("planRelative")
        names = set(changed.stdout.decode().split("\0")) - {"", plan}
        if names != set(files) or _content(Path(info["path"]), files, commit) != saved["content"]:
            return False
    else:
        parent = predecessor["worktree"]
        original = c.validate_existing_worktree(parent["path"], parent["branch"])
        if original["head"] != saved["base"] or _files(c, predecessor, Path(original["path"])) != files:
            return False
    if (task.get("execution") or {}).get("status", "idle") == "idle":
        current = c.worktree_change_snapshot(Path(info["path"]))
        plan = (task.get("paths") or {}).get("planRelative")
        if plan and plan not in files and task.get("plan", {}).get("finalPath") == str(Path(info["path"]) / plan):
            current.pop(plan, None)
        if current != files:
            raise c.WorkflowError("后续任务的隔离工作树已被修改，无法按原交接记录开工。")
    # The successor may legitimately have modified these files during execution.
    return True
