"""Narrow, server-observed scope assessment for maintenance-log scan failures.

The scan remains failed.  This module can only prove that its failures are
unchanged, unrelated log metadata while the task's own records are valid and
searchable.  It does not classify arbitrary test failures or approve delivery.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any

from blocker_recovery import latest_user_inputs
import approved_plan
import check_dependencies
import check_specs


SCANNER = "Tools/Docs/search_maintenance_logs.py"
TRUSTED_SCANNER_SHA256 = {"42e4fa652f0577536748da8c7e4f4b70fd23079e89d53af360839b6a54d904fa"}
KIND = "unrelated_maintenance_log_baseline"
BASIS_KEYS = ("worktree", "head", "code_digest", "plan_digest", "attachment_digest")
_CODE_SUFFIXES = {".cs", ".m", ".mm", ".py", ".js", ".ts", ".tsx", ".jsx", ".cpp", ".c", ".h", ".swift", ".shader"}
_GLOBAL_LOG_SCOPE = re.compile(
    r"(?:全库|全仓|全量|repository[- ]wide|repo[- ]wide)[^。；;\n]{0,40}(?:日志|log|扫描|scan)"
    r"|(?:日志|log|扫描|scan)[^。；;\n]{0,40}(?:全库|全仓|全量)"
    r"|(?:所有|全部)(?:的)?(?:维护|任务|历史|旧)?(?:日志|logs?)", re.I,
)
_GLOBAL_LOG_WORK = (
    r"(?:全库|全仓|全量|所有|全部)(?:的)?(?:历史|旧|任务|维护)?日志"
    r"(?:的)?(?:历史格式|格式|元数据)?"
    r"(?:清理|修复|修正|补齐|维护|治理|处理|整改|检查|扫描)?"
    r"(?:完整)?(?:通过)?(?:工作|任务)?"
)
_EXPLICIT_LOG_EXCLUSION = re.compile(
    r"(?:(?:本任务|当前任务|本次任务|本轮任务|本次|本轮)(?:的)?(?:范围)?[：:]?)?"
    r"(?:不包含|不包括|不纳入|不涉及|无需|不用|不必|不要求|不要)"
    r"(?:进行|执行|开展|完成|修复|修正|补齐|清理|维护|治理|处理)?" + _GLOBAL_LOG_WORK
    + r"|" + _GLOBAL_LOG_WORK
    + r"(?:不属于|不纳入|不包含在|不在)(?:本任务|当前任务|本次任务|本轮任务)(?:的)?(?:范围)?(?:内)?"
)
_METADATA_ERROR = re.compile(
    r"文件名不符合任务 ID 规范|(?:created|updated) 不是带时区的 ISO 时间"
    r"|缺少 frontmatter；保留全文，字段按未知处理"
    r"|缺少字段 (?:created|updated|owner|keys|type|modules|platforms|state)"
    r"|state 无效，按未知处理|type 无效"
)
_SCOPE_HEADING = re.compile(r"范围|需求|验收|完成条件|交付要求|scope|acceptance|requirements|definition of done", re.I)
_BACKGROUND_HEADING = re.compile(
    r"历史|风险|证据|记录|示例|举例|参考|非范围|不做|排除|非目标|不在范围|"
    r"non[- ]?scope|out of scope|risk|history|evidence|example", re.I,
)


def _without_explicit_log_exclusions(value: Any) -> str:
    """Remove only complete exclusion clauses, never a mixed/unknown directive.

    Approval fields and saved prose have the same authority. An explicit
    exclusion in either must not create a global-log requirement. Keep all
    other clauses so a simultaneous full-scan obligation still wins.
    """
    kept = []
    excluded = False
    for clause in re.split(r"[，,。；;\n]|但是|然而|不过|但", str(value)):
        normalized = re.sub(r"\s+", "", re.sub(r"^\s*[-*+]\s+", "", clause))
        if _EXPLICIT_LOG_EXCLUSION.fullmatch(normalized):
            excluded = True
        else:
            kept.append(clause)
    if not excluded:
        return str(value)
    # "No global cleanup, but the scan must pass" still refers to the
    # preceding scan. An omitted subject cannot erase that remaining gate.
    if any(re.fullmatch(
            r"(?:(?:日志)?扫描)?(?:仍然|仍|也)?(?:必须|要求|需要|须)?(?:完整|全部)?(?:通过|零错误)",
            re.sub(r"\s+", "", clause)) for clause in kept):
        return str(value)
    return "；".join(kept)


def _normative_plan_lines(markdown: str) -> list[str]:
    """Read requirements sections, excluding quoted/history/example material."""
    stack: list[tuple[int, bool, bool]] = []
    selected = []
    fence = ""
    for raw in re.sub(r"<!--.*?-->", "", markdown, flags=re.S).splitlines():
        line = raw.strip()
        if line.startswith(("```", "~~~")):
            marker = line[:3]
            fence = "" if marker == fence else fence or marker
            continue
        if fence or raw.startswith(("    ", "\t")) or line.startswith(">"):
            continue
        heading = re.match(r"^(#{1,6})\s+(.+)$", line)
        if heading:
            level, title = len(heading[1]), heading[2]
            while stack and stack[-1][0] >= level:
                stack.pop()
            inherited = stack[-1][1:] if stack else (False, False)
            background = inherited[1] or bool(_BACKGROUND_HEADING.search(title))
            normative = inherited[0] or bool(_SCOPE_HEADING.search(title))
            stack.append((level, normative, background))
            continue
        if stack and stack[-1][1] and not stack[-1][2]:
            # A copied historical statement inside an acceptance chapter is
            # still not a current requirement. Actual normative table rows remain.
            text = re.sub(r"^[-*+]\s+", "", line)
            if not re.match(r"^(?:历史|旧规则|原结论|示例|例如|既有问题|已知风险)[:：\s]", text):
                selected.append(line)
    return selected


def _signature(check: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(check, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def _run(args: list[str], root: Path) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(args, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=30, check=False, shell=False)


def _git(root: Path, *args: str) -> bytes:
    result = _run(["git", "-C", str(root), *args], root)
    if result.returncode:
        raise ValueError("Git evidence unavailable")
    return result.stdout


def _safe_path(root: Path, value: Any) -> Path:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ValueError("Invalid repository path")
    relative = Path(value)
    if relative.is_absolute() or any(part in {".", ".."} for part in relative.parts):
        raise ValueError("Non-local path")
    path = root / relative
    if path.resolve() != path or not path.is_file():
        raise ValueError("Missing or linked source")
    return path


def _head_bytes(root: Path, head: str, value: str) -> bytes:
    path = _safe_path(root, value)
    current = path.read_bytes()
    baseline = _git(root, "show", f"{head}:{value}")
    if current != baseline:
        raise ValueError("Source differs from HEAD")
    return baseline


def _committed_code_bytes(root: Path, head: str, value: str) -> bytes:
    """Observe previously owned code now committed without adopting ownership.

    A merge may replace the task's old content fingerprint. That must not make
    an unrelated log-format observation depend on re-adopting the merged code.
    Both the index and working file must match HEAD, including Git modes; an
    uncommitted external write still fails closed.
    """
    content = _head_bytes(root, head, value)
    if _git(root, "show", f":{value}") != content:
        raise ValueError("Index differs from HEAD")
    _git(root, "-c", "core.fileMode=true", "diff", "--no-ext-diff", "--no-textconv", "--quiet", "--", value)
    _git(root, "diff", "--cached", "--no-ext-diff", "--no-textconv", "--quiet", head, "--", value)
    return content


def _filters(command: Any, root: Path) -> list[str] | None:
    """Compatibility entry point; new requests use typed specs, not shell text."""
    return check_specs.log_filters(check_specs.legacy(command, root))


def _report(script: Path, root: Path, filters: list[str], *, allow_success=False) -> dict[str, Any]:
    command = [sys.executable, "-I", "-B", str(script), "--repo-root", str(root), "--format", "json", *filters]
    result = _run(command, root)
    valid_codes = {0, 1} if allow_success else {1}
    if result.returncode not in valid_codes or result.stderr or len(result.stdout) > 24 * 1024 * 1024:
        raise ValueError("Not an observed metadata-only failure")
    report = json.loads(result.stdout)
    if (not isinstance(report, dict) or report.get("complete") is not (result.returncode == 0)
            or not isinstance(report.get("errors"), list) or bool(report["errors"]) != (result.returncode == 1)
            or any(not isinstance(error, str) or not error for error in report["errors"])
            or not isinstance(report.get("results"), list)
            or Path(str(report.get("repo_root", ""))).resolve() != root):
        raise ValueError("Unexpected scanner report")
    return report


def preflight(root: Path, head: str, paths: list[str], revision: str) -> dict:
    """Run the pinned checker against a private copy of its fixed Git inputs."""
    scanner = _head_bytes(root, head, SCANNER)
    digest = hashlib.sha256(scanner).hexdigest()
    if digest not in TRUSTED_SCANNER_SHA256:
        raise ValueError("预检检查器版本尚未受信任。")
    if _git(root, "rev-parse", "HEAD").decode().strip() != head:
        raise ValueError("当前 HEAD 已离开首次执行基线。")
    manifest = check_dependencies.manifest(root, paths, revision=head)
    if check_dependencies.fingerprint(root, paths) != revision:
        raise ValueError("当前检查输入与首次执行基线不同。")
    with tempfile.TemporaryDirectory(prefix="pfc-log-preflight-") as temporary:
        snapshot = Path(temporary).resolve()
        script = snapshot / SCANNER
        script.parent.mkdir(parents=True)
        script.write_bytes(scanner)
        for name, (mode, expected) in manifest.items():
            if not name.startswith("Doc/"):
                continue
            relative = Path(name)
            if (name != "Doc/log.md" and not name.startswith("Doc/logs/")
                    and not (relative.parent == Path("Doc") and relative.match("log-archive-before-*.md"))):
                continue
            destination = snapshot / relative
            if mode == "040000":
                destination.mkdir(parents=True, exist_ok=True)
            elif mode in {"100644", "100755"} and relative.suffix == ".md":
                content = _git(root, "show", f"{head}:{name}")
                if hashlib.sha256(content).hexdigest() != expected:
                    raise ValueError("基线日志内容发生变化。")
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(content)
        report = _report(script, snapshot, ["--scope", "all"], allow_success=True)
    if check_dependencies.fingerprint(root, paths) != revision or _git(root, "rev-parse", "HEAD").decode().strip() != head:
        raise ValueError("预检期间检查输入或 HEAD 发生变化。")
    return {"scanner_sha256": digest, "status": "passed" if report["complete"] else "failed",
            "errors": report["errors"], "scanned_files": report.get("scanned_files")}


def _log_paths(report: dict[str, Any]) -> set[str]:
    paths = set()
    for item in report["results"]:
        if not isinstance(item, dict):
            raise ValueError("Unexpected scan record")
        if item.get("source") == "task":
            value = item.get("path")
            if not isinstance(value, str):
                raise ValueError("Missing record path")
            paths.add(value)
    return paths


def metadata_error(error: str) -> bool:
    path, separator, reason = error.partition(": ")
    return bool(separator and path.startswith("Doc/logs/") and path.endswith(".md")
                and _METADATA_ERROR.fullmatch(reason))


def scope_requires_global_logs(task: dict[str, Any]) -> bool:
    """Use saved approval scope; missing or ambiguous approval closes the guard."""
    try:
        plan_record = task.get("plan") or {}
        plan = plan_record.get("result") or {}
        if plan.get("delivery_kind") != "implementation":
            return True
        # Historical summary/risks do not expand the approved task scope.
        fields = [task.get("title", ""), *list(plan.get("scope") or []), *list(plan.get("acceptance") or [])]
        approval = approved_plan.context(task)
        if approval.get("status") != "approved_saved_body":
            return True
        # Implementation notes can change finalPath after approval. They must
        # neither introduce a new global obligation nor erase an approved one.
        # Reuse the same authority supplied to recovery and review prompts.
        source = approval["body"]
        if any(_GLOBAL_LOG_SCOPE.search(_without_explicit_log_exclusions(value)) for value in fields):
            return True
        for value in _normative_plan_lines(source):
            value = _without_explicit_log_exclusions(value)
            if not _GLOBAL_LOG_SCOPE.search(value):
                continue
            # A validation handoff inside an acceptance chapter can explicitly
            # say that old-file evidence does NOT prove a full-scan pass. That
            # report is not a new obligation to repair every historical log.
            # Positive or mixed directives still close the scope exemption.
            disclaimer = re.compile(
                r"(?:不代表|不等于|不能声称|未证明)[^，,。；;\n]{0,24}?(?:全库|全仓|全量)[^，,。；;\n]{0,16}?(?:通过|完成)")
            directive = re.search(r"必须|要求|需要|修复|修正|补齐|清理|\bmust\b|\brequired\b", value, re.I)
            # Remove only that denial, not its whole row: another clause may
            # still impose a zero-error scan without using a modal verb.
            remainder = disclaimer.sub("", value)
            if remainder == value or directive or _GLOBAL_LOG_SCOPE.search(remainder):
                return True
        # Only explicit current user scope directives count. "按推荐修改" or
        # an observation of a failed scan must not be promoted to new scope.
        for event in latest_user_inputs(task, limit=40):
            values = [event.get("note", ""), *list((event.get("answers") or {}).values())]
            for value in values:
                text = str(value)
                if not _GLOBAL_LOG_SCOPE.search(text):
                    continue
                # Mixed instructions such as "do not edit other files, but
                # the full scan must pass" must not become an exemption.
                if re.search(r"(?:必须|要求|需要).{0,18}(?:完整|通过)", text):
                    return True
                positive_global_requirement = re.search(
                    r"(?:全库|全仓|全量|所有|全部).{0,48}(?:维护)?(?:日志|logs?|扫描|scan).{0,48}"
                    r"(?:必须|要求|需要|修复|修正|补齐|清理|通过|完成)"
                    r"|(?:必须|要求|需要).{0,18}(?:全库|全仓|全量).{0,18}(?:通过|完成|修复|清理)",
                    text, re.I)
                if positive_global_requirement:
                    return True
                preserves_global_failure = re.search(
                    r"(?:保留|仍保留|保持|继续保留).{0,24}(?:全库|全仓|全量).{0,24}(?:failed|失败|exit\s*=\s*1)",
                    text, re.I)
                scopes_out_blocking_effect = re.search(
                    r"(?:仅|只)(?:将|把|核定|标记).{0,64}(?:阻塞本任务适用性|范围外提示|不阻塞本任务)", text)
                if preserves_global_failure and scopes_out_blocking_effect:
                    return False
                # Preserve an explicitly reported repository-wide failure
                # without treating it as a requirement to repair unrelated
                # task logs. Long recovery notes often place these clauses
                # far apart, so the short-distance heuristics below are not
                # sufficient for this explicit scope distinction.
                if re.search(r"(?:不阻塞|不属于|不纳入|不包含)本任务|(?:无需|不用|不要求)本任务.{0,32}(?:修复|修正|处理|清理)", text):
                    return False
                if re.search(r"(?:无需|不用|不要|不必|别).{0,12}(?:修复|修正|处理|纳入)|另行维护|不纳入|不包含|不属于本任务", text):
                    return False
                if re.search(r"修复|修正|纳入|补齐|必须.{0,12}(?:完整|通过)|要求.{0,12}(?:完整|通过)", text):
                    return True
        return False
    except (OSError, ValueError, TypeError):
        return True


def _observed_log_receipts(task: dict[str, Any], root: Path) -> dict[str, dict[str, str]]:
    """Observe task log bytes from a completed runner, without adopting ownership.

    Mixed files cannot be staged as task-owned, but an exact, controller-recorded
    write receipt can identify the log whose current metadata we must validate.
    Agent reports and changed_files are never evidence for this observation.
    """
    if not task.get("id"):
        return {}
    execution = task.get("execution") or {}
    history = execution.get("writeOwnershipHistory") or []
    if not isinstance(history, list):
        return {}
    observed = {}
    # begin() archives the previous ledger before creating the next empty one.
    # A read-only/new round does not revoke an exact completed write. Prefer
    # the newest matching receipt, but revalidate every historical run and byte.
    for state in [execution.get("writeOwnership"), *reversed(history)]:
        for path, receipt in _observed_log_receipt_state(task, root, state).items():
            observed.setdefault(path, receipt)
    return observed


def _observed_log_receipt_state(task: dict[str, Any], root: Path, state: Any) -> dict[str, dict[str, str]]:
    if (not isinstance(state, dict) or state.get("version") != 1
            or not state.get("attemptId") or not state.get("runId")
            or state.get("worktree") != str(root)):
        return {}
    runs = [row for row in (task.get("knowledgeUsage") or {}).get("runs", [])
            if isinstance(row, dict) and row.get("id") == state["runId"]]
    if (len(runs) != 1 or runs[0].get("stage") != "execution"
            or runs[0].get("status") != "completed" or runs[0].get("outputApplied") is not True
            or runs[0].get("cwd") != str(root)):
        return {}
    try:
        started = max(datetime.fromisoformat(state["startedAt"]),
                      datetime.fromisoformat(runs[0]["createdAt"]))
        finished = datetime.fromisoformat(runs[0]["updatedAt"])
        if started.tzinfo is None or finished.tzinfo is None or finished < started:
            return {}
        receipts = state.get("receipts") or {}
        if not isinstance(receipts, dict):
            return {}
        observed = {}
        for path, receipt in receipts.items():
            if (not isinstance(path, str) or not path.startswith("Doc/logs/") or not path.endswith(".md")
                    or not isinstance(receipt, dict)
                    or not re.fullmatch(r"[a-f0-9]{64}", str(receipt.get("fingerprint", "")))):
                continue
            events = [event for event in state.get("events", []) if isinstance(event, dict)
                      and event.get("id") == receipt.get("eventId")]
            if (len(events) != 1 or not receipt.get("eventId")
                    or events[0].get("kind") not in {"fileChange", "file_change"}
                    or path not in (events[0].get("paths") or [])
                    or events[0].get("at") != receipt.get("at")):
                continue
            recorded = datetime.fromisoformat(receipt["at"])
            if recorded.tzinfo is None or not started <= recorded <= finished:
                continue
            source = _safe_path(root, path)
            digest = hashlib.sha256(str(source.lstat().st_mode).encode("ascii") + source.read_bytes()).hexdigest()
            if digest == receipt["fingerprint"]:
                observed[path] = {"run_id": state["runId"], "event_id": receipt["eventId"],
                                  "fingerprint": digest}
        return observed
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def classify(task: dict[str, Any], result: dict[str, Any], context: dict[str, Any],
             round_paths: Any = ()) -> dict[str, Any] | None:
    """Observe and bind a narrow nonblocking baseline assessment, or fail closed.

    The caller must derive context from the server and compare it again before
    adoption. This function never writes task state, repository files, or checks.
    """
    try:
        if scope_requires_global_logs(task) or not (task.get("plan") or {}).get("approved"):
            return None
        basis = {key: str(context.get(key) or "") for key in BASIS_KEYS}
        if not all(basis[key] for key in ("worktree", "head", "code_digest", "plan_digest")):
            return None
        root = Path(basis["worktree"]).resolve()
        if root != Path((task.get("worktree") or {}).get("path") or "").resolve():
            return None
        head = _git(root, "rev-parse", "HEAD").decode().strip()
        if head != basis["head"] or not re.fullmatch(r"[a-f0-9]{40,64}", head):
            return None
        candidates = []
        import task_rules
        for check in result.get("verification") or []:
            if not isinstance(check, dict) or check.get("status") != "failed":
                continue
            binding = task_rules.check_binding(task, check.get("check_id"), check.get("scope"))
            if (binding or {}).get("preflight_spec"):
                # Checks with an approved fixed baseline must satisfy that
                # specific observation's freshness and scope.
                continue
            filters = check_specs.log_filters(check_specs.request(check, root))
            if filters is not None and check.get("check_id") and check.get("scope"):
                candidates.append((check, filters))
        if not candidates:
            return None
        execution = task.get("execution") or {}
        owned = set(execution.get("taskChangedFiles") or [])
        mixed = set(execution.get("taskMixedChangedFiles") or [])
        excluded = owned | mixed | set(execution.get("roundChangedFiles") or []) | set(round_paths or [])
        excluded |= set(result.get("changed_files") or [])
        if SCANNER in excluded:
            return None
        fingerprints = execution.get("taskChangedFileFingerprints") or {}
        logs = {path for path in owned - mixed if isinstance(path, str) and path.startswith("Doc/logs/") and path.endswith(".md")}
        observed_logs = _observed_log_receipts(task, root)
        logs |= observed_logs.keys()
        excluded |= observed_logs.keys()
        code = {path for path in owned - mixed if isinstance(path, str)
                and not path.lower().startswith(("doc/", "docs/")) and Path(path).suffix in _CODE_SUFFIXES}
        if not logs or not code:
            return None
        # A model-provided changed_files list cannot establish a known task
        # path. Code needs exact current ownership or an unchanged, committed
        # snapshot of a previously registered path. For a previously
        # registered, non-mixed log, this assessment only proves that its
        # current metadata is valid and searchable, not who wrote new content.
        # Re-observing that fact must never update Stage/Commit ownership.
        committed_code = {}
        for path in logs | code:
            candidate = _safe_path(root, path)
            content = candidate.read_bytes()
            digest = hashlib.sha256(str(candidate.lstat().st_mode).encode("ascii") + content).hexdigest()
            previous = (observed_logs.get(path) or {}).get("fingerprint") or fingerprints.get(path)
            if not isinstance(previous, str) or not re.fullmatch(r"[a-f0-9]{64}", previous):
                return None
            if path in code and previous != digest:
                committed_code[path] = _committed_code_bytes(root, head, path)
        scanner = _head_bytes(root, head, SCANNER)
        before = {path: _safe_path(root, path).read_bytes() for path in logs | code}
        with tempfile.TemporaryDirectory(prefix="pfc-baseline-log-") as temporary:
            script = Path(temporary) / "search_maintenance_logs.py"
            script.write_bytes(scanner)
            whole = _report(script, root, ["--scope", "all"])
            errors = whole["errors"]
            affected = set()
            unchanged = {}
            for error in errors:
                path, separator, reason = error.partition(": ")
                if (not separator or not reason or not path.startswith("Doc/logs/")
                        or not path.endswith(".md") or path in excluded
                        or not _METADATA_ERROR.fullmatch(reason)):
                    return None
                affected.add(path)
                unchanged[path] = _head_bytes(root, head, path)
            if logs & affected or not logs <= _log_paths(whole):
                return None
            accepted = []
            for check, filters in candidates:
                query = _report(script, root, filters)
                if query["errors"] != errors or not logs <= _log_paths(query):
                    continue
                accepted.append({"check_id": check["check_id"], "scope": check["scope"],
                                 "command": check.get("command", ""), "spec": check_specs.request(check, root),
                                 "signature": _signature(check)})
        if not accepted:
            return None
        # Protect against edits during the subprocesses; the controller also
        # compares its complete code/Plan digest before adopting the result.
        for path, original in {**before, **unchanged, SCANNER: scanner}.items():
            if _safe_path(root, path).read_bytes() != original:
                return None
        for path, original in committed_code.items():
            if _committed_code_bytes(root, head, path) != original:
                return None
        if _git(root, "rev-parse", "HEAD").decode().strip() != head:
            return None
        return {"kind": KIND, "task_id": str(task.get("id") or ""), "basis": basis, "checks": accepted,
                "check_ids": [item["check_id"] for item in accepted],
                "errors": errors, "affected_paths": sorted(affected), "task_log_paths": sorted(logs),
                "committed_code_paths": sorted(committed_code),
                "task_log_write_observations": observed_logs,
                "task_log_content_fingerprints": {path: hashlib.sha256(before[path]).hexdigest() for path in sorted(logs)},
                "evidence": [
                    f"固定只读命令实际复跑全库扫描：exit=1, complete=false, errors={len(errors)}；原 failed 保留。",
                    f"报错文件及扫描器与 HEAD {head} 逐字节一致，均不属于本任务改动。",
                    "服务端既有登记或已完成执行轮次的精确写入回执确认了本任务日志路径，其当前格式有效并在全库扫描及原查询结果中命中：" + "、".join(sorted(logs)),
                    "这里只读核实当前日志有效性；未更新文件归属指纹，未确认新增日志内容的作者或授予 Stage/Commit 归属。",
                    "已登记源码的旧归属指纹若因提交而失效，仅在当前文件及暂存区均与 HEAD 一致时观察日志；不采用这些源码的新归属或替代业务检查。",
                    "本结论仅排除无关既有日志元数据错误对当前任务的阻塞；未修复历史错误，未批准 Review 或人工验收。",
                ]}
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return None


def matches(check: dict[str, Any], assessment: Any, context: dict[str, Any]) -> bool:
    """Only server-owned assessments on this exact task/check basis apply."""
    if (not isinstance(assessment, dict) or assessment.get("kind") != KIND
            or check.get("status") != "failed"):
        return False
    basis = assessment.get("basis") or {}
    if (not all(basis.get(key) for key in ("worktree", "head", "code_digest", "plan_digest"))
            or any(basis.get(key, "") != str(context.get(key) or "") for key in BASIS_KEYS)):
        return False
    return any(isinstance(item, dict) and item.get("check_id") == check.get("check_id")
               and item.get("scope") == check.get("scope") and item.get("signature") == _signature(check)
               for item in assessment.get("checks") or [])


def current_task_matches(task: dict[str, Any], assessment: dict[str, Any]) -> bool:
    """A saved notice cannot outlive the trusted receipt or its observed bytes."""
    observed = assessment.get("task_log_write_observations")
    if not observed:
        return True
    try:
        root = Path((task.get("worktree") or {}).get("path") or "").resolve()
        return (assessment.get("task_id") == task.get("id")
                and (assessment.get("basis") or {}).get("worktree") == str(root)
                and observed == _observed_log_receipts(task, root))
    except (OSError, ValueError, TypeError):
        return False
