"""Bind a clean linear series of external commits to a task's original reviewed bytes."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import itertools
from pathlib import Path
import re
import shlex

import blocker_recovery
import commit_handoff
import evidence_reuse
import reviewed_external_commit as external
import task_rules

_MISSING = hashlib.sha256(b"missing").hexdigest()
_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def origin(c, task):
    import commit_business_recheck as business
    # A dedicated recheck can update the execution review. Its original input
    # remains the independently observed candidate, including across retries.
    receipts = [business.state(task), *reversed((task.get("execution") or {}).get(business.FIELD + "History") or [])]
    saved = next((receipt["externalOrigin"] for receipt in receipts if receipt.get("externalOrigin")), None)
    if saved and ("reviewedCommitCandidate" not in task or task["reviewedCommitCandidate"] == saved["proof"]):
        return copy.deepcopy(saved)
    # Implementation/repair may have issued a newer candidate (including an
    # explicit rejection). It must satisfy the real review gate from scratch.
    # A stale or unauthenticated replacement cannot fall back to an older pass.
    proof = commit_handoff._proof(task)
    run = (task.get("execution") or {}).get("lastCodexRun") or {}
    artifact = evidence_reuse._artifact(c, task, run)
    if (not proof or not artifact or artifact[0] != task["execution"].get("review")
            or (task.get("source") or task.get("userInputHistory")) and not proof.get("requirement")
            or not run.get("threadId") or run.get("sessionSlot") != "review"):
        raise c.WorkflowError("缺少可追溯到原独立审查及受审文件的记录，不能比对提交链。")
    return {"proof": proof, "run": copy.deepcopy(run), "artifact": artifact[1],
            "inputs": blocker_recovery.latest_user_inputs(task, limit=40),
            "requirement": business.requirement_revision(c, task), "taskId": task["id"]}


def _entries(root, parent, head):
    raw = external._git(root, "diff-tree", "-r", "--no-renames", "--no-commit-id", "--raw", "--no-abbrev", "-z", parent, head)
    fields = raw.removesuffix(b"\0").split(b"\0") if raw else []
    if len(fields) % 2:
        raise ValueError("Incomplete Git diff-tree metadata")
    entries = {}
    for meta, path in zip(fields[::2], fields[1::2]):
        old_mode, new_mode, old_oid, new_oid, change = meta.removeprefix(b":").decode("ascii").split()
        entries[os.fsdecode(path)] = {"beforeMode": old_mode, "afterMode": new_mode, "beforeObject": old_oid,
                                      "afterObject": new_oid, "status": change}
    return entries


def inspect(c, task, source=None, *, registered=False, preview=False):
    import commit_business_recheck as business
    source = source or origin(c, task)
    proof = source["proof"]
    root = Path(task["worktree"]["path"]).resolve()
    status = c.git_status(root)
    material = business.requirement_revision(c, task)
    original = evidence_reuse._artifact(c, task, source["run"])
    git = task.get("git") or {}
    execution = task.get("execution") or {}
    accepted_device = (task.get("stage") in {"bugfix", "knowledge"} and (task.get("verification") or {}).get("approved")
                       and (task.get("verification") or {}).get("source") == "device_acceptance"
                       and (task.get("deviceAcceptance") or {}).get("status") == "passed")
    active_stage = ((task.get("stage") == "verify" or accepted_device) and git.get("committed") and git.get("commitId") == status["head"]
                    if registered else task.get("stage") == "commit" and not git.get("committed"))
    if (source["taskId"] != task["id"] or not original or original[1] != source["artifact"]
            or not proof["scope"] or proof["scope"] != commit_handoff.scope(task)
            or set(proof["files"]) != set(execution.get("taskChangedFiles") or [])
            or set(proof["files"]).intersection(execution.get("taskMixedChangedFiles") or [])
            or any((execution.get("taskChangedFileFingerprints") or {}).get(path) != value
                   for path, value in proof["files"].items())
            or material != source["requirement"] or (proof.get("requirement") and material != proof["requirement"])
            or source.get("inputs") != blocker_recovery.latest_user_inputs(task, limit=40)
            or not task.get("plan", {}).get("approved") or task_rules.validate_binding(task)
            or task.get("archivedAt") or (task.get("manualCompletion") or {}).get("at")
            or not active_stage):
        raise c.WorkflowError("原审查、批准范围、需求或任务状态已变化，不能采用这组提交。")
    base, head = proof["head"], status["head"]
    if (not _SHA.fullmatch(base or "") or not _SHA.fullmatch(head or "")
            or status["branch"] != task["worktree"]["branch"] or status["branch"] != proof["branch"]
            or not status["branch"] or status["entries"] or c.unfinished_git_operation(root)):
        raise c.WorkflowError("需要受审任务原分支上的干净工作树，且没有未完成的 Git 操作。")
    if external._git(root, "merge-base", base, head).decode().strip() != base:
        raise c.WorkflowError("当前提交不在原受审基线的后续历史中。")
    chain = external._git(root, "rev-list", "--first-parent", "--parents", head, "^" + base).decode().splitlines()
    if len(chain) < 2:
        raise c.WorkflowError("当前 HEAD 未提供从受审基线起的多笔线性提交。")
    expected = dict(proof["files"])
    plan = (task.get("paths") or {}).get("planRelative")
    final = (task.get("plan") or {}).get("finalPath")
    if plan and final and plan in proof["changes"] and (root / plan).resolve() == (root / final).resolve():
        expected[plan] = proof["changes"][plan]
    if (not expected or any(not isinstance(key, str) or not key or Path(key).is_absolute()
                            or ".." in Path(key).parts or not re.fullmatch(r"[0-9a-f]{64}", str(value))
                            for key, value in expected.items())):
        raise c.WorkflowError("原受审文件清单不完整。")
    commits = []
    visits = {}
    unowned = {}
    parent = base
    for line in reversed(chain):
        parts = line.split()
        if len(parts) != 2 or parts[1] != parent:
            raise c.WorkflowError("提交历史含合并或分叉，无法逐笔绑定到受审基线。")
        entries = _entries(root, parent, parts[0])
        paths = sorted(entries)
        if not paths:
            raise c.WorkflowError("提交链含空提交，无法将它归属到本任务。")
        if set(paths) - expected.keys():
            foreign = sorted(set(paths) - expected.keys())
            if not preview:
                raise c.WorkflowError("提交包含未归属原任务的路径，请先核对：" + "、".join(foreign[:4]))
            for path in foreign:
                unowned.setdefault(path, []).append(parts[0])
        for path in paths:
            visits[path] = visits.get(path, 0) + 1
        commits.append({"sha": parts[0], "parent": parent, "paths": paths, "entries": entries})
        parent = parts[0]
    if parent != head:
        raise c.WorkflowError("提交链的末端与当前 HEAD 不一致。")
    observed = external.committed_snapshot(root, head, set(expected))
    if observed is None:
        raise c.WorkflowError("Git 对象、工作树字节或索引标志无法核实。")
    rows = []
    for path, before in sorted(expected.items()):
        after = observed[path]
        change = ("same" if before == after else "removed" if after == _MISSING else
                  "added" if before == _MISSING else "modified")
        rows.append({"path": path, "role": "approved_plan_evidence" if path == plan and path not in proof["files"] else "task_owned",
                     "change": change, "reviewed": before, "committed": after,
                     "touches": visits.get(path, 0)})
    # Both the original worktree snapshot and committed_snapshot include lstat
    # mode, symlink type/target and bytes. A mode-only difference needs review.
    review_paths = {row["path"] for row in rows if row["change"] != "same" or row["touches"] > 1}
    for commit in commits:
        commit["reviewPaths"] = sorted(review_paths.intersection(commit["paths"]))
    latest = c.git_status(root)
    if any(latest.get(k) != status[k] for k in ("head", "branch", "digest", "entries")) or c.unfinished_git_operation(root):
        raise c.WorkflowError("读取期间工作树或分支发生变化，请重新核对。")
    packet = {"taskId": task["id"], "branch": status["branch"], "base": base, "head": head,
              "gitDigest": status["digest"], "originalRun": source["run"]["runId"], "originDigest": digest(source),
              "commits": commits, "files": rows, "reviewPaths": sorted(review_paths), "unowned": unowned}
    return {**packet, "digest": digest(packet)}


def schema(value, packet):
    if not packet:
        return value
    result = copy.deepcopy(value)
    fields = {"path": {"type": "string"}, "impact": {"type": "string"}, "evidence": {"type": "string"}}
    result["properties"]["external_chain_review"] = {
        "type": "object", "additionalProperties": False,
        "properties": {"digest": {"type": "string"}, "request_id": {"type": "string"}, "chain_impact": {"type": "string"},
                       "impacts": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                                               "properties": fields, "required": list(fields)}}},
        "required": ["digest", "request_id", "chain_impact", "impacts"]}
    result["required"].append("external_chain_review")
    return result


def prompt(packet, request_id):
    required = set(packet["reviewPaths"])
    # The durable receipt retains every path and object. Only send the model
    # evidence it needs to examine the delta and identify controller-proven hops.
    commits = [{"sha": row["sha"], "parent": row["parent"], "pathCount": len(row["paths"]),
                "reviewEntries": {p: row["entries"][p] for p in row["reviewPaths"]}} for row in packet["commits"]]
    facts = {"request_id": request_id, "digest": packet["digest"], "originalRun": packet["originalRun"],
             "base": packet["base"], "head": packet["head"], "commits": commits,
             "controllerVerifiedPathCount": len(packet["files"]) - len(required),
             "files": [row for row in packet["files"] if row["path"] in required]}
    commands = [inspection_command(row["sha"], row["reviewPaths"]) for row in packet["commits"] if row["reviewPaths"]]
    return ("\n多笔外部提交差异补审。控制器已逐笔核对全部路径归属、对象和模式，并逐文件对齐原审查指纹。"
            "相同且仅触及一次的文件由该记录覆盖。只读取下列需补审路径的 Git 文本补丁，二进制比对另核实际对象。"
            "输出截断时按文件拆读。无 reviewEntries 的步骤由控制器记录覆盖。\n"
            + "\n".join(commands) + "\n按各步 reviewEntries 核对实际差异及其对原批准规则的影响。"
            "同一文件若在中途改变后还原则核对每一跳。对清单 files 中每个路径，在 external_chain_review.impacts "
            "逐个写 path、业务影响 impact、实际检查位置或命令输出 evidence；填写清单 digest 和整体 chain_impact。"
            "受审字节只有摘要时按实际 HEAD 重新独立查验，不能从摘要推定旧内容。检查图片实际尺寸、渠道或表现等适用后果，"
            "保留依赖构建/真机的用例。标有 approved_plan_evidence 的批准方案副本仅作审查资料，变动不代表需求获得新批准或文件归属。\n"
            + json.dumps(facts, ensure_ascii=False))


def inspection_command(sha, paths):
    if not paths:
        raise ValueError("No changed path requires an independent patch read in this commit")
    return shlex.join(["git", "--no-replace-objects", "show", "--no-color", "--no-ext-diff", "--no-textconv",
                       "--no-renames", "--format=", "--patch", "--unified=0", sha, "--",
                       *[":(literal)" + path for path in paths]])


def _patch_command(command, packet):
    try:
        argv = shlex.split(command)
        if len(argv) == 3 and argv[0] in {"/bin/zsh", "/bin/bash", "/bin/sh"} and argv[1] in {"-c", "-lc"}:
            argv = shlex.split(argv[2])
    except (TypeError, ValueError):
        return None
    if not argv or argv.pop(0) not in {"git", "/usr/bin/git", "/opt/homebrew/bin/git"}:
        return None
    global_options = set(itertools.takewhile(lambda token: token in {
        "--no-optional-locks", "--no-pager", "--no-replace-objects"}, argv))
    i = next((i for i, token in enumerate(argv) if token not in global_options), len(argv))
    if "--no-replace-objects" not in global_options or i == len(argv) or argv[i] not in {"show", "diff"}:
        return None
    mode, args = argv[i], argv[i + 1:]
    split = args.index("--") if "--" in args else len(args)
    args, selected = args[:split], args[split + 1:]
    required = {"--no-ext-diff", "--no-textconv", "--no-renames"}
    optional = {"--no-color", "--patch", "-p", "--format=", "--pretty=format:", "--format=fuller", "--format=medium"}
    commits = []
    if not required.issubset(args):
        return None
    for arg in args:
        if _SHA.fullmatch(arg):
            commits.append(arg)
        elif arg not in required | optional and not re.fullmatch(r"(?:-U|--unified=)[0-5]", arg):
            return None
    for row in packet["commits"]:
        if commits != ([row["sha"]] if mode == "show" else [row["parent"], row["sha"]]):
            continue
        chosen = {p.removeprefix(":(literal)") for p in selected} or set(row["paths"])
        if chosen <= set(row["reviewPaths"]):
            return row["sha"], chosen
    return None


def _header_paths(path):
    # core.quotePath controls high-byte quoting. Spaces are literal in --no-renames
    # diff headers; Git C-quotes control characters, quotes and backslashes.
    escapes = {7: r"\a", 8: r"\b", 9: r"\t", 10: r"\n", 11: r"\v", 12: r"\f", 13: r"\r",
               34: r'\"', 92: r"\\"}
    for high in (True, False):
        data = os.fsencode(path)
        quoted = b"".join((escapes[b].encode() if b in escapes else ("\\%03o" % b).encode()
                           if b < 32 or b == 127 or (high and b >= 128) else bytes([b])) for b in data)
        body = os.fsdecode(quoted)
        wrap = '"' if quoted != data else ""
        yield f"diff --git {wrap}a/{body}{wrap} {wrap}b/{body}{wrap}"


def observed_patch(event, packet):
    output = event.get("aggregated_output")
    if (event.get("type") != "command_execution" or type(event.get("exit_code")) is not int
            or event["exit_code"] != 0 or not isinstance(event.get("command"), str) or not isinstance(output, str)):
        return None
    parsed = _patch_command(event["command"], packet)
    if not parsed:
        return None
    sha, selected = parsed
    headers = {header: path for path in selected for header in _header_paths(path)}
    blocks = re.split(r"(?m)^(?=diff --git )", output)
    observed = set()
    for block in blocks:
        header, _, body = block.partition("\n")
        if header in headers and (re.search(r"(?m)^@@ .* @@|^Binary files .+ differ$", body)
                or re.search(r"(?m)^(old|new|new file|deleted file) mode [0-7]+$", body) and "\n--- " not in body):
            observed.add(headers[header])
    if not observed:
        return None
    data = output.encode("utf-8", errors="surrogateescape")
    return {"sha": sha, "paths": sorted(observed), "command": event["command"],
            "outputSha256": hashlib.sha256(data).hexdigest(), "outputBytes": len(data)}


def _patch_coverage(run, packet):
    coverage = {}
    for read in run.get("externalPatchReads") or []:
        if not isinstance(read, dict) or not isinstance(read.get("command"), str):
            return False
        parsed = _patch_command(read["command"], packet)
        if (not parsed or parsed[0] != read.get("sha") or not isinstance(read.get("paths"), list)
                or not all(isinstance(path, str) and path in parsed[1] for path in read["paths"])
                or not re.fullmatch(r"[0-9a-f]{64}", str(read.get("outputSha256")))
                or type(read.get("outputBytes")) is not int or read["outputBytes"] <= 0):
            return False
        coverage.setdefault(parsed[0], set()).update(read["paths"])
    return all(coverage.get(row["sha"], set()) == set(row["reviewPaths"]) for row in packet["commits"])


def validate_review(c, task, record):
    packet, run, review = record["externalChain"], record.get("reviewRun") or {}, record.get("review") or {}
    original = record["externalOrigin"]["run"]
    artifact = evidence_reuse._artifact(c, task, run)
    report = review.get("external_chain_review") or {}
    paths = set(packet["reviewPaths"])
    impacts = report.get("impacts")
    if (not artifact or artifact[0] != review or run.get("sessionSlot") != "review" or not run.get("threadId")
            or run["runId"] == original["runId"] or run["threadId"] == original["threadId"]
            or not _patch_coverage(run, packet)
            or not record.get("runId") or report.get("request_id") != record["runId"]
            or report.get("digest") != packet["digest"] or not isinstance(report.get("chain_impact"), str)
            or not report["chain_impact"].strip()
            or not isinstance(impacts, list) or len(impacts) != len(paths)
            or any(not isinstance(row, dict) or not isinstance(row.get("path"), str)
                   or not all(isinstance(row.get(key), str) and row[key].strip() for key in ("impact", "evidence"))
                   for row in impacts) or {row["path"] for row in impacts} != paths):
        raise c.WorkflowError("缺少绑定本次提交链、逐文件影响和真实工具运行的全新独立补审回执。")


def require_registration(c, task, request):
    import commit_business_recheck as business
    record = business.state(task)
    if (not isinstance(request, dict) or not record.get("externalChain") or not business.current(c, task)
            or record.get("status") != "complete" or record.get("review", {}).get("verdict") != "pass"
            or record["review"].get("findings") or not request.get("runId")
            or request["runId"] != (record.get("reviewRun") or {}).get("runId")
            or request.get("digest") != record["externalChain"]["digest"]
            or request.get("head") != record["head"]):
        raise c.WorkflowError("当前提交链或补审已变化，请核对通过的独立审查后再登记。")
    validate_review(c, task, record)
    c.require_commit_readiness(copy.deepcopy(task))
