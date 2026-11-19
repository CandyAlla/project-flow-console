from __future__ import annotations

import copy
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import hub
import server


class ManualCompletionTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="manual-completion-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.task_id = "00000000-0000-0000-0000-000000000081"
        patcher = mock.patch.multiple(
            server, TASKS={}, ACTIVE_THREADS={}, ACTIVE_PROCESSES={},
            ACTIVE_APP_TURNS={}, ACTIVE_APP_CLIENTS={}, CANCEL_REQUESTED=set(),
            AUTO_RECOVERY_OBSERVATIONS={}, CHECKOUT_GIT_OPERATIONS=set(),
            SERVER_SHUTTING_DOWN=threading.Event(), TASK_ROOT=self.root / "tasks",
            RUNTIME_ROOT=self.root, REPO_ROOT=self.root, WORKSPACE_ROOT=self.root,
            PROJECT_ID="manual-completion-check",
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        saver = mock.patch.object(server, "save_task_locked")
        self.save = saver.start()
        self.addCleanup(saver.stop)
        self.seed()

    def seed(self, *, committed: bool = False, device: bool = False) -> dict:
        value = {
            "id": self.task_id, "title": "人工完成保留证据",
            "stage": "verify" if committed else "discuss", "maxStageIndex": 5 if committed else 1,
            "activeJob": None, "jobState": "idle", "archivedAt": "",
            "createdAt": "2026-10-30T10:00:00+08:00", "updatedAt": "2026-10-30T10:00:00+08:00",
            "source": {"type": "paste", "text": "仍未实施的需求"},
            "acceptanceMode": "device_after_commit" if device else "manual_before_commit",
            "acceptancePlatforms": ["android"],
            "discussion": {"status": "ready", "result": {"ready_for_plan": False, "questions": [{"id": "q1"}]}},
            "plan": {"status": "idle", "approved": False},
            "worktree": {"status": "idle", "path": str(self.root)},
            "git": {"committed": committed, "commitId": "original-commit" if committed else "", "entries": [{"path": "uncommitted.cs", "code": " M"}]},
            "verification": {"approved": False, "checks": [False], "note": "未运行真机", "revision": 7},
            "deviceAcceptance": {"status": "pending", "runs": [{"id": "original-run", "status": "pending", "evidence": ["existing-log"]}]},
            "execution": {"status": "idle", "phase": "idle", "result": None,
                          "automaticRecovery": {"enabled": True, "status": "armed", "generation": "original-generation", "transportHistory": [{"error": "historical failure"}]}},
            "knowledge": {"status": "idle", "candidates": [{"id": "candidate-a", "type": "fact", "scope": "project", "title": "已有经验", "content": "保留原始经验", "status": "pending"}]},
            "events": [], "agentMemory": {"sessions": {}, "completedSteps": [], "nextAction": "原始待处理项"},
        }
        server.TASKS[self.task_id] = value
        return value

    @staticmethod
    def evidence(task: dict) -> dict:
        return {key: copy.deepcopy(task.get(key)) for key in (
            "stage", "maxStageIndex", "archivedAt", "source", "discussion", "plan", "worktree", "git",
            "verification", "deviceAcceptance", "acceptanceMode", "acceptancePlatforms", "knowledge",
        )}

    def close(self) -> dict:
        return server.complete_task(self.task_id, "用户要求将这项任务标完成；原验收记录保留")

    def test_completion_does_not_fabricate_implementation_commit_or_device_acceptance(self) -> None:
        for committed, device in ((False, False), (True, True)):
            with self.subTest(committed=committed, device=device):
                original = self.seed(committed=committed, device=device)
                before = self.evidence(original)
                history = copy.deepcopy(original["execution"]["automaticRecovery"]["transportHistory"])
                result = self.close()
                # get_task_copy adds transient read models; persisted evidence
                # must remain byte-for-byte equivalent to the original fields.
                self.assertEqual(self.evidence(server.TASKS[self.task_id]), before)
                self.assertTrue(result["manualCompletion"]["at"])
                self.assertEqual(result["manualCompletion"]["by"], "user")
                self.assertIn("用户要求", result["manualCompletion"]["reason"])
                self.assertFalse(result["execution"]["automaticRecovery"]["enabled"])
                self.assertEqual(result["execution"]["automaticRecovery"]["transportHistory"], history)
                self.assertFalse(result["verification"]["approved"])
                self.assertTrue(result["events"])

    def test_completion_requires_explicit_nonempty_reason(self) -> None:
        for reason in ("", "   \n\t"):
            with self.subTest(reason=reason):
                before = copy.deepcopy(server.TASKS[self.task_id])
                with self.assertRaises(server.WorkflowError):
                    server.complete_task(self.task_id, reason)
                self.assertEqual(server.TASKS[self.task_id], before)

    def test_completion_rejects_running_or_queued_task_and_device_work(self) -> None:
        updates = ({"activeJob": "execution"}, {"jobState": "queued"}, {"jobState": "running"},
                   {"deviceAcceptance": {"status": "running"}}, {"deviceAcceptance": {"status": "queued"}})
        for update in updates:
            with self.subTest(update=update):
                task = self.seed()
                task.update(update)
                before = copy.deepcopy(task)
                with self.assertRaises(server.WorkflowError):
                    self.close()
                self.assertEqual(task, before)

    def test_completion_rejects_live_backend_ownership_when_task_flag_is_stale(self) -> None:
        for owner in ("thread", "process", "app-turn", "git-operation"):
            with self.subTest(owner=owner):
                task = self.seed()
                before = copy.deepcopy(task)
                if owner == "thread":
                    server.ACTIVE_THREADS[self.task_id] = mock.Mock(is_alive=mock.Mock(return_value=True))
                elif owner == "process":
                    server.ACTIVE_PROCESSES[self.task_id] = mock.Mock(poll=mock.Mock(return_value=None))
                elif owner == "app-turn":
                    server.ACTIVE_APP_TURNS[self.task_id] = {"turnId": "live-turn"}
                else:
                    server.CHECKOUT_GIT_OPERATIONS.add(str(self.root.resolve()))
                try:
                    with self.assertRaises(server.WorkflowError):
                        self.close()
                    self.assertEqual(task, before)
                finally:
                    server.ACTIVE_THREADS.clear()
                    server.ACTIVE_PROCESSES.clear()
                    server.ACTIVE_APP_TURNS.clear()
                    server.CHECKOUT_GIT_OPERATIONS.clear()

    def test_idempotent_completion_preserves_original_reason_timestamp_and_event(self) -> None:
        first = self.close()
        event_count = len(first["events"])
        with mock.patch.object(server, "now_iso", return_value="2099-01-01T00:00:00Z"):
            repeated = server.complete_task(self.task_id, "后续重复请求")
        self.assertEqual(repeated["manualCompletion"], first["manualCompletion"])
        self.assertEqual(len(repeated["events"]), event_count)

    def test_reopen_preserves_evidence_and_never_rearms_automatic_recovery(self) -> None:
        self.seed(committed=True, device=True)
        closed = self.close()
        before = self.evidence(closed)
        reopened = server.reopen_task(self.task_id)
        self.assertFalse(server.manual_completion_active(reopened))
        self.assertEqual(self.evidence(reopened), before)
        self.assertFalse(reopened["execution"]["automaticRecovery"]["enabled"])
        self.assertEqual(server.task_state(reopened), "attention")
        self.assertEqual(hub.task_state(reopened), "attention")

    def test_reopen_is_idempotent_and_does_not_change_ordinary_task(self) -> None:
        before = copy.deepcopy(server.TASKS[self.task_id])
        result = server.reopen_task(self.task_id)
        self.assertFalse(server.manual_completion_active(result))
        self.assertEqual(server.TASKS[self.task_id], before)

    def test_state_and_summary_are_consistent_without_changing_acceptance_evidence(self) -> None:
        self.seed(committed=True, device=True)
        task = self.close()
        summary = server.task_summary(task)
        self.assertEqual(summary["state"], "done")
        self.assertEqual(hub.task_state(task), "done")
        self.assertEqual(summary["manualCompletion"], task["manualCompletion"])
        self.assertTrue(summary["committed"])
        self.assertFalse(summary["verificationApproved"])
        ordinary = self.seed()
        self.assertEqual(server.task_summary(ordinary)["manualCompletion"], {})

    def test_running_and_archived_states_are_not_hidden_by_manual_completion(self) -> None:
        task = self.close()
        for update, expected in (({"activeJob": "execution", "jobState": "queued"}, "queued"),
                                 ({"activeJob": "execution", "jobState": "running"}, "running"),
                                 ({"archivedAt": "2026-10-30T12:00:00Z"}, "archived")):
            with self.subTest(update=update):
                value = {**task, **update}
                self.assertEqual(server.task_state(value), expected)
                self.assertEqual(hub.task_state(value), expected)

    def test_closed_task_cannot_launch_or_continue_development(self) -> None:
        task = self.close()
        target = mock.Mock()
        with self.assertRaises(server.WorkflowError):
            server.launch_job(self.task_id, "execution", target)
        target.assert_not_called()
        self.assertFalse(server.ACTIVE_THREADS)
        with self.assertRaises(server.WorkflowError):
            server.ensure_flow_action_allowed(task, "discussion")
        self.assertFalse(server.automatic_recovery_authorized(task))

    def test_manual_completion_cannot_satisfy_knowledge_generation_gate(self) -> None:
        for committed in (False, True):
            with self.subTest(committed=committed):
                self.seed(committed=committed, device=False)
                task = self.close()
                with self.assertRaises(server.WorkflowError):
                    server.validate_knowledge_gate(task)

    def test_restart_preserves_closure_and_does_not_rearm_stale_recovery(self) -> None:
        task = self.close()
        task["execution"].update(status="interrupted", phase="review", error="transport interrupted")
        task["execution"]["automaticRecovery"].update(enabled=True, status="retry_scheduled")
        directory = server.TASK_ROOT / self.task_id
        directory.mkdir(parents=True)
        (directory / "task.json").write_text(json.dumps(task), encoding="utf-8")
        server.TASKS.clear()
        with mock.patch.object(server, "persist_agent_memory"), mock.patch.object(server, "launch_job") as launch:
            server.load_tasks()
        recovered = server.TASKS[self.task_id]
        self.assertTrue(server.manual_completion_active(recovered))
        self.assertFalse(recovered["execution"]["automaticRecovery"]["enabled"])
        self.assertFalse(server.automatic_recovery_authorized(recovered))
        launch.assert_not_called()

    def start_http(self) -> str:
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.WorkflowHandler)
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return f"http://127.0.0.1:{httpd.server_address[1]}"

    def request(self, base: str, suffix: str, payload: dict | None = None, *, method: str = "POST") -> tuple[int, dict]:
        request = Request(base + suffix, data=json.dumps(payload or {}).encode() if method == "POST" else None,
                          method=method, headers={"Content-Type": "application/json", "X-Requirement-Flow-Token": server.SESSION_TOKEN})
        try:
            with urlopen(request, timeout=3) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            with error:
                return error.code, json.load(error)

    def test_http_complete_read_reopen_and_existing_knowledge_review(self) -> None:
        base = self.start_http()
        path = f"/api/tasks/{self.task_id}"
        code, closed = self.request(base, path + "/complete", {"reason": "用户明确关单，不改验收结果"})
        self.assertEqual(code, 200)
        self.assertTrue(closed["task"]["manualCompletion"]["at"])
        code, read = self.request(base, path, method="GET")
        self.assertEqual(code, 200)
        self.assertFalse(read["task"]["git"]["committed"])
        self.assertFalse(read["task"]["verification"]["approved"])
        code, reviewed = self.request(base, path + "/knowledge/candidate-a/review", {"decision": "approved"})
        self.assertEqual(code, 200)
        self.assertEqual(reviewed["task"]["knowledge"]["candidates"][0]["status"], "approved")
        code, reopened = self.request(base, path + "/reopen")
        self.assertEqual(code, 200)
        self.assertFalse(server.manual_completion_active(reopened["task"]))

    def test_http_closed_task_rejects_development_and_acceptance_before_handlers(self) -> None:
        self.close()
        base = self.start_http()
        path = f"/api/tasks/{self.task_id}"
        for action in ("discussion", "execute", "knowledge", "verification", "device-acceptance/start",
                       "device-acceptance/review", "execution/retry-transport", "commit/recheck"):
            with self.subTest(action=action):
                before = copy.deepcopy(server.TASKS[self.task_id])
                code, body = self.request(base, path + "/" + action)
                self.assertGreaterEqual(code, 400)
                self.assertIn("重新打开", body.get("error", ""))
                self.assertEqual(server.TASKS[self.task_id], before)


if __name__ == "__main__":
    unittest.main()
