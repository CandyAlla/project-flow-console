"""The two historical failures must remain distinct from the seven approved R4H obligations."""
import copy
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import baseline_r4h_legacy_checks as baseline
import check_results
import task_rules
from test_recheck_evidence_partition import approved_task


LEGACY = {
    "CHK-R4H-LEGACY-V4": ("旧V4检查器的原始断言及任务起点失败对照。", "Tools/verify_normal_rank_v4.py"),
    "CHK-R4H-LEGACY-FIRSTPASS": ("旧首通检查器的平台入组断言及任务起点失败对照。", "Tools/verify_first_pass_difficulty.py"),
}
IMPLEMENTATION = [
    ("CHK-R4H-PROB-TABLE", "独立核对101～110、111～120、121～130、131～140、141～150五个普通关区间的R2、R3、R4N、R4H概率，并核对四项之和与需求一致。"),
    ("CHK-R4H-FLOW", "核对普通关策略、101～150与151+边界、特殊关排除、已锁定题目、重试和续局行为。"),
    ("CHK-R4H-AB", "核对实验Key、入组条件、平台宏、50/50分组、曝光标签、历史分组和Debug展示名称。"),
    ("CHK-R4H-LOGIC-SOURCE", "对概率策略和调用链做独立源码复核，并用代表性错误配置检查校验是否能拦截。"),
    ("CHK-R4H-CHECKER", "核对新五段概率的唯一配置来源、检查器、消费者、平台分支和代表性错误输入拦截能力，确认旧V4检查器不会把旧11行表误当成本需求通过。"),
    ("CHK-R4H-FLOW", "核对普通关策略、首次进入100关分组、101～150五段边界、151+边界、历史用户排除、特殊关排除、已锁定题目、重试和续局行为。"),
    ("CHK-R4H-AB", "核对双端实验Key、两条需求标签、入组条件、平台宏、50/50分组、曝光标签、历史分组和Debug展示名称。"),
]
BUSINESS_COMMAND = "python3 -B Tools/verify_r4h_progressive_unlock.py --self-test"


def fixture():
    task = approved_task([{"check_id": k, "scope": s, "phase": "implementation"} for k, s in IMPLEMENTATION])
    failures = [{"check_id": k, "scope": s, "status": "failed", "check": k, "command": "python3 -B " + tool,
                 "evidence": "Native run exited 1 at the original source assertion", "result": "failed", "supersedes": []}
                for k, (s, tool) in LEGACY.items()]
    supporting = [{"check_id": k, "scope": s, "status": "passed", "check": k, "command": BUSINESS_COMMAND,
                   "evidence": "Current independent self-test completed", "result": "passed", "supersedes": []}
                  for k, s in IMPLEMENTATION]
    return task, failures, supporting


def observations():
    old = {"failures": {"CHK-R4H-LEGACY-V4": ["check_legacy_and_wiring", 89,
                      "internal static LegacySelectionDecisionTarget CaptureSimilarityDecisionTarget("],
                       "CHK-R4H-LEGACY-FIRSTPASS": ["contracts", 46, ""]},
           "platforms": [True, False, False, False], "v4_projection": "a" * 64, "feature_pass": False}
    return {"task_start": copy.deepcopy(old), "current": {**copy.deepcopy(old), "feature_pass": True}}


class R4HHistoricalCheckTests(unittest.TestCase):
    def test_failed_legacy_identification_requires_the_full_scope_and_exact_command(self):
        _, failed, _ = fixture()
        for index, row in enumerate(failed):
            self.assertTrue(baseline._candidate(row))
            for change in ({"scope": row["scope"] + " "}, {"scope": failed[1 - index]["scope"]},
                           {"check_id": "other-check"}, {"status": "passed"}, {"status": "skipped"},
                           {"command": failed[1 - index]["command"]}, {"command": row["command"] + " || true"},
                           {"command": row["command"] + " --self-test"}, {"spec": {"kind": "other"}}):
                with self.subTest(check=row["check_id"], change=change):
                    self.assertFalse(baseline._candidate({**row, **change}))

    def test_seven_unique_approved_pairs_must_each_have_their_own_scoped_result(self):
        task, failed, passed = fixture()
        result = {"verification": [*failed, *passed]}
        self.assertCountEqual(baseline._exact_rows(task, result), failed)
        for index, receipt in enumerate(passed):
            other = passed[:index] + passed[index + 1:]
            duplicate_id = next((r for r in other if r["check_id"] == receipt["check_id"]), None)
            replacements = [[], [dict(receipt, status="failed")], [dict(receipt, scope=receipt["scope"] + " ")],
                            [dict(receipt, evidence="   ")], [receipt, copy.deepcopy(receipt)]]
            if duplicate_id:
                replacements.append([copy.deepcopy(duplicate_id)])
            for rows in replacements:
                with self.subTest(omitted=(receipt["check_id"], receipt["scope"]), substitute=rows):
                    self.assertFalse(baseline._exact_rows(task, {"verification": [*failed, *other, *rows]}))
        for index in range(len(failed)):
            self.assertFalse(baseline._exact_rows(task, {"verification": [failed[index], *passed]}))

    def test_same_legacy_behavior_and_first_failures_must_hold_on_both_candidates(self):
        positive = observations()
        self.assertTrue(baseline._observations_match(positive))
        for side in ("task_start", "current"):
            for check_id in LEGACY:
                for field, replacement in enumerate(("other_function", 1000, "different first error")):
                    with self.subTest(side=side, check_id=check_id, field=field):
                        candidate = copy.deepcopy(positive)
                        candidate[side]["failures"][check_id][field] = replacement
                        self.assertFalse(baseline._observations_match(candidate))
            for index in range(4):
                with self.subTest(side=side, platform=index):
                    candidate = copy.deepcopy(positive)
                    candidate[side]["platforms"][index] = not candidate[side]["platforms"][index]
                    self.assertFalse(baseline._observations_match(candidate))
        for side in ("task_start", "current"):
            candidate = copy.deepcopy(positive)
            candidate[side]["v4_projection"] = "b" * 64
            self.assertFalse(baseline._observations_match(candidate))
        negative = copy.deepcopy(positive)
        negative["current"]["feature_pass"] = False
        self.assertFalse(baseline._observations_match(negative))

    def test_classification_uses_applied_current_receipts_and_preserves_unrelated_failures(self):
        task, failed, passed = fixture()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            plan_path = "Doc/plans/active/progressive-unlock.md"
            task["plan"]["finalPath"] = str(root / plan_path)
            task["worktree"] = {"path": str(root)}
            basis = {"worktree": str(root), "head": baseline.START, "code_digest": "tree", "plan_digest": "plan",
                     "attachment_digest": "materials"}
            current = {"worktree": str(root), "source_revision": "source", "plan_revision": "plan",
                       "rule_contract_digest": task_rules.current_digest(task)}
            for index, row in enumerate(failed + passed):
                row["verification_context"] = {**current, "run_id": f"run-{index}"}
            task["knowledgeUsage"] = {"runs": [{"id": r["verification_context"]["run_id"], "cwd": str(root),
                                    "status": "completed", "outputApplied": True} for r in failed + passed]}
            additional = {"check_id": "CHK-R4H-ENTRY", "scope": "工具入口审计", "check": "entrypoint", "command": "python3 audit.py",
                          "evidence": "Observed an additional failure", "result": "failed", "status": "failed", "supersedes": []}
            result = {"verification": [*failed, *passed, additional]}
            task["execution"] = {"result": result, "implementationAttempt": {"id": "impl", "finishedAt": "recorded",
                                 "beforeSnapshot": {plan_path: "approved"}, "afterSnapshot": {}, "worktree": str(root)}}
            original = copy.deepcopy(result)
            with (mock.patch.object(baseline, "scope_requires_legacy_checks", return_value=False),
                  mock.patch.object(baseline.reviewed, "current_context", return_value=current),
                  mock.patch.object(baseline, "_snapshot", return_value=(baseline.MANIFEST, [])),
                  mock.patch.object(baseline, "_observe", return_value=observations()) as observed):
                assessment = baseline.classify(task, result, basis)
                self.assertIsNotNone(assessment)
                observed.assert_called_once_with(root, basis["head"], baseline.MANIFEST)
                self.assertTrue(baseline.current_inputs_match(assessment, root))
                self.assertTrue(baseline.current_task_matches(task, assessment))
                self.assertEqual(len(assessment["receipts"]), 9)
                for index in range(9):
                    run = task["knowledgeUsage"]["runs"][index]
                    for change in ({"outputApplied": False}, {"status": "running"}, {"cwd": str(root / "another")}):
                        with self.subTest(row=index, change=change), mock.patch.dict(run, change):
                            self.assertIsNone(baseline.classify(task, result, basis))
                            self.assertFalse(baseline.current_task_matches(task, assessment))
                for field in ("rule_contract_digest", "plan_revision", "worktree", "run_id", "source_revision"):
                    with self.subTest(context=field), mock.patch.dict(passed[-1]["verification_context"], {field: "different"}):
                        self.assertIsNone(baseline.classify(task, result, basis))
                        self.assertFalse(baseline.current_task_matches(task, assessment))
                with mock.patch.dict(task["execution"], taskUnattributedChangedFiles=["someone-elses.cs"]):
                    self.assertIsNone(baseline.classify(task, result, basis))
                    self.assertFalse(baseline.current_task_matches(task, assessment))
            projection = check_results.build(task, result, basis, assessments=[assessment], verification_context=current)
            rows = {(r["check_id"], r["scope"]): (r["status"], r["route"]) for r in projection["items"]}
            for row in failed:
                self.assertEqual(rows[row["check_id"], row["scope"]], ("failed", "notice"))
                self.assertFalse(baseline.matches({**row, "evidence": "new failure"}, assessment, basis))
                for key in basis:
                    self.assertFalse(baseline.matches(row, assessment, {**basis, key: "changed"}))
            self.assertEqual(rows[additional["check_id"], additional["scope"]], ("failed", "blocking"))
            self.assertEqual(result, original)
            with mock.patch.object(baseline, "_snapshot", return_value=("changed manifest", [])):
                self.assertFalse(baseline.current_inputs_match(assessment, root))
