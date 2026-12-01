"""Attribute an unchanged historical host-projection failure without passing it.

Only the pinned projection/audit functions are run, using server-read immutable
inputs in an isolated interpreter. Access, metadata and earlier extraction
checks beyond the first failed assertion remain unexecuted and unapproved.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

import approved_plan
import baseline_log_checks as logs
from blocker_recovery import latest_user_inputs
import task_rules


KIND = "unrelated_gameplay_host_projection_baseline"
CHECK_ID = "USFB-X-HOST-PROJECTION"
SCOPE = "现有三宿主固定投影检查及本任务增量归属。"
SCANNER = "Tools/verify_gameplay_host_compaction.py"
MANIFEST = "Tools/Verification/gameplay_host_compaction.json"
LEXER = "Tools/Verification/csharp_source_audit.py"
EXTRACTION = "Tools/verify_gameplay_host_extraction.py"
FAILURE_SOURCE = "Assets/Scripts/MainGame/Runtime/GameView.cs"
KNOWN_FAILURE = "source differs from fixed baseline projection: " + FAILURE_SOURCE
TRUSTED_INPUTS = {
    SCANNER: "66daa9c5b3fd8625db01890207ba1bf7df30f2e991c90b16447827f518545e9d",
    MANIFEST: "ef0f2e460bd3291c972470940b3ed661288e2bc725185e83dea277fbd6cae247",
    LEXER: "5072ab65267f6e7358e20cd940504f1c10cd04b2e3463991a9623effa96e95b3",
    EXTRACTION: "7fa480897d014a21ff93cab62251a86508fa7fd3944f78a3d5d074c6ecbab195",
}
_COMMAND_ENV = "PATH=/Applications/Xcode.app/Contents/Developer/usr/bin:/opt/homebrew/bin:/usr/bin:/bin"
_TARGET = re.compile(r"固定投影|宿主投影|host.projection|verify_gameplay_host_compaction", re.I)
# The current merged color feature changes these two inputs. They may only be
# attributed to an untouched second-parent merge, never to task-authored edits.
_MERGED_INPUTS = {
    "Assets/Scripts/MainGame/UI/Composition/GamePanelSessionRefresh.cs",
    "Assets/Scripts/MainGame/UI/GamePanel.cs",
}
_MAX_HISTORY = 256


def _git(root, *args):
    # Every snapshot, ancestry proof and freshness comparison must read the
    # same immutable objects. Local replacement refs must not change show/diff
    # while ancestry still describes the original commits.
    return logs._git(root, "--no-replace-objects", *args)


def _candidate(check):
    if (not isinstance(check, dict) or check.get("status") != "failed" or "spec" in check
            or check.get("check_id") != CHECK_ID or check.get("scope") != SCOPE):
        return False
    try:
        parts = shlex.split(check.get("command") or "")
        if parts[:2] == ["env", _COMMAND_ENV]:
            parts = parts[2:]
        return parts in (["python3", SCANNER], ["python3", "-B", SCANNER])
    except (TypeError, ValueError):
        return False


def _requires_repair(text):
    preceding_target = False
    for clause in re.split(r"([。；;，,\n])", str(text or "")):
        if clause in {"。", "；", ";", "\n", "，", ","}:
            if clause not in {"，", ","}:
                preceding_target = False
            continue
        inherited_target = preceding_target and bool(re.match(
            r"\s*(?:必须|要求|需要|务必|确保|保证|应当|修复|修正|修改|改造|重写|重构|纠正)", clause))
        preceding_target = bool(_TARGET.search(clause) and not re.search(
            r"不要求|不需要|不必|不用|无需|无须|不得|不要|禁止|未要求"
            r"|不(?:修改|修复|修正|改造|重写|重构|纠正)", clause))
        if inherited_target:
            clause = "宿主投影 " + clause
        # Negative scope statements do not request repairs; any remaining
        # positive requirement in the same sentence still fails closed.
        clause = re.sub(
            r"(?:不要求|不需要|不必|不用|无需|无须|不得|不要|禁止|不|未)(?:再|擅自|强制)?"
            r"(?:修改|修复|修正|改造|重写|重构|纠正|要求|需要|确保|保证)", "", clause)
        if re.search(r"(?:所有|全部).{0,8}(?:检查|验证器).{0,12}(?:必须|要求).{0,8}通过", clause):
            return True
        if _TARGET.search(clause) and re.search(
                r"修复|修正|修改|改造|重写|重构|纠正"
                r"|(?<!不)(?<!未)(?:必须|要求|需要|务必|确保|保证|应当).{0,30}"
                r"(?:完成|通过|零错误|无错误|无失败|清零|全绿|成功)"
                r"|\b(?:repair|fix|correct|rewrite|refactor)\b"
                r"|\b(?:must|required|require|ensure)\b.{0,40}\b(?:pass|complete|zero errors|no errors)\b",
                clause, re.I):
            return True
    return False


def scope_requires_host_projection(task):
    """Only the confirmed USFB scope, outside host repair, permits observation."""
    try:
        record = approved_plan.context(task)
        if (record.get("status") != "approved_saved_body" or task_rules.validate_binding(task)
                or not task_rules.current_digest(task)):
            return True
        contract = task["ruleContract"]
        if not {"USFB-11", "USFB-13"}.issubset({row.get("id") for row in contract["rules"]}):
            return True
        binding = task_rules.check_binding(task, CHECK_ID, SCOPE)
        if ((binding and binding.get("required"))
                or any(row.get("check_id") == CHECK_ID and row.get("required") for row in contract["checks"])):
            return True
        plan = task["plan"].get("result") or {}
        values = [task.get("title", ""), *plan.get("scope", []), *plan.get("acceptance", []), record["body"]]
        values += [str(row.get("statement", "")) + " " + str(row.get("expected_behavior", ""))
                   for row in contract["rules"]]
        values += [str(row.get("scope", "")) + " " + str(row.get("pass_criteria", ""))
                   for row in contract["checks"] if row.get("required")]
        for event in latest_user_inputs(task, limit=40):
            values += [str(event.get("note") or ""), *map(str, (event.get("answers") or {}).values())]
        return any(_requires_repair(value) for value in values)
    except (OSError, TypeError, ValueError, KeyError):
        return True


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _task_baseline(task):
    body = approved_plan.context(task).get("body", "")
    front = re.match(r"\A---\s*\n(.*?)\n---(?:\n|$)", body, re.S)
    refs = re.findall(r"^baseline_commit:\s*([a-f0-9]{40})\s*$", front[1] if front else "", re.M)
    if len(refs) != 1:
        raise ValueError("Missing unique approved task baseline")
    return refs[0]


def _names(manifest):
    paths = set(manifest["hosts"].values()) | {manifest["contracts"]["path"]}
    paths |= {row["path"] for row in manifest["modules"]}
    paths |= {row["path"] for row in manifest["phase2"]["registry"].values()}
    if len(paths) != 40 or any(not p.startswith("Assets/Scripts/MainGame/") or not p.endswith(".cs") for p in paths):
        raise ValueError("Unexpected projection source set")
    return paths | set(TRUSTED_INPUTS)


def _inputs(root):
    tools = {path: logs._safe_path(root, path).read_bytes() for path in TRUSTED_INPUTS}
    if any(hashlib.sha256(value).hexdigest() != TRUSTED_INPUTS[path] for path, value in tools.items()):
        raise ValueError("Untrusted projection tool")
    manifest = json.loads(tools[MANIFEST])
    return {path: logs._safe_path(root, path).read_bytes() for path in sorted(_names(manifest))}, manifest


def _input_digest(values):
    return _digest({path: hashlib.sha256(value).hexdigest() for path, value in values.items()})


def _tree_inputs(root, ref, paths):
    """Read immutable blob identity and mode; reject links and missing inputs."""
    records = _git(root, "ls-tree", "-z", ref, "--", *sorted(paths))
    result = {}
    for record in records.split(b"\0"):
        if not record:
            continue
        header, path = record.decode().split("\t", 1)
        mode, kind, blob = header.split()
        if mode != "100644" or kind != "blob" or not re.fullmatch(r"[a-f0-9]{40}", blob):
            raise ValueError("Non-regular projection input")
        result[path] = [mode, blob]
    if set(result) != set(paths):
        raise ValueError("Missing projection input")
    return result


def _inherited_merges(root, start, head, paths):
    """Prove every protected change on the task side is pure merge inheritance.

    Follow every first-parent edge, including reverted edits, rather than only
    comparing endpoints. A changed input must have been untouched on that side
    since the unique merge base and copied exactly from the incoming parent.
    """
    chain = _git(root, "rev-list", "--first-parent",
                      "--max-count=" + str(_MAX_HISTORY + 1), head, "^" + start).decode().splitlines()
    if len(chain) > _MAX_HISTORY or any(not re.fullmatch(r"[a-f0-9]{40}", ref) for ref in chain):
        raise ValueError("Unbounded projection ancestry")
    trees = {}
    def tree(ref):
        if ref not in trees:
            trees[ref] = _tree_inputs(root, ref, paths)
        return trees[ref]
    expected = head
    evidence = []
    for ref in chain:
        fields = _git(root, "rev-list", "--parents", "-n", "1", ref).decode().split()
        if (not fields or fields[0] != expected or len(fields) < 2
                or any(not re.fullmatch(r"[a-f0-9]{40}", value) for value in fields)):
            raise ValueError("Incomplete first-parent chain")
        first = fields[1]
        current, previous = tree(ref), tree(first)
        changed = {path for path in paths if current[path] != previous[path]}
        if changed:
            if len(fields) != 3 or not changed <= _MERGED_INPUTS:
                raise ValueError("Task-authored or unknown projection input change")
            second = fields[2]
            bases = _git(root, "merge-base", "--all", first, second).decode().split()
            if len(bases) != 1 or not re.fullmatch(r"[a-f0-9]{40}", bases[0]):
                raise ValueError("Ambiguous merge origin")
            ancestor, incoming = tree(bases[0]), tree(second)
            if any(previous[path] != ancestor[path] or current[path] != incoming[path] for path in changed):
                raise ValueError("Mixed or manually resolved projection input")
            evidence.append({"commit": ref, "first_parent": first, "incoming_parent": second,
                             "merge_base": bases[0], "paths": sorted(changed),
                             "before": {path: previous[path] for path in sorted(changed)},
                             "inherited": {path: current[path] for path in sorted(changed)}})
        expected = first
    if expected != start:
        raise ValueError("Approved baseline is not on the first-parent chain")
    tree(start)
    return {"first_parent_commits": chain, "merges": evidence,
            "tree_digests": {ref: _digest(value) for ref, value in sorted(trees.items())}}


_RUNNER = r'''
import ast, json, re, sys, types
from pathlib import Path
data = json.load(sys.stdin)
def functions(source, names=None):
    tree = ast.parse(source)
    selected = [node for node in tree.body if isinstance(node, ast.FunctionDef) and (names is None or node.name in names)]
    if names is not None and {node.name for node in selected} != names:
        raise ValueError('Missing fixed audit function')
    return compile(ast.fix_missing_locations(ast.Module(body=selected, type_ignores=[])), '<fixed-host-audit>', 'exec')
lexer = {'re': re}
exec(functions(data['tools'][data['lexer']]), lexer)
split = {'re': re}
exec(functions(data['tools'][data['extraction']], {'split', 'argnames'}), split)
def run_path(path):
    if path != '/fixed/' + data['extraction']:
        raise ValueError('Unexpected repository module import')
    return split
def check_output(args, cwd, text=False):
    if args[:2] != ['git', 'show'] or len(args) != 3 or cwd != Path('/fixed') or text is not True:
        raise ValueError('Unexpected subprocess request')
    return data['projection_hosts'][args[2]]
namespace = {'re': re, 'ROOT': Path('/fixed'),
             'runpy': types.SimpleNamespace(run_path=run_path),
             'subprocess': types.SimpleNamespace(check_output=check_output)}
namespace.update({name: lexer[name] for name in ('code_mask', 'lex', 'edits', 'members')})
exec(functions(data['tools'][data['scanner']], {'check', 'compact', 'translated', 'project', 'verify_access', 'audit'}), namespace)
expected, original = namespace['project'](data['manifest'])
if set(expected) != set(data['sources']['current']):
    raise ValueError('Unexpected emitted source set')
observations = {}
for label, sources in data['sources'].items():
    try:
        namespace['audit'](data['manifest'], sources, (expected, original))
    except AssertionError as error:
        frames, trace = [], error.__traceback__
        while trace:
            if trace.tb_frame.f_code.co_filename == '<fixed-host-audit>':
                frames.append(trace.tb_frame.f_code.co_name)
            trace = trace.tb_next
        observations[label] = {'complete': False, 'error': str(error), 'frames': frames,
            'differences': sorted(path for path in expected if sources[path] != expected[path]),
            'host_lines': {name: len(sources[path].splitlines()) for name, path in data['manifest']['hosts'].items()}}
    else:
        observations[label] = {'complete': True}
print(json.dumps(observations))
'''


def _runner_digest():
    return _digest([_RUNNER, TRUSTED_INPUTS, KNOWN_FAILURE, CHECK_ID, SCOPE,
                    "pure-first-parent-merge-v2-no-replace", sorted(_MERGED_INPUTS), _MAX_HISTORY])


def _observe(values, manifest, projection_hosts, snapshots):
    env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTHON", "GIT_"))}
    payload = {"tools": {path: values[path].decode() for path in TRUSTED_INPUTS},
               "scanner": SCANNER, "lexer": LEXER, "extraction": EXTRACTION,
               "manifest": manifest, "projection_hosts": projection_hosts,
               "sources": {label: {p: content.decode() for p, content in snapshot.items()
                                   if p not in TRUSTED_INPUTS} for label, snapshot in snapshots.items()}}
    proc = subprocess.run([sys.executable, "-I", "-B", "-c", _RUNNER], cwd="/", env=env,
                          input=json.dumps(payload).encode(), stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=30, check=False)
    if proc.returncode or proc.stderr or len(proc.stdout) > 65536:
        raise ValueError("Incomplete fixed host observation")
    return json.loads(proc.stdout)


def classify(task, result, context, round_paths=()):
    try:
        checks = [row for row in result.get("verification") or [] if _candidate(row)]
        if not checks or not task.get("id") or scope_requires_host_projection(task):
            return None
        basis = {key: str(context.get(key) or "") for key in logs.BASIS_KEYS}
        if not all(basis[key] for key in ("worktree", "head", "code_digest", "plan_digest")):
            return None
        root = Path(basis["worktree"]).resolve()
        if root != Path(task["worktree"]["path"]).resolve() or _git(root, "rev-parse", "HEAD").decode().strip() != basis["head"]:
            return None
        values, manifest = _inputs(root)
        if any(logs._safe_path(root, path).stat().st_mode & 0o111 for path in values):
            return None
        if _git(root, "diff", "--name-only", "HEAD", "--", *sorted(values)).strip():
            return None
        start = _task_baseline(task)
        snapshots = {"current": values}
        for label, ref in (("head", basis["head"]), ("task_start", start)):
            snapshots[label] = {path: _git(root, "show", ref + ":" + path) for path in values}
            if label == "head" and snapshots[label] != values:
                return None
        inheritance = _inherited_merges(root, start, basis["head"], set(values))
        inherited_paths = {path for row in inheritance["merges"] for path in row["paths"]}
        if any(values[path] != snapshots["task_start"][path] for path in set(values) - inherited_paths):
            return None
        execution = task.get("execution") or {}
        changed = set(round_paths or []) | set(result.get("changed_files") or [])
        changed |= set(execution.get("roundChangedFiles") or []) | set(execution.get("taskMixedChangedFiles") or [])
        changed |= set(execution.get("taskChangedFiles") or []) | set(execution.get("taskUnattributedChangedFiles") or [])
        if set(values) & changed or _git(root, "diff", "--cached", "--name-only", "--", *sorted(values)).strip():
            return None
        projection_hosts = {manifest["base"] + ":" + path:
                            _git(root, "show", manifest["base"] + ":" + path).decode()
                            for path in manifest["hosts"].values()}
        observed = _observe(values, manifest, projection_hosts, snapshots)
        current = observed["current"]
        # The incoming source may change host line counts. The original first
        # failure and the full set of fixed-projection differences must remain
        # identical; later assertions are still not executed or approved.
        def same_failure(value):
            return ({key: value.get(key) for key in ("complete", "error", "frames", "differences")}
                    == {key: current.get(key) for key in ("complete", "error", "frames", "differences")}
                    and set(value.get("host_lines", {})) == {"GameView", "BoardView", "GamePanel"}
                    and all(type(n) is int and 0 < n < 1000 for n in value["host_lines"].values()))
        if (set(observed) != set(snapshots) or any(not same_failure(value) for value in observed.values())
                or current.get("complete") is not False or current.get("error") != KNOWN_FAILURE
                or current.get("frames") != ["audit", "check"] or not current.get("differences")
                or set(current.get("host_lines", {})) != {"GameView", "BoardView", "GamePanel"}
                or any(n >= 1000 for n in current["host_lines"].values())
                or _inputs(root)[0] != values or _git(root, "rev-parse", "HEAD").decode().strip() != basis["head"]
                or any(logs._safe_path(root, path).stat().st_mode & 0o111 for path in values)
                or _git(root, "diff", "--cached", "--name-only", "--", *sorted(values)).strip()):
            return None
        return {"kind": KIND, "task_id": str(task["id"]), "basis": basis,
                "runner_sha256": _runner_digest(), "input_manifest_digest": _input_digest(values),
                "task_baseline": start, "projection_baseline": manifest["base"],
                "inheritance": inheritance,
                "checks": [{"check_id": row["check_id"], "scope": row["scope"], "command": row["command"],
                            "signature": logs._signature(row)} for row in checks],
                "check_ids": [row["check_id"] for row in checks], "affected_paths": current["differences"],
                "observations": observed, "evidence": [
                    "服务端固定扫描器在 current、HEAD 和批准任务起点重现同一 GameView 投影首错；原检查仍为 failed。",
                    f"40 个投影源码和 4 个检查器输入中，{len(values) - len(inherited_paths)} 项保留批准任务起点内容；{len(inherited_paths)} 项变化沿完整第一父链证明仅从第二父提交原样继承，任务侧未改动，暂存区无对应改动。",
                    f"{len(current['differences'])} 项固定投影差异及原 GameView 首错在批准任务起点已存在；继承输入的功能正确性仍由本任务完整业务检查及独立 Review 判断。",
                    "三宿主实体行数仍低于 1000；本观察不批准新增宿主职责或替代本任务独立 Review。",
                    "原首错后的访问、Unity 元数据及前序迁移断言未执行，未宣称通过；业务检查和人工验收继续生效。"]}
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return None


def matches(check, assessment, context):
    return bool(_candidate(check) and isinstance(assessment, dict) and assessment.get("kind") == KIND
        and assessment.get("runner_sha256") == _runner_digest()
        and logs.matches(check, {**assessment, "kind": logs.KIND}, context))


def current_inputs_match(assessment, root):
    try:
        root = Path(root).resolve()
        values, _ = _inputs(root)
        return bool(isinstance(assessment, dict) and assessment.get("kind") == KIND
            and assessment.get("runner_sha256") == _runner_digest()
            and root == Path((assessment.get("basis") or {}).get("worktree") or "").resolve()
            and _git(root, "rev-parse", "HEAD").decode().strip() == assessment["basis"]["head"]
            and assessment.get("input_manifest_digest") == _input_digest(values)
            and not any(logs._safe_path(root, path).stat().st_mode & 0o111 for path in values)
            and not _git(root, "diff", "--cached", "--name-only", "--", *sorted(values)).strip())
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return False
