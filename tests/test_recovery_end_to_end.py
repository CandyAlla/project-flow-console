"""User-level recovery journeys through real workers, jobs and observers.

Run from the repository root:
    python3 -m unittest discover -s tests -p 'test_recovery_end_to_end.py' -v

Only external model replies, the wall clock and the global process-slot lease
are replaced. Each case owns an isolated Git repository; scanners, ownership
checks, task persistence, verification gates and background workers are real.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import threading
import unittest
from unittest import mock

import test_automatic_recovery as automatic_fixtures
import test_baseline_log_recovery as log_fixtures
import test_controller as controller


server = controller.server


class RecoveryEndToEndTests(unittest.TestCase):
    setUp = automatic_fixtures.AutomaticRecoveryTests.setUp
    tearDown = automatic_fixtures.AutomaticRecoveryTests.tearDown
    seed_execution_task = log_fixtures.BaselineLogRecoveryTests.seed_execution_task
    quick_result = log_fixtures.BaselineLogRecoveryTests.quick_result
    write = log_fixtures.BaselineLogRecoveryTests.write
    log_text = staticmethod(log_fixtures.BaselineLogRecoveryTests.log_text)
    seed_log_baseline = log_fixtures.BaselineLogRecoveryTests.seed_log_baseline
    failed_log_result = log_fixtures.BaselineLogRecoveryTests.failed_log_result
    paired_failed_result = log_fixtures.BaselineLogRecoveryTests.paired_failed_result
    assert_failed_unchanged = log_fixtures.BaselineLogRecoveryTests.assert_failed_unchanged
    old_log = log_fixtures.BaselineLogRecoveryTests.old_log
    own_log = log_fixtures.BaselineLogRecoveryTests.own_log
    code_path = log_fixtures.BaselineLogRecoveryTests.code_path
    scanner_path = log_fixtures.BaselineLogRecoveryTests.scanner_path

    def seed_case(self, *, code="class Feature { public bool Ready => true; }\n", mode="standard"):
        task_id = self.seed_log_baseline()
        self.write(self.code_path, code)
        task = server.TASKS[task_id]
        task["execution"]["taskChangedFileFingerprints"] = server.worktree_change_snapshot(self.repo)
        task["execution"]["flowMode"] = mode
        return task_id

    def implementation_result(self, *, finding="incident: 当前反馈尚待核实", outcome="blocked"):
        result = self.quick_result()
        result.update({"outcome": outcome, "blockers": [finding] if finding else [],
                       "changed_files": [self.code_path, self.own_log], "issues": []})
        first = result["manual_cases"][0]
        result["manual_cases"] = [{**copy.deepcopy(first), "title": f"Required original case {i + 1}"} for i in range(31)]
        return result

    def classification(self, task_id, *, status="pending_verification", next_action="复测当前版本原反馈的操作并记录结果"):
        task = server.get_task_copy(task_id)
        original = task["execution"]["blockerRecheck"]["blockers"]
        source_hash = hashlib.sha256((self.repo / self.code_path).read_bytes()).hexdigest()
        return {
            "can_continue": status != "open", "summary": "Synthetic external read-only classification",
            "checks": [{"id": item["id"], "status": status, "finding": item["finding"],
                        "evidence": [f"Inspected the approved fixture source SHA-256 {source_hash}"],
                        "next_action": next_action} for item in original],
        }, None

    @contextlib.contextmanager
    def services(self, *, implementation, classification, review=None):
        """Exercise real background scheduling with only external calls replaced."""
        created = []
        real_thread = threading.Thread

        def capture_thread(*args, **kwargs):
            thread = real_thread(*args, **kwargs)
            created.append(thread)
            return thread

        def reply(behavior):
            return {"side_effect": behavior} if callable(behavior) or isinstance(behavior, BaseException) else {"return_value": behavior}

        with mock.patch.object(server, "run_implementation", **reply(implementation)) as standard, \
                mock.patch.object(server, "run_app_server_structured", **reply(implementation)) as fast, \
                mock.patch.object(server, "run_codex_structured", **reply(classification)) as model, \
                mock.patch.object(server, "run_review", **reply(review or {"verdict": "pass", "findings": []})) as reviewer, \
                mock.patch.object(server, "global_job_slot", side_effect=lambda *_args: contextlib.nullcontext()), \
                mock.patch.object(server.threading, "Thread", side_effect=capture_thread), \
                mock.patch.object(server.traceback, "print_exc"):
            fixture = {"threads": created, "standard": standard, "fast": fast, "model": model, "review": reviewer}
            try:
                yield fixture
            finally:
                self.drain(fixture)

    def drain(self, service):
        for thread in list(service["threads"]):
            # Real Git and scanner work can exceed 15 s on a busy test host.
            # Keep a finite deadline and wait before dismantling the fixture.
            thread.join(timeout=90)
            self.assertFalse(thread.is_alive(), "The isolated recovery job exceeded its fixture deadline")

    def start(self, task_id, service, *, mode="standard"):
        server.prepare_execution_request(task_id, False, flow_mode=mode)
        worker = server.quick_execution_job if mode == "fast" else server.execution_job
        server.launch_job(task_id, "execution", lambda: worker(task_id, ""))
        self.drain(service)
        return server.get_task_copy(task_id)

    def assert_pending_acceptance(self, task, original_cases):
        self.assertEqual(task["stage"], "verify")
        self.assertEqual(task["execution"]["status"], "complete")
        self.assertIsNone(task["activeJob"])
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        self.assertEqual(task["execution"]["result"]["manual_cases"][:31], original_cases)
        self.assertFalse(any(task["verification"]["checks"]))
        self.assertFalse(server.manual_verification_checks_pass(task, []))
        contract = task["execution"]["checkResults"]
        self.assertEqual(contract["schema_version"], 1)
        self.assertEqual(contract["task_id"], task["id"])
        self.assertEqual(contract["counts"]["blocking"], 0)
        self.assertTrue(contract["can_continue"])

    def test_normal_excluded_player_reaches_acceptance_and_only_explicit_manual_approval_advances(self):
        task_id = self.seed_case(code="class Feature { public bool Eligible(bool parentB) => parentB; }\n")
        payload = self.implementation_result(finding="eligibility: Parent A Legacy 显示 None，符合批准的排除规则")
        before = server.worktree_change_snapshot(self.repo)

        with self.services(implementation=(payload, None),
                           classification=lambda *_a, **_k: self.classification(task_id, status="resolved")) as calls:
            task = self.start(task_id, calls)

        self.assert_pending_acceptance(task, payload["manual_cases"])
        self.assertEqual(server.worktree_change_snapshot(self.repo), before)
        calls["standard"].assert_called_once()
        calls["model"].assert_called_once()
        calls["review"].assert_called_once()
        self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], 0)
        with self.assertRaises(server.WorkflowError):
            server.approve_manual_verification(task_id, [False] * 31, "尚未运行")
        self.assertFalse(server.get_task_copy(task_id)["verification"]["approved"])
        server.approve_manual_verification(task_id, [True] * 31, "用户逐项执行并确认通过")
        accepted = server.get_task_copy(task_id)
        self.assertEqual(accepted["stage"], "commit")
        self.assertTrue(accepted["verification"]["approved"])
        self.assertFalse(accepted["git"]["committed"])

    def test_existing_fix_with_no_retest_enters_manual_acceptance_without_reimplementing(self):
        task_id = self.seed_case(code="class Feature { public bool ContinueAfterFirstWin() => true; }\n", mode="fast")
        payload = self.implementation_result(finding="first-win: 首胜打卡流程已修复，修复后尚未重新试")
        payload["verification"].append({"check_id": "unity.runtime", "scope": "current Unity build",
                                        "check": "Unity runtime retest", "status": "skipped", "command": "",
                                        "evidence": "The user has not rerun after the fix", "result": "Pending manual retest"})

        with self.services(implementation=(payload, "fixture-app"),
                           classification=lambda *_a, **_k: self.classification(task_id)) as calls:
            task = self.start(task_id, calls, mode="fast")

        self.assert_pending_acceptance(task, payload["manual_cases"])
        calls["fast"].assert_called_once()
        calls["standard"].assert_not_called()
        calls["review"].assert_called_once()
        self.assertEqual(task["execution"]["review"]["verdict"], "pass")
        self.assertTrue(any(case.get("issue_id") == "first-win"
                            for case in task["execution"]["result"]["manual_cases"]))
        self.assertTrue(all(item["status"] == "pending_verification"
                            for item in task["execution"]["result"]["issues"]))
        pending = next(row for row in task["execution"]["checkResults"]["items"] if row["check_id"] == "unity.runtime")
        self.assertEqual((pending["status"], pending["route"], pending["source"]), ("skipped", "verification", "reported"))

    def test_unrelated_history_scan_reaches_acceptance_with_every_failed_row_unchanged(self):
        task_id = self.seed_case()
        payload = self.paired_failed_result()
        payload["manual_cases"] = self.implementation_result()["manual_cases"]
        failures = copy.deepcopy(payload["verification"][-2:])
        before = server.worktree_change_snapshot(self.repo)

        with self.services(implementation=(payload, None),
                           classification=AssertionError("The server can classify this baseline without a model")) as calls:
            task = self.start(task_id, calls)

        self.assert_pending_acceptance(task, payload["manual_cases"])
        self.assert_failed_unchanged(task, failures)
        self.assertEqual(server.worktree_change_snapshot(self.repo), before)
        self.assertFalse(self.output_sink.exists())
        rows = [row for row in task["execution"]["checkResults"]["items"] if row["status"] == "failed"]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all((row["route"], row["source"]) == ("notice", "observed") for row in rows))
        self.assertEqual(len({row["record_id"] for row in rows}), 2)
        calls["standard"].assert_called_once()
        calls["model"].assert_not_called()
        calls["review"].assert_called_once()

    def test_real_business_failure_survives_optimistic_classification_and_unrelated_passing_repair(self):
        task_id = self.seed_case(code="class Feature { public bool RequiredCallbackConnected => false; }\n", mode="fast")
        payload = self.implementation_result(finding="callback: 必要回调没有接入")
        failure = {"check_id": "feature.callback", "check": "Callback integration", "scope": "current feature",
                   "command": "python3 Tools/verify_callback.py", "status": "failed", "result": "callback missing",
                   "evidence": "exit 1: required callback missing", "supersedes": []}
        payload["verification"].append(copy.deepcopy(failure))
        claims_success = self.implementation_result(finding="", outcome="completed")
        with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                self.services(implementation=(payload, "initial"),
                           classification=lambda *_a, **_k: self.classification(task_id, status="resolved")) as calls:
            waiting = self.start(task_id, calls, mode="fast")
            self.assert_failed_unchanged(waiting, [failure])
            automatic = waiting["execution"]["automaticRecovery"]
            self.assertEqual(automatic["status"], "continuation_scheduled")
            self.assertEqual(automatic["noProgressReadOnly"], 1)
            clock.return_value = automatic["nextRetryAt"] + 0.01
            for _ in range(4):
                server.poll_automatic_execution_recovery()
                self.drain(calls)
            task = server.get_task_copy(task_id)

        self.assertEqual(task["stage"], "execute")
        self.assertFalse(task["verification"]["approved"])
        self.assertEqual(task["execution"]["automaticRecovery"]["status"], "waiting_for_change")
        self.assertEqual(task["execution"]["automaticRecovery"]["stopReason"], "no_progress")
        self.assertEqual(task["execution"]["automaticRecovery"]["noProgressReadOnly"], 2)
        self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], 0)
        self.assertEqual(task["execution"]["automaticRecovery"]["checks"], 2)
        self.assert_failed_unchanged(task, [failure])
        self.assertEqual(task["execution"]["result"]["manual_cases"][:31], payload["manual_cases"])
        calls["fast"].assert_called_once()
        calls["standard"].assert_not_called()
        calls["model"].assert_called_once()
        calls["review"].assert_not_called()
        self.assertEqual(len(calls["threads"]), 2)
        row = next(item for item in task["execution"]["checkResults"]["items"] if item["check_id"] == "feature.callback")
        self.assertEqual((row["status"], row["route"], row["source"]), ("failed", "blocking", "reported"))
        self.assertFalse(task["execution"]["checkResults"]["can_continue"])
        # No automatic rewrite was justified. Even if a later repair reports
        # a different check passing, combining reports cannot erase this one.
        combined = server.merge_acceptance_fix_result(task["execution"]["result"], claims_success)
        self.assert_failed_unchanged({"execution": {"result": combined}}, [failure])

    def test_typed_fixed_runner_without_command_text_restores_acceptance_and_get_remains_read_only(self):
        task_id = self.seed_case()
        payload = self.implementation_result(finding="", outcome="completed")
        failure = copy.deepcopy(self.failed_log_result()["verification"][-1])
        failure.update({"command": "", "spec": {"type": "maintenance_log_scan", "args": {
            "scope": "task", "query": "CurrentExperiment"}}})
        payload["verification"].append(failure)

        with mock.patch.object(server.baseline_log_checks, "_report", wraps=server.baseline_log_checks._report) as scanner, \
                self.services(implementation=(payload, None),
                              classification=AssertionError("Typed requests use the fixed local runner")) as calls:
            task = self.start(task_id, calls)

        self.assertGreaterEqual(scanner.call_count, 2, "The whole repository and original task query must actually run")
        self.assert_pending_acceptance(task, payload["manual_cases"])
        self.assert_failed_unchanged(task, [failure])
        row = next(item for item in task["execution"]["checkResults"]["items"] if item["status"] == "failed")
        self.assertEqual((row["source"], row["route"], row["command"]), ("observed", "notice", ""))
        self.assertEqual(row["spec"], failure["spec"])
        stored = copy.deepcopy(server.TASKS[task_id])
        stored_bytes = server.task_file(task_id).read_bytes()
        with mock.patch.object(server, "run_codex_structured", side_effect=AssertionError("GET must not call models")), \
                mock.patch.object(server.baseline_log_checks, "_report", side_effect=AssertionError("GET must not rerun scanners")), \
                mock.patch.object(server.baseline_log_checks, "classify", side_effect=AssertionError("GET only validates existing evidence")):
            for _ in range(3):
                visible = server.get_task_copy(task_id)
                self.assertEqual(visible["stage"], "verify")
                self.assertEqual(visible["execution"]["checkResults"], task["execution"]["checkResults"])
                self.assertFalse(visible["verification"]["approved"])
        self.assertEqual(server.TASKS[task_id], stored)
        self.assertEqual(server.task_file(task_id).read_bytes(), stored_bytes)
        calls["model"].assert_not_called()

    def test_missing_required_input_waits_with_specific_next_step_and_does_not_loop(self):
        task_id = self.seed_case()
        payload = self.implementation_result(finding="country-map: 任务要求的国家映射文件尚未提供")
        next_action = "提供 business-input.json，包含 approved_country=US"

        with self.services(implementation=(payload, None),
                           classification=lambda *_a, **_k: self.classification(task_id, status="open", next_action=next_action)) as calls:
            task = self.start(task_id, calls)
            for _ in range(6):
                server.poll_automatic_execution_recovery()
                server.run_automatic_execution_recovery(task_id)
            self.drain(calls)

        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["automaticRecovery"]["status"], "waiting_for_change")
        self.assertFalse(task["verification"]["approved"])
        self.assertTrue(any(item["next_action"] == next_action for item in task["execution"]["recovery"]["issues"]))
        calls["standard"].assert_called_once()
        calls["model"].assert_called_once()
        calls["review"].assert_not_called()
        self.assertEqual(len(calls["threads"]), 1)

    def test_new_required_input_is_debounced_then_automatically_resumes_without_another_click(self):
        task_id = self.seed_case()
        payload = self.implementation_result(finding="country-map: 缺少国家映射")
        # The controller must be able to distinguish a new approved input
        # from a file known only to the mock classifier.
        seeded = server.TASKS[task_id]
        server.task_rules.update_from_discussion(seeded, {"rule_contract": {
            "rules": [{"id": "R-map", "statement": "country map", "applies_to": ["game"], "excludes": [],
                       "expected_behavior": "US approved", "source": "approved mapping"}],
            "checks": [{"check_id": "country-map", "rule_ids": ["R-map"], "scope": "current feature",
                        "phase": "acceptance", "required": True, "pass_criteria": "US approved",
                        "input_dependencies": {"paths": ["business-input.json"], "complete": True}}]}}, "now")
        digest = server.task_rules.current_digest(seeded)
        seeded["plan"]["ruleContractDigest"] = payload["rule_contract_digest"] = digest
        server.task_rules.confirm(seeded, "approved")
        with (self.repo / ".git/info/exclude").open("a") as ignored:
            ignored.write("\nbusiness-input.json\n")

        def inspect_configuration(*_args, **_kwargs):
            path = self.repo / "business-input.json"
            ready = path.is_file() and json.loads(path.read_text())["approved_country"] == "US"
            result, _ = self.classification(task_id, status="resolved" if ready else "open",
                                            next_action="提供 approved_country=US 的配置")
            return {**result, "rule_contract_digest": digest}, None

        review = {"verdict": "pass", "findings": [], "rule_contract_digest": digest}
        with self.services(implementation=(payload, None), classification=inspect_configuration, review=review) as calls:
            waiting = self.start(task_id, calls)
            generation = waiting["execution"]["automaticRecovery"]["generation"]
            self.assertEqual(waiting["execution"]["automaticRecovery"]["stopReason"], "external_input")
            self.assertFalse((self.repo / "business-input.json").exists())
            before = server.git_status(self.repo)["digest"]
            self.write("business-input.json", '{"approved_country": "pending"}\n')
            server.poll_automatic_execution_recovery()
            self.write("business-input.json", '{"approved_country": "US"}\n')
            self.assertEqual(server.git_status(self.repo)["digest"], before)
            server.poll_automatic_execution_recovery()
            self.assertEqual(len(calls["threads"]), 1, "A single observation is insufficient to assume editing stopped")
            server.poll_automatic_execution_recovery()
            self.drain(calls)
            task = server.get_task_copy(task_id)
            for _ in range(4):
                server.poll_automatic_execution_recovery()

        self.assert_pending_acceptance(task, payload["manual_cases"])
        self.assertEqual(len(calls["threads"]), 2)
        self.assertEqual(calls["model"].call_count, 2)
        calls["standard"].assert_called_once()
        calls["review"].assert_called_once()
        self.assertNotEqual(task["execution"]["automaticRecovery"]["generation"], generation)
        row = next(item for item in task["execution"]["checkResults"]["items"] if item["check_id"] == "country-map")
        self.assertEqual((row["status"], row["route"]), ("skipped", "verification"))
        self.assertTrue(any(item.get("required") is True and "R-map" in (item.get("rule_ids") or [])
                            for item in task["execution"]["result"]["manual_cases"]))

    def test_changed_source_outside_checkout_cannot_reuse_open_and_does_not_retrigger(self):
        task_id = self.seed_case()
        material = self.root / "export.json"
        material.write_text("{}")
        server.TASKS[task_id]["source"] = {"type": "file", "filePath": str(material), "fileName": material.name}
        payload = self.implementation_result(finding="export: 等待批准的配置")

        def classify(*_args, **_kwargs):
            status = "resolved" if json.loads(material.read_text()).get("approved") is True else "open"
            return self.classification(task_id, status=status, next_action="提供批准的配置")

        with self.services(implementation=(payload, None), classification=classify) as calls:
            waiting = self.start(task_id, calls)
            self.assertEqual(waiting["execution"]["automaticRecovery"]["stopReason"], "external_input")
            # Legacy v13 stored the source bytes in its material digest only.
            with server.mutate_task(task_id) as live:
                old = live["execution"]["automaticRecovery"]
                old.pop("externalWaitPolicy")
                old["externalWaitBasis"].pop("filesDigest")
                old["fingerprint"] = "legacy-fingerprint"
            for _ in range(3):
                server.poll_automatic_execution_recovery()
            self.assertEqual(len(calls["threads"]), 1, "Updating the console is not a new input")
            material.write_text('{"approved": false}')
            with mock.patch.object(server, "launch_job") as queue:
                server.poll_automatic_execution_recovery()
                queue.assert_not_called()
                server.poll_automatic_execution_recovery()
                queue.assert_called_once()
            material.write_text('{"approved": true}')
            server.launch_job(*queue.call_args.args)
            self.drain(calls)
            calls["model"].assert_called_once()
            server.poll_automatic_execution_recovery()
            calls["model"].assert_called_once()
            self.assertEqual(len(calls["threads"]), 2, "An edit while queued needs a new stable sample")
            for _ in range(4):
                server.poll_automatic_execution_recovery()
                self.drain(calls)
            task = server.get_task_copy(task_id)

        self.assert_pending_acceptance(task, payload["manual_cases"])
        self.assertEqual(calls["model"].call_count, 2)
        self.assertEqual(len(calls["threads"]), 3)
        calls["standard"].assert_called_once()
        calls["review"].assert_called_once()

    def test_user_pause_prevents_new_evidence_from_starting_jobs(self):
        task_id = self.seed_case()
        payload = self.implementation_result(finding="missing-input: 缺少必要输入")

        with self.services(implementation=(payload, None),
                           classification=lambda *_a, **_k: self.classification(task_id, status="open")) as calls:
            self.start(task_id, calls)
            paused = server.cancel_task(task_id)
            self.write("business-input.json", '{"approved_country": "US"}\n')
            for _ in range(4):
                server.poll_automatic_execution_recovery()
                server.run_automatic_execution_recovery(task_id)
            self.drain(calls)

        task = server.get_task_copy(task_id)
        self.assertFalse(task["execution"]["automaticRecovery"]["enabled"])
        self.assertEqual(task["execution"]["automaticRecovery"]["status"], "paused")
        self.assertEqual(task["execution"]["result"], paused["execution"]["result"])
        self.assertFalse(task["verification"]["approved"])
        calls["model"].assert_called_once()
        self.assertEqual(len(calls["threads"]), 1)

    def test_fast_mode_cannot_skip_an_existing_standard_review_failure(self):
        task_id = self.seed_case(mode="fast")
        payload = self.implementation_result(finding="expected-exclusion: 排除规则已核对")
        findings = [{"title": "Eligible Parent B still loses its required callback", "priority": "P1",
                     "file": self.code_path, "line": 1,
                     "detail": "The approved callback must run once for eligible Parent B."}]

        # This Review predates the request. A Review arriving while the model
        # is running changes the request basis and is tested separately.
        server.TASKS[task_id]["execution"]["previousReview"] = {"verdict": "needs_fix", "findings": findings}

        attempts = 0

        def implement(*_args, **_kwargs):
            nonlocal attempts
            attempts += 1
            result = copy.deepcopy(payload)
            if attempts > 1:
                result.update({"outcome": "completed", "blockers": []})
            return result, "fast-fixture"

        with self.services(implementation=implement,
                           classification=lambda *_a, **_k: self.classification(task_id, status="resolved"),
                           review={"verdict": "needs_fix", "findings": findings}) as calls:
            task = self.start(task_id, calls, mode="fast")
            for _ in range(3):
                server.poll_automatic_execution_recovery()

        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["phase"], "review")
        self.assertEqual(task["execution"]["review"]["findings"], findings)
        self.assertFalse(task["verification"]["approved"])
        self.assertEqual(calls["review"].call_count, 3)
        self.assertEqual(calls["standard"].call_count, 2)
        calls["fast"].assert_called_once()
        self.assertEqual(task["execution"]["flowMode"], "standard")
        self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], 2)
        self.assertEqual(task["execution"]["automaticRecovery"]["stopReason"], "no_progress")
        self.assertEqual(task["execution"]["automaticRecovery"]["status"], "waiting_for_change")
        self.assertEqual(len(calls["threads"]), 1)

    def test_review_arriving_during_fast_recheck_blocks_stale_resolution(self):
        task_id = self.seed_case(mode="fast")
        review = {"verdict": "needs_fix", "findings": [{"file": self.code_path, "line": 1, "priority": "P1",
                  "title": "Missing callback", "detail": "Parent B still misses the required callback."}]}

        def classify(*_args, **_kwargs):
            with server.mutate_task(task_id) as live:
                live["execution"]["previousReview"] = copy.deepcopy(review)
            return self.classification(task_id, status="resolved")

        with self.services(implementation=(self.implementation_result(), None), classification=classify) as calls:
            task = self.start(task_id, calls, mode="fast")
        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["previousReview"], review)
        self.assertEqual(task["execution"]["blockerRecheck"]["status"], "error")
        self.assertEqual(task["execution"]["automaticRecovery"]["status"], "paused")
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        calls["model"].assert_called_once()
        calls["review"].assert_not_called()
        calls["standard"].assert_not_called()

    def advance_retry(self, task_id, clock, calls):
        automatic = server.get_task_copy(task_id)["execution"]["automaticRecovery"]
        self.assertEqual(automatic["status"], "retry_scheduled")
        self.assertIsInstance(automatic["nextRetryAt"], (float, int))
        clock.return_value = automatic["nextRetryAt"] + 0.01
        server.poll_automatic_execution_recovery()
        self.drain(calls)
        return server.get_task_copy(task_id)

    def test_typed_service_outage_retries_when_due_and_resumes_original_manual_acceptance(self):
        for code, message in (("transient_service", "HTTP 503 Service Unavailable"),
                              ("timeout", "Read-only blocker check timed out")):
            with self.subTest(code=code):
                task_id = self.seed_case()
                payload = self.implementation_result(finding="fixed: 修复后等待复测")
                attempts = 0

                def classify_after_outage(*_args, **_kwargs):
                    nonlocal attempts
                    attempts += 1
                    if attempts == 1:
                        raise server.ExecutionServiceError(message, code=code)
                    return self.classification(task_id)

                with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                        self.services(implementation=(payload, None), classification=classify_after_outage) as calls:
                    stopped = self.start(task_id, calls)
                    automatic = stopped["execution"]["automaticRecovery"]
                    generation = automatic["generation"]
                    self.assertEqual(automatic["status"], "retry_scheduled")
                    self.assertEqual(stopped["stage"], "execute")
                    self.assertFalse(stopped["verification"]["approved"])
                    for _ in range(3):
                        server.poll_automatic_execution_recovery()
                    self.assertEqual(len(calls["threads"]), 1, "A service outage must not create a tight retry loop")
                    task = self.advance_retry(task_id, clock, calls)

                self.assert_pending_acceptance(task, payload["manual_cases"])
                self.assertEqual(task["execution"]["automaticRecovery"]["generation"], generation)
                self.assertLessEqual(task["execution"]["automaticRecovery"]["transportRetries"], 3)
                self.assertIn(code, json.dumps(task["execution"]["automaticRecovery"]["transportHistory"]))
                self.assertTrue(any(item.get("status") == "error" and message in item.get("error", "")
                                    for item in task["execution"]["blockerRecheckHistory"]))
                calls["standard"].assert_called_once()
                self.assertEqual(calls["model"].call_count, 2)
                calls["review"].assert_called_once()
                self.assertEqual(len(calls["threads"]), 2)

    def test_persistent_service_outage_exhausts_three_retries_without_resetting_budget_or_evidence(self):
        task_id = self.seed_case()
        payload = self.implementation_result(finding="fixed: 待复测")
        failure = {"check_id": "fixture.runtime", "check": "Original runtime failure", "scope": "current feature",
                   "status": "failed", "result": "Original failure retained", "command": "", "evidence": "observed before outage"}
        payload["verification"].append(copy.deepcopy(failure))

        def unavailable(*_args, **_kwargs):
            raise server.ExecutionServiceError("HTTP 503 Service Unavailable", code="transient_service")

        with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                self.services(implementation=(payload, None), classification=unavailable) as calls:
            stopped = self.start(task_id, calls)
            generation = stopped["execution"]["automaticRecovery"]["generation"]
            for _ in range(3):
                task = self.advance_retry(task_id, clock, calls)
            self.assertEqual(task["execution"]["automaticRecovery"]["status"], "retry_exhausted")
            clock.return_value += 10_000
            for _ in range(5):
                server.poll_automatic_execution_recovery()
                server.run_automatic_execution_recovery(task_id)
            self.drain(calls)

        task = server.get_task_copy(task_id)
        self.assertEqual(task["stage"], "execute")
        self.assertFalse(task["verification"]["approved"])
        self.assertEqual(task["execution"]["automaticRecovery"]["generation"], generation)
        self.assertEqual(task["execution"]["automaticRecovery"]["transportRetries"], 3)
        self.assert_failed_unchanged(task, [failure])
        self.assertEqual(task["execution"]["result"]["manual_cases"][:31], payload["manual_cases"])
        calls["standard"].assert_called_once()
        self.assertEqual(calls["model"].call_count, 4)
        calls["review"].assert_not_called()
        self.assertEqual(len(calls["threads"]), 4)

    def test_review_timeout_retries_review_and_preserves_implementation_and_manual_cases(self):
        task_id = self.seed_case()
        payload = self.implementation_result(finding="", outcome="completed")
        attempts = 0

        def review_after_timeout(*_args, **_kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise server.ExecutionServiceError("Independent Code Review timed out", code="timeout")
            return {"verdict": "pass", "findings": []}

        with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                self.services(implementation=(payload, None),
                              classification=AssertionError("No reclassification for Review retry"), review=review_after_timeout) as calls:
            stopped = self.start(task_id, calls)
            self.assertEqual(stopped["execution"]["phase"], "review")
            task = self.advance_retry(task_id, clock, calls)

        self.assert_pending_acceptance(task, payload["manual_cases"])
        calls["standard"].assert_called_once()
        calls["model"].assert_not_called()
        self.assertEqual(calls["review"].call_count, 2)
        self.assertEqual(len(calls["threads"]), 2)

    def test_implementation_interruption_resumes_saved_edits_and_stops_after_three_failures(self):
        task_id = self.seed_case()
        partial = "class Feature { /* Partial edit before connection lost. */ }\n"
        starts = []

        def interrupted(*_args, **_kwargs):
            execution = server.get_task_state_copy(task_id)["execution"]
            starts.append((bool(execution.get("resumeFromCheckpoint")), (self.repo / self.code_path).read_text()))
            if len(starts) == 1:
                self.write(self.code_path, partial)
            raise server.ExecutionServiceError("HTTP 503 during implementation", code="transient_service")

        with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                self.services(implementation=interrupted, classification=AssertionError("No read-only replay")) as calls:
            task = self.start(task_id, calls)
            for attempt in (1, 2):
                state = task["execution"]["automaticRecovery"]
                self.assertEqual(state["status"], "continuation_scheduled")
                self.assertEqual(state["resumeKind"], "implementation")
                self.assertEqual(state["implementationInterruptions"], attempt)
                clock.return_value = state["nextRetryAt"] + 0.01
                server.poll_automatic_execution_recovery()
                self.drain(calls)
                task = server.get_task_copy(task_id)
            clock.return_value += 10000
            for _ in range(3):
                server.poll_automatic_execution_recovery()
                self.drain(calls)
            task = server.get_task_copy(task_id)
        state = task["execution"]["automaticRecovery"]
        self.assertEqual(state["status"], "waiting_for_change")
        self.assertEqual(state["stopReason"], "transport_exhausted")
        self.assertEqual(state["implementationInterruptions"], 3)
        self.assertEqual((state["transportRetries"], state["repairs"]), (0, 0))
        self.assertFalse(starts[0][0])
        self.assertEqual(starts[1:], [(True, partial), (True, partial)])
        self.assertEqual((self.repo / self.code_path).read_text(), partial)
        self.assertEqual(task["stage"], "execute")
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        self.assertEqual(calls["standard"].call_count, 3)
        calls["model"].assert_not_called()
        calls["review"].assert_not_called()

    def test_legacy_implementation_service_error_is_not_automatically_replayed_as_a_read_only_check(self):
        task_id = self.seed_case()

        def interrupted_implementation(*_args, **_kwargs):
            self.write(self.code_path, "class Feature { /* Partial edit before connection lost. */ }\n")
            raise server.ExecutionServiceError("HTTP 503 during implementation", code="transient_service")

        arm = server.arm_automatic_recovery
        with mock.patch.object(server, "arm_automatic_recovery",
                               side_effect=lambda execution, feedback="", **_: arm(execution, feedback, continuous=False)), \
                mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                self.services(implementation=interrupted_implementation,
                              classification=AssertionError("Implementation failure is not a read-only classifier failure")) as calls:
            stopped = self.start(task_id, calls)
            clock.return_value += 10_000
            for _ in range(4):
                server.poll_automatic_execution_recovery()
            self.drain(calls)

        self.assertEqual(stopped["stage"], "execute")
        self.assertFalse(stopped["verification"]["approved"])
        self.assertNotEqual(stopped["execution"]["automaticRecovery"]["status"], "retry_scheduled")
        self.assertIn("Partial edit", (self.repo / self.code_path).read_text())
        calls["standard"].assert_called_once()
        calls["model"].assert_not_called()
        calls["review"].assert_not_called()
        self.assertEqual(len(calls["threads"]), 1)

    def test_user_pause_cancels_scheduled_service_retry(self):
        task_id = self.seed_case()
        payload = self.implementation_result()

        def unavailable(*_args, **_kwargs):
            raise server.ExecutionServiceError("HTTP 503 Service Unavailable", code="transient_service")

        with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                self.services(implementation=(payload, None), classification=unavailable) as calls:
            self.start(task_id, calls)
            paused = server.cancel_task(task_id)
            clock.return_value += 10_000
            for _ in range(4):
                server.poll_automatic_execution_recovery()
            self.drain(calls)

        task = server.get_task_copy(task_id)
        self.assertFalse(task["execution"]["automaticRecovery"]["enabled"])
        self.assertEqual(task["execution"]["automaticRecovery"]["status"], "paused")
        self.assertEqual(task["execution"]["result"], paused["execution"]["result"])
        self.assertFalse(task["verification"]["approved"])
        calls["model"].assert_called_once()
        self.assertEqual(len(calls["threads"]), 1)

    def test_service_restart_preserves_scheduled_retry_budget_and_then_resumes_once(self):
        task_id = self.seed_case()
        payload = self.implementation_result(finding="fixed: 修复后等待复测")
        attempts = 0

        def temporary_outage(*_args, **_kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise server.ExecutionServiceError("Read-only request disconnected", code="disconnected")
            return self.classification(task_id)

        with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                self.services(implementation=(payload, None), classification=temporary_outage) as calls:
            stopped = self.start(task_id, calls)
            before = copy.deepcopy(stopped["execution"]["automaticRecovery"])
            self.assertEqual(before["status"], "retry_scheduled")
            server.TASKS.clear()
            server.load_tasks()
            restored = server.get_task_copy(task_id)
            automatic = restored["execution"]["automaticRecovery"]
            for key in ("status", "generation", "transportRetries", "nextRetryAt", "transportHistory"):
                self.assertEqual(automatic[key], before[key])
            task = self.advance_retry(task_id, clock, calls)

        self.assert_pending_acceptance(task, payload["manual_cases"])
        self.assertEqual(task["execution"]["automaticRecovery"]["generation"], before["generation"])
        self.assertEqual(calls["model"].call_count, 2)
        calls["standard"].assert_called_once()
        self.assertEqual(len(calls["threads"]), 2)

    def test_plain_workflow_failure_is_not_reclassified_as_a_retryable_service_error_by_its_text(self):
        task_id = self.seed_case()
        payload = self.implementation_result(finding="real-problem: 真实实施问题")

        with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                self.services(implementation=(payload, None),
                              classification=server.WorkflowError("业务资料中的 timeout / 503 文字不是服务异常")) as calls:
            stopped = self.start(task_id, calls)
            clock.return_value += 10_000
            for _ in range(4):
                server.poll_automatic_execution_recovery()
            self.drain(calls)

        self.assertEqual(stopped["stage"], "execute")
        self.assertFalse(stopped["verification"]["approved"])
        self.assertNotEqual(stopped["execution"]["automaticRecovery"]["status"], "retry_scheduled")
        calls["model"].assert_called_once()
        calls["standard"].assert_called_once()
        self.assertEqual(len(calls["threads"]), 1)

    def test_new_user_failure_while_review_retry_waits_is_rechecked_before_old_review_can_pass(self):
        for add_failed_row in (False, True):
            with self.subTest(add_failed_row=add_failed_row):
                task_id = self.seed_case()
                payload = self.implementation_result(finding="", outcome="completed")
                note = "刚在当前版本复测，首胜后流程仍卡住，之前的问题没有解决"
                attempts = 0

                def old_review(*_args, **_kwargs):
                    nonlocal attempts
                    attempts += 1
                    if attempts == 1:
                        raise server.ExecutionServiceError("HTTP 503 during Review", code="transient_service")
                    return {"verdict": "pass", "findings": []}

                with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                        self.services(implementation=(payload, None), review=old_review,
                                      classification=lambda *_a, **_k: self.classification(
                                          task_id, status="open", next_action="定位用户刚报告的当前版本真实失败")) as calls:
                    self.start(task_id, calls)
                    with server.mutate_task(task_id) as live:
                        server.blocker_recovery.record_user_input(live, source="execution", note=note)
                        if add_failed_row:
                            live["execution"]["result"]["verification"].append({
                                "check_id": "runtime.new-failure", "check": "Current first-win flow",
                                "scope": "current device run", "command": "", "status": "failed",
                                "result": "Flow still stopped", "evidence": note,
                            })
                    task = self.advance_retry(task_id, clock, calls)

                self.assertEqual(task["stage"], "execute")
                self.assertFalse(task["verification"]["approved"])
                self.assertTrue(any(item.get("note") == note for item in task["userInputHistory"]))
                self.assertTrue(any(item["status"] == "open" for item in task["execution"]["recovery"]["issues"]))
                if add_failed_row:
                    self.assertTrue(any(item.get("check_id") == "runtime.new-failure" and item["status"] == "failed"
                                        for item in task["execution"]["result"]["verification"]))
                calls["standard"].assert_called_once()
                calls["review"].assert_called_once()
                calls["model"].assert_called_once()
                self.assertEqual(task["execution"]["result"]["manual_cases"][:31], payload["manual_cases"])

    def test_new_failure_arriving_during_retried_review_is_not_overwritten_by_its_pass(self):
        for add_failed_row in (False, True):
            with self.subTest(add_failed_row=add_failed_row):
                task_id = self.seed_case()
                payload = self.implementation_result(finding="", outcome="completed")
                note = "连接恢复后的 Review 还在运行时，我复测又出现原错误"
                attempts = 0

                def review_with_concurrent_report(*_args, **_kwargs):
                    nonlocal attempts
                    attempts += 1
                    if attempts == 1:
                        raise server.ExecutionServiceError("HTTP 503 during Review", code="transient_service")
                    with server.mutate_task(task_id) as live:
                        server.blocker_recovery.record_user_input(live, source="execution", note=note)
                        if add_failed_row:
                            live["execution"]["result"]["verification"].append({
                                "check_id": "runtime.concurrent-failure", "check": "Concurrent runtime failure",
                                "scope": "current device run", "command": "", "status": "failed",
                                "result": "Original bug reproduced", "evidence": note,
                            })
                    return {"verdict": "pass", "findings": []}

                with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock, \
                        self.services(implementation=(payload, None), review=review_with_concurrent_report,
                                      classification=AssertionError("A stale Review cannot silently reclassify the new report")) as calls:
                    self.start(task_id, calls)
                    task = self.advance_retry(task_id, clock, calls)

                self.assertEqual(task["stage"], "execute")
                self.assertNotEqual(task["execution"]["status"], "complete")
                self.assertFalse(task["verification"]["approved"])
                self.assertTrue(any(item.get("note") == note for item in task["userInputHistory"]))
                if add_failed_row:
                    self.assertTrue(any(item.get("check_id") == "runtime.concurrent-failure" and item["status"] == "failed"
                                        for item in task["execution"]["result"]["verification"]))
                calls["standard"].assert_called_once()
                calls["model"].assert_not_called()
                self.assertEqual(calls["review"].call_count, 2)
                self.assertEqual(task["execution"]["result"]["manual_cases"][:31], payload["manual_cases"])

    def seed_legacy_internal_transport_pause(self, *, retries=1):
        task_id = self.seed_case()
        payload = self.paired_failed_result()
        payload["manual_cases"] = self.implementation_result()["manual_cases"]
        error = "unexpected status 503 Service Unavailable: previous read-only check could not finish"
        with server.mutate_task(task_id) as task:
            task["execution"].update({
                "status": "error", "phase": "blocker_recheck", "error": error, "result": payload,
                "recheckBlockers": True, "completionBlockers": ["自动检查未通过：Maintenance log scan"],
                "blockerRecheck": {"status": "error", "error": error,
                    "baseline": server.execution_recheck_context(task, server.git_status(self.repo)),
                    "blockers": server.blocker_recovery.normalize_blockers(["自动检查未通过：Maintenance log scan"])},
                "automaticRecovery": {
                    "enabled": True, "status": "paused", "generation": "legacy-recovery-generation",
                    "feedback": "", "checks": 1, "repairs": 0, "transportRetries": retries,
                    "transportHistory": [{"event": "original-interruption", "error": error}],
                    "reason": "本轮执行中断，已保留结果；不会自动重复失败的调用。",
                },
            })
        return task_id

    def test_one_queue_failure_does_not_stop_observation_or_recovery_of_another_task(self):
        task_id = self.seed_legacy_internal_transport_pause(retries=0)
        other_id = "00000000-0000-0000-0000-000000000052"
        other = copy.deepcopy(server.TASKS[task_id])
        other["id"] = other_id
        other["execution"]["automaticRecovery"]["generation"] = "other-recovery-generation"
        server.TASKS[other_id] = other
        with server.mutate_task(other_id):
            pass

        with mock.patch.object(server.time, "time", return_value=1_800_000_000.0) as clock:
            server.TASKS.clear()
            server.load_tasks()
            ordered = {identity: server.TASKS[identity] for identity in (task_id, other_id)}
            server.TASKS.clear()
            server.TASKS.update(ordered)
            original = copy.deepcopy(server.get_task_copy(task_id)["execution"]["result"])
            clock.return_value = max(server.TASKS[item]["execution"]["automaticRecovery"]["nextRetryAt"]
                                     for item in (task_id, other_id)) + 0.01
            original_launch = server.launch_job
            attempted = []

            def one_queue_is_unavailable(identity, name, target):
                attempted.append(identity)
                if identity == task_id:
                    raise server.WorkflowError("The first task queue is temporarily unavailable")
                return original_launch(identity, name, target)

            with self.services(implementation=AssertionError("Observer recovery must not reimplement"),
                               classification=lambda identity, *_a, **_k: self.classification(identity)) as calls, \
                    mock.patch.object(server, "launch_job", side_effect=one_queue_is_unavailable):
                server.poll_automatic_execution_recovery()
                self.drain(calls)

        self.assertEqual(attempted, [task_id, other_id], "The queue failure must happen before the second task is observed")
        failed_queue = server.get_task_copy(task_id)
        self.assertEqual(failed_queue["stage"], "execute")
        self.assertEqual(failed_queue["execution"]["result"], original)
        self.assertEqual(failed_queue["execution"]["automaticRecovery"]["status"], "retry_scheduled")
        self.assertEqual(failed_queue["execution"]["automaticRecovery"]["transportRetries"], 1)
        self.assertFalse(failed_queue["verification"]["approved"])
        recovered = server.get_task_copy(other_id)
        self.assert_pending_acceptance(recovered, original["manual_cases"])
        self.assert_failed_unchanged(recovered, [item for item in original["verification"] if item["status"] == "failed"])
        calls["model"].assert_called_once()
        calls["review"].assert_called_once()
        self.assertEqual(len(calls["threads"]), 1)

    def test_load_migrates_only_legacy_internal_read_only_service_pause_once_and_preserves_evidence(self):
        for reason in ("eligible", "user_paused", "archived", "approved", "committed", "business_error", "user_reason", "plan_unapproved"):
            with self.subTest(reason=reason):
                task_id = self.seed_legacy_internal_transport_pause()
                with server.mutate_task(task_id) as task:
                    if reason == "user_paused":
                        task["execution"]["automaticRecovery"]["enabled"] = False
                    elif reason == "archived":
                        task["archivedAt"] = "2026-10-28T12:00:00+08:00"
                    elif reason == "approved":
                        task["verification"]["approved"] = True
                    elif reason == "committed":
                        task["git"]["committed"] = True
                    elif reason == "business_error":
                        task["execution"]["error"] = "Current required callback is missing; service was available"
                    elif reason == "user_reason":
                        task["execution"]["automaticRecovery"]["reason"] = "用户主动暂停自动执行"
                    elif reason == "plan_unapproved":
                        task["plan"]["approved"] = False
                before = copy.deepcopy(server.TASKS[task_id])
                with mock.patch.object(server.time, "time", return_value=1_800_000_000.0), \
                        mock.patch.object(server, "run_codex_structured", side_effect=AssertionError("Loading state cannot call a model")), \
                        mock.patch.object(server, "launch_job", side_effect=AssertionError("Loading state cannot start jobs")):
                    server.TASKS.clear()
                    server.load_tasks()
                    task = server.get_task_copy(task_id)
                    execution = task["execution"]
                    automatic = execution["automaticRecovery"]
                    self.assertEqual(execution["error"], before["execution"]["error"])
                    self.assertEqual(execution["result"], before["execution"]["result"])
                    self.assertEqual(execution["blockerRecheck"], before["execution"]["blockerRecheck"])
                    self.assertEqual(automatic["transportRetries"], 1)
                    self.assertEqual(automatic["checks"], 1)
                    self.assertEqual(automatic["repairs"], 0)
                    if reason == "eligible":
                        self.assertEqual(automatic["status"], "retry_scheduled")
                        self.assertEqual(automatic["transportRecoveryVersion"], 1)
                        self.assertEqual(automatic["generation"], before["execution"]["automaticRecovery"]["generation"])
                        self.assertEqual(automatic["transportHistory"][0], before["execution"]["automaticRecovery"]["transportHistory"][0])
                        disk = json.loads(server.task_file(task_id).read_text())
                        self.assertEqual(disk["execution"]["automaticRecovery"], automatic)
                        once = copy.deepcopy(automatic)
                        events = copy.deepcopy(task["events"])
                        server.TASKS.clear()
                        server.load_tasks()
                        twice = server.get_task_copy(task_id)
                        self.assertEqual(twice["execution"]["automaticRecovery"], once)
                        self.assertEqual(twice["events"], events)
                        self.assertFalse(twice["verification"]["approved"])
                    else:
                        self.assertEqual(automatic, before["execution"]["automaticRecovery"])

    def test_policy_upgrade_wakes_waiting_tasks_once_and_open_issues_do_not_loop(self):
        for updated_status in ("pending_verification", "resolved", "open"):
            with self.subTest(updated_status=updated_status):
                task_id = self.seed_case()
                payload = self.implementation_result(finding="policy-scope: 旧规则下反馈仍待核实")
                current_reply = "open"
                before_files = server.worktree_change_snapshot(self.repo)

                def classify_under_current_policy(*_args, **_kwargs):
                    return self.classification(task_id, status=current_reply,
                                               next_action="按当前规则核实后保留必要的人工复测或待补输入")

                with self.services(implementation=(payload, None), classification=classify_under_current_policy) as calls:
                    with mock.patch.object(server, "RECOVERY_POLICY_VERSION", "legacy-recovery-policy"):
                        waiting = self.start(task_id, calls)
                        self.assertEqual(waiting["execution"]["automaticRecovery"]["status"], "waiting_for_change")
                        old_generation = waiting["execution"]["automaticRecovery"]["generation"]
                        old_fingerprint = waiting["execution"]["automaticRecovery"]["fingerprint"]
                        for _ in range(2):
                            server.poll_automatic_execution_recovery()
                        self.assertEqual(len(calls["threads"]), 1)

                    current_reply = updated_status
                    with mock.patch.object(server, "RECOVERY_POLICY_VERSION", "structured-checks-v1"):
                        server.poll_automatic_execution_recovery()
                        self.assertEqual(len(calls["threads"]), 1, "A policy change also requires two stable observations")
                        server.poll_automatic_execution_recovery()
                        self.drain(calls)
                        task = server.get_task_copy(task_id)
                        for _ in range(6):
                            server.poll_automatic_execution_recovery()
                            server.run_automatic_execution_recovery(task_id)
                        self.drain(calls)
                        if updated_status == "open":
                            self.assertEqual(task["stage"], "execute")
                            automatic = task["execution"]["automaticRecovery"]
                            self.assertEqual(automatic["status"], "waiting_for_change")
                            self.assertNotEqual(automatic["fingerprint"], old_fingerprint)
                            self.assertEqual(automatic["fingerprint"], server.automatic_recovery_fingerprint(task))
                            self.assertTrue(any(issue["status"] == "open" for issue in task["execution"]["recovery"]["issues"]))
                            calls["review"].assert_not_called()
                        else:
                            self.assert_pending_acceptance(task, payload["manual_cases"])
                            calls["review"].assert_called_once()

                self.assertFalse(task["verification"]["approved"])
                self.assertEqual(task["execution"]["result"]["manual_cases"][:31], payload["manual_cases"])
                self.assertNotEqual(task["execution"]["automaticRecovery"]["generation"], old_generation)
                self.assertEqual(server.worktree_change_snapshot(self.repo), before_files)
                self.assertEqual(calls["model"].call_count, 2, "One initial classification and one policy refresh only")
                calls["standard"].assert_called_once()
                self.assertEqual(len(calls["threads"]), 2)


if __name__ == "__main__":
    unittest.main()
