"""Exercise the real controller in isolated repositories with fake model transports."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import run_observation
import shadow_observation as shadow
from shadow_verification import Journal, digest
import test_app_server_output_recovery as app
import test_codex_execution_recovery as cli
import test_structured_output_recovery as recheck

server = cli.server


class ControllerCase(unittest.TestCase):
    def fixture(self, cls):
        case = cls(methodName="runTest")
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.addCleanup(case.tearDown)
        return case


class ShadowIntegrationTests(ControllerCase):
    def setUp(self):
        self.sink = mock.Mock()
        for name in ("begin", "identity", "event", "output", "validated", "finish", "disposition"):
            patch = mock.patch.object(shadow, name, getattr(self.sink, name))
            patch.start()
            self.addCleanup(patch.stop)

    def test_timing_only_measurement_cannot_emit_orphaned_facts(self):
        @run_observation.monitored("cli")
        def measure(directory):
            run_observation.bind(directory, "run", "execution", {"id": "task"})
            run_observation.shadow_event(shadow.identity, "run", "thread")
            run_observation.shadow_event(shadow.event, "run", {"type": "turn.completed"}, None, None)
            run_observation.output_file(directory / "missing", exit_code=0)
            run_observation.emit_output()
            run_observation.persisted("run", "completed")

        with tempfile.TemporaryDirectory() as root:
            measure(Path(root))
            self.assertTrue((Path(root) / "run-timing.jsonl").is_file())
        self.assertEqual(self.sink.mock_calls, [])

    def test_cli_captures_distinct_edges_and_saved_command_without_second_finish(self):
        case = self.fixture(cli.CodexExecutionRecoveryTests)
        task = case.seed_execution_task()
        directory = server.task_dir(task)
        item = {"type": "command_execution", "id": "command-1", "command": "git diff --check"}
        events = [{"type": "item.started", "item": item},
                  {"type": "item.completed", "item": dict(item, exit_code=1, aggregated_output="failure")}]
        saved = []

        def saved_status(*_args, **_kwargs):
            disk = json.loads((directory / "task.json").read_text())
            saved.append((server.LOCK._is_owned(), disk["knowledgeUsage"]["runs"][-1]["status"]))

        self.sink.finish.side_effect = saved_status
        with run_observation.job(directory, "dispatch"), mock.patch.object(
                server.execution_checkpoint, "controller_basis",
                side_effect=[{"head": "A"}, {"head": "A"}, {"head": "B"}]) as read:
            case.run_result(task, items=events)
        self.assertEqual(read.call_count, 3)
        run = server.TASKS[task]["knowledgeUsage"]["runs"][-1]["id"]
        self.sink.begin.assert_called_once_with(directory, server.PROJECT_ID, task, run, "dispatch", "cli", "execution")
        self.sink.identity.assert_called_once_with(directory, run, "fresh-test-thread")
        calls = self.sink.event.call_args_list
        self.assertEqual([call.args[2] for call in calls[1:3]], events)
        self.assertEqual([call.args[3] for call in calls[1:3]], [{"head": "A"}, {"head": "B"}])
        self.assertEqual(calls[-1].args[2]["type"], "turn.completed")
        self.sink.output.assert_called_once_with(directory, run, case.root / "result.json",
                                                exit_code=0, thread_id="fresh-test-thread")
        self.assertEqual(saved, [(False, "completed")])
        self.assertEqual(self.sink.finish.call_args.args, (directory, run, "completed"))
        record = self.sink.finish.call_args.kwargs["checkpoint"]
        self.assertEqual((record["runId"], record["stage"], record["status"]), (run, "execution", "completed"))
        self.assertEqual(record["commands"], [{"runId": run, "eventId": "command-1", "command": item["command"],
            "exitCode": 1, "outputDigest": hashlib.sha256(b"failure").hexdigest(), "freshness": "unknown"}])
        self.assertFalse(server.TASKS[task]["verification"]["approved"])

    def test_cli_cancel_after_exit_preserves_exit_and_cancellation(self):
        case = self.fixture(cli.CodexExecutionRecoveryTests)
        task = case.seed_execution_task()

        def stop(_directory, _project, _cwd, _run, _slot, phase, _task):
            if phase == "after":
                server.CANCEL_REQUESTED.add(task)

        with mock.patch.object(server.candidate_observation, "observe", side_effect=stop):
            with self.assertRaisesRegex(server.WorkflowError, "已停止"):
                case.run_result(task)
        self.sink.output.assert_called_once()
        self.assertEqual(self.sink.output.call_args.kwargs["exit_code"], 0)
        self.sink.finish.assert_called_once()
        self.assertEqual(self.sink.finish.call_args.args[2], "cancelled")
        self.assertEqual(self.sink.finish.call_args.kwargs["checkpoint"]["status"], "cancelled")

    def test_missing_cli_output_is_observed_after_message_recovery(self):
        case = self.fixture(recheck.StructuredOutputRecoveryTests)
        task = case.seed()
        contents = []
        self.sink.output.side_effect = lambda _dir, _run, path, **kwargs: contents.append(json.loads(path.read_text()))
        with case.cli([lambda: (None, case.report())]):
            self.assertFalse(server.recheck_execution_blockers(task, ""))
        self.assertEqual(len(contents), 1)
        self.assertEqual(contents[0]["can_continue"], False)
        self.assertEqual(self.sink.finish.call_args.args[2], "completed")
        self.assertFalse(server.TASKS[task]["verification"]["approved"])

    def test_rejected_candidate_recorded_only_after_diagnostic_saved(self):
        case = self.fixture(recheck.StructuredOutputRecoveryTests)
        task = case.seed()
        saved = []

        def rejected(directory, run, decision):
            disk = json.loads((directory / "task.json").read_text())
            row = disk["execution"]["recheckDiagnostics"]
            saved.append((server.LOCK._is_owned(), row["run"]["runId"], row["status"]))
            raise OSError("unavailable shadow storage")

        self.sink.disposition.side_effect = rejected
        with case.cli([lambda: (case.report(invalid=True, negative=True), case.report())]):
            with self.assertRaises(server.ExecutionServiceError) as error:
                server.recheck_execution_blockers(task, "")
        self.assertEqual(error.exception.code, "structured_output")
        run = self.sink.begin.call_args.args[3]
        self.sink.disposition.assert_called_once_with(server.task_dir(task), run, "rejected")
        self.assertEqual(saved, [(False, run, "rejected")])
        self.assertEqual(self.sink.finish.call_args.args[2], "failed")
        self.assertTrue(server.recheck_rejections.pending_checks(server.TASKS[task]["execution"]))

    def test_app_filters_other_turns_and_keeps_interrupted_turn_separate_from_runner_status(self):
        case = self.fixture(app.AppServerOutputRecoveryTests)
        task = case.seed_app()
        completion = case.completion()
        completion["params"]["turn"]["status"] = "interrupted"
        current = [case.command(), case.message(json.dumps(case.payload())), completion]
        with self.assertRaisesRegex(server.WorkflowError, "已停止"):
            case.run_result(task, [case.command(thread="wrong"), case.command(turn="old"), *current])
        directory = server.task_dir(task)
        run = server.TASKS[task]["knowledgeUsage"]["runs"][-1]["id"]
        self.sink.identity.assert_called_once_with(directory, run, "current-thread", "current-turn")
        self.assertEqual([call.args[2] for call in self.sink.event.call_args_list], current)
        self.sink.output.assert_called_once()
        self.assertEqual(self.sink.output.call_args.kwargs, {"thread_id": "current-thread",
                         "turn_id": "current-turn", "turn_status": "interrupted"})
        self.sink.finish.assert_called_once()
        self.assertEqual(self.sink.finish.call_args.args, (directory, run, "failed"))

    def test_app_success_and_error_survive_failing_sink(self):
        case = self.fixture(app.AppServerOutputRecoveryTests)
        task = case.seed_app()
        for hook in ("begin", "identity", "event", "output", "finish"):
            getattr(self.sink, hook).side_effect = RuntimeError("sink unavailable")
        result, _ = case.run_result(task, [case.command(), case.message(json.dumps(case.payload())), case.completion()])
        self.assertEqual(result, (case.payload(), "current-thread"))
        with self.assertRaisesRegex(server.WorkflowError, "没有工具完成记录"):
            case.run_result(task, [case.message(json.dumps(case.payload())), case.completion()])
        self.assertEqual([call.args[2] for call in self.sink.finish.call_args_list], ["completed", "failed"])
        self.assertFalse(server.TASKS[task]["verification"]["approved"])

    def test_unwind_without_persisted_terminal_cannot_signal_success(self):
        case = self.fixture(cli.CodexExecutionRecoveryTests)
        task = case.seed_execution_task()
        with mock.patch.object(server.candidate_observation, "observe", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                case.run_result(task)
        self.sink.finish.assert_called_once()
        self.assertEqual(self.sink.finish.call_args.args[2], "interrupted")
        self.sink.output.assert_not_called()


class RealJournalTests(ControllerCase):
    def read_run(self, task):
        self.assertTrue(shadow.drain())
        directory = server.task_dir(task)
        run = server.TASKS[task]["knowledgeUsage"]["runs"][-1]["id"]
        with contextlib.closing(Journal(directory / shadow.NAME, readonly=True)) as journal:
            report = journal.latest(run)
            rows = [json.loads(raw) for raw in journal.freeze(run)[2]]
        self.assertEqual(report["authority"], "none")
        self.assertEqual(report["evidence"], "incomplete")
        self.assertIn("release_not_evaluated", report["gaps"])
        self.assertFalse(report["issues"])
        self.assertEqual(report["commands"], 1)
        self.assertTrue(report["checkpoint"])
        self.assertFalse(server.TASKS[task]["verification"]["approved"])
        return report, {row["phase"]: row for row in rows}

    @mock.patch.dict(os.environ, PROJECT_FLOW_SHADOW="1")
    def test_cli_journal_preserves_write_observation_and_failed_command_without_text(self):
        case = self.fixture(cli.CodexExecutionRecoveryTests)
        task = case.seed_execution_task()
        directory = server.task_dir(task)
        (case.repo / "README.md").write_text("test modification\n")
        before = server.worktree_change_snapshot(case.repo)
        change = {"type": "file_change", "id": "file", "changes": [{"path": "README.md"}]}
        item = {"type": "command_execution", "id": "cmd", "command": "git diff --check"}
        events = [{"type": "item.started", "item": change},
                  {"type": "item.completed", "item": dict(change, status="completed")},
                  {"type": "item.started", "item": item},
                  {"type": "item.completed", "item": dict(item, status="failed", exit_code=1,
                                                         aggregated_output="private fail detail")}]
        # The CLI fixture normally writes to its shared scratch folder. Real
        # controller receipts are always emitted under the task directory.
        with run_observation.job(directory, "dispatch"), mock.patch.object(case, "root", directory):
            case.run_result(task, items=events)
        report, rows = self.read_run(task)
        self.assertEqual(report["failed"], 1)
        self.assertEqual(rows["write_end"]["fingerprint"], digest(before))
        self.assertEqual(rows["output"]["exit_code"], 0)
        self.assertGreater(report["receiptBytes"], 0)
        for private in ("README.md", "private fail detail", "git diff --check"):
            self.assertNotIn(private, json.dumps(rows))

    @mock.patch.dict(os.environ, PROJECT_FLOW_SHADOW="1")
    def test_app_journal_only_has_current_turn_and_no_authority(self):
        case = self.fixture(app.AppServerOutputRecoveryTests)
        task = case.seed_app()
        item = {"id": "cmd", "type": "commandExecution", "command": "git diff --check"}
        events = [case.command(turn="wrong"), dict(case.item(item), method="item/started"),
                  case.item(dict(item, status="completed", exitCode=0, aggregatedOutput="ok")),
                  case.message(json.dumps(case.payload())), case.completion()]
        with run_observation.job(server.task_dir(task), "dispatch"):
            case.run_result(task, events)
        report, rows = self.read_run(task)
        self.assertEqual(report["terminal"], "completed")
        for phase in ("identity", "start", "end", "turn", "output"):
            self.assertEqual(rows[phase]["turn"], digest("current-turn"))
            self.assertEqual(rows[phase]["thread"], digest("current-thread"))

        events[-1]["params"]["turn"]["status"] = "interrupted"
        with run_observation.job(server.task_dir(task), "next-dispatch"):
            with self.assertRaisesRegex(server.WorkflowError, "已停止"):
                case.run_result(task, events)
        interrupted, rows = self.read_run(task)
        self.assertEqual(rows["turn"]["status"], "interrupted")
        self.assertEqual(rows["output"]["turn_status"], "interrupted")
        self.assertEqual(rows["output"]["turn"], digest("current-turn"))
        self.assertEqual(interrupted["terminal"], "failed")
        self.assertEqual(interrupted["observed"], "cancelled")
