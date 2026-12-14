import copy
import unittest

import recovery_inputs


class RecoveryInputsTests(unittest.TestCase):
    def task(self):
        issue = {"id": "external-log", "status": "open", "finding": "缺后台导出记录",
                 "evidence": [], "next_action": "提供当前实验的后台日志"}
        return {"id": "task", "execution": {"recovery": {"issues": [copy.deepcopy(issue)]},
            "automaticRecovery": {}, "blockerRecheck": {"status": "complete",
                "result": {"checks": [copy.deepcopy(issue)]},
                "reportedResult": {"checks": [copy.deepcopy(issue)]}}}}

    def context(self):
        return {"worktree": "/repo", "head": "one", "code_digest": "one",
                "plan_digest": "plan", "attachment_digest": "attachment",
                "rule_contract_digest": "rules"}

    def test_operation_only_notes_and_recovery_choices_are_not_evidence(self):
        task = self.task()
        task["userInputHistory"] = [
            {"role": "user", "note": "请继续。", "answers": {"recovery_choice": "按建议修复并继续"}},
            {"role": "operator", "note": "维护者按既有授权选择"}]
        self.assertEqual(recovery_inputs.meaningful_user_inputs(task), [])
        task["userInputHistory"].append({"role": "user", "note": "iOS 只覆盖新安装玩家，继续"})
        self.assertEqual(recovery_inputs.meaningful_user_inputs(task)[0]["note"], "iOS 只覆盖新安装玩家，继续")

    def test_duplicate_evidence_or_reordering_does_not_wake(self):
        task = self.task()
        one = {"role": "user", "note": "日志在 /tmp/logs", "time": "2026-12-11T01:00:00Z"}
        task["userInputHistory"] = [one]
        before = recovery_inputs.meaningful_user_inputs(task)
        task["userInputHistory"].append({**one, "time": "2026-12-11T02:00:00Z"})
        self.assertEqual(recovery_inputs.meaningful_user_inputs(task), before)

    def test_only_external_wait_ignores_unrelated_code_but_observes_real_inputs(self):
        task, context = self.task(), self.context()
        task["execution"]["automaticRecovery"]["externalWaitBasis"] = recovery_inputs.external_wait_snapshot(task, context)
        self.assertTrue(recovery_inputs.should_hold_external(task, {**context, "head": "other", "code_digest": "other"}, "继续"))
        self.assertFalse(recovery_inputs.should_hold_external(task, context, force=True))
        self.assertFalse(recovery_inputs.should_hold_external(task, {**context, "attachment_digest": "new"}))
        self.assertFalse(recovery_inputs.should_hold_external(task, {**context, "rule_contract_digest": "new"}))
        task["userInputHistory"] = [{"role": "user", "note": "当前实验只适用 iOS"}]
        self.assertFalse(recovery_inputs.should_hold_external(task, context))

    def test_mixed_local_work_rejected_local_closure_and_review_never_freeze(self):
        for variant in ("actionable", "local_check", "review", "rejected_closure", "unknown"):
            with self.subTest(variant=variant):
                task = self.task()
                execution = task["execution"]
                if variant == "actionable":
                    execution["recovery"]["issues"].append({"id": "local", "status": "actionable"})
                elif variant == "local_check":
                    execution["checkResults"] = {"items": [{"route": "blocking", "next_step": "refresh_evidence",
                        "binding": {"executor": "local_check"}, "recovery_issue_id": "external-log"}]}
                elif variant == "review":
                    execution["review"] = {"verdict": "needs_fix", "findings": ["pending"]}
                elif variant == "unknown":
                    execution["blockerRecheck"]["status"] = "error"
                else:
                    execution["blockerRecheck"]["reportedResult"]["checks"][0]["status"] = "resolved"
                self.assertEqual(recovery_inputs.pure_external_issues(execution), [])


if __name__ == "__main__":
    unittest.main()
