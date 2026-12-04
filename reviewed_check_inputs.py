"""Closed-input observers used by fixed historical checkers. Callers supply reviewed source constants."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import baseline_log_checks as logs
import task_rules
import verification_results


def digest(mapping):
    return hashlib.sha256(json.dumps(mapping, sort_keys=True).encode()).hexdigest()


def git_bytes(root, *args):
    return logs._git(root, "--no-replace-objects", *args)


def snapshot(root, paths, *, start, delta, destination=None, head=None):
    current = git_bytes(root, "rev-parse", "HEAD").decode().strip()
    if head and current != head:
        raise ValueError("Candidate HEAD changed")
    flags = git_bytes(root, "ls-files", "-v", "-z").split(b"\0")
    if any(entry and (entry[:1].islower() or entry[:1] == b"S") for entry in flags):
        raise ValueError("Git hides working changes")
    untracked = git_bytes(root, "ls-files", "--others", "--exclude-standard", "-z")
    if current != start:
        git_bytes(root, "merge-base", "--is-ancestor", start, current)
        # The device will receive the commit, not any local repairs on top of it.
        dirty = (git_bytes(root, "diff", "--no-ext-diff", "--name-only", "-z", current) + untracked).split(b"\0")
        if any(path and (not path.startswith(b"Doc/") or os.fsdecode(path) in paths) for path in dirty):
            raise ValueError("Committed candidate differs from the reviewed working code")
    staged = git_bytes(root, "diff", "--cached", "--no-ext-diff", "--name-only", "-z")
    if staged:
        unstaged = git_bytes(root, "diff", "--no-ext-diff", "--name-only", "-z")
        if set(staged.split(b"\0")[:-1]) & set(unstaged.split(b"\0")[:-1]):
            raise ValueError("Mixed staged/working content")
    changes = (git_bytes(root, "diff", "--no-ext-diff", "--name-only", "-z", start) + untracked).decode().split("\0")
    # Documentation-only task records may change. The imported audit library is independently bound.
    changes = {path for path in changes if path and not path.startswith("Doc/")}
    manifest = {}
    modes = {}
    for path in sorted(paths | changes):
        source = logs._safe_path(root, path)
        data = source.read_bytes()
        manifest[path] = hashlib.sha256(data).hexdigest()
        modes[path] = source.stat().st_mode & 0o111
        if destination is not None and path in paths:
            target = destination / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

    if digest({p: manifest[p] for p in changes}) != delta:
        raise ValueError("Unreviewed code or checker change")
    return digest([manifest, modes]), sorted(paths)


def observe_snapshots(root, paths, head, *, start, capture, manifest, added_paths, program, inputs, timeout=45):
    if type(timeout) is not int or not 0 < timeout <= 150:
        raise ValueError("Invalid snapshot observation timeout")
    observed = {}
    gitdir = git_bytes(root, "rev-parse", "--absolute-git-dir").decode().strip()
    env = {"PATH": "/Library/Developer/CommandLineTools/usr/bin:/usr/bin:/bin", "GIT_DIR": gitdir, "GIT_WORK_TREE": str(root),
           "GIT_NO_REPLACE_OBJECTS": "1", "GIT_OPTIONAL_LOCKS": "0", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_PAGER": "cat", "LC_ALL": "C"}
    objects = git_bytes(root, "rev-parse", "--path-format=absolute", "--git-path", "objects").decode().strip()
    for phase in ("task_start", "current"):
        run_env = dict(env)
        with tempfile.TemporaryDirectory(prefix="pfc-reviewed-checks-") as directory:
            snapshot = Path(directory)
            if phase == "current":
                captured, copied_paths = capture(root, destination=snapshot, head=head)
                if captured != manifest or sorted(paths) != copied_paths:
                    raise ValueError("Unreviewed inputs in the isolated snapshot")
            else:
                # The historical checker reads HEAD to resolve inherited code. A later task
                # commit must never change its view of the original start.
                detached = snapshot / ".git"
                (detached / "refs").mkdir(parents=True)
                (detached / "objects").mkdir()
                (detached / "HEAD").write_text(start + "\n")
                run_env.update(GIT_DIR=str(detached), GIT_OBJECT_DIRECTORY=objects, GIT_WORK_TREE=directory)
                for path in paths:
                    if path in added_paths:
                        continue
                    target = snapshot / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(git_bytes(root, "show", start + ":" + path))
            proc = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", program, directory], cwd=directory,
                                  env=run_env, input=json.dumps(inputs[phase]).encode(),
                                  capture_output=True, timeout=timeout, check=True)
            if proc.stderr or len(proc.stdout) > 16384:
                raise ValueError("Incomplete historical observation")
            observed[phase] = json.loads(proc.stdout)
    return observed


def implementation_basis(task, root):
    execution = task.get("execution") or {}
    attempt = execution.get("implementationAttempt") or {}
    final_plan = Path((task.get("plan") or {}).get("finalPath") or "").resolve().relative_to(root)
    allowed = {str(final_plan)}
    if (not str(final_plan).startswith("Doc/plans/") or str(root) != attempt.get("worktree")
            or not attempt.get("id") or not attempt.get("finishedAt") or not isinstance(attempt.get("beforeSnapshot"), dict)
            or set(attempt["beforeSnapshot"]) - allowed or set(execution.get("taskMixedChangedFiles") or []) - allowed
            or execution.get("taskUnattributedChangedFiles")):
        return None
    return logs._signature({key: attempt.get(key) for key in
                            ("id", "worktree", "beforeSnapshot", "afterSnapshot", "finishedAt")})


def current_context(task, root, basis):
    plan = task.get("plan") or {}
    paths = task.get("paths") or {}
    excluded = []
    for value in (plan.get("finalPath") or paths.get("planRelative"), plan.get("htmlPath") or paths.get("htmlRelative")):
        if value:
            try:
                excluded.append(str((root / value).resolve().relative_to(root)))
            except ValueError:
                pass
    return {"worktree": str(root), "source_revision": verification_results.source_fingerprint(root, excluded),
            "plan_revision": basis["plan_digest"], "rule_contract_digest": task_rules.current_digest(task)}
