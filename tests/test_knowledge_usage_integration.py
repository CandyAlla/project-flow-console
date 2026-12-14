from __future__ import annotations

import copy
import json
from pathlib import Path
import unittest
from unittest import mock

import hub
import test_controller as controller_helpers
from test_app_server_output_recovery import FakeAppClient
import test_codex_execution_recovery as recovery_helpers


server = controller_helpers.server


class KnowledgeUsageIntegrationTests(unittest.TestCase):
    def setUp(self):
        controller_helpers.ControllerTests.setUp(self)
        # These cases exercise shared Memory Hub records, independently of the
        # developer's currently selected project and repository-memory policy.
        patcher = mock.patch.dict(server.PROJECT_PROFILE, {"knowledgeRepository": {"enabled": False}})
        patcher.start()
        self.addCleanup(patcher.stop)

    tearDown = controller_helpers.ControllerTests.tearDown
    seed_execution_task = controller_helpers.ControllerTests.seed_execution_task
    quick_result = controller_helpers.ControllerTests.quick_result

    def memory(self, content: str = "Inspect the adapter dependency separately.") -> dict:
        return {"id": "shared-adapter-rule", "title": "Adapter integration rule", "content": content,
                "kind": "acceptance", "scope": "project", "status": "active", "appliesTo": ["New adapters"]}

    def recall(self, task_id: str, *, content: str | None = None) -> tuple[str, str]:
        client = mock.Mock()
        client.search.return_value = [self.memory(content)] if content else [self.memory()]
        with mock.patch.object(server, "MemoryClient", return_value=client), \
                mock.patch.object(server, "MEMORY_SETTINGS", {"enabled": True}), \
                mock.patch.object(server, "PROJECT_KEY", "github.com/example/test"):
            context = server.shared_memory_context(server.get_task_copy(task_id), "execution", "adapter")
        ids = server.knowledge_usage.prompt_usage_ids(server.get_task_copy(task_id), context)
        self.assertTrue(ids)
        return context, ids[0]

    def decision(self, usage_id: str, **overrides) -> dict:
        return {"usage_id": usage_id, "decision": "action", "reason": "This task changes an adapter.",
                "action": "Inspect adapter configuration", "required": True, "plan_ref": "",
                "code_refs": ["README.md:1"], "check_ids": [], "manual_case_ids": [], **overrides}

    def payload(self, usage_id: str, **overrides) -> dict:
        value = recovery_helpers.CodexExecutionRecoveryTests.payload(self)
        value["knowledge_usage"] = [self.decision(usage_id, **overrides)]
        for index, case in enumerate(value["manual_cases"]):
            case["case_id"] = f"manual-{index + 1}"
        return value

    def run_cli(self, task_id: str, prompt: str, payload: dict, *, tools: bool = True,
                start_error: Exception | None = None, read_command: str = ""):
        output = self.root / "usage-output.json"
        command = ["/test/codex", "exec", "--json", "--output-schema",
                   str(server.SCHEMA_ROOT / "execution.schema.json"), "-o", str(output), prompt]
        content = json.dumps(payload)
        events = [{"type": "thread.started", "thread_id": "usage-thread"}]
        if tools:
            events.append({"type": "item.completed", "item": {
                "type": "command_execution", "command": "git diff --check", "exit_code": 0,
                "aggregated_output": "No whitespace errors",
            }})
        if read_command:
            events.append({"type": "item.completed", "item": {
                "id": "observed-read", "type": "command_execution", "command": read_command, "exit_code": 0}})
        events += [{"type": "item.completed", "item": {"type": "agent_message", "text": content}},
                   {"type": "turn.completed", "usage": {"input_tokens": 20, "output_tokens": 8}}]
        process = mock.Mock()
        process.stdout = iter(json.dumps(event) + "\n" for event in events)
        process.stderr = iter(())
        process.wait.return_value = 0
        real_popen = server.subprocess.Popen
        self.last_cli_command = None

        def launch(args, *positional, **kwargs):
            if args[0] != "/test/codex":
                return real_popen(args, *positional, **kwargs)
            self.last_cli_command = args
            if start_error:
                raise start_error
            output.write_text(content, encoding="utf-8")
            return process

        with mock.patch.object(server, "CODEX_BIN", "/test/codex"), \
                mock.patch.object(server, "codex_process_spec", side_effect=lambda cmd, **kw: (cmd, {})), \
                mock.patch.object(server.codex_connections, "background_execution_options", return_value={"structuredOutput": "schema", "multiAgent": True}), \
                mock.patch.object(server.subprocess, "Popen", side_effect=launch):
            return server.run_codex_structured(task_id, "execution", command, self.repo, output, "execution")

    def run_app(self, task_id: str, prompt: str, payload: dict, *, tools: bool = True,
                start_error: Exception | None = None):
        task = server.TASKS[task_id]
        task["sessions"]["app"] = "current-thread"
        task["app"].update({"threadId": "current-thread", "status": "ready"})
        task["execution"].update({"flowMode": "fast", "transport": "app-server"})
        events = []
        if tools:
            events.append({"method": "item/completed", "params": {"threadId": "current-thread", "turnId": "current-turn",
                          "item": {"type": "commandExecution", "command": "git diff --check", "exitCode": 0}}})
        events += [{"method": "item/completed", "params": {"threadId": "current-thread", "turnId": "current-turn",
                    "item": {"type": "agentMessage", "text": json.dumps(payload)}}},
                   {"method": "turn/completed", "params": {"threadId": "current-thread", "turn": {"id": "current-turn", "status": "completed"}}}]
        client = FakeAppClient(events, mode="account")
        if start_error:
            client.request = mock.Mock(side_effect=start_error)
        self.last_app_client = client
        with mock.patch.object(server, "CODEX_BIN", "/test/codex"), \
                mock.patch.object(server, "task_execution_connection", return_value="account"), \
                mock.patch.object(server.codex_connections, "background_execution_options", return_value={"structuredOutput": "schema", "multiAgent": True}), \
                mock.patch.object(server, "_ensure_task_app_thread", return_value=server.get_task_copy(task_id)), \
                mock.patch.object(server, "AppServerClient", return_value=client):
            return server.run_app_server_structured(task_id, "execution", prompt, self.repo,
                server.SCHEMA_ROOT / "execution.schema.json", timeout_seconds=1,
                timeout_label="isolated usage test", allow_docs_root=False)

    def usage_item(self, task_id: str, usage_id: str) -> dict:
        return next(item for item in server.get_task_copy(task_id)["knowledgeUsageView"]["items"] if item["usageId"] == usage_id)

    def seed_action(self, *, refs: list[str] | None = None, manual: bool = False):
        task_id = self.seed_execution_task()
        context, usage_id = self.recall(task_id)
        payload = self.payload(usage_id, code_refs=["README.md:1"] if refs is None else refs,
                               manual_case_ids=["manual-1"] if manual else [])
        run_id = server.knowledge_run_start(task_id, "execution", context, "cli", self.repo)
        server.knowledge_run_status(task_id, run_id, "started")
        server.knowledge_run_output(task_id, run_id, payload, self.repo, "execution")
        task = server.TASKS[task_id]
        task["execution"].update({"status": "complete", "result": payload, "review": {"verdict": "pass"}})
        task["stage"] = "verify"
        return task_id, usage_id

    def test_cli_actual_prompt_and_schema_drive_supplied_ids(self):
        task_id = self.seed_execution_task()
        context, usage_id = self.recall(task_id)
        result, _ = self.run_cli(task_id, "Inspect implementation.\n" + context, self.payload(usage_id))
        self.assertEqual(result["knowledge_usage"][0]["usage_id"], usage_id)
        command = self.last_cli_command
        schema = json.loads(Path(command[command.index("--output-schema") + 1]).read_text())
        self.assertIn("knowledge_usage", schema["required"])
        self.assertIn("case_id", schema["properties"]["manual_cases"]["items"]["required"])
        task = server.get_task_copy(task_id)
        record = task["knowledgeUsage"]["runs"][-1]
        self.assertEqual(record["usageIds"], [usage_id])
        self.assertEqual(record["promptHash"], server.knowledge_usage._hash(command[-1]))
        self.assertEqual(record["status"], "completed")
        self.assertEqual(len(self.usage_item(task_id, usage_id)["providedRounds"]), 1)
        self.assertNotEqual(self.usage_item(task_id, usage_id)["status"], "verified")

    def test_app_actual_submission_enforces_same_usage_schema(self):
        task_id = self.seed_execution_task()
        context, usage_id = self.recall(task_id)
        self.run_app(task_id, "Inspect implementation.\n" + context, self.payload(usage_id))
        params = self.last_app_client.turn_params
        self.assertIn("knowledge_usage", params["outputSchema"]["required"])
        self.assertIn(usage_id, params["input"][0]["text"])
        record = server.get_task_copy(task_id)["knowledgeUsage"]["runs"][-1]
        self.assertEqual(record["promptHash"], server.knowledge_usage._hash(params["input"][0]["text"]))
        self.assertEqual((record["threadId"], record["turnId"]), ("current-thread", "current-turn"))
        self.assertEqual(record["usageIds"], [usage_id])
        self.assertEqual(len(self.usage_item(task_id, usage_id)["providedRounds"]), 1)
        self.assertNotEqual(self.usage_item(task_id, usage_id)["status"], "verified")

    def test_cli_stream_preserves_same_session_read_totals_without_memory_usage(self):
        task_id = self.seed_execution_task()
        payload = recovery_helpers.CodexExecutionRecoveryTests.payload(self)
        for command in ("cat README.md", "sed -n '1,5p' ./README.md"):
            self.run_cli(task_id, "只核对此轮事实", payload, read_command=command)
        first, second = server.get_task_copy(task_id)["knowledgeUsageView"]["runs"][-2:]
        self.assertEqual(first["sessionSourceReads"]["readCount"], 1)
        self.assertEqual(second["sessionSourceReads"], {"readCount": 2, "repeatCount": 1, "truncated": False})
        self.assertEqual(second["sourceReads"]["countsByPath"], {"README.md": 1})
        self.assertEqual(second["promptBytes"], len(self.last_cli_command[-1].encode("utf-8")))
        self.assertEqual(second["reportedTokens"], {"input_tokens": 20, "output_tokens": 8})
        self.assertEqual(second["usageIds"], [])

    def test_failed_launch_and_cancel_before_launch_never_claim_provision(self):
        for mode in ("cli_failure", "app_failure", "cancelled"):
            with self.subTest(mode=mode):
                task_id = self.seed_execution_task()
                context, usage_id = self.recall(task_id)
                if mode == "cancelled":
                    server.CANCEL_REQUESTED.add(task_id)
                with self.assertRaises(server.WorkflowError):
                    if mode == "app_failure":
                        self.run_app(task_id, context, self.payload(usage_id), start_error=server.WorkflowError("turn/start rejected"))
                    else:
                        self.run_cli(task_id, context, self.payload(usage_id), start_error=PermissionError("isolated launch denied"))
                item = self.usage_item(task_id, usage_id)
                self.assertFalse(item["providedRounds"])
                self.assertNotEqual(item["status"], "verified")
                server.CANCEL_REQUESTED.discard(task_id)

    def test_toolless_reports_fail_in_both_transports_and_do_not_adopt(self):
        for transport in ("cli", "app"):
            with self.subTest(transport=transport):
                task_id = self.seed_execution_task()
                context, usage_id = self.recall(task_id)
                runner = self.run_cli if transport == "cli" else self.run_app
                with self.assertRaises(server.WorkflowError):
                    runner(task_id, context, self.payload(usage_id), tools=False)
                item = self.usage_item(task_id, usage_id)
                self.assertTrue(item["providedRounds"])
                self.assertNotEqual(item["decision"], "action")
                self.assertFalse(item.get("implemented"))
                self.assertNotEqual(item["status"], "verified")

    def test_truncated_context_is_not_counted_as_provided(self):
        task_id = self.seed_execution_task()
        context, usage_id = self.recall(task_id)
        payload = recovery_helpers.CodexExecutionRecoveryTests.payload(self)
        with mock.patch.object(server, "knowledge_request_prompt", side_effect=lambda _id, _op, text: text):
            self.run_cli(task_id, context[:context.index("</knowledge-memory>")], payload)
        task = server.get_task_copy(task_id)
        self.assertEqual(task["knowledgeUsage"]["runs"][-1]["usageIds"], [])
        self.assertFalse(self.usage_item(task_id, usage_id)["providedRounds"])

    def test_omitted_supplied_item_leaves_a_visible_contract_gap(self):
        task_id = self.seed_execution_task()
        context, usage_id = self.recall(task_id)
        payload = self.payload(usage_id)
        payload["knowledge_usage"] = []
        try:
            self.run_cli(task_id, context, payload)
        except server.WorkflowError:
            pass  # Rejecting the incomplete report at the boundary is also valid.
        task = server.get_task_copy(task_id)
        item = self.usage_item(task_id, usage_id)
        self.assertNotEqual(item["status"], "verified")
        run = task["knowledgeUsage"]["runs"][-1]
        self.assertTrue(run["status"] == "failed" or task["knowledgeUsageView"]["warnings"],
                        "Silently accepting an empty decision list loses the supplied-item contract.")

    def test_fabricated_usage_id_cannot_create_adoption(self):
        task_id = self.seed_execution_task()
        context, usage_id = self.recall(task_id)
        payload = self.payload("invented-usage-id")
        try:
            self.run_cli(task_id, context, payload)
        except server.WorkflowError:
            pass
        task = server.get_task_copy(task_id)
        self.assertNotIn("invented-usage-id", task["knowledgeUsage"]["items"])
        self.assertNotEqual(self.usage_item(task_id, usage_id)["decision"], "action")
        self.assertTrue(task["knowledgeUsageView"]["warnings"])

    def test_reported_pass_needs_the_actual_matching_command(self):
        task_id = self.seed_execution_task()
        context, usage_id = self.recall(task_id)
        payload = self.payload(usage_id, check_ids=["fixture.static-check.1"])
        self.assertNotEqual(payload["verification"][0]["command"], "git diff --check")
        self.run_cli(task_id, context, payload)
        item = self.usage_item(task_id, usage_id)
        self.assertEqual(item["checks"][0]["status"], "unverified")
        self.assertNotEqual(item["status"], "verified")

    def test_confirm_api_rejects_stale_digest_without_granting_confirmation(self):
        task_id, usage_id = self.seed_action()
        before = copy.deepcopy(server.TASKS[task_id]["verification"])
        handler = server.WorkflowHandler.__new__(server.WorkflowHandler)
        handler.host_allowed = lambda: True
        handler.token_allowed = lambda: True
        handler.send_json = mock.Mock()
        handler.send_error_json = mock.Mock()
        handler.path = f"/api/tasks/{task_id}/knowledge-usage/{usage_id}/confirm"
        handler.read_json = lambda: {"evidenceDigest": "obsolete-page-digest", "note": "Read the file"}
        handler.do_POST()
        handler.send_json.assert_not_called()
        handler.send_error_json.assert_called_once()
        self.assertNotIn("manualConfirmation", self.usage_item(task_id, usage_id))
        self.assertEqual(server.TASKS[task_id]["verification"], before)

    def test_manual_acceptance_does_not_waive_missing_knowledge_evidence(self):
        task_id, usage_id = self.seed_action(refs=["missing.py:1"])
        before = copy.deepcopy(server.TASKS[task_id]["verification"])
        with self.assertRaisesRegex(server.WorkflowError, "沉淀"):
            server.approve_manual_verification(task_id, [True, True, True], "Device checks passed")
        self.assertEqual(server.TASKS[task_id]["verification"], before)
        self.assertEqual(server.TASKS[task_id]["stage"], "verify")
        self.assertNotEqual(self.usage_item(task_id, usage_id)["status"], "verified")

    def test_file_change_cannot_reuse_previous_manual_confirmation(self):
        task_id, usage_id = self.seed_action()
        item = self.usage_item(task_id, usage_id)
        old_digest = item["evidenceDigest"]
        server.confirm_knowledge_usage(task_id, usage_id, {"evidenceDigest": old_digest, "note": "Read original file"})
        before = copy.deepcopy(self.usage_item(task_id, usage_id)["manualConfirmation"])
        self.assertEqual(self.usage_item(task_id, usage_id)["status"], "verified")
        (self.repo / "README.md").write_text("Changed after confirmation\n", encoding="utf-8")
        with self.assertRaises(server.WorkflowError):
            server.confirm_knowledge_usage(task_id, usage_id, {"evidenceDigest": old_digest, "note": "Stale page click"})
        item = self.usage_item(task_id, usage_id)
        self.assertEqual(item["manualConfirmation"], before)
        self.assertEqual(item["status"], "stale")

    def test_confirm_and_original_manual_acceptance_complete_separate_requirements(self):
        task_id, usage_id = self.seed_action(refs=[], manual=True)
        self.assertFalse(server.knowledge_usage.blockers(server.get_task_copy(task_id), "execution"))
        item = self.usage_item(task_id, usage_id)
        server.confirm_knowledge_usage(task_id, usage_id, {"evidenceDigest": item["evidenceDigest"], "note": "Inspected exact referenced file"})
        self.assertFalse(server.TASKS[task_id]["verification"]["approved"])
        self.assertEqual(self.usage_item(task_id, usage_id)["status"], "pending_verification")
        server.approve_manual_verification(task_id, [True, True, True], "Ran the listed device cases")
        self.assertTrue(server.TASKS[task_id]["verification"]["approved"])
        self.assertEqual(self.usage_item(task_id, usage_id)["status"], "verified")

    def test_original_acceptance_finishes_an_independent_reviews_explicit_pending_case(self):
        task_id, usage_id = self.seed_action(refs=[], manual=True)
        context, _ = self.recall(task_id)
        run_id = server.knowledge_run_start(task_id, "review", context, "cli", self.repo)
        server.knowledge_run_status(task_id, run_id, "started")
        server.knowledge_run_event(task_id, run_id, {"type": "item.completed", "item": {
            "type": "command_execution", "command": "cat plan.md", "exit_code": 0,
            "aggregated_output": "Reviewed the documented device case",
        }})
        server.knowledge_run_output(task_id, run_id, {"knowledge_review": [{
            "usage_id": usage_id, "verdict": "pending_verification", "detail": "Case definition checked; device run remains pending.",
            "evidence_refs": ["manual:manual-1"],
        }]}, self.repo, "review")
        self.assertEqual(self.usage_item(task_id, usage_id)["status"], "pending_verification")
        server.approve_manual_verification(task_id, [True, True, True], "Actually completed the listed device cases")
        self.assertEqual(self.usage_item(task_id, usage_id)["status"], "verified")
        self.assertEqual(self.usage_item(task_id, usage_id)["review"]["verdict"], "pending_verification")

    def test_usage_stages_follow_the_business_phase_instead_of_the_session_slot(self):
        cases = [
            ("standard", "execution", "execution", "execution"),
            ("acceptance_fix", "execution", "execution", "acceptance-fix"),
            ("bugfix", "execution", "execution", "bugfix"),
            ("acceptance_fix", "execution", "review", "review"),
            ("standard", "plan", "discussion", "plan"),
            ("bugfix", "execution", "blockerRecheck", "blocker-recheck"),
            ("standard", "discussion", "discussion", "discussion"),
            ("standard", "knowledge", None, "knowledge"),
            ("standard", "ask", "ask", "ask"),
        ]
        for mode, operation, slot, expected in cases:
            for flow in ("standard", "fast"):
                with self.subTest(mode=mode, operation=operation, slot=slot, flow=flow):
                    task = {"execution": {"mode": mode, "flowMode": flow}}
                    self.assertEqual(server.knowledge_usage_stage(task, operation, slot), expected)

    def test_confirmed_local_withdrawal_invalidates_existing_usage_without_touching_legacy(self):
        task_id, usage_id = self.seed_action()
        item = self.usage_item(task_id, usage_id)
        server.confirm_knowledge_usage(task_id, usage_id, {"evidenceDigest": item["evidenceDigest"], "note": "Read original artifact"})
        self.assertEqual(self.usage_item(task_id, usage_id)["status"], "verified")
        snapshots = copy.deepcopy(server.TASKS[task_id]["knowledgeUsage"]["snapshots"])
        legacy_id = self.seed_execution_task("00000000-0000-0000-0000-000000000052")
        legacy_before = copy.deepcopy(server.TASKS[legacy_id])
        server.observe_knowledge_source("shared-adapter-rule", {**self.memory(), "status": "deprecated"})
        self.assertEqual(self.usage_item(task_id, usage_id)["status"], "stale")
        self.assertEqual(server.TASKS[task_id]["knowledgeUsage"]["snapshots"], snapshots)
        self.assertEqual(server.TASKS[legacy_id], legacy_before)
        self.assertNotIn("knowledgeUsage", server.TASKS[legacy_id])

    def test_commit_gate_stops_before_git_writes_when_evidence_is_missing(self):
        task_id, _ = self.seed_action(refs=["missing.py:1"])
        task = server.TASKS[task_id]
        task["verification"]["approved"] = True
        task["stage"] = "commit"
        with mock.patch.object(server, "git_status") as git_status, \
                mock.patch.object(server, "run_command") as run_command, \
                self.assertRaisesRegex(server.WorkflowError, "沉淀"):
            server._commit_task(task_id, "feat: isolated", "irrelevant-digest", [])
        git_status.assert_not_called()
        run_command.assert_not_called()

    def test_legacy_tasks_with_no_obligations_keep_original_acceptance_flow(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task["execution"].update({"status": "complete", "review": {"verdict": "pass"}, "result": recovery_helpers.CodexExecutionRecoveryTests.payload(self)})
        task["stage"] = "verify"
        server.approve_manual_verification(task_id, [True, True, True], "Legacy cases passed")
        self.assertTrue(server.TASKS[task_id]["verification"]["approved"])
        self.assertEqual(server.TASKS[task_id]["stage"], "commit")

    def test_unavailable_recall_is_not_empty_and_preserves_existing_actions(self):
        task_id, usage_id = self.seed_action()
        client = mock.Mock()
        client.search.side_effect = server.MemoryClientError("isolated backend unavailable")
        with mock.patch.object(server, "MemoryClient", return_value=client), \
                mock.patch.object(server, "MEMORY_SETTINGS", {"enabled": True}), \
                mock.patch.object(server, "PROJECT_KEY", "github.com/example/test"):
            context = server.shared_memory_context(server.get_task_copy(task_id), "review", "adapter")
        task = server.get_task_copy(task_id)
        self.assertEqual(task["knowledgeUsage"]["recalls"][-1]["status"], "unavailable")
        self.assertEqual(task["knowledgeUsageView"]["availability"], "unavailable")
        self.assertIn(usage_id, server.knowledge_usage.prompt_usage_ids(task, context))
        self.assertEqual(self.usage_item(task_id, usage_id)["decision"], "action")

    def test_hub_links_cross_project_usage_and_counts_each_task_once(self):
        projects = [{"id": "a", "name": "A", "profilePath": "a.json"}, {"id": "b", "name": "B", "profilePath": "b.json"}]
        base = {"memoryId": "shared-rule", "taskId": "same-task", "title": "Consumer", "provided": True, "adopted": True}
        v1 = {**base, "usageId": "version-1", "status": "stale", "verified": False}
        v2 = {**base, "usageId": "version-2", "status": "verified", "verified": True}
        responses = {
            "a": {"ok": True, "candidates": [{"id": "candidate", "publishedMemoryId": "shared-rule", "usageTasks": []}], "usageRecords": []},
            "b": {"ok": True, "candidates": [], "usageRecords": [v1, v2, copy.deepcopy(v2)]},
        }
        with mock.patch.object(hub.REGISTRY, "discover", return_value=(projects, [])), \
                mock.patch.object(hub, "projects_payload", return_value={"scheduler": {}}), \
                mock.patch.object(hub, "worker_json", side_effect=lambda project, *_: (200, responses[project])):
            result = hub.aggregate_payload("/api/knowledge", "candidates")
        usage = result["candidates"][0]["usageTasks"]
        self.assertEqual(len(usage), 1)
        self.assertEqual(usage[0]["projectId"], "b")
        self.assertEqual(usage[0]["taskId"], "same-task")
        self.assertEqual(len(usage[0]["versions"]), 2)
        self.assertEqual(set(usage[0]["usageIds"]), {"version-1", "version-2"})
        self.assertEqual({row["usageId"] for row in usage[0]["versions"]}, {"version-1", "version-2"})
        self.assertTrue(usage[0]["provided"])
        self.assertTrue(usage[0]["adopted"])
        self.assertFalse(usage[0]["verified"])
        self.assertEqual(usage[0]["status"], "stale")


if __name__ == "__main__":
    unittest.main()
