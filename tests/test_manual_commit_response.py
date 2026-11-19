"""Manual confirmation publishes saved state without repeating page projections.

The fixture runs real Git in an isolated repository. The
HTTP handler is invoked directly; no live service or real task is modified.
"""
import copy
import types
import unittest
from unittest import mock

import test_commit_check_recheck as fixtures

server = fixtures.server


class ManualCommitResponseTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.CommitCheckRecheckTests(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.addCleanup(self.fixture.tearDown)
        self.task_id = self.fixture.ready()
        self.task = server.TASKS[self.task_id]
        self.status = server.git_status(self.fixture.repo)
        self.before = copy.deepcopy(self.task)

    def confirm_route(self):
        replies = []
        handler = types.SimpleNamespace(
            path=f"/api/tasks/{self.task_id}/commit/confirm-manual",
            host_allowed=lambda: True, token_allowed=lambda: True,
            read_json=lambda: {"digest": self.status["digest"]},
            send_json=lambda body: replies.append((200, body)),
            send_error_json=lambda error, status=400: replies.append((status, {"error": error})),
        )
        server.WorkflowHandler.do_POST(handler)
        return replies[0]

    def test_success_returns_pending_snapshot_without_any_full_page_projection(self):
        with mock.patch.object(server, "get_task_copy", side_effect=AssertionError("redundant UI projection")):
            status, reply = self.confirm_route()
        self.assertEqual(status, 200, reply)
        self.assertEqual(reply["commitId"], self.status["head"])
        saved = reply["task"]
        self.assertTrue(saved["git"]["committed"])
        self.assertEqual(saved["detailState"], {"status": "pending"})
        self.assertNotIn("checkResults", saved["execution"])
        self.assertFalse(saved["verification"]["approved"])
        self.assertEqual(saved["execution"]["result"]["verification"], self.before["execution"]["result"]["verification"])
        self.assertEqual(saved["execution"]["taskChangedFileFingerprints"], self.before["execution"]["taskChangedFileFingerprints"])
        self.assertEqual(server.git_status(self.fixture.repo)["head"], self.status["head"])

    def test_saved_pass_projection_does_not_clear_a_failure_when_recording_head(self):
        self.task["execution"]["checkResults"] = {"can_continue": True, "items": []}
        self.task["execution"]["result"]["verification"].append({
            "check_id": "real.compile", "check": "Compilation", "scope": "Feature",
            "status": "failed", "command": "compile", "evidence": "CS0103", "result": "Compiler error"})
        with mock.patch.object(server, "get_task_copy", side_effect=AssertionError("redundant UI projection")):
            status, reply = self.confirm_route()
        self.assertEqual(status, 200, reply)
        self.assertTrue(server.TASKS[self.task_id]["git"]["committed"])
        self.assertEqual(reply["task"]["execution"]["result"]["verification"][-1]["status"], "failed")
        self.assertEqual(reply["task"]["execution"]["result"]["verification"][-1]["evidence"], "CS0103")
        self.assertNotIn("checkResults", reply["task"]["execution"])
        self.assertFalse(server.TASKS[self.task_id]["verification"]["approved"])
        with self.assertRaisesRegex(server.WorkflowError, "Compilation"):
            server.require_commit_readiness(server.get_task_copy(self.task_id))

    def during_commit_message(self, change):
        command_ok = server.command_ok
        def inspect(command, *args, **kwargs):
            result = command_ok(command, *args, **kwargs)
            if command[:3] == ["git", "show", "-s"]:
                change()
            return result
        return mock.patch.object(server, "command_ok", side_effect=inspect)

    def test_new_failure_during_head_read_is_preserved_and_prevents_registration(self):
        def concurrent_failure():
            server.TASKS[self.task_id]["execution"]["result"]["verification"].append({
                "check_id": "new.failure", "status": "failed", "scope": "current", "evidence": "new regression"})
        with self.during_commit_message(concurrent_failure):
            status, reply = self.confirm_route()
        self.assertEqual(status, 400)
        self.assertIn("检查结果已变化", reply["error"])
        live = server.TASKS[self.task_id]
        self.assertFalse(live["git"]["committed"])
        self.assertEqual(live["execution"]["result"]["verification"][-1]["check_id"], "new.failure")

    def test_new_worktree_content_during_head_read_prevents_registration(self):
        def concurrent_edit():
            self.fixture.write(self.fixture.code_path, "class UnreviewedEdit {}\n")
        with self.during_commit_message(concurrent_edit):
            status, reply = self.confirm_route()
        self.assertEqual(status, 400)
        self.assertIn("Git 版本已变化", reply["error"])
        self.assertFalse(server.TASKS[self.task_id]["git"]["committed"])


if __name__ == "__main__":
    unittest.main()
