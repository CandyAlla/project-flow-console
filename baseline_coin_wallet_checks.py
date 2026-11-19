"""Observe one unchanged legacy wallet-owner assertion without passing its suite.

The trusted wallet function still executes every preceding schema/receipt
assertion. Its later owner checks, policy checks and eight models remain unrun.
Only an approved NOMH task outside wallet/save repair can retain this precise
baseline failure as a notice; no repository Python module is imported.
"""
from __future__ import annotations

import ast
import copy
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


KIND = "unrelated_coin_wallet_owner_baseline"
SCANNER = "Tools/verify_coin_logic.py"
DEPENDENCY = "Tools/LevelSelection/merged_baseline.py"
CHECK_ID = "CHK-NOMH-UPGRADE-COIN-LEGACY"
SCOPE = "verify_coin_logic.verify_wallet_and_completion完整执行"
COMMAND_CODE = 'import sys; sys.path.insert(0,"Tools"); import verify_coin_logic as c; c.verify_wallet_and_completion()'
GAME = "Assets/Scripts/MainGame/"
FAILURE_SOURCE = GAME + "Save/GameSnapshot.cs"
INPUTS = tuple(GAME + path for path in (
    "Save/CoinWalletStore.cs", "Runtime/GameController.cs", "Save/GameSnapshot.cs",
    "Save/SaveData.cs", "Save/SaveService.cs", "Data/LevelSelection/LevelSelectionService.cs",
    "Data/ToolInventory.cs", "Core/CoinPolicy.cs",
))
KNOWN_FAILURE = "Legacy data/selection owner changed: Save/GameSnapshot.cs"
TRUSTED_WALLET_AST_SHA256 = {"b8b1456d3aeebb6f29a4d375facb64564e6636749d07d2884cd45eb98c88e162"}
# Function bodies outside the wallet dependency slice may change (the real
# repair updates verify_access); module initialization/signatures may not.
TRUSTED_SCANNER_ENVELOPE_SHA256 = {"a414bd1b23944eda258968a11d0df7f0c3166192f8ffd3fd977b0021b466527f"}
TRUSTED_DEPENDENCY_SHA256 = {"1ee2bde37e88c60c2234ce5cbcee9a4925fc9380ced76488c0a96f7395a8f74b"}
_WALLET_FUNCTIONS = {"read", "body", "require", "verify_wallet_and_completion"}
_WALLET_CONSTANTS = {"BASE", "GAME"}
_DEPENDENCY_FUNCTIONS = {
    "raw", "text", "verify_merge_provenance", "latest_incoming_paths",
    "protected_bytes", "protected_source", "tree",
}
_DEPENDENCY_CONSTANTS = {
    "ORIGINAL", "REFACTOR", "INCOMING", "MERGED", "LATEST_REFACTOR", "LATEST_INCOMING",
    "LATEST_MERGED", "PRODUCTION_ROOTS", "MAIN", "CONTROLLER", "SNAPSHOT", "OWNER_REFS", "SNAPSHOT_ADDITION",
}
_WALLET_SCOPE = re.compile(r"钱包|wallet|CoinWalletStore|verify_wallet_and_completion|GameSnapshot", re.I)
_SAVE_REPAIR = re.compile(
    r"(?:修复|修正|重构|重写|改造|修改|实现|解决|repair|rewrite|refactor)"
    r"(?:全部|所有|完整|整个|整体|相关|现有|已有|原有|历史|旧|新|的|\s){0,8}"
    r"(?:钱包|存档|存储|持久化|旧档|save|wallet|CoinWalletStore|verify_wallet_and_completion)"
    r"|(?:钱包|存档|存储|持久化|旧档|save|wallet)"
    r"(?:机制|系统|逻辑|策略|整体|的|\s){0,6}(?:修复|修正|重构|重写|改造)", re.I,
)
_FULL_SUITE = re.compile(r"(?:完整|全量|全部|所有|整个).{0,8}(?:钱包|存档|wallet|save).{0,8}(?:检查|验证|套件)"
                         r"|(?:钱包|存档|wallet|save).{0,8}(?:完整|全量|全部|所有|整个).{0,8}(?:检查|验证|套件)", re.I)
_REQUIRED_SUITE = re.compile(r"(?<!不)(?:必须|要求|需要|务必|确保|保证|应当|must|required).{0,40}(?:通过|执行|完成|修复|pass|run)", re.I)


def _candidate(check: Any) -> bool:
    if (not isinstance(check, dict) or check.get("status") != "failed" or "spec" in check
            or check.get("check_id") != CHECK_ID or check.get("scope") != SCOPE):
        return False
    try:
        return shlex.split(check.get("command") or "") in (
            ["python3", "-B", "-c", COMMAND_CODE], ["python3", "-c", COMMAND_CODE],
        )
    except (ValueError, TypeError):
        return False


def _repair_obligation(value: Any, *, direct_scope: bool = False) -> bool:
    for clause in re.split(r"[。；;\n]", str(value or "")):
        # "查询不修改存档" is a NOMH side-effect boundary, not an instruction
        # to redesign storage. Do not discard other positive obligations.
        clause = re.sub(r"(?:不得|禁止|无需|不要|不用|不需要|不要求|不)(?:再|擅自)?(?:修改|修复|改造|重构)(?:任何|原有|现有|旧)?(?:存档|钱包|旧档|save|wallet)", "", clause, flags=re.I)
        named_suite = "verify_wallet_and_completion" in clause or SCANNER in clause
        if (_SAVE_REPAIR.search(clause) or ((_FULL_SUITE.search(clause) or named_suite) and _REQUIRED_SUITE.search(clause))
                or (direct_scope and _WALLET_SCOPE.search(clause)
                    and not re.search(r"保留|保持|沿用|不改|只读|不修改", clause))):
            return True
    return False


def _scope_allows_observation(task: dict[str, Any]) -> bool:
    record = task.get("plan") or {}
    plan = record.get("result") or {}
    if (not record.get("approved") or plan.get("delivery_kind") != "implementation"
            or task_rules.validate_binding(task) or not task_rules.current_digest(task)):
        return False
    contract = task["ruleContract"]
    if not any(rule.get("id") == "NOMH-AUDIENCE" for rule in contract["rules"]):
        return False
    if not any(check.get("check_id") == "CHK-NOMH-AB" and check.get("required")
               and check.get("phase") == "implementation" for check in contract["checks"]):
        return False
    binding = task_rules.check_binding(task, CHECK_ID, SCOPE)
    if binding and binding.get("required"):
        return False
    if any(check.get("required") and check.get("phase") == "implementation"
           and _repair_obligation(str(check.get("scope") or "") + " " + str(check.get("pass_criteria") or ""))
           for check in contract["checks"]):
        return False
    if any(_repair_obligation(str(rule.get("statement") or "") + " " + str(rule.get("expected_behavior") or ""))
           for rule in contract["rules"]):
        return False
    if any(_repair_obligation(value, direct_scope=True)
           for value in [task.get("title", ""), *list(plan.get("scope") or [])]):
        return False
    if any(_repair_obligation(value) for value in plan.get("acceptance") or []):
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
    return not any(_repair_obligation(value) or re.search(
        r"(?:所有|全部).{0,10}(?:检查|验证器).{0,12}(?:必须|要求).{0,8}通过", value)
        for value in normative)


def scope_requires_coin_wallet(task: dict[str, Any]) -> bool:
    try:
        return not _scope_allows_observation(task)
    except (OSError, ValueError, TypeError, KeyError):
        return True


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _slice(tree: ast.Module, functions: set[str], constants: set[str]) -> ast.Module:
    selected = [node for node in tree.body if
                (isinstance(node, ast.FunctionDef) and node.name in functions) or
                (isinstance(node, ast.Assign) and any(isinstance(target, ast.Name)
                 and target.id in constants | functions for target in node.targets))]
    if len(selected) != len(functions) + len(constants):
        raise ValueError("Changed scanner dependency slice")
    return ast.Module(body=selected, type_ignores=[])


def _scanner_digests(source: bytes) -> tuple[str, str]:
    def canonical(value):
        if isinstance(value, ast.AST):
            # ast.dump changed its empty-field rendering in Python 3.13. Keep
            # every semantic field in our own encoding; Python 3.12's absent
            # type-parameter list is equivalent to older parsers' no field.
            return [type(value).__name__, [[name, canonical(item)] for name, item in ast.iter_fields(value)
                    if not (name == "type_params" and item == [])]]
        if isinstance(value, list):
            return [canonical(item) for item in value]
        return value

    def fingerprint(tree):
        return hashlib.sha256(json.dumps(canonical(tree), ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()

    tree = ast.parse(source)
    selected = _slice(tree, _WALLET_FUNCTIONS, _WALLET_CONSTANTS)
    subset = fingerprint(selected)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            node.body = [ast.Pass()]
    envelope = fingerprint(tree)
    return subset, envelope


def _scanner_code(source: bytes) -> str:
    subset, envelope = _scanner_digests(source)
    if subset not in TRUSTED_WALLET_AST_SHA256 or envelope not in TRUSTED_SCANNER_ENVELOPE_SHA256:
        raise ValueError("Unreviewed wallet contract or module initialization")
    return ast.unparse(_slice(ast.parse(source), _WALLET_FUNCTIONS, _WALLET_CONSTANTS))


def _dependency_code(source: bytes) -> str:
    if hashlib.sha256(source).hexdigest() not in TRUSTED_DEPENDENCY_SHA256:
        raise ValueError("Unreviewed merged-baseline dependency")
    return ast.unparse(_slice(ast.parse(source), _DEPENDENCY_FUNCTIONS, _DEPENDENCY_CONSTANTS))


def _manifest(root: Path) -> dict[str, str]:
    manifest = {}
    for name in (*INPUTS, SCANNER, DEPENDENCY):
        content = logs._safe_path(root, name).read_bytes()
        if len(content) > 4 * 1024 * 1024:
            raise ValueError("Oversized wallet observation input")
        manifest[name] = hashlib.sha256(content).hexdigest()
    return manifest


_RUNNER = r'''
import json, re, subprocess, sys
from functools import lru_cache
from types import SimpleNamespace
data = json.load(sys.stdin)
git_manifest = {}
def git(*args):
    allowed = False
    sha = lambda value: isinstance(value, str) and re.fullmatch('[a-f0-9]{40,64}', value)
    if len(args) == 2 and args[0] == 'show':
        ref, separator, path = args[1].partition(':')
        allowed = sha(ref) and separator and path.startswith('Assets/') and '..' not in path and '\\' not in path
    elif len(args) == 4 and args[:3] == ('rev-list', '--parents', '-1'):
        allowed = sha(args[3])
    elif len(args) == 3 and args[0] == 'merge-base':
        allowed = sha(args[1]) and sha(args[2])
    elif len(args) == 4 and args[:3] == ('ls-tree', '-r', '-z'):
        allowed = sha(args[3])
    elif len(args) >= 7 and args[0:2] == ('diff', '--no-renames'):
        allowed = (args[2] in ('--unified=0', '--name-only') and sha(args[3]) and sha(args[4])
                   and args[5] == '--' and all(path.startswith(('Assets', 'Packages', 'ProjectSettings')) for path in args[6:]))
    if not allowed:
        raise ValueError('Unknown provenance Git command')
    command = ['git', '--no-optional-locks', '-c', 'core.fsmonitor=false', '-C', data['root'], args[0]]
    if args[0] == 'diff':
        command += ['--no-ext-diff', '--no-textconv']
    completed = subprocess.run(command + list(args[1:]), cwd='/', capture_output=True, timeout=15, check=False)
    if completed.returncode or completed.stderr or len(completed.stdout) > 32 * 1024 * 1024:
        raise ValueError('Incomplete provenance Git evidence')
    import hashlib
    key = json.dumps(args)
    digest = hashlib.sha256(completed.stdout).hexdigest()
    if key in git_manifest and git_manifest[key] != digest:
        raise ValueError('Provenance changed during observation')
    git_manifest[key] = digest
    return completed.stdout
reports = {}
for label in ('head', 'current'):
    dependency = {'lru_cache': lru_cache, 'git': git}
    exec(compile(data['dependency'], '<fixed-merge-baseline>', 'exec'), dependency)
    reads, protected, passed = [], [], []
    def read(path):
        reads.append(path)
        return data[label][path]
    def protected_source(path, original_ref):
        protected.append(path)
        return dependency['protected_source'](path, original_ref)
    namespace = {'re': re, 'merged_baseline': SimpleNamespace(protected_source=protected_source)}
    exec(compile(data['scanner'], '<fixed-wallet-contract>', 'exec'), namespace)
    original_require = namespace['require']
    def require(condition, message):
        original_require(condition, message)
        passed.append(message)
    namespace.update(read=read, require=require)
    try:
        namespace['verify_wallet_and_completion']()
        reports[label] = {'complete': True}
    except Exception as error:
        frames = []
        trace = error.__traceback__
        while trace:
            if trace.tb_frame.f_code.co_filename in ('<fixed-wallet-contract>', '<fixed-merge-baseline>'):
                frames.append(trace.tb_frame.f_code.co_name)
            trace = trace.tb_next
        reports[label] = {'complete': False, 'type': type(error).__name__, 'args': error.args,
                          'frames': frames, 'passed_assertions': len(passed),
                          'read_paths': reads, 'protected_paths': protected}
print(json.dumps({'observations': reports, 'git_manifest': git_manifest}))
'''


def _runner_digest() -> str:
    return _digest([_RUNNER, sorted(TRUSTED_WALLET_AST_SHA256), sorted(TRUSTED_SCANNER_ENVELOPE_SHA256),
                    sorted(TRUSTED_DEPENDENCY_SHA256), INPUTS, KNOWN_FAILURE])


def _observe(root: Path, scanner: str, dependency: str, head: dict[str, str], current: dict[str, str]) -> dict[str, Any]:
    env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTHON", "GIT_"))}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    process = subprocess.run([sys.executable, "-I", "-B", "-c", _RUNNER], cwd="/", env=env,
                             input=json.dumps({"root": str(root), "scanner": scanner, "dependency": dependency,
                                               "head": head, "current": current}).encode(),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=45, check=False)
    if process.returncode or process.stderr or len(process.stdout) > 65536:
        raise ValueError("Incomplete wallet baseline observation")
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
        if excluded & {DEPENDENCY, FAILURE_SOURCE}:
            return None
        before = _manifest(root)
        head_scanner = logs._git(root, "show", f"{basis['head']}:{SCANNER}")
        current_scanner = logs._safe_path(root, SCANNER).read_bytes()
        scanner = _scanner_code(head_scanner)
        if _scanner_code(current_scanner) != scanner:
            return None
        dependency = _dependency_code(logs._head_bytes(root, basis["head"], DEPENDENCY))
        # Even inputs after the first failure must be unchanged. The old
        # assertion cannot hide a new dirty policy/owner defect it never reaches.
        sources = {name: logs._head_bytes(root, basis["head"], name).decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
                   for name in INPUTS}
        report = _observe(root, scanner, dependency, sources, copy.deepcopy(sources))
        expected = {"complete": False, "type": "AssertionError", "args": [KNOWN_FAILURE],
                    "frames": ["verify_wallet_and_completion", "require"], "passed_assertions": 16,
                    "read_paths": [INPUTS[0], INPUTS[1], FAILURE_SOURCE], "protected_paths": [FAILURE_SOURCE]}
        observations = report["observations"]
        if (observations != {"head": expected, "current": expected} or not report.get("git_manifest")
                or _manifest(root) != before or logs._git(root, "rev-parse", "HEAD").decode().strip() != basis["head"]):
            return None
        return {"kind": KIND, "task_id": str(task["id"]), "basis": basis, "runner_sha256": _runner_digest(),
                "checks": [{"check_id": check["check_id"], "scope": check["scope"], "command": check["command"],
                            "signature": logs._signature(check)} for check in checks],
                "check_ids": [check["check_id"] for check in checks], "affected_paths": [FAILURE_SOURCE],
                "input_manifest_digest": _digest(before), "input_manifest": before,
                "git_manifest": report["git_manifest"], "observations": observations,
                "evidence": [
                    "固定钱包函数对 HEAD/current 均在 Save/GameSnapshot.cs 的同一旧整文件保护断言失败；原 failed 完整保留。",
                    "失败前的 16 项钱包 schema、单记录写入、损坏保护、回执和完成顺序源码断言实际执行；这不是运行时钱包或升级验收。",
                    "钱包函数及辅助函数 AST 属于精确受信任版本；合并基线依赖经固定只读 Git 命令核验，未导入或执行工作区模块。",
                    "所有钱包输入（包括失败后的 owner 和政策输入）均与 HEAD 逐字节相同；失败源未归属本轮修改。",
                    "后续 owner 检查、政策常量检查和 8 个崩溃模型未执行，不能记为通过；完整钱包检查仍是 failed。",
                    "批准范围仅为 NOMH；其必需业务检查、独立 Review、存档升级用例和人工验收继续生效，本观察不证明钱包或存档兼容通过。",
                ]}
    except (OSError, ValueError, TypeError, KeyError, SyntaxError, subprocess.SubprocessError):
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
