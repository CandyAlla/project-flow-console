"""Exercise independent Skill and R4H decisions through the normal execution request."""
import copy
import unittest
from unittest import mock

import baseline_r4h_legacy_checks as baseline
import test_recovery_choices_flow as flow
from test_r4h_legacy_checks import fixture


class R4HSkillScopeTests(unittest.TestCase):
    def setUp(self):
        self.flow = flow.RecoveryChoicesFlowTests(methodName="runTest")
        self.flow.setUp()
        self.addCleanup(self.flow.doCleanups)
        self.addCleanup(self.flow.tearDown)
        self.task_id = self.flow.seed()
        source, self.failed, passed = fixture()
        skill = {"check_id": "CHK-R4H-SKILL-HEALTH", "scope": "共享Skill元数据、工具入口链接及生成缓存的严格检查。",
                 "check": "Skill", "status": "failed", "result": "exit 1", "evidence": "18 warnings",
                 "command": "python3 -B Doc/Skills/skill-health-check/scripts/check_skill_health.py --project-root . --strict",
                 "supersedes": []}
        with flow.server.mutate_task(self.task_id) as task:
            task["ruleContract"] = source["ruleContract"]
            task["ruleContract"]["confirmed_at"] = "2026-01-01T00:00:00+00:00"
            task["plan"].update(approved=True, ruleContractDigest=source["plan"]["ruleContractDigest"], markdown="# Approved R4H")
            task["plan"]["result"]["markdown"] = task["plan"]["markdown"]
            task["execution"]["result"]["verification"] = [*self.failed, *passed, skill]
            self.choice = {"check_id": skill["check_id"], "scope": skill["scope"], "count": 18, "warnings_sha256": "a" * 64}
            self.plan = baseline.approved_plan.context(task)["sha256"]
        for name, value in (("PLAN", self.plan), ("CONTRACT", source["plan"]["ruleContractDigest"])):
            patch = mock.patch.object(baseline, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def submit(self, note):
        handle = self.flow.post(self.task_id, {"recoveryChoice": {**self.flow.choice(self.task_id, "scope_check"),
                               "acceptSkillWarnings": self.choice}, "feedback": note})
        handle.send_error_json.assert_not_called()
        return flow.server.TASKS[self.task_id]

    def test_bound_warning_choice_and_pure_withdrawal_preserve_the_two_legacy_rows(self):
        original = flow.server.TASKS[self.task_id]
        policy = baseline.automatic_recovery_policy(original)
        self.assertTrue(policy)
        copy_before = copy.deepcopy(original["execution"]["result"]["verification"])
        accepted = self.submit("接受这 18 条历史 Skill 告警，不阻塞本次实施。")
        self.assertTrue(baseline.baseline_skill_checks.bound_warning_decision(accepted))
        self.assertFalse(baseline.scope_requires_legacy_checks(accepted))
        self.assertEqual(baseline.automatic_recovery_policy(accepted), policy)
        withdrawn = self.submit("暂不接受这批历史告警，请先治理。")
        self.assertIsNone(baseline.baseline_skill_checks.bound_warning_decision(withdrawn))
        self.assertTrue(baseline.baseline_skill_checks.bound_warning_decision(withdrawn, include_withdrawn=True))
        self.assertFalse(baseline.scope_requires_legacy_checks(withdrawn))
        self.assertEqual(baseline.automatic_recovery_policy(withdrawn), policy)
        self.assertEqual(copy_before, withdrawn["execution"]["result"]["verification"])
        flow.server.blocker_recovery.record_user_input(withdrawn, source="execution", note="请重新核实首通。")
        self.assertTrue(baseline.scope_requires_legacy_checks(withdrawn))

    def test_unbound_note_extra_requirement_and_unverified_decision_invalidate_legacy_scope(self):
        original = flow.server.TASKS[self.task_id]
        plain = copy.deepcopy(original)
        flow.server.blocker_recovery.record_user_input(plain, source="execution", note="接受这批 Skill 告警。")
        self.assertTrue(baseline.scope_requires_legacy_checks(plain))
        accepted = self.submit("同意。")
        self.assertFalse(baseline.scope_requires_legacy_checks(accepted))
        for change in ({"user_input_id": "other"}, {"check_id": "CHK-R4H-LEGACY-V4"}, {"scope": "unknown"},
                       {"plan_sha256": "new"}, {"count": 500}, {"warnings_sha256": "invalid"}):
            with self.subTest(change=change):
                task = copy.deepcopy(accepted)
                task["execution"]["skillWarningScopeChoice"]["skillWarningDecision"].update(change)
                self.assertTrue(baseline.scope_requires_legacy_checks(task))
        with mock.patch.dict(accepted["execution"], attachments=[{"id": "new-image"}]):
            self.assertTrue(baseline.scope_requires_legacy_checks(accepted))
        for note in ("接受，但首通也要在 iOS 开启。", "同意 Skill 告警；V4 的十一行改为当前验收。",
                     "接受原有告警，改成 Android 全量。", "同意，锁定关卡重新抽题。"):
            with self.subTest(note=note):
                task = self.submit(note)
                self.assertTrue(baseline.scope_requires_legacy_checks(task))
                self.assertIsNone(baseline.automatic_recovery_policy(task))

    def test_acceptance_can_restate_existing_review_commit_and_upgrade_sequence(self):
        note = "本次接受这18条旧警告，保留记录，让总监继续处理R4H，独立审查通过后按原流程提交，再做双端真机和升级验收。"
        with flow.server.mutate_task(self.task_id) as task:
            task.update(title="101～150 关的 R4H 渐进解锁", acceptanceMode="device_after_commit",
                        acceptancePlatforms=["android", "ios"])
            task["execution"]["result"]["manual_cases"] = [{
                "case_id": "upgrade", "title": "旧包覆盖升级与存档保持", "required": True,
                "precondition": "准备真实旧包、候选包及旧档，记录版本和源码身份。",
                "steps": ["保留数据直接跳版本升级。", "再从中间版本连续升级，退出并冷启动。"],
                "expected": "原题、盘面和进度保持，旧存档正常恢复。", "failure_signals": ["丢失进度即失败。"],
            }]
        accepted = self.submit(note)
        self.assertEqual(accepted["execution"]["skillWarningScopeChoice"]["userInput"]["note"], note)
        self.assertTrue(baseline.baseline_skill_checks.bound_warning_decision(accepted))
        self.assertFalse(baseline.scope_requires_legacy_checks(accepted))
        for field, value in (("acceptancePlatforms", ["ios"]), ("acceptanceMode", "manual_before_commit")):
            with self.subTest(field=field), mock.patch.dict(accepted, {field: value}):
                self.assertTrue(baseline.scope_requires_legacy_checks(accepted))
        with mock.patch.dict(accepted["execution"], flowMode="fast"):
            self.assertTrue(baseline.scope_requires_legacy_checks(accepted))
        with mock.patch.dict(accepted["execution"]["result"], manual_cases=[]):
            self.assertTrue(baseline.scope_requires_legacy_checks(accepted))
        for changed in (note.replace("处理R4H", "处理V4"), note.replace("双端", "仅iOS"),
                        note.replace("提交，再做双端", "先做双端").replace("升级验收。", "升级验收后提交。"),
                        note.replace("独立审查通过后", "跳过独立审查后"), note + "首通也在 iOS 开启。"):
            with self.subTest(changed=changed):
                self.assertTrue(baseline.scope_requires_legacy_checks(self.submit(changed)))
