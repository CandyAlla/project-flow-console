"""Reproduce IC50's two pre-implementation checks and exercise the reviewed candidate."""
from __future__ import annotations

import copy
from functools import lru_cache
from pathlib import Path
import subprocess

import approved_plan
import baseline_log_checks as logs
import blocker_recovery
import manual_cases
import reviewed_check_inputs as reviewed
import save_upgrade_checks
import task_rules

KIND = "historical_ic50_checks"
START = "b5153b48b5381fd67cc538f5c519e181ae741934"
PLAN = "feed68c56662e213d665acbbd2a11ee27b253dcd1b69167e83df1fe9e6152897"
CONTRACT = "df25b89b8694cb4da4682dfd153434fbccbb2fcc838add21fe6f3f63c3b3a0f2"
DELTA = "1166b0c52cf58892c1e1ce54ecaa4850ca00799ce95c117040572a533f4caf38"
MANIFEST = "60a5eef70178d173a108b5edf6997f2840bcc50324dcb38ae896a7ee5c23db23"
UNIT = "Tools/verify_ios_inter_cap_unit.py"
CAP101 = "Tools/verify_ios_inter_cap101.py"
FEATURE = "Tools/verify_ios_intercap50.py"
RULE = "Doc/rules/save-upgrade-redline.md"
LEGACY = {
    "CK-IC50-BASELINE-UNIT": (UNIT, "固定任务起点上UNIT完整历史检查器的实际基线结果。"),
    "CK-IC50-BASELINE-CAP101": (CAP101, "固定任务起点上CAP101完整历史检查器的实际基线结果。"),
}
AB = "Assets/Scripts/GameFoundation/ABTest/"
MAIN = "Assets/Scripts/MainGame/"
HELPERS = MAIN + "Helpers/"
POLICY = HELPERS + "IosInterCap50Policy.cs"
PATHS = {
    UNIT, CAP101, FEATURE, "Tools/verify_ios_inter_cap_unit_debug.py", "Tools/verify_ios_reward_interstitial_cap.py",
    *("Tools/" + name + ".py" for name in ["verify_level13_20_victory_interstitial", "verify_ios_max3_sdk",
        "verify_request_inter_rv", "verify_ios_max_newid", "verify_first_session_interstitial"]),
    "Tools/abtest_source.py", "Doc/Skills/pawdoku-abtest-audit/scripts/validate_inventory.py", RULE,
    "Assets/Scripts/GameFoundation/App/AppVersionMgr.cs", "ProjectSettings/ProjectSettings.asset",
    "Assets/UDFramework/Scripts/Utilities/CPlayerPrefs.cs", POLICY,
    *(AB + name + ".cs" for name in ["ABGroup", "ABTestEvent", "ABTestMgr.Pawdoku", "ABTestMgr.Pawdoku.Ios",
                                     "ABTestMgr.Pawdoku.Shared", "ABTestMgr.Pawdoku.Finalized", "DebugAbTestItem"]),
    *(HELPERS + name + ".cs" for name in ["IosInterCapUnitPolicy", "IosInterCapUnitService", "AdsHelper", "EventHelper",
                                          "AdsHelper.Pawdoku", "AdsHelper.RestartInterstitial", "AdsHelper.ResultInterstitial"]),
    *(MAIN + name + ".cs" for name in ["Save/IosInterCap101StateStore", "Save/IosInterCapUnitStateStore",
          "Runtime/IosInterCap101Coordinator", "Runtime/Survival/SurvivalAdCoordinator", "UI/DevTools/DebugPanel",
          "UI/DevTools/AdsDebugPanel"]),
    *("Assets/Scripts/GameFoundation/SdkAdapter/Ads/StrategyMaxAdapter/StrategyMax" + name + ".cs"
      for name in ["Interstitial", "Reward"]),
}
FEATURE_PASSES = ["values", "cohort", "integration", "compatibility"]
FIRST_FAILURES = {"unit": ["precedence", 259, "iOS finalized policies changed"],
                  "cap101": ["debug_group_reading", 187, "TryGetGroup"]}

# The imported checkers are content-pinned. Only the baseline modules run at task_start.
# The current checks run independently in a separate directory, including their negative controls.
_RUN = """
import contextlib, io, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1])/'Tools'))
phase = json.load(sys.stdin)
if phase == 'task_start':
    import verify_ios_inter_cap_unit as unit
    import verify_ios_inter_cap101 as cap101
    result = {}
    for name, module in [('unit', unit), ('cap101', cap101)]:
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                module.main()
        except AssertionError as exc:
            tb = exc.__traceback__
            while tb.tb_next: tb = tb.tb_next
            if tb.tb_frame.f_code.co_filename != module.__file__: raise
            result[name] = [tb.tb_frame.f_code.co_name, tb.tb_lineno, str(exc)]
        else:
            raise ValueError('Baseline diagnostic unexpectedly passed')
else:
    import verify_ios_intercap50 as feature
    result = []
    with contextlib.redirect_stdout(io.StringIO()):
        for name in ['values', 'cohort', 'integration', 'compatibility']:
            getattr(feature, name + '_main')()
            result.append(name)
print(json.dumps(result))
"""


def _snapshot(root, destination=None, head=None):
    return reviewed.snapshot(root, PATHS, start=START, delta=DELTA, destination=destination, head=head)


@lru_cache(maxsize=4)
def _observe(root, head, manifest):
    if manifest != MANIFEST:
        raise ValueError("The reviewed iOS baseline or candidate has changed")
    runs = reviewed.observe_snapshots(root, sorted(PATHS), head, start=START, capture=_snapshot, manifest=manifest,
                                     added_paths={FEATURE, POLICY}, program=_RUN,
                                     inputs={"task_start": "task_start", "current": "current"})
    if runs != {"task_start": FIRST_FAILURES, "current": FEATURE_PASSES} or _snapshot(root, head=head)[0] != manifest:
        raise ValueError("Baseline or candidate verification did not reproduce")
    return runs


def scope_requires_legacy_checks(task):
    plan = task.get("plan") or {}
    if not plan.get("approved") or plan.get("ruleContractDigest") != CONTRACT:
        return True
    source = approved_plan.context(task)
    return bool(source.get("status") != "approved_saved_body" or source.get("sha256") != PLAN
                or task_rules.validate_binding(task) or (task.get("worktree") or {}).get("dispatchCommit") != START
                or (task.get("execution") or {}).get("attachments") or blocker_recovery.latest_user_inputs(task))


def _candidate(row):
    if not isinstance(row, dict) or not isinstance(row.get("check_id"), str) or row["check_id"] not in LEGACY:
        return False
    path, scope = LEGACY[row["check_id"]]
    return row.get("status") == "failed" and row.get("scope") == scope and "spec" not in row and row.get("command") == "python3 -B " + path


def _rows(task, result):
    rows = [row for row in result.get("verification") or [] if isinstance(row, dict) and row.get("check_id") in LEGACY]
    if (len(rows) != len(LEGACY) or {row["check_id"] for row in rows} != set(LEGACY)
            or not all(_candidate(row) and not task_rules.check_binding(task, row["check_id"], row["scope"]) for row in rows)):
        return []
    return [{"check_id": row["check_id"], "scope": row["scope"], "command": row["command"],
             "signature": logs._signature(row)} for row in rows]


def classify(task, result, context, round_paths=()):
    try:
        if not any(_candidate(row) for row in result.get("verification") or []) or scope_requires_legacy_checks(task):
            return None
        checks = _rows(task, result)
        basis = {key: str(context.get(key) or "") for key in logs.BASIS_KEYS}
        if not checks or not all(basis.get(key) for key in ("worktree", "head", "code_digest", "plan_digest")):
            return None
        root = Path(basis["worktree"]).resolve()
        if root != Path(task["worktree"]["path"]).resolve():
            return None
        attempt = reviewed.implementation_basis(task, root)
        if not attempt:
            return None
        manifest, _ = _snapshot(root, head=basis["head"])
        runs = _observe(root, basis["head"], manifest)
        return {"kind": KIND, "basis": basis, "task_id": task["id"], "implementation_basis": attempt,
                "checks": checks, "check_ids": [row["check_id"] for row in checks], "task_baseline": START,
                "observations": copy.deepcopy(runs), "input_manifest_digest": manifest, "evidence": [
                    "服务端在固定任务起点实际重跑 UNIT、CAP101 原完整脚本，分别在第 259 行及第 187 行复现旧首错；后续断言仍未执行。",
                    "在独立的当前候选副本重跑了数值、分组、集成、旧规则适配及各自反例。原两项 failed 保留；设备升级和独立审查仍须完成。"]}
    except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError):
        return None


def current_task_matches(task, assessment):
    try:
        return bool(not scope_requires_legacy_checks(task) and assessment["task_id"] == task["id"]
                    and _rows(task, task["execution"]["result"]) == assessment["checks"]
                    and assessment.get("implementation_basis") and assessment["implementation_basis"] ==
                        reviewed.implementation_basis(task, Path(task["worktree"]["path"]).resolve()))
    except (KeyError, ValueError, TypeError, OSError):
        return False


def matches(check, assessment, context):
    return bool(isinstance(assessment, dict) and assessment.get("kind") == KIND and assessment.get("input_manifest_digest") == MANIFEST
                and assessment.get("task_baseline") == START and assessment.get("observations") == {"task_start": FIRST_FAILURES, "current": FEATURE_PASSES}
                and _candidate(check) and logs.matches(check, {**assessment, "kind": logs.KIND}, context))


def current_inputs_match(assessment, root):
    try:
        return bool(assessment.get("kind") == KIND and assessment.get("input_manifest_digest") == MANIFEST
                    and assessment["basis"]["worktree"] == str(Path(root).resolve())
                    and _snapshot(Path(root), head=assessment["basis"]["head"])[0] == MANIFEST)
    except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError):
        return False


def supplement_upgrade_cases(task):
    """Expand the approved V5 acceptance into the two routes prescribed by its saved project baseline."""
    if (not task.get("directorRequirementId") or task.get("stage") != "execute" or task.get("archivedAt")
            or (task.get("git") or {}).get("committed") or (task.get("verification") or {}).get("approved")
            or (task.get("deviceAcceptance") or {}).get("runs") or scope_requires_legacy_checks(task)):
        return False
    execution = task.get("execution") or {}
    result = execution.get("result") or {}
    cases = result.get("manual_cases") or []
    if not isinstance(cases, list) or not save_upgrade_checks.missing_required_upgrade_case(task):
        return False
    case_id = "ic50-v5-ios-upgrade-paths"
    if any(not isinstance(case, dict) or case.get("case_id") == case_id for case in cases):
        return False
    source = [case for case in cases if logs._signature(case) ==
              "3b1d9a621cade88f101785b5c034548de33b70fb8bc1cfb6891b7c068c49312a"]
    diagnostic = [row for row in result.get("verification") or [] if isinstance(row, dict)
                  and row.get("check_id") == "CK-IC50-UPGRADE-RISK"]
    if (len(source) != 1 or len(diagnostic) != 1 or diagnostic[0].get("scope") != "固定任务起点至当前Worktree的存档契约风险扫描。"
            or diagnostic[0].get("status") != "failed" or save_upgrade_checks._request(diagnostic[0]) != ((START, None),)):
        return False
    root = Path(task["worktree"]["path"]).resolve()
    try:
        policy = reviewed.git_bytes(root, "show", START + ":" + RULE)
        if (logs._safe_path(root, RULE).read_bytes() != policy or not all(line.encode() in policy for line in (
                "对每个兼容区间审查直接跳版本升级", "中间版实际启动、读写后再升级"))):
            return False
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    original = source[0]
    case = {**copy.deepcopy(original), "case_id": case_id, "title": "V5：iOS 旧安装直接升级和经中间版升级",
            "steps": ["从隔离旧安装保留进度、残局、实验分组和首值，记录实际源包、候选包与样本。",
                      "用一份旧档直接跳版本覆盖安装候选包，继续游戏并冷启动，核对 V5 的预期和失败信号。",
                      "另从同一旧档的副本经已核实的关键中间版本启动、读写后，再连续升级候选包，重复同一核对。",
                      *original["steps"][1:]]}
    updated = [*cases, case]
    verification = task["verification"]
    checks = manual_cases.remap_checks(cases, verification.get("checks"), updated, [case])
    result["manual_cases"] = updated
    verification.update(checks=checks, revision=int(verification.get("revision") or 0) + 1)
    return True
