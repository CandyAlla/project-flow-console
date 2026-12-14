"""Explicit partial repair uses real execution gates and retains external gaps."""
import copy
import unittest
from unittest import mock

import local_repair_dispatch as dispatch
import test_recovery_choices_flow as fixture

server = fixture.server


class LocalRepairDispatchTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.RecoveryChoicesFlowTests(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.addCleanup(self.fixture.tearDown)

    @staticmethod
    def issue(identity, status, action):
        return {"id": identity, "status": status, "finding": "A current independently classified problem",
                "evidence": ["feature.cs:1 and failure injection"], "next_action": action}

    def seed(self, *, stopped=True):
        identity = self.fixture.seed()
        task = server.TASKS[identity]
        execution = task["execution"]
        items = [self.issue("sdk-receipt", "open", "用户提供数据平台收件能力决定。"),
                 self.issue("owner", "actionable", "系统自动应用已经核对的补丁。"),
                 self.issue("fixture", "actionable", "系统自动补齐旧检查的表达式解析支持。"),
                 self.issue("exception", "actionable", "系统自动修复SDK异常后的盲目重发。"),
                 self.issue("review-gap", "actionable", "安排独立审查。")]
        result = {"can_continue": False, "summary": "Local repairs and one external dependency", "checks": items}
        basis = server.execution_recheck_context(task, server.git_status(self.fixture.repo))
        execution["blockerRecheck"] = {"status": "complete", "baseline": basis,
            "blockers": [{"id": item["id"], "finding": item["finding"]} for item in items],
            "result": copy.deepcopy(result), "reportedResult": copy.deepcopy(result),
            "run": {"sessionSlot": "blockerRecheck", "runId": "classification", "finishedAt": "now"},
            "acceptedResultFingerprint": server.execution_result_fingerprint(task)}
        execution["recovery"] = server.blocker_recovery.recovery_state(items)
        execution["recheckBlockers"] = True
        if stopped:
            execution.update(status="interrupted", phase="stopping", cancelledFromPhase="review")
            execution["automaticRecovery"] = {"generation": "cancelled-evidence-generation", "status": "paused", "enabled": False}
            execution["evidenceReviewRuns"] = [{"status": "interrupted", "candidate": {"context": copy.deepcopy(basis)},
                "taskId": identity, "generation": "cancelled-evidence-generation",
                "resultFingerprint": execution["blockerRecheck"]["acceptedResultFingerprint"]}]
        return identity

    def test_canceled_evidence_review_offers_audited_local_repair_and_reaches_real_writer(self):
        identity = self.seed()
        task = server.TASKS[identity]
        before = copy.deepcopy(task)
        choice = self.fixture.choice(identity, "repair_local")
        response = self.fixture.post(identity, {"recoveryChoice": choice, "feedback": "修复三项本地问题，保留收件决定。"})
        response.send_error_json.assert_not_called()
        execution = task["execution"]
        self.assertEqual([i["id"] for i in execution["localRepairDispatch"]["issues"]], ["owner", "fixture", "exception"])
        self.assertFalse(execution["recheckBlockers"])
        self.assertEqual(execution["phase"], "implementation")
        self.assertEqual(execution["blockerRecheckHistory"][-1], before["execution"]["blockerRecheck"])
        self.assertEqual(execution["lastRecoveryChoice"]["id"], "repair_local")
        self.fixture.assert_failed_and_unapproved(identity, before)
        payload = self.fixture.quick_result()
        payload.update(outcome="completed", issues=[self.issue("sdk-receipt", "resolved", "Claimed done")])
        with mock.patch.object(server, "run_tracked_implementation", return_value=(payload, None,
                server.worktree_change_snapshot(self.fixture.repo), None)) as implementation, \
                mock.patch.object(server, "run_review") as review:
            self.fixture.launch.call_args.args[2]()
        implementation.assert_called_once()
        self.assertIn("owner、fixture、exception", implementation.call_args.args[2])
        review.assert_not_called()
        retained = next(i for i in execution["result"]["issues"] if i["id"] == "sdk-receipt")
        self.assertEqual(retained, before["execution"]["blockerRecheck"]["result"]["checks"][0])
        self.assertIn(before["execution"]["result"]["verification"][0], execution["result"]["verification"])
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        self.assertEqual(task["stage"], "execute")

    def test_only_external_review_gap_or_dependent_repair_cannot_offer_local_work(self):
        for action in (None, "安排独立审查。", "等待产品决定后修复分组。", "Repair after approval",
                       "外部证据取得之后修复分组。", "其余问题解决后补齐防护。"):
            with self.subTest(action=action):
                identity = self.seed()
                task = server.TASKS[identity]
                recheck = task["execution"]["blockerRecheck"]
                for field in ("result", "reportedResult"):
                    checks = recheck[field]["checks"]
                    checks[:] = [checks[0]] + ([] if action is None else [self.issue("candidate", "actionable", action)])
                recheck["blockers"] = [{"id": i["id"], "finding": i["finding"]} for i in recheck["result"]["checks"]]
                self.assertIsNone(dispatch.scope(task))
                self.assertNotIn("recoveryChoices", server.get_task_copy(identity)["execution"])

    def test_fault_after_external_side_effect_is_local_repair_not_a_decision_dependency(self):
        identity = self.seed(stopped=False)
        task = server.TASKS[identity]
        recheck = task["execution"]["blockerRecheck"]
        for field in ("result", "reportedResult"):
            issue = next(i for i in recheck[field]["checks"] if i["id"] == "exception")
            issue["finding"] = ("若异常发生在外部副作用之后，存在重复提交风险。应明确区分确定未调用、已交接和结果未知，"
                                "保留未知凭据。这项本地防护不能消除进程中断时缺少收件凭据的问题。")
            issue["next_action"] = "系统自动补齐发送异常的分类和防重复提交保护，分别复测发送前失败与接收后异常。"
        selected = dispatch.scope(task)
        self.assertEqual([i["id"] for i in selected["issues"]], ["owner", "fixture", "exception"])
        self.assertEqual(self.fixture.choice(identity, "repair_local")["id"], "repair_local")
        task["worktree"]["status"] = "preparing"
        self.assertIsNone(dispatch.scope(task))

    def test_concrete_save_instruction_reaches_local_writer_without_closing_external_gap(self):
        identity = self.seed(stopped=False)
        task = server.TASKS[identity]
        execution = task["execution"]
        recheck = execution["blockerRecheck"]
        action = "系统自动在原实施轮把已受理的豁免与生存选择一起保存，并验证发奖前退出、连续重启只发一次奖。"
        issue = self.issue("save-intent", "actionable", action)
        issue["finding"] = "选择已持久化，但独立日记录失败后退出会丢奖励；应在同一次存档提交中保存受理意图。"
        for field in ("result", "reportedResult"):
            recheck[field]["checks"] = [recheck[field]["checks"][0], copy.deepcopy(issue)]
        recheck["blockers"] = [{"id": i["id"], "finding": i["finding"]} for i in recheck["result"]["checks"]]
        before = copy.deepcopy(task)
        self.assertEqual([i["id"] for i in dispatch.scope(task)["issues"]], ["save-intent"])
        response = self.fixture.post(identity, {"recoveryChoice": self.fixture.choice(identity, "repair_local"),
            "feedback": "在已批准范围内保存受理意图，保留外部收件问题。"})
        response.send_error_json.assert_not_called()
        self.fixture.assert_failed_and_unapproved(identity, before)
        payload = self.fixture.quick_result()
        payload.update(outcome="completed", issues=[])
        with mock.patch.object(server, "run_tracked_implementation", return_value=(payload, None,
                server.worktree_change_snapshot(self.fixture.repo), None)) as implementation, \
                mock.patch.object(server, "run_review") as review:
            self.fixture.launch.call_args.args[2]()
        implementation.assert_called_once()
        self.assertIn("本轮允许修复的问题 ID：save-intent", implementation.call_args.args[2])
        review.assert_not_called()
        self.assertIn(before["execution"]["blockerRecheck"]["result"]["checks"][0],
                      execution["result"]["issues"])
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])

    def test_save_instruction_still_rejects_external_prerequisites_and_readonly_observation(self):
        action = "系统自动在原实施轮把已受理的豁免与生存选择一起保存。"
        for field, text in (("finding", "等待产品决定后才能处理这份存档。"),
                            ("finding", "外部证据取得之后才能决定保存内容。"),
                            ("next_action", "等待产品决定后，" + action),
                            ("next_action", action + "保存前必须先获得权限批准。"),
                            ("next_action", "禁止" + action),
                            ("next_action", "系统自动只读核对原实施轮是否把选择一起保存。"),
                            ("next_action", "核实已有保存结果并记录证据。")):
            with self.subTest(field=field, text=text):
                identity = self.seed(stopped=False)
                task = server.TASKS[identity]
                recheck = task["execution"]["blockerRecheck"]
                issue = self.issue("save-intent", "actionable", action)
                issue[field] = text
                for key in ("result", "reportedResult"):
                    recheck[key]["checks"] = [recheck[key]["checks"][0], copy.deepcopy(issue)]
                recheck["blockers"] = [{"id": i["id"], "finding": i["finding"]}
                                       for i in recheck["result"]["checks"]]
                self.assertIsNone(dispatch.scope(task))
                choices = server.get_task_copy(identity)["execution"]["recoveryChoices"]
                self.assertNotIn("repair_local", [i["id"] for i in choices["options"]])

    def test_explicit_implementation_owner_and_round_cover_concrete_writes(self):
        actions = [
            "控制台维护者在原实施轮接入正式对战重玩、每日通关及两种重开的免播记录，并复测立即退出和换局。",
            "控制台维护者在原实施轮完成对战和每日挑战返修后，对同一候选重跑生存奖励恢复、双端广告及受影响的旧回归。",
            "控制台维护者在原实施轮为正式对战重玩、每日通关和两种重开补记当次免播，再复测立即退出、换局和延后领取。",
            "控制台维护者接续对战和每日挑战的局部返修，在同一候选上重跑生存奖励恢复、双端广告及受影响的旧检查。",
            "系统自动在当前实施轮补记已经受理的本次操作，再复测恢复。",
            "系统自动在原实施轮按当前接口接入生存修复，再对同一份代码重跑两个专项和原完整回归。",
            "控制台在本实施轮把已受理意图与选择一并保存，再复测退出。",
            "原实施者在当前返修轮完成保存和恢复返修，再核对当前代码。",
            "系统自动交原实施者补齐真正首装的登记恢复，并验证老安装不补组。",
            "系统自动修复当前存档保护，随后只读复核。",
            "先修复存档覆盖，再安排独立审查。",
            "Repair the storage guard and rerun its fault cases.",
        ]
        identity = self.seed(stopped=False)
        task = server.TASKS[identity]
        recheck = task["execution"]["blockerRecheck"]
        items = [recheck["result"]["checks"][0]] + [self.issue(f"write-{i}", "actionable", action)
                                                      for i, action in enumerate(actions)]
        for key in ("result", "reportedResult"):
            recheck[key]["checks"] = copy.deepcopy(items)
        recheck["blockers"] = [{"id": i["id"], "finding": i["finding"]} for i in items]
        self.assertEqual([i["id"] for i in dispatch.scope(task)["issues"]], [i["id"] for i in items[1:]])
        choice = self.fixture.choice(identity, "repair_local")
        response = self.fixture.post(identity, {"recoveryChoice": choice,
            "feedback": "实施已明确的本地保存修复，并保留外部阻塞。"})
        response.send_error_json.assert_not_called()
        self.assertEqual([i["id"] for i in task["execution"]["localRepairDispatch"]["issues"]],
                         [i["id"] for i in items[1:]])
        self.assertEqual(task["execution"]["localRepairDispatch"]["openIssues"], items[:1])

    def test_mentions_of_repairs_do_not_convert_review_or_readonly_work_to_writes(self):
        actions = [
            "系统自动在生存修复接入并完成本地复测后安排独立审查。",
            "生存修复接入并完成本地复测后安排独立审查。",
            "控制台维护者在原实施轮只读核对是否已接入免播记录。",
            "系统自动在原实施轮核实是否已完成对战返修。",
            "控制台维护者在原实施轮不修复存档，只收集证据。",
            "禁止控制台维护者在原实施轮接入免播记录。",
            "系统自动在原实施轮禁止修改原存档。",
            "控制台维护者在原实施轮完成对战和每日挑战检查后安排独立审查。",
            "控制台维护者在原实施轮完成对战和每日挑战返修后，安排独立审查。",
            "控制台维护者在原实施轮完成对战和每日挑战返修后，安排独立审查。记录审查结果。",
            "控制台维护者在原实施轮完成本地返修后的独立审查。",
            "控制台维护者在原实施轮接入修复后的回执后安排独立审查。",
            "系统自动安排独立审查，核对已完成的生存修复。",
            "修复已完成，安排独立审查。",
            "系统自动复测修复结果。",
            "系统自动修复结果无需修改，只读检查。",
            "系统自动修复结果只读检查。",
            "系统自动在原实施轮接入免播记录；但禁止修改业务代码。",
            "系统自动在原实施轮接入免播记录，需要先 Review 通过。",
            "控制台维护者只读核对是否需要接续对战的局部返修。",
            "控制台维护者接续对战的局部返修后安排独立审查。",
            "控制台维护者接续对战局部返修后的独立审查。",
            "控制台维护者接续对战局部返修的独立审查。",
            "控制台维护者接续对战局部返修的 Review。",
            "控制台维护者在原实施轮为玩家补记当次免播；但禁止修改业务代码。",
            "控制台维护者在原实施轮只读确认是否已为玩家补记当次免播。",
            "控制台维护者在原实施轮不为玩家补记当次免播。",
            "控制台维护者在原实施轮为玩家不补记当次免播。",
            "控制台维护者接续对战局部返修，需要先取得设备证据。",
            "等待产品决定后，控制台维护者在原实施轮接入免播记录。",
            "控制台维护者在原实施轮接入免播记录，但需要先取得外部证据。",
        ]
        for action in actions:
            with self.subTest(action=action):
                identity = self.seed(stopped=False)
                task = server.TASKS[identity]
                recheck = task["execution"]["blockerRecheck"]
                items = [recheck["result"]["checks"][0], self.issue("review-or-readonly", "actionable", action)]
                for key in ("result", "reportedResult"):
                    recheck[key]["checks"] = copy.deepcopy(items)
                recheck["blockers"] = [{"id": i["id"], "finding": i["finding"]} for i in items]
                self.assertIsNone(dispatch.scope(task))
                choices = server.get_task_copy(identity)["execution"]["recoveryChoices"]
                self.assertNotIn("repair_local", [i["id"] for i in choices["options"]])

    def test_source_drift_or_stale_result_rejects_without_mutation(self):
        for drift in ("source", "result"):
            identity = self.seed()
            choice = self.fixture.choice(identity, "repair_local")
            if drift == "source":
                (self.fixture.repo / "feature.cs").write_text("class Changed {}\n")
            else:
                server.TASKS[identity]["execution"]["result"]["summary"] = "Different implementation"
                choice = self.fixture.choice(identity, "repair_local")
            self.fixture.assert_rejected_without_mutation(identity, {"recoveryChoice": choice,
                "feedback": "Repair only local items"})

    def test_pending_external_issue_cannot_be_omitted_by_local_result(self):
        task = {"execution": {"automaticRecovery": {"generation": "g"}, "localRepairDispatch": {
            "generation": "g", "openIssues": [self.issue("external", "open", "Await external receipt")]}}}
        result = {"issues": [self.issue("local", "resolved", "Retest passed")]}
        dispatch.retain_open(task, result)
        self.assertEqual([i["status"] for i in result["issues"]], ["resolved", "open"])
        task["execution"]["automaticRecovery"]["generation"] = "new explicit request"
        changed = {"issues": []}
        dispatch.retain_open(task, changed)
        self.assertEqual(changed, {"issues": []})

    def test_cancelled_ordinary_or_invalid_review_does_not_offer_partial_repair(self):
        for kind in ("another-generation", "incomplete", "rejected", "another-task", "other-result"):
            identity = self.seed()
            task = server.TASKS[identity]
            latest = task["execution"]["evidenceReviewRuns"][-1]
            key, value = {"another-generation": ("generation", "old"), "incomplete": ("status", "incomplete"),
                "rejected": ("status", "rejected"), "another-task": ("taskId", "foreign"),
                "other-result": ("resultFingerprint", "changed")}[kind]
            latest[key] = value
            self.assertIsNone(dispatch.scope(task))


if __name__ == "__main__":
    unittest.main()
