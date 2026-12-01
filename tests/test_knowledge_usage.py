from __future__ import annotations

import copy
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import knowledge_usage as usage


class KnowledgeUsageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="knowledge-usage-")
        self.root = Path(self.temp.name)
        (self.root / "main.py").write_text("answer = 42\n", encoding="utf-8")
        (self.root / "unrelated.txt").write_text("unchanged\n", encoding="utf-8")
        self.task = {"id": "task-1", "title": "Example", "plan": {"approved": True}, "execution": {"result": {}}, "verification": {"checks": []}}
        self.memory = {"id": "memory-1", "title": "Keep one owner", "content": "The controller owns state.", "kind": "decision", "scope": "project", "status": "active"}
        self.context = usage.record_recall(self.task, "execution", "state", [self.memory], "success")
        self.uid = usage.prompt_usage_ids(self.task, self.context)[0]

    def tearDown(self) -> None:
        self.temp.cleanup()

    def item(self) -> dict:
        return next(item for item in usage.view(self.task, self.root)["items"] if item["usageId"] == self.uid)

    def start(self, stage: str = "execution", prompt: str | None = None) -> str:
        run_id = usage.begin_run(self.task, stage, prompt or self.context, "cli", self.root)
        usage.mark_run(self.task, run_id, "started")
        return run_id

    def tool(self, run_id: str, command: str = "python -m unittest", code: int = 0, event_id: str = "tool-1") -> None:
        usage.record_tool(self.task, run_id, {"type": "item.completed", "item": {"id": event_id, "type": "command_execution", "command": command, "exit_code": code, "aggregated_output": "result"}})

    def declaration(self, **overrides) -> dict:
        row = {"usage_id": self.uid, "decision": "action", "reason": "This applies", "action": "Keep one state owner", "required": True,
               "plan_ref": "", "code_refs": ["main.py:1"], "check_ids": [], "manual_case_ids": []}
        row.update(overrides)
        return row

    def apply(self, run_id: str, row: dict | None = None, checks: list | None = None, cases: list | None = None, stage: str = "execution") -> dict:
        payload = {"knowledge_usage": [row or self.declaration()], "verification": checks or [], "manual_cases": cases or []}
        usage.mark_run(self.task, run_id, "completed")
        usage.apply_output(self.task, run_id, payload, self.root, stage)
        if stage == "execution":
            self.task["execution"]["result"] = copy.deepcopy(payload)
        return payload

    def review(self, refs: list[str] | None = None, verdict: str = "supported") -> None:
        context = usage.record_recall(self.task, "review", "state", [self.memory], "success")
        run_id = self.start("review", context)
        self.tool(run_id, "cat main.py")
        usage.mark_run(self.task, run_id, "completed")
        usage.apply_output(self.task, run_id, {"knowledge_review": [{"usage_id": self.uid, "verdict": verdict,
            "detail": "Current artifact supports this requirement", "evidence_refs": refs or ["main.py:1"]}]}, self.root, "review")

    def report(self, status: str = "passed", check_id: str = "owner-check") -> dict:
        return {"check_id": check_id, "check": "Owner check", "scope": "main", "command": "python -m unittest", "evidence": "agent says done", "status": status, "result": "done"}

    def test_retrieval_is_not_delivery_and_partial_block_is_not_sent(self) -> None:
        self.assertEqual(self.item()["status"], "not_provided")
        self.assertTrue(usage.has_context(self.task, self.context))
        damaged = self.context.replace("The controller owns state.", "changed")
        run_id = self.start(prompt=damaged)
        self.assertEqual(usage.prompt_usage_ids(self.task, damaged), [])
        self.assertFalse(usage.has_context(self.task, damaged))
        self.assertEqual(self.task["knowledgeUsage"]["runs"][-1]["usageIds"], [])
        self.apply(run_id)
        self.assertEqual(self.item()["decision"], "pending")
        self.assertTrue(self.task["knowledgeUsage"]["warnings"])

    def test_omitted_declarations_are_visible_and_never_inferred(self) -> None:
        run_id = self.start()
        usage.mark_run(self.task, run_id, "completed")
        usage.apply_output(self.task, run_id, {"knowledge_usage": []}, self.root, "execution")
        self.assertEqual(self.item()["decision"], "pending")
        self.assertTrue(any("遗漏" in warning["detail"] for warning in self.task["knowledgeUsage"]["warnings"]))

    def test_applicability_conditions_are_in_actual_context(self) -> None:
        context = usage.record_recall(self.task, "plan", "state", [{**self.memory, "appliesTo": ["iOS new users"], "nonScope": ["Android"]}], "success")
        self.assertIn("iOS new users", context)
        self.assertIn("Android", context)

    def test_duplicate_decisions_are_visible_and_not_arbitrarily_chosen(self) -> None:
        run_id = self.start()
        usage.mark_run(self.task, run_id, "completed")
        usage.apply_output(self.task, run_id, {"knowledge_usage": [self.declaration(), self.declaration(decision="reference")]}, self.root, "execution")
        self.assertEqual(self.item()["decision"], "pending")
        self.assertTrue(any("重复" in warning["detail"] for warning in self.task["knowledgeUsage"]["warnings"]))

    def test_prepared_failure_repetition_never_invents_delivery(self) -> None:
        run_id = usage.begin_run(self.task, "execution", self.context, "cli", self.root)
        usage.mark_run(self.task, run_id, "failed")
        usage.mark_run(self.task, run_id, "failed")
        self.assertFalse(self.item()["providedRounds"])

    def test_run_timing_records_observed_call_and_controller_tail(self) -> None:
        def stamp(seconds):
            return f"2026-01-01T00:00:{seconds:02d}+00:00"

        job_id = usage.begin_job(self.task, "execution", at=stamp(0))
        usage.start_job(self.task, job_id, at=stamp(2))
        with patch.object(usage, "_now", return_value=stamp(3)):
            run_id = usage.begin_run(self.task, "execution", self.context, "cli", self.root)
        usage.mark_run(self.task, run_id, "started", at=stamp(4))
        usage.finish_run_call(self.task, run_id, at=stamp(7))
        usage.mark_run(self.task, run_id, "completed", at=stamp(9))
        usage.mark_run(self.task, run_id, "completed", at=stamp(10))
        usage.finish_job(self.task, "different-job", at=stamp(10))
        self.assertEqual(self.task["runtimeObservability"]["active"]["id"], job_id)
        usage.finish_job(self.task, job_id, at=stamp(11))
        timing = self.task["knowledgeUsage"]["runs"][-1]["timing"]
        self.assertEqual(timing["schemaVersion"], 1)
        self.assertEqual(timing["finishedAt"], stamp(9))
        self.assertEqual(timing["segments"]["active_call_ms"], 3000)
        self.assertEqual(timing["segments"]["controller_handling_ms"], 3000)
        self.assertEqual(timing["segments"]["queue_wait_ms"], 2000)
        self.assertEqual(timing["unattributedMs"], 1000)
        job = self.task["runtimeObservability"]["history"][-1]
        self.assertEqual(job["wallMs"], 11000)
        self.assertEqual(job["unattributedMs"], 3000)

    def test_run_timing_unions_overlapping_wait_intervals(self) -> None:
        def stamp(seconds):
            return f"2026-11-27T10:00:{seconds:02d}+00:00"

        with patch.object(usage, "_now", return_value=stamp(0)):
            run_id = usage.begin_run(self.task, "execution", self.context, "cli", self.root)
        usage.record_wait(self.task, run_id, "user_wait_ms", stamp(0), stamp(3), source="user")
        usage.record_wait(self.task, run_id, "sleep_unknown_ms", stamp(1), stamp(4), source="timeout")
        timing = self.task["knowledgeUsage"]["runs"][-1]["timing"]
        self.assertEqual(timing["segments"]["user_wait_ms"], 3000)
        self.assertEqual(timing["segments"]["sleep_unknown_ms"], 3000)
        self.assertEqual(timing["coverageMs"], 4000)
        self.assertNotEqual(timing["coverageMs"], sum(timing["segments"].values()))

    def test_observed_sleep_and_reconnect_overlap_is_deducted_once(self) -> None:
        def stamp(seconds):
            return f"2026-11-27T10:00:{seconds:02d}+00:00"

        job_id = usage.begin_job(self.task, "execution", at=stamp(0))
        usage.start_job(self.task, job_id, at=stamp(2))
        with patch.object(usage, "_now", return_value=stamp(3)):
            run_id = usage.begin_run(self.task, "execution", self.context, "cli", self.root)
        usage.mark_run(self.task, run_id, "started", at=stamp(4))
        message = "Reconnecting... 1/5 (stream disconnected before completion: stream closed before response.completed)"
        signal = usage.run_connection_event({"type": "error", "message": message})
        self.assertEqual(signal, "reconnecting")
        usage.record_run_connection(self.task, run_id, signal, at=stamp(8))
        usage.record_run_connection(self.task, run_id, signal, at=stamp(9))
        self.assertIsNone(usage.run_connection_event({"type": "item.completed", "item": {
            "type": "command_execution", "aggregated_output": message}}))
        self.assertIsNone(usage.run_connection_event({"type": "error", "message": "connection closed"}))
        usage.record_run_connection(self.task, run_id, usage.run_connection_event({"type": "turn.completed"}), at=stamp(15))
        usage.finish_run_call(self.task, run_id, at=stamp(20))
        usage.mark_run(self.task, run_id, "completed", at=stamp(21))
        log = "\n".join([
            "2026-11-27 10:00:05 +0000 Sleep Entering Sleep state due to 'Idle Sleep'",
            "2026-11-27 10:00:06 +0000 Wake process=dasd request=SleepService",
            "2026-11-27 10:00:12 +0000 DarkWake DarkWake from Deep Idle",
            "2026-11-27 10:00:30 +0000 Sleep Entering Sleep state due to 'Idle Sleep'",
        ])
        with patch.object(usage, "host_sleep_clock", return_value=7_000_000_000), patch.object(
                usage.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, log)) as read:
            self.assertEqual(usage.observed_host_sleep(7_000_000_000), [])
            read.assert_not_called()
            sleep = usage.observed_host_sleep(0)
        self.assertEqual(len(sleep), 1)
        usage.finish_job(self.task, job_id, at=stamp(23), sleep_rows=sleep)
        run_timing = self.task["knowledgeUsage"]["runs"][-1]["timing"]
        job_timing = self.task["runtimeObservability"]["history"][-1]
        for record in (run_timing, job_timing):
            self.assertEqual(record["observedExclusions"], {"disconnect_ms": 7000, "host_sleep_ms": 7000})
            self.assertEqual(record["excludedMs"], 10000)
            self.assertEqual(record["segments"]["active_call_ms"], 16000)
            self.assertEqual(record["netSegments"]["active_call_ms"], 6000)

    def test_single_disconnect_without_reconnecting_observation_has_no_duration(self) -> None:
        run_id = self.start()
        usage.mark_run(self.task, run_id, "failed", transport_code="disconnected")
        timing = self.task["knowledgeUsage"]["runs"][-1]["timing"]
        self.assertEqual(timing["disconnectDetectedAt"], timing["finishedAt"])
        self.assertEqual(timing["excludedMs"], 0)

    def test_session_reads_measure_literal_runner_observations_without_reading_source(self) -> None:
        def start(thread):
            run_id = usage.begin_run(self.task, "execution", "实施", "cli", self.root)
            usage.record_cli_usage(self.task, run_id, {"type": "thread.started", "thread_id": thread})
            return run_id

        with patch.object(usage, "_source_snapshot", side_effect=AssertionError("Sampling must not read source")):
            first = start("continuing")
            self.tool(first, "/bin/zsh -lc 'cat ./main.py'", event_id="one")
            self.tool(first, "/bin/zsh -lc 'cat ./main.py'", event_id="one")
            self.tool(first, "cat missing.py", code=1, event_id="failed")
            for number, command in enumerate(("cat *.py", "cat main.py | head", "cat ../outside.py",
                                              "cat /outside.py", "cat main.py > output.txt", "sed -i '1p' main.py")):
                self.tool(first, command, event_id=f"ignored-{number}")
            second = start("continuing")
            self.tool(second, "sed -n '1,20p' main.py", event_id="one")
            self.tool(second, "cat unrelated.txt", event_id="two")
            other = start("independent")
            self.tool(other, "nl -ba main.py", event_id="one")
        usage.record_cli_usage(self.task, second, {"type": "turn.completed", "usage": {
            "input_tokens": 108, "cached_input_tokens": 45, "output_tokens": 12, "total_tokens": 120}})

        self.assertEqual(usage.session_source_reads(self.task, second), {
            "readCount": 3, "repeatCount": 1, "countsByPath": {"main.py": 2, "unrelated.txt": 1}, "truncated": False})
        self.assertEqual(usage.session_source_reads(self.task, other)["readCount"], 1)
        runs = {run["id"]: run for run in self.task["knowledgeUsage"]["runs"]}
        self.assertEqual(runs[second]["promptBytes"], 6)
        self.assertEqual(runs[second]["reportedTokens"], {"input_tokens": 108, "cached_input_tokens": 45, "output_tokens": 12})
        self.assertNotIn("reportedTokens", runs[other])
        self.assertEqual(runs[first]["tools"], [])

    def test_app_read_events_cannot_cross_turn_or_working_directory(self) -> None:
        run_id = usage.begin_run(self.task, "execution", "fixture", "app-server", self.root)
        usage.mark_run(self.task, run_id, "submitted", threadId="actual", turnId="current")
        item = {"id": "one", "type": "commandExecution", "command": "head -n 5 main.py",
                "exitCode": 0, "cwd": str(self.root.resolve())}
        for thread, turn, cwd in (("other", "current", item["cwd"]), ("actual", "old", item["cwd"]),
                                  ("actual", "current", "/different"), ("actual", "current", item["cwd"])):
            usage.record_tool(self.task, run_id, {"method": "item/completed", "params": {
                "threadId": thread, "turnId": turn, "item": {**item, "cwd": cwd}}})
        self.assertEqual(usage.session_source_reads(self.task, run_id)["countsByPath"], {"main.py": 1})

    def test_task_wait_preserves_reason_transitions(self) -> None:
        def stamp(seconds):
            return f"2026-11-27T10:00:{seconds:02d}+00:00"

        usage.observe_task_wait(self.task, "user_wait_ms", "plan_approval", at=stamp(0))
        self.assertNotIn("runtimeObservability", self.task)
        usage.begin_job(self.task, "execution", at=stamp(0))
        usage.observe_task_wait(self.task, "external_wait_ms", "retry_scheduled", at=stamp(1))
        usage.observe_task_wait(self.task, "external_wait_ms", "retry_scheduled", at=stamp(2))
        usage.observe_task_wait(self.task, "user_wait_ms", "manual_verification", at=stamp(4))
        usage.observe_task_wait(self.task, "", at=stamp(9))
        timing = self.task["runtimeObservability"]
        self.assertIsNone(timing["wait"])
        self.assertEqual([(row["kind"], row["reason"], row["durationMs"]) for row in timing["waitHistory"]],
                         [("external_wait_ms", "retry_scheduled", 3000), ("user_wait_ms", "manual_verification", 5000)])

    def test_started_failure_retains_delivery_but_does_not_apply_claim(self) -> None:
        run_id = self.start()
        usage.mark_run(self.task, run_id, "failed")
        usage.apply_output(self.task, run_id, {"knowledge_usage": [self.declaration()]}, self.root, "execution")
        self.assertEqual(len(self.item()["providedRounds"]), 1)
        self.assertEqual(self.item()["decision"], "pending")

    def test_required_implementation_waits_for_review_without_deadlock(self) -> None:
        self.apply(self.start())
        self.assertEqual(self.item()["status"], "declared")
        self.assertEqual(usage.blockers(self.task, "execution"), [])
        self.assertTrue(usage.blockers(self.task, "commit"))
        self.review()
        self.assertEqual(self.item()["status"], "verified")
        self.assertEqual(self.item()["verificationLevel"], "static")
        self.assertFalse(usage.blockers(self.task, "commit"))

    def test_self_reported_pass_without_command_is_not_verified(self) -> None:
        self.apply(self.start(), self.declaration(check_ids=["owner-check"]), [self.report()])
        self.review()
        self.assertEqual(self.item()["checks"][0]["status"], "unverified")
        self.assertEqual(self.item()["status"], "pending_verification")

    def test_real_exit_and_exact_command_are_required(self) -> None:
        run_id = self.start()
        self.tool(run_id, "echo passed")
        self.apply(run_id, self.declaration(check_ids=["owner-check"]), [self.report()])
        self.assertEqual(self.item()["checks"][0]["status"], "unverified")
        run_id = self.start()
        self.tool(run_id, code=1)
        self.apply(run_id, self.declaration(check_ids=["owner-check"]), [self.report()])
        self.assertEqual(self.item()["status"], "needs_fix")

    def test_command_only_runbook_can_close_with_independent_review(self) -> None:
        run_id = self.start()
        self.tool(run_id)
        self.apply(run_id, self.declaration(code_refs=[], check_ids=["owner-check"]), [self.report()])
        self.assertFalse(usage.blockers(self.task, "execution"))
        self.review(["check:owner-check"])
        self.assertEqual(self.item()["status"], "verified")
        self.assertEqual(self.item()["verificationLevel"], "automated")

    def manual_case(self) -> dict:
        return {"case_id": "device-case", "title": "Detect the adapter on device", "required": True,
                "steps": ["Open mediation debugger"], "expected": "The adapter is detected"}

    def test_manual_only_rule_can_reach_acceptance_but_confirmation_does_not_run_it(self) -> None:
        self.apply(self.start(), self.declaration(code_refs=[], manual_case_ids=["device-case"]), cases=[self.manual_case()])
        item = self.item()
        self.assertFalse(usage.blockers(self.task, "execution"))
        self.assertTrue(item["canConfirm"])
        usage.confirm_manual(self.task, [self.uid], self.root, item["evidenceDigest"], "Inspected the case definition")
        self.assertEqual(self.item()["status"], "pending_verification")
        self.assertFalse(self.item()["implemented"])
        self.assertFalse(self.item()["manualCases"][0]["approved"])
        self.assertTrue(usage.blockers(self.task, "commit"))
        self.task["verification"]["checks"] = [True]
        self.assertEqual(self.item()["status"], "verified")
        self.assertTrue(self.item()["implemented"])
        self.assertEqual(self.item()["verificationLevel"], "manual")
        self.assertFalse(usage.blockers(self.task, "commit"))

    def test_manual_only_actual_result_still_needs_independent_or_manual_review(self) -> None:
        self.apply(self.start(), self.declaration(code_refs=[], manual_case_ids=["device-case"]), cases=[self.manual_case()])
        self.task["verification"]["checks"] = [True]
        self.assertEqual(self.item()["status"], "declared")
        self.assertTrue(usage.blockers(self.task, "commit"))
        self.review(["manual:device-case"])
        self.assertEqual(self.item()["status"], "verified")

    def test_manual_only_missing_or_changed_case_cannot_be_confirmed(self) -> None:
        self.apply(self.start(), self.declaration(code_refs=[], manual_case_ids=["missing-case"]), cases=[self.manual_case()])
        self.assertTrue(usage.blockers(self.task, "execution"))
        self.assertFalse(self.item()["canConfirm"])
        self.task["knowledgeUsage"]["items"][self.uid].pop("lockedAction", None)
        self.apply(self.start(), self.declaration(code_refs=[], manual_case_ids=["device-case"]), cases=[self.manual_case()])
        old_digest = self.item()["evidenceDigest"]
        self.task["execution"]["result"]["manual_cases"][0]["expected"] = "A different expectation"
        self.task["verification"]["checks"] = [True]
        self.assertEqual(self.item()["status"], "stale")
        with self.assertRaises(ValueError):
            usage.confirm_manual(self.task, [self.uid], self.root, old_digest, "Stale definition")

    def test_pending_review_closes_after_the_explicit_manual_checks_pass(self) -> None:
        for refs in ([], ["main.py:1"]):
            with self.subTest(refs=refs):
                self.task.pop("knowledgeUsage", None)
                self.context = usage.record_recall(self.task, "execution", "state", [self.memory], "success")
                self.uid = usage.prompt_usage_ids(self.task, self.context)[0]
                self.task["verification"]["checks"] = []
                self.apply(self.start(), self.declaration(code_refs=refs, manual_case_ids=["device-case"]), cases=[self.manual_case()])
                self.review(["manual:device-case"], verdict="pending_verification")
                self.assertEqual(self.item()["status"], "pending_verification")
                self.assertEqual(self.item()["implemented"], bool(refs))
                self.task["verification"]["checks"] = [True]
                self.assertEqual(self.item()["status"], "verified")
                self.assertEqual(self.item()["review"]["verdict"], "pending_verification")

    def test_pending_review_without_explicit_checks_does_not_become_verified(self) -> None:
        self.apply(self.start())
        self.review(verdict="pending_verification")
        self.task["verification"]["checks"] = [True]
        self.assertEqual(self.item()["status"], "pending_verification")
        self.assertTrue(usage.blockers(self.task, "commit"))

    def test_readonly_followups_preserve_verified_actions_and_execution_evidence(self) -> None:
        self.apply(self.start())
        self.review()
        self.assertEqual(self.item()["status"], "verified")
        baseline = copy.deepcopy(self.task)
        fields = ("action", "required", "reason", "codeRefs", "checkIds", "manualCaseIds", "evidence", "checks",
                  "manualCases", "review", "declarationRunId", "artifactRunId", "evidenceDigest", "status", "implemented")
        before = {key: self.item().get(key) for key in fields}
        for stage in ("ask", "knowledge", "discussion", "plan", "blocker-recheck"):
            for decision in ("action", "reference"):
                with self.subTest(stage=stage, decision=decision):
                    self.task = copy.deepcopy(baseline)
                    self.apply(self.start(stage), self.declaration(decision=decision, code_refs=[], required=False,
                               reason="Read-only follow-up assessment"), stage=stage)
                    item = self.item()
                    self.assertEqual({key: item.get(key) for key in fields}, before)
                    self.assertTrue(any(event.get("status") == decision and "Read-only follow-up assessment" in event.get("detail", "")
                                        for event in item["history"]))

    def test_new_postapproval_readonly_actions_are_proposals_without_completion_or_gates(self) -> None:
        baseline = copy.deepcopy(self.task)
        for stage in ("ask", "knowledge", "blocker-recheck"):
            with self.subTest(stage=stage):
                self.task = copy.deepcopy(baseline)
                run_id = self.start(stage)
                self.tool(run_id)
                self.apply(run_id, self.declaration(check_ids=["owner-check"]), [self.report()], stage=stage)
                item = self.item()
                self.assertEqual(item["status"], "planned")
                self.assertFalse(item["required"])
                self.assertFalse(item.get("implemented"))
                self.assertFalse(item["canConfirm"])
                self.assertFalse(item["evidence"])
                self.assertFalse(item["checks"])
                self.assertNotIn("artifactRunId", item)
                self.assertNotIn("lockedAction", item)
                self.assertFalse(usage.blockers(self.task, "commit"))
                self.review()
                self.assertNotEqual(self.item()["status"], "verified")

    def test_unapproved_planning_proposal_remains_editable_and_has_no_execution_receipt(self) -> None:
        self.task["plan"]["approved"] = False
        self.apply(self.start("discussion"), stage="discussion")
        item = self.item()
        self.assertTrue(item["required"])
        self.assertFalse(item["canConfirm"])
        self.assertFalse(item.get("implemented"))
        self.assertFalse(item["evidence"])
        self.assertNotIn("artifactRunId", item)
        self.apply(self.start("plan"), self.declaration(action="Revised proposed action"), stage="plan")
        self.assertEqual(self.item()["action"], "Revised proposed action")
        self.assertNotIn("lockedAction", self.item())
        usage.seal_actions(self.task)
        self.assertEqual(self.item()["lockedAction"]["action"], "Revised proposed action")

    def test_ask_proposal_is_not_sealed_but_explicit_execution_can_adopt_it(self) -> None:
        self.apply(self.start("ask"), stage="ask")
        usage.seal_actions(self.task)
        self.assertNotIn("lockedAction", self.item())
        self.assertFalse(self.item()["required"])
        self.apply(self.start(), self.declaration(action="Execution adopted the relevant action"))
        self.assertTrue(self.item()["required"])
        self.assertFalse(self.item()["proposedOnly"])
        self.assertEqual(self.item()["lockedAction"]["action"], "Execution adopted the relevant action")
        self.review()
        self.assertEqual(self.item()["status"], "verified")

    def test_manual_only_fake_review_reference_cannot_close(self) -> None:
        self.apply(self.start(), self.declaration(code_refs=[], manual_case_ids=["device-case"]), cases=[self.manual_case()])
        self.task["verification"]["checks"] = [True]
        self.review(["manual:missing-case"])
        self.assertFalse(self.item()["review"]["independent"])
        self.assertNotEqual(self.item()["status"], "verified")

    def test_fast_manual_confirmation_needs_digest_and_valid_artifact(self) -> None:
        self.task["execution"]["flowMode"] = "fast"
        self.apply(self.start())
        with self.assertRaises(ValueError):
            usage.confirm_manual(self.task, [self.uid], self.root, "wrong")
        current = self.item()
        usage.confirm_manual(self.task, [self.uid], self.root, current["evidenceDigest"], "Checked actual implementation")
        self.assertEqual(self.item()["status"], "verified")
        self.assertEqual(self.item()["reviewer"]["kind"], "manual")

    def test_no_artifact_cannot_be_manually_confirmed(self) -> None:
        self.apply(self.start(), self.declaration(code_refs=["absent.py:1"]))
        self.assertFalse(self.item()["canConfirm"])
        with self.assertRaises(ValueError):
            usage.confirm_manual(self.task, [self.uid], self.root, self.item()["evidenceDigest"])

    def test_manual_confirmation_does_not_override_device_case(self) -> None:
        case = {"case_id": "device-1", "title": "Resume on device", "steps": ["Launch"], "expected": "State restored"}
        self.apply(self.start(), self.declaration(manual_case_ids=["device-1"]), cases=[case])
        usage.confirm_manual(self.task, [self.uid], self.root, self.item()["evidenceDigest"])
        self.assertEqual(self.item()["status"], "pending_verification")
        self.task["verification"]["checks"] = [True]
        self.assertEqual(self.item()["status"], "verified")
        self.task["execution"]["result"]["manual_cases"][0]["steps"] = ["Different steps"]
        self.assertNotEqual(self.item()["status"], "verified")

    def test_related_change_invalidates_unrelated_change_does_not(self) -> None:
        run_id = self.start()
        self.tool(run_id)
        self.apply(run_id, self.declaration(check_ids=["owner-check"]), [self.report()])
        self.review()
        self.assertEqual(self.item()["status"], "verified")
        (self.root / "unrelated.txt").write_text("new unrelated contents\n")
        self.assertEqual(self.item()["status"], "verified")
        (self.root / "main.py").write_text("answer = 0\n")
        self.assertEqual(self.item()["status"], "stale")
        self.assertTrue(usage.blockers(self.task, "commit"))

    def test_check_before_relevant_source_change_cannot_prove_final_code(self) -> None:
        run_id = self.start()
        self.tool(run_id)
        (self.root / "main.py").write_text("answer = 7\n")
        self.apply(run_id, self.declaration(check_ids=["owner-check"]), [self.report()])
        self.assertEqual(self.item()["checks"][0]["status"], "unverified")

    def test_background_has_no_check_or_blocker_obligation(self) -> None:
        self.apply(self.start(), self.declaration(decision="reference", required=False, code_refs=[]))
        self.assertEqual(self.item()["status"], "reference")
        self.assertFalse(usage.blockers(self.task, "execution"))
        self.assertFalse(usage.blockers(self.task, "commit"))

    def test_action_cannot_be_downgraded_or_lose_required_checks(self) -> None:
        self.apply(self.start(), self.declaration(check_ids=["owner-check"]))
        self.apply(self.start(), self.declaration(decision="not_applicable", required=False, code_refs=[]))
        self.assertEqual(self.item()["decision"], "action")
        self.apply(self.start(), self.declaration(required=False, check_ids=[]))
        self.assertTrue(self.item()["required"])
        self.assertEqual(self.item()["checkIds"], ["owner-check"])

    def test_discussion_proposal_can_change_in_unapproved_plan(self) -> None:
        self.task["plan"]["approved"] = False
        self.apply(self.start("discussion"), stage="discussion")
        self.assertNotIn("lockedAction", self.item())
        self.apply(self.start("plan"), self.declaration(decision="reference", required=False), stage="plan")
        self.assertEqual(self.item()["decision"], "reference")

    def test_seal_actions_locks_plan_before_execution(self) -> None:
        self.task["plan"]["approved"] = False
        self.apply(self.start("plan"), stage="plan")
        usage.seal_actions(self.task)
        self.apply(self.start("plan"), self.declaration(decision="not_applicable"), stage="plan")
        self.assertEqual(self.item()["decision"], "action")

    def test_version_snapshot_and_history_survive_recall(self) -> None:
        self.apply(self.start())
        original = copy.deepcopy(self.task["knowledgeUsage"]["snapshots"][self.uid])
        changed = {**self.memory, "content": "A new, incompatible decision."}
        context = usage.record_recall(self.task, "execution", "state", [changed], "success")
        self.assertEqual(self.task["knowledgeUsage"]["snapshots"][self.uid], original)
        self.assertEqual(len(usage.prompt_usage_ids(self.task, context)), 2)
        self.assertEqual(self.item()["status"], "stale")
        self.assertIn("check_ids", context)
        self.assertIn("来源当前状态", context)
        reverse = usage.reverse_usage([self.task], self.memory["id"])
        self.assertEqual(len(reverse), 1)
        self.assertEqual(len(reverse[0]["versions"]), 2)

    def test_withdrawal_can_be_resolved_by_explicit_current_manual_review(self) -> None:
        self.apply(self.start())
        self.review()
        usage.update_sources(self.task, {self.memory["id"]: {**self.memory, "status": "deprecated"}})
        self.assertEqual(self.item()["status"], "stale")
        with self.assertRaises(ValueError):
            usage.confirm_manual(self.task, [self.uid], self.root, self.item()["evidenceDigest"])
        usage.confirm_manual(self.task, [self.uid], self.root, self.item()["evidenceDigest"], "This task still requires the old behavior; current files checked")
        self.assertEqual(self.item()["status"], "verified")
        self.assertEqual(self.task["knowledgeUsage"]["snapshots"][self.uid]["memory"]["status"], "active")

    def test_unavailable_is_visible_and_does_not_erase_history(self) -> None:
        self.apply(self.start())
        self.review()
        self.assertEqual(self.item()["status"], "verified")
        usage.record_recall(self.task, "review", "state", [], "unavailable", "Hub timeout")
        usage.update_sources(self.task, {self.memory["id"]: {"status": "unavailable"}})
        model = usage.view(self.task, self.root)
        self.assertEqual(model["availability"], "unavailable")
        self.assertTrue(model["items"][0]["providedRounds"])
        self.assertTrue(model["items"][0]["sourceWarning"])
        self.assertEqual(model["items"][0]["status"], "verified")

    def test_retry_events_and_output_are_idempotent_without_losing_runs(self) -> None:
        first = self.start()
        self.tool(first)
        self.tool(first)
        self.assertEqual(len(self.task["knowledgeUsage"]["runs"][-1]["tools"]), 1)
        payload = self.apply(first)
        history = copy.deepcopy(self.item()["history"])
        usage.apply_output(self.task, first, payload, self.root, "execution")
        self.assertEqual(self.item()["history"], history)
        self.apply(self.start())
        self.assertEqual(len(self.item()["providedRounds"]), 2)

    def test_failed_check_survives_omission_until_new_real_pass(self) -> None:
        run_id = self.start()
        self.tool(run_id, code=1)
        self.apply(run_id, self.declaration(check_ids=["owner-check"]), [self.report("failed")])
        self.apply(self.start(), self.declaration(check_ids=[]), [])
        self.assertEqual(self.item()["checks"][0]["status"], "failed")
        run_id = self.start()
        self.tool(run_id)
        self.apply(run_id, self.declaration(check_ids=["owner-check"]), [self.report()])
        self.review()
        self.assertEqual(self.item()["status"], "verified")

    def test_cross_turn_app_event_cannot_provide_evidence(self) -> None:
        run_id = self.start()
        usage.mark_run(self.task, run_id, "submitted", threadId="thread-1", turnId="turn-1")
        usage.record_tool(self.task, run_id, {"method": "item/completed", "params": {"threadId": "thread-1", "turnId": "other", "item": {
            "id": "bad", "type": "commandExecution", "command": "python -m unittest", "exitCode": 0}}})
        self.apply(run_id, self.declaration(check_ids=["owner-check"]), [self.report()])
        self.assertEqual(self.item()["checks"][0]["status"], "unverified")

    def test_absolute_escape_symlink_and_invalid_line_are_not_artifacts(self) -> None:
        (self.root / "escape.py").symlink_to("/etc/passwd")
        for ref in (str(self.root / "main.py"), "../main.py:1", "main.py:99", "escape.py:1"):
            with self.subTest(ref=ref):
                self.apply(self.start(), self.declaration(code_refs=[ref]))
                self.assertFalse(self.item()["canConfirm"])

    def test_legacy_refresh_does_not_fabricate_audit(self) -> None:
        task = {"id": "legacy"}
        usage.refresh(task, self.root)
        self.assertEqual(usage.view(task)["availability"], "legacy")
        self.assertNotIn("knowledgeUsage", task)

    def test_stage_and_commit_do_not_invalidate_same_source_content(self) -> None:
        def git(*args: str) -> None:
            subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True)
        git("init")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "add", "main.py", "unrelated.txt")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "baseline")
        (self.root / "main.py").write_text("answer = 100\n")
        run_id = self.start()
        self.tool(run_id)
        self.apply(run_id, self.declaration(check_ids=["owner-check"]), [self.report()])
        self.review()
        before = usage._source_digest(self.root)
        git("add", "main.py")
        self.assertEqual(usage._source_digest(self.root), before)
        self.assertEqual(self.item()["status"], "verified")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "implementation")
        self.assertEqual(usage._source_digest(self.root), before)
        self.assertEqual(self.item()["status"], "verified")
        (self.root / "main.py").write_text("answer = 0\n")
        self.assertEqual(self.item()["status"], "stale")


if __name__ == "__main__":
    unittest.main()
