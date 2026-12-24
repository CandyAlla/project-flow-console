"""Read-only fingerprints of dependencies explicitly approved in task rules.

This module never infers a smaller scope from a model's execution report. A
complete declaration is an approved assertion about coverage, not proof that a
check ran. Unreadable or unsafe inputs are unknown evidence, never a pass.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
from typing import Any, Callable

MAX_FILES = 10000
MAX_BYTES = 128 * 1024 * 1024


class _ManifestLimit(ValueError):
    """A union may be too large even if each individual scope fits."""


def normalize_paths(value: Any) -> list[str]:
    if not isinstance(value, list) or not value or len(value) > 128:
        raise ValueError("检查输入必须是非空且至多 128 项的仓库相对路径。")
    result = []
    for path in value:
        if (not isinstance(path, str) or not path or path != path.strip()
                or len(path) > 1024 or "\\" in path or any(ord(char) < 32 for char in path)
                or any(char in path for char in "*?[]") or path.startswith("/")):
            raise ValueError("检查输入路径必须是明确的仓库相对文件或目录，不允许通配符。")
        parts = path.split("/")
        if any(part in {"", ".", "..", ".git"} for part in parts) or PurePosixPath(path).is_absolute():
            raise ValueError("检查输入路径不得越出仓库或包含 Git 元数据。")
        result.append(path)
    if len(result) != len(set(result)):
        raise ValueError("检查输入路径不得重复。")
    return sorted(result)


def normalize_report_paths(value: Any, *, field: str,
                           path_kind: Callable[[str], str]) -> list[str]:
    """Canonicalize directory spelling only at new-report ingestion.

    Stored declarations and their digests deliberately keep normalize_paths'
    original strict contract. Missing paths remain valid future dependencies.
    """
    if not isinstance(value, list) or not value or len(value) > 128:
        raise ValueError(f"{field}={value!r}：检查输入必须是非空且至多 128 项的仓库相对路径。")
    seen, result = set(), set()
    for index, original in enumerate(value):
        location = f"{field}[{index}]={original!r}"
        try:
            trailing = isinstance(original, str) and original.endswith("/")
            path = original[:-1] if trailing else original
            # Removing exactly one slash never repairs //, traversal or .git.
            normalize_paths([path])
            if original in seen:
                raise ValueError("检查输入路径不得重复。")
            seen.add(original)
            if trailing and path_kind(path) not in {"directory", "missing"}:
                raise ValueError("路径以 / 结尾，但对应基线中的对象不是目录；不能把文件或符号链接改写为目录。")
            result.add(path)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f"{location}：{exc}") from exc
    return sorted(result)


def report_path_kind(repository: str | Path, revision: str | None = None) -> Callable[[str], str]:
    """Build a cached, metadata-only type lookup against the specified baseline."""
    root = Path(repository)
    commit = None
    kinds: dict[str, str] = {}

    def lookup(path: str) -> str:
        nonlocal commit
        normalize_paths([path])
        if revision is not None:
            if commit is None:
                if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision):
                    raise ValueError("目录类型核实必须使用完整的固定 Git 提交号。")
                commit = _git(root, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}").strip().decode("ascii")
            parts = path.split("/")
            for index in range(len(parts)):
                prefix = "/".join(parts[:index + 1])
                if prefix not in kinds:
                    output = _git(root, "ls-tree", "-z", "--full-tree", commit, "--", prefix)
                    kind = "missing"
                    for record in output.split(b"\0"):
                        if not record:
                            continue
                        metadata, raw_path = record.split(b"\t", 1)
                        if os.fsdecode(raw_path) != prefix:
                            continue
                        mode, object_kind, _ = metadata.decode("ascii").split()
                        kind = ("directory" if object_kind == "tree" else "submodule" if object_kind == "commit"
                                else "symlink" if mode == "120000" else "file")
                    kinds[prefix] = kind
                if kinds[prefix] == "submodule":
                    if index == len(parts) - 1:
                        return "directory"
                    raise ValueError("无法用父仓库提交确认子模块内部路径的目录类型。")
                if kinds[prefix] != "directory":
                    return kinds[prefix]
            return "directory"
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            parts = path.split("/")
            for index, part in enumerate(parts):
                try:
                    info = os.stat(part, dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError:
                    return "missing"
                if stat.S_ISLNK(info.st_mode):
                    return "symlink"
                if not stat.S_ISDIR(info.st_mode):
                    return "file"
                if index < len(parts) - 1:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                    os.close(directory)
                    directory = child
            return "directory"
        finally:
            os.close(directory)

    return lookup


def identity(check_id: str, scope: str) -> str:
    return hashlib.sha256(json.dumps([check_id, scope], ensure_ascii=False).encode()).hexdigest()


def declaration(binding: Any) -> list[str] | None:
    inputs = binding.get("input_dependencies") if isinstance(binding, dict) else None
    if not isinstance(inputs, dict) or inputs.get("complete") is not True:
        return None
    return normalize_paths(inputs.get("paths"))


def reviewed_paths(check: dict, review: dict) -> list[str] | None:
    """Cross-check a new local check's inventory before its Plan may narrow freshness."""
    roles = ("checker_paths", "config_paths", "business_paths", "consumer_paths")
    if set(review) != set(roles) or not review["checker_paths"] or not review["business_paths"]:
        return None
    traced = {path for role in roles for path in (normalize_paths(review[role]) if review[role] else [])}
    if len(traced) > 128:
        return None
    declared = check.get("input_dependencies")
    paths = normalize_paths(declared["paths"]) if declared is not None else sorted(traced)
    required = traced | set((check.get("historical_sources") or {}).get("paths", []))
    # Check the inventory against paths independently named by the actual
    # check, not just the repeated list. Only use explicit relative file refs;
    # uncertainty may widen freshness but can never narrow it.
    criteria = check["scope"] + "\n" + check["pass_criteria"]
    quoted_path = r"`([\w.-]+/(?:[\w. -]+/)*[\w. -]+\.[\w-]+)(?::\d+)?`"
    required.update(re.findall(quoted_path, criteria))
    unquoted = re.sub(quoted_path, "", criteria)
    required.update(re.findall(r"(?<![A-Za-z0-9_./:-])(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+\.[A-Za-z0-9_]+", unquoted))
    # A declared directory covers its descendants. A single file that happens
    # to share a prefix with another path does not cover it.
    if not all(any(path == root or path.startswith(root + "/") for root in paths) for path in required):
        return None
    return paths


def declaration_digest(paths: list[str]) -> str:
    return hashlib.sha256(json.dumps(normalize_paths(paths), ensure_ascii=False).encode()).hexdigest()


def _git(root: Path, *args: str, data: bytes | None = None) -> bytes:
    result = subprocess.run(["git", "--no-replace-objects", "--no-optional-locks", "--literal-pathspecs", "-c", "core.fsmonitor=false", *args],
                            cwd=root, input=data, capture_output=True, check=False, timeout=30)
    if result.returncode:
        raise ValueError("无法只读核对检查依赖的 Git 内容。")
    return result.stdout


def _root(worktree: str | Path) -> Path:
    root = Path(worktree).resolve(strict=True)
    actual = Path(os.fsdecode(_git(root, "rev-parse", "--show-toplevel").rstrip(b"\n"))).resolve()
    if actual != root:
        raise ValueError("检查依赖必须以 Git 工作目录根目录为依据。")
    return root


def _working_manifest(root: Path, paths: list[str]) -> dict[str, tuple[str, str]]:
    entries: dict[str, tuple[str, str]] = {}
    observations = {}
    total_bytes = 0

    def signature(info):
        return (info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    def file_digest(relative: str, expected) -> str:
        # Walk from an anchored directory FD. A concurrent symlink replacement
        # must fail instead of opening a file outside the approved worktree.
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            parts = relative.split("/")
            for part in parts[:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                os.close(directory)
                directory = child
            descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
            with os.fdopen(descriptor, "rb") as stream:
                if signature(os.fstat(stream.fileno())) != expected:
                    raise ValueError("核对期间检查输入被替换，请重新核对。")
                digest = hashlib.sha256()
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
                if signature(os.fstat(stream.fileno())) != expected:
                    raise ValueError("核对期间检查输入被修改，请重新核对。")
                return digest.hexdigest()
        finally:
            os.close(directory)

    def visit(relative: str):
        nonlocal total_bytes
        if relative in entries:
            return
        candidate = root / relative
        # Reject every symlink, including a parent: following one would silently
        # broaden or escape the approved dependency set.
        for parent in candidate.relative_to(root).parents:
            if parent != Path(".") and (root / parent).is_symlink():
                raise ValueError("检查依赖含符号链接，不能确认输入范围：" + relative)
        try:
            before = candidate.lstat()
        except FileNotFoundError:
            entries[relative] = ("missing", "")
            observations[relative] = None
            return
        if stat.S_ISLNK(before.st_mode):
            raise ValueError("检查依赖含符号链接，不能确认输入范围：" + relative)
        observations[relative] = signature(before)
        if len(entries) >= MAX_FILES:
            raise _ManifestLimit("检查依赖文件过多，无法确认当前内容。")
        if stat.S_ISDIR(before.st_mode):
            if (candidate / ".git").exists():
                raise ValueError("检查依赖包含嵌套仓库或子模块，需单独核对。")
            entries[relative] = ("040000", "")
            for child in sorted(candidate.iterdir(), key=lambda item: item.name):
                if child.name == ".git":
                    raise ValueError("检查依赖不得包含 Git 元数据。")
                visit(child.relative_to(root).as_posix())
        elif stat.S_ISREG(before.st_mode):
            total_bytes += before.st_size
            if total_bytes > MAX_BYTES:
                raise _ManifestLimit("检查依赖内容过大，无法确认当前内容。")
            entries[relative] = ("100755" if before.st_mode & 0o111 else "100644",
                                 file_digest(relative, signature(before)))
        else:
            raise ValueError("检查依赖不是普通文件或目录：" + relative)

    for path in paths:
        visit(path)
    for relative, before in observations.items():
        try:
            after = signature((root / relative).lstat())
        except FileNotFoundError:
            after = None
        if before != after:
            raise ValueError("核对期间检查依赖发生变化，请重新核对。")
    return entries


def _revision_manifest(root: Path, paths: list[str], revision: str) -> dict[str, tuple[str, str]]:
    if not isinstance(revision, str) or not revision or "\x00" in revision:
        raise ValueError("检查基线提交无效。")
    commit = _git(root, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}").strip().decode("ascii")
    output = _git(root, "ls-tree", "-r", "-t", "-z", "--full-tree", commit, "--", *paths)
    entries: dict[str, tuple[str, str]] = {}
    blobs = {}
    for record in output.split(b"\0"):
        if not record:
            continue
        metadata, raw_path = record.split(b"\t", 1)
        mode, kind, object_id = metadata.decode("ascii").split()
        path = os.fsdecode(raw_path)
        # ls-tree -t also emits ancestors of explicitly named files. Match
        # the working manifest, which observes only declared inputs and their
        # descendants.
        if not any(path == value or path.startswith(value + "/") for value in paths):
            continue
        if len(entries) + len(blobs) >= MAX_FILES:
            raise ValueError("检查依赖文件过多，无法确认基线内容。")
        if kind == "tree":
            entries[path] = ("040000", "")
        elif kind == "blob" and mode in {"100644", "100755"}:
            blobs[path] = (mode, object_id)
        else:
            raise ValueError("基线检查依赖含符号链接或子模块，需单独核对。")
    if blobs:
        object_ids = sorted({item[1] for item in blobs.values()})
        requests = ("\n".join(object_ids) + "\n").encode("ascii")
        sizes = {}
        for line in _git(root, "cat-file", "--batch-check", data=requests).decode("ascii").splitlines():
            object_id, kind, size = line.split()
            if kind != "blob":
                raise ValueError("基线依赖对象类型无效。")
            sizes[object_id] = int(size)
        if set(sizes) != set(object_ids) or sum(sizes[item[1]] for item in blobs.values()) > MAX_BYTES:
            raise ValueError("检查依赖内容过大或缺失，无法确认基线内容。")
        payload = _git(root, "cat-file", "--batch", data=requests)
        offset, digests = 0, {}
        for expected in object_ids:
            end = payload.find(b"\n", offset)
            if end < 0:
                raise ValueError("无法读取完整基线依赖。")
            header = payload[offset:end].decode("ascii").split()
            if header != [expected, "blob", str(sizes[expected])]:
                raise ValueError("基线依赖对象不匹配。")
            offset = end + 1
            end = offset + sizes[expected]
            if end >= len(payload) or payload[end:end + 1] != b"\n":
                raise ValueError("基线依赖对象内容不完整。")
            digests[expected] = hashlib.sha256(payload[offset:end]).hexdigest()
            offset = end + 1
        if offset != len(payload):
            raise ValueError("基线依赖对象存在未识别内容。")
        entries.update({path: (mode, digests[object_id]) for path, (mode, object_id) in blobs.items()})
    for path in paths:
        entries.setdefault(path, ("missing", ""))
    return entries


def manifest(worktree: str | Path, input_paths: Any, revision: str | None = None) -> dict[str, tuple[str, str]]:
    """Observe declared paths, including ignored/untracked and missing inputs.

    A commit observation reads Git objects without checkout or index writes.
    Unsafe, huge, concurrently changing or unreadable input raises ValueError.
    """
    paths = normalize_paths(input_paths)
    try:
        root = _root(worktree)
        if revision is not None:
            return _revision_manifest(root, paths, revision)
        before = _working_manifest(root, paths)
        # Detect directory membership changes and replacements across traversal,
        # including ignored additions that Git status does not report.
        if before != _working_manifest(root, paths):
            raise ValueError("核对期间检查依赖发生变化，请重新核对。")
        return before
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("检查依赖不可读取，不能沿用旧通过证据。") from exc


def fingerprint(worktree: str | Path, input_paths: Any, revision: str | None = None) -> str:
    return _manifest_digest(normalize_paths(input_paths), manifest(worktree, input_paths, revision))


def _manifest_digest(paths, entries):
    payload = {"paths": paths, "entries": entries}
    return "dependencies-v1:" + hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def observe(task: dict, worktree: str | Path, *, checkpoint=False) -> dict[str, dict]:
    """Return runner-owned observations for exact approved checks only."""
    import task_rules
    rules = task_rules.ReadSnapshot(task)
    if rules.binding_errors():
        return {}
    observations = {}
    by_paths = {}
    grouped = {}
    for check in (task.get("ruleContract") or {}).get("checks", []):
        binding = rules.check_binding(check.get("check_id"), check.get("scope"))
        paths = declaration(binding)
        if not paths:
            continue
        value = {"rule_contract_digest": binding["rule_contract_digest"],
                 "input_paths_digest": declaration_digest(paths)}
        observations[identity(check["check_id"], check["scope"])] = value
        if checkpoint:
            grouped.setdefault(tuple(paths), []).append(value)
            continue
        try:
            key = tuple(paths)
            if key not in by_paths:
                by_paths[key] = fingerprint(worktree, paths)
            value["dependency_revision"] = by_paths[key]
        except ValueError as exc:
            value["error"] = str(exc)
    if grouped:
        _checkpoint_revisions(grouped, worktree)
    return observations


def _checkpoint_revisions(grouped, worktree):
    # Only checkpoint sampling shares a traversal. Never share between two
    # command edges, or between a checkpoint and an approval/verification gate.
    # A parent scope cannot authorize a child's independently invalid gitlink.
    combined = None
    if len(grouped) > 1:
        union = sorted({path for paths in grouped for path in paths})
        if len(union) <= 128:
            try:
                candidate = manifest(worktree, union)
                if all(mode != "160000" for mode, _ in candidate.values()):
                    combined = candidate
            except _ManifestLimit:
                pass  # Preserve the original per-scope limits.
            except ValueError as exc:
                # An observed race must not disappear via a second, later read.
                # No partial observation is usable at a command boundary.
                for values in grouped.values():
                    for value in values:
                        value["error"] = str(exc)
                return
    for paths, values in grouped.items():
        try:
            if combined is None:
                revision = fingerprint(worktree, list(paths))
            else:
                prefixes = tuple(p + "/" for p in paths)
                subset = {name: entry for name, entry in combined.items()
                          if name in paths or entry[0] != "missing" and name.startswith(prefixes)}
                revision = _manifest_digest(sorted(paths), subset)
            for value in values:
                value["dependency_revision"] = revision
        except ValueError as exc:
            for value in values:
                value["error"] = str(exc)
