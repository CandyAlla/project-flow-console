"""Local timing and event aggregation must not grant review or release authority."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import candidate_observation
import check_dependencies as dependencies
import execution_checkpoint as checkpoint
import run_observation as timing
from scripts import jambus_regression
import task_rules
import test_app_server_output_recovery as app
import test_check_dependencies as dependency_fixture
import test_codex_execution_recovery as cli

server = cli.server


class CheckpointStorageTests(unittest.TestCase):
    def test_v1_and_v2_have_same_coverage_with_one_shared_receipt(self):
        request = [{"id": str(i)} for i in range(65)]
        rows = [dict(row, status="passed" if row["id"] != "3" else "failed") for row in request]
        receipt = dict(runId="run", sessionSlot="review", finishedAt="end", toolCompletions=3,
                       reportBasis={"evidence": "X" * 12000})
        basis = {"head": "verified"}
        def create(version):
            state = {}
            checkpoint.start(state, "run", "review", basis, request, "now")
            state["runCheckpoints"]["review"]["version"] = version
            self.assertTrue(checkpoint.record_coverage(state, "run", rows, basis, "result", receipt=receipt))
            checkpoint.finish(state, "run", "interrupted", "stop")
            return json.loads(json.dumps(state))
        def view(state):
            return checkpoint.resume_view(state, "review", basis, request)
        old, current = create(1), create(2)
        self.assertEqual(view(old), view(current))
        self.assertEqual(view(current)["remaining"], [{"id": "3"}])
        self.assertLess(len(json.dumps(current)), len(json.dumps(old)) / 10)
        record = current["runCheckpoints"]["review"]
        self.assertEqual(len(record["receipts"]), 1)
        key = record["coverage"][0]["receiptDigest"]
        record["receipts"][key]["runId"] = "other"
        self.assertEqual(view(current)["remaining"], request)
        del record["receipts"][key]
        self.assertFalse(view(current)["reviewed"])


class DependencyTests(unittest.TestCase):
    setUp = dependency_fixture.CheckDependenciesTests.setUp
    git = dependency_fixture.CheckDependenciesTests.git

    def task(self):
        contract = dependency_fixture.CheckDependenciesTests.task(self, ["src"])["ruleContract"]
        check = contract["checks"][0]
        checks = [dict(check, check_id="check" + str(i), scope="scope " + str(i),
                       input_dependencies={"complete": True, "paths": paths})
                  for i, paths in enumerate([["src"], ["src/missing"], ["Doc", "src/logic.cs"], ["Doc"]])]
        task = {}
        task_rules.update_from_discussion(task, {"rule_contract": {"rules": contract["rules"], "checks": checks}}, "now")
        task["plan"] = {"ruleContractDigest": task_rules.current_digest(task)}
        task_rules.confirm(task, "approved")
        return task

    def test_coalesced_traversal_still_observes_ignored_files_missing_children_and_later_changes(self):
        task = self.task()
        old = dependencies.observe(task, self.root)
        self.assertEqual(len(old), 4)
        with mock.patch.object(dependencies, "_working_manifest", wraps=dependencies._working_manifest) as reads:
            self.assertEqual(old, dependencies.observe(task, self.root, checkpoint=True))
            self.assertEqual(reads.call_count, 2)
            (self.root / "src" / "new.ignored").write_text("changed")
            new = dependencies.observe(task, self.root, checkpoint=True)
            self.assertEqual(reads.call_count, 4)
        self.assertEqual(new, dependencies.observe(task, self.root))
        self.assertEqual(sum(new[key] != old[key] for key in old), 1)
        (self.root / "src" / "missing").write_text("now available")
        latest = dependencies.observe(task, self.root, checkpoint=True)
        self.assertEqual(latest, dependencies.observe(task, self.root))
        self.assertEqual(sum(new[key] != latest[key] for key in new), 2)

    def test_ambiguous_snapshot_does_not_authorize_any_reuse(self):
        with mock.patch.object(dependencies, "manifest", side_effect=ValueError("race")) as read:
            observed = dependencies.observe(self.task(), self.root, checkpoint=True)
        self.assertEqual(read.call_count, 1)
        self.assertEqual(len(observed), 4)
        for value in observed.values():
            self.assertNotIn("dependency_revision", value)
            self.assertEqual(value["error"], "race")

    def test_combined_limits_do_not_shrink_individually_valid_scopes(self):
        task = self.task()
        expected = dependencies.observe(task, self.root)
        with mock.patch.object(dependencies, "MAX_FILES", 3):
            self.assertEqual(expected, dependencies.observe(task, self.root, checkpoint=True))

    def test_jambus_advisory_reads_the_frozen_bytes_and_cannot_overwrite_review(self):
        task = {"execution": {"review": {"verdict": "needs_fix"}}, "verification": {"approved": False}}
        before = copy.deepcopy(task)
        def evaluate(candidate):
            (self.root / "src/logic.cs").write_text("changed while reviewing")
            self.assertEqual((candidate / "src/logic.cs").read_text(), "original business logic\n")
            return {"status": "failed"}
        with tempfile.TemporaryDirectory() as temp, \
                mock.patch.object(jambus_regression, "FILES", {"a": "src/logic.cs"}), \
                mock.patch.object(jambus_regression, "evaluate", side_effect=evaluate) as check:
            directory = Path(temp)
            candidate_observation.observe(directory, "jambus", self.root, "review-1", "review", "before", task)
            check.assert_called_once()
            path = directory / "jambus-regression-review-1.json"
            row = json.loads(path.read_text())
            self.assertEqual(row["status"], "failed")
            self.assertTrue(row["advisory"] and row["snapshotId"])
            with mock.patch.object(candidate_observation.candidate_snapshot, "capture", side_effect=OSError):
                candidate_observation.observe(directory, "jambus", self.root, "review-1", "review", "before", task)
                candidate_observation.observe(directory, "jambus", self.root, "review-2", "review", "before", task)
            self.assertEqual(json.loads(path.read_text()), row)
            self.assertEqual(json.loads((directory / "jambus-regression-review-2.json").read_text())["status"], "unknown")
        self.assertEqual(task, before)


class RunnerTests(unittest.TestCase):
    setUp = cli.CodexExecutionRecoveryTests.setUp
    tearDown = cli.CodexExecutionRecoveryTests.tearDown
    seed_execution_task = cli.CodexExecutionRecoveryTests.seed_execution_task
    quick_result = cli.CodexExecutionRecoveryTests.quick_result
    run_result = cli.CodexExecutionRecoveryTests.run_result
    payload = cli.CodexExecutionRecoveryTests.payload

    def test_single_save_per_edge_failure_preserved_and_changed_memory_repaired(self):
        for is_app in (False, True):
            task_id = self.seed_execution_task()
            directory = server.task_dir(task_id)
            run = server.knowledge_run_start(task_id, "execution", "", "app-server" if is_app else "cli", self.repo)
            basis = {"head": "A"}
            with server.mutate_task(task_id) as task:
                checkpoint.start(task["execution"], run, "execution", basis, [], "now")
            server.write_run_start(task_id, run, self.repo)
            def send(key, state, code=None):
                item = {"id": key, "type": "commandExecution" if is_app else "command_execution", "command": "git status"}
                if code is not None:
                    item["exitCode" if is_app else "exit_code"] = code
                event = ({"method": "item/" + state, "params": {"item": item}} if is_app
                         else {"type": "item." + state, "item": item})
                server.consume_runner_event(task_id, "execution", "execution", run, event, self.repo, app=is_app)
                return json.loads((directory / "task.json").read_text())
            with mock.patch.object(server, "_persist_task_files", wraps=server._persist_task_files) as save, \
                    mock.patch.object(server, "build_agent_memory", wraps=server.build_agent_memory) as build, \
                    mock.patch.object(checkpoint, "controller_basis", return_value=basis) as observe:
                for i, code in enumerate([1, 0]):
                    key = str(i)
                    started = send(key, "started")
                    self.assertIn(key, started["execution"]["runCheckpoints"]["execution"]["startedCommands"])
                    saved = send(key, "completed", code)
                    self.assertEqual(save.call_count, (i + 1) * 2)
                self.assertEqual(observe.call_count, 4)
                self.assertEqual(build.call_count, 0)
                self.assertEqual([r["exitCode"] for r in saved["execution"]["runCheckpoints"]["execution"]["commands"]], [1, 0])
                memory = server.task_memory_file(task_id)
                original = memory.read_bytes()
                memory.write_bytes(b"{}")
                send("repair", "started")
                self.assertEqual(build.call_count, 1)
                self.assertEqual(memory.read_bytes(), original)
            self.assertEqual(saved["agentMemory"], server.build_agent_memory(saved))

    def test_knowledge_tool_observes_original_version_before_checkpoint_changes(self):
        task_id = self.seed_execution_task()
        run = server.knowledge_run_start(task_id, "execution", "", "cli", self.repo)
        with server.mutate_task(task_id) as task:
            task["knowledgeUsage"]["runs"][-1]["usageIds"] = ["shared-rule"]
        event = {"type": "item.completed", "item": {"id": "receipt", "type": "command_execution",
                 "command": "test", "exit_code": 0}}
        initial = server.knowledge_usage._source_digest(self.repo)
        def edit(*args):
            (self.repo / "README.md").write_text("changed after receipt")
        with mock.patch.object(checkpoint, "event_basis", side_effect=edit):
            server.consume_runner_event(task_id, "execution", "execution", run, event, self.repo)
        saved = server.get_task_state_copy(task_id)["knowledgeUsage"]["runs"][-1]
        self.assertTrue(initial)
        self.assertEqual(saved["tools"][0]["sourceDigest"], initial)
        self.assertNotEqual(initial, server.knowledge_usage._source_digest(self.repo))
        usage = {"checkIds": ["id"]}
        server.knowledge_usage._capture_checks(usage, saved, {"verification": [
            {"check_id": "id", "command": "test", "status": "passed"}]}, self.repo)
        self.assertEqual(usage["checks"][0]["status"], "unverified")
        with mock.patch.object(server.knowledge_usage, "_source_snapshot") as read:
            server.consume_runner_event(task_id, "execution", "execution", run, event, self.repo)
            read.assert_not_called()

    def test_cancel_during_after_snapshot_wins_even_with_valid_result(self):
        task_id = self.seed_execution_task()
        def cancel(directory, project, cwd, run, slot, phase, task):
            if phase == "after":
                server.CANCEL_REQUESTED.add(task_id)
        self.addCleanup(server.CANCEL_REQUESTED.discard, task_id)
        with mock.patch.object(candidate_observation, "observe", side_effect=cancel):
            with self.assertRaisesRegex(server.WorkflowError, "已停止"):
                self.run_result(task_id)
        record = server.get_task_state_copy(task_id)["execution"]["runCheckpoints"]["execution"]
        self.assertEqual(record["status"], "cancelled")
        path = server.task_dir(task_id) / "run-timing.jsonl"
        self.assertEqual(json.loads(path.read_text().splitlines()[-1])["outcome"], "cancelled")

    def test_cli_success_emits_timing_and_boundaries_but_never_text(self):
        task_id = self.seed_execution_task()
        item = {"id": "do-not-log", "type": "command_execution", "command": "git diff --check"}
        self.run_result(task_id, items=[{"type": "item.started", "item": item},
                        {"type": "item.completed", "item": dict(item, exit_code=0)}])
        raw = (server.task_dir(task_id) / "run-timing.jsonl").read_text()
        self.assertNotIn("git diff", raw)
        self.assertNotIn("do-not-log", raw)
        row = json.loads(raw.splitlines()[-1])
        self.assertEqual(row["transport"], "cli")
        self.assertEqual(row["outcome"], "returned")
        self.assertEqual(set(row["snapshots"]), {"before", "after"})
        self.assertEqual(row["snapshots"]["before"]["status"], "captured")
        self.assertIsNone(row["providerEndUnixMs"])
        self.assertIn("stateSaved", row["points"])
        self.assertIn("processExited", row["points"])
        self.assertEqual(len(row["commandEdges"]), 2)
        for edge in row["commandEdges"]:
            self.assertGreaterEqual(edge["eventSaveMs"], 0)
            self.assertGreaterEqual(edge["checkpointLockWaitMs"], 0)
        self.assertEqual(row["spans"]["sourceFingerprint"]["count"], 3)
        self.assertGreaterEqual(row["localTailMs"], 0)


class AppTests(unittest.TestCase):
    base = app.AppServerOutputRecoveryTests
    setUp, tearDown = base.setUp, base.tearDown
    seed_app, seed_execution_task = base.seed_app, base.seed_execution_task
    configure_connections, quick_result = base.configure_connections, base.quick_result
    payload, run_result = base.payload, base.run_result
    item, message, command, completion = base.item, base.message, base.command, base.completion

    def test_only_current_app_turn_contributes_timing_and_receipts(self):
        task_id = self.seed_app()
        item = {"id": "cmd", "type": "commandExecution", "command": "check"}
        started = dict(self.item(item), method="item/started")
        events = [self.command(thread="other"), self.command(turn="old"), started,
                  self.item(dict(item, exitCode=0)), self.message(json.dumps(self.payload())), self.completion()]
        self.run_result(task_id, events)
        row = json.loads((server.task_dir(task_id) / "run-timing.jsonl").read_text().splitlines()[-1])
        self.assertEqual(row["events"], 4)
        self.assertEqual(row["spans"]["notificationQueue"]["count"], 4)
        self.assertEqual(row["spans"]["eventSave"]["count"], 4)
        self.assertIn("turnAccepted", row["points"])
        self.assertEqual(row["transport"], "app-server")
        self.assertEqual(row["commandEdges"][1]["exitCode"], 0)
        self.assertEqual(row["commandEdges"][0]["itemDigest"], row["commandEdges"][1]["itemDigest"])
        self.assertGreaterEqual(row["localTailMs"], 0)


class TimingTests(unittest.TestCase):
    def test_missing_final_worker_save_corrupt_line_and_interrupted_run_are_visible(self):
        with tempfile.TemporaryDirectory() as temp, timing.job(temp, "job"):
            @timing.monitored("cli")
            def run(identity, reply):
                timing.bind(temp, identity, "review", {"runtimeObservability": {
                    "active": {"id": "job", "segments": {"queue_wait_ms": 104}}}})
                timing.point("processSpawned")
                timing.received({"type": "turn.started", "params": "invalid"})
                if reply:
                    timing.received({"type": "item.completed", "item": {"type": "agent_message", "text": "private"}})
                timing.received({"method": "turn/completed", "params": {"turn": "bad"}})
            run("first", True)
            run("last", False)
            path = Path(temp) / "run-timing.jsonl"
            rows = path.read_text().splitlines()
            rows += ["{", json.dumps({"v": 1, "kind": "admitted", "runId": "incomplete"})]
            result = timing.summarize(rows)
            self.assertEqual(result["invalidLines"], 1)
            self.assertEqual(result["unfinished"], ["incomplete"])
            self.assertEqual(result["unconfirmedJobSave"], ["last"])
            group = result["groups"][0]
            self.assertEqual(group["queue"]["count"], 1)
            self.assertEqual(group["replyToJobSaved"]["missing"], 1)
            self.assertEqual(group["previousReplyToLaunch"]["count"], 1)
            self.assertEqual(group["replyToRunnerReturn"]["missing"], 1)
            self.assertNotIn("private", path.read_text())
            timing.job_saved("completed")
            self.assertEqual(timing.summarize(path.read_text().splitlines())["unconfirmedJobSave"], [])

    def test_missing_storage_cannot_change_runner_result_or_error(self):
        with tempfile.TemporaryDirectory() as temp:
            @timing.monitored("cli")
            def run(fail):
                timing.bind(Path(temp) / "absent", "run", "execution", {})
                if fail:
                    raise ValueError("real failure")
                return "unchanged"
            self.assertEqual(run(False), "unchanged")
            with self.assertRaisesRegex(ValueError, "real failure"):
                run(True)
