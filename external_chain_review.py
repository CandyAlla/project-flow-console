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
import subprocess

import blocker_recovery
import commit_handoff
import evidence_reuse
import reviewed_external_commit as external
import task_rules

_MISSING = hashlib.sha256(b"missing").hexdigest()
_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
# macOS Git can emit this pair on stderr before the patch in a read-only
# sandbox. Codex combines both streams in aggregated_output.
_GIT_CACHE_WARNING = re.compile(
    rb"\Agit: warning: confstr\(\) failed with code 5: couldn't get path of DARWIN_USER_TEMP_DIR; using /tmp instead\n"
    rb"git: error: couldn't create cache file '/tmp/xcrun_db-[A-Za-z0-9]{8}' \(errno=Operation not permitted\)\n"
)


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


def schema(value, packet, *, request_id=None):
    if not packet:
        return value
    result = copy.deepcopy(value)
    checks = packet.get("reviewChecks") if packet.get("handoff") else None
    if checks and "check_reviews" in result["properties"]:
        rows = result["properties"]["check_reviews"]
        rows.update(minItems=len(checks), maxItems=len(checks))
        rows["items"]["properties"]["check_id"]["enum"] = sorted({row["check_id"] for row in checks})
    fields = {"path": {"type": "string"}, "impact": {"type": "string"}, "evidence": {"type": "string"}}
    result["properties"]["external_chain_review"] = {
        "type": "object", "additionalProperties": False,
        "properties": {"digest": {"type": "string"}, "request_id": {"type": "string"}, "chain_impact": {"type": "string"},
                       "impacts": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                                               "properties": fields, "required": list(fields)}}},
        "required": ["digest", "request_id", "chain_impact", "impacts"]}
    if request_id:
        binding = result["properties"]["external_chain_review"]["properties"]
        binding["request_id"]["enum"] = [request_id]
        binding["digest"]["enum"] = [packet["digest"]]
    if packet.get("handoffBlockers"):
        closure = {"id": {"type": "string"}, "resolved": {"type": "boolean"}, "evidence": {"type": "string"}}
        review = result["properties"]["external_chain_review"]
        review["properties"]["resolutions"] = {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "properties": closure, "required": list(closure)}}
        review["required"].append("resolutions")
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
    if packet.get("handoff"):
        intro = ("\n用户确认核对原任务分支上的已有提交。此前实施或审查不完整，所有路径都须独立审查。"
                 "按批准范围核对归属、遗漏和无关改动。归属不清或实施缺口未关闭时必须给出 needs_fix。")
        if packet.get("handoffBlockers"):
            facts["unresolved"] = packet["handoffBlockers"]
            intro += ("原实施阻塞逐条填写 external_chain_review.resolutions 的 id、resolved 和本轮独立核查证据 evidence。"
                      "未解决或没有当前证据须明确行文并保持 resolved=false，不得把未做的验收写为通过。")
        commands, groups = [], []
        for row in packet["commits"]:
            segments = row.get("patchSegments") or {}
            paths = [p for p in row["reviewPaths"] if p not in segments]
            for path, areas in segments.items():
                groups.append(f"{path} 共 {len(areas)} 段")
                commands.extend(segment_command(row["sha"], path, area) for area in areas)
            commands.extend(inspection_command(row["sha"], paths[i:i + 4]) for i in range(0, len(paths), 4))
        intro += f"共 {len(commands)} 条必读命令。每条原样单独调用工具，不能合并输出。"
        if groups:
            intro += "大文件按行拆开，" + "，".join(groups) + "。须逐段读完，再读其余文件。"
        intro += "返回结论前逐条对照工具记录，补齐遗漏。直接读源码或运行测试不能替代补丁读取。"
        if packet.get("reviewChecks"):
            ids = [row["check_id"] for row in packet["reviewChecks"]]
            intro += (f"check_reviews 只填写本轮独立审查的 {len(ids)} 项 {json.dumps(ids, ensure_ascii=False)}。"
                      "逐项原样保留 scope。其他实施检查和待验设备项不要填入该数组，未验事项保留在 verification_gaps。")
    else:
        intro = ("\n多笔外部提交差异补审。控制器已逐笔核对全部路径归属、对象和模式，并逐文件对齐原审查指纹。"
                 "相同且仅触及一次的文件由该记录覆盖。")
        commands = [inspection_command(row["sha"], row["reviewPaths"]) for row in packet["commits"] if row["reviewPaths"]]
    return (intro + "只读取下列需补审路径的 Git 文本补丁，二进制比对另核实际对象。"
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


def _argv(command):
    try:
        argv = shlex.split(command)
        if len(argv) == 3 and argv[0] in {"/bin/zsh", "/bin/bash", "/bin/sh"} and argv[1] in {"-c", "-lc"}:
            argv = shlex.split(argv[2])
        return argv
    except (TypeError, ValueError):
        return None


def _patch_command(command, packet):
    argv = _argv(command)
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


def patch_stats(root, parent, head):
    """Independent totals also catch a whole missing hunk after a valid one."""
    data = external._git(root, "diff", "--numstat", "--no-ext-diff", "--no-textconv", "--no-renames",
                         "-z", parent, head, "--")
    result = {}
    for record in data.split(b"\0"):
        if record:
            added, removed, path = record.split(b"\t", 2)
            result[os.fsdecode(path)] = ("binary" if added == removed == b"-" else [int(added), int(removed)])
    return result


def _patch_totals(body, entry):
    lines = body.removesuffix("\n").split("\n")
    if not lines or not body.endswith("\n"):
        return None
    mode = re.compile(r"(?:old|new|new file|deleted file) mode [0-7]{6}")
    if not any(line.startswith("@@") for line in lines):
        if re.fullmatch(r"Binary files .+ differ", lines[-1]):
            return "binary"
        # A chmod, creation of an empty file or deletion of an empty file
        # legitimately produces no text hunk.
        if (not any(mode.fullmatch(line) for line in lines)
                or any(not (mode.fullmatch(line) or line.startswith("index ")) for line in lines)):
            return None
        if entry:
            before, after = entry["beforeMode"], entry["afterMode"]
            required = (["new file mode " + after] if before == "000000" else
                        ["deleted file mode " + before] if after == "000000" else
                        ["old mode " + before, "new mode " + after])
            if before == after or any(value not in lines for value in required):
                return None
        return [0, 0]
    index = next(i for i, line in enumerate(lines) if line.startswith("@@"))
    if index < 2 or not lines[index - 2].startswith("--- ") or not lines[index - 1].startswith("+++ "):
        return None
    added = removed = 0
    while index < len(lines):
        hunk = re.fullmatch(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@.*", lines[index])
        if not hunk:
            return None
        old, new = (int(value or "1") for value in hunk.groups())
        index += 1
        start = added + removed
        while index < len(lines) and not lines[index].startswith("@@"):
            line = lines[index]
            index += 1
            if line.startswith("+"):
                added += 1
                new -= 1
            elif line.startswith("-"):
                removed += 1
                old -= 1
            elif line.startswith(" "):
                old -= 1
                new -= 1
            elif line != r"\ No newline at end of file":
                return None
        if old or new or added + removed == start:
            return None
    return [added, removed]


def segment_command(sha, path, area):
    return inspection_command(sha, [path]) + " | sed -n '" + area["lines"] + "p'"


def patch_segments(root, commit):
    """Bind large file reads to the exact bytes of the canonical Git patch."""
    paths = commit["reviewPaths"]
    command = shlex.split(inspection_command(commit["sha"], paths))
    raw = external._git(root, *command[2:]).decode("utf-8", errors="replace").replace("\r\n", "\n")
    headers = {header: path for path in paths for header in _header_paths(path)}
    result = {}
    for block in re.split(r"(?m)^(?=diff --git )", raw):
        header, _, body = block.partition("\n")
        path = headers.get(header)
        if not path or len(block.encode("utf-8")) <= 12_000:
            continue
        if _patch_totals(body, commit["entries"][path]) != commit["patchStats"][path]:
            raise ValueError("无法核对完整文件补丁，不能拆分读取。")
        start, data, areas = 1, bytearray(), []
        for index, line in enumerate(block.removesuffix("\n").split("\n"), 1):
            data.extend((line + "\n").encode("utf-8"))
            if len(data) >= 8000:
                areas.append({"lines": f"{start},{index}", "sha256": hashlib.sha256(data).hexdigest()})
                start, data = index + 1, bytearray()
        if data:
            areas.append({"lines": f"{start},{index}", "sha256": hashlib.sha256(data).hexdigest()})
        result[path] = areas
    return result


def _segment(command, packet, digest):
    argv = _argv(command)
    if not argv or argv[-4:-1] != ["|", "sed", "-n"]:
        return None
    for row in packet["commits"]:
        for path, areas in (row.get("patchSegments") or {}).items():
            for area in areas:
                if digest == area["sha256"] and argv == _argv(segment_command(row["sha"], path, area)):
                    return row["sha"], path, area["lines"]
    return None


def observed_patch(event, packet, worktree=None):
    output = event.get("aggregated_output")
    if (event.get("type") != "command_execution" or type(event.get("exit_code")) is not int
            or event["exit_code"] != 0 or not isinstance(event.get("command"), str) or not isinstance(output, str)
            or event.get("truncated") or event.get("output_truncated")):
        return None
    data = output.replace("\r\n", "\n").encode("utf-8", errors="surrogateescape")
    payload = _GIT_CACHE_WARNING.sub(b"", data, count=1)
    digest = hashlib.sha256(payload).hexdigest()
    segment = _segment(event["command"], packet, digest)
    if segment:
        sha, path, lines = segment
        read = {"sha": sha, "paths": [path], "command": event["command"], "segment": lines,
                "outputSha256": digest, "outputBytes": len(payload)}
        if payload != data:
            read.update(transportSha256=hashlib.sha256(data).hexdigest(), transportBytes=len(data))
        return read
    parsed = _patch_command(event["command"], packet)
    if not parsed:
        return None
    sha, selected = parsed
    if re.search(r"(?im)(?:\d+ (?:tokens?|lines?|bytes?|characters?) truncated|^[.…\[]*\s*output (?:was )?truncated)", output):
        return None
    commit = next(row for row in packet["commits"] if row["sha"] == sha)
    expected = commit.get("patchStats")
    if expected is None and worktree is not None:
        try:
            expected = patch_stats(worktree, commit["parent"], sha)
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
    headers = {header: path for path in selected for header in _header_paths(path)}
    blocks = re.split(r"(?m)^(?=diff --git )", output)
    observed = set()
    for block in blocks:
        header, _, body = block.partition("\n")
        if header in headers:
            path = headers[header]
            totals = _patch_totals(body, (commit.get("entries") or {}).get(path))
            if totals is not None and (expected is None or totals == expected.get(path)):
                observed.add(path)
    if not observed:
        return None
    data = output.encode("utf-8", errors="surrogateescape")
    read = {"sha": sha, "paths": sorted(observed), "command": event["command"],
            "outputSha256": hashlib.sha256(data).hexdigest(), "outputBytes": len(data)}
    if expected is not None:
        read["patchStats"] = {path: expected[path] for path in read["paths"]}
    return read


def _patch_coverage(run, packet):
    coverage = {}
    segments = {}
    for read in run.get("externalPatchReads") or []:
        if not isinstance(read, dict) or not isinstance(read.get("command"), str):
            return False
        if read.get("segment"):
            area = _segment(read["command"], packet, read.get("outputSha256"))
            if (not area or area[0] != read.get("sha") or [area[1]] != read.get("paths")
                    or area[2] != read["segment"] or type(read.get("outputBytes")) is not int or read["outputBytes"] <= 0):
                return False
            segments.setdefault(area[:2], set()).add(area[2])
            continue
        parsed = _patch_command(read["command"], packet)
        if (not parsed or parsed[0] != read.get("sha") or not isinstance(read.get("paths"), list)
                or not all(isinstance(path, str) and path in parsed[1] for path in read["paths"])
                or not re.fullmatch(r"[0-9a-f]{64}", str(read.get("outputSha256")))
                or type(read.get("outputBytes")) is not int or read["outputBytes"] <= 0):
            return False
        expected = next(row for row in packet["commits"] if row["sha"] == parsed[0]).get("patchStats")
        if expected is not None and read.get("patchStats") != {path: expected.get(path) for path in read["paths"]}:
            return False
        coverage.setdefault(parsed[0], set()).update(read["paths"])
    for row in packet["commits"]:
        for path, areas in (row.get("patchSegments") or {}).items():
            if areas and segments.get((row["sha"], path)) == {area["lines"] for area in areas}:
                coverage.setdefault(row["sha"], set()).add(path)
    return all(coverage.get(row["sha"], set()) == set(row["reviewPaths"]) for row in packet["commits"])


def validate_review(c, task, record):
    packet, run, review = record["externalChain"], record.get("reviewRun") or {}, record.get("review") or {}
    original = ((record.get("checksRun") or record["priorTransport"]) if record.get("mode") == "handoff"
                else record["externalOrigin"]["run"])
    artifact = evidence_reuse._artifact(c, task, run)
    report = review.get("external_chain_review") or {}
    paths = set(packet["reviewPaths"])
    impacts = report.get("impacts")
    if (not artifact or artifact[0] != review or run.get("sessionSlot") != "review" or not run.get("threadId")
            or run["runId"] == original["runId"] or run["threadId"] == original.get("threadId")
            or not _patch_coverage(run, packet)
            or not record.get("runId") or report.get("request_id") != record["runId"]
            or report.get("digest") != packet["digest"] or not isinstance(report.get("chain_impact"), str)
            or not report["chain_impact"].strip()
            or not isinstance(impacts, list) or len(impacts) != len(paths)
            or any(not isinstance(row, dict) or not isinstance(row.get("path"), str)
                   or not all(isinstance(row.get(key), str) and row[key].strip() for key in ("impact", "evidence"))
                   for row in impacts) or {row["path"] for row in impacts} != paths):
        raise c.WorkflowError("缺少绑定本次提交链、逐文件影响和真实工具运行的全新独立补审回执。")
    if packet.get("handoffBlockers"):
        requested = {row["id"] for row in packet["handoffBlockers"]}
        rows = report.get("resolutions")
        if (not isinstance(rows, list) or len(rows) != len(requested)
                or any(not isinstance(row, dict) or not isinstance(row.get("id"), str)
                       or row.get("resolved") is not True or not isinstance(row.get("evidence"), str)
                       or not row["evidence"].strip() for row in rows)
                or {row["id"] for row in rows} != requested):
            raise c.WorkflowError("仍有实施阻塞缺少对应的独立核查证据，原问题和验收条件保留。")


def require_registration(c, task, request):
    import commit_business_recheck as business
    record = business.state(task)
    if (not isinstance(request, dict) or record.get("mode") == "handoff" or not record.get("externalChain") or not business.current(c, task)
            or record.get("status") != "complete" or record.get("review", {}).get("verdict") != "pass"
            or record["review"].get("findings") or not request.get("runId")
            or request["runId"] != (record.get("reviewRun") or {}).get("runId")
            or request.get("digest") != record["externalChain"]["digest"]
            or request.get("head") != record["head"]):
        raise c.WorkflowError("当前提交链或补审已变化，请核对通过的独立审查后再登记。")
    validate_review(c, task, record)
    c.require_commit_readiness(copy.deepcopy(task))
