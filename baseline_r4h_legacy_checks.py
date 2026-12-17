"""Attribute two historical checks for the reviewed R4H candidate, preserving the failed rows."""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache
import json
from pathlib import Path
import re
import subprocess

import approved_plan
import baseline_log_checks as logs
import baseline_skill_checks
from blocker_recovery import latest_user_inputs, validate_recheck_result
import check_specs
import reviewed_check_inputs as reviewed
import save_upgrade_checks
import task_rules
import verification_results


KIND = "historical_r4h_v4_firstpass"
START = "79d788aed1cb6bc68a6c9f6a91d4b67b7e19ddf6"
PLAN = "92a2d2c0e28bd6fb6e3f7cec17f7be2c04297a76fc4f4eefa5df15e613571568"
CONTRACT = "f52848b93f5c2114344586c527baaa4ad155addf53f254726e48ae76c8dc8df3"
DELTA = "24214676ebf51817b9f22e40df31f36caf0671494d2d2eaf9f92d2b06db7f352"
MANIFEST = "c47a326a94ebb3e9c6a665d0441305012f29368a7f5db5e04457c045732fb2d9"
# The reviewed historical free-text event includes its author, timestamp, checkout
# and entire note. New submissions use the normal no-feedback recheck.
_CORRECTION_EVENT = "47f49165a34b4bd1b88a2abd85ea01ae957f312759e2878622db544a7ba99e09"
_CORRECTION_REJECTION = "95db643d32184ce3542336b911adf3bb004071627840d79363bde296e445459f"
_CORRECTION_REPORT = "b3521525fcfa501bb9870db8b445e942820b20ba9caedf76bb3d2949452d7ef5"
V4 = "Tools/verify_normal_rank_v4.py"
FIRST = "Tools/verify_first_pass_difficulty.py"
FEATURE = "Tools/verify_r4h_progressive_unlock.py"
CHECKS = {
    "CHK-R4H-LEGACY-V4": ("旧V4检查器的原始断言及任务起点失败对照。", V4),
    "CHK-R4H-LEGACY-FIRSTPASS": ("旧首通检查器的平台入组断言及任务起点失败对照。", FIRST),
}
EXPECTED_FAILURES = {
    "CHK-R4H-LEGACY-V4": ("check_legacy_and_wiring", 89, "internal static LegacySelectionDecisionTarget CaptureSimilarityDecisionTarget("),
    "CHK-R4H-LEGACY-FIRSTPASS": ("contracts", 46, ""),
}
_POLICY = "Assets/Scripts/MainGame/Core/LevelDifficulty/R4HProgressiveUnlockPolicy.cs"
_COORD = "Assets/Scripts/MainGame/Runtime/LevelDifficulty/R4HProgressiveUnlockCoordinator.cs"
_ADDED = {FEATURE, _POLICY, _COORD}
# The finite Python import graph and all bytes opened by both original commands
# through their first failure, plus the entire reviewed current self-test.
_GROUPS = {
    "Assets/Scripts/GameFoundation/ABTest": "ABTestEvent.cs ABTestMgr.Pawdoku.Finalized.cs ABTestMgr.Pawdoku.Shared.cs ABTestMgr.Pawdoku.cs",
    "Assets/Scripts/MainGame": (
        "Analytics/PawdokuEvents.cs Core/LevelDifficulty/FirstPassDifficultyPolicy.cs Data/LevelProgression.cs "
        "Data/LevelSelection/LevelSelectionService.cs Data/LevelSelectionTrace.cs Data/LevelSelector.cs "
        "Runtime/LevelDifficulty/LevelDifficultyCoordinator.cs Runtime/LevelDifficulty/PlayerExperienceDifficultyResolver.cs "
        "Runtime/LevelSelection/LevelResumeCoordinator.cs Runtime/LevelSimilarityCoordinator.cs Runtime/LevelTransitionCoordinator.cs UI/DevTools/DebugPanel.cs"),
    "Tools": "abtest_source.py verify_board_size_v5_analytics.py verify_ios_max3_sdk.py",
    "Tools/LevelSelection": "difficulty_source.py merged_baseline.py reviewed_integration.py structure_source.py verify_size_coordinator.py verify_size_module.py",
}
_PATHS = {f"{directory}/{name}" for directory, names in _GROUPS.items() for name in names.split()} | _ADDED | {
    V4, FIRST, "Doc/Skills/pawdoku-abtest-audit/scripts/validate_inventory.py",
    "Assets/UDFramework/Scripts/Utilities/CPlayerPrefs.cs", "Doc/plans/active/2026-09-17-level-library-difficulty-rhythm-v4.md",
    *(f"Assets/Scripts/MainGame/Core/LevelDifficulty/NormalRankV{n}DifficultyPolicy.cs" for n in (1, 2, 3)),
    *(f"Assets/Scripts/MainGame/Core/LevelDifficulty/NormalRankV{n}Policy.cs" for n in (4, 5)),
}


def _candidate(row):
    if (not isinstance(row, dict) or not isinstance(row.get("check_id"), str) or row["check_id"] not in CHECKS
            or row.get("status") != "failed" or "spec" in row):
        return False
    scope, path = CHECKS[row["check_id"]]
    return row.get("scope") == scope and row.get("command") == "python3 -B " + path


_QA_WORDS = re.compile(
    r"(?:\s+|[，、,。；;！!.：:]|[0-9]+|这次|本次|本轮实施|本轮|当前实施|当前|这些|这批|这组|这|该|仅|只|组|条|项|个|批|"
    r"已经|已|经|核对过|核实过|核对|核实|确认|与起点一致|与基线一致|同基线|历史|既有|原有|原始|基线|的|"
    r"skill[-_ ]?health(?:[-_ ]?check)?|skills?|cursor|严格检查|严格|技能|工具入口|工具治理|治理|入口链接|生成缓存|"
    r"旧(?:警告|告警)|告警|警告|warnings?|本任务|本需求|保留记录|"
    r"不作为(?:本次|本轮|当前)?(?:实施|业务)?门禁|不阻塞(?:本次|本轮|当前)?(?:实施|业务)?|保留(?:原始|原有|原)?失败(?:记录)?|"
    r"另行处理|另行|单独|后续|再处理|先|请|清理|清零|修复|"
    r"暂不接受|不接受|撤回接受|撤回|接受|同意|可以|好的?|是的?|ok|按原门禁继续|继续独立\s*review|继续)", re.I)


# A bound decision can also restate the configured delivery sequence. Match the
# whole suffix in order; extra clauses or changed gates are new instructions.
_DELIVERY_SUFFIX = re.compile(
    r"[，,。；;]\s*(?:(?:让|请)?总监继续处理\s*(?P<subject>本任务|[A-Z][A-Z0-9_-]*)\s*[，,。；;]\s*)?"
    r"独立(?:审查|\s*Review)通过后\s*(?:按原流程)?提交\s*[，,；;]\s*"
    r"再(?:做|执行|进行)?\s*(?:双端|Android\s*(?:和|与|、)\s*iOS|iOS\s*(?:和|与|、)\s*Android)"
    r"\s*真机(?:和|及|与)升级验收[。.!！]?\s*$", re.I)


def _scope_only_note(task, note):
    suffix = _DELIVERY_SUFFIX.search(note)
    if suffix:
        # Device acceptance imports the review gate, which loads this check registry.
        import device_acceptance
        subject = suffix["subject"]
        if subject and subject != "本任务" and subject not in re.findall(r"[A-Za-z][A-Za-z0-9_-]*", task.get("title", "")):
            return False
        if (task["execution"].get("flowMode") != "standard" or not device_acceptance.enabled(task)
                or set(task.get("acceptancePlatforms") or []) != set(device_acceptance.PLATFORMS)
                or save_upgrade_checks.missing_required_upgrade_case(task)):
            return False
        note = note[:suffix.start()]
    return bool(note.strip()) and not _QA_WORDS.sub("", note)


def _unrelated_qa_inputs(task):
    # Only the controller-bound choice can identify the topic of a bare assent.
    # Fully consume the note: an extra instruction is new task material.
    decision = baseline_skill_checks.bound_warning_decision(task, include_withdrawn=True)
    if not decision:
        return []
    selection = task["execution"]["skillWarningScopeChoice"]
    rows = (task["execution"].get("result") or {}).get("verification") or []
    target = [r for r in rows if isinstance(r, dict) and r.get("check_id") == decision.get("check_id")
              and r.get("scope") == decision.get("scope")]
    if (len(target) != 1 or target[0].get("status") != "failed"
            or (check_specs.request(target[0], Path(task["worktree"]["path"])) or {}).get("type") != check_specs.SKILL_TYPE
            or decision.get("count") != 18 or not re.fullmatch(r"[0-9a-f]{64}", str(decision.get("warnings_sha256") or ""))
            or (task_rules.check_binding(task, decision["check_id"], decision["scope"]) or {}).get("required")):
        return []
    inputs = [selection["userInput"]]
    withdrawal = selection.get("withdrawnBy")
    if (isinstance(withdrawal, dict) and withdrawal.get("id") and withdrawal.get("role") == "user"
            and withdrawal.get("source") in {"execution", "discussion"}
            and withdrawal.get("answers") in ({}, selection["userInput"]["answers"])):
        inputs.append(withdrawal)
    return [event for event in inputs if event.get("note") and _scope_only_note(task, event["note"])]


def _matches_report_id_correction(task, event):
    if logs._signature(event) != _CORRECTION_EVENT:
        return False
    ids = [line for line in event["note"].splitlines() if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", line)]
    execution = task.get("execution") or {}
    attempts = [execution.get("blockerRecheck"), *(execution.get("blockerRecheckHistory") or [])]
    candidates = [(a.get("rejection") or {}, a) for a in attempts if isinstance(a, dict)]
    candidates.extend((d, None) for d in [execution.get("recheckDiagnostics"), *(execution.get("recheckDiagnosticsHistory") or [])]
                      if isinstance(d, dict))
    for rejection, attempt in candidates:
        run = rejection.get("run") or {}
        basis = rejection.get("baseline") or {}
        old = basis.get("baseline_r4h_legacy_assessment") or {}
        source = [rejection.get("kind"), rejection.get("recorded_at"), rejection.get("summary"), run.get("runId"),
                  rejection.get("output_path"), old]
        if logs._signature(source) != _CORRECTION_REJECTION:
            continue
        if (rejection["kind"] != "report_invalid" or run.get("sessionSlot") != "blockerRecheck"
                or old.get("kind") != KIND or old.get("task_id") != task.get("id") or old.get("task_baseline") != START
                or old.get("input_manifest_digest") != MANIFEST or not _observations_match(old.get("observations"))
                or set(old.get("check_ids") or []) != set(CHECKS)
                or old.get("basis") != {k: basis.get(k) for k in logs.BASIS_KEYS}
                or any(event["context"].get(k) != basis.get(k) for k in ("worktree", "head", "code_digest"))):
            return False
        if attempt is not None:
            blockers = attempt.get("blockers") or []
            if (attempt.get("status") != "error" or attempt.get("error") != rejection["summary"]
                    or [r.get("id") for r in blockers] != ids):
                return False
            report = attempt.get("rejectedResult")
        else:
            # After six new rounds the report leaves the short attempt history.
            # The durable rejection identifies its exact, reviewed native output path above.
            if any(isinstance(a, dict) and (a.get("run") or {}).get("runId") == run["runId"] for a in attempts):
                return False
            path = Path(rejection["output_path"])
            try:
                if path.is_symlink() or path.resolve() != path or not path.is_file() or path.stat().st_size > 1024 * 1024:
                    return False
                report = json.loads(path.read_bytes())
            except (OSError, ValueError, RuntimeError):
                return False
            blockers = [{"id": value} for value in ids]
        if not isinstance(report, dict) or logs._signature(report) != _CORRECTION_REPORT:
            return False
        reported = [row["id"] for row in report["checks"]]
        missing, extra = set(ids) - set(reported), set(reported) - set(ids)
        if len(missing) != 1 or len(extra) != 1 or len(ids) != len(set(ids)) or len(ids) != len(reported):
            return False
        original_id, = missing
        if rejection["summary"] != "复核遗漏阻塞 ID：" + original_id:
            return False
        # Validate a copy only to prove which field was mistyped. No report is returned or adopted.
        corrected = [{**row, "id": original_id} if row["id"] in extra else row for row in report["checks"]]
        try:
            validate_recheck_result({**report, "checks": corrected}, blockers, expected_rule_contract_digest=CONTRACT)
        except ValueError:
            return False
        return True
    return False


def scope_requires_legacy_checks(task):
    plan = task.get("plan") or {}
    if plan.get("ruleContractDigest") != CONTRACT or not plan.get("approved"):
        return True
    try:
        saved = approved_plan.context(task)
        if (saved.get("status") != "approved_saved_body" or saved.get("sha256") != PLAN
                or task_rules.validate_binding(task) or task_rules.current_digest(task) != CONTRACT
                or (task.get("execution") or {}).get("attachments")):
            return True
        confirmed = datetime.fromisoformat(task["ruleContract"]["confirmed_at"])
        count = len(task.get("userInputHistory") or []) + len((task.get("discussion") or {}).get("messages") or []) + 1
        additions = [item for item in latest_user_inputs(task, limit=count)
                     if item.get("source") != "discussion" or datetime.fromisoformat(item["time"]) > confirmed]
        if not additions:
            return False
        unrelated = _unrelated_qa_inputs(task)
        return any(item not in unrelated and not _matches_report_id_correction(task, item) for item in additions)
    except (KeyError, OSError, ValueError, TypeError):
        return True


def automatic_recovery_policy(task):
    if scope_requires_legacy_checks(task):
        return None
    result = (task.get("execution") or {}).get("result") or {}
    rows = list(result.get("verification") or [])
    rows.extend(record.get("item") for record in result.get("verification_history") or [] if isinstance(record, dict))
    if {row["check_id"] for row in rows if _candidate(row)} == set(CHECKS):
        return "r4h-historical-v4-firstpass-v1"
    return None


def _required(task):
    return {(r["check_id"], r["scope"]): r for r in (task_rules.view(task) or {}).get("checks", [])
            if r.get("phase") == "implementation" and r.get("required")}


def _exact_rows(task, result):
    rows = result.get("verification") or []
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        return []
    required = _required(task)
    if len(required) != 7:
        return []
    selected = []
    seen = set()
    for row in rows:
        key = row.get("check_id"), row.get("scope")
        if key[0] in CHECKS:
            if not _candidate(row):
                return []
            selected.append(row)
        elif key in required:
            if row.get("status") != "passed" or row.get("command") != "python3 -B " + FEATURE + " --self-test":
                return []
        else:
            continue
        if key in seen or not isinstance(row.get("evidence"), str) or not row["evidence"].strip():
            return []
        seen.add(key)
    if len(selected) != 2 or not set(required) <= seen:
        return []
    return selected


def _receipts(task, result, root, basis, *, fresh):
    if not _exact_rows(task, result):
        return []
    required = _required(task)
    runs = {run["id"]: run for run in (task.get("knowledgeUsage") or {}).get("runs", [])}
    current = reviewed.current_context(task, root, basis) if fresh else None
    receipts = []
    for row in result["verification"]:
        key = row.get("check_id"), row.get("scope")
        if key not in required and not _candidate(row):
            continue
        recorded = row.get("verification_context") or {}
        run = runs.get(recorded.get("run_id")) or {}
        if (run.get("status") != "completed" or run.get("outputApplied") is not True
                or Path(run.get("cwd") or "/").resolve() != root):
            return []
        if fresh:
            expected = verification_results.context_for_check(current, row, binding=required.get(key))
            if verification_results.evidence_freshness(recorded, expected, require_run=True)["status"] != "current":
                return []
        receipts.append((key, logs._signature(row)))
    return sorted([list(key), signature] for key, signature in receipts)


_RUN = r"""
import contextlib, hashlib, io, json, runpy, sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root / 'Tools'))
data = json.load(sys.stdin)
failures = {}
with contextlib.redirect_stdout(io.StringIO()):
    for key, path in data['checks'].items():
        source = str(root / path)
        sys.argv = [source]
        try:
            runpy.run_path(source, run_name='__main__')
        except AssertionError as error:
            trace = error.__traceback__
            while trace.tb_next: trace = trace.tb_next
            if trace.tb_frame.f_code.co_filename != source: raise
            failures[key] = [trace.tb_frame.f_code.co_name, trace.tb_lineno, str(error)]
        else:
            raise ValueError('Expected original failure not reproduced')
    import verify_first_pass_difficulty as first
    import verify_normal_rank_v4 as v4
    lifecycle = first.read(first.A + 'ABTestMgr.Pawdoku.cs')
    platforms = ['TEST_FirstPass_DD_Event();' in first.preprocess_csharp(lifecycle, symbols)
                 for symbols in ({'UNITY_ANDROID'}, {'UNITY_IOS'}, {'UNITY_IOS', 'UNITY_EDITOR'}, set())]
    selector = v4.read('Assets/Scripts/MainGame/Data/LevelSelector.cs')
    target = v4.method(selector, 'internal static LegacySelectionDecisionTarget CaptureSimilarityDecisionTarget(')
    if data['feature']:
        source = str(root / data['feature'])
        sys.argv = [source, '--self-test']
        runpy.run_path(source, run_name='__main__')
print(json.dumps({'failures': failures, 'platforms': platforms, 'v4_projection': hashlib.sha256(target.encode()).hexdigest(),
                  'feature_pass': bool(data['feature'])}))
"""


def _observations_match(observed):
    expected = {key: list(value) for key, value in EXPECTED_FAILURES.items()}
    if not isinstance(observed, dict) or set(observed) != {"task_start", "current"}:
        return False
    for phase, row in observed.items():
        if (not isinstance(row, dict) or row.get("failures") != expected
                or row.get("platforms") != [True, False, False, False] or any(type(x) is not bool for x in row["platforms"])
                or row.get("feature_pass") is not (phase == "current")
                or not re.fullmatch(r"[0-9a-f]{64}", str(row.get("v4_projection") or ""))):
            return False
    return observed["current"]["v4_projection"] == observed["task_start"]["v4_projection"]


def _snapshot(root, destination=None, head=None):
    return reviewed.snapshot(root, _PATHS, start=START, delta=DELTA, destination=destination, head=head)


@lru_cache(maxsize=4)
def _observe(root, head, manifest):
    if manifest != MANIFEST:
        raise ValueError("Unreviewed input manifest")
    inputs = {phase: {"checks": {key: path for key, (_, path) in CHECKS.items()},
                      "feature": FEATURE if phase == "current" else ""} for phase in ("task_start", "current")}
    observed = reviewed.observe_snapshots(root, sorted(_PATHS), head, start=START, capture=_snapshot,
                                         manifest=MANIFEST, added_paths=_ADDED, program=_RUN, inputs=inputs)
    if not _observations_match(observed) or _snapshot(root, head=head)[0] != manifest:
        raise ValueError("Historical observation or cross-feature control changed")
    return observed


def classify(task, result, context, round_paths=()):
    try:
        if not any(_candidate(r) for r in result.get("verification") or []) or scope_requires_legacy_checks(task):
            return None
        basis = {key: str(context.get(key) or "") for key in logs.BASIS_KEYS}
        root = Path(basis["worktree"]).resolve()
        attempt = reviewed.implementation_basis(task, root)
        if (not task.get("id") or not attempt or root != Path(task["worktree"]["path"]).resolve()
                or not all(basis[k] for k in ("head", "code_digest", "plan_digest"))):
            return None
        receipts = _receipts(task, result, root, basis, fresh=True)
        if not receipts:
            return None
        manifest, _ = _snapshot(root, head=basis["head"])
        observed = _observe(root, basis["head"], manifest)
        checks = [r for r in result["verification"] if _candidate(r)]
        return {"kind": KIND, "task_id": task["id"], "basis": basis, "task_baseline": START,
                "implementation_basis": attempt, "receipts": receipts, "input_manifest_digest": manifest,
                "observations": observed, "check_ids": [r["check_id"] for r in checks],
                "checks": [{"check_id": r["check_id"], "scope": r["scope"], "command": r["command"],
                            "signature": logs._signature(r)} for r in checks], "evidence": [
                    "服务端在批准起点与当前候选逐项复现旧 V4/首通脚本的首个失败。V4 比较的方法全文未变，首通新用户入口仍仅 Android 开启、iOS 关闭。",
                    "按精确作用域绑定七项当前实施检查的已采纳回执；在隔离候选上完整重跑本轮 R4H 自检与错误反例，涵盖 V4/V5 优先级、锁定、双端入组及恢复接线。",
                    "两个旧脚本继续保留 failed，首错后的旧断言未据此判通过。独立 Review、双端设备与真实覆盖升级仍需执行。"]}
    except (KeyError, OSError, ValueError, TypeError, subprocess.SubprocessError):
        return None


def matches(check, assessment, context):
    return bool(_candidate(check) and isinstance(assessment, dict) and assessment.get("kind") == KIND
                and assessment.get("input_manifest_digest") == MANIFEST and _observations_match(assessment.get("observations"))
                and logs.matches(check, {**assessment, "kind": logs.KIND}, context))


def current_task_matches(task, assessment):
    try:
        root = Path(task["worktree"]["path"]).resolve()
        attempt = reviewed.implementation_basis(task, root)
        receipts = _receipts(task, task["execution"]["result"], root, assessment["basis"], fresh=False)
        return bool(task["id"] == assessment["task_id"] and attempt and attempt == assessment.get("implementation_basis")
                    and receipts and receipts == assessment.get("receipts"))
    except (KeyError, TypeError, ValueError, OSError):
        return False


def current_inputs_match(assessment, root):
    try:
        root = Path(root).resolve()
        return bool(assessment.get("kind") == KIND and assessment.get("input_manifest_digest") == MANIFEST
                    and assessment["basis"]["worktree"] == str(root) and _observations_match(assessment.get("observations"))
                    and _snapshot(root, head=assessment["basis"]["head"])[0] == MANIFEST)
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        return False
