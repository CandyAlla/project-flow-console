"""Real repository/task persistence for source-bound interruption checkpoints."""
import json
import unittest
from unittest import mock

import execution_checkpoint as checkpoint
import test_controller as fixture
from test_app_server_output_recovery import FakeAppClient


server = fixture.server


class ExecutionCheckpointIntegrationTests(unittest.TestCase):
    setUp = fixture.ControllerTests.setUp
    tearDown = fixture.ControllerTests.tearDown
    seed_execution_task = fixture.ControllerTests.seed_execution_task

    def begin(self):
        task_id = self.seed_execution_task()
        prompt, state = checkpoint.prepare(server, task_id, "review", "Review this candidate.", self.repo,
            checks=[{"check_id": "review-code", "scope": "Current candidate"}])
        self.assertIsNotNone(state)
        self.assertEqual(prompt, "Review this candidate.")
        self.assertTrue(checkpoint.controller_start(server, task_id, "original-run", state))
        return task_id, state

    def receipt(self, task_id, *, before_complete=None):
        item = {"id": "observed-command", "type": "command_execution", "command": "git diff --check"}
        self.assertTrue(checkpoint.controller_event(server, task_id, "original-run",
            {"type": "item.started", "item": item}, self.repo))
        if before_complete:
            before_complete()
        item = {**item, "exit_code": 1, "aggregated_output": "Failure remains; do not discard."}
        self.assertTrue(checkpoint.controller_event(server, task_id, "original-run",
            {"type": "item.completed", "item": item}, self.repo))
        with server.mutate_task(task_id) as task:
            checkpoint.finish(task["execution"], "original-run", "interrupted", server.now_iso())

    def test_saved_receipt_resumes_and_source_change_invalidates_it(self):
        task_id, state = self.begin()
        self.receipt(task_id)
        task = server.get_task_copy(task_id)
        # A real on-disk task save, not an in-memory continuation, carries the receipt.
        saved = json.loads((server.task_dir(task_id) / "task.json").read_text())
        self.assertEqual(saved["execution"]["runCheckpoints"]["review"]["commands"][0]["exitCode"], 1)
        prompt, _ = checkpoint.prepare(server, task_id, "review", "Review this candidate.", self.repo,
                                      checks=state["requested"])
        self.assertIn("<execution-checkpoint>", prompt)
        self.assertIn("Failure remains", prompt)
        (self.repo / "README.md").write_text("a changed source candidate\n")
        prompt, _ = checkpoint.prepare(server, task_id, "review", "Review this candidate.", self.repo,
                                      checks=state["requested"])
        self.assertNotIn("<execution-checkpoint>", prompt)
        self.assertEqual(server.get_task_copy(task_id)["execution"].get("result"), task["execution"].get("result"))

    def test_concurrent_edit_during_command_is_retained_but_not_reused(self):
        task_id, state = self.begin()
        self.receipt(task_id, before_complete=lambda: (self.repo / "README.md").write_text("edit during check\n"))
        checkpoint_record = server.get_task_copy(task_id)["execution"]["runCheckpoints"]["review"]
        self.assertEqual(checkpoint_record["commands"][0]["freshness"], "unknown")
        prompt, _ = checkpoint.prepare(server, task_id, "review", "Review this candidate.", self.repo,
                                      checks=state["requested"])
        self.assertNotIn("<execution-checkpoint>", prompt)

    def test_cli_runner_records_work_before_disconnection(self):
        task_id = self.seed_execution_task()
        output = self.root / "interrupted-report.json"
        command = ["/test/codex", "exec", "--json", "--output-schema",
                   str(server.SCHEMA_ROOT / "execution.schema.json"), "-o", str(output), "Continue."]
        item = {"id": "cli-observed", "type": "command_execution", "command": "git diff --check"}
        events = [{"type": "thread.started", "thread_id": "checkpoint-thread"},
                  {"type": "item.started", "item": item},
                  {"type": "item.completed", "item": {**item, "exit_code": 1, "aggregated_output": "Real failure"}},
                  {"type": "turn.failed", "error": {"message": "stream disconnected"}}]
        process = mock.Mock()
        process.stdout = iter(json.dumps(event) + "\n" for event in events)
        process.stderr = iter(["stream disconnected\n"])
        process.wait.return_value = 1
        real_popen = server.subprocess.Popen
        def launch(args, *positional, **kwargs):
            return process if args[0] == "/test/codex" else real_popen(args, *positional, **kwargs)
        with mock.patch.object(server, "CODEX_BIN", "/test/codex"), \
                mock.patch.object(server, "shared_memory_context", return_value=""), \
                mock.patch.object(server, "codex_process_spec", side_effect=lambda args, **_: (args, None)), \
                mock.patch.object(server.codex_connections, "background_execution_options",
                                  return_value={"structuredOutput": "schema", "multiAgent": False}), \
                mock.patch.object(server.subprocess, "Popen", side_effect=launch):
            with self.assertRaises(server.ExecutionServiceError):
                server.run_codex_structured(task_id, "execution", command, self.repo, output, "execution")
        record = server.get_task_copy(task_id)["execution"]["runCheckpoints"]["execution"]
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["commands"][0]["freshness"], "current")
        self.assertEqual(record["commands"][0]["exitCode"], 1)
        prompt, _ = checkpoint.prepare(server, task_id, "execution", "Continue.", self.repo)
        self.assertIn("Real failure", prompt)

    def test_app_server_runner_records_work_before_disconnection(self):
        task_id = self.seed_execution_task()
        with server.mutate_task(task_id) as task:
            task["sessions"]["app"] = "checkpoint-thread"
            task["app"].update(status="ready", threadId="checkpoint-thread", connectionMode="api")
        item = {"id": "app-observed", "type": "commandExecution", "command": "git diff --check"}
        def event(method, value):
            return {"method": method, "params": {"threadId": "checkpoint-thread", "turnId": "current-turn", "item": value}}
        client = FakeAppClient([event("item/started", item),
            event("item/completed", {**item, "exitCode": 1, "aggregatedOutput": "App failure"}),
            {"method": "app-server/closed", "params": {"message": "connection reset"}}])
        with mock.patch.object(server, "CODEX_BIN", "/test/codex"), \
                mock.patch.object(server, "shared_memory_context", return_value=""), \
                mock.patch.object(server, "_ensure_task_app_thread", return_value=server.get_task_copy(task_id)), \
                mock.patch.object(server, "AppServerClient", return_value=client), \
                mock.patch.object(server.codex_connections, "background_execution_options",
                                  return_value={"structuredOutput": "schema", "multiAgent": False}):
            with self.assertRaises(server.ExecutionServiceError):
                server.run_app_server_structured(task_id, "execution", "Continue.", self.repo,
                    server.SCHEMA_ROOT / "execution.schema.json", timeout_seconds=2,
                    timeout_label="执行", allow_docs_root=False)
        record = server.get_task_copy(task_id)["execution"]["runCheckpoints"]["execution"]
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["commands"][0]["freshness"], "current")
        prompt, _ = checkpoint.prepare(server, task_id, "execution", "Continue.", self.repo)
        self.assertIn("App failure", prompt)


if __name__ == "__main__":
    unittest.main()
