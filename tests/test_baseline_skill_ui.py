from __future__ import annotations

import unittest

import test_baseline_log_ui as log_ui
import test_blocker_recovery_ui as recovery_ui


@unittest.skipUnless(recovery_ui.NODE_BIN, "Node.js required")
class BaselineSkillUiTests(unittest.TestCase):
    evaluate = log_ui.BaselineLogUiTests.evaluate
    task = log_ui.BaselineLogUiTests.task
    baseline_task = log_ui.BaselineLogUiTests.baseline_task

    @classmethod
    def setUpClass(cls):
        log_ui.BaselineLogUiTests.setUpClass()
        cls.functions = log_ui.BaselineLogUiTests.functions

    def skill_task(self):
        task = self.baseline_task("verify")
        task["execution"]["baselineSkillAssessment"] = {
            "kind": "unrelated_skill_health_baseline", "check_ids": ["skills"], "verification_indexes": [2],
            "errors": ["[WARN] cursor: old <entry>"],
            "affected_paths": [".cursor/skills/old"],
            "evidence": ["当前和 HEAD 严格检查均为 0 errors、18 warnings"],
        }
        task["execution"]["result"]["verification"].append({
            "check_id": "skills", "check": "技能严格检查", "status": "failed", "result": "严格检查退出 1",
        })
        log_ui.project_check_routes(task, [0, 2])
        return task

    def test_two_baselines_are_visible_without_hiding_real_failure(self):
        for view in ("renderExecute()", "renderVerification()"):
            result = self.evaluate(
                f"(() => {{ const before = JSON.stringify(task); const html = {view}; return {{html, unchanged: before === JSON.stringify(task), requests}}; }})()",
                self.skill_task(),
            )
            self.assertIn("历史日志维护问题，不阻塞本任务", result["html"])
            self.assertIn("历史技能维护问题，不阻塞本任务", result["html"])
            self.assertIn("old &lt;entry&gt;", result["html"])
            self.assertTrue(result["unchanged"])
            self.assertEqual(result["requests"], [])
        html = self.evaluate("renderVerification()", self.skill_task())
        self.assertIn("严格检查退出 1 · failed", html)
        self.assertIn("待修正 · failed", html)
        self.assertEqual(html.count("当前处理：提示，不阻塞本任务；原失败记录保留。"), 2)
        self.assertRegex(html, r'<button[^>]*id="approveVerification"[^>]*disabled')

    def test_skill_only_is_separate_maintenance_and_does_not_claim_log_pass(self):
        task = self.skill_task()
        del task["execution"]["baselineLogAssessment"]
        log_ui.project_check_routes(task, [2])
        html = self.evaluate("renderVerification()", task)
        self.assertIn("历史技能维护问题，不阻塞本任务", html)
        self.assertIn("严格检查的失败记录保留", html)
        self.assertNotIn("本任务日志已校验", html)
        self.assertEqual(html.count("当前处理：提示，不阻塞本任务；原失败记录保留。"), 1)

    def test_unknown_skill_assessment_cannot_override_current_blocking_route(self):
        task = self.skill_task()
        del task["execution"]["baselineLogAssessment"]
        task["execution"]["baselineSkillAssessment"]["kind"] = "model_claim"
        log_ui.project_check_routes(task, [])
        html = self.evaluate("renderVerification()", task)
        self.assertNotIn("历史技能维护问题", html)
        self.assertNotIn("当前处理：提示，不阻塞本任务", html)
        self.assertIn("严格检查退出 1 · failed", html)

    def test_same_id_new_scope_or_evidence_is_not_marked_exempt(self):
        task = self.skill_task()
        del task["execution"]["baselineLogAssessment"]
        task["execution"]["result"]["verification"].append({
            "check_id": "skills", "check": "同 ID 的新失败", "scope": "changed", "status": "failed", "result": "新错误",
        })
        log_ui.project_check_routes(task, [2])
        html = self.evaluate("renderVerification()", task)
        self.assertEqual(html.count("当前处理：提示，不阻塞本任务；原失败记录保留。"), 1)
        self.assertIn("新错误 · failed", html)


if __name__ == "__main__":
    unittest.main()
