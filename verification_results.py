"""Merge current verification evidence without erasing unresolved failures.

Names are presentation, not identity.  Legacy names receive a reference so a
new stable check can explicitly replace them.  The caller supplies provenance
from the completed execution; provenance reported by the Agent is ignored.
This module records evidence and provenance, not proof that arbitrary prose is
true.  The runner remains responsible for binding results to its actual run.
"""
from __future__ import annotations

import copy
import contextlib
import contextvars
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
from typing import Any

import check_specs
import check_dependencies


_READ_SNAPSHOTS = contextvars.ContextVar("verification_source_read_snapshots", default=None)


@contextlib.contextmanager
def source_snapshot_scope():
    """Share a validated content observation within one read-only projection.

    Gates and ordinary callers remain uncached. Each scope owns its snapshots;
    neither another request nor a nested scope can reuse its observed files.
    """
    token = _READ_SNAPSHOTS.set({})
    try:
        yield
    finally:
        _READ_SNAPSHOTS.reset(token)


def _content_digest(content, excluded=()) -> str:
    digest = hashlib.sha256()
    for path, (mode, object_id) in sorted(content.items()):
        if path not in excluded:
            digest.update(mode + b" " + object_id + b"\t" + path + b"\0")
    return "content-v1:" + digest.hexdigest()


def source_fingerprint(worktree: str | Path, exclude_paths: Any = (), *, batch_dirty=False) -> str:
    """Hash working content without rereading unchanged indexed assets or writing Git objects."""
    return _source_fingerprint(Path(worktree).resolve(), exclude_paths, frozenset(), batch_dirty=batch_dirty)


def _dirty_batch(root, git, group, observations, content):
    """Bind each ordered Git result back to its own regular file, including size.

    Only command observations opt in. Large files and symlinks keep the old
    path. Using argv also preserves newlines, undecodable names and leading '-'.
    """
    names = [os.fsdecode(path) for path, mode in group]
    try:
        raw = git("hash-object", "--no-filters", "--", *names)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        if len(group) == 1:
            raise
        # Fall back to the original calls for a failed invocation. Keep the
        # original lstat observations, including across the entire retry.
        raw = b"".join(git("hash-object", "--no-filters", "--", name) for name in names)
    results = raw.splitlines()
    if len(results) != len(group):
        raise ValueError("批量读取的文件摘要数量不符，无法确认当前源码。")
    for (path, mode), oid in zip(group, results):
        if not re.fullmatch(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})", oid) or len(oid) != len(results[0]):
            raise ValueError("批量读取的文件摘要格式无效。")
        # hash-object prints IDs without filenames. Independently bind each
        # returned ID to its path so reordering can't silently swap evidence.
        if len(group) > 1:
            size = observations[path][2]
            fd = os.open(root / os.fsdecode(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as source:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_ino != observations[path][0] or info.st_size != size:
                    raise ValueError("批量读取期间文件身份发生变化。")
                data = source.read(size + 1)
            algorithm = hashlib.sha1 if len(oid) == 40 else hashlib.sha256
            expected = algorithm(b"blob %d\0" % size + data).hexdigest().encode()
            if len(data) != size or oid != expected:
                raise ValueError("批量读取的文件摘要与实际路径或内容不符。")
        content[path] = (mode, oid)


def _source_fingerprint(root: Path, exclude_paths: Any, ancestors: frozenset[Path], *, batch_dirty=False) -> str:
    if root in ancestors:
        raise ValueError("源码子模块目录存在循环，不能确认当前内容。")
    ancestors = ancestors | {root}
    excluded = set()
    for value in exclude_paths:
        candidate = Path(os.path.abspath(root / value))
        try:
            excluded.add(os.fsencode(candidate.relative_to(root).as_posix()))
        except ValueError:
            continue
    snapshots = _READ_SNAPSHOTS.get()
    if snapshots is not None:
        for previous_exclusions, content in snapshots.get(root, ()):
            # A broader successful observation can serve a narrower digest.
            # Missing content can never be invented from an excluded snapshot.
            if previous_exclusions <= excluded:
                return _content_digest(content, excluded)
    command = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false",
               "-c", "core.fileMode=true", "-c", "core.symlinks=true"]
    filters = subprocess.run([*command, "config", "--null", "--name-only", "--get-regexp",
                              r"^filter\..*\.(clean|smudge|process|required)$"],
                             cwd=root, capture_output=True, check=False, timeout=30)
    if filters.returncode not in {0, 1}:
        raise ValueError("无法安全读取 Git 过滤器设置，停止源码核对。")
    for name in sorted(set(filters.stdout.split(b"\0")) - {b""}):
        key = os.fsdecode(name)
        value = "false" if key.endswith(".required") else ""
        command.extend(["-c", key + "=" + value])

    def git(*arguments: str, data: bytes | None = None) -> bytes:
        result = subprocess.run([*command, *arguments],
                                cwd=root, input=data, capture_output=True,
                                check=False, timeout=30)
        if result.returncode:
            raise ValueError("无法核对当前源码内容：git " + arguments[0] + " 失败。")
        return result.stdout

    if Path(os.fsdecode(git("rev-parse", "--show-toplevel").rstrip(b"\n"))).resolve() != root:
        raise ValueError("源码核对目录必须是 Git 工作目录根目录。")
    index = git("ls-files", "--stage", "-z")
    content = {}
    gitlinks = set()
    for record in index.split(b"\0"):
        if not record:
            continue
        metadata, path = record.split(b"\t", 1)
        if path in excluded:
            continue
        mode, object_id, stage = metadata.split()
        if stage != b"0":
            raise ValueError("源码仍存在未解决的 Git 冲突，不能确认检查证据为当前版本。")
        if mode == b"160000":
            gitlinks.add(path)
            nested = root / os.fsdecode(path)
            if nested.is_symlink():
                mode = b"120000"
                object_id = git("hash-object", "--no-filters", "--stdin", data=os.fsencode(os.readlink(nested))).strip()
            elif (nested / ".git").exists():
                nested_content = _source_fingerprint(nested.resolve(), (), ancestors, batch_dirty=batch_dirty).encode()
                actual_head = git("-C", str(nested), "rev-parse", "HEAD").strip()
                object_id = b"initialized:" + actual_head + b":" + nested_content
            elif nested.exists() and (not nested.is_dir() or any(nested.iterdir())):
                raise ValueError("子模块路径有实际内容但缺少有效 Git 工作区，无法核对：" + os.fsdecode(path))
            else:
                object_id = b"uninitialized:" + object_id
        content[path] = (mode, object_id)
    def changed_paths() -> tuple[set[bytes], set[bytes]]:
        dirty = set(git("ls-files", "--modified", "--deleted", "--others", "--exclude-standard", "-z").split(b"\0"))
        flagged, skipped = set(), set()
        for record in git("ls-files", "-v", "-z").split(b"\0"):
            if len(record) < 3:
                continue
            tag, path = record[:1], record[2:]
            if tag.islower() or tag.upper() == b"S":
                flagged.add(path)
            if tag.upper() == b"S":
                skipped.add(path)
        return (dirty | flagged) - {b""} - excluded, skipped - excluded

    dirty, skipped = changed_paths()
    observations = {}
    group = []
    argv_bytes = 0
    for path in sorted(dirty):
        candidate = root / os.fsdecode(path)
        if path in skipped and not candidate.exists() and not candidate.is_symlink():
            raise ValueError("跳过检出的源码文件不存在，无法核对实际内容：" + os.fsdecode(path))
        if path in gitlinks and not candidate.is_symlink() and (not candidate.exists() or candidate.is_dir()):
            continue
        try:
            before = candidate.lstat()
        except FileNotFoundError:
            if path in skipped:
                raise ValueError("跳过检出的源码文件不存在，无法核对实际内容：" + os.fsdecode(path))
            content.pop(path, None)
            observations[path] = None
            continue
        if stat.S_ISLNK(before.st_mode):
            object_id = git("hash-object", "--no-filters", "--stdin", data=os.fsencode(os.readlink(candidate))).strip()
            mode = b"120000"
        elif stat.S_ISREG(before.st_mode):
            mode = b"100755" if before.st_mode & 0o111 else b"100644"
            if batch_dirty and before.st_size <= 512 * 1024:
                if group and (len(group) >= 64 or argv_bytes + len(path) + 1 > 32 * 1024):
                    _dirty_batch(root, git, group, observations, content)
                    group.clear()
                    argv_bytes = 0
                group.append((path, mode))
                argv_bytes += len(path) + 1
                observations[path] = (before.st_ino, before.st_mode, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                continue
            object_id = git("hash-object", "--no-filters", "--", os.fsdecode(path)).strip()
        else:
            raise ValueError("源码路径不是可核对的普通文件或符号链接：" + os.fsdecode(path))
        content[path] = (mode, object_id)
        observations[path] = (before.st_ino, before.st_mode, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
    if group:
        _dirty_batch(root, git, group, observations, content)
    if git("ls-files", "--stage", "-z") != index:
        raise ValueError("源码核对期间 Git 索引发生变化，请按当前版本重新核对。")
    if changed_paths() != (dirty, skipped):
        raise ValueError("源码核对期间改动清单发生变化，请按当前版本重新核对。")
    for path, before in observations.items():
        try:
            observed = (root / os.fsdecode(path)).lstat()
            after = (observed.st_ino, observed.st_mode, observed.st_size, observed.st_mtime_ns, observed.st_ctime_ns)
        except FileNotFoundError:
            after = None
        if before != after:
            raise ValueError("源码核对期间文件发生变化，请按当前版本重新核对。")
    if snapshots is not None:
        # Save only after all original index/list/stat stability checks passed.
        snapshots.setdefault(root, []).append((frozenset(excluded), content))
    return _content_digest(content)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def legacy_check_id(check: Any) -> str:
    """Stable reference for an old check without check_id (also usable in prompts)."""
    label = re.sub(r"\s+", " ", _text(check)).casefold()
    return "legacy:" + hashlib.sha256(label.encode("utf-8")).hexdigest()[:20]


legacy_identity = legacy_check_id


def verification_identity(item: dict[str, Any]) -> str:
    return _text(item.get("check_id")) or legacy_check_id(item.get("check"))


def _context(value: Any) -> dict[str, str]:
    value = value if isinstance(value, dict) else {}
    return {
        key: _text(value.get(key))
        for key in ("run_id", "source_revision", "worktree", "recorded_at", "rule_contract_digest", "plan_revision",
                    "dependency_mode", "input_paths_digest", "dependency_revision", "dependency_error",
                    "reuse_context_revision", "executor")
        if _text(value.get(key))
    }


def approved_plan_revision(task: dict[str, Any], reuse_revision: str) -> str:
    """Bind scoped checks to approved intent, not later worktree progress notes.

    External materials, user input and attachments remain bound by the caller's
    reuse revision. This does not change the full Plan fingerprint used by
    concurrent-run guards, legacy checks or Review.
    """
    import approved_plan
    import task_rules

    try:
        if not _text(reuse_revision) or task_rules.validate_binding(task):
            return ""
        rules = task_rules.current_digest(task)
        plan = approved_plan.context(task)
        if not rules or plan.get("status") != "approved_saved_body" or not plan.get("sha256"):
            return ""
        value = {"approved_body": plan["sha256"], "rule_contract_digest": rules,
                 "reuse_context_revision": reuse_revision}
        return "approved-plan-v1:" + hashlib.sha256(
            json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    except (KeyError, TypeError, ValueError):
        return ""


def context_for_check(context: Any, item: dict[str, Any], *, binding: dict | None = None) -> dict[str, str]:
    """Select one runner-owned observation, never the item's claimed inputs.

    The observation map is supplied by check_dependencies.observe on the
    approved task. Global provenance remains available for legacy checks and
    for failures/history; scoped evidence does not grant acceptance.
    """
    result = _context(context)
    for field in ("dependency_mode", "input_paths_digest", "dependency_revision", "dependency_error"):
        result.pop(field, None)
    observations = context.get("check_dependencies") if isinstance(context, dict) else None
    key = check_dependencies.identity(*(item.get(field) if isinstance(item.get(field), str) else ""
                                        for field in ("check_id", "scope")))
    observed = observations.get(key) if isinstance(observations, dict) else None
    paths = check_dependencies.declaration(binding)
    if paths or isinstance(observed, dict):
        result["dependency_mode"] = "approved-inputs-v1"
        if paths:
            result["input_paths_digest"] = check_dependencies.declaration_digest(paths)
        if (not isinstance(observed, dict)
                or observed.get("rule_contract_digest") != result.get("rule_contract_digest")
                or paths and observed.get("input_paths_digest") != result["input_paths_digest"]):
            result["dependency_error"] = "缺少当前批准输入的服务端观察"
            return result
        result["input_paths_digest"] = _text(observed.get("input_paths_digest"))
        result["dependency_revision"] = _text(observed.get("dependency_revision"))
        if observed.get("error"):
            result["dependency_error"] = _text(observed.get("error"))
        # The new runner always supplies this key, even when approval cannot be
        # established. Never convert that absence into a smaller trusted basis.
        # Old contexts remain conservative and keep their original Plan hash.
        if isinstance(context, dict) and "approved_plan_revision" in context:
            approved = _text(context["approved_plan_revision"])
            if re.fullmatch(r"approved-plan-v1:[a-f0-9]{64}", approved):
                result["plan_revision"] = approved
            else:
                result["dependency_error"] = "缺少可唯一核对的批准 Plan 与材料依据"
    return result


def evidence_freshness(recorded: Any, current: Any, *, require_run: bool = False) -> dict[str, Any]:
    """Compare runner-owned content revisions; never infer one from a Git HEAD."""
    recorded, current = _context(recorded), _context(current)
    missing, changed = [], []
    scoped = bool(recorded.get("dependency_mode") or current.get("dependency_mode"))
    fields = [("worktree", "工作目录")]
    if scoped:
        fields += [("dependency_mode", "输入绑定方式"), ("input_paths_digest", "批准输入范围"),
                   ("dependency_revision", "检查输入版本")]
        if recorded.get("dependency_error") or current.get("dependency_error"):
            missing.append("检查输入缺少有效服务端观察")
    else:
        fields.append(("source_revision", "源码版本"))
    for field, label in fields:
        if not recorded.get(field) or not current.get(field):
            missing.append(label + "缺少可核对记录")
        elif recorded[field] != current[field]:
            changed.append(label + "已变化")
    if current.get("rule_contract_digest") or recorded.get("rule_contract_digest"):
        if not recorded.get("rule_contract_digest") or not current.get("rule_contract_digest"):
            missing.append("规则版本缺少可核对记录")
        elif recorded["rule_contract_digest"] != current["rule_contract_digest"]:
            changed.append("规则版本已变化")
    if current.get("plan_revision") or recorded.get("plan_revision"):
        if not recorded.get("plan_revision") or not current.get("plan_revision"):
            missing.append("Plan 版本缺少可核对记录")
        elif recorded["plan_revision"] != current["plan_revision"]:
            changed.append("Plan 版本已变化")
    if require_run and not recorded.get("run_id"):
        missing.append("缺少实际执行轮次")
    return {"status": "stale" if changed else "unknown" if missing else "current",
            "reasons": changed + missing}


def manual_cases_digest(cases: Any, rule_contract_digest: str = "") -> str:
    """Bind a recorded approval to the exact case definitions and rule version."""
    return hashlib.sha256(json.dumps({"cases": cases, "rule_contract_digest": rule_contract_digest},
                                     ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _items(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [copy.deepcopy(item) for item in value if isinstance(item, dict)]


def _signature(item: dict[str, Any]) -> str:
    return json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)


def _compound_command(command: str) -> bool:
    """Identify batch syntax without executing it or guessing step outcomes."""
    if "\n" in command or "\r" in command:
        return True
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split, lexer.commenters = True, ""
        return any(word and all(char in ";&|" for char in word) for word in lexer)
    except ValueError:
        # An unparseable historical command cannot establish narrowed coverage.
        return True


def _same_check(old: dict[str, Any], new: dict[str, Any]) -> bool:
    requests = []
    for item in (old, new):
        worktree = _context(item.get("verification_context")).get("worktree")
        requests.append(check_specs.request(item, Path(worktree) if worktree else None))
    if "spec" in old or "spec" in new or any(request is not None for request in requests):
        # Known fixed-runner identities apply to historical commands as well as
        # specs. A new maintenance scan cannot replace a business failure merely
        # by reusing its display ID/scope; invalid specs never fall back.
        if requests[0] is None or requests[0] != requests[1]:
            # A composite command also covers its later steps. Recognizing
            # only its first runner cannot establish which step failed or
            # prove that a narrower rerun covered the whole obligation.
            return False
    commands = [_text(item.get("command")) for item in (old, new)]
    if (not any(request is not None for request in requests)
            and any(_compound_command(command) for command in commands) and commands[0] != commands[1]):
        # Unknown compound records have no per-step provenance. Their shared
        # display identity cannot prove that a subset or a different batch
        # reran the failed steps; an exact complete rerun remains replaceable.
        return False
    old_id, new_id = _text(old.get("check_id")), _text(new.get("check_id"))
    old_scope, new_scope = _text(old.get("scope")), _text(new.get("scope"))
    if old_id and new_id:
        # An explicit reference cannot make a different check or platform pass.
        # Match the exact approved pair, as task_rules and the recovery ledger
        # do. Presentation trimming must not retire another scope's failure.
        return old.get("check_id") == new.get("check_id") and old.get("scope") == new.get("scope")
    if not old_id and new_id:
        supersedes = new.get("supersedes")
        return (
            (
                isinstance(supersedes, list)
                and legacy_check_id(old.get("check")) in supersedes
                or old.get("status") != "failed"
                and legacy_check_id(old.get("check")) == legacy_check_id(new.get("check"))
            )
            and (not old_scope or old_scope == new_scope)
        )
    # Same-name legacy failures still need explicit migration plus new evidence.
    return not old_id and not new_id and legacy_check_id(old.get("check")) == legacy_check_id(new.get("check"))


def _new_run_evidence(old: dict[str, Any], new: dict[str, Any]) -> bool:
    context = _context(new.get("verification_context"))
    old_context = _context(old.get("verification_context"))
    return bool(
        _text(new.get("check_id"))
        and _text(new.get("scope"))
        and _text(new.get("command"))
        and _text(new.get("evidence"))
        and context.get("run_id")
        and context.get("source_revision")
        and context.get("run_id") != old_context.get("run_id")
        and (
            not old_context.get("worktree")
            or context.get("worktree") == old_context["worktree"]
        )
    )


def _can_replace(old: dict[str, Any], new: dict[str, Any]) -> bool:
    if not _same_check(old, new):
        return False
    old_status, new_status = old.get("status"), new.get("status")
    if old_status == "failed":
        if new_status == "passed":
            return _new_run_evidence(old, new)
        # Preserve all failures from one run; list order is not execution order.
        if new_status == "failed":
            return _new_run_evidence(old, new)
        return False
    if new_status == "skipped" and old_status == "passed":
        return False
    return new_status in {"passed", "failed", "skipped"}


def _retain_current_passes(items: list[dict[str, Any]], context: Any,
                           history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A non-run does not invalidate an unchanged, fully bound completed check.

    Retain the original passing receipt verbatim; do not stamp it with this
    round's provenance. Failed or unknown evidence never takes this route.
    All omitted non-run records remain in history, including their own run.
    """
    retained = []
    for item in items:
        if (item.get("status") != "skipped" or not _text(item.get("check_id"))
                or not _text(item.get("scope"))):
            retained.append(item)
            continue
        same = [row for row in items if _same_check(row, item)
                and row.get("check_id") == item["check_id"] and row.get("scope") == item["scope"]]
        current = context_for_check(context, item)
        receipt = next((row for row in same if row.get("status") == "passed"
                        and _text(row.get("evidence")) and current.get("rule_contract_digest")
                        and current.get("reuse_context_revision")
                        and (row.get("verification_context") or {}).get("reuse_context_revision")
                            == current["reuse_context_revision"]
                        and evidence_freshness(row.get("verification_context"), current,
                                               require_run=True)["status"] == "current"), None)
        if receipt is None or any(row.get("status") == "failed" for row in same):
            retained.append(item)
            continue
        record = {"item": copy.deepcopy(item), "disposition": "not_rerun_current_evidence",
                  "reused_record_id": hashlib.sha256(_signature(receipt).encode()).hexdigest(),
                  "reused_context": copy.deepcopy(receipt["verification_context"])}
        if record not in history:
            history.append(record)
    return retained


def merge_verification(
    previous: Any,
    updates: Any,
    *,
    context: dict[str, Any] | None = None,
    history: Any = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (effective items, accumulated superseded history), without a cap.

    context is server-owned and applies only to this round's updates.  Its
    run_id must identify a completed execution, and source_revision must include
    the relevant dirty-source fingerprint, not just HEAD.  Both are required to
    retire an earlier failure.  Empty context safely retains failures.

    A passed result needs a stable ID, a matching scope, an actually run command,
    and concrete evidence (e.g. exit/output/log reference).  Renaming a legacy
    check requires its legacy_check_id in supersedes.  Skipping, a repeated
    report from the same run, or changing display text never resolves a failure.
    Each replaced item is retained with the replacement and its run context.
    """
    effective = _items(previous)
    archived = _items(history)
    for incoming in _items(updates):
        # Never accept a model-supplied fingerprint or run identity as provenance.
        incoming.pop("verification_context", None)
        supplied_context = context_for_check(context, incoming)
        if supplied_context:
            incoming["verification_context"] = copy.deepcopy(supplied_context)
        if any(_signature(item) == _signature(incoming) for item in effective):
            continue
        retained: list[dict[str, Any]] = []
        for old in effective:
            if _can_replace(old, incoming):
                archived.append({
                    "item": copy.deepcopy(old),
                    "superseded_by": verification_identity(incoming),
                    "replacement_status": incoming.get("status"),
                    "replacement_context": copy.deepcopy(supplied_context),
                })
            else:
                retained.append(old)
        # Newest reports first for presentation. Existing unresolved results stay.
        effective = [incoming, *retained]
    return _retain_current_passes(effective, context, archived), archived
