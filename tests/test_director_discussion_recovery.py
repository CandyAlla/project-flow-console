import copy
import json
import unittest
from unittest import mock

import director_discussion_recovery as recovery
import director_execution
import test_discussion_rule_repair as fixtures


server = fixtures.server


class DirectorDiscussionRecoveryTests(unittest.TestCase):
    setUp = fixtures.DiscussionRuleRepairTests.setUp
    tearDown = fixtures.DiscussionRuleRepairTests.tearDown
    seed_execution_task = fixtures.DiscussionRuleRepairTests.seed_execution_task
    original_rule = staticmethod(fixtures.DiscussionRuleRepairTests.original_rule)
    report = fixtures.DiscussionRuleRepairTests.report
    seed_discussion = fixtures.DiscussionRuleRepairTests.seed_discussion
    responses = fixtures.DiscussionRuleRepairTests.responses

    def rejected(self, *, answered=False):
        task_id = self.seed_discussion()
        task = server.TASKS[task_id]
        task["directorRequirementId"] = "catalog-row"
        d = task["discussion"]
        d["generation"] = "rejected-generation"
        d["result"].update(ready_for_plan=False, questions=[{
            "id": "scope", "question": "每日挑战也扣库存吗？", "reason": "范围会影响玩家库存。",
            "options": [{"value": "yes", "label": "包括每日", "recommended": False},
                        {"value": "no", "label": "只含主线", "recommended": True}],
        }])
        if answered:
            d["messages"].append({"role": "user", "answers": {"scope": "只含主线"}, "note": ""})
        rejected = self.report()
        rejected["rule_contract"]["rules"][0]["statement"] = "只有特殊主线才扣库存。"
        rejected["summary"] = "被拒结果中的虚构结论"
        basis = server.discussion_input_basis(task, server.planning_code_context(task))
        receipt = server.task_dir(task_id) / "discussion-followup-181020123456.provenance-rejected.json"
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text(json.dumps({"basis": basis, "payload": rejected,
                                       "conflicts": server.task_rules.provenance_conflicts(task, rejected)}))
        d.update(status="error", error="规则调整仍缺少可核对的依据，原规则及具体缺口已保留：inventory.title-and-charge；无依据")
        return task_id, receipt

    def step(self, task_id, jobs, authorized=lambda: True):
        with mock.patch.object(server, "launch_job", side_effect=lambda task_id, name, callback: jobs.append(callback)):
            return recovery.handle(server, server.get_task_state_copy(task_id), authorized, director_execution._launch)

    def test_new_read_uses_accepted_discussion_and_original_source_only(self):
        task_id, receipt = self.rejected()
        task = server.TASKS[task_id]
        original = copy.deepcopy(task["ruleContract"])
        jobs = []
        self.assertEqual(self.step(task_id, jobs)[0], "preparing")
        with self.responses(self.report()) as calls:
            jobs.pop()()
        self.assertEqual(len(calls), 1)
        command = calls[0]["command"]
        self.assertIn("read-only", command)
        self.assertNotIn("resume", command)
        self.assertIn("每日挑战也扣库存吗？", command[-1])
        self.assertNotIn("被拒结果中的虚构结论", command[-1])
        self.assertNotIn("只有特殊主线才扣库存", command[-1])
        self.assertEqual(task["ruleContract"], original)
        self.assertEqual(task["discussion"]["messages"], [])
        self.assertTrue(task["discussion"]["result"]["ready_for_plan"])
        self.assertTrue(receipt.is_file())

    def test_submitted_answer_can_change_rule_through_existing_contract_gate(self):
        task_id, _ = self.rejected(answered=True)
        task = server.TASKS[task_id]
        original = copy.deepcopy(task["ruleContract"])
        messages = copy.deepcopy(task["discussion"]["messages"])
        updated = self.report()
        rule = updated["rule_contract"]["rules"][0]
        rule.update(applies_to=["主线"], source="本轮讨论用户明确选择“只含主线”。")
        jobs = []
        self.step(task_id, jobs)
        with self.responses(updated) as calls:
            jobs.pop()()
        self.assertIn("只含主线", calls[0]["command"][-1])
        self.assertEqual(task["discussion"]["messages"], messages)
        self.assertEqual(task["ruleContract"]["rules"][0]["applies_to"], ["主线"])
        self.assertNotEqual(task["ruleContract"]["digest"], original["digest"])
        self.assertEqual(task["ruleContract"]["status"], "draft")

    def test_selected_preexisting_task_and_answers_kept_only_in_durable_history(self):
        task_id, _ = self.rejected()
        task = server.TASKS[task_id]
        del task["directorRequirementId"]
        d = task["discussion"]
        d["result"]["questions"].extend([{"id": "a", "question": "如何重开？"}, {"id": "b", "question": "如何恢复？"}])
        server.blocker_recovery.record_user_input(task, source="discussion", answers={"scope": "只含主线"})
        path = server.task_dir(task_id) / "discussion-followup-181020123456.provenance-rejected.json"
        record = json.loads(path.read_text())
        record["basis"] = server.discussion_input_basis(task, server.planning_code_context(task))
        path.write_text(json.dumps(record))
        jobs = []
        self.assertEqual(self.step(task_id, jobs)[0], "preparing")
        error = d["error"]
        self.assertEqual(self.step(task_id, jobs), ("blocked", "等待产品决定：如何重开？ / 如何恢复？"))
        self.assertEqual(task["directorDiscussionRecovery"]["lastError"], error)
        self.assertEqual(task["directorDiscussionRecovery"]["pendingQuestionIds"], ["a", "b"])
        self.assertEqual(len(d["result"]["questions"]), 3)
        self.assertEqual(len(jobs), 1)

    def test_second_refusal_restores_unanswered_question_without_loop(self):
        task_id, _ = self.rejected()
        task = server.TASKS[task_id]
        original = copy.deepcopy(task["discussion"]["result"])
        jobs = []
        self.step(task_id, jobs)
        task["discussion"]["generation"] = "second-generation"
        for _ in range(3):
            self.assertEqual(self.step(task_id, jobs), ("blocked", "等待产品决定：每日挑战也扣库存吗？"))
        self.assertEqual(task["discussion"]["status"], "ready")
        self.assertEqual(task["discussion"]["result"], original)
        self.assertEqual(len(jobs), 1)

    def test_already_answered_question_is_not_asked_again_after_another_refusal(self):
        task_id, _ = self.rejected(answered=True)
        jobs = []
        self.step(task_id, jobs)
        status, reason = self.step(task_id, jobs)
        self.assertEqual(status, "blocked")
        self.assertNotIn("每日挑战也扣库存吗", reason)
        self.assertEqual(len(jobs), 1)

    def test_stale_missing_or_unmatched_rejection_cannot_dispatch(self):
        task_id, path = self.rejected()
        original = json.loads(path.read_text())
        jobs = []
        for changes in ({"basis": "old-basis"}, {"conflicts": []}, {"payload": {"rule_contract": {}}}):
            path.write_text(json.dumps({**original, **changes}))
            self.assertIsNone(self.step(task_id, jobs))
        path.unlink()
        self.assertIsNone(self.step(task_id, jobs))
        self.assertFalse(jobs)

    def test_restart_continues_unpublished_fresh_read_with_submission_and_contract(self):
        task_id, _ = self.rejected()
        task = server.TASKS[task_id]
        jobs = []
        self.step(task_id, jobs)
        task["discussion"]["generation"] = "interrupted-read"
        with mock.patch.object(server, "continue_discussion_job"):
            jobs.pop()()
        task["discussion"].update(status="interrupted", error="本地服务在操作期间重启，请点击对应按钮重试。")
        with self.assertRaises(director_execution._Paused):
            self.step(task_id, jobs, authorized=lambda: False)
        self.assertEqual(task["discussion"]["status"], "interrupted")
        self.assertEqual(self.step(task_id, jobs)[0], "preparing")
        with self.responses(self.report()) as calls:
            jobs.pop()()
        self.assertNotIn("resume", calls[0]["command"])
        self.assertEqual(task["discussion"]["status"], "ready")
        self.assertFalse(jobs)

    def test_updated_head_starts_an_independent_read_using_current_baseline(self):
        task_id, _ = self.rejected()
        task = server.TASKS[task_id]
        old = task["discussion"]["codeContext"]
        # The first report was read before this authorized branch advanced.
        server.command_ok(["git", "commit", "--allow-empty", "-m", "advance version"], self.repo)
        current = server.planning_code_context(task)
        self.assertNotEqual(old["head"], current["head"])
        jobs = []
        self.assertEqual(self.step(task_id, jobs)[0], "preparing")
        with self.responses(self.report()) as calls:
            jobs.pop()()
        self.assertIn(current["head"], calls[0]["command"][-1])
        self.assertEqual(task["discussion"]["codeContext"], current)

    def test_new_input_after_legacy_rejection_is_rechecked_and_preserved(self):
        task_id, _ = self.rejected()
        task = server.TASKS[task_id]
        task["events"].append({"kind": "error", "time": "2026-11-25T18:44:50+08:00",
                               "message": "discussion 失败：" + task["discussion"]["error"]})
        server.blocker_recovery.record_user_input(task, source="discussion", answers={"scope": "只含主线"},
                                                  created_at="2026-11-25T18:46:37+08:00")
        submitted = copy.deepcopy(task["userInputHistory"])
        jobs = []
        self.assertEqual(self.step(task_id, jobs)[0], "preparing")
        with self.responses(self.report()) as calls:
            jobs.pop()()
        self.assertIn("只含主线", calls[0]["command"][-1])
        self.assertEqual(task["userInputHistory"], submitted)

    def test_new_receipt_binds_prior_failure_to_task_and_generation_across_source_changes(self):
        task_id, path = self.rejected()
        task = server.TASKS[task_id]
        r = json.loads(path.read_text())
        origin = {"taskId": task_id, "generation": task["discussion"]["generation"],
                  "ruleDigest": task["ruleContract"]["digest"]}
        task["source"]["text"] += " 需求原文补充主线范围。"
        jobs = []
        for wrong in ({"taskId": "different"}, {"generation": "other"}, {"ruleDigest": "old-contract"}):
            path.write_text(json.dumps({**r, "origin": {**origin, **wrong}}))
            self.assertIsNone(self.step(task_id, jobs))
        path.write_text(json.dumps({**r, "origin": origin}))
        self.assertEqual(self.step(task_id, jobs)[0], "preparing")
        self.assertEqual(len(jobs), 1)
