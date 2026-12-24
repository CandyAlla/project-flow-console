"""Private, diagnostic snapshots at model-call boundaries.

The pinned Git commit supplies unchanged files. Only working changes and
declared dependencies outside that commit need private objects. This records
the visible candidate, not an index to stage or a proof that a command ran.
No result from this module authorizes a review, a commit or a release.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time

import check_dependencies
import task_rules


STORE = ".candidate-snapshots"
MAX_BYTES = check_dependencies.MAX_BYTES
MAX_FILES = check_dependencies.MAX_FILES
_PRIVATE = re.compile(
    r"(?i)(?:^|/)(?:\.env(?:\..*)?|\.git|\.ssh|\.aws|\.gnupg|\.runtime|\.netrc|\.npmrc|"
    r"\.pypirc|id_(?:rsa|ecdsa|ed25519)|(?:secrets?|credentials?|auth)(?:\..*)?|"
    r"google-services\.json|googleservice-info\.plist|[^/]+\.(?:pem|key|p12|pfx|jks|keystore|mobileprovision))"
    r"(?:/|$)"
)
_SECRET = re.compile(
    rb"(?i)-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-|gh[pousr]_|glpat-|xox[baprs]-)[a-z0-9_-]{12,}|"
    rb"\bBearer\s+\S{8,}|\bAKIA[A-Z0-9]{16}\b|\bAIza[a-z0-9_-]{35}\b"
)
_ASSIGNMENT = (
    rb"(?i)\b(?:api[_-]?key|password|access[_-]?token|refresh[_-]?token|"
    rb"client[_-]?secret|secret|token)[\"']?\s*[:=]\s*"
)
_LITERAL = re.compile(_ASSIGNMENT + rb"(?:[@$]|[frbu]){0,2}[\"'][^\"'\r\n]{4,}")
_CONFIG = re.compile(_ASSIGNMENT + rb"[^\s\"',;]{4,}")
_FAILURES = (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError)


class _Unknown(ValueError):
    """Only these fixed reason codes may appear in a task record."""


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _path(name):
    if (not isinstance(name, str) or "\\" in name or any(ord(c) < 32 for c in name)
            or any(part in ("", ".", "..") for part in name.split("/")) or _PRIVATE.search(name)):
        raise _Unknown("unsafe_path")
    return name


def _sensitive(name, data):
    # Source expressions like token = tokens[i] are ordinary variable reads.
    # Scan literals and credential formats in every file, plus bare config values.
    return (_SECRET.search(data) or _LITERAL.search(data)
            or (Path(name).suffix.lower() not in {".cs", ".py", ".js", ".ts", ".java", ".kt"}
                and _CONFIG.search(data)))


def _git(root, *arguments, data=b""):
    # A diagnostic read must not refresh the index, fetch absent objects or
    # execute a monitor, diff driver or checkout filter.
    result = subprocess.run(
        ["git", "--no-replace-objects", "--no-optional-locks", "--literal-pathspecs",
         "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
         "-c", "core.fileMode=true", "-c", "core.symlinks=true", *arguments],
        cwd=root, input=data, capture_output=True, timeout=30,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"})
    if result.returncode:
        raise _Unknown("git_unavailable")
    return result.stdout


def _private_dir(path, *, create=False):
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise _Unknown("unsafe_storage")
    return path


def _roots(task_directory, worktree, *, create=False):
    root = Path(worktree).resolve(strict=True)
    directory = Path(task_directory)
    if directory.is_symlink() or directory.resolve().is_relative_to(root):
        raise _Unknown("unsafe_storage")
    if Path(os.fsdecode(_git(root, "rev-parse", "--show-toplevel").rstrip(b"\n"))).resolve() != root:
        raise _Unknown("not_repository_root")
    if create:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    store = _private_dir(directory.resolve(strict=True) / STORE, create=create)
    return root, store


def _read(directory, relative):
    # Never traverse symlinks, even when a directory is replaced during a read.
    parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parts = _path(relative).split("/")
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            os.close(parent)
            parent = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
                raise _Unknown("unsupported_file")
            data = stream.read(info.st_size + 1)
            if len(data) != info.st_size or _stamp(info) != _stamp(os.fstat(fd)):
                raise _Unknown("candidate_changed")
            return data
    finally:
        os.close(parent)


def _publish(directory, data, suffix=""):
    """Link a flushed private file without replacing a concurrent writer."""
    digest = _sha(data)
    name = digest + suffix
    target = directory / name
    if not target.exists():
        with tempfile.NamedTemporaryFile(dir=directory) as tmp:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            try:
                os.link(tmp.name, target)
            except FileExistsError:
                pass
            else:
                return digest
    if _read(directory, name) != data:
        raise _Unknown("storage_conflict")
    return digest


def _revision(root):
    base = _git(root, "rev-parse", "--verify", "HEAD^{commit}").strip().decode("ascii")
    tracked, pointers, modules = {}, {}, []
    for row in _git(root, "ls-files", "-v", "--stage", "-z").split(b"\0"):
        if not row:
            continue
        metadata, name = row.decode().split("\t", 1)
        tag, mode, oid, stage = metadata.split()
        if tag != "H" or stage != "0" or mode not in ("100644", "100755", "120000", "160000"):
            raise _Unknown("unsupported_index")
        tracked[name] = (mode, oid)
        if mode in ("120000", "160000"):
            pointers[_path(name)] = (mode, oid)
        if mode == "160000":
            modules.append(name)
    staged = _git(root, "diff-index", "--cached", "--no-renames", "--no-ext-diff",
                  "--no-textconv", "--ignore-submodules=none", "--raw", "-z", base, "--")
    dirty = _git(root, "ls-files", "--modified", "--deleted", "--others", "--exclude-standard", "-z")
    # Keep both the deletion and addition. A guessed rename would be ambiguous
    # when two deleted files had identical bytes.
    names = {_path(raw.decode()) for raw in dirty.split(b"\0") if raw}
    rows = staged.split(b"\0")
    if rows[-1] or len(rows) % 2 != 1:
        raise _Unknown("incomplete_index")
    for metadata, path in zip(rows[::2], rows[1::2]):
        if metadata.startswith((b":120000 ", b":160000 ")):
            raise _Unknown("dirty_pointer")
        names.add(_path(path.decode()))
    # ls-files alone can miss untracked contents inside a submodule. Keep
    # clean pointers as Git references only, without following any symlink.
    if names.intersection(pointers) or (modules and _git(
            root, "diff-index", "--no-renames", "--no-ext-diff", "--no-textconv",
            "--ignore-submodules=none", "--name-only", "-z", base, "--", *modules)):
        raise _Unknown("dirty_pointer")
    return base, tracked, names, pointers


def _dependencies(task):
    rules = task_rules.ReadSnapshot(task)
    if rules.binding_errors():
        raise _Unknown("unbound_rules")
    paths = set()
    for check in (task.get("ruleContract") or {}).get("checks", []):
        binding = rules.check_binding(check["check_id"], check["scope"])
        for path in check_dependencies.declaration(binding) or ():
            paths.add(_path(path))
    return rules.digest, sorted(paths)


def _stamp(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _stat(root, name):
    try:
        info = (root / name).lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
        raise _Unknown("unsupported_file")
    return _stamp(info)


def _candidate(root, store, task):
    base, index, changes, pointers = _revision(root)
    rules, paths = _dependencies(task)
    if any(a == b or a.startswith(b + "/") or b.startswith(a + "/") for a in paths for b in pointers):
        raise _Unknown("unsupported_dependency_pointer")
    # The ordinary dependency reader checks approved directories twice and
    # includes ignored files. Never opt all ignored files into a snapshot.
    declared = check_dependencies.manifest(root, paths) if paths else {}
    if any(mode in ("missing", "160000") for mode, _ in declared.values()):
        raise _Unknown("missing_or_unsupported_dependency")
    names = changes.union(declared)
    if len(names) > MAX_FILES:
        raise _Unknown("too_many_files")
    before = {name: _stat(root, _path(name)) for name in sorted(names)}
    if sum(info[3] for info in before.values() if info) > MAX_BYTES:
        raise _Unknown("too_large")
    # An ignored child may appear between collecting the dependency manifest
    # and taking our first stat. Git will not report that change.
    for name, (mode, _) in declared.items():
        if mode == "040000" and any(name + "/" + child not in declared for child in os.listdir(root / name)):
            raise _Unknown("candidate_changed")
    objects = _private_dir(store / "objects", create=True)
    entries, pinned = {}, {}
    for name, info in before.items():
        if info is None:
            mode, digest = "missing", ""
        elif stat.S_ISDIR(info[2]):
            if (root / name / ".git").exists():
                raise _Unknown("nested_repository")
            mode, digest = "040000", ""
        else:
            data = _read(root, name)
            if _sensitive(name, data):
                raise _Unknown("sensitive_content")
            mode = "100755" if info[2] & 0o111 else "100644"
            # If an approved input exactly matches the immutable Git blob,
            # store its fingerprint, not a second copy of the entire tree.
            if name not in changes and index.get(name) == (mode, _blob_id(data, base)):
                digest = _sha(data)
                pinned[name] = [index[name][1], digest]
            else:
                digest = _publish(objects, data)
        if name in declared and declared[name] != (mode, digest):
            raise _Unknown("candidate_changed")
        if name not in pinned:
            entries[name] = [mode, digest]
    if ((base, index, changes, pointers) != _revision(root)
            or any(_stat(root, name) != info for name, info in before.items())
            or (rules, paths) != _dependencies(task)):
        raise _Unknown("candidate_changed")
    return {"base": base, "rules": rules, "dependencies": paths, "entries": entries,
            "pinned": pinned, "pointers": pointers}


def _blob_id(data, base):
    digest = hashlib.new("sha1" if len(base) == 40 else "sha256", usedforsecurity=False)
    digest.update(f"blob {len(data)}\0".encode())
    digest.update(data)
    return digest.hexdigest()


def _unknown(exc):
    return {"status": "unknown", "reason": str(exc) if isinstance(exc, _Unknown) else "unavailable"}


def capture(task_directory, worktree, *, task=None, run_id="", stage=""):
    """Capture once per call boundary, outside the controller lock."""
    record = {"run_id": run_id, "stage": stage}
    try:
        if not all(isinstance(s, str) and re.fullmatch(r"[a-zA-Z0-9._:-]{0,128}", s)
                   for s in record.values()):
            raise _Unknown("invalid_identity")
        root, store = _roots(task_directory, worktree, create=True)
        runs = _private_dir(store / "runs", create=True)
        index = _private_dir(runs / _sha(run_id.encode()), create=True)
        try:
            candidate = _candidate(root, store, task or {})
            manifest = {"version": 1, **record, "candidate": candidate}
            manifests = _private_dir(store / "manifests", create=True)
            record.update(status="captured", reason="", base=candidate["base"],
                          snapshot_id=_publish(manifests, _encode(manifest), ".json"),
                          content_id=_sha(_encode(candidate)), entry_count=len(candidate["entries"]),
                          pointer_count=len(candidate["pointers"]), pinned_count=len(candidate["pinned"]))
        except _FAILURES as exc:
            record.update(_unknown(exc))
        _publish(index, _encode({**record, "observed_ns": time.time_ns()}), ".json")
        return record
    except _FAILURES as exc:
        return _unknown(exc)


def _load(task_directory, worktree, snapshot_id):
    if not re.fullmatch("[a-f0-9]{64}", snapshot_id):
        raise _Unknown("invalid_snapshot")
    root, store = _roots(task_directory, worktree)
    data = _read(_private_dir(store / "manifests"), snapshot_id + ".json")
    if _sha(data) != snapshot_id:
        raise _Unknown("corrupt_manifest")
    manifest = json.loads(data)
    candidate = manifest["candidate"]
    base = candidate["base"]
    if manifest["version"] != 1 or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", base):
        raise _Unknown("invalid_manifest")
    if _git(root, "rev-parse", "--verify", base + "^{commit}").strip().decode() != base:
        raise _Unknown("missing_base")
    return root, _private_dir(store / "objects"), candidate


def _object(objects, digest):
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise _Unknown("invalid_object")
    data = _read(objects, digest)
    if _sha(data) != digest:
        raise _Unknown("corrupt_object")
    return data


def verify(task_directory, worktree, snapshot_id):
    """Check the pinned commit reference and every stored object, never the live checkout."""
    try:
        root, objects, candidate = _load(task_directory, worktree, snapshot_id)
        for path, (mode, digest) in candidate["entries"].items():
            _path(path)
            if mode not in ("missing", "040000"):
                _object(objects, digest)
        pinned = list(candidate["pinned"])
        for offset in range(0, len(pinned), 128):
            for _ in _files(root, objects, candidate, pinned[offset:offset + 128]):
                pass
        return {"status": "verified", "snapshot_id": snapshot_id, "base": candidate["base"]}
    except _FAILURES as exc:
        return _unknown(exc)


def _files(root, objects, candidate, paths, *, missing=None):
    # Bound the whole extraction. For large repositories request the exact
    # inputs needed by a replay. Never use checkout, archive filters or hooks.
    wanted = set(check_dependencies.normalize_paths(paths)) if paths is not None else None
    entries = candidate["entries"]
    base_files = {}
    size = 0
    for row in _git(root, "ls-tree", "-r", "-z", "-l", candidate["base"], "--", *(wanted or ())).split(b"\0"):
        if not row:
            continue
        metadata, name = row.split(b"\t", 1)
        name = name.decode()
        if name in entries or (wanted is not None and name not in wanted):
            continue
        mode, kind, oid, length = metadata.split()
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            raise _Unknown("unsupported_file")
        size += int(length)
        if size > MAX_BYTES or len(base_files) >= MAX_FILES:
            raise _Unknown("select_exact_paths")
        base_files[_path(name)] = (mode.decode(), oid, int(length))
    if wanted is not None:
        absent = wanted.difference(base_files, entries)
        if absent and missing is None:
            raise _Unknown("missing_path")
        if absent:
            missing.extend(sorted(absent))
    if base_files:
        ids = b"".join(oid + b"\n" for _, oid, _ in base_files.values())
        payload = _git(root, "cat-file", "--batch", data=ids)
        offset = 0
        for name, (mode, oid, length) in base_files.items():
            line = payload.index(b"\n", offset)
            if payload[offset:line].split() != [oid, b"blob", str(length).encode()]:
                raise _Unknown("missing_base_object")
            offset = line + 1 + length
            data = payload[line + 1:offset]
            if payload[offset:offset + 1] != b"\n" or _sensitive(name, data):
                raise _Unknown("unsafe_base_object")
            if _blob_id(data, candidate["base"]) != oid.decode():
                raise _Unknown("corrupt_git_object")
            if name in candidate["pinned"] and candidate["pinned"][name] != [oid.decode(), _sha(data)]:
                raise _Unknown("corrupt_dependency")
            offset += 1
            yield name, mode, data
    for name, (mode, digest) in entries.items():
        if wanted is not None and name not in wanted:
            continue
        if mode == "missing":
            if wanted is not None:
                if missing is None:
                    raise _Unknown("missing_path")
                missing.append(name)
            continue
        yield _path(name), mode, None if mode == "040000" else _object(objects, digest)


def read_file(task_directory, worktree, snapshot_id, path):
    """Read exactly one file. Missing/unsafe material raises ValueError or OSError."""
    for _, _, data in _files(*_load(task_directory, worktree, snapshot_id), [path]):
        if data is not None:
            return data
    raise _Unknown("missing_path")


def restore(task_directory, worktree, snapshot_id, destination, *, paths=None, allow_missing=False):
    """Populate a new or empty isolated directory. No .git, no live-file fallback."""
    try:
        root, objects, candidate = _load(task_directory, worktree, snapshot_id)
        target = Path(destination)
        if (target.is_symlink() or target.resolve().is_relative_to(root)
                or target.resolve().is_relative_to(Path(task_directory).resolve())
                or (target.exists() and any(target.iterdir()))):
            raise _Unknown("unsafe_destination")
        with tempfile.TemporaryDirectory(dir=target.parent) as staging:
            count = 0
            missing = [] if allow_missing else None
            for name, mode, data in _files(root, objects, candidate, paths, missing=missing):
                path = Path(staging) / name
                if data is None:
                    path.mkdir(parents=True, exist_ok=True, mode=0o700)
                    continue
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with path.open("xb") as stream:
                    stream.write(data)
                path.chmod(0o700 if mode == "100755" else 0o600)
                count += 1
            os.rename(staging, target)
        if missing:
            return {"status": "partial", "snapshot_id": snapshot_id, "file_count": count, "missing": missing}
        return {"status": "restored", "snapshot_id": snapshot_id, "file_count": count}
    except _FAILURES as exc:
        return _unknown(exc)
