"""Read-only scope evidence for one known skill-health warning baseline.

Strict failures stay failed. Only unchanged Cursor setup/cache warnings may be
nonblocking, after the approved Plan explicitly separates this maintenance.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
from typing import Any

import baseline_log_checks as logs
import check_specs
from blocker_recovery import latest_user_inputs


SCANNER = "Doc/Skills/skill-health-check/scripts/check_skill_health.py"
KIND = "unrelated_skill_health_baseline"
# This exact checker was inspected: it reads metadata and links, never imports
# skill code/cache or mutates sources. Future checker changes need new review.
TRUSTED_SCANNER_SHA256 = {"2c7c084387ce2a984c680012a80a2a03033f8e9b3234aea49bfd7e4cdc03a2f5"}
ROOTS = ("Doc/Skills", ".agents/skills", ".claude/skills", ".cursor/skills")
_TOPIC = re.compile(r"技能|skill[-_ ]?health|skill governance|Cursor|\d+项治理", re.I)
_REPAIR = re.compile(r"修复|修正|清理|替换|纳入|补齐|统一.{0,12}链接|治理.{0,12}(?:完成|通过)")
_STRICT = re.compile(
    r"(?:strict|严格).{0,20}(?:必须|要求)|(?:必须|要求).{0,20}(?:strict|严格)", re.I,
)
_HEALTH_REQUIREMENT = re.compile(
    r"(?:必须|要求)[^。；;\n]{0,50}(?:通过|清零|"
    r"(?:warnings\b|警告(?:数)?)[ \t]*(?:=[ \t]*|为[ \t]*|降(?:到|至)[ \t]*)0(?!\d)|"
    r"(?:零|0)[ \t]*(?:警告|warnings\b)(?![ \t]*(?:[=:：][ \t]*)?\d))", re.I,
)
_EXCLUDE = re.compile(r"不构成.{0,40}(?:门禁|阻塞)|不作为.{0,30}(?:门禁|阻塞)|不阻塞|排除.{0,20}(?:范围|门禁)|不纳入|不包含|不属于本任务|阻塞不适用")


def _strict_required(text: str) -> bool:
    # A real requirement need not spell out --strict. But observed summaries
    # (errors0/warnings19/ok61, or "检查已通过") never establish a requirement.
    return bool(_STRICT.search(text)) or any(
        _TOPIC.search(clause) and _HEALTH_REQUIREMENT.search(clause)
        for clause in re.split(r"[，。；;\n]", text)
    )


def _scope_excluded(text: str) -> bool:
    """A current explicit exclusion is required, not a question or denial."""
    for match in _EXCLUDE.finditer(text):
        before = re.split(r"[，。；;！？!?]", text[:match.start()])[-1]
        tail = re.split(r"([，。；;！？!?])", text[match.end():], maxsplit=1)
        after = tail[0]
        if len(tail) > 1 and tail[1] in {"?", "？"}:
            continue
        if re.search(r"(?:不能|不得|不要|不可|不允许|尚未|未能|无法|是否|并非|不是|不应|待确认|待核实).{0,24}$", before):
            continue
        if re.search(r"尚未确认|未确认|待确认|待核实|有待核实", after):
            continue
        return True
    return False


def _plan_lines(source: str) -> list[str]:
    """Ignore copied examples/history; retain current implementation decisions."""
    stack: list[tuple[int, bool]] = []
    result = []
    fence = ""
    for raw in re.sub(r"<!--.*?-->", "", source, flags=re.S).splitlines():
        line = raw.strip()
        if line.startswith(("```", "~~~")):
            marker = line[:3]
            fence = "" if marker == fence else fence or marker
            continue
        if fence or raw.startswith(("    ", "\t")) or line.startswith(">"):
            continue
        heading = re.match(r"^(#{1,6})\s+(.+)$", line)
        if heading:
            level = len(heading[1])
            while stack and stack[-1][0] >= level:
                stack.pop()
            ignored = bool(stack and stack[-1][1]) or bool(re.search(r"历史|示例|引用|example|history", heading[2], re.I))
            stack.append((level, ignored))
            continue
        if not stack or not stack[-1][1]:
            text = re.sub(r"^[-*+]\s+", "", line)
            if not re.match(r"^(?:历史|旧规则|旧结论|原结论|示例|例如)[:：\s]", text):
                result.append(line)
    return result


def scope_requires_global_skills(task: dict[str, Any]) -> bool:
    """True means no safe exclusion; no Plan exclusion or unreadable Plan closes it."""
    try:
        record = task.get("plan") or {}
        plan = record.get("result") or {}
        if not record.get("approved") or plan.get("delivery_kind") != "implementation":
            return True
        source = str(record.get("markdown") or plan.get("markdown") or "")
        if record.get("finalPath"):
            path = Path(record["finalPath"])
            if not path.is_absolute():
                path = Path((task.get("worktree") or {}).get("path") or "") / path
            source = path.read_text(encoding="utf-8")
        normative = [task.get("title", ""), *list(plan.get("scope") or []), *list(plan.get("acceptance") or [])]
        normative += logs._normative_plan_lines(source)
        if any((_TOPIC.search(str(line)) or _strict_required(str(line)))
               and (_strict_required(str(line)) or not _scope_excluded(str(line)) and _REPAIR.search(str(line)))
               for line in normative):
            return True
        # Explicit user scope changes outrank an older exclusion. Generic assent
        # is not a scope change, and model prose is never a user directive.
        for event in latest_user_inputs(task, limit=40):
            for value in [event.get("note", ""), *list((event.get("answers") or {}).values())]:
                text = str(value)
                if not _TOPIC.search(text) and not _strict_required(text):
                    continue
                # A simultaneous strict pass requirement takes precedence over
                # "maintenance does not block"; do not guess which one to drop.
                if _strict_required(text):
                    return True
                if _scope_excluded(text) or re.search(r"(?:不要|无需|不用|不必).{0,15}(?:修复|清理|治理)|另行维护|独立治理", text):
                    break
                if _REPAIR.search(text) or _strict_required(text):
                    return True
            else:
                continue
            break
        exclusions = _plan_lines(source) + list(plan.get("non_scope") or [])
        return not any(_TOPIC.search(str(line)) and _scope_excluded(str(line)) for line in exclusions)
    except (OSError, ValueError, TypeError):
        return True


def _command(command: Any, root: Path) -> bool:
    """Legacy compatibility adapter; does not execute the supplied text."""
    spec = check_specs.legacy(command, root)
    return bool(spec and spec["type"] == check_specs.SKILL_TYPE)


def _safe_member(base: Path, name: str) -> Path:
    relative = Path(name)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ValueError("Unsafe archive member")
    path = base / relative
    path.resolve().relative_to(base)
    return path


def _head_snapshot(root: Path, head: str, destination: Path) -> None:
    archive = logs._git(root, "archive", head, *ROOTS)
    with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
        for member in bundle.getmembers():
            path = _safe_member(destination, member.name)
            if member.isdir():
                path.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                path.parent.mkdir(parents=True, exist_ok=True)
                source = bundle.extractfile(member)
                if source is None:
                    raise ValueError("Missing archive content")
                path.write_bytes(source.read())
                path.chmod(0o755 if member.mode & 0o111 else 0o644)
            elif member.issym():
                (path.parent / member.linkname).resolve().relative_to(destination)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.symlink_to(member.linkname)
            else:
                raise ValueError("Unsupported Git object")


def _manifest(root: Path) -> dict[str, tuple[Any, ...]]:
    """Fingerprint exact checker inputs, including paths not in Git's dirty list.

    It reads SKILL.md/README, tests agents YAML existence, discovers directory
    entries, checks tool symlinks, and flags generated paths. Other skill script
    contents are not consumed; a feature may legitimately change such a script.
    """
    manifest = {}
    for prefix in ROOTS:
        start = root / prefix
        if not start.is_dir() or start.is_symlink():
            raise ValueError("Missing or linked input root")
        for parent, directories, files in os.walk(start, followlinks=False):
            for name in sorted(directories + files):
                path = Path(parent) / name
                relative = path.relative_to(root).as_posix()
                info = path.lstat()
                if path.is_symlink():
                    if prefix == "Doc/Skills":
                        raise ValueError("Unexpected shared-source link")
                    target = os.readlink(path)
                    path.resolve().relative_to(root)
                    manifest[relative] = ("link", target)
                elif path.is_dir():
                    manifest[relative] = ("directory",)
                elif path.is_file():
                    read_contents = (prefix != "Doc/Skills" or name in {"SKILL.md", "README.md", "openai.yaml", ".DS_Store"}
                                     or path.suffix in {".pyc", ".pyo"} or relative == SCANNER)
                    content = hashlib.sha256(path.read_bytes()).hexdigest() if read_contents else "not-read-by-checker"
                    # Git preserves executable/non-executable, not checkout umask.
                    manifest[relative] = ("file", bool(stat.S_IMODE(info.st_mode) & 0o111), content)
                else:
                    raise ValueError("Unsupported input type")
    return manifest


def _scan(script: Path, root: Path) -> dict[str, Any]:
    result = logs._run([sys.executable, "-I", "-B", str(script), "--project-root", str(root), "--strict"], root)
    if result.returncode != 1 or result.stderr or len(result.stdout) > 1024 * 1024:
        raise ValueError("Not an observed warning-only strict failure")
    warnings, okay = [], []
    counts = None
    for line in result.stdout.decode("utf-8").splitlines():
        if not line:
            continue
        summary = re.fullmatch(r"Summary: errors=(\d+) warnings=(\d+) ok=(\d+)", line)
        if summary:
            if counts is not None:
                raise ValueError("Duplicate summary")
            counts = tuple(int(value) for value in summary.groups())
        elif line.startswith("[WARN] "):
            warnings.append(line)
        elif re.fullmatch(r"\[OK\] (?:codex|claude|cursor): [a-z0-9-]+: linked to shared source", line):
            okay.append(line)
        else:
            raise ValueError("Error or unsupported scanner output")
    if counts != (0, len(warnings), len(okay)) or not warnings:
        raise ValueError("Incomplete findings")
    names = sorted(path.name for path in (root / "Doc/Skills").iterdir()
                   if path.is_dir() and (path / "SKILL.md").is_file())
    if not names:
        raise ValueError("Missing skills")
    for tool in ("codex", "claude"):
        if {line for line in okay if line.startswith(f"[OK] {tool}:")} != {
                f"[OK] {tool}: {name}: linked to shared source" for name in names}:
            raise ValueError("Current execution-tool entry is unhealthy")
    affected = set()
    for warning in warnings:
        cursor = re.fullmatch(r"\[WARN\] cursor: ([a-z0-9-]+): (not linked|path is not a symlink)", warning)
        generated = re.fullmatch(r"\[WARN\] generated: (Cache directory|Generated file): ([^\n]+)", warning)
        if cursor:
            if cursor[1] not in names:
                raise ValueError("Unknown skill warning")
            affected.add(".cursor/skills/" + cursor[1])
        elif generated:
            path = generated[2]
            if (generated[1] == "Cache directory" and Path(path).name != "__pycache__"
                    or generated[1] == "Generated file" and not path.endswith(".pyc")):
                raise ValueError("Unrecognized generated-file warning")
            _safe_member(root, "Doc/Skills/" + path)
            affected.add("Doc/Skills/" + path)
        else:
            raise ValueError("Unsupported warning")
    return {"warnings": warnings, "okay": okay, "counts": counts, "affected_paths": sorted(affected)}


def classify(task: dict[str, Any], result: dict[str, Any], context: dict[str, Any], round_paths: Any = ()) -> dict[str, Any] | None:
    try:
        if scope_requires_global_skills(task):
            return None
        basis = {key: str(context.get(key) or "") for key in logs.BASIS_KEYS}
        if not all(basis[key] for key in ("worktree", "head", "code_digest", "plan_digest")):
            return None
        root = Path(basis["worktree"]).resolve()
        if root != Path((task.get("worktree") or {}).get("path") or "").resolve():
            return None
        head = logs._git(root, "rev-parse", "HEAD").decode().strip()
        if head != basis["head"] or not re.fullmatch(r"[a-f0-9]{40,64}", head):
            return None
        candidates = [check for check in result.get("verification") or [] if isinstance(check, dict)
                      and check.get("status") == "failed" and check.get("check_id") and check.get("scope")
                      and (check_specs.request(check, root) or {}).get("type") == check_specs.SKILL_TYPE]
        if not candidates:
            return None
        execution = task.get("execution") or {}
        owned = set(execution.get("taskChangedFiles") or [])
        mixed = set(execution.get("taskMixedChangedFiles") or [])
        excluded = owned | mixed | set(execution.get("roundChangedFiles") or []) | set(round_paths or [])
        excluded |= set(result.get("changed_files") or [])
        if SCANNER in excluded:
            return None
        code = {path for path in owned - mixed if isinstance(path, str)
                and not path.lower().startswith(("doc/", "docs/")) and Path(path).suffix in logs._CODE_SUFFIXES}
        if not code:
            return None
        fingerprints = execution.get("taskChangedFileFingerprints") or {}
        code_bytes = {}
        for path in code:
            candidate = logs._safe_path(root, path)
            content = candidate.read_bytes()
            if fingerprints.get(path) != hashlib.sha256(str(candidate.lstat().st_mode).encode("ascii") + content).hexdigest():
                return None
            code_bytes[path] = content
        scanner = logs._head_bytes(root, head, SCANNER)
        if hashlib.sha256(scanner).hexdigest() not in TRUSTED_SCANNER_SHA256:
            return None
        before = _manifest(root)
        with tempfile.TemporaryDirectory(prefix="pfc-baseline-skills-") as temporary:
            baseline = (Path(temporary) / "head").resolve()
            baseline.mkdir()
            _head_snapshot(root, head, baseline)
            if _manifest(baseline) != before:
                return None
            # Execute the pinned snapshot script with isolated imports. No skill
            # implementation or tracked pyc is imported or executed by it.
            script = baseline / SCANNER
            old_report = _scan(script, baseline)
            report = _scan(script, root)
            if old_report != report:
                return None
        for path in report["affected_paths"]:
            if any(path == value or path.startswith(str(value) + "/") or str(value).startswith(path + "/") for value in excluded):
                return None
        if _manifest(root) != before or logs._git(root, "rev-parse", "HEAD").decode().strip() != head:
            return None
        if any(logs._safe_path(root, path).read_bytes() != content for path, content in code_bytes.items()):
            return None
        checks = [{"check_id": check["check_id"], "scope": check["scope"], "command": check.get("command", ""),
                   "spec": check_specs.request(check, root), "signature": logs._signature(check)} for check in candidates]
        return {"kind": KIND, "task_id": str(task.get("id") or ""), "basis": basis, "checks": checks, "check_ids": [item["check_id"] for item in checks],
                "errors": [], "warnings": report["warnings"], "affected_paths": report["affected_paths"],
                "input_manifest_digest": hashlib.sha256(json.dumps(before, sort_keys=True).encode()).hexdigest(),
                "evidence": [
                    f"当前与隔离 HEAD {head} 均实际运行严格检查：exit=1, errors=0, warnings={len(report['warnings'])}；全部诊断一致，原 failed 保留。",
                    "已核对检查器、技能元数据、工具链接及目录结构、已跟踪缓存与 HEAD 一致；警告路径不属于本任务改动，未执行缓存内容。",
                    "Codex 和 Claude 当前项目入口全部正常；批准 Plan 明确将既有技能治理排除为当前业务任务门禁。",
                    "仅历史 Cursor 入口/缓存警告不阻塞本任务；治理问题未修复，业务 Review、实际失败和人工验收门禁保持。",
                ]}
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError, tarfile.TarError):
        return None


def matches(check: dict[str, Any], assessment: Any, context: dict[str, Any]) -> bool:
    if not isinstance(assessment, dict) or assessment.get("kind") != KIND:
        return False
    return logs.matches(check, {**assessment, "kind": logs.KIND}, context)


def current_inputs_match(assessment: Any, root: Path) -> bool:
    """Cheap GET/Review freshness check; never reruns the scanner or writes.

    Git ignores some generated inputs, so a matching code digest alone cannot
    retain this assessment. Call once before displaying/reusing its check list.
    """
    try:
        if not isinstance(assessment, dict) or assessment.get("kind") != KIND:
            return False
        root = Path(root).resolve()
        if root != Path((assessment.get("basis") or {}).get("worktree") or "").resolve():
            return False
        expected = assessment.get("input_manifest_digest")
        return bool(expected) and expected == hashlib.sha256(json.dumps(_manifest(root), sort_keys=True).encode()).hexdigest()
    except (OSError, ValueError, TypeError):
        return False
