"""Replay actual rejected CLI outputs in isolated repositories, without a live model."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import unittest
from unittest import mock

import discussion_rule_restore as restore
import test_controller as controller
import test_discussion_report_recovery_flow as flow


server = flow.server


class DiscussionRuleRestoreTests(unittest.TestCase):
    setUp = flow.DiscussionReportRecoveryFlowTests.setUp
    tearDown = flow.DiscussionReportRecoveryFlowTests.tearDown
    seed_execution_task = flow.DiscussionReportRecoveryFlowTests.seed_execution_task
    original_rule = staticmethod(flow.DiscussionReportRecoveryFlowTests.original_rule)
    report = flow.DiscussionReportRecoveryFlowTests.report
    seed_discussion = flow.DiscussionReportRecoveryFlowTests.seed_discussion
    complete_report = flow.DiscussionReportRecoveryFlowTests.complete_report
    cli = flow.DiscussionReportRecoveryFlowTests.cli
    followup = flow.DiscussionReportRecoveryFlowTests.followup

    def rejected(self, *, blocked=False, change=None, retiring=False, bad_quote=False):
        tid = self.seed_discussion()
        task = server.TASKS[tid]
        task["discussion"]["generation"] = "rejected-1"
        task["discussion"]["messages"] = [{"role": "user", "answers": {"Q-SCOPE": "保留保护"}, "note": ""}]
        second = {"id": "R-CONFIG", "statement": "三档广告各用独立编号。", "source": "广告配置说明",
                  "applies_to": ["Android"], "excludes": [], "supersedes": [],
                  "expected_behavior": "六个分档单元各有三层瀑布流。客户端每档请求该广告位一次。"}
        prior = [second]
        if retiring:
            prior.append({**second, "id": "R-FALLBACK", "statement": "请求失败沿用保底单元。"})
        server.task_rules.update_from_discussion(task, {"rule_contract": {"rules": prior, "checks": []}}, "added")
        server.task_rules.confirm(task, "before")
        candidate = self.complete_report()
        candidate["summary"] = "已核实用户回答，仍须检查奖励实际到账。"
        rules = candidate["rule_contract"]["rules"]
        rules[0]["expected_behavior"] = rules[0]["expected_behavior"].replace("；", "。")
        rules.append({**second, "expected_behavior": "六个分档单元各有三层瀑布流，即一个编号在广告后台配置三个请求层级。客户端每档请求该广告位一次。"})
        if retiring:
            rules[-1]["supersedes"] = ["R-FALLBACK"]
        if blocked:
            candidate["technical_checks"] = [{"id": "T-CHANNEL", "title": "渠道来源",
                "plain_finding": "未能确定", "finding": "当前渠道字段来源未确定。", "evidence": ["只有旧版本文档"],
                "status": "blocked", "followup_owner": "external_input", "next_action": "提供版本资料。"}]
        if change:
            change(candidate)
        repair = flow.fixtures.DiscussionRuleRepairTests.resolution()
        repair["resolutions"].append({**repair["resolutions"][0], "rule_id": "R-CONFIG"})
        expected = "不能按纯措辞恢复：R-CONFIG"
        if bad_quote:
            repair["resolutions"][-1].update(decision="amend_with_evidence", evidence_id="source-text",
                                             evidence_quote="未在本轮原文出现的引文")
            expected = "未引用可核对的具体原文，原规则已保留：R-CONFIG"
        with self.cli([candidate, repair]) as calls:
            with self.assertRaisesRegex(ValueError, expected) as caught:
                self.followup(tid)
        self.assertEqual(len(calls), 2)
        task["discussion"].update(status="error", error=str(caught.exception))
        self.assertEqual(task["discussion"]["reportRecovery"]["status"], "unrepairable")
        return task

    def test_explicit_choice_restores_exact_rules_without_new_call_or_false_verification(self):
        task = self.rejected(blocked=True, bad_quote=True)
        before = copy.deepcopy(task)
        with self.cli([]) as calls:
            view = restore.preview(server, task)
            self.assertEqual(view["ruleIds"], ["inventory.title-and-charge", "R-CONFIG"])
            self.assertIn("三个请求层级", view["conflicts"][1]["fields"]["expected_behavior"]["new"])
            self.assertEqual(task, before)
            self.assertTrue(server.discussion_report_controller.retry_block(server, task))
            server.restore_discussion_rules(task["id"], view)
            with self.assertRaises(server.WorkflowError):
                server.restore_discussion_rules(task["id"], view)
        self.assertFalse(calls)
        self.assertEqual(task["discussion"]["status"], "ready")
        self.assertEqual(task["discussion"]["messages"], before["discussion"]["messages"])
        self.assertEqual(task["discussion"]["threadId"], before["discussion"]["threadId"])
        self.assertEqual(task["discussion"]["reportRecovery"]["status"], "validated")
        result = task["discussion"]["result"]
        self.assertIn("到账", result["summary"])
        self.assertEqual(result["rule_contract"]["rules"], before["ruleContract"]["rules"])
        self.assertEqual(task["ruleContract"], before["ruleContract"])
        self.assertFalse(result["ready_for_plan"])
        self.assertIn("T-CHANNEL", result["blocking_issues"][0])
        self.assertFalse(task["plan"]["approved"])
        self.assertFalse(task["verification"]["approved"])

    def test_changed_number_cannot_be_accepted_by_partial_or_stale_decision(self):
        def numeric(candidate):
            candidate["rule_contract"]["rules"][1]["expected_behavior"] = "三档广告各请求 10 次。"
        task = self.rejected(change=numeric)
        view = restore.preview(server, task)
        ids = view["ruleIds"]
        for selection in ([], None, ids[0], ids[:1], ids + ids, ids + ["other"], [True]):
            with self.subTest(selection=selection), self.assertRaises(server.WorkflowError):
                restore.restore(server, task, revision=view["revision"], rule_ids=selection)
        with self.assertRaises(server.WorkflowError):
            restore.restore(server, task, revision="wrong", rule_ids=ids)
        result = restore.restore(server, task, revision=view["revision"], rule_ids=ids)
        self.assertNotIn("10 次", result["rule_contract"]["rules"][1]["expected_behavior"])
        self.assertEqual(task["discussion"]["status"], "error")

    def test_replay_preserves_other_sourced_updates_and_can_advance(self):
        def add_sourced(candidate):
            candidate["rule_contract"]["rules"].append({
                "id": "R-REUSE", "statement": "优先复用已有实现", "expected_behavior": "仅作必要适配。",
                "source": "用户已明确", "applies_to": ["Android"], "excludes": [], "supersedes": []})
        task = self.rejected(change=add_sourced)
        old = copy.deepcopy(task["ruleContract"])
        view = restore.preview(server, task)
        server.restore_discussion_rules(task["id"], view)
        contract = task["ruleContract"]
        self.assertEqual(contract["rules"][:2], old["rules"])
        self.assertEqual(contract["rules"][-1]["id"], "R-REUSE")
        self.assertEqual(contract["revision"], old["revision"] + 1)
        self.assertEqual(contract["history"][-1]["digest"], old["digest"])
        self.assertEqual(contract["status"], "draft")
        self.assertTrue(server.workflow_gates.discussion_ready(task["discussion"]))
        self.assertFalse(task["plan"]["approved"])

    def test_legacy_receipt_rebuilds_from_raw_and_rejects_provenance_edits(self):
        task = self.rejected()
        state = task["discussion"]["reportRecovery"]
        state.pop("receiptHash")
        view = restore.preview(server, task)
        self.assertEqual(len(view["conflicts"]), 2)
        raw = Path(state["outputPath"])
        provenance = raw.with_suffix(".provenance-rejected.json")
        data = json.loads(provenance.read_text())
        data["payload"]["summary"] = "伪造的采纳结论"
        provenance.write_text(json.dumps(data))
        with self.assertRaises(server.WorkflowError):
            restore.preview(server, task)

    def test_tampering_duplicate_source_and_symlink_are_rejected_before_preview(self):
        task = self.rejected()
        state = task["discussion"]["reportRecovery"]
        raw = Path(state["outputPath"])
        for path in (raw, Path(state["receiptPath"]), raw.with_suffix(".schema.json"),
                     raw.with_suffix(".inputs.json"), raw.with_suffix(".provenance-rejected.json")):
            with self.subTest(file=path.name):
                saved = path.read_text()
                path.write_text("{}")
                with self.assertRaises(server.WorkflowError):
                    restore.preview(server, task)
                path.write_text(saved)
        other = raw.with_suffix(".message.txt")
        other.write_text('{"blocking_issues":["缺少凭证"]}')
        with self.assertRaises(server.WorkflowError):
            restore.preview(server, task)
        other.unlink()
        raw.rename(other)
        raw.symlink_to(other)
        with self.assertRaises(server.WorkflowError):
            restore.preview(server, task)

    def test_changed_inputs_history_lifecycle_and_late_files_prevent_publication(self):
        task = self.rejected()
        view = restore.preview(server, task)
        rev = view["revision"]
        for key, field, value in (("discussion", "generation", "replacement"), ("sourceRead", "revision", 8),
                                  ("source", "text", "不同需求"), ("ruleContract", "revision", 99),
                                  ("discussion", "messages", []), ("discussion", "error", "其他错误"),
                                  ("discussion", "result", {"questions": []}), ("plan", "approved", True),
                                  (None, "activeJob", "ask"), (None, "jobState", "queued"),
                                  (None, "archivedAt", "archived"), (None, "stage", "execute"),
                                  (None, "manualCompletion", {"at": "already accepted"})):
            with self.subTest(field=field):
                trial = copy.deepcopy(task)
                (trial[key] if key else trial)[field] = value
                with self.assertRaises(server.WorkflowError):
                    restore.require_current(server, trial, rev)
        server.CANCEL_REQUESTED.add(task["id"])
        with self.assertRaises(server.WorkflowError):
            restore.require_current(server, task, rev)
        server.CANCEL_REQUESTED.clear()
        provenance = Path(task["discussion"]["reportRecovery"]["outputPath"]).with_suffix(".provenance-rejected.json")
        provenance.write_text(provenance.read_text() + " ")
        with self.assertRaises(server.WorkflowError):
            restore.require_current(server, task, rev)
        before = copy.deepcopy(task)
        with mock.patch.object(server, "save_task_locked", side_effect=OSError("disk full")):
            with self.assertRaises(server.WorkflowError):
                server.restore_discussion_rules(task["id"], restore.preview(server, task))
        self.assertEqual(task, before)

    def test_unreviewed_retirement_or_weaker_checks_cannot_hide_in_rule_restore(self):
        task = self.rejected(retiring=True)
        with self.assertRaisesRegex(server.WorkflowError, "替代关系"):
            restore.preview(server, task)
        self.assertEqual(task["ruleContract"]["rules"][-1]["id"], "R-FALLBACK")

        def downgrade(r):
            r["rule_contract"]["checks"][0]["required"] = False

        task = self.rejected(change=downgrade)
        with self.assertRaisesRegex(server.WorkflowError, "原规则关联的检查义务"):
            restore.preview(server, task)
        self.assertTrue(task["ruleContract"]["checks"][0]["required"])

    def test_changed_checkout_rejects_even_an_unchanged_choice(self):
        task = self.rejected()
        revision = restore.preview(server, task)["revision"]
        (self.repo / "README.md").write_text("new version\n", encoding="utf-8")
        controller.run(["git", "commit", "-am", "advance fixture"], self.repo)
        with self.assertRaisesRegex(server.WorkflowError, "讨论依据已更新"):
            restore.require_current(server, task, revision)

    def test_replay_still_rejects_invalid_slug_and_uncoverable_checks(self):
        def invalid_slug(r):
            r["worktree_slug"] = "feature-task-update"

        def orphan(r):
            r["rule_contract"]["checks"][0]["rule_ids"] = ["never-added"]

        for change in (invalid_slug, orphan):
            with self.subTest(change=change.__name__):
                task = self.rejected(change=change)
                with self.assertRaises(server.WorkflowError):
                    restore.preview(server, task)


if __name__ == "__main__":
    unittest.main()
