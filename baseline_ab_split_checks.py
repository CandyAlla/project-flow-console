"""Observe one obsolete AB split parser failure; never pass an AB business check.

The original failed check is retained. Only the pinned collector is evaluated,
on server-read HEAD/current sources, in an isolated process without repo imports.
It cannot establish correctness of the new NOMH experiment or waive its checks.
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
from typing import Any

import baseline_log_checks as logs
from blocker_recovery import latest_user_inputs
import task_rules


KIND = "unrelated_ab_split_parser_baseline"
SCANNER = "Tools/verify_abtest_partial_split.py"
CHECK_ID = "CHK-NOMH-LEGACY-AB-SPLIT"
SCOPE = "历史AB零行为变化拆分工具"
AB_DIRECTORY = "Assets/Scripts/GameFoundation/ABTest"
MAIN = AB_DIRECTORY + "/ABTestMgr.Pawdoku.cs"
FAILURE_SOURCE = AB_DIRECTORY + "/ABTestMgr.Pawdoku.Finalized.cs"
TRUSTED_INPUTS = {
    SCANNER: "beeab0d07e548d8ce6da3b0f4f62b5a9b2b74e18fc3dd5a6757bfc91f93e27dd",
    "Tools/abtest_source.py": "3d36b8b0d75ca2cd5d78c51b78c1a05f32aaa54cabed9527534c8c570ba76a36",
    "Doc/Skills/pawdoku-abtest-audit/scripts/validate_inventory.py": (
        "19d5b2ad5e1ec2ad64e182a42c6f609221e9d2c3397341ce63b09e36055e9e3f",
        # Audited AllUsers/external-enrollment pruning update. preprocess_csharp
        # is unchanged, and the fixed collector below imports no dependency and
        # invokes collect without symbols, so this update cannot affect it.
        "7b00bc20005063205e5c8d6bfd77ad9e142d10b9ef6bbea758bc60ab474ad22a",
    ),
}
KNOWN_TOKENS = ["#if UNITY_IOS && AD_MAX", "private", "bool", "m_ReturningIosAdmobToMax", ";",
                "private", "void", "CaptureIosAdmobReturnToMax", "(", ")", "{", "m_ReturningIosAdmobToMax",
                "|=", "AppVersionMgr", ".", "S", "?.", "IsFirstOpen", "==", "false"]
_FILENAME = re.compile(r"ABTestMgr\.Pawdoku(?:\.[A-Za-z0-9_]+)*\.cs\Z")
_SPLIT = re.compile(r"(?:AB|实验).{0,24}(?:拆分|零行为(?:变化|变更)|结构重构)|(?:拆分|零行为(?:变化|变更)).{0,24}(?:AB|实验)|verify_abtest_partial_split", re.I)
_REQUIRED = re.compile(r"必须|要求|需要|修复|修正|完成.{0,12}拆分|实施.{0,12}拆分")


def _candidate(check: Any) -> bool:
    if (not isinstance(check, dict) or check.get("status") != "failed" or "spec" in check
            or check.get("check_id") != CHECK_ID or check.get("scope") != SCOPE):
        return False
    try:
        return shlex.split(check.get("command") or "") in (["python3", SCANNER], ["python3", "-B", SCANNER])
    except (ValueError, TypeError):
        return False


def _scope_allows_observation(task: dict[str, Any]) -> bool:
    record = task.get("plan") or {}
    plan = record.get("result") or {}
    if (not record.get("approved") or plan.get("delivery_kind") != "implementation"
            or task_rules.validate_binding(task) or not task_rules.current_digest(task)):
        return False
    contract = task["ruleContract"]
    # This adapter is for the NOMH feature, whose own required AB verification
    # remains in the contract. Other tasks cannot opt into a generic waiver.
    if not any(rule.get("id") == "NOMH-AUDIENCE" for rule in contract["rules"]):
        return False
    if not any(check.get("check_id") == "CHK-NOMH-AB" and check.get("required")
               and check.get("phase") == "implementation" for check in contract["checks"]):
        return False
    binding = task_rules.check_binding(task, CHECK_ID, SCOPE)
    if binding and binding.get("required"):
        return False
    if any(check.get("required") and _SPLIT.search(str(check.get("scope") or "") + " " + str(check.get("pass_criteria") or ""))
           for check in contract["checks"]):
        return False
    if any(_SPLIT.search(str(rule.get("statement") or "") + " " + str(rule.get("expected_behavior") or ""))
           for rule in contract["rules"]):
        return False
    if any(_SPLIT.search(str(value)) for value in [task.get("title", ""), *list(plan.get("scope") or []), *list(plan.get("acceptance") or [])]):
        return False
    source = str(record.get("markdown") or plan.get("markdown") or "")
    if record.get("finalPath"):
        path = Path(record["finalPath"])
        if not path.is_absolute():
            path = Path(task["worktree"]["path"]) / path
        source = path.read_text(encoding="utf-8")
    normative = logs._normative_plan_lines(source)
    for event in latest_user_inputs(task, limit=40):
        normative += [str(event.get("note") or ""), *[str(value) for value in (event.get("answers") or {}).values()]]
    for value in normative:
        if re.search(r"(?:所有|全部).{0,10}(?:检查|验证器).{0,12}(?:必须|要求).{0,8}通过", value):
            return False
        if any(_SPLIT.search(clause) and _REQUIRED.search(clause) for clause in re.split(r"[。；;\n]", value)):
            return False
    return True


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def scope_requires_ab_split(task: dict[str, Any]) -> bool:
    """A missing or stale approval/scope never authorizes cached reuse."""
    try:
        return not _scope_allows_observation(task)
    except (OSError, ValueError, TypeError, KeyError):
        return True


def _sources(root: Path, revision: str | None = None) -> dict[str, str]:
    # Match the pinned abtest_source.read_sources discovery/order, but never
    # import a workspace module or allow its sys.path to affect the controller.
    if revision:
        names = logs._git(root, "ls-tree", "-r", "--name-only", revision, "--", AB_DIRECTORY).decode().splitlines()
    else:
        directory = root / AB_DIRECTORY
        if not directory.is_dir() or directory.resolve() != directory:
            raise ValueError("Missing or linked AB directory")
        names = [path.relative_to(root).as_posix() for path in directory.glob("ABTestMgr.Pawdoku*.cs")]
    names = sorted((name for name in names if _FILENAME.fullmatch(Path(name).name)), key=lambda name: (name != MAIN, name))
    if MAIN not in names or FAILURE_SOURCE not in names or len(names) > 100:
        raise ValueError("Unexpected AB source set")
    result = {}
    for name in names:
        content = logs._git(root, "show", f"{revision}:{name}") if revision else logs._safe_path(root, name).read_bytes()
        if len(content) > 4 * 1024 * 1024:
            raise ValueError("AB source too large")
        result[name] = content.decode("utf-8-sig")
    return result


def _manifest(root: Path) -> dict[str, str]:
    names = set(_sources(root)) | set(TRUSTED_INPUTS)
    return {name: hashlib.sha256(logs._safe_path(root, name).read_bytes()).hexdigest() for name in sorted(names)}


_RUNNER = r'''
import ast, json, re, sys
from collections import Counter
data = json.load(sys.stdin)
tree = ast.parse(data['scanner'])
functions = ['tokens', 'close_brace', 'declarations', 'collect']
selected = [node for node in tree.body if
    (isinstance(node, ast.FunctionDef) and node.name in functions) or
    (isinstance(node, ast.Assign) and len(node.targets) == 1 and
     isinstance(node.targets[0], ast.Name) and node.targets[0].id == 'LEXER')]
assert len(selected) == 5
namespace = {'re': re, 'Counter': Counter}
exec(compile(ast.Module(body=selected, type_ignores=[]), '<fixed-ab-collector>', 'exec'), namespace)
reports = {}
for label in ('head', 'current'):
    sources = data[label]
    try:
        namespace['collect'](sources)
        reports[label] = {'complete': True}
    except Exception as error:
        frames, paths = [], []
        trace = error.__traceback__
        while trace:
            frame = trace.tb_frame
            if frame.f_code.co_filename == '<fixed-ab-collector>':
                frames.append(frame.f_code.co_name)
                if frame.f_code.co_name == 'declarations':
                    paths = [name for name, source in sources.items() if source == frame.f_locals.get('source')]
            trace = trace.tb_next
        reports[label] = {'complete': False, 'type': type(error).__name__, 'args': error.args,
                          'frames': frames, 'paths': paths}
print(json.dumps(reports))
'''


def _runner_digest() -> str:
    return _digest([_RUNNER, TRUSTED_INPUTS, KNOWN_TOKENS])


def _observe(scanner: bytes, head: dict[str, str], current: dict[str, str]) -> dict[str, Any]:
    env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTHON", "GIT_"))}
    process = subprocess.run(
        [sys.executable, "-I", "-B", "-c", _RUNNER], cwd="/", env=env,
        input=json.dumps({"scanner": scanner.decode(), "head": head, "current": current}).encode(),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, check=False,
    )
    if process.returncode or process.stderr or len(process.stdout) > 65536:
        raise ValueError("Incomplete AB collector observation")
    return json.loads(process.stdout)


def classify(task: dict[str, Any], result: dict[str, Any], context: dict[str, Any], round_paths: Any = ()) -> dict[str, Any] | None:
    try:
        if not task.get("id") or not _scope_allows_observation(task):
            return None
        checks = [check for check in result.get("verification") or [] if _candidate(check)]
        if not checks:
            return None
        basis = {key: str(context.get(key) or "") for key in logs.BASIS_KEYS}
        if not all(basis[key] for key in ("worktree", "head", "code_digest", "plan_digest")):
            return None
        root = Path(basis["worktree"]).resolve()
        if (root != Path((task.get("worktree") or {}).get("path") or "").resolve()
                or logs._git(root, "rev-parse", "HEAD").decode().strip() != basis["head"]):
            return None
        execution = task.get("execution") or {}
        excluded = set(round_paths or []) | set(result.get("changed_files") or [])
        for key in ("taskChangedFiles", "taskMixedChangedFiles", "roundChangedFiles"):
            excluded.update(execution.get(key) or [])
        if excluded & (set(TRUSTED_INPUTS) | {FAILURE_SOURCE}):
            return None
        scanner = b""
        for name, trusted in TRUSTED_INPUTS.items():
            content = logs._head_bytes(root, basis["head"], name)
            hashes = (trusted,) if isinstance(trusted, str) else trusted
            if hashlib.sha256(content).hexdigest() not in hashes:
                return None
            if name == SCANNER:
                scanner = content
        logs._head_bytes(root, basis["head"], FAILURE_SOURCE)
        before = _manifest(root)
        observations = _observe(scanner, _sources(root, basis["head"]), _sources(root))
        expected = {"complete": False, "type": "AssertionError", "args": [KNOWN_TOKENS],
                    "frames": ["collect", "declarations"], "paths": [FAILURE_SOURCE]}
        if observations != {"head": expected, "current": expected}:
            return None
        if _manifest(root) != before or logs._git(root, "rev-parse", "HEAD").decode().strip() != basis["head"]:
            return None
        return {"kind": KIND, "task_id": str(task["id"]), "basis": basis, "runner_sha256": _runner_digest(),
                "checks": [{"check_id": check["check_id"], "scope": check["scope"], "command": check["command"],
                            "signature": logs._signature(check)} for check in checks],
                "check_ids": [check["check_id"] for check in checks], "affected_paths": [FAILURE_SOURCE],
                "input_manifest_digest": _digest(before), "observations": observations,
                "evidence": [
                    "固定 collector 对 HEAD/current 均在同一 Finalized.cs 成员宏处抛出相同 AssertionError；未运行或宣称全量拆分审计通过。",
                    "旧拆分脚本、两项依赖及报错源码逐字节等于 HEAD；全部 AB 输入已绑定，未知异常不能适用本结论。",
                    "批准范围是 NOMH 新实验，旧零行为变化拆分检查不属 required 精确绑定；其 raw failed 保留为范围外工具问题。",
                    "NOMH 自己的必需范围检查、真实失败、独立 Review 和人工验收继续生效；本观察不证明新实验正确。",
                ]}
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return None


def matches(check: dict[str, Any], assessment: Any, context: dict[str, Any]) -> bool:
    return bool(_candidate(check) and isinstance(assessment, dict) and assessment.get("kind") == KIND
                and assessment.get("runner_sha256") == _runner_digest()
                and logs.matches(check, {**assessment, "kind": logs.KIND}, context))


def current_inputs_match(assessment: Any, root: Path) -> bool:
    try:
        root = Path(root).resolve()
        return bool(isinstance(assessment, dict) and assessment.get("kind") == KIND
                    and assessment.get("runner_sha256") == _runner_digest()
                    and root == Path((assessment.get("basis") or {}).get("worktree") or "").resolve()
                    and logs._git(root, "rev-parse", "HEAD").decode().strip() == assessment["basis"]["head"]
                    and assessment.get("input_manifest_digest") == _digest(_manifest(root)))
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return False
