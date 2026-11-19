"""Task-local, evidence-backed accounting for shared knowledge.

The caller owns persistence and locking.  Model output is a declaration, never
an execution receipt.  This module records observable inputs and artifacts; it
does not infer a model's internal reasoning or causality.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import shlex
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DECISIONS = {"action", "reference", "not_applicable", "conflict", "uncertain"}
REVIEW_VERDICTS = {"supported", "needs_fix", "pending_verification", "not_applicable"}
TERMINAL_FAILURES = {"failed", "cancelled", "interrupted", "error"}
SENT_STATUSES = {"started", "submitted", "completed", "failed", "cancelled", "interrupted", "error"}
IMPLEMENTATION_STAGES = {"execution", "acceptance-fix", "acceptance_fix", "bugfix"}
PLANNING_STAGES = {"discussion", "plan"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _text(value: Any, limit: int = 20000) -> str:
    return str(value or "").replace("\x00", "").strip()[:limit]


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def _strings(value: Any) -> list[str]:
    return list(dict.fromkeys(_text(item, 2000) for item in value if isinstance(item, str) and item.strip())) if isinstance(value, list) else []


def _state(task: dict[str, Any]) -> dict[str, Any]:
    state = task.setdefault("knowledgeUsage", {})
    state.setdefault("schemaVersion", 1)
    for key in ("snapshots", "items", "sources"):
        state.setdefault(key, {})
    for key in ("recalls", "runs", "warnings"):
        state.setdefault(key, [])
    return state


def _version(item: dict[str, Any]) -> str:
    return _hash({key: item.get(key) for key in (
        "title", "content", "kind", "scope", "tags", "evidence", "projectKey", "repositoryUrl", "appliesTo", "nonScope",
    )})


def _history(item: dict[str, Any], event: str, detail: str, *, run_id: str = "", status: str = "") -> None:
    item.setdefault("history", []).append({"at": _now(), "event": event, "detail": detail, "runId": run_id, "status": status})


def _warning(state: dict[str, Any], run_id: str, detail: str) -> None:
    state["warnings"].append({"at": _now(), "runId": run_id, "detail": detail})


def _file_hash(path: Path) -> str:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(65536), b""):
                digest.update(block)
        return digest.hexdigest()
    except OSError:
        return ""


def _file_ref(reference: str, cwd: str | Path) -> dict[str, Any] | None:
    """Only relative, in-worktree files can serve as code evidence."""
    match = re.fullmatch(r"(.+?)(?::(\d+)(?:-\d+)?)?", _text(reference, 2000))
    if not match:
        return None
    relative, line_text = match.group(1), match.group(2)
    root = Path(cwd).resolve()
    raw = Path(relative)
    if raw.is_absolute() or ".." in raw.parts:
        return None
    try:
        path = (root / raw).resolve()
        path.relative_to(root)
        if not path.is_file():
            return None
        if line_text and (int(line_text) < 1 or int(line_text) > len(path.read_bytes().splitlines())):
            return None
    except (OSError, ValueError):
        return None
    fingerprint = _file_hash(path)
    if not fingerprint:
        return None
    return {"kind": "file", "reference": reference, "path": str(path.relative_to(root)), "fingerprint": fingerprint,
            "detail": "已读取当前文件并记录内容指纹", "status": "current"}


def _plan_text(task: dict[str, Any]) -> str:
    plan = task.get("plan") or {}
    path = _text(plan.get("finalPath"), 4000)
    if path:
        try:
            return Path(path).read_text(encoding="utf-8")
        except OSError:
            pass
    return str(plan.get("markdown") or (plan.get("result") or {}).get("markdown") or "")


def _source_snapshot(cwd: str | Path) -> dict[str, Any]:
    """Content identity survives staging/committing; keep sparse historical data.

Clean Git blobs come from the recorded HEAD, dirty files from immutable hashes.
The full tree is used only to compute a digest and is not persisted per tool.
"""
    root = Path(cwd).resolve()
    try:
        result = subprocess.run(["git", "-C", str(root), "status", "--porcelain=v1", "-z", "--untracked-files=all"], capture_output=True, timeout=10, check=False)
        if result.returncode == 0:
            head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, timeout=5, check=False).stdout.decode(errors="replace").strip()
            tree_result = subprocess.run(["git", "-C", str(root), "ls-tree", "-r", "-z", "HEAD"], capture_output=True, timeout=10, check=False)
            tree = {}
            for record in tree_result.stdout.decode(errors="replace").split("\x00"):
                if "\t" in record:
                    info, relative = record.split("\t", 1)
                    tree[relative] = info.split()[-1]
            records = result.stdout.decode(errors="replace").split("\x00")
            overrides = {}
            index = 0
            while index < len(records):
                record = records[index]
                index += 1
                if not record:
                    continue
                relative = record[3:]
                path = (root / relative).resolve()
                try:
                    path.relative_to(root)
                except ValueError:
                    return {}
                overrides[relative] = _file_hash(path) if path.is_file() else "missing"
                if path.is_file():
                    content = path.read_bytes()
                    blob = b"blob " + str(len(content)).encode() + b"\x00" + content
                    use_sha256 = bool(tree) and len(next(iter(tree.values()))) == 64
                    tree[relative] = (hashlib.sha256(blob) if use_sha256 else hashlib.sha1(blob)).hexdigest()
                else:
                    tree.pop(relative, None)
                if record[:1] in {"R", "C"} or record[1:2] in {"R", "C"}:
                    if index < len(records) and "R" in record[:2]:
                        original = records[index]
                        overrides[original] = "missing"
                        tree.pop(original, None)
                    index += 1
            return {"kind": "git", "head": head, "overrides": overrides, "digest": _hash(tree)}
        # Small non-Git fixtures and explicitly configured non-Git workspaces.
        files = sorted(path for path in root.rglob("*") if path.is_file() and ".git" not in path.parts)
        if len(files) > 2000:
            return {}
        hashes = {str(path.relative_to(root)): _file_hash(path) for path in files}
        return {"kind": "files", "overrides": hashes, "digest": _hash(hashes)}
    except (OSError, subprocess.SubprocessError):
        return {}


def _source_digest(cwd: str | Path) -> str:
    return _source_snapshot(cwd).get("digest", "")


def _snapshot_file_hash(snapshot: dict[str, Any], path: str, cwd: str | Path) -> str:
    if path in snapshot.get("overrides", {}):
        return snapshot["overrides"][path]
    if snapshot.get("kind") != "git" or not snapshot.get("head"):
        return ""
    try:
        result = subprocess.run(["git", "-C", str(cwd), "show", snapshot["head"] + ":" + path], capture_output=True, timeout=10, check=False)
        return hashlib.sha256(result.stdout).hexdigest() if result.returncode == 0 else "missing"
    except (OSError, subprocess.SubprocessError):
        return ""


def _scope_files(usage: dict[str, Any], cwd: str | Path) -> dict[str, str]:
    result = {}
    for entry in usage.get("evidence", []):
        if entry.get("kind") == "file" and entry.get("path"):
            current = _file_ref(entry["reference"], cwd)
            result[entry["path"]] = current["fingerprint"] if current else "missing"
    return result


def _check_current(check: dict[str, Any], usage: dict[str, Any], cwd: str | Path, source_digest: str) -> bool:
    return (check.get("scopeFiles") == _scope_files(usage, cwd)) if check.get("scopeFiles") else bool(source_digest and check.get("sourceDigest") == source_digest)


def _command_key(command: Any) -> str:
    text = _text(command, 16000)
    try:
        parts = shlex.split(text)
        if len(parts) == 3 and Path(parts[0]).name in {"sh", "bash", "zsh"} and parts[1] in {"-c", "-lc"}:
            parts = shlex.split(parts[2])
        return json.dumps(parts, ensure_ascii=False)
    except ValueError:
        return text


def manual_case_id(case: dict[str, Any]) -> str:
    return _text(case.get("case_id"), 300) or "legacy-case:" + _hash(case)[:20]


def update_sources(task: dict[str, Any], sources: Any) -> None:
    """Record status/readback results; absent search hits never imply withdrawal."""
    state = _state(task)
    if isinstance(sources, list):
        sources = {str(item.get("id") or ""): item for item in sources if isinstance(item, dict)}
    if not isinstance(sources, dict):
        return
    for memory_id, raw in sources.items():
        if not memory_id or not isinstance(raw, dict):
            continue
        status = str(raw.get("status") or "active")
        version = _version(raw) if "content" in raw else ""
        source = {"status": status, "version": version, "checkedAt": _now(), "error": _text(raw.get("error"), 1200)}
        if status in {"unavailable", "unknown", "error"}:
            previous = state["sources"].get(str(memory_id), {})
            source["version"] = previous.get("version", "")
            source["lastKnownStatus"] = previous.get("lastKnownStatus") or previous.get("status", "unknown")
        state["sources"][str(memory_id)] = source
        for usage in state["items"].values():
            if usage["memoryId"] != str(memory_id):
                continue
            stamp = _hash({"status": status, "version": version})
            if usage.get("sourceStateHash") != stamp:
                usage["sourceStateHash"] = stamp
                _history(usage, "source_checked", "来源状态：" + status + ("；内容版本变化" if version and version != usage["versionHash"] else ""))


def record_recall(task: dict[str, Any], stage: str, query: str, items: Any, status: str, error: str = "") -> str:
    state = _state(task)
    recall_id = str(uuid.uuid4())
    values = [item for item in items if isinstance(item, dict) and item.get("id")] if isinstance(items, list) else []
    update_sources(task, values)
    usage_ids: list[str] = []
    for raw in values:
        memory_id, version = str(raw["id"]), _version(raw)
        usage_id = "ku-" + _hash([memory_id, version])[:24]
        if usage_id not in state["snapshots"]:
            state["snapshots"][usage_id] = {"memory": copy.deepcopy(raw), "versionHash": version, "capturedAt": _now()}
            state["items"][usage_id] = {
                "usageId": usage_id, "memoryId": memory_id, "versionHash": version, "decision": "pending",
                "reason": "", "action": "", "required": False, "history": [], "evidence": [], "checks": [],
                "manualCases": [], "providedRounds": [], "reviewer": {"kind": "none", "label": "未复核", "at": "", "verdict": ""},
            }
            _history(state["items"][usage_id], "recalled", "已检索，尚未确认加入请求")
        usage_ids.append(usage_id)
    # An approved action survives retrieval ranking, empty results and retries.
    usage_ids += [key for key, item in state["items"].items() if item.get("decision") == "action" and key not in usage_ids]
    blocks = []
    for usage_id in usage_ids:
        snapshot, usage = state["snapshots"][usage_id], state["items"][usage_id]
        raw = snapshot["memory"]
        text = (f'<knowledge-memory usage_id="{usage_id}" version="{snapshot["versionHash"]}">\n'
                f"类型：{_text(raw.get('kind'), 80)}；范围：{_text(raw.get('scope'), 80)}\n"
                f"标题：{_text(raw.get('title'), 240)}\n{_text(raw.get('content'), 3000)}\n")
        for key, label in (("appliesTo", "适用前提"), ("nonScope", "不适用范围")):
            if raw.get(key):
                text += label + "：" + json.dumps(raw[key], ensure_ascii=False)[:2000] + "\n"
        if usage.get("decision") == "action":
            label = "已锁定任务义务（不得自行降级）" if usage.get("lockedAction") else "当前拟采用行动（Plan批准前可调整）"
            detail = {"action": usage.get("action", ""), "required": bool(usage.get("required")),
                      "plan_ref": usage.get("planRef", ""), "code_refs": usage.get("codeRefs", []),
                      "check_ids": usage.get("checkIds", []), "manual_case_ids": usage.get("manualCaseIds", []),
                      "checks": [{key: value.get(key) for key in ("checkId", "status", "command")} for value in usage.get("checks", [])],
                      "manual_cases": [{key: value.get(key) for key in ("caseId", "status", "title")} for value in usage.get("manualCases", [])],
                      "status": usage.get("status", "pending"), "missing_or_stale": usage.get("staleReasons", [])}
            text += label + "：\n" + json.dumps(detail, ensure_ascii=False) + "\n"
        source = state["sources"].get(usage["memoryId"], {})
        if source.get("status") != "active" or source.get("version") != usage["versionHash"]:
            text += "来源当前状态：" + str(source.get("status", "unknown")) + "；当前来源版本：" + str(source.get("version", "unknown")) + "。旧快照仅保留历史；若旧行动仍适用，独立Review需明确说明并引用当前有效证据，或由用户核对。\n"
        text += "</knowledge-memory>"
        blocks.append({"usageId": usage_id, "text": text, "hash": _hash(text)})
    explanation = "已发布记忆只作辅助；当前需求、代码、配置和批准的Plan优先。仅据实际适用性声明knowledge_usage，不得声称模型内在因果。"
    if not values:
        explanation += f"\n本次检索状态：{status}。{_text(error, 1000)}"
    context = f'<shared-memory recall_id="{recall_id}">\n{explanation}\n' + "\n".join(block["text"] for block in blocks) + "\n</shared-memory>"
    state["recalls"].append({"id": recall_id, "stage": stage, "query": _text(query, 4000), "status": status,
                             "error": _text(error, 2000), "at": _now(), "retrievedUsageIds": usage_ids[:len(values)],
                             "blocks": blocks, "context": context})
    return context


def has_context(task: dict[str, Any], prompt: str) -> bool:
    return any(recall.get("context") and recall["context"] in prompt for recall in (task.get("knowledgeUsage") or {}).get("recalls", []))


def prompt_usage_ids(task: dict[str, Any], prompt: str) -> list[str]:
    result: list[str] = []
    for recall in (task.get("knowledgeUsage") or {}).get("recalls", []):
        for block in recall.get("blocks", []):
            if block.get("text") and block["text"] in prompt and block["usageId"] not in result:
                result.append(block["usageId"])
    return result


def begin_run(task: dict[str, Any], stage: str, prompt: str, transport: str, cwd: str | Path) -> str:
    state = _state(task)
    run_id = str(uuid.uuid4())
    usage_ids = prompt_usage_ids(task, prompt)
    state["runs"].append({"id": run_id, "stage": stage, "transport": transport, "cwd": str(Path(cwd).resolve()),
                          "status": "prepared", "createdAt": _now(), "promptHash": _hash(prompt), "usageIds": usage_ids,
                          "tools": [], "sourceBefore": _source_digest(cwd) if usage_ids else "", "outputApplied": False,
                          "mode": (task.get("execution") or {}).get("flowMode", "standard")})
    return run_id


def _run(state: dict[str, Any], run_id: str) -> dict[str, Any] | None:
    return next((run for run in state["runs"] if run.get("id") == run_id), None)


def mark_run(task: dict[str, Any], run_id: str, status: str, **meta: Any) -> None:
    state = _state(task)
    run = _run(state, run_id)
    if not run:
        return
    previous = run["status"]
    run["status"] = status
    run["updatedAt"] = _now()
    for key in ("threadId", "turnId", "error", "mode", "sourceRevision", "outputPath"):
        if key in meta:
            run[key] = _text(meta[key], 4000)
    if status in SENT_STATUSES and (run.get("providedAt") or status in {"started", "submitted", "completed"}):
        run["providedAt"] = run.get("providedAt") or _now()
        for usage_id in run["usageIds"]:
            usage = state["items"][usage_id]
            existing = next((item for item in usage["providedRounds"] if item["roundId"] == run_id), None)
            record = {"stage": run["stage"], "roundId": run_id, "providedAt": run["providedAt"], "status": status, "mode": run.get("mode", "standard")}
            if existing:
                existing.update(record)
            else:
                usage["providedRounds"].append(record)
                _history(usage, "provided", "完整片段已加入本轮发起请求", run_id=run_id)


def record_tool(task: dict[str, Any], run_id: str, event: dict[str, Any]) -> None:
    state = _state(task)
    run = _run(state, run_id)
    if not run or not run["usageIds"] or not isinstance(event, dict):
        return
    if event.get("type") == "item.completed":
        item = event.get("item") or {}
    elif event.get("method") == "item/completed":
        params = event.get("params") or {}
        if params.get("threadId") and run.get("threadId") and params["threadId"] != run["threadId"]:
            return
        if run.get("turnId") and params.get("turnId") != run["turnId"]:
            return
        item = params.get("item") or {}
    else:
        return
    if not isinstance(item, dict):
        return
    kind = str(item.get("type") or "")
    if kind not in {"command_execution", "commandExecution", "file_change", "fileChange", "mcp_tool_call", "mcpToolCall"}:
        return
    event_id = str(item.get("id") or _hash(event))
    if any(tool["id"] == event_id for tool in run["tools"]):
        return
    code = item.get("exit_code", item.get("exitCode"))
    snapshot = _source_snapshot(run["cwd"])
    run["tools"].append({"id": event_id, "kind": kind, "command": _text(item.get("command"), 16000),
                         "exitCode": code if isinstance(code, int) and not isinstance(code, bool) else None,
                         "output": _text(item.get("aggregated_output", item.get("aggregatedOutput", item.get("output"))), 4000),
                         "sourceDigest": snapshot.get("digest", ""), "sourceSnapshot": snapshot, "at": _now()})


def _declaration_digest(usage: dict[str, Any]) -> str:
    return _hash({key: usage.get(key) for key in ("decision", "action", "required", "planRef", "codeRefs", "checkIds", "manualCaseIds")})


def _source_state_hash(state: dict[str, Any], usage: dict[str, Any]) -> str:
    source = state["sources"].get(usage["memoryId"], {})
    return _hash(_source_identity(source))


def _source_identity(source: dict[str, Any]) -> dict[str, Any]:
    status = source.get("lastKnownStatus", "unknown") if source.get("status") in {"unavailable", "unknown", "error"} else source.get("status")
    return {"status": status, "version": source.get("version")}


def seal_actions(task: dict[str, Any]) -> None:
    """Called by the controller when the user approves the current Plan."""
    state = task.get("knowledgeUsage") or {}
    for usage in (state.get("items") or {}).values():
        if usage.get("decision") == "action" and usage.get("declarationStage") in PLANNING_STAGES:
            usage["lockedAction"] = {key: copy.deepcopy(usage.get(key)) for key in ("action", "required", "planRef", "checkIds", "manualCaseIds")}


def _evidence_digest(usage: dict[str, Any], task: dict[str, Any], cwd: str | Path) -> str:
    current_files = []
    for evidence in usage.get("evidence", []):
        if evidence.get("kind") == "file":
            current = _file_ref(evidence["reference"], cwd)
            current_files.append((evidence["reference"], current.get("fingerprint") if current else "missing"))
    source = (_state(task)["sources"].get(usage["memoryId"]) or {})
    return _hash({"declaration": _declaration_digest(usage), "files": current_files,
                  "plan": _hash(_plan_text(task)) if usage.get("planRef") else "",
                  "source": _source_identity(source),
                  "checks": usage.get("checks", []), "cases": [(case.get("caseId"), case.get("fingerprint")) for case in usage.get("manualCases", [])]})


def _capture_artifacts(usage: dict[str, Any], task: dict[str, Any], payload: dict[str, Any], cwd: str | Path, *, include_code: bool = True) -> None:
    previous = {item.get("reference"): item for item in usage.get("evidence", []) if item.get("kind") == "file"}
    evidence = []
    for reference in usage.get("codeRefs", []) if include_code else []:
        entry = _file_ref(reference, cwd)
        evidence.append(entry or {"kind": "file", "reference": reference, "path": "", "fingerprint": "", "status": "missing", "detail": "文件或行号不存在，或超出任务目录"})
    plan_ref = usage.get("planRef", "")
    plan = str(payload.get("markdown") or _plan_text(task))
    if plan_ref:
        evidence.append({"kind": "plan", "reference": plan_ref, "fingerprint": _hash(plan),
                         "status": "current" if plan and (plan_ref in plan or _file_ref(plan_ref, cwd)) else "missing", "detail": "对应Plan引用"})
        usage["planFingerprint"] = _hash(plan)
    usage["evidence"] = evidence
    if previous and any(item.get("fingerprint") != previous.get(item.get("reference"), {}).get("fingerprint") for item in evidence if item["kind"] == "file"):
        usage.pop("review", None)
        usage.pop("manualConfirmation", None)


def _capture_checks(usage: dict[str, Any], run: dict[str, Any], payload: dict[str, Any], cwd: str | Path) -> None:
    source = _source_digest(cwd)
    reports = {str(item.get("check_id") or ""): item for item in payload.get("verification", []) if isinstance(item, dict)}
    old_checks = {item["checkId"]: item for item in usage.get("checks", [])}
    checks = []
    for check_id in usage.get("checkIds", []):
        report = reports.get(check_id)
        if not report:
            checks.append(copy.deepcopy(old_checks.get(check_id) or {"checkId": check_id, "status": "missing", "result": "本轮没有关联检查记录", "runId": run["id"]}))
            continue
        command = _text(report.get("command"), 16000)
        matches = [tool for tool in run["tools"] if command and _command_key(tool.get("command")) == _command_key(command)]
        tool = matches[-1] if matches else None
        status = "unverified"
        if report.get("status") == "failed" or tool and tool.get("exitCode") is not None and tool["exitCode"] != 0:
            status = "failed"
        elif (report.get("status") == "passed" and tool and tool.get("exitCode") == 0 and source
              and (all(_snapshot_file_hash(tool.get("sourceSnapshot") or {}, path, cwd) == fingerprint
                       for path, fingerprint in _scope_files(usage, cwd).items()) if _scope_files(usage, cwd)
                   else tool.get("sourceDigest") == source)):
            status = "passed"
        elif report.get("status") == "skipped":
            status = "skipped"
        previous = old_checks.get(check_id)
        if previous and previous.get("status") == "failed" and (status != "passed" or previous.get("runId") == run["id"]):
            checks.append(copy.deepcopy(previous))
            continue
        checks.append({"checkId": check_id, "check": _text(report.get("check"), 1000), "status": status,
                       "result": _text(report.get("result"), 2000), "command": command, "runId": run["id"],
                       "toolId": tool.get("id", "") if tool else "", "sourceDigest": source, "scopeFiles": _scope_files(usage, cwd),
                       "evidence": tool.get("output", "") if tool else ""})
    usage["checks"] = checks
    cases = payload.get("manual_cases")
    if not isinstance(cases, list):
        cases = ((payload.get("result") or {}).get("manual_cases") or [])
    indexed = {manual_case_id(case): (index, case) for index, case in enumerate(cases) if isinstance(case, dict)}
    old_cases = {case["caseId"]: case for case in usage.get("manualCases", [])}
    manual = []
    for case_id in usage.get("manualCaseIds", []):
        match = indexed.get(case_id)
        if match:
            index, case = match
            manual.append({"caseId": case_id, "index": index, "title": _text(case.get("title"), 600), "fingerprint": _hash(case),
                           "status": "pending", "approved": False, "sourceDigest": source, "scopeFiles": _scope_files(usage, cwd), "runId": run["id"]})
        else:
            manual.append(copy.deepcopy(old_cases.get(case_id) or {"caseId": case_id, "index": -1, "title": case_id, "status": "missing", "approved": False}))
    usage["manualCases"] = manual


def apply_output(task: dict[str, Any], run_id: str, payload: dict[str, Any], cwd: str | Path, stage: str) -> None:
    state = _state(task)
    run = _run(state, run_id)
    if not run or run.get("status") != "completed":
        _warning(state, run_id, "未完成的运行不能提供采纳或验证结论")
        return
    if run.get("outputApplied"):
        return
    run["outputApplied"] = True
    allowed = set(run["usageIds"])
    rows = payload.get("knowledge_review" if stage == "review" else "knowledge_usage") or []
    if not isinstance(rows, list):
        _warning(state, run_id, "沉淀使用输出不是数组")
        return
    declared_ids = {str(row.get("usage_id") or "") for row in rows if isinstance(row, dict)}
    duplicate_ids = {usage_id for usage_id in declared_ids if sum(isinstance(row, dict) and str(row.get("usage_id") or "") == usage_id for row in rows) > 1}
    for duplicate_id in sorted(duplicate_ids):
        _warning(state, run_id, "本轮同一沉淀ID重复声明，未采纳歧义结论：" + duplicate_id)
    for missing_id in sorted(allowed - declared_ids):
        _warning(state, run_id, "本轮遗漏沉淀判断，未推断不适用或已落实：" + missing_id)
        if stage == "review" and state["items"][missing_id].get("decision") == "action":
            state["items"][missing_id]["review"] = {"runId": run_id, "verdict": "missing", "independent": False,
                                                    "detail": "本轮未返回该行动的独立Review核对", "at": _now()}
    for row in rows:
        if not isinstance(row, dict):
            continue
        usage_id = str(row.get("usage_id") or "")
        if usage_id in duplicate_ids:
            continue
        if usage_id not in allowed:
            _warning(state, run_id, "忽略未在本轮完整提供的沉淀ID：" + usage_id)
            continue
        usage = state["items"][usage_id]
        if stage == "review":
            verdict = str(row.get("verdict") or "")
            if verdict not in REVIEW_VERDICTS:
                continue
            refs = _strings(row.get("evidence_refs"))
            known_paths = {entry.get("path") for entry in usage.get("evidence", []) if entry.get("kind") == "file" and entry.get("path")}
            valid_refs = [ref for ref in refs if (entry := _file_ref(ref, cwd)) and entry["path"] in known_paths]
            actual_checks = {check["checkId"] for check in usage.get("checks", []) if check.get("toolId") and check.get("status") == "passed"}
            valid_refs += [ref for ref in refs if ref.removeprefix("check:") in actual_checks]
            current_cases = {manual_case_id(case): case for case in
                             ((task.get("execution") or {}).get("result") or {}).get("manual_cases", [])
                             if isinstance(case, dict)}
            # A reviewer may inspect the concrete acceptance definition without
            # pretending to have run it. The original user checks still decide
            # whether that case has actually passed.
            current_manual = {case["caseId"] for case in usage.get("manualCases", [])
                              if case.get("caseId") in current_cases
                              and case.get("fingerprint") == _hash(current_cases[case["caseId"]])
                              and _check_current(case, usage, cwd, _source_digest(cwd))}
            valid_refs += [ref for ref in refs if ref.removeprefix("manual:") in current_manual]
            independent = bool(run["id"] != usage.get("declarationRunId") and run.get("tools") and valid_refs)
            if independent and verdict == "supported" and _text(row.get("detail")):
                usage["sourceResolutionHash"] = _source_state_hash(state, usage)
            usage["review"] = {"runId": run_id, "verdict": verdict, "detail": _text(row.get("detail"), 4000),
                               "evidenceRefs": refs, "independent": independent, "evidenceDigest": _evidence_digest(usage, task, cwd), "at": _now()}
            _history(usage, "review", _text(row.get("detail"), 4000), run_id=run_id, status=verdict)
            continue
        decision = str(row.get("decision") or "")
        if decision not in DECISIONS:
            continue
        locked = usage.get("lockedAction")
        can_lock = stage in IMPLEMENTATION_STAGES
        if locked and not can_lock:
            _history(usage, "readonly_assessment", stage + "：" + _text(row.get("reason"), 4000),
                     run_id=run_id, status=decision)
            continue
        if locked and decision != "action":
            _history(usage, "downgrade_rejected", "执行输出不能解除既有行动义务", run_id=run_id)
            continue
        before = _declaration_digest(usage)
        usage.update({"decision": decision, "reason": _text(row.get("reason"), 4000), "action": _text(row.get("action"), 4000),
                      "required": bool(row.get("required")) if can_lock or stage in PLANNING_STAGES else False,
                      "planRef": _text(row.get("plan_ref"), 2000),
                      "codeRefs": _strings(row.get("code_refs")), "checkIds": _strings(row.get("check_ids")),
                      "manualCaseIds": _strings(row.get("manual_case_ids")), "declarationRunId": run_id,
                      "declarationStage": stage, "proposedOnly": decision == "action" and not can_lock})
        if locked:
            usage["action"], usage["required"] = locked.get("action", ""), bool(locked.get("required")) or usage["required"]
            usage["planRef"] = locked.get("planRef") or usage["planRef"]
            for key in ("checkIds", "manualCaseIds"):
                usage[key] = list(dict.fromkeys((locked.get(key) or []) + usage[key]))
        if before != _declaration_digest(usage):
            usage.pop("review", None)
            usage.pop("manualConfirmation", None)
        if decision == "action":
            _capture_artifacts(usage, task, payload, cwd, include_code=can_lock)
            if can_lock:
                _capture_checks(usage, run, payload, cwd)
                usage["artifactRunId"] = run_id
                usage["sourceDigest"] = _source_digest(cwd)
                usage["lockedAction"] = {key: copy.deepcopy(usage.get(key)) for key in ("action", "required", "planRef", "checkIds", "manualCaseIds")}
            else:
                usage["checks"], usage["manualCases"] = [], []
        _history(usage, "declaration", usage["reason"], run_id=run_id, status=decision)
    refresh(task, cwd)


def refresh(task: dict[str, Any], cwd: str | Path) -> None:
    if not task.get("knowledgeUsage"):
        return
    state = _state(task)
    source_digest: str | None = None
    cases = ((task.get("execution") or {}).get("result") or {}).get("manual_cases") or []
    indexed = {manual_case_id(case): (index, case) for index, case in enumerate(cases) if isinstance(case, dict)}
    verification = task.get("verification") or {}
    checks = verification.get("checks") or []
    plan = _plan_text(task)
    for usage in state["items"].values():
        stale: list[str] = []
        source = state["sources"].get(usage["memoryId"], {})
        source_resolved = usage.get("sourceResolutionHash") == _source_state_hash(state, usage)
        if not source_resolved and source.get("status") in {"deprecated", "candidate", "missing"}:
            stale.append("来源已撤回、停用或不存在")
        if not source_resolved and source.get("version") and source["version"] != usage["versionHash"]:
            stale.append("来源内容版本已经变化")
        for entry in usage.get("evidence", []):
            if entry["kind"] == "file":
                current = _file_ref(entry["reference"], cwd)
                entry["status"] = "current" if current and entry.get("fingerprint") == current["fingerprint"] else "stale" if entry.get("fingerprint") else "missing"
                if entry["status"] == "stale":
                    stale.append("文件证据已改变：" + entry["reference"])
            elif entry["kind"] == "plan" and plan:
                entry["status"] = "current" if entry.get("fingerprint") == _hash(plan) else "stale"
                if entry["status"] == "stale":
                    stale.append("Plan内容已改变")
        if usage.get("checks") or usage.get("manualCases"):
            if source_digest is None:
                source_digest = _source_digest(cwd)
            for check in usage.get("checks", []):
                if check.get("status") == "passed" and not _check_current(check, usage, cwd, source_digest):
                    check["status"] = "stale"
                    stale.append("自动检查对应的源码版本已经变化")
            for case in usage.get("manualCases", []):
                match = indexed.get(case["caseId"])
                if not match:
                    case.update({"status": "missing", "approved": False})
                    continue
                index, current = match
                same = _hash(current) == case.get("fingerprint") and _check_current(case, usage, cwd, source_digest)
                approved = same and index < len(checks) and bool(checks[index])
                case.update({"index": index, "approved": approved, "status": "passed" if approved else "pending" if same else "stale"})
                if not same:
                    stale.append("人工验收项或对应源码版本已经变化")
        usage["staleReasons"] = list(dict.fromkeys(stale))
        usage["sourceStatus"] = source.get("status", "unknown")
        usage["sourceWarning"] = "共享来源状态暂不可核对，以下保留历史证据" if usage["sourceStatus"] in {"unknown", "unavailable", "error"} else ""
        usage["evidenceDigest"] = _evidence_digest(usage, task, cwd)
        review = usage.get("review") or {}
        confirmation = usage.get("manualConfirmation") or {}
        review_current = bool(review.get("independent") and review.get("evidenceDigest") == usage["evidenceDigest"])
        manual_current = bool(confirmation.get("evidenceDigest") == usage["evidenceDigest"])
        if review_current:
            usage["reviewer"] = {"kind": "independent", "label": "独立Review", "at": review.get("at", ""), "verdict": review.get("verdict", "")}
        elif manual_current:
            usage["reviewer"] = {"kind": "manual", "label": "用户逐项确认", "at": confirmation.get("at", ""), "verdict": "supported"}
        else:
            usage["reviewer"] = {"kind": "none", "label": "未完成当前版本复核", "at": "", "verdict": ""}
        files = [entry for entry in usage.get("evidence", []) if entry["kind"] == "file"]
        actual_commands = [check for check in usage.get("checks", []) if check.get("toolId") and check.get("status") == "passed"]
        current_manual = [case for case in usage.get("manualCases", [])
                          if case.get("fingerprint") and case.get("status") in {"pending", "passed"}]
        artifacts_valid = bool(files or actual_commands or current_manual) and all(entry["status"] == "current" for entry in usage.get("evidence", []))
        verification_complete = (all(check.get("status") == "passed" for check in usage.get("checks", []))
                                 and all(case.get("approved") for case in usage.get("manualCases", [])))
        review_complete = bool(review_current and (
            review.get("verdict") == "supported"
            or review.get("verdict") == "pending_verification"
            and (usage.get("checks") or usage.get("manualCases")) and verification_complete))
        usage["canConfirm"] = bool(usage.get("decision") == "action" and not usage.get("proposedOnly") and artifacts_valid
                                   and not any(not reason.startswith("来源") for reason in stale)
                                   and not any(check.get("status") == "failed" for check in usage.get("checks", [])))
        previous_status = usage.get("status")
        decision = usage.get("decision", "pending")
        if not usage["providedRounds"]:
            status = "not_provided"
        elif decision != "action":
            status = decision
        elif stale:
            status = "stale"
        elif any(check.get("status") == "failed" for check in usage.get("checks", [])):
            status = "needs_fix"
        elif review_current and review.get("verdict") == "needs_fix":
            status = "needs_fix"
        elif usage.get("proposedOnly"):
            status = "planned"
        elif not artifacts_valid:
            status = "planned" if any(entry["kind"] == "plan" and entry["status"] == "current" for entry in usage.get("evidence", [])) else "declared"
        elif not (manual_current or review_complete):
            status = "pending_verification" if review_current and review.get("verdict") == "pending_verification" else "declared"
        elif not verification_complete:
            status = "pending_verification"
        else:
            status = "verified"
        usage["status"] = status
        usage["verificationLevel"] = "mixed" if usage.get("checks") and usage.get("manualCases") else "automated" if usage.get("checks") else "manual" if usage.get("manualCases") else "static"
        implementation_evidence = bool(files or actual_commands) or bool(
            usage.get("manualCases") and all(case.get("approved") for case in usage["manualCases"]))
        usage["implemented"] = bool(not usage.get("proposedOnly") and artifacts_valid and implementation_evidence and not stale
                                    and (manual_current or review_current and review.get("verdict") in {"supported", "pending_verification"}))
        if previous_status != status:
            _history(usage, "status", "当前证据状态更新", status=status)


def confirm_manual(task: dict[str, Any], usage_ids: list[str], cwd: str | Path, evidence_digest: Any = None, note: str = "") -> dict[str, Any]:
    refresh(task, cwd)
    state = _state(task)
    targets = []
    for usage_id in _strings(usage_ids):
        usage = state["items"].get(usage_id)
        expected = evidence_digest.get(usage_id) if isinstance(evidence_digest, dict) else evidence_digest
        if not usage or not usage.get("canConfirm"):
            raise ValueError("该沉淀没有当前版本的有效产物，无法确认。")
        if not expected or expected != usage["evidenceDigest"]:
            raise ValueError("证据已经变化，请刷新后重新核对。")
        if any(reason.startswith("来源") for reason in usage.get("staleReasons", [])) and not _text(note):
            raise ValueError("来源已变化，请说明核对后该条旧规则为何仍适用于本任务。")
        targets.append(usage)
    if not targets:
        raise ValueError("请选择需要核对的沉淀条目。")
    for usage in targets:
        usage["manualConfirmation"] = {"evidenceDigest": usage["evidenceDigest"], "at": _now(), "note": _text(note, 4000)}
        usage["sourceResolutionHash"] = _source_state_hash(state, usage)
        _history(usage, "manual_confirmation", _text(note, 4000) or "用户已核对当前产物；对应真机验收仍以原验收项为准")
    refresh(task, cwd)
    return view(task)


def blockers(task: dict[str, Any], phase: str = "execution") -> list[str]:
    state = task.get("knowledgeUsage") or {}
    result = []
    for usage_id, usage in (state.get("items") or {}).items():
        if usage.get("decision") != "action" or not usage.get("required"):
            continue
        title = ((state.get("snapshots") or {}).get(usage_id, {}).get("memory") or {}).get("title", usage_id)
        if phase == "execution":
            # Review happens after this gate; lack of Review must not deadlock it.
            files = [entry for entry in usage.get("evidence", []) if entry.get("kind") == "file"]
            commands = [check for check in usage.get("checks", []) if check.get("toolId") and check.get("status") in {"passed", "failed"}]
            manual = [case for case in usage.get("manualCases", [])
                      if case.get("fingerprint") and case.get("status") in {"pending", "passed"}]
            if not (files or commands or manual) or any(entry.get("status") != "current" for entry in files):
                result.append(f"沉淀义务缺少当前有效产物：{title}")
            if any(check.get("status") == "failed" for check in usage.get("checks", [])):
                result.append(f"沉淀义务的真实检查仍失败：{title}")
        elif usage.get("status") != "verified":
            result.append(f"沉淀义务尚未完成当前版本核对与必需验证：{title}")
    return result


def view(task: dict[str, Any], cwd: str | Path | None = None) -> dict[str, Any]:
    if cwd is not None and task.get("knowledgeUsage"):
        refresh(task, cwd)
    state = task.get("knowledgeUsage") or {}
    items = []
    for usage_id, raw in (state.get("items") or {}).items():
        usage = copy.deepcopy(raw)
        memory = ((state.get("snapshots") or {}).get(usage_id, {}).get("memory") or {})
        usage.update({"title": memory.get("title", ""), "content": memory.get("content", ""), "scope": memory.get("scope", ""),
                      "kind": memory.get("kind", ""), "sourceEvidence": memory.get("evidence", []),
                      "status": usage.get("status", "not_provided"), "evidenceDigest": usage.get("evidenceDigest", ""), "canConfirm": usage.get("canConfirm", False)})
        items.append(usage)
    recalls = state.get("recalls") or []
    availability = "legacy" if not state else "recorded" if items else "empty"
    if recalls:
        status = recalls[-1].get("status")
        if status in {"disabled", "unavailable", "error"}:
            availability = "unavailable" if status == "error" else status
    summary = {"provided": sum(bool(item.get("providedRounds")) for item in items),
               "adopted": sum(item.get("decision") == "action" for item in items),
               "implemented": sum(bool(item.get("implemented")) for item in items),
               "verified": sum(item.get("status") == "verified" for item in items),
               "pending": sum(item.get("status") not in {"verified", "reference", "not_applicable", "not_provided"} for item in items)}
    summary["pendingVerification"] = sum(item.get("status") == "pending_verification" for item in items)
    summary["pendingReview"] = summary["pending"] - summary["pendingVerification"]
    return {"availability": availability, "summary": summary, "items": items,
            "runs": [{key: copy.deepcopy(value) for key, value in run.items() if key not in {"tools", "cwd"}} for run in state.get("runs", [])],
            "recalls": [{key: copy.deepcopy(value) for key, value in recall.items() if key not in {"context", "blocks"}} for recall in recalls],
            "warnings": copy.deepcopy(state.get("warnings", []))}


def reverse_usage(tasks: Any, memory_id: str) -> list[dict[str, Any]]:
    result = []
    values = tasks.values() if isinstance(tasks, dict) else tasks
    for task in values or []:
        if not isinstance(task, dict):
            continue
        matched = [item for item in view(task)["items"] if item.get("memoryId") == memory_id]
        if matched:
            latest = matched[-1]
            result.append({"taskId": task.get("id", ""), "taskTitle": task.get("title", ""), "title": task.get("title", ""),
                           "projectId": task.get("projectId", ""), "archived": bool(task.get("archived")),
                           "usageId": latest["usageId"], "versionHash": latest["versionHash"], "status": latest["status"],
                           "decision": latest["decision"], "action": latest.get("action", ""), "providedRounds": latest.get("providedRounds", []),
                           "provided": any(item.get("providedRounds") for item in matched), "adopted": any(item.get("decision") == "action" for item in matched),
                           "verified": any(item.get("status") == "verified" for item in matched),
                           "versions": [{key: item.get(key) for key in ("usageId", "versionHash", "status", "decision", "providedRounds")} for item in matched]})
    return result
