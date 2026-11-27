import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import baseline_ic50_checks as adapter


class IC50CheckTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            {"check_id": "CK-IC50-BASELINE-CAP101", "scope": "固定任务起点上CAP101完整历史检查器的实际基线结果。",
             "status": "failed", "command": "python3 -B Tools/verify_ios_inter_cap101.py"},
            {"check_id": "CK-IC50-BASELINE-UNIT", "scope": "固定任务起点上UNIT完整历史检查器的实际基线结果。",
             "status": "failed", "command": "python3 -B Tools/verify_ios_inter_cap_unit.py"}]
        self.ctx = dict(worktree="/work", head="head", code_digest="code", plan_digest="plan", attachment_digest="")
        self.observed = {
            "task_start": {"unit": ["precedence", 259, "iOS finalized policies changed"],
                           "cap101": ["debug_group_reading", 187, "TryGetGroup"]},
            "current": ["values", "cohort", "integration", "compatibility"]}

    def test_historical_rows_only_match_whole_pair_and_have_no_required_binding(self):
        self.assertEqual(len(adapter._rows({}, {"verification": self.rows})), 2)
        for rows in [self.rows[:1], [*self.rows, self.rows[1]], [self.rows[0], self.rows[0]],
                     [self.rows[0], {**self.rows[1], "command": "python3 -B Tools/current_script.py"}],
                     [self.rows[0], {**self.rows[1], "status": "passed"}],
                     [self.rows[0], {**self.rows[1], "scope": "current working tree"}]]:
            with self.subTest(rows=rows):
                self.assertEqual(adapter._rows({}, {"verification": rows}), [])
        with patch.object(adapter.task_rules, "check_binding", return_value={"required": True}):
            self.assertEqual(adapter._rows({}, {"verification": self.rows}), [])

    def test_saved_result_requires_exact_observations_and_current_basis(self):
        assessment = {"kind": adapter.KIND, "basis": self.ctx, "task_baseline": adapter.START,
                      "input_manifest_digest": adapter.MANIFEST, "observations": self.observed,
                      "checks": adapter._rows({}, {"verification": self.rows})}
        self.assertTrue(adapter.matches(self.rows[0], assessment, self.ctx))
        for updates in [{"task_baseline": "new"}, {"input_manifest_digest": "changed"},
                        {"observations": {**self.observed, "current": ["values", "cohort"]}},
                        {"observations": {**self.observed, "task_start": {"unit": ["later", 260, "new"]}}}]:
            self.assertFalse(adapter.matches(self.rows[0], {**assessment, **updates}, self.ctx))
        self.assertFalse(adapter.matches(self.rows[0], assessment, {**self.ctx, "plan_digest": "changed"}))

    def test_changed_manifest_never_launches_candidate_code(self):
        with patch.object(adapter.reviewed, "observe_snapshots") as run:
            with self.assertRaises(ValueError):
                adapter._observe(Path("/untrusted"), "abc", "different-input-files")
            run.assert_not_called()

    def test_different_first_failure_or_incomplete_candidate_run_cannot_be_recorded(self):
        for results in [
                {**self.observed, "current": ["values", "integration"]},
                {**self.observed, "task_start": {**self.observed["task_start"], "unit": ["precedence", 270, "different"]}}]:
            with self.subTest(results=results), patch.object(adapter.reviewed, "observe_snapshots", return_value=results):
                with self.assertRaises(ValueError):
                    adapter._observe(Path("/fixture"), "abc", adapter.MANIFEST)
        # Re-reading the manifest after the child exits catches changes during the observation.
        with patch.object(adapter.reviewed, "observe_snapshots", return_value=self.observed), \
                patch.object(adapter, "_snapshot", return_value=("changed-while-running", [])):
            with self.assertRaises(ValueError):
                adapter._observe(Path("/fixture"), "abc", adapter.MANIFEST)

    def original_case(self):
        return {"title": "V5 升级与异常", "priority": "P0", "required": True,
                "precondition": "iOS隔离旧安装与存档样本，覆盖已有1.20.0/2.1.0版本的跳版本或连续升级；另准备缺组、坏组及不可读取首值记录样本。",
                "steps": ["旧包保留进度、残局、分组及首值摘要后覆盖安装候选包。",
                          "启动、继续游戏并冷启动，比较升级前后状态和广告行为。",
                          "核对缺组、坏组、读写失败样本不补资格、不改写异常原文。",
                          "若有问题用户包样本，验证其再次升级恢复；无法构造的异常或缺包明确保留未验。"],
                "expected": "旧安装不补入新实验、不报新标签；原进度与残局可继续，旧首值保持；不可用记录沿原规则，不修复或覆盖原文。",
                "log_filters": ["experiment=INTERCAP50", "[InterCapUnit]", "[AdsMgr][Cap]"],
                "expected_logs": ["旧安装无新实验enroll曝光；缺组时interCap50Group=0；目标新表不接管，原游戏和广告路径继续。"],
                "failure_signals": ["升级补组或补曝光", "坏记录被覆盖", "进度或残局改变", "游戏无法继续"],
                "rule_ids": ["REQ-IC50-01", "REQ-IC50-04", "PAW-VERIFY-01"]}

    def test_upgrade_paths_append_only_and_invalidate_stale_acceptance(self):
        with tempfile.TemporaryDirectory() as repo:
            rule = Path(repo) / adapter.RULE
            rule.parent.mkdir(parents=True)
            rule.write_text("对每个兼容区间审查直接跳版本升级；中间版实际启动、读写后再升级")
            cases = [self.original_case()]
            risk = {"check_id": "CK-IC50-UPGRADE-RISK", "scope": "固定任务起点至当前Worktree的存档契约风险扫描。",
                    "status": "failed", "command": "python3 -B Tools/check_save_upgrade_risks.py --base " + adapter.START + " --json"}
            task = {"directorRequirementId": "abc", "stage": "execute", "worktree": {"path": repo},
                    "verification": {"checks": [True], "revision": 7}, "execution": {"result": {"manual_cases": cases, "verification": [risk]}}}
            with patch.object(adapter, "scope_requires_legacy_checks", return_value=False), \
                    patch.object(adapter.reviewed, "git_bytes", return_value=rule.read_bytes()):
                self.assertTrue(adapter.save_upgrade_checks.missing_required_upgrade_case(task))
                changed_case = copy.deepcopy(task)
                changed_case["execution"]["result"]["manual_cases"][0]["steps"] = ["补充其他要求"]
                self.assertFalse(adapter.supplement_upgrade_cases(changed_case))
                for overrides in [{"verification": {"approved": True}}, {"deviceAcceptance": {"runs": [{}]}},
                                  {"git": {"committed": True}}, {"stage": "verify"}]:
                    self.assertFalse(adapter.supplement_upgrade_cases({**task, **overrides}))
                self.assertTrue(adapter.supplement_upgrade_cases(task))
                self.assertFalse(adapter.supplement_upgrade_cases(task))
                self.assertEqual(task["execution"]["result"]["manual_cases"][0], self.original_case())
                self.assertFalse(adapter.save_upgrade_checks.missing_required_upgrade_case(task))
                self.assertEqual(task["verification"], {"checks": [True, False], "revision": 8})
                self.assertEqual(task["execution"]["result"]["verification"], [risk])
