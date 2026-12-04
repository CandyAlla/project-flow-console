"""Register explicitly reviewed, uncommitted bytes without changing any approval or check."""
from __future__ import annotations

import ast
import copy
import csv
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess

import approved_plan
import check_dependencies
import task_queue
import task_rules
import write_ownership


def _digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def _eligible(task):
    execution = task.get("execution") or {}
    worktree = task.get("worktree") or {}
    return bool(task.get("id") and task.get("stage") == "execute" and not task.get("archivedAt")
                and not task.get("manualCompletion") and not task.get("activeJob")
                and task.get("jobState") not in {"queued", "running"}
                and execution.get("status") in {"needs_attention", "interrupted", "partial", "error"}
                and execution.get("flowMode", "standard") == "standard"
                and execution.get("mode", "standard") == "standard" and isinstance(execution.get("result"), dict)
                and not (task.get("verification") or {}).get("approved")
                and not (task.get("git") or {}).get("committed")
                and (task.get("deviceAcceptance") or {}).get("status") not in {"queued", "running"}
                and worktree.get("status") == "ready" and worktree.get("path") and worktree.get("branch")
                and not task_rules.validate_binding(task))


def _safe_path(root, path):
    if (not isinstance(path, str) or any(ord(c) < 32 for c in path)
            or any(part.startswith(".") for part in path.split("/"))
            or write_ownership.relative_path(path, root) != path):
        return False
    return all(not (directory / ".git").exists() for directory in (root / path).parents
               if directory != root and root in directory.parents)


def _observe_file(root, path, fingerprint, *, capture=False):
    """Compare the exact regular-file mode+bytes against the controller's independent snapshot."""
    file = root / path
    if not _safe_path(root, path):
        return None
    before = file.lstat()
    if not stat.S_ISREG(before.st_mode) or (capture and before.st_size > 8 * 1024 * 1024):
        return None
    raw = hashlib.sha256()
    marked = hashlib.sha256(str(before.st_mode).encode("ascii"))
    data = bytearray()
    with file.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            raw.update(chunk)
            marked.update(chunk)
            if capture:
                if len(data) + len(chunk) > 8 * 1024 * 1024:
                    return None
                data.extend(chunk)
    after = file.lstat()
    if (marked.hexdigest() != fingerprint or not _safe_path(root, path)
            or (before.st_dev, before.st_ino, before.st_mode, before.st_size, before.st_mtime_ns)
            != (after.st_dev, after.st_ino, after.st_mode, after.st_size, after.st_mtime_ns)):
        return None
    return {"sha256": raw.hexdigest(), "bytes": after.st_size, "mode": after.st_mode}, data


_DATA = {".json", ".tsv", ".csv"}
_EVIDENCE_DIRS = {"fixtures", "evidence", "testdata", "test-data", "test_data", "__fixtures__"}
_SOURCE = {".py", ".js", ".ts", ".mjs", ".cjs", ".cs", ".go", ".rs", ".java", ".kt", ".swift", ".rb", ".sh"}


def _structured(path, data):
    value = data.decode("utf-8-sig")
    if path.suffix.lower() == ".json":
        return isinstance(json.loads(value), (dict, list))
    rows = csv.reader(io.StringIO(value), delimiter="\t" if path.suffix.lower() == ".tsv" else ",", strict=True)
    header = next(rows, [])
    return bool(header and all(col.strip() for col in header) and
                all(len(row) == len(header) for row in rows))


def _source_mentions(source_path, source, path, declarations):
    if not source:
        return False
    if source_path.endswith(".py"):
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError):
            return False
        # Resolve only literal directory constants and simple path composition.
        # No candidate code runs. Comments, unused source notes and docstrings
        # cannot supply the consumer of a new evidence file.
        constants = {}

        def literal_path(node):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return node.value
            if isinstance(node, ast.Name):
                return constants.get(node.id)
            if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Div)):
                left, right = literal_path(node.left), literal_path(node.right)
                if left is not None and right is not None:
                    return left + right if isinstance(node.op, ast.Add) else str(PurePosixPath(left) / right)
            return None

        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                constants[node.targets[0].id] = literal_path(node.value)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            if name not in {"open", "read", "load"} and not name.startswith(("read_", "load_")):
                continue
            args = [*node.args, *(kw.value for kw in node.keywords)]
            if isinstance(node.func, ast.Attribute):
                receiver = node.func.value
                if isinstance(receiver, ast.Call) and isinstance(receiver.func, ast.Name) and receiver.func.id == "Path":
                    args.extend(receiver.args)
            if any(literal_path(arg) == path for arg in args):
                return True
        return False
    # Other languages need an exact source + data path pair in a single approved
    # check declaration, in addition to the full literal in the consumer.
    return (any(source_path in group and path in group for group in declarations)
            and re.search(r"""(?P<quote>["'`])""" + re.escape(path) + r"""(?P=quote)""", source) is not None)


def _view(c, task):
    if not _eligible(task):
        return None
    plan = approved_plan.context(task)
    if plan["status"] != "approved_saved_body":
        return None
    worktree = task["worktree"]
    root = Path(worktree["path"]).resolve(strict=True)
    if c.unfinished_git_operation(root):
        return None
    status = c.git_status(root)
    if not status["branch"] or status["branch"] != worktree["branch"]:
        return None
    entries = {row["path"]: row for row in status["entries"]}
    if any("U" in row["code"] or row["code"] in {"AA", "DD"} for row in entries.values()):
        return None
    snapshot = c.worktree_change_snapshot(root)
    basis = c.execution_recheck_context(task, status)
    execution = task["execution"]
    owned = set(execution.get("taskChangedFiles") or [])
    previous = execution.get("taskChangedFileFingerprints") or {}
    excluded = set(execution.get("taskMixedChangedFiles") or []) | set(execution.get("taskUnattributedChangedFiles") or [])
    for key in ("planRelative", "htmlRelative"):
        value = (task.get("paths") or {}).get(key)
        if value:
            excluded.add(write_ownership.relative_path(value, root))
    excluded.add(write_ownership.relative_path((task.get("plan") or {}).get("finalPath"), root))
    trusted = {path for path in owned - excluded if re.fullmatch(r"[0-9a-f]{64}", str(previous.get(path, "")))}
    files = []
    sources = {}
    for path in sorted(trusted):
        entry = entries.get(path, {})
        if not snapshot.get(path) or entry.get("code") not in {" M", "??"}:
            continue
        capture = PurePosixPath(path).suffix.lower() in _SOURCE and path in plan["body"]
        if previous[path] == snapshot[path] and not capture:
            continue
        observed = _observe_file(root, path, snapshot[path], capture=capture)
        if not observed:
            continue
        meta, data = observed
        if capture:
            try:
                sources[path] = (data.decode("utf-8-sig"), meta["sha256"])
            except UnicodeError:
                pass
        if previous[path] != snapshot[path]:
            files.append({"kind": "owned_revision", "path": path, "previousFingerprint": previous[path],
                          "fingerprint": snapshot[path], **meta})

    anchors = {}
    for path in sorted(trusted):
        relative = PurePosixPath(path)
        if (relative.suffix.lower() in _DATA | {".md", ".txt"} and path in plan["body"]
                and snapshot.get(path) == previous[path] and _safe_path(root, path)):
            anchors.setdefault(relative.parent, []).append(path)
    attempt = execution.get("implementationAttempt") or {}
    attempts = [*(execution.get("implementationAttemptHistory") or []), attempt]
    baseline_known = (attempt.get("status") == "completed" and attempt.get("id") and
                      all(isinstance(item, dict) and isinstance(item.get("worktree"), str)
                          and Path(item["worktree"]).is_absolute() and Path(item["worktree"]).resolve() == root
                          and isinstance(item.get("beforeSnapshot"), dict)
                          and isinstance(item.get("afterSnapshot"), dict) for item in attempts))
    prior_paths = {path for item in attempts for key in ("beforeSnapshot", "afterSnapshot")
                   for path in (item.get(key) or {})} if baseline_known else set()
    declarations = [check_dependencies.declaration(check) or []
                    for check in (task.get("ruleContract") or {}).get("checks") or []]
    for path, entry in sorted(entries.items()):
        relative = PurePosixPath(path)
        if (not baseline_known or path in prior_paths or path in owned | excluded
                or entry["code"] != "??" or not snapshot.get(path)
                or relative.suffix.lower() not in _DATA or relative.parent not in anchors
                or not set(relative.parts[:-1]) & _EVIDENCE_DIRS or not _safe_path(root, path)):
            continue
        references = [{"path": source, "sha256": sha, "fingerprint": snapshot[source]}
                      for source, (body, sha) in sources.items() if _source_mentions(source, body, path, declarations)]
        if not references:
            continue
        observed = _observe_file(root, path, snapshot[path], capture=True)
        if not observed:
            continue
        meta, data = observed
        try:
            if meta["mode"] & 0o111 or not _structured(relative, data):
                continue
        except (ValueError, RecursionError, csv.Error):
            continue
        files.append({"kind": "new_evidence", "path": path, "previousFingerprint": None,
                      "fingerprint": snapshot[path], **meta, "anchors": anchors[relative.parent],
                      "references": references})
    view = {"version": 1, "taskId": task["id"], "head": status["head"], "branch": status["branch"],
            "basis": basis, "approvedPlanSha256": plan["sha256"], "ruleDigest": task_rules.current_digest(task),
            "snapshotDigest": _digest(snapshot), "ownershipDigest": _digest([sorted(owned), previous, sorted(
                value for value in excluded if value)]), "userInputDigest": _digest(task.get("userInputHistory")),
            "sourceAttemptId": attempt.get("id"), "gateDigest": task_queue.reviewed_external_state_digest(task),
            "attemptSnapshotDigest": _digest([{key: item.get(key) for key in
                ("id", "worktree", "beforeSnapshot", "afterSnapshot")} for item in attempts]),
            "files": sorted(files, key=lambda row: row["path"])}
    view["digest"] = _digest(view)
    return view


def candidate(c, task):
    if not _eligible(task) or c.task_has_active_work(task) or c.checkout_execution_owner(task):
        return None
    try:
        view = _view(c, task)
    except (OSError, UnicodeError, ValueError):
        return None
    return view if view and view["files"] else None


def _register(c, task_id, payload):
    keys = {"digest", "files", "confirmCandidateScope", "reason", "evidence"}
    if (not isinstance(payload, dict) or set(payload) != keys or payload.get("confirmCandidateScope") is not True
            or not isinstance(payload.get("digest"), str) or not re.fullmatch("[0-9a-f]{64}", payload["digest"])
            or any(not isinstance(payload.get(k), str) or not payload[k].strip() or len(payload[k]) > 4000
                   for k in ("reason", "evidence"))):
        raise c.WorkflowError("请明确确认此候选范围，并提供核对依据和外部修订说明。")
    selected = payload["files"]
    if (not isinstance(selected, list) or not selected or
            any(not isinstance(row, dict) or set(row) != {"path", "sha256"} or not isinstance(row["path"], str)
                or not isinstance(row["sha256"], str) or not re.fullmatch("[0-9a-f]{64}", row["sha256"])
                for row in selected) or len({row["path"] for row in selected}) != len(selected)):
        raise c.WorkflowError("需逐项指定无重复的候选文件路径及原始字节 SHA-256。")
    reason, evidence = payload["reason"].strip(), payload["evidence"].strip()
    with c.GIT_WRITE_LOCK:
        task = c.get_task_state_copy(task_id)
        if not _eligible(task) or c.task_has_active_work(task) or c.checkout_execution_owner(task):
            raise c.WorkflowError("仅可登记空闲、标准实施、尚未验收或提交的任务候选。")
        with c.checkout_git_operation(task_id):
            task = c.get_task_state_copy(task_id)
            try:
                view = _view(c, task)
            except (OSError, UnicodeError, ValueError) as error:
                raise c.WorkflowError("无法核对当前候选，请刷新后重新确认。") from error
            request_digest = _digest({**payload, "files": sorted(selected, key=lambda row: row["path"])})
            receipts = task["execution"].get("reviewedWorktreeAdoptions") or []
            prior = receipts[-1] if receipts else {}
            if (view and prior.get("requestDigest") == request_digest and prior.get("postGateDigest") == view["gateDigest"]
                    and all(prior.get(key) == view[key] for key in (
                        "basis", "approvedPlanSha256", "ruleDigest", "snapshotDigest", "branch",
                        "taskId", "sourceAttemptId", "attemptSnapshotDigest"))):
                return task
            if not view or view["digest"] != payload["digest"]:
                raise c.WorkflowError("任务、工作区、批准方案或归属已变化，请重新核对候选。")
            current = {entry["path"]: entry for entry in view["files"]}
            chosen = {row["path"] for row in selected}
            if any(current.get(row["path"], {}).get("sha256") != row["sha256"] for row in selected):
                raise c.WorkflowError("所选路径或其 SHA-256 不符合当前可登记范围。")
            rows = [current[path] for path in sorted(chosen)]
            if any(row["kind"] == "new_evidence" and
                   not any(ref["path"] not in current or ref["path"] in chosen for ref in row["references"])
                   for row in rows):
                raise c.WorkflowError("所选新增证据只由尚未登记的修订读取，请同时核对并选择对应任务校验文件。")
            root = Path(task["worktree"]["path"])
            latest = c.git_status(root)
            if (latest["branch"] != view["branch"] or latest["head"] != view["head"]
                    or latest["digest"] != view["basis"]["code_digest"]
                    or c.execution_recheck_context(task, latest) != view["basis"]
                    or _digest(c.worktree_change_snapshot(root)) != view["snapshotDigest"]
                    or c.unfinished_git_operation(root)):
                raise c.WorkflowError("登记期间 Git、方案或文件发生变化，请重新核对。")
            with c.mutate_task(task_id) as live:
                if live != task or not _eligible(live):
                    raise c.WorkflowError("登记期间任务依据发生变化，请重新核对。")
                execution = live["execution"]
                receipt = {k: copy.deepcopy(v) for k, v in view.items() if k != "files"}
                receipt.update(at=c.now_iso(), authorizedBy="user", reason=reason, evidence=evidence, files=rows,
                               requestDigest=request_digest, confirmCandidateScope=True)
                execution["taskChangedFiles"] = sorted(set(execution["taskChangedFiles"]) | chosen)
                execution["taskChangedFileFingerprints"].update({row["path"]: row["fingerprint"] for row in rows})
                # Existing assessments were made with the previous ownership.
                # Keep their raw checks while the new projection is observed.
                for field, _, _, _ in c.BASELINE_CHECK_ASSESSORS:
                    execution.pop(field, None)
                execution.pop("checkResults", None)
                receipt["postGateDigest"] = task_queue.reviewed_external_state_digest(live)
                execution.setdefault("reviewedWorktreeAdoptions", []).append(receipt)
                c.add_event(live, f"用户按 SHA-256 登记了 {len(rows)} 个外部工作区文件，已保留原检查、审查与验收状态。", "info")
    return c.get_task_state_copy(task_id)


def _projection_digest(c, task):
    execution = task["execution"]
    fields = ["checkResults", *(field for field, _, _, _ in c.BASELINE_CHECK_ASSESSORS)]
    return _digest({field: execution[field] for field in fields if field in execution})


def has_current_projection(c, task, receipt):
    return (receipt.get("checkProjectionDigest") == _projection_digest(c, task)
            and c.check_projection_is_current(task, receipt["basis"]))


def adopt(c, task_id, payload):
    """Register ownership first. Publish its check assessment only on the same candidate."""
    observed = _register(c, task_id, payload)
    receipts = observed["execution"].get("reviewedWorktreeAdoptions") or []
    if not receipts or receipts[-1]["digest"] != payload["digest"]:
        return observed
    receipt = receipts[-1]
    if (not _eligible(observed) or receipt["postGateDigest"] != task_queue.reviewed_external_state_digest(observed)
            or has_current_projection(c, observed, receipt)):
        return observed
    staged = copy.deepcopy(observed)
    try:
        c.blocking_verification_checks(staged, staged["execution"]["result"])
        projection_digest = _projection_digest(c, staged)
        if not c.check_projection_is_current(staged, receipt["basis"]):
            return c.get_task_state_copy(task_id)
    except (OSError, ValueError, c.WorkflowError, subprocess.SubprocessError):
        # Ownership was already persisted. A repeated request may refresh it
        # once the checkout is readable again, without a second registration.
        return c.get_task_state_copy(task_id)
    with c.LOCK:
        if c.TASKS.get(task_id) == observed:
            with c.mutate_task(task_id) as live:
                c.publish_check_projection(live, staged)
                live["execution"]["reviewedWorktreeAdoptions"][-1]["checkProjectionDigest"] = projection_digest
    return c.get_task_state_copy(task_id)
