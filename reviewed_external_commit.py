"""Match an externally committed task checkout to a recorded independent review."""
from datetime import datetime
import hashlib
import os
from pathlib import Path
import stat
import subprocess

import blocker_recovery
import task_rules
import verification_results


def _git(root, *args):
    return subprocess.run(["git", "--no-optional-locks", "--no-replace-objects", *args], cwd=root,
                          check=True, capture_output=True, timeout=30).stdout


def _review_inputs(task, record):
    """Only a recorded scope-check decision on this candidate may follow its review."""
    current = blocker_recovery.latest_user_inputs(task, limit=40)
    candidate = record["candidate"]
    if current == candidate["user_inputs"]:
        return task
    execution = task["execution"]
    choices = [execution.get("lastRecoveryChoice"), *(execution.get("recoveryChoiceHistory") or [])]
    basis = candidate["context"]
    allowed = {(choice["time"], choice.get("note") or "", choice["label"]) for choice in choices
               if choice and choice.get("id") == "scope_check" and choice.get("context") == "implementation"
               and choice.get("revision") and choice.get("time") and choice.get("label")}

    def is_scope_decision(event):
        answers = event.get("answers") or {}
        context = event.get("context") or {}
        return (event.get("role") == "user" and event.get("source") == "execution"
                and set(answers) == {"recovery_choice"}
                and (event.get("time"), event.get("note"), answers["recovery_choice"]) in allowed
                and datetime.fromisoformat(event["time"]) > datetime.fromisoformat(record["finishedAt"])
                and all(context.get(key) == basis[key] for key in ("worktree", "head", "code_digest")))

    history = [row for row in task.get("userInputHistory", []) if not is_scope_decision(row)]
    adjusted = {**task, "userInputHistory": history}
    return adjusted if blocker_recovery.latest_user_inputs(adjusted, limit=40) == candidate["user_inputs"] else None


def _matches_git(root, head, candidate, plan_path, *, retained=()):
    basis = candidate["context"]
    parents = _git(root, "rev-list", "--parents", "-n", "1", head).decode().split()
    if parents != [head, basis["head"]]:
        return False
    paths = {os.fsdecode(path) for path in _git(root, "diff-tree", "-r", "--no-renames", "--name-only",
                                                "--no-commit-id", "-z", basis["head"], head).split(b"\0") if path}
    scope = set(candidate["scope"])
    fingerprints = candidate["scope_fingerprints"]
    if (not scope or scope != set(fingerprints) or paths != set(basis["changed_files"])
            or not scope <= paths or paths - scope - {plan_path}):
        return False
    observed = committed_snapshot(root, head, paths, retained=retained)
    return observed is not None and all(fingerprints[path] == observed[path] for path in scope)


def committed_snapshot(root, head, paths, *, retained=()):
    """Read only checkout bytes proven identical to the named Git tree."""
    flags = _git(root, "ls-files", "-v", "-z").split(b"\0")
    if any(row[:1].islower() or row[:1] == b"S" for row in flags if row):
        return None
    dirty = _git(root, "-c", "core.fileMode=true", "status", "--porcelain=v1", "-z",
                 "--untracked-files=all", "--ignore-submodules=none")
    if dirty and (not retained or any(row[:1] not in {b" ", b"?"} or os.fsdecode(row[3:]) not in retained
                                      for row in dirty.split(b"\0") if row)):
        return None

    # A clean status can hide an assume-unchanged file, or a mode/content filter.
    # Check the actual committed blob and its local counterpart for every changed path.
    tree = {}
    specs = [":(literal)" + path for path in sorted(paths)]
    for entry in _git(root, "ls-tree", "-r", "-z", head, "--", *specs).split(b"\0"):
        if entry:
            meta, path = entry.split(b"\t", 1)
            mode, kind, oid = meta.split()
            tree[os.fsdecode(path)] = (mode, kind, oid)
    observed = {}
    for relative in paths:
        path = root / relative
        if path.parent.resolve() != path.parent:
            return None
        if relative not in tree:
            if os.path.lexists(path):
                return None
            digest = hashlib.sha256(b"missing")
        else:
            mode, kind, oid = tree[relative]
            info = path.lstat()
            if kind != b"blob":
                return None
            if stat.S_ISLNK(info.st_mode):
                data, actual_mode, prefix = os.fsencode(os.readlink(path)), b"120000", b"symlink\0"
            elif stat.S_ISREG(info.st_mode):
                data = path.read_bytes()
                actual_mode, prefix = (b"100755" if info.st_mode & 0o111 else b"100644"), b""
            else:
                return None
            if mode != actual_mode or _git(root, "cat-file", "blob", oid.decode()) != data:
                return None
            digest = hashlib.sha256(str(info.st_mode).encode("ascii") + prefix + data)
        observed[relative] = digest.hexdigest()
    return observed


def _review_passed(c, task, record):
    report, receipt = record.get("report") or {}, record.get("receipt") or {}
    if (record.get("taskId") != task["id"] or record.get("status") != "complete"
            or not record.get("finishedAt") or not record.get("checks") or record.get("observed") != record["checks"]
            or report.get("verdict") != "pass" or report.get("findings") != []
            or receipt.get("sessionSlot") != "review" or not receipt.get("runId") or not receipt.get("threadId")
            or not receipt.get("finishedAt") or type(receipt.get("toolCompletions")) is not int
            or receipt["toolCompletions"] < 1 or c.current_review_binding(task, report)):
        return False
    reviews = [run for run in (task.get("knowledgeUsage") or {}).get("runs", []) if run.get("stage") == "review"]
    if not reviews:
        return False
    run = reviews[-1]
    return (run.get("id") == receipt["runId"] and run.get("threadId") == receipt["threadId"]
            and run.get("status") == "completed" and run.get("outputApplied") is True)


def find_review(c, task, status):
    """Return the last reviewed receipt only when its files and approval still match HEAD."""
    try:
        execution = task.get("execution") or {}
        records = execution.get("evidenceReviewRuns") or []
        if not records or status.get("entries") != [] or task_rules.validate_binding(task):
            return None
        for later in (execution.get("review"), execution.get("previousReview"),
                      (execution.get("commitBusinessRecheck") or {}).get("review")):
            if later and (later.get("findings") or later.get("verdict") != "pass"):
                return None
        record = records[-1]
        if not _review_passed(c, task, record):
            return None
        candidate = record["candidate"]
        root = Path(task["worktree"]["path"]).resolve()
        if (Path(candidate["context"]["worktree"]).resolve() != root or status["branch"] != task["worktree"]["branch"]
                or not status["branch"] or not status["head"] or candidate.get("repair")):
            return None
        actual = c.git_status(root)
        if any(status.get(k) != actual[k] for k in ("branch", "head", "digest", "entries")):
            return None
        adjusted = _review_inputs(task, record)
        plan = task.get("plan") or {}
        relative = (task.get("paths") or {}).get("planRelative")
        if (not plan.get("approved") or adjusted is None
                or relative and plan.get("finalPath") and (root / relative).resolve() != (root / plan["finalPath"]).resolve()
                or not _matches_git(root, status["head"], candidate, relative)):
            return None
        with verification_results.source_snapshot_scope():
            current = c.required_check_review_binding(adjusted, status, candidate["scope"])
        # The review's full source revision includes the worktree Plan. Compare
        # every business/source binding, including the independent Plan digest.
        for key in ("result_fingerprint", "completion_blockers", "scope_fingerprints"):
            current.pop(key)
        expected = {k: v for k, v in candidate.items() if k != "scope_fingerprints"}
        if not expected.get("source_revision") or not expected.get("evidence_context"):
            return None
        for value in (current, expected):
            value["context"] = {k: v for k, v in value["context"].items()
                                if k not in ("head", "changed_files", "code_digest")}
        if current != expected:
            return None
        final = c.git_status(root)
        if all(final[key] == actual[key] for key in ("branch", "head", "digest", "entries")):
            return record
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError, c.WorkflowError):
        pass
    return None
