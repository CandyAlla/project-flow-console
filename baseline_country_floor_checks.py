"""Keep eight historical iOS ad diagnostics failed while attributing their approved scope.

The observer supports one reviewed plan, rule contract, Git starting tree and code delta.
A new plan or candidate needs its own evidence. No command supplied by a report is run.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import subprocess

import approved_plan
import baseline_log_checks as logs
import verification_results
import reviewed_check_inputs as reviewed
from reviewed_check_inputs import current_context as _current_context, implementation_basis as _implementation_basis
from blocker_recovery import latest_user_inputs
import task_rules


KIND = "historical_ios_country_floor_checks"
START = "79d788aed1cb6bc68a6c9f6a91d4b67b7e19ddf6"
# The approved body explicitly preserves unrelated pre-existing failures (sections 9–10).
PLAN = "58912744c5d9d9d48cbf7499ce0fefb4fe122fabde11bc2425c5d1d64a472912"
CONTRACT = "503467730a9091e3ff3a868524dcce6e60b4f4e5aaaf31d5492d375e5e8fe941"
DELTA = "bb4f27722bfcd13f072bc547984719d95ffa7247e8149f0d70a9f65a0a6684bb"
# All files consumed by the fixed programs, including imports, ignored inputs and config discovery.
MANIFEST = "b884a7522c29df75b6b1fdae003c1273e6dd3ed4eb8f09108a203f027e480cd6"
NOMH = "Tools/verify_ios_rewarded_priced_tier_gating.py"
DYNAMIC = "Tools/verify_ios_dynamic_floor_tiers.py"
FEATURE = "Tools/verify_ios_max_country_floor_ids.py"
CONFIG = "Assets/Resources/Config/AdConfigs"
LIBS = (NOMH, DYNAMIC, "Tools/verify_ios_dynamic_floor_variants.py",
        "Doc/Skills/pawdoku-abtest-audit/scripts/validate_inventory.py")
FEATURE_CHECKS = ("CK-ADD-ENROLL", "CK-ADD-CROSS", "CK-ADD-DEBUG")
_REQUIRED = {*FEATURE_CHECKS, "CK-ADD-ID-MATRIX", "CK-ADD-FREEZE-SDK", "CK-ADD-REVIEW"}
SCOPES = {
    "CHK-NOMH-AB": "历史NOMH校验器的入组顺序检查。",
    "CHK-NOMH-INITIAL": "历史NOMH校验器的首次派发检查。",
    "CHK-NOMH-PREDICATE": "历史NOMH校验器的资源与库存检查。",
    "CHK-NOMH-ASYNC": "历史NOMH校验器的激励加载检查。",
    "CHK-NOMH-CROSS": "历史NOMH校验器的动态队列回归。",
    "CHK-NOMH-OWNERS": "历史NOMH校验器的状态提供者检查。",
    "CHK-NOMH-WAND": "历史NOMH校验器的魔棒资格检查。",
    "CK-ADD-LEGACY-DYNAMIC": "历史动态层级数据、源码及Debug顺序检查。",
}
EXPECTED_FAILURES = {
    "CHK-NOMH-AB": ("ab_checks", 298, "existing random order changed"),
    "CHK-NOMH-INITIAL": ("initial", 329, ""),
    "CHK-NOMH-PREDICATE": ("predicate", 476, ""),
    "CHK-NOMH-ASYNC": ("asynchronous", 517, ""),
    "CHK-NOMH-CROSS": ("unchanged", 126, "Assets/Scripts/GameFoundation/SdkAdapter/Ads/StrategyMaxAdapter/IosMax3DynamicRewardQueue.cs"),
    "CHK-NOMH-OWNERS": ("owners", 615, ""),
    "CHK-NOMH-WAND": ("wand_wiring", 416, ""),
    "CK-ADD-LEGACY-DYNAMIC": ("check_enrollment", 146, ""),
}
_ENV_PREFIX = "env PATH=/Library/Developer/CommandLineTools/usr/bin:/opt/homebrew/bin:/usr/bin:/bin GIT_OPTIONAL_LOCKS=0 "
# Data consumed up to the historical first assertions and by the three crossing checks.
# Content fingerprints additionally cover files changed by the task outside this set.
_GROUPS = {
    "GameFoundation/ABTest": "ABTestEvent ABTestMgr.Pawdoku.Finalized ABTestMgr.Pawdoku.Ios ABTestMgr.Pawdoku.Shared ABTestMgr.Pawdoku ABTestMgr DebugAbTestItem IosMax3UpgradeEnrollmentStep",
    "GameFoundation/App": "AppVersionMgr",
    "GameFoundation/SdkAdapter/Ads": "Init/AdStartupAdsInitializer RewardRequestAdmission Strategy/NormalAdStrategy",
    "GameFoundation/SdkAdapter/Ads/StrategyMaxAdapter": (
        "BaseMaxStrategyAdapter IosMax3CountryPolicy IosMax3DualQueueCoordinator IosMax3DynamicFloorConfig "
        "IosMax3DynamicInterstitialQueue IosMax3DynamicRewardQueue IosMax3EffectiveConfig IosMax3FloorDowngradeConfig "
        "IosMax3RewardRequestPolicy MaxSdkInitializer StrategyMax3Adapter StrategyMaxInterstitial StrategyMaxReward"),
    "MainGame": "App/ApplicationMgr Core/CoinPolicy Data/ToolInventory Helpers/AdsHelper Runtime/RewardedRequestStateBinding Runtime/ToolAccessCoordinator UI/DevTools/DebugPanel",
}


def _candidate(row):
    if (not isinstance(row, dict) or row.get("status") != "failed" or "spec" in row
            or not isinstance(row.get("check_id"), str) or row["check_id"] not in SCOPES
            or SCOPES[row["check_id"]] != row.get("scope")):
        return False
    key = row["check_id"]
    script = DYNAMIC if key == "CK-ADD-LEGACY-DYNAMIC" else NOMH + " --check " + key
    command = "python3 -B " + script
    return row.get("command") in (command, _ENV_PREFIX + command)


def automatic_recovery_policy(task):
    """Discover a changed routing policy; permission and the actual observation are separate."""
    plan = task.get("plan") or {}
    if plan.get("ruleContractDigest") != CONTRACT or not plan.get("approved"):
        return None
    if scope_requires_legacy_checks(task):
        return None
    result = (task.get("execution") or {}).get("result") or {}
    if not isinstance(result, dict):
        return None
    rows = list(result.get("verification") or [])
    # A refreshed report can move an old failure into history. The applicable policy
    # revision remains stable when only result text, signatures or timestamps change.
    rows.extend(entry.get("item") for entry in result.get("verification_history") or [] if isinstance(entry, dict))
    if {row["check_id"] for row in rows if _candidate(row)} == set(SCOPES):
        return "ios-country-floor-historical-diagnostics-v1"
    return None


def _has_new_user_material(task):
    execution = task.get("execution") or {}
    if execution.get("attachments"):
        return True
    # prepare_execution_request records the controller selection as an answer. Only an
    # audited selection with no original note is procedural. Free text stays user input.
    audits = [execution.get("lastRecoveryChoice"), *(execution.get("recoveryChoiceHistory") or [])]
    labels = {a["label"] for a in audits if isinstance(a, dict) and a.get("id") == "scope_check"
              and a.get("label") and a.get("revision") and not a.get("note")}
    total = len(task.get("userInputHistory") or []) + len((task.get("discussion") or {}).get("messages") or []) + 1
    for item in latest_user_inputs(task, limit=total):
        if (item.get("note") or item.get("source") != "execution" or
                not any(item.get("answers") == {"recovery_choice": label} for label in labels)):
            return True
    return False


def scope_requires_legacy_checks(task):
    try:
        plan = approved_plan.context(task)
        return (plan.get("status") != "approved_saved_body" or plan.get("sha256") != PLAN
                or task_rules.validate_binding(task) != [] or task_rules.current_digest(task) != CONTRACT
                or _has_new_user_material(task))
    except (KeyError, ValueError, TypeError):
        return True


def _receipt_rows(task, result):
    rows = result.get("verification") or []
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        return []
    def has_evidence(row):
        return isinstance(row.get("evidence"), str) and bool(row["evidence"].strip())
    selected = [row for row in rows if row.get("check_id") in SCOPES]
    if (len(selected) != len(SCOPES) or {row["check_id"] for row in selected} != set(SCOPES)
            or not all(_candidate(row) and has_evidence(row) for row in selected)):
        return []
    required = [row for row in rows if row.get("check_id") in _REQUIRED]
    if len(required) != len(_REQUIRED) or {row["check_id"] for row in required} != _REQUIRED:
        return []
    for row in required:
        binding = task_rules.check_binding(task, row["check_id"], row.get("scope"))
        if (not binding or not binding.get("required") or binding.get("phase") != "implementation"
                or row.get("status") != "passed" or not has_evidence(row)):
            return []
    return selected


def _snapshot(root, destination=None, head=None):
    paths = {f"Assets/Scripts/{folder}/{name}.cs" for folder, names in _GROUPS.items() for name in names.split()}
    paths.update((*LIBS, FEATURE))
    config_root = root / CONFIG
    paths.update(str(p.relative_to(root)) for p in config_root.glob("*.json"))
    return reviewed.snapshot(root, paths, start=START, delta=DELTA, destination=destination, head=head)


# Invoke only fixed, content-verified checker functions in an isolated Python process.
# The temporary directories contain the finite manifest above. The read-only Git operations
# in these audited functions resolve their historical refs from the same immutable object graph.
_RUN = r"""
import contextlib, io, json, sys
from pathlib import Path
root=Path(sys.argv[1])
sys.path.insert(0,str(root/'Tools'))
import verify_ios_rewarded_priced_tier_gating as nomh
import verify_ios_dynamic_floor_tiers as dyn
data=json.load(sys.stdin)
out={}
with contextlib.redirect_stdout(io.StringIO()):
    for key in data['checks']:
        func=dyn.main if key=='CK-ADD-LEGACY-DYNAMIC' else nomh.CHECKS[key]
        try:
            func()
        except AssertionError as error:
            trace=error.__traceback__
            while trace.tb_next: trace=trace.tb_next
            module=dyn if func is dyn.main else nomh
            if trace.tb_frame.f_code.co_filename != module.__file__: raise
            out[key]=[trace.tb_frame.f_code.co_name, trace.tb_lineno, str(error)]
        else:
            raise ValueError('Historical diagnostic unexpectedly completed')
    passes=[]
    if data['features']:
        import verify_ios_max_country_floor_ids as current
        for key in data['features']:
            current.CHECKS[key]()
            passes.append(key)
print(json.dumps([out,passes]))
"""


def _verified_observations(observed):
    expected = {key: list(value) for key, value in EXPECTED_FAILURES.items()}
    return (isinstance(observed, dict) and observed.get("task_start") == expected
            and observed.get("current") == expected and observed.get("feature_passes") == list(FEATURE_CHECKS))


def _observe(root, paths, head):
    inputs = {phase: {"checks": list(SCOPES), "features": list(FEATURE_CHECKS) if phase == "current" else []}
              for phase in ("task_start", "current")}
    results = reviewed.observe_snapshots(root, paths, head, start=START, capture=_snapshot, manifest=MANIFEST,
                                         added_paths={FEATURE}, program=_RUN, inputs=inputs)
    return {"task_start": results["task_start"][0], "current": results["current"][0],
            "feature_passes": results["current"][1]}


@lru_cache(maxsize=4)
def _checked_observation(root, manifest, paths, head):
    if manifest != MANIFEST:
        return None
    result = _observe(root, paths, head)
    if not _verified_observations(result) or _snapshot(root, head=head)[0] != manifest:
        raise ValueError("Recheck no longer matches the approved observation")
    return result


def _business_receipts(task, result, root, basis):
    current = _current_context(task, root, basis)
    records = []
    for row in result["verification"]:
        if row.get("check_id") not in _REQUIRED:
            continue
        recorded = row.get("verification_context") or {}
        binding = task_rules.check_binding(task, row["check_id"], row.get("scope"))
        expected = verification_results.context_for_check(current, row, binding=binding)
        if verification_results.evidence_freshness(recorded, expected, require_run=True)["status"] != "current":
            raise ValueError("Stale business check")
        records.append({"check_id": row["check_id"], "scope": row.get("scope"), "signature": logs._signature(row),
                        "run_id": recorded["run_id"]})
    if not _supporting_runs_match(task, records, root):
        raise ValueError("Missing applied controller receipt")
    return records


def _supporting_runs_match(task, rows, root):
    if {r["check_id"] for r in rows} != _REQUIRED or len(rows) != len(_REQUIRED):
        return False
    runs = {r["id"]: r for r in (task.get("knowledgeUsage") or {}).get("runs") or []}
    for row in rows:
        run = runs.get(row["run_id"]) or {}
        if (run.get("status") != "completed" or run.get("outputApplied") is not True
                or Path(run.get("cwd") or "/").resolve() != root):
            return False
    return True


def _required_signatures(result):
    return {row["check_id"]: logs._signature(row) for row in result.get("verification") or []
            if row.get("check_id") in _REQUIRED}


def current_task_matches(task, assessment):
    try:
        result = task["execution"]["result"]
        root = Path(task["worktree"]["path"]).resolve()
        attempt = _implementation_basis(task, root)
        return bool(assessment.get("task_id") == task["id"] and attempt
                    and assessment.get("implementation_basis") == attempt and _receipt_rows(task, result)
                    and assessment.get("required_signatures") == _required_signatures(result)
                    and _supporting_runs_match(task, assessment["supporting_runs"], root))
    except (KeyError, TypeError, ValueError, OSError):
        return False


def classify(task, result, context, round_paths=()):
    try:
        if not any(_candidate(row) for row in result.get("verification") or []):
            return None
        if scope_requires_legacy_checks(task) or not task.get("id"):
            return None
        checks = _receipt_rows(task, result)
        basis = {key: str(context.get(key) or "") for key in logs.BASIS_KEYS}
        root = Path(basis["worktree"]).resolve()
        attempt = _implementation_basis(task, root)
        if (not checks or not attempt or not basis["head"] or not basis["code_digest"] or not basis["plan_digest"]
                or root != Path(task["worktree"]["path"]).resolve()):
            return None
        receipts = _business_receipts(task, result, root, basis)
        manifest, paths = _snapshot(root, head=basis["head"])
        observation = _checked_observation(root, manifest, tuple(paths), basis["head"])
        if not observation:
            return None
        return {"kind": KIND, "task_id": task["id"], "basis": basis, "task_baseline": START,
                "input_manifest_digest": manifest, "observations": observation,
                "implementation_basis": attempt, "required_signatures": _required_signatures(result), "supporting_runs": receipts,
                "checks": [{"check_id": r["check_id"], "scope": r["scope"], "command": r["command"],
                            "signature": logs._signature(r)} for r in checks],
                "check_ids": [r["check_id"] for r in checks], "evidence": [
                    "服务端固定只读检查器在批准任务起点和当前源码逐项重现八个相同的首错。首错后的旧断言仍未完成。",
                    "已核对本轮改动指纹。当前入组顺序、资源资格、广告队列、旧实验关闭策略和调试接线的三项交叉检查实际通过。",
                    "原始八项失败保留为历史诊断。当前需求仍需独立 Review、iOS 设备、事件和 MAX 后台验收。"]}
    except (KeyError, OSError, ValueError, TypeError, subprocess.SubprocessError):
        return None


def matches(check, assessment, context):
    return bool(isinstance(assessment, dict) and assessment.get("kind") == KIND
                and assessment.get("input_manifest_digest") == MANIFEST
                and _verified_observations(assessment.get("observations")) and _candidate(check)
                and logs.matches(check, {**assessment, "kind": logs.KIND}, context))


def current_inputs_match(assessment, root):
    try:
        return bool(isinstance(assessment, dict) and assessment.get("kind") == KIND
                    and (assessment.get("basis") or {}).get("worktree") == str(Path(root).resolve())
                    and assessment.get("input_manifest_digest") == MANIFEST
                    and _verified_observations(assessment.get("observations"))
                    and _snapshot(Path(root), head=assessment["basis"]["head"])[0] == MANIFEST)
    except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError):
        return False
