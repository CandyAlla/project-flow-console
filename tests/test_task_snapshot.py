from __future__ import annotations

import contextlib
import copy
import json
import types
import unittest
from pathlib import Path
from unittest import mock

import test_controller as controller


server = controller.server


class TaskSnapshotTests(unittest.TestCase):
    tearDown = controller.ControllerTests.tearDown

    def setUp(self):
        controller.ControllerTests.setUp(self)
        self.task_id = controller.ControllerTests.seed_execution_task(self)
        self.task = server.TASKS[self.task_id]
        self.task["stage"] = "verify"
        self.task["acceptanceMode"] = "manual"
        self.task["source"] = {"type": "text", "text": "已确认的原始需求正文"}
        self.task["execution"].update({
            "status": "complete", "review": {"verdict": "pass", "findings": []},
            "result": {
                "summary": "实施摘要", "issues": [], "blockers": [],
                "verification": [{"check_id": "real-failure", "scope": "feature", "check": "真实失败",
                                  "status": "failed", "evidence": "assertion failed"}],
                "manual_cases": [{"title": "原始必测项", "required": True, "steps": ["复测"], "expected": "正常"}],
            },
            "checkResults": {"can_continue": True},
            "manualCaseRouting": {"stale": True}, "recoveryChoices": {"stale": True},
            "pilotDeliveryErrors": [],
        })
        for field, _, _, _ in server.BASELINE_CHECK_ASSESSORS:
            self.task["execution"][field] = {"stale": True}
        self.task["knowledgeUsageView"] = {"summary": {"verified": 1}}
        self.task["currentSkillResolution"] = {"execution": [{"status": "resolved"}]}
        self.task["plan"]["blockingIssues"] = []
        self.task["deviceAcceptance"] = {
            "status": "passed", "currentCaseDigest": "old", "requiredPlatforms": ["ios"],
            "casePlan": {"maintenanceRecheckRequired": False, "caseIndexes": [0]},
            "runs": [{"id": "old-run", "status": "passed", "cases": []}],
        }

    def test_snapshot_preserves_reading_content_and_raw_evidence_without_fresh_projections(self):
        original = copy.deepcopy(self.task)
        result = server.get_task_snapshot(self.task_id)
        self.assertEqual(result["detailState"], {"status": "pending"})
        for field in ("source", "verification", "git", "discussion"):
            self.assertEqual(result[field], original[field])
        for field in ("result", "review"):
            self.assertEqual(result["execution"][field], original["execution"][field])
        for field in ("knowledgeUsageView", "currentSkillResolution"):
            self.assertNotIn(field, result)
        for field in ("checkResults", "manualCaseRouting", "recoveryChoices", "pilotDeliveryErrors",
                      *(field for field, _, _, _ in server.BASELINE_CHECK_ASSESSORS)):
            self.assertNotIn(field, result["execution"])
        self.assertNotIn("blockingIssues", result["plan"])
        self.assertNotIn("currentCaseDigest", result["deviceAcceptance"])
        self.assertNotIn("requiredPlatforms", result["deviceAcceptance"])
        self.assertNotIn("maintenanceRecheckRequired", result["deviceAcceptance"]["casePlan"])
        self.assertEqual(result["deviceAcceptance"]["runs"], original["deviceAcceptance"]["runs"])
        self.assertEqual(self.task, original)

    def test_snapshot_runs_no_filesystem_git_or_derived_checks(self):
        with contextlib.ExitStack() as stack:
            for target, name in (
                (server, "get_task_copy"), (server, "git_status"), (server, "task_plan_blocking_issues"),
                (server, "refresh_repository_usage"), (server, "skill_resolution"),
                (server.knowledge_usage, "view"), (server.device_acceptance, "decorate"),
                (server.verification_results, "source_fingerprint"), (server.subprocess, "run"),
                (Path, "stat"), (Path, "open"), (Path, "read_text"), (Path, "read_bytes"),
            ):
                stack.enter_context(mock.patch.object(target, name, side_effect=AssertionError(f"snapshot called {name}")))
            snapshot = server.get_task_snapshot(self.task_id)
        self.assertEqual(snapshot["source"]["text"], "已确认的原始需求正文")

    def test_snapshot_is_isolated_and_next_read_uses_latest_task_state(self):
        first = server.get_task_snapshot(self.task_id)
        first["execution"]["result"]["verification"][0]["status"] = "passed"
        self.assertEqual(self.task["execution"]["result"]["verification"][0]["status"], "failed")
        self.task["source"]["text"] = "刚保存的新正文"
        self.assertEqual(server.get_task_snapshot(self.task_id)["source"]["text"], "刚保存的新正文")

    def route(self, path, *, authorized=True):
        replies = []
        handler = types.SimpleNamespace(
            path=path, host_allowed=lambda: True, token_allowed=lambda: authorized,
            send_json=lambda payload: replies.append((200, payload)),
            send_error_json=lambda message, status=400: replies.append((status, {"ok": False, "error": message})),
            send_error=lambda status: replies.append((status, {})),
        )
        server.WorkflowHandler.do_GET(handler)
        return replies

    def test_snapshot_route_uses_light_reader_and_keeps_authentication(self):
        with mock.patch.object(server, "get_task_copy", side_effect=AssertionError("heavy detail used")):
            response = self.route(f"/api/tasks/{self.task_id}/snapshot")
        self.assertEqual(response[0][0], 200)
        self.assertTrue(response[0][1]["ok"])
        self.assertEqual(response[0][1]["task"]["detailState"]["status"], "pending")
        with mock.patch.object(server, "get_task_snapshot", side_effect=AssertionError("unauthorized task read")):
            response = self.route(f"/api/tasks/{self.task_id}/snapshot", authorized=False)
        self.assertEqual(response[0][0], 403)

    def test_snapshot_missing_task_is_an_explicit_error(self):
        response = self.route("/api/tasks/00000000-0000-0000-0000-000000000000/snapshot")
        self.assertEqual(response[0][0], 400)
        self.assertFalse(response[0][1]["ok"])
        self.assertIn("任务不存在", response[0][1]["error"])

    def test_full_detail_marks_ready_only_after_derived_checks_finish(self):
        self.task["detailState"] = {"status": "pending"}
        for field, _, _, _ in server.BASELINE_CHECK_ASSESSORS:
            self.task["execution"].pop(field, None)
        ready = server.get_task_copy(self.task_id)
        self.assertEqual(ready["detailState"], {"status": "ready"})
        self.assertFalse(ready["execution"]["checkResults"]["can_continue"])
        self.assertEqual(self.task["detailState"], {"status": "pending"})

    def test_detail_loading_state_is_never_persisted(self):
        self.task["detailState"] = {"status": "ready"}
        with server.LOCK:
            server.save_task_locked(self.task)
        self.assertNotIn("detailState", self.task)
        saved = json.loads(server.task_file(self.task_id).read_text())
        self.assertNotIn("detailState", saved)

    def test_snapshot_does_not_authorize_acceptance_or_commit(self):
        original_approval = copy.deepcopy(self.task["verification"])
        result = server.get_task_snapshot(self.task_id)
        self.assertEqual(result["detailState"]["status"], "pending")
        with self.assertRaises(server.WorkflowError):
            server.approve_manual_verification(self.task_id, [True], "勾选不应跳过失败检查")
        with self.assertRaisesRegex(server.WorkflowError, "人工验收尚未确认"):
            server.require_commit_readiness(self.task)
        self.assertEqual(self.task["verification"], original_approval)
        self.assertEqual(self.task["execution"]["result"]["verification"][0]["status"], "failed")


if __name__ == "__main__":
    unittest.main()
