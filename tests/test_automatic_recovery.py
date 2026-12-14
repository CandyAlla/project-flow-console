"""Bounded automatic recovery must retain failures and respect user control."""
from __future__ import annotations

import copy
import contextlib
import threading
import unittest
from unittest import mock

import test_controller as controller


server = controller.server


class AutomaticRecoveryTests(unittest.TestCase):
    seed_execution_task = controller.ControllerTests.seed_execution_task
    quick_result = controller.ControllerTests.quick_result

    def setUp(self):
        controller.ControllerTests.setUp(self)
        server.SERVER_SHUTTING_DOWN.clear()
        server.AUTO_RECOVERY_OBSERVATIONS.clear()
        server.CHECKOUT_GIT_OPERATIONS.clear()

    def tearDown(self):
        server.SERVER_SHUTTING_DOWN.clear()
        server.AUTO_RECOVERY_OBSERVATIONS.clear()
        server.CHECKOUT_GIT_OPERATIONS.clear()
        controller.ControllerTests.tearDown(self)

    def seed_blocked(self, fast=False):
        task_id = self.seed_execution_task()
        (self.repo / "feature.cs").write_text("class Feature { public bool Ready => true; }\n")
        snapshot = server.worktree_change_snapshot(self.repo)
        result = self.quick_result()
        result.update({"outcome": "blocked", "blockers": ["flow_feedback: 原反馈尚未关闭"], "issues": []})
        task = server.TASKS[task_id]
        task["execution"].update({
            "status": "needs_attention", "phase": "implementation", "mode": "standard",
            "flowMode": "fast" if fast else "standard", "result": result,
            "completionBlockers": ["flow_feedback: 原反馈尚未关闭"],
            "taskChangedFiles": ["feature.cs"], "taskChangedFileFingerprints": snapshot,
            "taskMixedChangedFiles": [], "recheckBlockers": False,
        })
        server.arm_automatic_recovery(task["execution"], feedback="按当前批准规则处理原反馈")
        return task_id

    @staticmethod
    def reply(status="pending_verification"):
        return {
            "can_continue": status != "open", "summary": "依据当前代码分类",
            "checks": [{"id": "flow_feedback", "status": status,
                        "finding": "首胜已修待复测" if status == "pending_verification" else "反馈范围核实",
                        "evidence": ["feature.cs 当前代码与批准范围核对，原反馈保留"],
                        "next_action": "使用原测试存档完成首胜打卡并确认可继续进入下一关"}],
        }

    def assert_unapproved(self, task):
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])

    def wait_on_open(self, task_id):
        with mock.patch.object(server, "run_codex_structured", return_value=(self.reply("open"), None)) as model, \
                mock.patch.object(server, "run_implementation") as standard, \
                mock.patch.object(server, "run_app_server_structured") as quick, \
                mock.patch.object(server, "run_review") as review:
            server.run_automatic_execution_recovery(task_id)
        model.assert_called_once()
        standard.assert_not_called()
        quick.assert_not_called()
        review.assert_not_called()
        task = server.get_task_copy(task_id)
        self.assertEqual(task["execution"]["automaticRecovery"]["status"], "waiting_for_change")
        self.assert_unapproved(task)
        return task

    def test_one_automatic_classification_restores_pending_or_expected_exclusion_in_both_modes(self):
        for fast in (False, True):
            for status in ("pending_verification", "resolved"):
                with self.subTest(fast=fast, status=status):
                    task_id = self.seed_blocked(fast)
                    before = server.worktree_change_snapshot(self.repo)
                    with mock.patch.object(server, "run_codex_structured", return_value=(self.reply(status), None)) as model, \
                            mock.patch.object(server, "run_implementation") as standard, \
                            mock.patch.object(server, "run_app_server_structured") as quick, \
                            mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}) as review, \
                            mock.patch.object(server, "launch_job") as launch:
                        server.run_automatic_execution_recovery(task_id)
                    model.assert_called_once()
                    standard.assert_not_called()
                    quick.assert_not_called()
                    launch.assert_not_called()
                    self.assertEqual(review.call_count, 0 if fast else 1)
                    command = model.call_args.args[2]
                    self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
                    task = server.get_task_copy(task_id)
                    self.assertEqual(task["stage"], "verify")
                    self.assertEqual(task["execution"]["status"], "complete")
                    self.assertEqual(task["execution"]["automaticRecovery"]["checks"], 1)
                    self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], 0)
                    self.assertEqual(server.worktree_change_snapshot(self.repo), before)
                    if status == "pending_verification":
                        result = task["execution"]["result"]
                        index = next(i for i, case in enumerate(result["manual_cases"]) if case.get("issue_id") == "flow_feedback")
                        self.assertTrue(result["manual_cases"][index]["required"])
                        self.assertFalse(task["verification"]["checks"][index])
                    self.assert_unapproved(task)

    def test_actionable_gets_one_actual_repair_then_second_classification_and_verification(self):
        for fast in (False, True):
            with self.subTest(fast=fast):
                task_id = self.seed_blocked(fast)
                def implement(*_args, **_kwargs):
                    (self.repo / "feature.cs").write_text("class Feature { public bool Ready => true; public void Continue() {} }\n")
                    payload = self.quick_result()
                    payload.update({"outcome": "blocked", "blockers": ["flow_feedback: 已修复，尚待运行复测"], "issues": []})
                    return payload, "repair-thread"
                with mock.patch.object(server, "run_codex_structured", side_effect=[(self.reply("actionable"), None), (self.reply(), None)]) as model, \
                        mock.patch.object(server, "run_implementation", side_effect=implement) as standard, \
                        mock.patch.object(server, "run_app_server_structured", side_effect=implement) as quick, \
                        mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}), \
                        mock.patch.object(server, "launch_job") as launch:
                    server.run_automatic_execution_recovery(task_id)
                self.assertEqual(model.call_count, 2)
                self.assertEqual(standard.call_count, 0 if fast else 1)
                self.assertEqual(quick.call_count, 1 if fast else 0)
                launch.assert_not_called()
                task = server.get_task_copy(task_id)
                self.assertEqual(task["stage"], "verify")
                self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], 1)
                self.assertEqual(task["execution"]["automaticRecovery"]["checks"], 2)
                self.assert_unapproved(task)

    def test_unresolved_actionable_stops_at_budget_even_when_own_repair_changes_code(self):
        task_id = self.seed_blocked()
        def implement(*_args, **_kwargs):
            (self.repo / "feature.cs").write_text("class Feature { public void PartialRepair() {} }\n")
            payload = self.quick_result()
            payload.update({"outcome": "blocked", "blockers": ["flow_feedback: 必要回调仍未接入"], "issues": []})
            return payload, None
        with mock.patch.object(server, "run_codex_structured", return_value=(self.reply("actionable"), None)) as model, \
                mock.patch.object(server, "run_implementation", side_effect=implement) as implementation, \
                mock.patch.object(server, "run_review") as review:
            server.run_automatic_execution_recovery(task_id)
        self.assertLessEqual(model.call_count, 2)
        implementation.assert_called_once()
        review.assert_not_called()
        task = server.get_task_copy(task_id)
        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["automaticRecovery"]["status"], "waiting_for_change")
        self.assertEqual(task["execution"]["automaticRecovery"]["fingerprint"], server.automatic_recovery_fingerprint(task))
        with mock.patch.object(server, "run_codex_structured") as repeated, mock.patch.object(server, "launch_job") as launch:
            server.run_automatic_execution_recovery(task_id)
            server.poll_automatic_execution_recovery()
            server.poll_automatic_execution_recovery()
        repeated.assert_not_called()
        launch.assert_not_called()
        self.assert_unapproved(server.get_task_copy(task_id))

    def test_open_waits_without_implementation_and_unchanged_input_does_not_spin(self):
        task_id = self.seed_blocked()
        task = self.wait_on_open(task_id)
        self.assertEqual(task["execution"]["result"]["outcome"], "blocked")
        with mock.patch.object(server, "run_codex_structured") as model, mock.patch.object(server, "launch_job") as launch:
            server.run_automatic_execution_recovery(task_id)
            for _ in range(3):
                server.poll_automatic_execution_recovery()
        model.assert_not_called()
        launch.assert_not_called()

    def test_new_code_requires_two_stable_observations_before_one_job_is_launched(self):
        task_id = self.seed_blocked()
        self.wait_on_open(task_id)
        def mark_busy(*_args, **_kwargs):
            server.TASKS[task_id]["activeJob"] = "execution"
            server.TASKS[task_id]["jobState"] = "queued"
        with mock.patch.object(server, "launch_job", side_effect=mark_busy) as launch:
            (self.repo / "feature.cs").write_text("class Feature { public void ChangeOne() {} }\n")
            server.poll_automatic_execution_recovery()
            launch.assert_not_called()
            (self.repo / "feature.cs").write_text("class Feature { public void ChangeTwo() {} }\n")
            server.poll_automatic_execution_recovery()
            launch.assert_not_called()
            server.poll_automatic_execution_recovery()
            launch.assert_called_once()
            self.assertEqual(launch.call_args.args[:2], (task_id, "execution"))
            event = server.TASKS[task_id]["events"][-1]["message"]
            self.assertIn("变化项为工作区或提交", event)
            self.assertNotIn("feature.cs", event)
            server.poll_automatic_execution_recovery()
            launch.assert_called_once()

    def test_real_user_input_changes_fingerprint_but_agent_results_and_timestamps_do_not(self):
        task_id = self.seed_blocked()
        task = self.wait_on_open(task_id)
        initial = server.automatic_recovery_fingerprint(task)
        server.TASKS[task_id]["updatedAt"] = "2099-01-01T00:00:00Z"
        server.TASKS[task_id]["execution"]["result"]["summary"] = "另一段Agent描述"
        server.TASKS[task_id]["execution"]["completionBlockers"] = ["改写同一反馈的文案"]
        self.assertEqual(initial, server.automatic_recovery_fingerprint(server.get_task_copy(task_id)))
        server.blocker_recovery.record_user_input(server.TASKS[task_id], source="execution", note="已补新的有效配置", created_at="2026-10-23T10:00:00Z")
        changed = server.automatic_recovery_fingerprint(server.get_task_copy(task_id))
        self.assertNotEqual(initial, changed)
        server.blocker_recovery.record_user_input(server.TASKS[task_id], source="execution", note="已补新的有效配置", created_at="2026-10-23T10:01:00Z")
        self.assertEqual(changed, server.automatic_recovery_fingerprint(server.get_task_copy(task_id)))

    def test_ineligible_tasks_never_launch_automatic_work(self):
        for reason in ("disabled", "archived", "approved", "committed", "plan_unapproved", "plan_blocked", "worktree_missing", "review", "busy", "cancelled"):
            with self.subTest(reason=reason):
                server.CANCEL_REQUESTED.clear()
                task_id = self.seed_blocked()
                task = server.TASKS[task_id]
                if reason == "disabled": task["execution"]["automaticRecovery"]["enabled"] = False
                elif reason == "archived": task["archivedAt"] = "2026-10-23T10:00:00Z"
                elif reason == "approved": task["verification"]["approved"] = True
                elif reason == "committed": task["git"]["committed"] = True
                elif reason == "plan_unapproved": task["plan"]["approved"] = False
                elif reason == "plan_blocked": task["plan"]["markdown"] = "Boundary Gate: BLOCKED"
                elif reason == "worktree_missing": task["worktree"]["status"] = "pending"
                elif reason == "review": task["execution"]["phase"] = "review"
                elif reason == "busy": task["activeJob"] = "ask"
                elif reason == "cancelled": server.CANCEL_REQUESTED.add(task_id)
                self.assertFalse(server.automatic_recovery_eligible(task))
                with mock.patch.object(server, "run_codex_structured") as model, \
                        mock.patch.object(server, "run_implementation") as implementation, \
                        mock.patch.object(server, "launch_job") as launch:
                    server.run_automatic_execution_recovery(task_id)
                    server.poll_automatic_execution_recovery()
                model.assert_not_called()
                implementation.assert_not_called()
                launch.assert_not_called()

    def test_own_execution_slot_is_allowed_only_for_the_active_driver(self):
        task_id = self.seed_blocked()
        task = server.TASKS[task_id]
        task["activeJob"] = "execution"
        self.assertFalse(server.automatic_recovery_eligible(task))
        self.assertTrue(server.automatic_recovery_eligible(task, active=True))
        task["activeJob"] = "ask"
        self.assertFalse(server.automatic_recovery_eligible(task, active=True))

    def test_cancellation_during_classification_prevents_repair_and_future_polling(self):
        task_id = self.seed_blocked()
        server.TASKS[task_id]["activeJob"] = "execution"
        def cancel_and_report(*_args, **_kwargs):
            server.cancel_task(task_id)
            return self.reply("actionable"), None
        with mock.patch.object(server, "run_codex_structured", side_effect=cancel_and_report), \
                mock.patch.object(server, "run_implementation") as implementation, \
                mock.patch.object(server, "run_app_server_structured") as quick:
            server.run_automatic_execution_recovery(task_id)
        implementation.assert_not_called()
        quick.assert_not_called()
        task = server.get_task_copy(task_id)
        self.assertFalse(task["execution"]["automaticRecovery"]["enabled"])
        self.assertEqual(task["execution"]["automaticRecovery"]["status"], "paused")
        server.TASKS[task_id]["activeJob"] = None
        server.CANCEL_REQUESTED.clear()
        (self.repo / "feature.cs").write_text("new user edit after cancellation\n")
        with mock.patch.object(server, "launch_job") as launch:
            server.poll_automatic_execution_recovery()
            server.poll_automatic_execution_recovery()
        launch.assert_not_called()

    def test_transport_error_preserves_failed_evidence_and_does_not_retry_in_a_loop(self):
        task_id = self.seed_blocked()
        failed = {"check": "真实失败", "status": "failed", "result": "原错误尚未修复"}
        server.TASKS[task_id]["execution"]["result"]["verification"].append(failed)
        before = copy.deepcopy(server.TASKS[task_id]["execution"]["result"])
        with mock.patch.object(server, "run_codex_structured", side_effect=server.WorkflowError("只读核实连接超时")) as model, \
                mock.patch.object(server, "run_implementation") as implementation:
            with self.assertRaisesRegex(server.WorkflowError, "连接超时"):
                server.run_automatic_execution_recovery(task_id)
        model.assert_called_once()
        implementation.assert_not_called()
        task = server.get_task_copy(task_id)
        self.assertEqual(task["execution"]["result"], before)
        self.assertNotEqual(task["stage"], "verify")
        self.assert_unapproved(task)
        with mock.patch.object(server, "run_codex_structured") as repeated, mock.patch.object(server, "launch_job") as launch:
            server.run_automatic_execution_recovery(task_id)
            server.poll_automatic_execution_recovery()
            server.poll_automatic_execution_recovery()
        repeated.assert_not_called()
        launch.assert_not_called()

    def test_evidence_changing_while_queued_defers_without_running_the_model(self):
        task_id = self.seed_blocked()
        self.wait_on_open(task_id)
        def mark_queued(*_args, **_kwargs):
            server.TASKS[task_id]["activeJob"] = "execution"
            server.TASKS[task_id]["execution"]["status"] = "queued"
        with mock.patch.object(server, "launch_job", side_effect=mark_queued) as launch:
            (self.repo / "feature.cs").write_text("first external update\n")
            server.poll_automatic_execution_recovery()
            server.poll_automatic_execution_recovery()
            launch.assert_called_once()
            resume = launch.call_args.args[2]
            (self.repo / "feature.cs").write_text("second external update while queued\n")
            with mock.patch.object(server, "run_codex_structured") as model, \
                    mock.patch.object(server, "run_implementation") as implementation:
                resume()
            model.assert_not_called()
            implementation.assert_not_called()
            task = server.get_task_copy(task_id)
            self.assertEqual(task["execution"]["automaticRecovery"]["status"], "waiting_for_change")
            self.assertEqual(task["execution"]["status"], "needs_attention")
            self.assert_unapproved(task)

    def test_other_active_task_in_same_checkout_prevents_observed_resume(self):
        task_id = self.seed_blocked()
        self.wait_on_open(task_id)
        server.TASKS["other-task"] = {"id": "other-task", "activeJob": "execution", "worktree": {"path": str(self.repo)}}
        (self.repo / "feature.cs").write_text("external edit while another task runs\n")
        with mock.patch.object(server, "launch_job") as launch:
            server.poll_automatic_execution_recovery()
            server.poll_automatic_execution_recovery()
            launch.assert_not_called()
        self.assert_unapproved(server.get_task_copy(task_id))

    def test_initial_worker_blocker_is_automatically_classified_in_the_same_background_job(self):
        for fast in (False, True):
            with self.subTest(fast=fast):
                task_id = self.seed_blocked(fast)
                payload = copy.deepcopy(server.TASKS[task_id]["execution"]["result"])
                # This is a new failure produced by the initial implementation,
                # not a retry of a task that is already awaiting classification.
                server.TASKS[task_id]["execution"].update({
                    "status": "idle", "phase": "idle", "completionBlockers": [], "result": None,
                })
                server.prepare_execution_request(task_id, False, flow_mode="fast" if fast else "standard")
                created = []
                real_thread = threading.Thread
                def capture_thread(*args, **kwargs):
                    thread = real_thread(*args, **kwargs)
                    created.append(thread)
                    return thread
                def classify(*_args, **_kwargs):
                    task = server.get_task_copy(task_id)
                    self.assertEqual(task["activeJob"], "execution")
                    return self.reply(), None
                with mock.patch.object(server, "run_implementation", return_value=(copy.deepcopy(payload), None)) as standard, \
                        mock.patch.object(server, "run_app_server_structured", return_value=(copy.deepcopy(payload), "initial-run")) as quick, \
                        mock.patch.object(server, "run_codex_structured", side_effect=classify) as model, \
                        mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}), \
                        mock.patch.object(server, "global_job_slot", side_effect=lambda *_args: contextlib.nullcontext()), \
                        mock.patch.object(server.threading, "Thread", side_effect=capture_thread):
                    worker = server.quick_execution_job if fast else server.execution_job
                    server.launch_job(task_id, "execution", lambda: worker(task_id, ""))
                    self.assertEqual(len(created), 1)
                    created[0].join(timeout=10)
                    self.assertFalse(created[0].is_alive(), "automatic recovery did not finish within the bounded fixture timeout")
                model.assert_called_once()
                self.assertEqual(standard.call_count, 0 if fast else 1)
                self.assertEqual(quick.call_count, 1 if fast else 0)
                task = server.get_task_copy(task_id)
                self.assertEqual(task["stage"], "verify")
                self.assertEqual(task["execution"]["status"], "complete")
                self.assertIsNone(task["activeJob"])
                self.assert_unapproved(task)

    def test_classification_cannot_erase_real_failure_even_after_one_unrelated_successful_repair(self):
        task_id = self.seed_blocked(fast=True)
        failed = {"check": "原始失败验证器", "status": "failed", "result": "必要回调缺失"}
        server.TASKS[task_id]["execution"]["result"]["verification"].append(copy.deepcopy(failed))
        def classify_everything_resolved(*_args, **_kwargs):
            blockers = server.get_task_copy(task_id)["execution"]["blockerRecheck"]["blockers"]
            return {"can_continue": True, "summary": "分类器认为已经解决", "checks": [
                {"id": item["id"], "status": "resolved", "finding": item["finding"],
                 "evidence": ["分类器观察，不能替代失败验证器重跑"], "next_action": ""}
                for item in blockers
            ]}, None
        with mock.patch.object(server, "run_codex_structured", side_effect=classify_everything_resolved) as model, \
                mock.patch.object(server, "run_app_server_structured", return_value=(self.quick_result(), "unrelated-success")) as implementation, \
                mock.patch.object(server, "run_review") as review:
            server.run_automatic_execution_recovery(task_id)
        self.assertLessEqual(model.call_count, 2)
        implementation.assert_called_once()
        review.assert_not_called()
        task = server.get_task_copy(task_id)
        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["status"], "needs_attention")
        self.assertIn(failed, task["execution"]["result"]["verification"])
        self.assertIn("自动检查未通过：原始失败验证器", task["execution"]["completionBlockers"])
        self.assertEqual(task["execution"]["automaticRecovery"]["status"], "waiting_for_change")
        self.assert_unapproved(task)

    def test_queued_execution_at_alias_path_reserves_checkout_against_driver_poll_and_launch(self):
        task_id = self.seed_blocked()
        self.wait_on_open(task_id)
        alias = self.root / "checkout-alias"
        alias.symlink_to(self.repo, target_is_directory=True)
        server.TASKS["other-task"] = {
            "id": "other-task", "activeJob": "execution", "jobState": "queued",
            "worktree": {"path": str(alias)},
        }
        task = server.get_task_copy(task_id)
        self.assertEqual(server.checkout_execution_owner(task), "other-task")
        self.assertFalse(server.automatic_recovery_eligible(task, active=True))
        with mock.patch.object(server, "run_codex_structured") as model, \
                mock.patch.object(server.threading, "Thread") as thread:
            server.run_automatic_execution_recovery(task_id)
            with self.assertRaises(server.WorkflowError):
                server.launch_job(task_id, "execution", lambda: None)
            (self.repo / "feature.cs").write_text("external change with alias checkout reserved\n")
            server.poll_automatic_execution_recovery()
            server.poll_automatic_execution_recovery()
        model.assert_not_called()
        thread.assert_not_called()
        self.assertIsNone(server.get_task_copy(task_id)["activeJob"])

    def test_shutdown_guard_prevents_driver_poll_and_new_job(self):
        task_id = self.seed_blocked()
        self.wait_on_open(task_id)
        (self.repo / "feature.cs").write_text("external change just before shutdown\n")
        server.SERVER_SHUTTING_DOWN.set()
        task = server.get_task_copy(task_id)
        self.assertFalse(server.automatic_recovery_eligible(task, active=True))
        with mock.patch.object(server, "run_codex_structured") as model, \
                mock.patch.object(server.threading, "Thread") as thread:
            server.run_automatic_execution_recovery(task_id)
            server.poll_automatic_execution_recovery()
            server.poll_automatic_execution_recovery()
            with self.assertRaises(server.WorkflowError):
                server.launch_job(task_id, "execution", lambda: None)
        model.assert_not_called()
        thread.assert_not_called()
        self.assertIsNone(server.get_task_copy(task_id)["activeJob"])

    def test_user_can_pause_idle_waiting_recovery_and_new_evidence_does_not_resume_it(self):
        task_id = self.seed_blocked()
        before = self.wait_on_open(task_id)
        paused = server.cancel_task(task_id)
        self.assertFalse(paused["execution"]["automaticRecovery"]["enabled"])
        self.assertEqual(paused["execution"]["automaticRecovery"]["status"], "paused")
        self.assertEqual(paused["execution"]["result"], before["execution"]["result"])
        (self.repo / "feature.cs").write_text("external edit after user paused waiting task\n")
        with mock.patch.object(server, "launch_job") as launch, mock.patch.object(server, "run_codex_structured") as model:
            server.poll_automatic_execution_recovery()
            server.poll_automatic_execution_recovery()
            server.run_automatic_execution_recovery(task_id)
        launch.assert_not_called()
        model.assert_not_called()

    def test_restart_preserves_queued_or_running_evidence_and_requires_explicit_resume(self):
        for status in ("queued", "running"):
            with self.subTest(status=status):
                task_id = self.seed_blocked()
                with server.mutate_task(task_id) as task:
                    task["activeJob"] = "execution"
                    task["jobState"] = status
                    task["execution"]["status"] = status
                    task["execution"]["result"]["verification"].append({"check": "尚未解决的失败", "status": "failed", "result": "回调缺失"})
                before = server.get_task_copy(task_id)
                server.TASKS.clear()
                server.load_tasks()
                restored = server.get_task_copy(task_id)
                self.assertIsNone(restored["activeJob"])
                self.assertEqual(restored["execution"]["status"], "interrupted")
                self.assertEqual(restored["execution"]["automaticRecovery"]["status"], "paused")
                self.assertEqual(restored["execution"]["result"], before["execution"]["result"])
                (self.repo / "feature.cs").write_text("external update after server restart\n")
                with mock.patch.object(server, "launch_job") as launch, mock.patch.object(server, "run_codex_structured") as model:
                    server.poll_automatic_execution_recovery()
                    server.poll_automatic_execution_recovery()
                    server.run_automatic_execution_recovery(task_id)
                launch.assert_not_called()
                model.assert_not_called()

    def test_git_operation_lease_blocks_automatic_execution_through_alias_checkout(self):
        task_id = self.seed_blocked()
        self.wait_on_open(task_id)
        alias = self.root / "git-checkout-alias"
        alias.symlink_to(self.repo, target_is_directory=True)
        server.TASKS[task_id]["worktree"]["path"] = str(alias)
        server.TASKS["git-owner"] = {"id": "git-owner", "activeJob": None, "worktree": {"path": str(self.repo)}}
        with server.GIT_WRITE_LOCK, server.checkout_git_operation("git-owner"):
            self.assertIn(str(self.repo.resolve()), server.CHECKOUT_GIT_OPERATIONS)
            self.assertEqual(server.checkout_execution_owner(server.get_task_copy(task_id)), "git-operation")
            self.assertFalse(server.automatic_recovery_eligible(server.get_task_copy(task_id), active=True))
            (self.repo / "feature.cs").write_text("changed while a synchronous git operation holds its lease\n")
            with mock.patch.object(server, "run_codex_structured") as model, \
                    mock.patch.object(server.threading, "Thread") as thread:
                server.run_automatic_execution_recovery(task_id)
                server.poll_automatic_execution_recovery()
                server.poll_automatic_execution_recovery()
                with self.assertRaises(server.WorkflowError):
                    server.launch_job(task_id, "execution", lambda: None)
            model.assert_not_called()
            thread.assert_not_called()
        self.assertNotIn(str(self.repo.resolve()), server.CHECKOUT_GIT_OPERATIONS)

    def test_queued_execution_at_alias_checkout_blocks_synchronous_git_lease(self):
        task_id = self.seed_blocked()
        alias = self.root / "queued-checkout-alias"
        alias.symlink_to(self.repo, target_is_directory=True)
        server.TASKS["queued-owner"] = {
            "id": "queued-owner", "activeJob": "execution", "jobState": "queued",
            "worktree": {"path": str(alias)},
        }
        with server.GIT_WRITE_LOCK, self.assertRaises(server.WorkflowError):
            with server.checkout_git_operation(task_id):
                self.fail("a queued writer must reserve the canonical checkout before it gets a process slot")
        self.assertFalse(server.CHECKOUT_GIT_OPERATIONS)

    def test_cancel_or_shutdown_while_waiting_for_slot_never_calls_queued_target(self):
        for stop_reason in ("cancel", "shutdown"):
            with self.subTest(stop_reason=stop_reason):
                server.CANCEL_REQUESTED.clear()
                server.SERVER_SHUTTING_DOWN.clear()
                task_id = self.seed_blocked()
                slots = threading.BoundedSemaphore(1)
                slots.acquire()
                server.JOB_SLOTS = slots
                created = []
                real_thread = threading.Thread
                def capture_thread(*args, **kwargs):
                    thread = real_thread(*args, **kwargs)
                    created.append(thread)
                    return thread
                target = mock.Mock()
                released = False
                try:
                    with mock.patch.object(server, "global_job_slot", side_effect=lambda *_args: contextlib.nullcontext()), \
                            mock.patch.object(server.threading, "Thread", side_effect=capture_thread), \
                            mock.patch.object(server.traceback, "print_exc"), \
                            mock.patch.object(server, "run_automatic_execution_recovery") as recovery:
                        server.launch_job(task_id, "execution", target)
                        self.assertEqual(len(created), 1)
                        self.assertEqual(server.get_task_copy(task_id)["jobState"], "queued")
                        target.assert_not_called()
                        if stop_reason == "cancel":
                            server.cancel_task(task_id)
                        else:
                            server.SERVER_SHUTTING_DOWN.set()
                        slots.release()
                        released = True
                        created[0].join(timeout=10)
                        self.assertFalse(created[0].is_alive())
                        target.assert_not_called()
                        recovery.assert_not_called()
                finally:
                    if not released:
                        slots.release()
                    for thread in created:
                        thread.join(timeout=10)
                task = server.get_task_copy(task_id)
                self.assertIsNone(task["activeJob"])
                self.assertEqual(task["execution"]["automaticRecovery"]["status"], "paused")

    def test_shutdown_during_cli_resolution_prevents_process_spawn(self):
        import types
        task_id = self.seed_blocked()
        output = self.root / "not-spawned-result.json"
        command = ["/mock/codex", "exec", "--json", "--output-schema", str(server.SCHEMA_ROOT / "execution.schema.json"),
                   "-o", str(output), "Check fixture files"]
        def resolve_then_shutdown(cmd, **_kwargs):
            server.SERVER_SHUTTING_DOWN.set()
            return list(cmd), {"PATH": "/unused"}
        with mock.patch.object(server, "CODEX_BIN", "/mock/codex"), \
                mock.patch.object(server, "knowledge_request_prompt", side_effect=lambda _id, _stage, prompt: prompt), \
                mock.patch.object(server.codex_connections, "background_execution_options",
                                  return_value={"structuredOutput": "schema", "multiAgent": True}), \
                mock.patch.object(server, "codex_process_spec", side_effect=resolve_then_shutdown) as resolve, \
                mock.patch.object(server, "subprocess", types.SimpleNamespace(**vars(server.subprocess))), \
                mock.patch.object(server.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(server.WorkflowError, "关闭|停止"):
                server.run_codex_structured(task_id, "execution", command, self.repo, output, "execution")
        resolve.assert_called_once()
        popen.assert_not_called()
        self.assertNotIn(task_id, server.ACTIVE_PROCESSES)


if __name__ == "__main__":
    unittest.main()
