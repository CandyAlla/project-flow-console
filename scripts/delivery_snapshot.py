#!/usr/bin/env python3
"""Offline release rehearsal. Only explicit directories, never an in-place restore."""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile

SCHEMA = "devconductor.delivery.snapshot.v1"
PARTS = {"runtime", "config", "application"}
TABLES = ("bindings", "requirements", "requirement_progress", "shared_deliveries", "director_entries",
          "director_decision_publications", "director_resolutions", "delivery_intakes", "events")
TASK_FIELDS = {
    "identity": ("id", "projectId", "stage", "archivedAt"),
    "execution": ("activeJob", "execution", "bugfix", "jobState", "manualContinuation", "commitOperation"),
    "permissions": ("plan", "commitAuthorization", "directorGuidance", "directorDecisionPending", "ruleContract"),
    "git": ("git", "worktree", "reviewedExternalRegistration"),
    "acceptance": ("verification", "deviceAcceptance", "acceptanceMode", "acceptancePlatforms", "manualCompletion"),
}


class SnapshotError(ValueError):
    pass


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _digest(value):
    return hashlib.sha256(_encode(value)).hexdigest()


def _root(path):
    root = Path(path).expanduser()
    if root.is_symlink() or not root.is_dir():
        raise SnapshotError("需要现有的普通目录，不能使用链接。")
    root = root.resolve(strict=True)
    if root == root.parent:
        raise SnapshotError("不能选择文件系统根目录。")
    return root


def _separate(roots):
    for i, a in enumerate(roots):
        for b in roots[i + 1:]:
            if a == b or a in b.parents or b in a.parents:
                raise SnapshotError("运行数据、配置、应用、快照和恢复位置须彼此独立，不能嵌套。")


def _output(target, sources):
    target = Path(target).expanduser().absolute()
    if target.exists() or target.is_symlink():
        raise SnapshotError("目标已存在，拒绝覆盖。请指定一个全新的隔离目录。")
    target = target.parent.resolve(strict=True) / target.name
    if target.name in ("", ".", ".."):
        raise SnapshotError("目标目录无效。")
    _separate([target, *sources])
    return target


def _db_counts(path):
    # Quiescence is required. No SQLite connection to a live WAL or to
    # writable user data, including for integrity checks.
    url = path.as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(url, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise SnapshotError("数据库完整性检查失败。")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return {t: db.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in TABLES if t in tables}


def _task_state(path):
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict) or value.get("id") != path.parent.name:
        raise SnapshotError("任务标识与目录不匹配。")
    state = {group: _digest({k: value[k] for k in keys if k in value}) for group, keys in TASK_FIELDS.items()}
    verification = value.get("verification") or {}
    stage = value.get("stage")
    state.update(active=bool(value.get("activeJob") or value.get("jobState") in ("queued", "running")),
                 approvalPending=stage == "plan" and not (value.get("plan") or {}).get("approved"),
                 approved=verification.get("approved") is True,
                 committed=(value.get("git") or {}).get("committed") is True,
                 pendingAcceptance=stage == "verify" and verification.get("approved") is not True,
                 failure=bool((value.get("execution") or {}).get("status") in ("error", "blocked", "interrupted")
                              or (value.get("deviceAcceptance") or {}).get("status") == "failed"
                              or any(r.get("status") == "failed" for r in (value.get("deviceAcceptance") or {}).get("runs") or [])))
    return state


def _read(path, dest=None):
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise SnapshotError("发现链接或特殊文件，已停止。")
    if before.st_size and path.name.endswith(("-wal", "-journal")):
        raise SnapshotError("存在非空数据库事务文件。先让原服务正常关闭并核对事务，不能删除日志后强行备份。")
    digest = hashlib.sha256()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        if not os.path.samestat(before, os.fstat(stream.fileno())):
            raise SnapshotError("文件在读取期间已被替换。")
        out = dest.open("xb") if dest else None
        try:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
                if out:
                    out.write(chunk)
            if out:
                out.flush()
                os.fsync(out.fileno())
        finally:
            if out:
                out.close()
    after = path.lstat()
    if (not os.path.samestat(before, after) or before.st_mtime_ns != after.st_mtime_ns
            or before.st_size != after.st_size):
        raise SnapshotError("文件在读取期间发生变化，无法创建一致快照。")
    mode = stat.S_IMODE(before.st_mode) & 0o777
    if dest:
        dest.chmod(mode)
    return {"bytes": before.st_size, "sha256": digest.hexdigest(), "mode": mode}


def inventory(roots, *, destination=None):
    files, directories, tasks, databases = {}, [], {}, {}
    for part, root in sorted(roots.items()):
        if part not in PARTS:
            raise SnapshotError("不支持的快照分区。")
        root = _root(root)
        folder = destination / part if destination else None
        if folder:
            folder.mkdir(mode=0o700)
        def visit(directory):
            relative = Path(part) / directory.relative_to(root)
            directories.append(relative.as_posix())
            for item in sorted(directory.iterdir()):
                mode = item.lstat().st_mode
                name = (relative / item.name).as_posix()
                target = destination / name if destination else None
                if stat.S_ISDIR(mode):
                    if target:
                        target.mkdir(mode=0o700)
                    visit(item)
                    continue
                files[name] = _read(item, target)
                checked = target or item
                if part == "runtime" and item.name == "task.json" and item.parent.parent.name == "tasks":
                    tasks[name] = _task_state(checked)
                if item.suffix in {".sqlite", ".sqlite3", ".db"}:
                    if item.with_name(item.name + "-wal").exists() and item.with_name(item.name + "-wal").stat().st_size:
                        raise SnapshotError("数据库有未结清事务文件。")
                    databases[name] = _db_counts(checked)
        visit(root)
    return {"schema": SCHEMA, "directories": directories, "files": files, "tasks": tasks, "databases": databases}


def _totals(data):
    states = list(data["tasks"].values())
    return {"files": len(data["files"]), "tasks": len(states), "databases": data["databases"],
            **{key: sum(t[key] for t in states) for key in
               ("active", "approvalPending", "approved", "pendingAcceptance", "failure", "committed")}}


def _roots(runtime, config, application=None):
    roots = {"runtime": _root(runtime), "config": _root(config)}
    if application:
        roots["application"] = _root(application)
    _separate(list(roots.values()))
    return roots


def _publish(stage, target):
    # mkdir is the no-clobber boundary. An interrupted publication retains
    # a visible incomplete marker and cannot pass verify().
    target.mkdir(mode=0o700)
    marker = target / "INCOMPLETE"
    marker.touch(exist_ok=False)
    for child in stage.iterdir():
        child.rename(target / child.name)
    marker.unlink()


def backup(runtime, config, output, *, application=None):
    roots = _roots(runtime, config, application)
    target = _output(output, list(roots.values()))
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".delivery-backup-") as tmp:
        stage = Path(tmp)
        payload = stage / "payload"
        payload.mkdir(mode=0o700)
        data = inventory(roots, destination=payload)
        if data != inventory(roots):
            raise SnapshotError("复制期间源数据有变化，请停机后重试。")
        (stage / "manifest.json").write_bytes(_encode(data))
        fingerprint = _digest(data)
        (stage / "manifest.sha256").write_text(fingerprint + "\n")
        verify(stage, expected=fingerprint)
        _publish(stage, target)
    return {"sha256": fingerprint, **_totals(data)}


def verify(snapshot, *, expected=None):
    root = _root(snapshot)
    if {p.name for p in root.iterdir()} != {"manifest.json", "manifest.sha256", "payload"}:
        raise SnapshotError("快照结构不完整或含有额外内容。")
    if any(p.is_symlink() for p in root.iterdir()) or not (root / "payload").is_dir():
        raise SnapshotError("快照不能包含链接。")
    for name in ("manifest.json", "manifest.sha256"):
        if not (root / name).is_file():
            raise SnapshotError("快照校验文件无效。")
    raw = (root / "manifest.json").read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != (root / "manifest.sha256").read_text().strip() or expected is not None and digest != expected:
        raise SnapshotError("校验清单摘要不匹配。")
    # Never select a source or destination path from manifest text.
    roots = {p.name: p for p in (root / "payload").iterdir()}
    if not {"runtime", "config"} <= roots.keys() <= PARTS:
        raise SnapshotError("快照缺少运行目录或配置。")
    data = inventory(roots)
    if raw != _encode(data):
        raise SnapshotError("快照含有缺失、损坏或多余的内容。")
    return data


def restore(snapshot, output, *, expected=None):
    root = _root(snapshot)
    target = _output(output, [root])
    data = verify(root, expected=expected)
    roots = {p.name: p for p in (root / "payload").iterdir()}
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".delivery-restore-") as tmp:
        stage = Path(tmp)
        if inventory(roots, destination=stage) != data or inventory({p.name: p for p in stage.iterdir()}) != data:
            raise SnapshotError("隔离副本校验失败。")
        _publish(stage, target)
    return {"sha256": _digest(data), **_totals(data)}


def compare(snapshot, runtime, config, *, application=None, expected=None):
    original = verify(snapshot, expected=expected)
    roots = _roots(runtime, config, application)
    latest = inventory(roots)
    before, after = original["files"], latest["files"]
    tasks = original["tasks"]
    changed = {k: [field for field in task if task[field] != latest["tasks"][k].get(field)]
               for k, task in tasks.items() if k in latest["tasks"] and task != latest["tasks"][k]}
    return {"identical": original == latest, "before": _totals(original), "after": _totals(latest),
            "added": sorted(after.keys() - before.keys()), "missing": sorted(before.keys() - after.keys()),
            "addedFolders": sorted(set(latest["directories"]) - set(original["directories"])),
            "missingFolders": sorted(set(original["directories"]) - set(latest["directories"])),
            "changed": sorted(k for k in before.keys() & after.keys() if before[k] != after[k]),
            "taskChanges": changed}


def main(argv=None):
    cmd = argparse.ArgumentParser(description=__doc__)
    sub = cmd.add_subparsers(dest="action", required=True)
    for action in ("backup", "verify", "restore", "compare"):
        parser = sub.add_parser(action)
        if action in ("backup", "compare"):
            parser.add_argument("--runtime", required=True)
            parser.add_argument("--config", required=True)
            parser.add_argument("--application", help="可选的独立应用目录，不能包含运行或配置目录")
            parser.add_argument("--stopped", action="store_true", required=True, help="确认输入为停机目录或离线副本")
        if action != "backup":
            parser.add_argument("--snapshot", required=True)
            parser.add_argument("--expected", help="保存在快照之外的清单 SHA-256")
        if action in ("backup", "restore"):
            parser.add_argument("--output", required=True)
    args = vars(cmd.parse_args(argv))
    action = args.pop("action")
    args.pop("stopped", None)
    try:
        if action == "verify":
            data = verify(**args)
            result = {"sha256": _digest(data), **_totals(data)}
        else:
            result = {"backup": backup, "restore": restore, "compare": compare}[action](**args)
    except (OSError, ValueError, sqlite3.Error, AttributeError, TypeError) as exc:
        print(json.dumps({"error": str(exc) if isinstance(exc, SnapshotError) else
                          "读写或内容校验失败，未授权任何启动或重放操作。"}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result.get("identical") is False else 0


if __name__ == "__main__":
    raise SystemExit(main())
