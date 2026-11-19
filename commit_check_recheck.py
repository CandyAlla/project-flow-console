"""Explicitly re-observe fixed maintenance checks on current task bytes.

Original execution ownership fingerprints and check results are immutable here.
Receipts support committed owned files or an explicit server-bound repair view.
Neither grants Stage permission, adopts ownership, or supplies a runtime pass.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import subprocess
from pathlib import Path

import baseline_log_checks
import baseline_ending_checks
import blocker_recovery
import check_specs
import commit_repair_scope
import task_rules
import verification_results


KIND = "committed_maintenance_recheck"
WORKING_KIND = "working_tree_maintenance_recheck"


def source_signature(task: dict) -> str:
    execution = task.get("execution") or {}
    values = {key: execution.get(key) for key in (
        "taskChangedFiles", "taskMixedChangedFiles", "taskChangedFileFingerprints",
        "roundChangedFiles", "result", "review", "completionBlockers", "status", "flowMode",
    )}
    plan = task.get("plan") or {}
    values["plan"] = {key: plan.get(key) for key in ("approved", "result", "markdown", "finalPath")}
    values["worktree"] = (task.get("worktree") or {}).get("path")
    return hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _maintenance_paths(task: dict) -> set[str]:
    execution = task.get("execution") or {}
    owned = set(execution.get("taskChangedFiles") or []) - set(execution.get("taskMixedChangedFiles") or [])
    original = execution.get("taskChangedFileFingerprints") or {}
    paths = {path for path in owned if isinstance(path, str) and (
        path.startswith("Doc/logs/") and path.endswith(".md")
        or not path.lower().startswith(("doc/", "docs/")) and Path(path).suffix in baseline_log_checks._CODE_SUFFIXES
    )}
    if (not paths or not paths <= original.keys()
            or any(not isinstance(original.get(path), str) or not re.fullmatch(r"[a-f0-9]{64}", original[path]) for path in paths)):
        raise ValueError("缺少原执行阶段确认的代码和任务日志归属，不能重新核实。")
    return paths


def committed_fingerprints(task: dict, context: dict) -> dict[str, str]:
    root = Path(context["worktree"]).resolve()
    paths = _maintenance_paths(task)
    dirty = paths & set(context.get("changed_files") or [])
    if dirty:
        raise ValueError("本任务文件仍有未提交改动，请先核对当前版本：" + "、".join(sorted(dirty)[:3]))
    index_check = baseline_log_checks._run(
        ["git", "diff", "--cached", "--quiet", context["head"], "--", *[f":(literal){path}" for path in sorted(paths)]], root)
    if index_check.returncode:
        raise ValueError("本任务文件的暂存区与当前 HEAD 不一致，请先核对暂存或重命名改动。")
    fingerprints = {}
    for path in sorted(paths):
        # Reject missing files, links, untracked files and bytes outside HEAD.
        content = baseline_log_checks._head_bytes(root, context["head"], path)
        mode = (root / path).lstat().st_mode
        fingerprints[path] = hashlib.sha256(str(mode).encode("ascii") + content).hexdigest()
    return fingerprints


def _working_scope(task: dict, snapshot: dict) -> dict:
    """Bind to the server's explicit repair run, never an Agent's report fields."""
    record = (task.get("execution") or {}).get("commitBusinessRecheck") or {}
    if (not isinstance(snapshot, dict) or not isinstance(record, dict) or record.get("mode") != "working_tree"
            or record.get("status") not in {"queued", "running", "complete"}
            or not record.get("runId") or record.get("repairScope") != snapshot):
        raise ValueError("缺少当前业务复核绑定的显式修复范围，不能观察工作区维护检查。")
    return record


def working_fingerprints(task: dict, context: dict, snapshot: dict) -> dict[str, str]:
    """Observe selected repair bytes and committed bytes of other owned inputs.

    The caller may prepare an adopted *copy* for fixed maintenance assessors.
    This function cannot adopt ownership, mark a business check passed, or grant
    Stage permission. Even that copy must carry the exact server scope history.
    """
    _working_scope(task, snapshot)
    basis = commit_repair_scope.stable_basis(snapshot)
    root = Path(context["worktree"]).resolve()
    if (str(root) != basis["worktree"] or context.get("head") != basis["head"]
            or set(context.get("changed_files") or []) != set(basis["paths"])):
        raise ValueError("当前维护检查上下文与完整修复范围不一致。")
    commit_repair_scope.require_adopted(task, snapshot)
    commit_repair_scope.validate_files(task, snapshot, allow_adopted=True)
    execution = task.get("execution") or {}
    owned = set(execution.get("taskChangedFiles") or []) - set(execution.get("taskMixedChangedFiles") or [])
    selected = set(basis["paths"])
    if not selected <= owned:
        raise ValueError("维护检查候选尚未绑定完整受审文件范围。")
    paths = _maintenance_paths(task)
    clean = paths - selected
    if clean:
        index = baseline_log_checks._run(
            ["git", "diff", "--cached", "--quiet", context["head"], "--",
             *[f":(literal){path}" for path in sorted(clean)]], root)
        if index.returncode:
            raise ValueError("非修复范围的任务文件暂存区与 HEAD 不一致。")
    fingerprints = dict(basis["fingerprints"])
    for path in sorted(clean):
        content = baseline_log_checks._head_bytes(root, context["head"], path)
        mode = (root / path).lstat().st_mode
        fingerprints[path] = hashlib.sha256(str(mode).encode("ascii") + content).hexdigest()
    # Head/selected/full-tree bytes must still match after reading the committed
    # inputs. The caller separately binds and rechecks its raw Git context.
    commit_repair_scope.validate_files(task, snapshot, allow_adopted=True)
    return fingerprints


def working_receipt(task: dict, context: dict, snapshot: dict, *, at: str = "") -> dict:
    """Create a fixed-maintenance-only receipt for this explicit repair run."""
    record = _working_scope(task, snapshot)
    return {"kind": WORKING_KIND, "taskId": task["id"], "at": at,
            "basis": copy.deepcopy(context), "sourceSignature": source_signature(task),
            "runId": record["runId"], "repairScope": copy.deepcopy(snapshot),
            "fingerprints": working_fingerprints(task, context, snapshot)}


def _completed_repair_matches(task: dict, record: dict, context: dict, root: Path) -> bool:
    """Completed evidence follows the reviewed bytes across an external commit."""
    basis = record.get("basis") or {}
    review = (task.get("execution") or {}).get("review") or {}
    if (not record.get("completedAt") or record.get("review") != review
            or review.get("verdict") != "pass" or review.get("findings")
            or task_rules.review_binding(task)
            or basis.get("worktree") != str(root)
            or basis.get("plan_revision") != context.get("plan_digest")
            or basis.get("rule_contract_digest") != task_rules.current_digest(task)):
        return False
    excluded = []
    plan, paths = task.get("plan") or {}, task.get("paths") or {}
    for value in (plan.get("finalPath") or paths.get("planRelative"),
                  plan.get("htmlPath") or paths.get("htmlRelative")):
        if value:
            path = Path(value) if Path(value).is_absolute() else root / value
            if path.resolve().is_relative_to(root):
                excluded.append(str(path.resolve().relative_to(root)))
    return basis.get("source_revision") == verification_results.source_fingerprint(root, excluded)


def _repair_candidate(task: dict, context: dict) -> dict:
    """Project committed history into a private fixed-maintenance observation.

    A repair can start on already merged commits whose original ownership hashes
    predate that merge. Only clean historical files equal to HEAD are observed
    afresh. Every dirty path must retain controller-recorded ownership and bytes;
    model changed_files never grants ownership, and no provenance is persisted.
    """
    try:
        execution = task.get("execution") or {}
        record = execution.get("commitBusinessRepair") or {}
        if (record.get("status") not in {"pending", "complete"} or not record.get("sourceRunId")
                or task.get("archivedAt") or not task_rules.current_digest(task)
                or task_rules.validate_binding(task)
                or record.get("ruleContractDigest") != task_rules.current_digest(task)):
            return task
        origins = [row for row in execution.get("commitBusinessRecheckHistory") or []
                   if isinstance(row, dict) and row.get("runId") == record["sourceRunId"]]
        if len(origins) != 1:
            return task
        origin = origins[0]
        start = origin.get("basis") or {}
        root = Path(context["worktree"]).resolve()
        # First-version markers lack startClean/startBasis; only their archived
        # validated receipt can prove the clean start. Today's files cannot.
        if (origin.get("status") != "needs_attention" or origin.get("mode") == "working_tree"
                or start.get("changed_files") != [] or record.get("startClean", True) is not True
                or not record.get("head") or start.get("head") != record["head"]
                or start.get("worktree") != str(root)
                or root != Path(task["worktree"]["path"]).resolve()
                or start.get("rule_contract_digest") != record["ruleContractDigest"]
                or "startBasis" in record and record["startBasis"] != start):
            return task
        if record["status"] == "pending":
            if context.get("head") != record["head"]:
                return task
        elif not _completed_repair_matches(task, record, context, root):
            return task
        git = commit_repair_scope._ReadOnlyGitContext
        before = git.git_status(root)
        dirty = {row["path"] for row in before["entries"]}
        if (before["head"] != context.get("head") or dirty != set(context.get("changed_files") or [])
                or git.unfinished_git_operation(root)
                or any(row.get("originalPath") or row.get("code") not in {" M", "M ", "MM", "A ", "AM", "??"}
                       for row in before["entries"])):
            return task
        flags = baseline_log_checks._git(root, "ls-files", "-v", "-z").split(b"\0")
        if any(row[:1].islower() or row[:1].upper() == b"S" for row in flags if row):
            return task
        owned = set(execution.get("taskChangedFiles") or [])
        mixed = set(execution.get("taskMixedChangedFiles") or [])
        fingerprints = execution.get("taskChangedFileFingerprints") or {}
        if not dirty <= owned - mixed:
            return task
        def fingerprint(path):
            file = baseline_log_checks._safe_path(root, path)
            initial = file.stat()
            content = file.read_bytes()
            final = file.stat()
            if (initial.st_mode, initial.st_size, initial.st_mtime_ns, initial.st_ino) != (
                    final.st_mode, final.st_size, final.st_mtime_ns, final.st_ino):
                raise ValueError("Repair input changed while reading")
            return hashlib.sha256(str(initial.st_mode).encode("ascii") + content).hexdigest()
        if any(fingerprints.get(path) != fingerprint(path) for path in dirty):
            return task
        full_source = verification_results.source_fingerprint(root)
        clean = _maintenance_paths(task) - dirty
        if not clean:
            return task
        index = baseline_log_checks._run(
            ["git", "diff", "--cached", "--quiet", before["head"], "--",
             *[f":(literal){path}" for path in sorted(clean)]], root)
        if index.returncode:
            return task
        observed = {}
        for path in sorted(clean):
            baseline_log_checks._head_bytes(root, before["head"], path)
            observed[path] = fingerprint(path)
        if (git.git_status(root) != before
                or verification_results.source_fingerprint(root) != full_source
                or any(fingerprints.get(path) != fingerprint(path) for path in dirty)):
            return task
        result = copy.deepcopy(task)
        result["execution"]["taskChangedFileFingerprints"] = {**fingerprints, **observed}
        return result
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return task


def candidate(task: dict, context: dict) -> dict:
    """Consume only a current server-generated receipt, never Agent fields."""
    receipt = (task.get("execution") or {}).get("commitCheckRecheck") or {}
    if (not isinstance(receipt, dict) or receipt.get("kind") not in {KIND, WORKING_KIND}
            or receipt.get("taskId") != task.get("id")
            or receipt.get("sourceSignature") != source_signature(task)
            or not blocker_recovery.same_recheck_basis({"baseline": receipt.get("basis")}, context)):
        return _repair_candidate(task, context)
    try:
        if receipt["kind"] == WORKING_KIND:
            record = _working_scope(task, receipt.get("repairScope"))
            if receipt.get("runId") != record["runId"]:
                return task
            observed = working_fingerprints(task, context, receipt["repairScope"])
        else:
            observed = committed_fingerprints(task, context)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return task
    if observed != receipt.get("fingerprints"):
        return task
    result = copy.deepcopy(task)
    result["execution"]["taskChangedFileFingerprints"] = {
        **result["execution"]["taskChangedFileFingerprints"], **observed,
    }
    return result


def _supported_checks(c, checks: list, root: Path) -> list[tuple]:
    """Identify fixed registered runners, never execute a ledger command."""
    supported = []
    for field, _, assessor, guard in c.BASELINE_CHECK_ASSESSORS:
        kind = getattr(assessor, "KIND", "")
        for check in checks:
            if not isinstance(check, dict) or check.get("status") != "failed":
                continue
            request = check_specs.request(check, root) or {}
            if (kind == baseline_log_checks.KIND and request.get("type") == check_specs.LOG_TYPE
                    or kind == "unrelated_skill_health_baseline" and request.get("type") == check_specs.SKILL_TYPE
                    or assessor is baseline_ending_checks and baseline_ending_checks._candidate(check)):
                supported.append((field, assessor, guard, check))
    return supported


def _ending_evidence_missing(c, task: dict, context: dict, supported: list[tuple]) -> bool:
    """A fingerprint receipt is not an observation of the ending assertions.

    Older receipts can predate this runner or a supported checker version.
    Every exact ending row still needs a fresh observation, including ignored
    package inputs and the latest user scope. No runner is executed here.
    """
    ending = [entry for entry in supported if entry[1] is baseline_ending_checks]
    if not ending:
        return False
    field, assessor, guard, _ = ending[0]
    assessment = c.current_baseline_assessment(task, field, assessor, guard)
    return not assessment or any(not assessor.matches(check, assessment, context)
                                 for _, _, _, check in ending)


def refresh_if_needed(c, task_id: str, expected_digest: str) -> None:
    """Refresh only fixed maintenance evidence as part of confirming a commit.

    This neither re-reviews changed code nor adopts new Stage ownership. The
    existing readiness gate still checks every real failure and runtime case.
    """
    task = c.get_task_state_copy(task_id)
    execution = task.get("execution") or {}
    review = execution.get("review") or {}
    if (task.get("acceptanceMode") != "device_after_commit" or task.get("activeJob") or task.get("archivedAt")
            or (task.get("git") or {}).get("committed") or execution.get("status") != "complete"
            or not (review.get("verdict") == "pass" or execution.get("flowMode") == "fast" and review.get("verdict") == "skipped")):
        return
    c.ensure_flow_action_allowed(task, "commit/confirm-manual")
    root = Path(task["worktree"]["path"])
    checks = (execution.get("result") or {}).get("verification") or []
    supported = _supported_checks(c, checks, root)
    if not supported:
        return
    status = c.git_status(root)
    if status["digest"] != expected_digest:
        raise c.WorkflowError("Git 状态已变化，未确认人工 Commit；请刷新当前版本后重试。")
    context = c.execution_recheck_context(task, status)
    ending_missing = _ending_evidence_missing(c, task, context, supported)
    if not ending_missing and candidate(task, context) is not task:
        return
    try:
        observed = committed_fingerprints(task, context)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        # Dirty, missing or unowned files are not permission to adopt new bytes.
        return
    original = execution.get("taskChangedFileFingerprints") or {}
    if not ending_missing and all(original.get(path) == fingerprint for path, fingerprint in observed.items()):
        return
    refresh(c, task_id, expected_digest, project_result=False)


def refresh(c, task_id: str, expected_digest: str, *, project_result: bool = True) -> dict:
    with c.GIT_WRITE_LOCK, c.checkout_git_operation(task_id):
        task = c.get_task_state_copy(task_id)
        c.ensure_flow_action_allowed(task, "commit/confirm-manual")
        execution = task.get("execution") or {}
        review = execution.get("review") or {}
        if task.get("activeJob") or task.get("archivedAt"):
            raise c.WorkflowError("任务正在执行或已归档，不能重新核实提交检查。")
        if execution.get("status") != "complete" or not (review.get("verdict") == "pass" or
                execution.get("flowMode") == "fast" and review.get("verdict") == "skipped"):
            raise c.WorkflowError("请先完成实施、自检或 Code Review，再重新核实提交检查。")
        worktree = Path(task["worktree"]["path"])
        status = c.git_status(worktree)
        if status["digest"] != expected_digest:
            raise c.WorkflowError("Git 状态已变化，未重新核实；请刷新 Git 状态后重试。")
        if c.unfinished_git_operation(worktree):
            raise c.WorkflowError("存在未完成的 Git 操作，请先处理后再重新核实。")
        context = c.execution_recheck_context(task, status)
        try:
            observed = committed_fingerprints(task, context)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            raise c.WorkflowError("无法核对当前已提交版本：" + str(exc)) from exc
        receipt = {"kind": KIND, "taskId": task_id, "at": c.now_iso(), "basis": context,
                   "sourceSignature": source_signature(task), "fingerprints": observed}
        execution["commitCheckRecheck"] = receipt
        # Executes only the existing fixed, read-only maintenance scanners.
        c.blocking_verification_checks(task, execution.get("result") or {})
        after = c.execution_recheck_context(task, c.git_status(worktree))
        if not blocker_recovery.same_recheck_basis({"baseline": context}, after):
            raise c.WorkflowError("核实期间代码、Plan 或附件发生变化，结果未采用；请刷新后重试。")
        with c.mutate_task(task_id) as live:
            if live.get("activeJob") or live.get("archivedAt") or source_signature(live) != receipt["sourceSignature"]:
                raise c.WorkflowError("核实期间任务状态发生变化，结果未采用。")
            c.ensure_flow_action_allowed(live, "commit/confirm-manual")
            if not blocker_recovery.same_recheck_basis({"baseline": context},
                    c.execution_recheck_context(live, c.git_status(worktree))):
                raise c.WorkflowError("保存前检测到代码、Plan 或附件变化，核实结果未采用。")
            history = live["execution"].setdefault("commitCheckRecheckHistory", [])
            previous = live["execution"].get("commitCheckRecheck")
            if previous:
                history.append(copy.deepcopy(previous))
            live["execution"]["commitCheckRecheck"] = receipt
            for field, _, _, _ in c.BASELINE_CHECK_ASSESSORS:
                live["execution"].pop(field, None)
                if execution.get(field):
                    live["execution"][field] = execution[field]
            if execution.get("checkResults"):
                live["execution"]["checkResults"] = execution["checkResults"]
            live["git"] = {**c.decorate_git_status_for_task(live, status), "committed": False, "commitId": ""}
            counts = (execution.get("checkResults") or {}).get("counts") or {}
            c.add_event(live, f"已重新核实当前提交 {status['head'][:12]} 的维护检查；"
                        f"仍阻塞 {counts.get('blocking', 0)} 项、独立维护提示 {counts.get('notice', 0)} 项。"
                        "历史结果、原文件归属及运行待验项保留；未执行 Git 写操作。", "info")
        return c.get_task_copy(task_id) if project_result else c.get_task_state_copy(task_id)
