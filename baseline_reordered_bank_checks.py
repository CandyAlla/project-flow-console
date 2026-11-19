"""Observe the obsolete terminal-three draw assertion; never pass the bank suite.

The full failed ledger row is retained. Only a pinned original contracts AST is
run against immutable server-read inputs, without repository imports or writes.
The resource/save assertions after this failure remain explicitly unexecuted.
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

import baseline_ab_split_checks as ab_scope
import baseline_log_checks as logs
from blocker_recovery import latest_user_inputs
import task_rules


KIND = "unrelated_reordered_bank_terminal_order_baseline"
SCANNER = "Tools/verify_reordered_level_bank.py"
TRUSTED_SCANNER_SHA256 = {"0db2dbfc9adc85115a60be6fbb49f19ba40c21840516280ef1cc198c5f618f45"}
CHECK_ID = "CHK-NOMH-UPGRADE-BANK-LEGACY"
SCOPE = "verify_reordered_level_bank完整执行"
AB = "Assets/Scripts/GameFoundation/ABTest/"
MAIN = "Assets/Scripts/MainGame/"
BANK = "Assets/Res/FileMode/Config/ReorderedBankLevels"
FAILURE_SOURCE = AB + "ABTestMgr.Pawdoku.cs"
PROTECTED = tuple(MAIN + path for path in (
    "Data/LevelLoading/LevelLoadPlan.cs", "Save/GameSnapshot.cs", "Save/LegacySimilaritySelectionStore.cs",
    "Save/SaveService.cs", "Save/SaveData.cs", "Data/BankProgressStore.cs", "Data/SelfBankProgressStore.cs",
    "Data/LevelSelector.cs", "Save/LinearLevelBankSimulationStore.cs", "UI/DevTools/DebugPanel.cs",
    "Data/LevelSelection/ReorderedLevelBankPolicy.cs", "Data/TiredLevelBank.cs"))
_TARGET = re.compile(r"重排题库|ReorderedLevelBank|verify_reordered_level_bank|LevelBank_Reorder", re.I)
_TAIL = ["TEST_LevelBank_Reorder_Event", "TEST_TiredLevel2_Event", "TEST_ItemRVicon_Event", "TEST_DraftItem_Event"]
_PRIOR_ASSERTIONS = 100


def _requires_full_bank_check(clause):
    if not _TARGET.search(clause):
        return False
    # A multi-version review can require precise 237/437 resource identities
    # while recording that this historical full suite stopped at its old order
    # assertion. Those distinct obligations are not a demand to restore an old
    # terminal position. Exact required check bindings remain protected above.
    text = re.sub(r"(?:不|未|无需|不得|不要)(?:再)?(?:修改|修复|改造|重写)", "", clause)
    return bool(re.search(r"修复|修改|改造|重写|\b(?:repair|rewrite|refactor)\b", text, re.I)
                or re.search(r"(?:必须|要求|需要).{0,20}(?:完成|通过)", text)
                or re.search(r"\b(?:must|required|requires?)\b.{0,50}\b(?:pass|run|complete)\b", text, re.I)
                or re.search(r"(?:完整|全套|全部).{0,12}(?:检查|验证).{0,16}(?:通过|完成)", text))


def _candidate(check):
    if (not isinstance(check, dict) or check.get("status") != "failed" or "spec" in check
            or check.get("check_id") != CHECK_ID or check.get("scope") != SCOPE):
        return False
    try:
        return shlex.split(check.get("command") or "") in (["python3", SCANNER], ["python3", "-B", SCANNER])
    except (TypeError, ValueError):
        return False


def scope_requires_reordered_bank(task):
    try:
        if not ab_scope._scope_allows_observation(task):
            return True
        binding = task_rules.check_binding(task, CHECK_ID, SCOPE)
        if binding and binding.get("required"):
            return True
        contract, record = task["ruleContract"], task["plan"]
        plan = record.get("result") or {}
        values = [task.get("title", ""), *plan.get("scope", []), *plan.get("acceptance", [])]
        values += [str(row.get("statement", "")) + " " + str(row.get("expected_behavior", "")) for row in contract["rules"]]
        values += [str(row.get("scope", "")) + " " + str(row.get("pass_criteria", ""))
                   for row in contract["checks"] if row.get("required")]
        if any(_TARGET.search(str(value)) for value in values):
            return True
        source = str(record.get("markdown") or plan.get("markdown") or "")
        if record.get("finalPath"):
            path = Path(record["finalPath"])
            source = (path if path.is_absolute() else Path(task["worktree"]["path"]) / path).read_text()
        normative = logs._normative_plan_lines(source)
        for event in latest_user_inputs(task, limit=40):
            normative += [str(event.get("note") or ""), *map(str, (event.get("answers") or {}).values())]
        for value in normative:
            for clause in re.split(r"[。；;\n]", value):
                if _requires_full_bank_check(clause):
                    return True
        return False
    except (KeyError, TypeError, ValueError, OSError):
        return True


def _names(root, head=None):
    if head:
        names = logs._git(root, "ls-tree", "-r", "--name-only", head, "--", AB, BANK).decode().splitlines()
    else:
        names = []
        for directory in (AB, BANK):
            base = root / directory
            if base.resolve() != base or not base.is_dir():
                raise ValueError("Missing or linked bank input directory")
            names += [path.relative_to(root).as_posix() for path in base.iterdir() if path.is_file()]
    selected = {name for name in names if (
        name.startswith(AB) and Path(name).parent.as_posix() == AB.rstrip("/") and name.endswith(".cs")
        or name.startswith(BANK + "/") and Path(name).parent.as_posix() == BANK and name.endswith((".json", ".json.meta")))}
    if (FAILURE_SOURCE not in selected or AB + "ABTestMgr.Pawdoku.Shared.cs" not in selected
            or not any(name.startswith(BANK + "/") for name in selected) or len(selected) > 500):
        raise ValueError("Incomplete bank input set")
    return selected | set(PROTECTED) | {SCANNER}


def _manifest(root):
    return {name: hashlib.sha256(logs._safe_path(root, name).read_bytes()).hexdigest() for name in sorted(_names(root))}


_RUNNER = r'''
import ast, itertools, json, re, sys
data = json.load(sys.stdin)
tree = ast.parse(data['scanner'])
selected = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in {'body','enrollment','contracts'}]
assert len(selected) == 3
target = ast.parse("assert re.findall(r'\\b(TEST_\\w+_Event)\\(', new)[-3:] == [KEY + '_Event', 'TEST_TiredLevel2_Event', 'TEST_ItemRVicon_Event']").body[0]
targets = [node.lineno for node in ast.walk(tree) if isinstance(node, ast.Assert) and ast.dump(node, include_attributes=False) == ast.dump(target, include_attributes=False)]
assert len(targets) == 1
def safe_eval(expression, _globals, local):
    parsed = ast.parse(expression, mode='eval')
    allowed = (ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.Compare, ast.Eq, ast.NotEq, ast.Lt, ast.LtE,
               ast.Gt, ast.GtE, ast.Is, ast.IsNot, ast.UnaryOp, ast.Not, ast.USub, ast.Name, ast.Load, ast.Constant)
    nodes = list(ast.walk(parsed))
    if len(nodes) > 200 or any(not isinstance(node, allowed) for node in nodes):
        raise ValueError('Unexpected extracted predicate')
    if any(isinstance(node, ast.Name) and node.id not in local for node in nodes):
        raise ValueError('Unexpected predicate name')
    return eval(compile(parsed, '<fixed-predicate>', 'eval'), {'__builtins__': {}}, local)
class CountAssertions(ast.NodeTransformer):
    def visit_Assert(self, node):
        node.test = ast.Call(func=ast.Name(id='checked', ctx=ast.Load()), args=[node.test], keywords=[])
        return node
module = ast.fix_missing_locations(CountAssertions().visit(ast.Module(body=selected, type_ignores=[])))
reports = {}
for label in ('head', 'current'):
    sources, count = data[label], [0]
    def checked(value):
        if value: count[0] += 1
        return value
    class InputFile:
        def __init__(self, name): self.name = name
        def read_text(self): return sources[self.name]
    class InputDirectory:
        def __truediv__(self, name):
            assert name == data['ab']
            return self
        def glob(self, pattern):
            assert pattern == '*.cs'
            return [InputFile(name) for name in sorted(sources) if name.startswith(data['ab']) and name.endswith('.cs')]
    namespace = {'__builtins__': {'len': len, 'range': range, 'float': float, 'dict': dict,
                                 'eval': safe_eval, 'AssertionError': AssertionError},
                 're': re, 'itertools': itertools, 'ROOT': InputDirectory(),
                 'AB': data['ab'], 'MAIN': data['main'], 'KEY': 'TEST_LevelBank_Reorder',
                 'read': lambda path: sources[path], 'checked': checked}
    exec(compile(module, '<fixed-bank-contracts>', 'exec'), namespace)
    try:
        namespace['contracts']()
        reports[label] = {'complete': True}
    except Exception as error:
        frames, site, calls = [], None, []
        trace = error.__traceback__
        while trace:
            frame = trace.tb_frame
            if frame.f_code.co_filename == '<fixed-bank-contracts>':
                frames.append(frame.f_code.co_name)
                if frame.f_code.co_name == 'contracts' and trace.tb_lineno == targets[0]:
                    site = 'terminal-three'
                    calls = re.findall(r'\b(TEST_\w+_Event)\(', frame.f_locals.get('new', ''))
            trace = trace.tb_next
        reports[label] = {'complete': False, 'type': type(error).__name__, 'args': error.args,
                          'frames': frames, 'site': site, 'passed_assertions': count[0],
                          'tail': calls[-4:], 'old_call_counts': [calls.count(name) for name in data['tail'][:3]]}
print(json.dumps(reports))
'''


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _runner_digest():
    return _digest([_RUNNER, sorted(TRUSTED_SCANNER_SHA256), PROTECTED, _TAIL, _PRIOR_ASSERTIONS])


def _observe(scanner, sources):
    env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTHON", "GIT_"))}
    result = subprocess.run([sys.executable, "-I", "-B", "-c", _RUNNER], cwd="/", env=env,
        input=json.dumps({"scanner": scanner.decode(), "head": sources, "current": sources,
                          "ab": AB, "main": MAIN, "tail": _TAIL}).encode(),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, check=False)
    if result.returncode or result.stderr or len(result.stdout) > 65536:
        raise ValueError("Incomplete bank observation")
    return json.loads(result.stdout)


def classify(task, result, context, round_paths=()):
    try:
        if not task.get("id") or scope_requires_reordered_bank(task):
            return None
        checks = [row for row in result.get("verification") or [] if _candidate(row)]
        if not checks:
            return None
        basis = {key: str(context.get(key) or "") for key in logs.BASIS_KEYS}
        if not all(basis[key] for key in ("worktree", "head", "code_digest", "plan_digest")):
            return None
        root = Path(basis["worktree"]).resolve()
        if root != Path(task["worktree"]["path"]).resolve() or logs._git(root, "rev-parse", "HEAD").decode().strip() != basis["head"]:
            return None
        names = _names(root)
        execution = task.get("execution") or {}
        changed = set(round_paths or []) | set(result.get("changed_files") or [])
        changed |= set(execution.get("roundChangedFiles") or []) | set(execution.get("taskMixedChangedFiles") or [])
        if names != _names(root, basis["head"]) or names & changed:
            return None
        # Protect later, unexecuted bank/save assertions as well as the known
        # failure input. Any new input bytes require normal investigation.
        contents = {name: logs._head_bytes(root, basis["head"], name) for name in sorted(names)}
        scanner = contents[SCANNER]
        if hashlib.sha256(scanner).hexdigest() not in TRUSTED_SCANNER_SHA256:
            return None
        before = _manifest(root)
        sources = {name: value.decode("utf-8-sig") for name, value in contents.items() if name.startswith(AB)}
        observed = _observe(scanner, sources)
        expected = {"complete": False, "type": "AssertionError", "args": [], "frames": ["contracts"],
                    "site": "terminal-three", "passed_assertions": _PRIOR_ASSERTIONS,
                    "tail": _TAIL, "old_call_counts": [1, 1, 1]}
        if (observed != {"head": expected, "current": expected} or _manifest(root) != before
                or logs._git(root, "rev-parse", "HEAD").decode().strip() != basis["head"]):
            return None
        return {"kind": KIND, "task_id": str(task["id"]), "basis": basis,
                "runner_sha256": _runner_digest(), "input_manifest_digest": _digest(before),
                "checks": [{"check_id": row["check_id"], "scope": row["scope"], "command": row["command"],
                            "signature": logs._signature(row)} for row in checks],
                "check_ids": [row["check_id"] for row in checks], "affected_paths": [FAILURE_SOURCE],
                "observations": observed, "evidence": [
                    "固定原 contracts 在 HEAD/current 均通过此前 100 次断言，再停于同一个末尾三实验断言。",
                    "三个旧实验仍唯一且按原顺序相邻；已提交 DraftItem 追加其后，使旧的永久末尾断言失效。",
                    "完整旧工具的 AB、题库资源、存档及选择源码输入逐字节等于 HEAD；本轮没有修改这些输入。",
                    "原完整检查仍为 failed；失败后的资源/存档断言未执行，本观察不证明它们通过。",
                    "NOMH 必需业务检查、独立 Review 和升级验收继续生效。"]}
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return None


def matches(check, assessment, context):
    return bool(_candidate(check) and isinstance(assessment, dict) and assessment.get("kind") == KIND
        and assessment.get("runner_sha256") == _runner_digest()
        and logs.matches(check, {**assessment, "kind": logs.KIND}, context))


def current_inputs_match(assessment, root):
    try:
        root = Path(root).resolve()
        return bool(isinstance(assessment, dict) and assessment.get("kind") == KIND
            and assessment.get("runner_sha256") == _runner_digest()
            and root == Path((assessment.get("basis") or {}).get("worktree") or "").resolve()
            and logs._git(root, "rev-parse", "HEAD").decode().strip() == assessment["basis"]["head"]
            and assessment.get("input_manifest_digest") == _digest(_manifest(root)))
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return False
