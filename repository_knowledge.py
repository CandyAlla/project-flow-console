"""Project experience stored as reviewable Markdown in the current Git checkout.

Retention writes files only. Publication is a separate, content-bound decision;
Git sharing is an observation of existing remote-tracking refs, never a push.
"""

from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


KIND = "devconductor-project-knowledge"
SCHEMA_VERSION = 1
DIRECTORY = Path("Doc/knowledge")
MAX_ENTRY_BYTES = 256 * 1024
MAX_MANIFEST_BYTES = 8192
MAX_ENTRIES = 1000
TYPES = {"fact", "decision", "runbook", "pitfall", "acceptance", "skill", "automation"}
SOURCE_LIMITS = {"projectKey": 512, "repositoryUrl": 1200, "projectName": 240,
                 "taskId": 160, "taskTitle": 240, "generatedAt": 80, "commitId": 160}
SEMANTIC_FIELDS = ("type", "title", "scope", "content", "appliesTo", "nonScope",
                   "evidence", "suggestedTarget", "novelty")


class RepositoryKnowledgeError(ValueError):
    """The repository knowledge store is invalid or a concurrent edit was found."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json(value: Any) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                          separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise RepositoryKnowledgeError("经验包含无效 JSON 数据。") from exc


def _hash(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _text(value: Any, label: str, limit: int, required: bool = False) -> str:
    if not isinstance(value, str) or "\x00" in value or any(0xD800 <= ord(c) <= 0xDFFF for c in value):
        raise RepositoryKnowledgeError(f"{label} 必须为有效文本。")
    value = value.strip()
    if len(value) > limit or (required and not value):
        raise RepositoryKnowledgeError(f"{label} 为空或超过长度限制。")
    return value


def _id(value: str) -> str:
    value = value[5:] if isinstance(value, str) and value.startswith("repo:") else value
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise RepositoryKnowledgeError("仓库经验 ID 无效。")
    return value


def _root(root: str | Path) -> Path:
    path = Path(root).expanduser()
    if path.is_symlink() or not path.is_dir():
        raise RepositoryKnowledgeError("经验工作目录不存在或是符号链接。")
    return path.resolve()


def _path(root: Path, relative: Path) -> Path:
    if relative.is_absolute() or ".." in relative.parts:
        raise RepositoryKnowledgeError("经验路径越出仓库。")
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise RepositoryKnowledgeError("经验目录或文件不能是符号链接。")
    if not current.resolve(strict=False).is_relative_to(root):
        raise RepositoryKnowledgeError("经验路径越出仓库。")
    return current


def _bytes(path: Path, maximum: int) -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
                raise RepositoryKnowledgeError("经验文件不是普通文件或超过大小限制。")
            value = stream.read(maximum + 1)
            if len(value) > maximum:
                raise RepositoryKnowledgeError("经验文件超过大小限制。")
            return value
    except OSError as exc:
        raise RepositoryKnowledgeError(f"无法安全读取经验文件：{path.name}。") from exc


def _object(data: str) -> dict[str, Any]:
    def pairs(values: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in values:
            if key in result:
                raise RepositoryKnowledgeError("经验 JSON 包含重复字段。")
            result[key] = value
        return result
    try:
        value = json.loads(data, object_pairs_hook=pairs,
                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non-finite")))
    except (ValueError, RecursionError) as exc:
        raise RepositoryKnowledgeError("经验 JSON 已损坏。") from exc
    if not isinstance(value, dict):
        raise RepositoryKnowledgeError("经验元信息必须为 JSON 对象。")
    return value


def _manifest(root: Path, project_key: str = "", *, missing_ok: bool = False) -> dict[str, Any] | None:
    path = _path(root, DIRECTORY / "manifest.json")
    if not path.exists() and missing_ok:
        return None
    return _parse_manifest(_bytes(path, MAX_MANIFEST_BYTES), project_key)


def _parse_manifest(data: bytes, project_key: str = "") -> dict[str, Any]:
    try:
        value = _object(data.decode("utf-8"))
    except UnicodeError as exc:
        raise RepositoryKnowledgeError("经验 manifest 不是有效 UTF-8。") from exc
    if value.get("kind") != KIND or type(value.get("schemaVersion")) is not int or value["schemaVersion"] != SCHEMA_VERSION:
        raise RepositoryKnowledgeError("经验 manifest 类型或版本不受支持。")
    key = _text(value.get("projectKey"), "projectKey", 512, True)
    if project_key and key != project_key:
        raise RepositoryKnowledgeError("经验 manifest 与当前 Git 项目身份不一致。")
    return value


def _strings(value: Any, label: str) -> list[str]:
    if not isinstance(value, list) or len(value) > 12:
        raise RepositoryKnowledgeError(f"{label} 必须为最多 12 项的数组。")
    return [_text(item, label, 800, True) for item in value]


def _semantic(value: dict[str, Any]) -> dict[str, Any]:
    if value.get("scope") != "project":
        raise RepositoryKnowledgeError("只有当前项目专属经验可以保留到项目仓库。")
    kind = _text(value.get("type"), "type", 40, True)
    if kind not in TYPES:
        raise RepositoryKnowledgeError("经验类型不受支持。")
    content = value.get("content")
    if not isinstance(content, str) or not content.strip() or "\x00" in content:
        raise RepositoryKnowledgeError("经验 Markdown 正文不能为空或包含无效字符。")
    content = content.replace("\r\n", "\n").strip("\n")
    try:
        content_size = len(content.encode("utf-8"))
    except UnicodeError as exc:
        raise RepositoryKnowledgeError("经验 Markdown 正文包含无效字符。") from exc
    if content_size > MAX_ENTRY_BYTES // 2:
        raise RepositoryKnowledgeError("经验 Markdown 正文超过大小限制。")
    evidence = value.get("evidence", [])
    if not isinstance(evidence, list) or len(evidence) > 8:
        raise RepositoryKnowledgeError("evidence 必须为最多 8 项的数组。")
    checked = []
    for entry in evidence:
        if (not isinstance(entry, dict) or not isinstance(entry.get("source"), str)
                or entry["source"] not in {"commit", "file", "test", "review", "manual"}):
            raise RepositoryKnowledgeError("经验直接证据格式无效。")
        checked.append({"source": entry["source"], "reference": _text(entry.get("reference"), "evidence.reference", 1200, True),
                        "detail": _text(entry.get("detail", ""), "evidence.detail", 1600)})
    return {"type": kind, "title": _text(value.get("title"), "title", 240, True), "scope": "project", "content": content,
            "appliesTo": _strings(value.get("appliesTo", []), "appliesTo"), "nonScope": _strings(value.get("nonScope", []), "nonScope"),
            "evidence": checked, "suggestedTarget": _text(value.get("suggestedTarget", ""), "suggestedTarget", 1200),
            "novelty": _text(value.get("novelty", ""), "novelty", 1600)}


def _source(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        raise RepositoryKnowledgeError("经验来源必须为对象。")
    return {key: _text(value.get(key, ""), f"source.{key}", limit) for key, limit in SOURCE_LIMITS.items()}


def _parse(data: bytes, project_key: str) -> dict[str, Any]:
    try:
        text = data.decode("utf-8").replace("\r\n", "\n")
    except UnicodeError as exc:
        raise RepositoryKnowledgeError("经验文件不是有效 UTF-8。") from exc
    if not text.startswith("---\n") or "\n---\n" not in text[4:]:
        raise RepositoryKnowledgeError("经验文件缺少 JSON frontmatter 与 Markdown 正文。")
    metadata, content = text[4:].split("\n---\n", 1)
    value = _object(metadata)
    if "content" in value:
        raise RepositoryKnowledgeError("正文必须仅保存在 Markdown 中，元信息不能重复保存 content。")
    if type(value.get("schemaVersion")) is not int or value["schemaVersion"] != SCHEMA_VERSION:
        raise RepositoryKnowledgeError("经验条目版本不受支持。")
    stored_id = _id(value.get("id"))
    if value.get("projectKey") != project_key:
        raise RepositoryKnowledgeError("经验文件项目身份不一致。")
    if not isinstance(value.get("status"), str) or value["status"] not in {"approved", "ignored"}:
        raise RepositoryKnowledgeError("仓库经验审核状态无效。")
    source_entry_id = _text(value.get("sourceEntryId"), "sourceEntryId", 512, True)
    if _hash(_json([project_key, source_entry_id])) != stored_id:
        raise RepositoryKnowledgeError("经验 ID 与原始来源不一致。")
    publication_hash = value.get("publishedContentHash", "")
    if not isinstance(publication_hash, str) or (publication_hash and not re.fullmatch(r"[0-9a-f]{64}", publication_hash)):
        raise RepositoryKnowledgeError("经验发布版本摘要无效。")
    if publication_hash and value["status"] != "approved":
        raise RepositoryKnowledgeError("已忽略经验不能保留发布标记。")
    result = {**value, **_semantic({**value, "content": content}), "source": _source(value.get("source", {}))}
    for field in ("retainedAt", "reviewedAt", "publishedAt", "unpublishedAt"):
        result[field] = _text(value.get(field, ""), field, 80)
    result["publishedContentHash"] = publication_hash
    return result


def _encode(value: dict[str, Any]) -> bytes:
    metadata = {key: item for key, item in value.items() if key != "content"}
    data = ("---\n" + json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
            + "\n---\n\n" + value["content"] + "\n").encode("utf-8")
    if len(data) > MAX_ENTRY_BYTES:
        raise RepositoryKnowledgeError("经验文件超过大小限制。")
    return data


def _git(root: Path, *args: str, data: bytes | None = None) -> bytes | None:
    try:
        result = subprocess.run(["git", "--literal-pathspecs", "-c", "core.fsmonitor=false", "-C", str(root), *args], input=data,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5,
                                env={**{key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
                                     "GIT_OPTIONAL_LOCKS": "0"}, check=False)
        return result.stdout if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _git_context(root: Path, *, include_refs: bool = True) -> dict[str, Any]:
    head = _git(root, "rev-parse", "--verify", "HEAD")
    branch = _git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    refs = _git(root, "for-each-ref", "--format=%(refname)", "refs/remotes/") if include_refs else b""
    return {"head": (head or b"").decode("utf-8", errors="replace").strip(),
            "branch": (branch or b"").decode("utf-8", errors="replace").strip(),
            "refs": [ref for ref in (refs or b"").decode("utf-8", errors="replace").splitlines() if not ref.endswith("/HEAD")]}


def _tree_blob(root: Path, revision: str, path: str) -> bytes | None:
    result = _git(root, "ls-tree", "-z", revision, "--", path)
    if not result:
        return None
    rows = result.rstrip(b"\0").split(b"\0")
    for row in rows:
        metadata, _, name = row.partition(b"\t")
        fields = metadata.split()
        if name == path.encode() and len(fields) == 3 and fields[1] == b"blob":
            return fields[2]
    return None


def _git_state(root: Path, path: str, data: bytes, context: dict[str, Any]) -> dict[str, Any]:
    status = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", path)
    if status is None:
        return {"state": "unknown", "detail": "无法读取当前 Git 状态，尚未确认是否提交或共享。"}
    if status.startswith(b"??"):
        return {"state": "untracked", "detail": "仅写入当前工作目录，尚未加入 Git 提交。"}
    if status:
        return {"state": "modified", "detail": "当前经验有未提交或已暂存的修改，尚不能视为当前版本已共享。"}
    blob = _git(root, "hash-object", "--stdin", data=data)
    blob = blob.strip() if blob else None
    if not blob or not context["head"] or _tree_blob(root, context["head"], path) != blob:
        return {"state": "unknown", "detail": "未确认当前文件与本地提交内容一致。"}
    for ref in context["refs"]:
        if _tree_blob(root, ref, path) == blob:
            return {"state": "shared", "detail": f"本地已知远端跟踪引用 {ref} 包含相同路径和内容；未联网核实远端最新状态。", "remoteRef": ref}
    return {"state": "committed", "detail": "当前版本已在本地提交；现有远端跟踪引用尚未证明已共享。"}


def _view(root: Path, relative: Path, value: dict[str, Any], data: bytes, context: dict[str, Any] | None) -> dict[str, Any]:
    content_hash = _hash(_json({field: value[field] for field in SEMANTIC_FIELDS}))
    published_hash = value["publishedContentHash"]
    publication = "unpublished" if not published_hash else "published" if published_hash == content_hash else "stale"
    return {**copy.deepcopy(value), "entryId": "repo:" + value["id"], "origin": "repository", "generatedAt": value["retainedAt"],
            "repository": {"path": relative.as_posix(), "worktree": str(root), "branch": (context or {}).get("branch", ""),
                           "head": (context or {}).get("head", ""), "fileHash": _hash(data), "contentHash": content_hash,
                           "retention": "retained", "publication": publication,
                           "git": _git_state(root, relative.as_posix(), data, context) if context is not None else
                           {"state": "unknown", "detail": "本次未检查 Git 提交与共享状态。"}}}


def enabled(root: str | Path) -> bool:
    return _manifest(_root(root), missing_ok=True) is not None


def _entries(root: Path, project_key: str) -> list[tuple[Path, dict[str, Any], bytes]]:
    """Resolve identity from metadata, allowing readable and legacy filenames."""
    directory = _path(root, DIRECTORY / "entries")
    if not directory.exists():
        return []
    if not directory.is_dir():
        raise RepositoryKnowledgeError("经验 entries 不是目录。")
    paths = sorted(directory.iterdir())
    if len(paths) > MAX_ENTRIES:
        raise RepositoryKnowledgeError("经验条目数量超过限制。")
    result = []
    seen = set()
    for path in paths:
        if path.is_symlink():
            raise RepositoryKnowledgeError("经验条目不能是符号链接。")
        if path.suffix != ".md":
            continue
        data = _bytes(_path(root, path.relative_to(root)), MAX_ENTRY_BYTES)
        value = _parse(data, project_key)
        if value["id"] in seen:
            raise RepositoryKnowledgeError("多个经验文件包含相同 ID，请保留一个明确版本后再操作。")
        seen.add(value["id"])
        result.append((path.relative_to(root), value, data))
    return result


def _entry(root: Path, entry_id: str, project_key: str) -> tuple[Path, dict[str, Any], bytes]:
    for row in _entries(root, project_key):
        if row[1]["id"] == entry_id:
            return row
    raise RepositoryKnowledgeError("未找到该仓库经验文件；可能已删除，请刷新后再操作。")


def _new_entry_path(root: Path, title: str, entry_id: str) -> Path:
    # Keep Chinese titles readable; sanitize Windows separators/reserved names
    # as well as Unicode controls and cap bytes for portable filesystem names.
    title = unicodedata.normalize("NFC", title)
    title = "".join("-" if unicodedata.category(c).startswith("C") else c for c in title)
    title = re.sub(r'[<>:"/\\|?*\s]+', "-", title).strip(" .-")
    while len(title.encode("utf-8")) > 160:
        title = title[:-1]
    title = title.rstrip(" .-") or "项目经验"
    if re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", title):
        title = "经验-" + title
    directory = _path(root, DIRECTORY / "entries")
    occupied = {unicodedata.normalize("NFC", path.name).casefold() for path in directory.iterdir()}
    # The short suffix is only needed for a same-title entry from another source.
    for stem in (title, f"{title}-{entry_id[:8]}", f"{title}-{entry_id}"):
        name = stem + ".md"
        if name.casefold() not in occupied:
            return DIRECTORY / "entries" / name
    raise RepositoryKnowledgeError("经验文件名冲突，未覆盖现有文件。")


def scan(root: str | Path, project_key: str = "", include_git: bool = True) -> list[dict[str, Any]]:
    root = _root(root)
    manifest = _manifest(root, project_key, missing_ok=True)
    if manifest is None:
        return []
    context = _git_context(root) if include_git else None
    return [_view(root, relative, value, data, context)
            for relative, value, data in _entries(root, manifest["projectKey"])]


def read(root: str | Path, entry_id: str, project_key: str = "") -> dict[str, Any]:
    root, entry_id = _root(root), _id(entry_id)
    manifest = _manifest(root, project_key)
    relative, value, data = _entry(root, entry_id, manifest["projectKey"])
    return _view(root, relative, value, data, _git_context(root))


def _commit_tree_rows(root: Path, tree: str, name: str | None = None) -> list[tuple[bytes, bytes, str, bytes]]:
    args = ["ls-tree", "-z", tree]
    if name is not None:
        args.extend(["--", name])
    output = _git(root, *args)
    if output is None:
        raise RepositoryKnowledgeError("无法读取固定提交的经验目录。")
    rows = []
    seen = set()
    for row in output.rstrip(b"\0").split(b"\0") if output else []:
        metadata, separator, filename = row.partition(b"\t")
        fields = metadata.split()
        if not separator or len(fields) != 3 or filename in seen or not re.fullmatch(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})", fields[2]):
            raise RepositoryKnowledgeError("固定提交的经验目录格式无效。")
        seen.add(filename)
        rows.append((fields[0], fields[1], fields[2].decode("ascii"), filename))
    return rows


def _commit_child(root: Path, tree: str, name: str, *, directory: bool = False) -> str | None:
    rows = _commit_tree_rows(root, tree, name)
    if not rows:
        return None
    if len(rows) != 1 or rows[0][3] != name.encode("utf-8"):
        raise RepositoryKnowledgeError("固定提交的经验路径不明确。")
    mode, kind, oid, _ = rows[0]
    if directory:
        valid = mode == b"040000" and kind == b"tree"
    else:
        valid = mode in {b"100644", b"100755"} and kind == b"blob"
    if not valid:
        raise RepositoryKnowledgeError("固定提交的经验目录或文件不能是符号链接或特殊文件。")
    return oid


def _commit_blob(root: Path, oid: str, maximum: int) -> bytes:
    size = _git(root, "cat-file", "-s", oid)
    if size is None or not size.strip().isdigit() or int(size) > maximum:
        raise RepositoryKnowledgeError("固定提交的经验文件无法读取或超过大小限制。")
    data = _git(root, "cat-file", "blob", oid)
    if data is None or len(data) != int(size) or len(data) > maximum:
        raise RepositoryKnowledgeError("固定提交的经验文件无法完整读取。")
    return data


def _knowledge_tree_at_commit(root: Path, commit: str) -> str | None:
    if not isinstance(commit, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", commit):
        raise RepositoryKnowledgeError("经验读取需要完整的固定提交编号。")
    resolved = _git(root, "rev-parse", "--verify", "--end-of-options", f"{commit}^{{commit}}")
    if resolved is None or resolved.strip() != commit.encode("ascii"):
        raise RepositoryKnowledgeError("无法读取指定的经验提交。")
    tree = commit
    for part in DIRECTORY.parts:
        tree = _commit_child(root, tree, part, directory=True)
        if tree is None:
            return None
    return tree


def enabled_at_commit(root: str | Path, commit: str) -> bool:
    """Discover the selected manifest; parsing remains the reader's responsibility."""
    root = _root(root)
    tree = _knowledge_tree_at_commit(root, commit)
    return tree is not None and _commit_child(root, tree, "manifest.json") is not None


def scan_at_commit(root: str | Path, commit: str, project_key: str = "") -> list[dict[str, Any]]:
    """Read a pinned Git tree without checking it out or changing any files."""
    root = _root(root)
    tree = _knowledge_tree_at_commit(root, commit)
    if tree is None:
        return []
    manifest_oid = _commit_child(root, tree, "manifest.json")
    if manifest_oid is None:
        return []
    manifest = _parse_manifest(_commit_blob(root, manifest_oid, MAX_MANIFEST_BYTES), project_key)
    entries = _commit_child(root, tree, "entries", directory=True)
    if entries is None:
        return []
    rows = _commit_tree_rows(root, entries)
    if len(rows) > MAX_ENTRIES:
        raise RepositoryKnowledgeError("经验条目数量超过限制。")
    result, seen = [], set()
    for mode, kind, oid, filename in rows:
        if mode == b"120000":
            raise RepositoryKnowledgeError("经验条目不能是符号链接。")
        if not filename.endswith(b".md"):
            continue
        if mode not in {b"100644", b"100755"} or kind != b"blob":
            raise RepositoryKnowledgeError("经验条目不是普通文件。")
        try:
            relative = DIRECTORY / "entries" / filename.decode("utf-8")
        except UnicodeError as exc:
            raise RepositoryKnowledgeError("经验文件名不是有效 UTF-8。") from exc
        if b"/" in filename or filename in {b".", b".."}:
            raise RepositoryKnowledgeError("经验路径越出仓库。")
        data = _commit_blob(root, oid, MAX_ENTRY_BYTES)
        value = _parse(data, manifest["projectKey"])
        if value["id"] in seen:
            raise RepositoryKnowledgeError("多个经验文件包含相同 ID，请保留一个明确版本后再操作。")
        seen.add(value["id"])
        item = _view(root, relative, value, data, None)
        item["repository"].update(head=commit, commit=commit, revision=commit, readOnly=True,
                                  git={"state": "committed", "detail": "从任务固定提交读取；未检查远端共享状态。"})
        result.append(item)
    return result


def read_at_commit(root: str | Path, commit: str, entry_id: str, project_key: str = "") -> dict[str, Any]:
    entry_id = _id(entry_id)
    for item in scan_at_commit(root, commit, project_key):
        if item["id"] == entry_id:
            return item
    raise RepositoryKnowledgeError("固定提交中未找到该仓库经验文件。")


def _mkdir(root: Path, relative: Path) -> Path:
    path = root
    for part in relative.parts:
        path = path / part
        _path(root, path.relative_to(root))
        try:
            path.mkdir(exist_ok=True)
        except OSError as exc:
            raise RepositoryKnowledgeError("无法创建仓库经验目录。") from exc
        if not path.is_dir() or path.is_symlink():
            raise RepositoryKnowledgeError("经验路径不是安全目录。")
    return path


@contextmanager
def _locked(root: Path, project_key: str):
    path = _path(root, DIRECTORY / "manifest.json")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise RepositoryKnowledgeError("经验 manifest 不是普通文件。")
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            _manifest(root, project_key)
            yield
    except OSError as exc:
        raise RepositoryKnowledgeError("无法锁定仓库经验，请稍后重试。") from exc


def _write(root: Path, relative: Path, data: bytes, expected_hash: str | None) -> None:
    path = _path(root, relative)
    if expected_hash is None:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
        except OSError as exc:
            raise RepositoryKnowledgeError("经验文件已存在或无法创建；未覆盖现有内容。") from exc
        return
    if _hash(_bytes(path, MAX_ENTRY_BYTES)) != expected_hash:
        raise RepositoryKnowledgeError("经验文件已变化，请刷新后再操作。")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".experience-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, stat.S_IMODE(os.stat(path, follow_symlinks=False).st_mode))
        path = _path(root, relative)
        if _hash(_bytes(path, MAX_ENTRY_BYTES)) != expected_hash:
            raise RepositoryKnowledgeError("经验文件已变化，请刷新后再操作。")
        os.replace(temporary, path)
    except OSError as exc:
        raise RepositoryKnowledgeError("无法安全更新经验文件。") from exc
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def retain(root: str | Path, candidate: dict[str, Any], *, project_key: str,
           source_entry_id: str, source: dict[str, Any]) -> dict[str, Any]:
    root = _root(root)
    project_key = _text(project_key, "projectKey", 512, True)
    source_entry_id = _text(source_entry_id, "sourceEntryId", 512, True)
    if not isinstance(candidate, dict):
        raise RepositoryKnowledgeError("经验候选必须为对象。")
    semantic, source = _semantic(candidate), _source(source)
    entry_id = _hash(_json([project_key, source_entry_id]))
    stamp = _now()
    reviewed_at = _text(candidate.get("reviewedAt") or stamp, "reviewedAt", 80, True)
    value = {**semantic, "schemaVersion": SCHEMA_VERSION, "id": entry_id, "projectKey": project_key,
             "sourceEntryId": source_entry_id, "source": source, "status": "approved", "retainedAt": stamp,
             "reviewedAt": reviewed_at, "publishedContentHash": "", "publishedAt": "", "unpublishedAt": ""}
    encoded = _encode(value)
    manifest = _manifest(root, project_key, missing_ok=True)
    if manifest is None:
        _mkdir(root, DIRECTORY)
        manifest_value = {"kind": KIND, "schemaVersion": SCHEMA_VERSION, "projectKey": project_key}
        try:
            _write(root, DIRECTORY / "manifest.json", _json(manifest_value) + b"\n", None)
        except RepositoryKnowledgeError:
            _manifest(root, project_key)  # Another writer may have initialized the same store.
    with _locked(root, project_key):
        _mkdir(root, DIRECTORY / "entries")
        entries = _entries(root, project_key)
        old = next((value for _, value, _ in entries if value["id"] == entry_id), None)
        if old is not None:
            if {field: old[field] for field in SEMANTIC_FIELDS} != semantic:
                raise RepositoryKnowledgeError("相同来源的仓库经验已有不同内容；请审核现有 Markdown，不会自动覆盖。")
        else:
            if len(entries) >= MAX_ENTRIES:
                raise RepositoryKnowledgeError("经验条目数量超过限制。")
            relative = _new_entry_path(root, semantic["title"], entry_id)
            _write(root, relative, encoded, None)
    return read(root, entry_id, project_key)


def update(root: str | Path, entry_id: str, action: str, *, decision: str = "",
           expected_hash: str = "", project_key: str = "") -> dict[str, Any]:
    root, entry_id = _root(root), _id(entry_id)
    if not isinstance(expected_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
        raise RepositoryKnowledgeError("需要当前 fileHash 才能更新经验，请刷新后再操作。")
    manifest = _manifest(root, project_key)
    project_key = manifest["projectKey"]
    with _locked(root, project_key):
        relative, value, data = _entry(root, entry_id, project_key)
        if _hash(data) != expected_hash:
            raise RepositoryKnowledgeError("经验文件已变化，请刷新后再操作。")
        if action == "review":
            if not isinstance(decision, str) or decision not in {"approved", "ignored"}:
                raise RepositoryKnowledgeError("审核结果必须是 approved 或 ignored。")
            if decision == "ignored" and value["publishedContentHash"]:
                raise RepositoryKnowledgeError("请先取消发布，再忽略这条经验。")
            value.update(status=decision, reviewedAt=_now())
        elif action == "publish":
            if value["status"] != "approved":
                raise RepositoryKnowledgeError("只有已保留的经验才能发布。")
            value.update(publishedContentHash=_hash(_json({field: value[field] for field in SEMANTIC_FIELDS})),
                         publishedAt=_now(), unpublishedAt="")
        elif action == "unpublish":
            value.update(publishedContentHash="", publishedAt="", unpublishedAt=_now())
        else:
            raise RepositoryKnowledgeError("不支持的仓库经验操作。")
        _write(root, relative, _encode(value), expected_hash)
    return read(root, entry_id, project_key)


def as_memory(item: dict[str, Any]) -> dict[str, Any]:
    repository = copy.deepcopy(item.get("repository") or {})
    return {"id": "repo:" + _id(item["id"]), "scope": "project", "kind": item["type"],
            "title": item["title"], "content": item["content"], "tags": list(item.get("appliesTo", [])),
            "appliesTo": copy.deepcopy(item.get("appliesTo", [])), "nonScope": copy.deepcopy(item.get("nonScope", [])),
            "evidence": copy.deepcopy(item.get("evidence", [])), "projectKey": item.get("projectKey", ""),
            "repositoryUrl": (item.get("source") or {}).get("repositoryUrl", ""), "repository": repository,
            "origin": "repository", "source": "repository", "sourceKey": item["entryId"],
            "status": "active" if item.get("status") == "approved" and repository.get("publication") == "published" else "deprecated",
            "createdAt": item.get("retainedAt", ""), "updatedAt": item.get("publishedAt") or item.get("reviewedAt", "")}


def search(root: str | Path, query: str, *, project_key: str = "", limit: int = 8,
           max_chars: int = 6000) -> list[dict[str, Any]]:
    result = _search_items(scan(root, project_key, include_git=False), query, limit, max_chars)
    if result:
        context = _git_context(_root(root), include_refs=False)
        for memory in result:
            memory["repository"].update(head=context["head"], branch=context["branch"])
    return result


def search_at_commit(root: str | Path, commit: str, query: str, *, project_key: str = "", limit: int = 8,
                     max_chars: int = 6000) -> list[dict[str, Any]]:
    return _search_items(scan_at_commit(root, commit, project_key), query, limit, max_chars)


def _search_items(items: list[dict[str, Any]], query: str, limit: int, max_chars: int) -> list[dict[str, Any]]:
    query = _text(query, "query", 4000).casefold()
    if type(limit) is not int or type(max_chars) is not int or limit < 1 or max_chars < 1:
        raise RepositoryKnowledgeError("检索数量与长度预算必须为正整数。")
    tokens = set(re.findall(r"[\w.-]{2,}", query))
    for chunk in re.findall(r"[\u3400-\u9fff]+", query):
        tokens.update(chunk[index:index + 2] for index in range(len(chunk) - 1))
    ranked = []
    for item in items:
        memory = as_memory(item)
        if memory["status"] != "active":
            continue
        haystack = " ".join([memory["title"], memory["content"], *memory["appliesTo"], *memory["nonScope"]]).casefold()
        score = sum(4 if token in memory["title"].casefold() else 1 for token in tokens if token in haystack)
        if query and not score:
            continue
        ranked.append((score, memory["id"], memory))
    result, used = [], 0
    for _, _, memory in sorted(ranked, key=lambda row: (-row[0], row[1])):
        size = len(memory["title"]) + len(memory["content"]) + sum(map(len, memory["appliesTo"] + memory["nonScope"]))
        if used + size > max_chars:
            continue
        result.append(memory)
        used += size
        if len(result) >= min(limit, 20):
            break
    return result
