"""Attribute the reviewed Daily3 negative-control failure to the task's starting revision."""
from __future__ import annotations

from functools import lru_cache
import hashlib
from pathlib import Path
import re
import subprocess

import approved_plan
import baseline_log_checks as logs
import blocker_recovery
import reviewed_check_inputs as reviewed
import task_rules


KIND = "historical_daily3_mutation_control"
START = "1fc078003b95136fcb1da31369d196c502500941"
PLAN = "0893110bd4d842c9fd7fda0515f5924ded42e82b554dce739b0ad96bf666246d"
CONTRACT = "01bf1019772367b2429fc7a68ee27456fe4db5adbfcf4eca6a78ae418faaefbf"
CHECK_ID = "QA-LOCAL-DAILY3-REGRESSION"
SCOPE = "Daily3LevelEasy既有保护测试及任务起点失败归属"
COMMAND = "python3 -B -m unittest discover -s Tools/tests -p test_daily_three_level_protection.py"
TEST = "Tools/tests/test_daily_three_level_protection.py"
FEATURE = "Tools/IOSQuickActions/verify_ios_quick_actions.py"
COHORT = "Assets/Scripts/MainGame/Runtime/QuickActions/IosQuickActionsCoordinator.cs"
_NEW = {FEATURE, "Tools/IOSQuickActions/cases.json", COHORT}
FAILURE = ("test_daily_three_level_protection.DailyThreeTests.test_mutation_controls "
           "(mutation='if (!Daily3LevelEasyPolicy.Allows(original.Trace?.Daily3LevelEasy, entry)) continue;')")
_SCOPE_DECISION = "无关历史失败单独记录，不擅自扩大改动"
_CONFIG = "Assets/Res/FileMode/Config"
_BANKS = {"Levels", "first_100_pawbanks", "BeginBoardOnlyCellBankLevels", "ShapeBankLevels", "ReorderedBankLevels"}
_EXTRA = {"pawbankDataSingleRegion_436", "pawbankDataClimaxFilters_420", "pawbankDataHiddenSingle_440",
          "pawbankDataSP_TT_437", "pawbankDataSP_TT_237", "pawbankDataHardR4_431"}
_GROUPS = {
    "Tools": "merged_experiment_contracts.py verify_daily_three_level_protection.py verify_ios_max3_sdk.py "
             "abtest_source.py verify_opening_runtime_contract.py",
    "Assets/Scripts/GameFoundation/ABTest": "ABTestEvent.cs ABTestMgr.Pawdoku.Shared.cs ABTestMgr.Pawdoku.cs ABTestMgr.Pawdoku.Ios.cs",
    "Assets/Scripts/MainGame": "Core/LevelDifficulty/Daily3LevelEasyPolicy.cs Data/LevelSelection/ChooseLevelBankCatalog.cs "
        "Data/LevelSelection/ChooseLevelBankSelection.cs Data/LevelSelection/LegacySelectionPreparation.cs "
        "Data/LevelSelection/LevelBankHardNodeSelection.cs Data/LevelSelection/ReorderedHardR4Selection.cs "
        "Data/LevelSelection/TiredLevelSelection.cs Data/LevelSelector.cs Data/TiredLevelBank.cs "
        "Runtime/Composition/GameHostLifecycle.cs Runtime/Composition/GameLevelFlow.cs Runtime/Daily3LevelEasyCoordinator.cs "
        "Runtime/GameController.cs Runtime/LevelDifficulty/LevelBankDdaCoordinator.cs Runtime/LevelDifficulty/LevelDifficultyCoordinator.cs "
        "Runtime/LevelSelection/LevelProgressionCoordinator.cs Runtime/LevelSimilarityCoordinator.cs Runtime/LevelTransitionCoordinator.cs "
        "Runtime/NormalRankV6Coordinator.cs Save/ChooseLevelBankStore.cs Save/Daily3LevelEasyStore.cs Save/GameSnapshot.cs "
        "Save/LegacySimilaritySelectionStore.cs Save/NormalRankV4ProgressStore.cs Save/SaveService.cs UI/DevTools/DebugPanel.cs UI/GameUIFlow.cs",
}
_PATHS = {f"{directory}/{name}" for directory, names in _GROUPS.items() for name in names.split()} | _NEW | {
    TEST, "Doc/Skills/pawdoku-abtest-audit/scripts/validate_inventory.py", "Assets/Scripts/GameFoundation/App/AppVersionMgr.cs",
    "Assets/Scripts/GameFoundation/SdkAdapter/Ads/Init/AdStartupAdsInitializer.cs"}
MANIFEST = "0c603bf0efee77dccf42b442dc50f332ffbd2cbdcf540078472c839ad8fe500e"


def _candidate(row):
    return (isinstance(row, dict) and row.get("status") == "failed" and "spec" not in row
            and (row.get("check_id"), row.get("scope"), row.get("command")) == (CHECK_ID, SCOPE, COMMAND))


def _within_approved_scope(row):
    answers = row.get("answers") or {}
    note = (row.get("note") or "").strip().rstrip("。.!！")
    if row.get("source") == "discussion":
        return not note and answers == {"QA-BD-02": "允许完整文本"}
    if row.get("source") != "execution" or answers not in ({}, {"recovery_choice": "按建议修复并继续"}):
        return False
    return note in {"", "继续", "处理阻塞", "按建议修复并继续", "按批准范围继续", "复核当前阻塞", "重新核实"}


def scope_requires_daily3_repair(task):
    if (task_rules.current_digest(task) != CONTRACT or task_rules.validate_binding(task)
            or (task.get("execution") or {}).get("initialCheckHead") != START):
        return True
    plan = approved_plan.context(task)
    rules = {r["id"]: r for r in task["ruleContract"]["rules"]}
    if (plan.get("status") != "approved_saved_body" or plan.get("sha256") != PLAN or not task["plan"].get("approved")
            or "无关历史缺陷修复" not in rules.get("QA-R10", {}).get("excludes", [])
            or _SCOPE_DECISION not in rules.get("QA-R11", {}).get("expected_behavior", "")
            or "无关历史缺陷只记录" not in plan["body"]):
        return True
    return not all(_within_approved_scope(row) for row in blocker_recovery.latest_user_inputs(task, limit=40))


def _resource_paths(root):
    result = set()
    directory = root / _CONFIG
    for path in directory.rglob("*"):
        if path.is_symlink():
            raise ValueError("Linked config source")
        if path.suffix != ".json":
            continue
        local = path.relative_to(directory)
        if (path.stem in _EXTRA or (len(local.parts) == 2 and local.parts[0] in _BANKS
                and re.fullmatch(r"(?:paw)?bankData(?:LKStyle)?\d+x\d+_\d+\.json", path.name))):
            result.add(path.relative_to(root).as_posix())
    return result


def _snapshot(root, destination=None, head=None):
    actual = reviewed.git_bytes(root, "rev-parse", "HEAD").decode().strip()
    if actual != head:
        raise ValueError("Candidate changed")
    if actual != START:
        reviewed.git_bytes(root, "merge-base", "--is-ancestor", START, actual)
    paths = sorted(_PATHS | _resource_paths(root))
    hashes = {}
    for name in paths:
        source = logs._safe_path(root, name)
        data = source.read_bytes()
        hashes[name] = hashlib.sha256(data).hexdigest()
        if destination is not None:
            output = destination / name
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(data)
    return reviewed.digest(hashes), paths


# The snapshots contain only hash-bound Python modules and approved data files. unittest
# runs the complete original suite, including every subTest after the known failure.
_RUN = """
import json, pathlib, sys, unittest
root = pathlib.Path(sys.argv[1]); data = json.load(sys.stdin)
sys.path.insert(0, str(root/'Tools/tests'))
suite = unittest.defaultTestLoader.discover(str(root/'Tools/tests'), pattern='test_daily_three_level_protection.py')
result = unittest.TestResult()
suite.run(result)
failures = []
for test, trace in result.failures:
    site = ''
    # CPython 3.9 attributes the failed context-manager exit to its body.
    # Newer interpreters attribute the same failure to the assertRaises line.
    mutation_frames = (
        (106, 'with self.assertRaises((AssertionError,ValueError,TypeError)):'),
        (107, 'v.contracts({path:original.replace(before,after)})'),
    )
    test_file = root/'Tools/tests/test_daily_three_level_protection.py'
    if any(f'  File "{test_file}", line {line}, in test_mutation_controls\\n    {source}\\n' in trace
           for line, source in mutation_frames):
        site = 'mutation_control'
    elif 'in verify_enrollment' in trace and 'assert calls(source, name, flags) == expected' in trace:
        site = 'registration_equality'
    failures.append([test.id(), trace.strip().splitlines()[-1], site])
if result.errors or result.skipped or result.expectedFailures or result.unexpectedSuccesses:
    raise RuntimeError('Incomplete or unexpected Daily3 test results: ' + str(result.errors)[:800])
observed = dict(ran=result.testsRun, failures=failures, cohort=False)
if data['current']:
    sys.path.insert(0, str(root/'Tools/IOSQuickActions'))
    import verify_ios_quick_actions as feature
    files = {k: (root/feature.PATHS[k]).read_text() for k in ('ab','life','debug','coordinator')}
    feature.cohort(files)
    marker = 'new System.Random(System.Guid.NewGuid().GetHashCode()).Next(2) == 0'
    if files['ab'].count(marker) != 1:
        raise ValueError('Missing cohort negative control')
    try:
        feature.cohort(dict(files, ab=files['ab'].replace(marker, 'true')))
    except feature.Violation as err:
        if err.identity != 'cohort.eligibility_split':
            raise
    else:
        raise ValueError('Cohort accepted wrong assignment')
    observed['cohort'] = True
print(json.dumps(observed))
"""


def _expected(observed):
    mutation = [FAILURE, "AssertionError: (<class 'AssertionError'>, <class 'ValueError'>, <class 'TypeError'>) not raised", "mutation_control"]
    registration = [["test_daily_three_level_protection.DailyThreeTests." + name,
                     "AssertionError: ('GroupNewUserABTest', [])", "registration_equality"]
                    for name in ("test_startup_random_isolation", "test_startup_random_mutations")]
    return observed == {"task_start": {"ran": 10, "failures": [mutation, *registration], "cohort": False},
                        "current": {"ran": 10, "failures": [mutation], "cohort": True}}


@lru_cache(maxsize=4)
def _observe(root, head, manifest, paths):
    if manifest != MANIFEST:
        raise ValueError("Daily3 inputs changed")
    for name in (TEST, "Tools/verify_daily_three_level_protection.py",
                 "Assets/Scripts/MainGame/Data/LevelSelection/TiredLevelSelection.cs"):
        if logs._safe_path(root, name).read_bytes() != reviewed.git_bytes(root, "show", START + ":" + name):
            raise ValueError("The checker or the original mutation target changed")
    observed = reviewed.observe_snapshots(root, paths, head, start=START, capture=_snapshot,
        manifest=manifest, added_paths=_NEW, program=_RUN, timeout=120,
        inputs={p: {"current": p == "current"} for p in ("task_start", "current")})
    if not _expected(observed):
        raise ValueError("Daily3 failure differs from approved task start")
    return observed


def classify(task, result, context, round_paths=()):
    try:
        rows = [r for r in result.get("verification") or [] if _candidate(r)]
        if len(rows) != 1 or scope_requires_daily3_repair(task):
            return None
        basis = {key: str(context.get(key) or "") for key in logs.BASIS_KEYS}
        root = Path(task["worktree"]["path"]).resolve()
        if str(root) != basis["worktree"] or not all(basis[k] for k in ("head", "code_digest", "plan_digest")):
            return None
        manifest, paths = _snapshot(root, head=basis["head"])
        observation = _observe(root, basis["head"], manifest, tuple(paths))
        if _snapshot(root, head=basis["head"])[0] != manifest:
            return None
        return {"kind": KIND, "task_id": task["id"], "basis": basis, "observations": observation, "input_digest": manifest,
                "checks": [{"check_id": CHECK_ID, "scope": SCOPE, "signature": logs._signature(rows[0])}],
                "evidence": ["服务端在批准起点及当前隔离副本各复跑 10 项 Daily3 测试。起点有 3 处失败：删除 TiredLevelSelection 保护的反例，以及两个启动随机测试触发的旧注册列表等值断言。当前仅余同一删除保护反例，原 failed 保留。",
                             "当前套件的共享注册顺序保护和两个启动随机测试通过；快捷操作分组检查在八个宏投影通过，错误比例反例被拒绝。QA-R10、QA-R11 要求单独记录此历史缺口。"]}
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None


def current_inputs_match(assessment, root):
    try:
        return (assessment.get("input_digest") == MANIFEST and _expected(assessment.get("observations"))
                and _snapshot(Path(root).resolve(), head=assessment["basis"]["head"])[0] == MANIFEST)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return False


def matches(check, assessment, context):
    return (_candidate(check) and assessment.get("kind") == KIND and assessment.get("input_digest") == MANIFEST
            and _expected(assessment.get("observations")) and logs.matches(check, {**assessment, "kind": logs.KIND}, context))
