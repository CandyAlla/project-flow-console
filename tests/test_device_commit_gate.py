"""Real Git regression for continuing a confirmed commit into device acceptance.

Only scanner subprocesses and isolated Git repositories are real. Device
metadata, job launch, model transports, and every physical phone are mocked.
"""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import device_acceptance
import device_automation
import device_discovery
import device_model
import test_commit_baseline_continuity as continuity
from test_device_automation import png


server = continuity.server


class DeviceCommitGateTests(unittest.TestCase):
    for _name in (
        "setUp", "tearDown", "seed_execution_task", "quick_result", "write",
        "seed_log_baseline", "failed_log_result", "execute", "old_log", "own_log",
        "code_path", "scanner_path", "ready", "manual_commit", "no_models",
    ):
        locals()[_name] = getattr(continuity.CommitBaselineContinuityTests, _name)
    log_text = staticmethod(continuity.CommitBaselineContinuityTests.log_text)

    def confirmed(self, *, changed=True, runtime_pending=False):
        task_id, _ = self.ready()
        if runtime_pending:
            with server.mutate_task(task_id) as task:
                task["execution"]["result"].setdefault("issues", []).append({
                    "id": "DEVICE-01", "status": "pending_verification",
                    "finding": "iOS 生命周期需要实际手机验证", "evidence": ["实施已完成，设备证据待采集"],
                })
                task["execution"]["result"]["verification"].append({
                    "check_id": "device.lifecycle", "scope": "runtime", "check": "iOS lifecycle",
                    "status": "skipped", "result": "等待已安装测试包的 iPhone", "evidence": "尚未连接设备",
                })
        if changed:
            self.write(self.code_path, "class Feature { public bool Enabled => true; /* external commit */ }\n")
        status = self.manual_commit()
        with self.no_models():
            if changed:
                # Device readiness still needs current evidence. Registration
                # itself no longer performs this optional maintenance action.
                server.commit_check_recheck.refresh(server.DEVICE_CONTROLLER, task_id, status["digest"])
            server.confirm_manual_commit(task_id, status["digest"])
        task = server.get_task_copy(task_id)
        self.assertTrue(task["git"]["committed"])
        self.assertEqual(task["stage"], "verify")
        self.assertFalse(task["verification"]["approved"])
        if changed:
            self.assertIn("commitCheckRecheck", task["execution"])
        return task_id, task

    def payload(self, task):
        return {"selectionMode": "connected", "platform": "ios", "deviceId": "fixture-iphone",
                "commitId": task["git"]["commitId"], "caseIndexes": [0]}

    def observed(self):
        return {"platform": "ios", "deviceId": "fixture-iphone", "appId": "com.fixture.game",
                "packageVersion": "1.17.0 (27)", "appiumUrl": "http://127.0.0.1:4723",
                "logSource": "appium", "installedApp": {"version": "1.17.0", "build": "27", "source": "fixture"}}

    def start(self, task_id):
        task = server.get_task_copy(task_id)
        with self.no_models(), mock.patch.object(device_discovery, "prepare", return_value=self.observed()) as prepare, \
                mock.patch.object(server, "launch_job") as launch:
            result = device_acceptance.start(server, task_id, self.payload(task))
        prepare.assert_called_once()
        # Inspect the evidence the real gate supplied to discovery.
        execution = prepare.call_args.args[1]["execution"]
        assessment = execution["baselineLogAssessment"]
        status = server.git_status(self.repo)
        self.assertEqual(assessment["basis"]["head"], status["head"])
        self.assertEqual(assessment["basis"]["code_digest"], status["digest"])
        self.assertEqual(assessment["affected_paths"], [self.old_log])
        self.assertEqual(assessment["task_log_paths"], [self.own_log])
        check, = [row for row in execution["checkResults"]["items"]
                  if row["check_id"] == "experiment.maintenance-log-search"]
        self.assertEqual((check["status"], check["route"]), ("failed", "notice"))
        published = result["execution"]
        self.assertEqual(published["checkResults"]["counts"]["blocking"], 0)
        self.assertEqual(published["checkResults"]["counts"]["notice"], 1)
        self.assertEqual(published["baselineLogAssessment"]["basis"], assessment["basis"])
        launch.assert_called_once()
        self.assertFalse(result["verification"]["approved"])
        self.assertEqual(result["stage"], "verify")
        self.assertEqual(result["deviceAcceptance"]["runs"][-1]["status"], "queued")
        return result

    def assert_refused_before_device(self, task_id):
        before = server.get_task_copy(task_id)
        with self.no_models(), mock.patch.object(device_discovery, "prepare") as prepare, \
                mock.patch.object(server, "launch_job") as launch, self.assertRaises(server.WorkflowError) as raised:
            device_acceptance.start(server, task_id, self.payload(before))
        prepare.assert_not_called()
        launch.assert_not_called()
        current = server.get_task_copy(task_id)
        self.assertFalse(current["verification"]["approved"])
        self.assertEqual(current["deviceAcceptance"].get("runs", []), before["deviceAcceptance"].get("runs", []))
        self.assertEqual(current["execution"]["result"], before["execution"]["result"])
        self.assertEqual(current["execution"]["taskChangedFileFingerprints"], before["execution"]["taskChangedFileFingerprints"])
        return str(raised.exception)

    def assert_ledger_preserved(self, result, original):
        self.assertEqual(result["execution"]["result"], original["execution"]["result"])
        self.assertEqual(result["execution"]["review"], original["execution"]["review"])
        self.assertEqual(result["execution"]["taskChangedFileFingerprints"], original["execution"]["taskChangedFileFingerprints"])
        failed = [check for check in result["execution"]["result"]["verification"] if check["status"] == "failed"]
        self.assertTrue(any(check["check_id"] == "experiment.maintenance-log-search" for check in failed))

    def test_confirmed_receipt_survives_unchanged_commit_and_starts_device_gate(self):
        task_id, original = self.confirmed()
        result = self.start(task_id)
        self.assert_ledger_preserved(result, original)

    def test_unchanged_owned_bytes_need_no_external_commit_receipt(self):
        task_id, original = self.confirmed(changed=False)
        self.assertNotIn("commitCheckRecheck", original["execution"])
        result = self.start(task_id)
        self.assert_ledger_preserved(result, original)

    def test_changed_worktree_digest_requires_current_baseline_evidence(self):
        task_id, original = self.confirmed()
        receipt = original["execution"]["commitCheckRecheck"]
        self.write("foreign-font.asset", "unrelated user draft after commit confirmation\n")
        status = server.git_status(self.repo)
        context = server.execution_recheck_context(original, status)
        self.assertEqual(receipt["basis"]["head"], status["head"])
        self.assertNotEqual(receipt["basis"]["code_digest"], status["digest"])
        self.assertEqual(receipt["sourceSignature"], server.commit_check_recheck.source_signature(original))
        self.assertEqual(receipt["fingerprints"], server.commit_check_recheck.committed_fingerprints(original, context))
        self.assertIs(server.commit_check_recheck.candidate(original, context), original)
        with mock.patch.object(server.assessment_reuse, "get", return_value=None), \
                mock.patch.object(server.baseline_log_checks, "classify", return_value=None):
            self.assertIn("experiment.maintenance-log-search", self.assert_refused_before_device(task_id))
        started = self.start(task_id)
        self.assert_ledger_preserved(started, original)
        self.assertEqual(started["execution"]["commitCheckRecheck"], receipt)
        self.assertEqual(server.git_status(self.repo)["digest"], status["digest"])
        self.assertEqual((self.repo / "foreign-font.asset").read_text(), "unrelated user draft after commit confirmation\n")

    def test_new_head_invalidates_confirmed_device_start(self):
        task_id, original = self.confirmed()
        continuity.controller.run(["git", "commit", "--allow-empty", "-m", "later unrelated commit"], self.repo)
        current_head = server.git_status(self.repo)["head"]
        message = self.assert_refused_before_device(task_id)
        self.assertIn(original["git"]["commitId"][:7], message)
        self.assertIn(current_head[:7], message)
        self.assertIn("真机验收", message)
        self.assertNotIn("任务日志检索", message)
        self.assertNotIn("不能提前提交", message)

    def test_start_publishes_the_check_made_after_device_discovery(self):
        task_id, original = self.confirmed()

        def discover(_controller, _task, _payload):
            self.write("foreign-font.asset", "unrelated draft created during discovery\n")
            return self.observed()

        with self.no_models(), mock.patch.object(device_discovery, "prepare", side_effect=discover), \
                mock.patch.object(server, "launch_job") as launch:
            result = device_acceptance.start(server, task_id, self.payload(original))
        launch.assert_called_once()
        digest = server.git_status(self.repo)["digest"]
        self.assertNotEqual(digest, original["execution"]["commitCheckRecheck"]["basis"]["code_digest"])
        for task in (server.get_task_state_copy(task_id), result):
            self.assertEqual(task["execution"]["baselineLogAssessment"]["basis"]["code_digest"], digest)
            self.assertEqual(task["execution"]["checkResults"]["counts"]["blocking"], 0)
            self.assertEqual(task["deviceAcceptance"]["runs"][-1]["status"], "queued")
            self.assert_ledger_preserved(task, original)

    def test_new_committed_owned_code_reports_version_before_stale_log_failure(self):
        task_id, original = self.confirmed()
        self.write(self.code_path, "class Feature { public bool Enabled => false; /* new merged version */ }\n")
        continuity.controller.run(["git", "add", "--", self.code_path], self.repo)
        continuity.controller.run(["git", "commit", "-m", "new merged owned implementation"], self.repo)
        current_head = server.git_status(self.repo)["head"]
        message = self.assert_refused_before_device(task_id)
        self.assertIn(original["git"]["commitId"][:7], message)
        self.assertIn(current_head[:7], message)
        self.assertIn("真机验收", message)
        self.assertNotIn("任务日志检索", message)
        self.assertNotIn("不能提前提交", message)

    def test_owned_worktree_edit_invalidates_confirmed_device_start(self):
        task_id, _ = self.confirmed()
        self.write(self.code_path, "class UncommittedFeature {}\n")
        self.assert_refused_before_device(task_id)

    def test_invalid_task_log_cannot_become_a_baseline_notice(self):
        task_id, _ = self.confirmed()
        self.write(self.own_log, self.log_text("CurrentExperiment owned log", invalid=True))
        self.assert_refused_before_device(task_id)

    def test_owned_log_changes_during_complete_suite_then_recovers_at_same_head(self):
        task_id, task = self.confirmed()
        original_log = (self.repo / self.own_log).read_bytes()
        payload = self.payload(task)
        del payload["caseIndexes"]

        def passing_suite(config, cases, directory, decide, update, cancelled):
            self.write(self.own_log, self.log_text("CurrentExperiment owned log", invalid=True))
            rows = []
            for i in range(len(cases)):
                screen = directory / f"case-{i + 1:03d}" / "result.png"
                screen.parent.mkdir()
                screen.write_bytes(png())
                rows.append({"index": i, "status": "passed", "evidence": [{"type": "screenshot", "path": str(screen)}]})
            return {"status": "passed", "cases": rows}

        with self.no_models(), mock.patch.object(device_discovery, "prepare", return_value=self.observed()), \
                mock.patch.object(device_model, "Decider"), mock.patch.object(server, "launch_job") as launch, \
                mock.patch.object(device_automation, "run_suite", side_effect=passing_suite) as suite:
            device_acceptance.start(server, task_id, payload)
            launch.call_args.args[2]()
            blocked = server.get_task_state_copy(task_id)
            self.assertEqual(server.git_status(self.repo)["head"], task["git"]["commitId"])
            run, = blocked["deviceAcceptance"]["runs"]
            self.assertEqual(run["status"], "passed")
            self.assertTrue(all(row["status"] == "passed" for row in run["cases"]))
            self.assertEqual(blocked["deviceAcceptance"]["status"], "waiting_implementation")
            self.assertIn("experiment.maintenance-log-search", blocked["deviceAcceptance"]["error"])
            self.assertFalse(blocked["verification"]["approved"])
            (self.repo / self.own_log).write_bytes(original_log)
            accepted = device_acceptance.recheck_result(server, task_id, device_acceptance.result_binding(blocked))
            self.assertTrue(accepted["verification"]["approved"], accepted["deviceAcceptance"].get("error"))
            self.assertEqual(accepted["verification"]["runIds"], [run["id"]])
            self.assertEqual(accepted["deviceAcceptance"]["runs"], [run])
            launch.assert_called_once()
            suite.assert_called_once()

    def test_changed_task_signature_cannot_reuse_confirmed_receipt(self):
        task_id, _ = self.confirmed()
        original = server.get_task_state_copy(task_id)
        receipt = original["execution"]["commitCheckRecheck"]
        for field in ("summary", "ownership", "plan"):
            with self.subTest(field=field):
                server.TASKS[task_id] = copy.deepcopy(original)
                task = server.TASKS[task_id]
                if field == "summary":
                    task["execution"]["result"]["summary"] = "Changed execution evidence after confirmation"
                elif field == "ownership":
                    task["execution"]["taskChangedFileFingerprints"][self.code_path] = "f" * 64
                else:
                    task["plan"]["result"]["scope"].append("New task scope after confirmation")
                context = server.execution_recheck_context(task, server.git_status(self.repo))
                self.assertNotEqual(receipt["sourceSignature"], server.commit_check_recheck.source_signature(task))
                self.assertIs(server.commit_check_recheck.candidate(task, context), task)
                before = copy.deepcopy(task)
                started = self.start(task_id)
                self.assert_ledger_preserved(started, before)
                self.assertEqual(started["execution"]["commitCheckRecheck"], receipt)

    def test_missing_ownership_or_required_global_log_success_blocks_before_discovery(self):
        task_id, _ = self.confirmed()
        self.start(task_id)
        original = server.get_task_state_copy(task_id)
        for change in ("missing_ownership", "global_log_requirement"):
            with self.subTest(change=change):
                task = copy.deepcopy(original)
                server.TASKS[task_id] = task
                if change == "missing_ownership":
                    del task["execution"]["taskChangedFileFingerprints"][self.code_path]
                else:
                    task["plan"]["markdown"] += "\n## 验收标准\n全库日志扫描必须通过。\n"
                self.assertIn("experiment.maintenance-log-search", self.assert_refused_before_device(task_id))
                visible = server.get_task_copy(task_id)["execution"]
                self.assertIsNone(visible.get("baselineLogAssessment"))
                self.assertEqual(visible["checkResults"]["counts"]["blocking"], 1)
                self.assertIn("baselineLogAssessment", server.get_task_state_copy(task_id)["execution"])

    def test_real_task_failure_and_open_issue_remain_blocking(self):
        task_id, original = self.confirmed()
        for problem in ("compile", "open_issue", "completion", "result_blocker"):
            with self.subTest(problem=problem):
                server.TASKS[task_id] = copy.deepcopy(original)
                execution = server.TASKS[task_id]["execution"]
                if problem == "compile":
                    execution["result"]["verification"].append({"check_id": "CODE-01", "scope": "current task",
                        "check": "Compilation", "status": "failed", "result": "CS0103", "evidence": "Current code compile failure"})
                elif problem == "open_issue":
                    execution["result"].setdefault("issues", []).append({"id": "BUG-01", "status": "open", "finding": "Callback missing"})
                elif problem == "completion":
                    execution["completionBlockers"] = ["Required implementation unfinished"]
                else:
                    execution["result"]["blockers"] = ["Current save migration failed"]
                message = self.assert_refused_before_device(task_id)
                self.assertIn("真机验收", message)
                self.assertNotIn("不能提前提交", message)
                if problem == "compile":
                    self.assertIn("CODE-01", message)
                    self.assertIn("CS0103", message)

    def test_manual_registration_preserves_existing_failure_and_cannot_approve_device_start(self):
        task_id, _ = self.ready()
        failure = {"check_id": "CODE-BEFORE-COMMIT", "scope": "current task",
                   "check": "Compilation", "status": "failed", "result": "CS0103",
                   "evidence": "Failure recorded before the external commit"}
        server.TASKS[task_id]["execution"]["result"]["verification"].append(failure)
        status = self.manual_commit()
        with self.no_models(), mock.patch.object(server.commit_check_recheck, "refresh_if_needed",
                side_effect=AssertionError("Manual registration must not refresh quality evidence")):
            self.assertEqual(server.confirm_manual_commit(task_id, status["digest"]), status["head"])
        self.assertTrue(server.TASKS[task_id]["git"]["committed"])
        message = self.assert_refused_before_device(task_id)
        self.assertIn("CODE-BEFORE-COMMIT", message)
        self.assertIn(failure, server.TASKS[task_id]["execution"]["result"]["verification"])

    def test_incomplete_implementation_and_review_still_block(self):
        task_id, original = self.confirmed()
        for problem in ("implementation", "review"):
            with self.subTest(problem=problem):
                server.TASKS[task_id] = copy.deepcopy(original)
                execution = server.TASKS[task_id]["execution"]
                if problem == "implementation":
                    execution["status"] = "needs_attention"
                else:
                    execution["review"] = {"verdict": "needs_fix", "findings": [{"title": "Missing callback"}]}
                message = self.assert_refused_before_device(task_id)
                self.assertIn("实施状态" if problem == "implementation" else "Code Review", message)

    def test_pending_runtime_can_start_but_is_never_marked_verified(self):
        task_id, original = self.confirmed(runtime_pending=True)
        result = self.start(task_id)
        self.assert_ledger_preserved(result, original)
        self.assertTrue(any(issue["status"] == "pending_verification" for issue in result["execution"]["result"]["issues"]))
        self.assertFalse(result["verification"]["approved"])
        self.assertTrue(all(row["status"] != "passed" for row in result["deviceAcceptance"]["runs"][-1]["cases"]))


    def advance_confirmed(self):
        task_id, original = self.confirmed()
        self.write(self.code_path, "class Feature { public bool Enabled => true; /* new merged version */ }\n")
        continuity.controller.run(["git", "add", "--", self.code_path], self.repo)
        continuity.controller.run(["git", "commit", "-m", "merged task implementation"], self.repo)
        return task_id, original

    def recheck_payload(self, task_id):
        status = server.git_status(self.repo)
        return {"commitId": server.TASKS[task_id]["git"]["commitId"], "head": status["head"], "digest": status["digest"]}

    def recheck(self, task_id, payload=None):
        with self.no_models(), mock.patch.object(device_discovery, "prepare", side_effect=AssertionError("Recheck cannot read phone metadata")), \
                mock.patch.object(server, "launch_job", side_effect=AssertionError("Recheck cannot launch a job")):
            return device_acceptance.recheck_committed(server, task_id, payload or self.recheck_payload(task_id))

    def assert_recheck_refused_unchanged(self, task_id, payload=None):
        before = copy.deepcopy(server.TASKS[task_id])
        status = server.git_status(self.repo)
        with self.assertRaises(server.WorkflowError) as raised:
            self.recheck(task_id, payload)
        self.assertEqual(server.TASKS[task_id], before)
        self.assertEqual(server.git_status(self.repo)["digest"], status["digest"])
        return str(raised.exception)

    def test_explicit_recheck_binds_existing_descendant_then_device_gate_can_start(self):
        task_id, original = self.advance_confirmed()
        historical = {"id": "old-cancelled", "commitId": original["git"]["commitId"],
                      "caseDigest": device_acceptance.case_digest(original), "platform": "ios",
                      "status": "cancelled", "finishedAt": "2026-10-28T17:00:00+08:00", "cases": []}
        expected_historical = {**historical, "deviceKind": "real"}
        server.TASKS[task_id]["deviceAcceptance"]["runs"].append(copy.deepcopy(historical))
        status = server.git_status(self.repo)
        result = self.recheck(task_id)
        self.assertEqual(result["git"]["commitId"], status["head"])
        self.assertTrue(result["git"]["committed"])
        self.assertFalse(result["verification"]["approved"])
        self.assertEqual(result["stage"], "verify")
        self.assertEqual(result["deviceAcceptance"]["status"], "waiting_build")
        self.assertEqual(result["deviceAcceptance"]["runs"], [expected_historical])
        self.assertEqual(result["deviceAcceptance"]["commitHistory"][-1]["from"], original["git"]["commitId"])
        self.assertEqual(result["deviceAcceptance"]["commitHistory"][-1]["to"], status["head"])
        self.assertEqual(result["execution"]["checkResults"]["counts"]["notice"], 1)
        self.assertEqual(result["execution"]["checkResults"]["counts"]["blocking"], 0)
        self.assert_ledger_preserved(result, original)
        self.assertEqual(server.git_status(self.repo)["digest"], status["digest"])
        queued = self.start(task_id)
        self.assertEqual(queued["deviceAcceptance"]["runs"][0], expected_historical)
        self.assertFalse(queued["verification"]["approved"])

    def test_explicit_recheck_cannot_hide_real_code_failure(self):
        task_id, _ = self.advance_confirmed()
        server.TASKS[task_id]["execution"]["result"]["verification"].append({
            "check_id": "CODE-02", "scope": "current task", "check": "Compilation", "status": "failed",
            "result": "CS1002", "evidence": "Actual current task compilation failure"})
        message = self.assert_recheck_refused_unchanged(task_id)
        self.assertIn("CODE-02", message)
        self.assertIn("CS1002", message)

    def test_explicit_recheck_cannot_hide_current_owned_log_error(self):
        task_id, _ = self.advance_confirmed()
        self.write(self.own_log, self.log_text("CurrentExperiment owned log", invalid=True))
        continuity.controller.run(["git", "add", "--", self.own_log], self.repo)
        continuity.controller.run(["git", "commit", "-m", "invalid owned metadata"], self.repo)
        self.assert_recheck_refused_unchanged(task_id)

    def test_explicit_recheck_rejects_dirty_owned_file(self):
        task_id, _ = self.advance_confirmed()
        self.write(self.code_path, "class UncommittedOwnFeature {}\n")
        self.assertIn("未提交", self.assert_recheck_refused_unchanged(task_id))

    def test_explicit_recheck_rejects_head_not_containing_original_commit(self):
        task_id, original = self.advance_confirmed()
        continuity.controller.run(["git", "checkout", "--detach", original["git"]["commitId"] + "^"], self.repo)
        self.assertIn("不包含原关联提交", self.assert_recheck_refused_unchanged(task_id))

    def test_explicit_recheck_rejects_stale_client_commit_head_and_digest(self):
        task_id, _ = self.advance_confirmed()
        for field in ("commitId", "head", "digest"):
            with self.subTest(field=field):
                payload = self.recheck_payload(task_id)
                payload[field] = "f" * 40
                self.assert_recheck_refused_unchanged(task_id, payload)

    def test_explicit_recheck_cannot_advance_unfinished_implementation_or_review(self):
        task_id, original = self.advance_confirmed()
        current = copy.deepcopy(server.TASKS[task_id])
        for problem in ("implementation", "review"):
            with self.subTest(problem=problem):
                server.TASKS[task_id] = copy.deepcopy(current)
                execution = server.TASKS[task_id]["execution"]
                if problem == "implementation":
                    execution["status"] = "partial"
                else:
                    execution["review"] = {"verdict": "needs_fix", "findings": [{"title": "Missing handler"}]}
                self.assert_recheck_refused_unchanged(task_id)

    def assert_recheck_race_rejected(self, mutation):
        task_id, original = self.advance_confirmed()
        before = copy.deepcopy(server.TASKS[task_id])
        command_ok = server.command_ok
        intercepted = []
        def read_then_change(command, *args, **kwargs):
            value = command_ok(command, *args, **kwargs)
            if command[:4] == ["git", "show", "-s", "--format=%s"]:
                intercepted.append(True)
                if mutation == "head":
                    continuity.controller.run(["git", "commit", "--allow-empty", "-m", "concurrent external commit"], self.repo)
                elif mutation == "archive":
                    server.TASKS[task_id]["archivedAt"] = "2026-10-28T18:00:00+08:00"
                else:
                    server.TASKS[task_id]["execution"]["result"]["verification"].append({
                        "check_id": "RACE-FAIL", "scope": "current task", "check": "New runtime regression",
                        "status": "failed", "result": "Callback missing during recheck"})
            return value
        with mock.patch.object(server, "command_ok", side_effect=read_then_change), self.assertRaises(server.WorkflowError):
            self.recheck(task_id)
        self.assertEqual(intercepted, [True])
        task = server.TASKS[task_id]
        self.assertEqual(task["git"]["commitId"], original["git"]["commitId"])
        self.assertFalse(task["verification"]["approved"])
        self.assertEqual(task["execution"]["commitCheckRecheck"], before["execution"]["commitCheckRecheck"])
        self.assertEqual(task["deviceAcceptance"], before["deviceAcceptance"])
        self.assertEqual(task["execution"]["taskChangedFileFingerprints"], before["execution"]["taskChangedFileFingerprints"])
        if mutation == "archive":
            self.assertTrue(task["archivedAt"])
        elif mutation == "failed_check":
            self.assertTrue(any(check.get("check_id") == "RACE-FAIL" for check in task["execution"]["result"]["verification"]))

    def test_explicit_recheck_preserves_new_user_scope_during_scanning(self):
        task_id, original = self.advance_confirmed()
        before = copy.deepcopy(server.TASKS[task_id])
        before_signature = server.commit_check_recheck.source_signature(before)
        status = server.git_status(self.repo)
        scanner_gate = server.blocking_verification_checks
        note = {"role": "user", "time": "2026-10-28T20:00:00+08:00",
                "source": "execution", "note": "本任务必须修复全库维护日志，扫描需要全部通过。"}
        for field in ("userInputHistory", "title"):
            with self.subTest(field=field):
                server.TASKS[task_id] = copy.deepcopy(before)
                intercepted = []
                def scan_then_update_scope(task, result, *args, **kwargs):
                    value = scanner_gate(task, result, *args, **kwargs)
                    intercepted.append(True)
                    live = server.TASKS[task_id]
                    if field == "userInputHistory":
                        live.setdefault("userInputHistory", []).append(copy.deepcopy(note))
                    else:
                        live["title"] = "本任务必须修复全库维护日志"
                    # These changes deliberately bypass the pre-existing source
                    # signature and Git basis; the new scope guard must catch them.
                    self.assertEqual(server.commit_check_recheck.source_signature(live), before_signature)
                    return value
                with mock.patch.object(server, "blocking_verification_checks", side_effect=scan_then_update_scope), \
                        self.assertRaisesRegex(server.WorkflowError, "核实期间任务状态或检查结果已变化"):
                    self.recheck(task_id)
                self.assertEqual(intercepted, [True])
                live = server.TASKS[task_id]
                self.assertEqual(live["git"]["commitId"], original["git"]["commitId"])
                self.assertEqual(live["execution"]["commitCheckRecheck"], before["execution"]["commitCheckRecheck"])
                self.assertEqual(live["execution"]["result"], before["execution"]["result"])
                self.assertEqual(live["execution"]["review"], before["execution"]["review"])
                self.assertEqual(live["deviceAcceptance"], before["deviceAcceptance"])
                self.assertFalse(live["verification"]["approved"])
                self.assertEqual(server.git_status(self.repo)["digest"], status["digest"])
                if field == "userInputHistory":
                    self.assertEqual(live["userInputHistory"][-1], note)
                    self.assertIn(note["note"], [item["note"] for item in server.blocker_recovery.latest_user_inputs(live, limit=40)])
                else:
                    self.assertEqual(live["title"], "本任务必须修复全库维护日志")

    def test_explicit_recheck_rejects_head_race_before_saving(self):
        self.assert_recheck_race_rejected("head")

    def test_explicit_recheck_preserves_concurrent_archive(self):
        self.assert_recheck_race_rejected("archive")

    def test_explicit_recheck_preserves_concurrent_real_failure(self):
        self.assert_recheck_race_rejected("failed_check")


if __name__ == "__main__":
    unittest.main()
