from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_controller as controller


server = controller.server


class BlockerRecoveryFlowTests(unittest.TestCase):
    # Reuse the isolated temporary-repository fixture without inheriting its
    # test methods, which would run the full controller suite twice.
    setUp = controller.ControllerTests.setUp
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task
    quick_result = controller.ControllerTests.quick_result

    def seed_blocked_task(self) -> str:
        task_id = self.seed_execution_task()
        with server.mutate_task(task_id) as task:
            task["sessions"]["execution"] = "original-implementation-thread"
            task["sessions"]["review"] = "original-review-thread"
            task["execution"].update({
                "status": "needs_attention",
                "phase": "implementation",
                "threadId": "original-implementation-thread",
                "reviewThreadId": "original-review-thread",
                "completionBlockers": ["floor_amount_source: 缺少底价表", "compile_check: 缺少编译证据"],
                "recheckBlockers": True,
                "taskChangedFiles": ["feature.cs"],
                "taskChangedFileFingerprints": {"feature.cs": "task-owned-fingerprint"},
                "taskMixedChangedFiles": ["unrelated.cs"],
                "result": {
                    "outcome": "blocked", "summary": "旧实施结果",
                    "verification": [{"check": "Unity 编译", "result": "旧报错", "status": "failed"}],
                },
            })
        return task_id

    def recheck_result(self, *, can_continue: bool = True) -> dict:
        return {
            "can_continue": can_continue,
            "summary": "按当前规则复核",
            "checks": [
                {"id": "floor_amount_source", "status": "actionable" if can_continue else "open",
                 "finding": "缺底价项需要按新规则跳过" if can_continue else "仍缺范围内必要决定",
                 "evidence": ["用户最新规则：没有底价的就不走"],
                 "next_action": "修改候选过滤" if can_continue else "补充适用国家规则"},
                {"id": "compile_check", "status": "pending_verification",
                 "finding": "按项目策略等待人工验证", "evidence": ["项目策略由用户运行 Unity"],
                 "next_action": "在当前工作区运行 Unity 编译并记录结果"},
            ],
        }

    def assert_original_evidence(self, before: dict, after: dict) -> None:
        for key in ("result", "completionBlockers", "taskChangedFiles", "taskChangedFileFingerprints", "taskMixedChangedFiles"):
            self.assertEqual(after["execution"][key], before["execution"][key], key)
        self.assertFalse(after["verification"]["approved"])
        self.assertFalse(after["git"]["committed"])
        self.assertEqual(after["stage"], "execute")

    def test_prepare_persists_user_feedback_and_latest_memory_without_marking_compile_passed(self) -> None:
        task_id = self.seed_blocked_task()
        with server.mutate_task(task_id) as task:
            task["discussion"]["messages"] = [
                {"role": "user", "time": f"2026-01-{index + 1:02d}T00:00:00Z", "note": f"旧决定 {index}", "answers": {}}
                for index in range(20)
            ]
        feedback = "当前 Worktree 编译已通过，Coffee/UIParticle 报错已消失"
        before = server.get_task_copy(task_id)
        (self.repo / "README.md").write_text("changed since cached task state\n", encoding="utf-8")
        current_code = server.git_status(self.repo)
        self.assertNotEqual(current_code["digest"], before["git"]["digest"])

        server.prepare_execution_request(task_id, False, feedback=feedback, recheck_blockers=True)

        task = server.get_task_copy(task_id)
        self.assertTrue(task["execution"]["recheckBlockers"])
        history = task["userInputHistory"]
        self.assertEqual(history[-1]["note"], feedback)
        self.assertEqual(history[-1]["role"], "user")
        self.assertEqual(history[-1]["source"], "execution")
        self.assertEqual(history[-1]["context"]["worktree"], str(self.repo))
        self.assertEqual(history[-1]["context"]["head"], current_code["head"])
        self.assertEqual(history[-1]["context"]["code_digest"], current_code["digest"])
        self.assertIn(feedback, server.build_agent_memory(task)["decisions"][0])
        self.assert_original_evidence(before, task)

    def test_regular_resume_persists_feedback_and_automatically_requests_recheck(self) -> None:
        task_id = self.seed_blocked_task()
        server.prepare_execution_request(task_id, False, feedback="没有配置底价的，就不走了")
        task = server.get_task_copy(task_id)
        self.assertTrue(task["execution"]["recheckBlockers"])
        self.assertTrue(task["execution"]["automaticRecovery"]["enabled"])
        self.assertEqual(task["userInputHistory"][-1]["note"], "没有配置底价的，就不走了")
        server.prepare_execution_request(task_id, False, feedback="")
        self.assertEqual(len(server.get_task_copy(task_id)["userInputHistory"]), 1)

    def test_prepare_rejects_active_task_before_recording_new_input(self) -> None:
        task_id = self.seed_blocked_task()
        server.TASKS[task_id]["activeJob"] = "execution"
        with self.assertRaisesRegex(server.WorkflowError, "任务正在执行"):
            server.prepare_execution_request(task_id, False, feedback="新说明", recheck_blockers=True)
        self.assertNotIn("userInputHistory", server.get_task_copy(task_id))

    def test_old_client_retry_keeps_open_and_interrupted_rechecks_active(self) -> None:
        for status in ("complete", "error", "running"):
            with self.subTest(status=status):
                task_id = self.seed_blocked_task()
                recheck = {"status": status, "blockers": [{"id": "new_dependency", "finding": "新增缺口"}]}
                if status == "complete":
                    result = self.recheck_result(can_continue=False)
                    result["checks"].append({"id": "new_dependency", "status": "open", "finding": "新增缺口",
                                             "evidence": [], "next_action": "核实新接口"})
                    recheck["result"] = result
                server.TASKS[task_id]["execution"]["blockerRecheck"] = copy.deepcopy(recheck)
                server.prepare_execution_request(task_id, False, feedback="旧客户端的继续")
                after = server.get_task_copy(task_id)["execution"]
                self.assertTrue(after["recheckBlockers"])
                self.assertEqual(after["blockerRecheck"], recheck)
                self.assertNotIn("blockerRecheckHistory", after)
                with self.assertRaisesRegex(server.WorkflowError, "不属于可重新核实"):
                    server.prepare_execution_request(task_id, True)

    def test_prepare_rejects_recheck_without_blockers_wrong_phase_or_session_reset(self) -> None:
        for blockers, phase, reset in (([], "implementation", False), (["failure"], "review", False), (["failure"], "implementation", True)):
            with self.subTest(blockers=blockers, phase=phase, reset=reset):
                task_id = self.seed_blocked_task()
                server.TASKS[task_id]["execution"].update({"completionBlockers": blockers, "phase": phase})
                with self.assertRaisesRegex(server.WorkflowError, "不属于可重新核实"):
                    server.prepare_execution_request(task_id, reset, feedback="新说明", recheck_blockers=True)
                self.assertNotIn("userInputHistory", server.get_task_copy(task_id))

    def test_readonly_recheck_uses_fresh_session_and_preserves_delivery_evidence(self) -> None:
        task_id = self.seed_blocked_task()
        before = server.get_task_copy(task_id)

        def model_run(*args, **kwargs):
            command, worktree, session_slot = args[2], args[3], args[5]
            self.assertEqual(command[1:3], ["exec", "--json"])
            self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
            self.assertEqual(command[command.index("-C") + 1], str(self.repo))
            self.assertNotIn("resume", command)
            self.assertNotIn("original-implementation-thread", command)
            self.assertEqual(worktree, self.repo)
            self.assertEqual(session_slot, "blockerRecheck")
            self.assertIn("没有配置底价的，就不走了", command[-1])
            self.assertTrue(kwargs["progress_timeout"])
            server.record_codex_event(task_id, "execution", {"type": "thread.started", "thread_id": "fresh-recheck-thread"}, session_slot)
            return self.recheck_result(), "fresh-recheck-thread"

        with mock.patch.object(server, "CODEX_BIN", "/mock/codex"), mock.patch.object(server, "run_codex_structured", side_effect=model_run):
            self.assertTrue(server.recheck_execution_blockers(task_id, "没有配置底价的，就不走了"))

        task = server.get_task_copy(task_id)
        self.assert_original_evidence(before, task)
        self.assertEqual(task["sessions"]["execution"], "original-implementation-thread")
        self.assertEqual(task["sessions"]["review"], "original-review-thread")
        self.assertEqual(task["sessions"]["blockerRecheck"], "fresh-recheck-thread")
        self.assertEqual(task["execution"]["threadId"], "original-implementation-thread")
        self.assertEqual(task["execution"]["blockerRecheck"]["status"], "complete")
        self.assertEqual(task["execution"]["phase"], "implementation")
        self.assertNotEqual(task["execution"]["status"], "complete")

    def test_recheck_uses_tasks_selected_connection(self) -> None:
        task_id = self.seed_blocked_task()
        server.TASKS[task_id]["execution"]["connectionMode"] = "task-specific-connection"
        with mock.patch.object(server.codex_connections, "background_execution_options", side_effect=server.codex_connections.ConnectionError("fixture stop")) as options:
            with self.assertRaisesRegex(server.WorkflowError, "fixture stop"):
                server.run_codex_structured(task_id, "execution", ["codex", "exec", "prompt"], self.repo, self.root / "result.json", "blockerRecheck")
        options.assert_called_once_with(mode="task-specific-connection")

    def test_recheck_binds_rule_metadata_without_clearing_failures_or_approving_acceptance(self):
        for digest in ("a" * 64, "b" * 64, None):
            with self.subTest(digest=digest):
                task_id = self.seed_blocked_task()
                before = server.get_task_copy(task_id)
                payload = self.recheck_result()
                if digest:
                    payload["rule_contract_digest"] = digest
                with mock.patch.object(server.task_rules, "current_digest", return_value="a" * 64), \
                        mock.patch.object(server, "run_codex_structured", return_value=(payload, None)):
                    if digest == "a" * 64:
                        self.assertTrue(server.recheck_execution_blockers(task_id, "继续批准范围内的接入"))
                        self.assertEqual(server.get_task_copy(task_id)["execution"]["blockerRecheck"]["result"], payload)
                    else:
                        with self.assertRaisesRegex(ValueError, "当前需求规则摘要"):
                            server.recheck_execution_blockers(task_id, "继续批准范围内的接入")
                        self.assertEqual(server.get_task_copy(task_id)["execution"]["blockerRecheck"]["status"], "error")
                self.assert_original_evidence(before, server.get_task_copy(task_id))

    def test_invalid_complete_cache_cannot_hide_old_or_new_blocker_ids(self):
        task_id = self.seed_blocked_task()
        payload = self.recheck_result()
        payload["rule_contract_digest"] = "a" * 64
        for check in payload["checks"]:
            check["status"] = "resolved"
        payload["checks"].append({"id": "new-gap", "status": "resolved", "finding": "上轮新发现的问题",
                                  "evidence": ["Adapter.cs:20"], "next_action": "按当前规则复核"})
        with mock.patch.object(server.task_rules, "current_digest", return_value="a" * 64), \
                mock.patch.object(server, "run_codex_structured", return_value=(payload, None)) as run:
            self.assertTrue(server.recheck_execution_blockers(task_id, "同一说明"))
            server.TASKS[task_id]["execution"]["blockerRecheck"]["result"]["rule_contract_digest"] = "b" * 64
            before = server.get_task_copy(task_id)
            self.assertFalse(server.resume_rechecked_verification(task_id))
            self.assertTrue(server.recheck_execution_blockers(task_id, "同一说明"))
            self.assertEqual(run.call_count, 2)
        after = server.get_task_copy(task_id)
        self.assert_original_evidence(before, after)
        self.assertEqual({item["id"] for item in after["execution"]["blockerRecheck"]["blockers"]},
                         {"floor_amount_source", "compile_check", "new-gap"})
        self.assertEqual(after["execution"]["blockerRecheckHistory"][-1]["result"]["rule_contract_digest"], "b" * 64)

    def test_open_recheck_keeps_prior_result_ownership_and_reports_specific_next_action(self) -> None:
        task_id = self.seed_blocked_task()
        before = server.get_task_copy(task_id)
        with mock.patch.object(server, "run_codex_structured", return_value=(self.recheck_result(can_continue=False), None)):
            self.assertFalse(server.recheck_execution_blockers(task_id, "最新说明"))
        task = server.get_task_copy(task_id)
        self.assert_original_evidence(before, task)
        self.assertEqual(task["execution"]["status"], "needs_attention")
        self.assertEqual(task["execution"]["phase"], "implementation")
        self.assertIn("补充适用国家规则", task["execution"]["error"])
        self.assertNotIn("缺少编译证据", task["execution"]["error"])

    def test_dispatch_records_changed_inputs_and_reuses_identical_request(self) -> None:
        task_id = self.seed_blocked_task()
        with mock.patch.object(server, "run_codex_structured", return_value=(self.recheck_result(can_continue=False), None)) as run:
            self.assertFalse(server.recheck_execution_blockers(task_id, "第一份说明"))
            first = server.get_task_state_copy(task_id)["execution"]["blockerRecheck"]
            self.assertEqual(first["dispatch"]["reasons"], ["first_request"])
            self.assertFalse(server.recheck_execution_blockers(task_id, "第一份说明"))
            self.assertEqual(run.call_count, 1)

            self.assertFalse(server.recheck_execution_blockers(task_id, "补充新依据"))
            self.assertEqual(run.call_count, 2)
        task = server.get_task_state_copy(task_id)
        current = task["execution"]["blockerRecheck"]
        dispatch = current["dispatch"]
        self.assertEqual(dispatch["reasons"], ["inputs_changed"])
        self.assertEqual(dispatch["changedInputs"], ["inputs"])
        self.assertEqual(dispatch["previousRequestFingerprint"], first["requestFingerprint"])
        self.assertEqual(task["execution"]["blockerRecheckHistory"][-1]["dispatch"], first["dispatch"])
        self.assertTrue(any("只读复核 2 项阻塞" in event["message"] and "用户说明或答案" in event["message"]
                            for event in task["events"]))
        self.assertNotIn("补充新依据", str(dispatch))

    def test_dispatch_binds_the_exact_check_scope_and_known_owner(self) -> None:
        recovery = server.blocker_recovery
        check = {"check_id": "CK-A", "scope": "iOS", "record_id": "ios-record", "route": "blocking",
                 "status": "skipped", "next_step": "independent_review"}
        sibling = {**check, "scope": "Android", "record_id": "android-record", "next_step": "repair"}
        task = {"execution": {"checkResults": {"items": [check, sibling]}}}
        identity = recovery.recovery_issue_identity.check_identity("CK-A", "iOS")
        dispatch = recovery.recheck_dispatch(
            task, {}, "", [{"id": identity, "finding": "缺证据"}, {"id": "other", "finding": "CK-A 业务问题"}], {},
            force_requested=False, rejected_checks=[], invalid_previous_report=False)
        ios, unknown = dispatch["issues"]
        self.assertEqual(ios["check"], {"check_id": "CK-A", "scope": "iOS", "record_ids": ["ios-record"]})
        self.assertEqual(ios["responsibility"], "independent_reviewer")
        self.assertNotIn("check", unknown)
        self.assertNotIn("responsibility", unknown)

    def test_recheck_reuses_only_current_exact_check_receipts(self) -> None:
        for change, expected_checks in (
                ("unrelated", 1), ("related", 2), ("missing_receipt", 2),
                ("missing_dependency", 2), ("global_input", 2), ("force", 2),
                ("ignored_dependency", 2), ("all_current", 0)):
            with self.subTest(change=change):
                task_id = self.seed_blocked_task()
                rule = {"id": "R-LOCAL", "statement": "保留当前配置", "applies_to": ["iOS"], "excludes": [],
                        "expected_behavior": "配置读取正常", "source": "原始需求"}
                declared = {"check_id": "CK-LOCAL", "scope": "iOS", "rule_ids": ["R-LOCAL"],
                            "phase": "implementation", "required": True, "pass_criteria": "Check local config"}
                if change != "missing_dependency":
                    dependency = "local-config.txt" if change == "ignored_dependency" else "README.md"
                    declared["input_dependencies"] = {"complete": True, "paths": [dependency]}
                if change == "ignored_dependency":
                    (self.repo / ".git" / "info" / "exclude").write_text("local-config.txt\n")
                    (self.repo / dependency).write_text("old ignored config\n")
                identity = server.blocker_recovery.recovery_issue_identity.check_identity("CK-LOCAL", "iOS")
                passed = {"check_id": "CK-LOCAL", "scope": "iOS", "check": "Check local config",
                          "status": "passed", "command": "git diff -- README.md", "evidence": "exit 0",
                          "result": "Under approved local configuration", "supersedes": []}
                with server.mutate_task(task_id) as task:
                    server.task_rules.update_from_discussion(
                        task, {"rule_contract": {"rules": [rule], "checks": [declared]}}, "discussion")
                    server.task_rules.confirm(task, "approval")
                    task["plan"]["ruleContractDigest"] = server.task_rules.current_digest(task)
                    task["execution"]["completionBlockers"] = [
                        {"id": identity, "finding": "本地配置待核实"},
                        *([] if change == "all_current" else [{"id": "unrelated-open", "finding": "等待接口材料"}]),
                    ]
                    task["execution"]["result"]["verification"] = []

                dispatched = []

                def model_run(*_args, **_kwargs):
                    with server.mutate_task(task_id) as task:
                        recheck = task["execution"]["blockerRecheck"]
                        identities = [item["id"] for item in recheck["modelBlockers"]]
                        dispatched.append(identities)
                        recheck["run"] = {"sessionSlot": "blockerRecheck", "runId": f"receipt-{len(dispatched)}",
                                          "finishedAt": server.now_iso(), "toolCompletions": 1,
                                          "commandExecutions": [{"command": passed["command"], "exitCode": 0}]}
                        digest = server.task_rules.current_digest(task)
                    return ({"can_continue": "unrelated-open" not in identities, "summary": "按范围复核",
                             "rule_contract_digest": digest,
                             "verification": [passed] if identity in identities else None,
                             "checks": [{"id": issue_id, "status": "resolved" if issue_id == identity else "open",
                                         "finding": "本地配置已核实" if issue_id == identity else "等待接口材料",
                                         "evidence": ["运行检查成功"] if issue_id == identity else [],
                                         "next_action": "处理下一项" if issue_id == identity else "用户补充接口材料"}
                                        for issue_id in identities]}, None)

                with mock.patch.object(server, "run_codex_structured", side_effect=model_run):
                    self.assertEqual(server.recheck_execution_blockers(task_id, "旧说明"), change == "all_current")
                    first = server.get_task_state_copy(task_id)["execution"]["blockerRecheck"]
                    self.assertEqual(first["adoptedVerification"]["checks"], [["CK-LOCAL", "iOS"]])
                    if change == "missing_receipt":
                        server.TASKS[task_id]["execution"]["blockerRecheck"]["run"].pop("commandExecutions")
                    if change == "force":
                        server.TASKS[task_id]["execution"]["forceBlockerRecheck"] = True
                    if change == "related":
                        (self.repo / "README.md").write_text("new declared dependency\n")
                    elif change == "ignored_dependency":
                        (self.repo / dependency).write_text("new ignored config\n")
                    elif change != "force":
                        (self.repo / "other-file.cs").write_text(change + "\n")
                    feedback = "新全局说明" if change == "global_input" else "旧说明"
                    self.assertEqual(server.recheck_execution_blockers(task_id, feedback), change == "all_current")

                task = server.get_task_state_copy(task_id)
                latest = task["execution"]["blockerRecheck"]
                self.assertEqual(len(dispatched), 1 if expected_checks == 0 else 2)
                if expected_checks:
                    self.assertEqual(len(dispatched[-1]), expected_checks)
                self.assertIn(identity, {item["id"] for item in latest["result"]["checks"]})
                if expected_checks < 2:
                    self.assertEqual(latest["dispatch"]["reusedIssues"][0]["runId"], "receipt-1")
                    self.assertEqual(task["execution"]["result"]["verification"][0]["verification_context"]["run_id"], "receipt-1")
                else:
                    self.assertNotIn("reusedIssues", latest["dispatch"])
                self.assertFalse(task["verification"]["approved"])

    def test_recheck_model_error_keeps_prior_evidence_and_raises(self) -> None:
        task_id = self.seed_blocked_task()
        before = server.get_task_copy(task_id)
        with mock.patch.object(server, "run_codex_structured", side_effect=server.WorkflowError("模型连接失败")):
            with self.assertRaisesRegex(server.WorkflowError, "模型连接失败"):
                server.recheck_execution_blockers(task_id, "编译已通过")
        task = server.get_task_copy(task_id)
        self.assert_original_evidence(before, task)
        self.assertEqual(task["execution"]["blockerRecheck"]["status"], "error")
        self.assertNotIn("result", task["execution"]["blockerRecheck"])

    def test_recheck_rejects_omitted_or_contradictory_checks_before_continuation(self) -> None:
        missing = self.recheck_result()
        missing["checks"].pop()
        contradictory = self.recheck_result(can_continue=False)
        contradictory["can_continue"] = True
        for payload in (missing, contradictory):
            with self.subTest(payload=payload):
                task_id = self.seed_blocked_task()
                before = server.get_task_copy(task_id)
                with mock.patch.object(server, "run_codex_structured", return_value=(payload, None)):
                    with self.assertRaises(ValueError):
                        server.recheck_execution_blockers(task_id, "新说明")
                task = server.get_task_copy(task_id)
                self.assert_original_evidence(before, task)
                self.assertEqual(task["execution"]["blockerRecheck"]["status"], "error")

    def test_code_changed_during_recheck_rejects_result_without_undoing_edits(self) -> None:
        task_id = self.seed_blocked_task()
        before = server.get_task_copy(task_id)

        def concurrent_edit(*_args, **_kwargs):
            (self.repo / "README.md").write_text("user change during recheck\n", encoding="utf-8")
            return self.recheck_result(), None

        with mock.patch.object(server, "run_codex_structured", side_effect=concurrent_edit):
            with self.assertRaisesRegex(server.WorkflowError, "复核期间代码发生变化"):
                server.recheck_execution_blockers(task_id, "新说明")
        task = server.get_task_copy(task_id)
        self.assert_original_evidence(before, task)
        self.assertEqual(task["execution"]["blockerRecheck"]["status"], "error")
        self.assertEqual((self.repo / "README.md").read_text(encoding="utf-8"), "user change during recheck\n")

    def test_standard_and_quick_workers_stop_before_implementation_when_recheck_is_open(self) -> None:
        for worker in (server.execution_job, server.quick_execution_job):
            with self.subTest(worker=worker.__name__):
                task_id = self.seed_blocked_task()
                before = server.get_task_copy(task_id)
                with mock.patch.object(server, "run_codex_structured", return_value=(self.recheck_result(can_continue=False), None)) as recheck, \
                        mock.patch.object(server, "run_implementation") as implementation, \
                        mock.patch.object(server, "run_app_server_structured") as quick, \
                        mock.patch.object(server, "run_review") as review:
                    worker(task_id, "新说明")
                recheck.assert_called_once()
                implementation.assert_not_called()
                quick.assert_not_called()
                review.assert_not_called()
                self.assert_original_evidence(before, server.get_task_copy(task_id))

    def test_plan_gate_precedes_recheck_in_both_workers_and_direct_recheck(self) -> None:
        for worker in (server.execution_job, server.quick_execution_job, server.recheck_execution_blockers):
            with self.subTest(worker=worker.__name__):
                task_id = self.seed_blocked_task()
                server.TASKS[task_id]["plan"]["markdown"] = "Boundary Gate: BLOCKED"
                with mock.patch.object(server, "run_codex_structured") as model, \
                        mock.patch.object(server, "run_implementation") as implementation, \
                        mock.patch.object(server, "run_app_server_structured") as quick:
                    with self.assertRaisesRegex(server.WorkflowError, "Plan 仍有实施阻塞"):
                        worker(task_id, "已经改好了")
                model.assert_not_called()
                implementation.assert_not_called()
                quick.assert_not_called()

    def test_positive_recheck_cannot_override_real_failed_implementation_in_either_mode(self) -> None:
        for worker in (server.execution_job, server.quick_execution_job):
            with self.subTest(worker=worker.__name__):
                task_id = self.seed_blocked_task()
                failed = self.quick_result()
                failed.update({"outcome": "blocked", "blockers": ["SDK 回调仍未接入"], "changed_files": [],
                               "verification": [{"check": "SDK 接入", "result": "实际失败", "status": "failed"}]})
                with mock.patch.object(server, "run_codex_structured", return_value=(self.recheck_result(), None)), \
                        mock.patch.object(server, "run_implementation", return_value=(copy.deepcopy(failed), None)) as implementation, \
                        mock.patch.object(server, "run_app_server_structured", return_value=(copy.deepcopy(failed), "quick-thread")) as quick, \
                        mock.patch.object(server, "run_review") as review:
                    worker(task_id, "没有配置底价的，就不走了")
                (implementation if worker is server.execution_job else quick).assert_called_once()
                review.assert_not_called()
                task = server.get_task_copy(task_id)
                self.assertEqual(task["execution"]["status"], "needs_attention")
                self.assertEqual(task["execution"]["phase"], "implementation")
                self.assertIn("SDK 回调仍未接入", "；".join(task["execution"]["completionBlockers"]))
                self.assertFalse(task["verification"]["approved"])

    def test_successful_recheck_preserves_acceptance_fix_mode_in_both_workers(self) -> None:
        for worker in (server.execution_job, server.quick_execution_job):
            with self.subTest(worker=worker.__name__):
                task_id = self.seed_blocked_task()
                server.TASKS[task_id]["execution"].update({"mode": "acceptance_fix", "feedback": "此前人工验收问题"})
                failed = self.quick_result()
                failed.update({"outcome": "blocked", "blockers": ["本轮还有待修内容"], "changed_files": []})
                with mock.patch.object(server, "run_codex_structured", return_value=(self.recheck_result(), None)), \
                        mock.patch.object(server, "run_implementation", return_value=(copy.deepcopy(failed), None)) as implementation, \
                        mock.patch.object(server, "run_app_server_structured", return_value=(copy.deepcopy(failed), "quick-thread")) as quick, \
                        mock.patch.object(server, "run_review") as review:
                    worker(task_id, "新的验证说明")
                if worker is server.execution_job:
                    implementation.assert_called_once()
                    self.assertEqual(implementation.call_args.kwargs["output_schema"], server.SCHEMA_ROOT / "acceptance-fix.schema.json")
                    self.assertIsNone(implementation.call_args.args[2])
                else:
                    quick.assert_called_once()
                    self.assertEqual(quick.call_args.args[4], server.SCHEMA_ROOT / "acceptance-fix.schema.json")
                review.assert_not_called()
                task = server.get_task_copy(task_id)
                self.assertEqual(task["execution"]["mode"], "acceptance_fix")
                self.assertEqual(task["execution"]["status"], "needs_attention")
                self.assertFalse(task["verification"]["approved"])

    def test_new_bugfix_does_not_inherit_completed_cycles_recheck_request(self) -> None:
        task_id = self.seed_blocked_task()
        status = server.git_status(self.repo)
        with server.mutate_task(task_id) as task:
            task["stage"] = "bugfix"
            task["git"].update({"committed": True, "commitId": status["head"]})
            task["execution"].update({"status": "complete", "phase": "complete", "completionBlockers": [],
                                      "recheckBlockers": True, "review": {"verdict": "pass"}})

        server.prepare_bugfix_request(task_id, "新的显示问题", status["digest"])

        task = server.get_task_copy(task_id)
        self.assertFalse(task["execution"]["recheckBlockers"])
        self.assertEqual(task["execution"]["mode"], "bugfix")
        with mock.patch.object(server, "run_codex_structured") as model:
            self.assertTrue(server.recheck_execution_blockers(task_id, "新的显示问题"))
        model.assert_not_called()

    def test_second_recheck_cannot_forget_new_open_issue_from_previous_recheck(self) -> None:
        task_id = self.seed_blocked_task()
        server.TASKS[task_id]["execution"]["completionBlockers"] = ["floor_amount_source: 缺少底价表"]
        original = server.get_task_copy(task_id)
        resolved = {"id": "floor_amount_source", "status": "resolved", "finding": "缺底价项已按新规则跳过",
                    "evidence": ["当前过滤代码已核对"], "next_action": ""}
        new_open = {"id": "new_country_rule", "status": "open", "finding": "新发现国家默认规则仍未确认",
                    "evidence": ["当前配置没有国家默认项"], "next_action": "补充国家默认规则"}
        first = {"can_continue": False, "summary": "旧项关闭但有新问题", "checks": [resolved, new_open]}
        second = {"can_continue": True, "summary": "只再次确认旧项", "checks": [resolved]}
        with mock.patch.object(server, "run_codex_structured", return_value=(first, None)):
            self.assertFalse(server.recheck_execution_blockers(task_id, "缺底价项已修好"))
        server.prepare_execution_request(task_id, False, feedback="继续核实", recheck_blockers=True)

        with mock.patch.object(server, "run_codex_structured", return_value=(second, None)):
            with self.assertRaisesRegex(ValueError, "new_country_rule"):
                server.recheck_execution_blockers(task_id, "继续核实")

        task = server.get_task_copy(task_id)
        self.assertEqual(task["execution"]["blockerRecheck"]["status"], "error")
        self.assertIn("new_country_rule", {item["id"] for item in task["execution"]["blockerRecheck"]["blockers"]})
        self.assertTrue(any(item.get("result") == first for item in task["execution"]["blockerRecheckHistory"]))
        self.assert_original_evidence(original, task)

        # A failed/invalid second response has no adopted result. Its pending
        # input must still survive a third request instead of losing the new B.
        server.prepare_execution_request(task_id, False, feedback="重试刚才失败的核实", recheck_blockers=True)
        with mock.patch.object(server, "run_codex_structured", return_value=(second, None)):
            with self.assertRaisesRegex(ValueError, "new_country_rule"):
                server.recheck_execution_blockers(task_id, "重试刚才失败的核实")
        task = server.get_task_copy(task_id)
        self.assertIn("new_country_rule", {item["id"] for item in task["execution"]["blockerRecheck"]["blockers"]})
        self.assert_original_evidence(original, task)


if __name__ == "__main__":
    unittest.main()
