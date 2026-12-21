"""Restore through the controller routes, with real validation and a simulated model."""
import copy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import director_execution
import test_discussion_report_recovery_flow as reports
import test_discussion_rule_repair as rules
from test_task_manager_routes import FakeHandler

server = reports.server


class RestoreRulesApiTests(unittest.TestCase):
    fixture = reports.DiscussionReportRecoveryFlowTests
    setUp = fixture.setUp
    tearDown = fixture.tearDown
    seed_execution_task = fixture.seed_execution_task
    seed_discussion = fixture.seed_discussion
    original_rule = staticmethod(fixture.original_rule)
    report = fixture.report
    complete_report = fixture.complete_report
    cli = fixture.cli

    def reject(self):
        self.tid = self.seed_discussion()
        live = server.TASKS[self.tid]
        live["discussion"]["generation"] = "test-generation"
        live["discussion"]["messages"] = [{"role": "user", "note": "沿用原题", "answers": {}}]
        report = self.complete_report()
        report["summary"] = "核对后保留原始标题。"
        report["rule_contract"]["rules"][0]["expected_behavior"] += "即一个道具扣一个库存。"
        with self.cli([report, rules.DiscussionRuleRepairTests.resolution()]):
            with self.assertRaisesRegex(ValueError, "不能按纯措辞恢复") as exc:
                server.continue_discussion_job(self.tid, {}, "", user_note="")
        live["discussion"].update(status="error", error=str(exc.exception))
        return live

    def call(self, payload=None, *, authorized=True):
        path = f"/api/tasks/{self.tid}/discussion/restore-rules"
        handler = FakeHandler(path, payload, authorized)
        handler.host_allowed = lambda: True
        method = server.WorkflowHandler.do_GET if payload is None else server.WorkflowHandler.do_POST
        method(handler)
        return handler

    def test_review_then_publish_once_without_new_model_job_or_approval(self):
        live = self.reject()
        before = copy.deepcopy(live)
        self.assertTrue(server.get_task_copy(self.tid)["canRestoreDiscussionRules"])
        state, guidance = director_execution._retry_planning_format(
            server, live, "discuss", live["discussion"], lambda: True)
        self.assertEqual("blocked", state)
        self.assertIn("核对原规则", guidance)
        with patch.object(server, "run_planning_read", side_effect=AssertionError("unexpected model call")):
            self.assertEqual(403, self.call(authorized=False).status)
            self.assertEqual(403, self.call({}, authorized=False).status)
            preview = self.call().result["preview"]
            self.assertEqual([self.original_rule()["id"]], preview["ruleIds"])
            self.assertIn("expected_behavior", preview["conflicts"][0]["fields"])
            self.assertEqual(400, self.call({"revision": preview["revision"], "ruleIds": []}).status)
            self.assertEqual(before, live)
            body = {key: preview[key] for key in ("ruleIds", "revision")}
            response = self.call(body)
            self.assertEqual(200, response.status, response.result.get("error"))
            self.assertNotIn("canRestoreDiscussionRules", response.result["task"])
            self.assertEqual(400, self.call(body).status)
        restored = live["discussion"]
        self.assertEqual(("ready", ""), (restored["status"], restored["error"]))
        self.assertEqual("核对后保留原始标题。", restored["result"]["summary"])
        self.assertEqual(before["discussion"]["messages"], restored["messages"])
        self.assertEqual(before["ruleContract"]["rules"], live["ruleContract"]["rules"])
        self.assertEqual("validated", restored["reportRecovery"]["status"])
        self.assertFalse(live["plan"]["approved"])
        self.assertFalse(live["verification"]["approved"])
        self.assertEqual(json.loads(server.task_file(self.tid).read_text())["discussion"], restored)
        self.assertTrue(Path(restored["reportRecovery"]["receiptPath"]).is_file())

    def test_concurrent_change_and_failed_save_do_not_publish(self):
        live = self.reject()
        view = self.call().result["preview"]
        before = copy.deepcopy(live)
        with patch.object(server, "save_task_locked", side_effect=OSError):
            self.assertEqual(400, self.call(view).status)
        self.assertEqual(before, live)
        real = server.discussion_rule_restore.restore

        def replaced(*args, **kwargs):
            report = real(*args, **kwargs)
            live["activeJob"] = "discussion"
            return report
        with patch.object(server.discussion_rule_restore, "restore", replaced):
            self.assertEqual(400, self.call(view).status)
        self.assertEqual(before["discussion"], live["discussion"])
        self.assertEqual(before["ruleContract"], live["ruleContract"])
        self.assertEqual("discussion", live["activeJob"])
