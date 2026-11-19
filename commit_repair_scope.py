"""Server-observed, explicitly selected working-tree repair scope.

Selection authorizes review, not a pass or Git write. Only the caller that has
completed fresh business checks and independent Review may call ``adopt``.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import uuid

import verification_results


KIND = "explicit_worktree_repair_v1"
HISTORY = "repairScopeOwnershipHistory"
_OID = re.compile(r"^[0-9a-f]{40,64}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _error(message):
    return ValueError(message)


def _git(root, *args):
    result = subprocess.run(["git", "--no-optional-locks", "-C", str(root), *args],
                            capture_output=True, timeout=30)
    if result.returncode:
        raise _error("无法核对修复范围的 Git 依据：" + result.stderr.decode(errors="replace")[:300])
    return result.stdout


def _paths(values):
    if not isinstance(values, list) or not values or len(values) > 200:
        raise _error("必须显式选择本轮待复核的修复文件。")
    paths = []
    for value in values:
        if (not isinstance(value, str) or not value or len(value) > 1200
                or value != value.strip() or "\\" in value or any(ord(char) < 32 for char in value)):
            raise _error("修复文件路径无效。")
        parsed = PurePosixPath(value)
        if parsed.is_absolute() or ".." in parsed.parts or ".git" in parsed.parts or str(parsed) != value:
            raise _error("修复文件必须是仓库内的规范相对路径。")
        paths.append(value)
    if len(paths) != len(set(paths)):
        raise _error("修复文件不能重复选择。")
    return sorted(paths)


def _ownership(task, paths):
    execution = task.get("execution") or {}
    owned = execution.get("taskChangedFiles") or []
    mixed = execution.get("taskMixedChangedFiles") or []
    fingerprints = execution.get("taskChangedFileFingerprints") or {}
    return {path: {"owned": path in owned, "mixed": path in mixed, "fingerprint": fingerprints.get(path)}
            for path in paths}


def _observe(c, task, paths, status=None):
    root = Path(task["worktree"]["path"]).resolve()
    status = status or c.git_status(root)
    if not _OID.fullmatch(str(status.get("head") or "")):
        raise _error("修复复核需要已有 HEAD 提交。")
    if c.unfinished_git_operation(root):
        raise _error("存在未完成的 Git 操作，不能复核工作区修复。")
    entries = status.get("entries")
    if not isinstance(entries, list) or not entries:
        raise _error("当前没有未提交修复，请使用已提交版本的业务复核。")
    actual_paths = []
    for entry in entries:
        # Include staged/unstaged modifications and mode changes, but never
        # reinterpret additions, deletions, renames or conflicts as simple files.
        if (not isinstance(entry, dict) or entry.get("code") not in {" M", "M ", "MM"}
                or entry.get("originalPath")):
            raise _error("工作区修复复核仅支持已有普通文件修改；未跟踪、增删、重命名或冲突需先处理。")
        actual_paths.append(entry.get("path"))
    if set(actual_paths) != set(paths) or len(actual_paths) != len(paths):
        raise _error("选择范围必须精确覆盖全部当前未提交修改；未选择的其他改动仍受保护。")
    root_git = _git(root, "rev-parse", "--show-toplevel").decode().strip()
    head = _git(root, "rev-parse", "HEAD").decode().strip()
    branch = _git(root, "branch", "--show-current").decode().strip()
    if Path(root_git).resolve() != root or head != status["head"] or branch != status.get("branch"):
        raise _error("工作区、HEAD 或分支已变化，未建立修复复核依据。")
    # Hidden index flags can conceal an unselected edit from porcelain status.
    flags = _git(root, "ls-files", "-v", "-z").split(b"\0")
    if any(row[:1].islower() or row[:1].upper() == b"S" for row in flags if row):
        raise _error("索引存在隐藏工作区变化的标记，无法确认完整修复范围。")
    specs = [":(literal)" + path for path in paths]
    tree = _git(root, "ls-tree", "-z", head, "--", *specs)
    tracked = {}
    for row in tree.split(b"\0"):
        if row:
            metadata, raw_path = row.split(b"\t", 1)
            mode, kind, _ = metadata.split()
            tracked[raw_path.decode("utf-8", errors="surrogateescape")] = (mode, kind)
    fingerprints = {}
    for path in paths:
        if tracked.get(path) not in {(b"100644", b"blob"), (b"100755", b"blob")}:
            raise _error("修复范围含 HEAD 中不存在或非普通文件的路径：" + path)
        candidate = root / path
        if any(parent.is_symlink() for parent in (candidate, *candidate.parents) if parent != root and root in parent.parents):
            raise _error("修复范围不能包含符号链接：" + path)
        before = candidate.lstat()
        if not stat.S_ISREG(before.st_mode) or candidate.resolve().parent != (root / path).parent.resolve():
            raise _error("修复范围必须是仓库内普通文件：" + path)
        content = candidate.read_bytes()
        after = candidate.lstat()
        if (before.st_mode, before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_mode, after.st_size, after.st_mtime_ns, after.st_ino):
            raise _error("读取期间修复文件变化，未采用本轮依据。")
        fingerprints[path] = hashlib.sha256(str(before.st_mode).encode("ascii") + content).hexdigest()
    # This existing verifier hashes actual working content, including mode and
    # submodule state, independently of whether the same bytes are staged.
    full_content = verification_results.source_fingerprint(root)
    final_status = c.git_status(root)
    if final_status.get("digest") != status.get("digest") or final_status.get("head") != head:
        raise _error("读取期间 Git 状态变化，未建立修复复核依据。")
    return {"kind": KIND, "taskId": task["id"], "worktree": str(root), "head": head, "branch": branch,
            "paths": paths, "fingerprints": fingerprints, "fullSourceRevision": full_content,
            "gitDigest": status["digest"]}


def capture(c, task, paths, status=None):
    """Capture explicit scope without changing ownership, results, or Git."""
    paths = _paths(paths)
    observed = _observe(c, task, paths, status)
    return {**observed, "scopeId": str(uuid.uuid4()), "ownershipBefore": _ownership(task, paths)}


def stable_basis(snapshot):
    """Review evidence follows bytes and HEAD; an index-only Stage is immaterial."""
    paths = _paths(snapshot.get("paths"))
    if snapshot.get("kind") != KIND or set(snapshot.get("fingerprints") or {}) != set(paths):
        raise _error("修复复核范围凭证无效。")
    if any(not _SHA256.fullmatch(str(value)) for value in snapshot["fingerprints"].values()):
        raise _error("修复复核文件指纹无效。")
    return {key: copy.deepcopy(snapshot[key]) for key in
            ("kind", "taskId", "worktree", "head", "branch", "paths", "fingerprints", "fullSourceRevision")}


def require_adopted(task, snapshot):
    """Require the exact explicit scope adoption, even for previously owned paths."""
    basis = stable_basis(snapshot)
    expected = {path: {"owned": True, "mixed": False, "fingerprint": snapshot["fingerprints"][path]}
                for path in snapshot["paths"]}
    receipts = (task.get("execution") or {}).get(HISTORY) or []
    adopted = any(row.get("scopeId") == snapshot.get("scopeId") and row.get("basis") == basis
                  and row.get("before") == snapshot.get("ownershipBefore") and row.get("after") == expected
                  for row in receipts if isinstance(row, dict))
    if _ownership(task, snapshot["paths"]) != expected or not adopted:
        raise _error("候选未包含本轮显式修复范围的完整采用记录。")


def _check_ownership(task, snapshot, allow_adopted):
    observed = _ownership(task, snapshot["paths"])
    if observed == snapshot.get("ownershipBefore"):
        return
    if not allow_adopted:
        raise _error("修复范围的文件归属已变化，不能复用本轮复核。")
    try:
        require_adopted(task, snapshot)
    except ValueError as exc:
        raise _error("修复范围的文件归属已变化，不能复用本轮复核。") from exc


def validate(c, task, snapshot, *, allow_adopted=False):
    """Re-observe the same scope; reject source/HEAD changes but allow staging."""
    expected = stable_basis(snapshot)
    if expected["taskId"] != task["id"] or expected["worktree"] != str(Path(task["worktree"]["path"]).resolve()):
        raise _error("修复复核凭证属于其他任务或工作区。")
    observed = _observe(c, task, expected["paths"])
    if stable_basis(observed) != expected:
        raise _error("复核期间 HEAD、分支或实际文件内容已变化，原报告不能用于当前修复。")
    _check_ownership(task, snapshot, allow_adopted)
    return observed


class _ReadOnlyGitContext:
    """Small standalone observer for maintenance candidates without a server."""
    @staticmethod
    def git_status(root):
        raw = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
        records, entries, index = raw.split(b"\0"), [], 0
        while index < len(records):
            row = records[index]
            index += 1
            if not row:
                continue
            code = row[:2].decode("ascii", errors="replace")
            item = {"code": code, "path": row[3:].decode("utf-8", errors="surrogateescape")}
            if "R" in code or "C" in code:
                item["originalPath"] = records[index].decode("utf-8", errors="surrogateescape") if index < len(records) else ""
                index += 1
            entries.append(item)
        head = _git(root, "rev-parse", "HEAD").decode().strip()
        branch = _git(root, "branch", "--show-current").decode().strip()
        diff = _git(root, "diff", "--binary", "HEAD", "--")
        # Untracked/add/delete entries are rejected before content adoption.
        digest = hashlib.sha256(raw + head.encode() + branch.encode() + diff).hexdigest()
        return {"entries": entries, "head": head, "branch": branch, "digest": digest}

    @staticmethod
    def unfinished_git_operation(root):
        for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer"):
            path = Path(_git(root, "rev-parse", "--git-path", name).decode().strip())
            if (path if path.is_absolute() else root / path).exists():
                return name
        return ""


def validate_files(task, snapshot, *, allow_adopted=False):
    """Pure-Git equivalent used by fixed maintenance assessors on a candidate."""
    return validate(_ReadOnlyGitContext, task, snapshot, allow_adopted=allow_adopted)


def adopt(task, snapshot, at):
    """Adopt only explicit reviewed paths after the caller validates a full pass.

    The caller must have run ``validate`` immediately before this atomic task
    mutation. This helper deliberately never marks checks, Review, or acceptance.
    """
    basis = stable_basis(snapshot)
    paths = basis["paths"]
    if basis["taskId"] != task["id"] or basis["worktree"] != str(Path(task["worktree"]["path"]).resolve()):
        raise _error("不能采用其他任务的修复范围。")
    if not snapshot.get("scopeId") or set(snapshot.get("ownershipBefore") or {}) != set(paths):
        raise _error("缺少修复前文件归属记录，不能采用修复范围。")
    execution = task.setdefault("execution", {})
    history = execution.get(HISTORY) or []
    prior = next((row for row in history if row.get("scopeId") == snapshot["scopeId"]), None)
    after = {path: {"owned": True, "mixed": False, "fingerprint": snapshot["fingerprints"][path]} for path in paths}
    if prior:
        if prior.get("basis") == basis and _ownership(task, paths) == after:
            return
        raise _error("修复范围已有不同采用记录，未覆盖现有归属。")
    if _ownership(task, paths) != snapshot["ownershipBefore"]:
        raise _error("复核期间文件归属已变化，未覆盖新归属。")
    owned = set(execution.get("taskChangedFiles") or [])
    mixed = set(execution.get("taskMixedChangedFiles") or [])
    fingerprints = dict(execution.get("taskChangedFileFingerprints") or {})
    owned.update(paths)
    mixed.difference_update(paths)
    fingerprints.update(snapshot["fingerprints"])
    execution["taskChangedFiles"] = sorted(owned)
    execution["taskMixedChangedFiles"] = sorted(mixed)
    execution["taskChangedFileFingerprints"] = fingerprints
    execution[HISTORY] = [*history, {"scopeId": snapshot["scopeId"], "at": at, "basis": basis,
                                   "before": copy.deepcopy(snapshot["ownershipBefore"]), "after": after}]


def prompt(snapshot):
    stable_basis(snapshot)
    unusual = [path for path, item in snapshot["ownershipBefore"].items() if item.get("mixed") or not item.get("owned")]
    return ("\n本轮是用户显式选择的未提交修复复核，当前 HEAD 只是修复起点：" + snapshot["head"]
            + "\n必须读取工作区实际字节及 git diff HEAD -- <所选路径>，不能用 git show HEAD 替代修复内容。"
            + "\n显式修复范围：" + json.dumps(snapshot["paths"], ensure_ascii=False)
            + "\n原归属为混合或不属于本任务的选定文件：" + json.dumps(unusual, ensure_ascii=False)
            + "\n这些路径仅获得本轮审查授权。必须独立核实每项修改对当前任务修复的必要性，"
            "并核对整个所选文件差异是否混入其他未授权修改；无法证明或发现无关变化时提出 finding。"
            "不能因为用户选中了文件就报告通过。仅所有业务检查和本轮独立 Review 通过后，"
            "服务端才会采用本轮受审字节的文件归属；本操作不 Stage、Commit、确认人工提交或完成运行验收。\n")
