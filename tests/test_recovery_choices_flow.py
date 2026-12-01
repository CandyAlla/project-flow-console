"""Recovery choices route user intent through the existing gates, never around them.

All state lives in the controller's temporary Git fixture. No real worker,
model, project checkout, network service or Unity process is started.
"""
from __future__ import annotations

import copy
import json
import unittest
from unittest import mock

import test_controller as controller


server = controller.server


class RecoveryChoicesFlowTests(unittest.TestCase):
    seed_execution_task = controller.ControllerTests.seed_execution_task
    quick_result = controller.ControllerTests.quick_result

    def setUp(self):
        controller.ControllerTests.setUp(self)
        for name, value in (("REPO_ROOT", self.repo), ("DOCS_ROOT", self.root / "docs")):
            patch = mock.patch.object(server, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.launch = mock.Mock(name="launch_job")
        patch = mock.patch.object(server, "launch_job", self.launch)
        patch.start()
        self.addCleanup(patch.stop)
        for name in ("run_codex_structured", "run_app_server_structured", "run_implementation", "run_review"):
            patch = mock.patch.object(server, name, side_effect=AssertionError("Unexpected model call: " + name))
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(server, "shared_memory_context", return_value="")
        patch.start()
        self.addCleanup(patch.stop)

    tearDown = controller.ControllerTests.tearDown

    def seed(self, *, mode="standard", phase="implementation"):
        task_id = self.seed_execution_task()
        (self.repo / "plan.md").write_text("# Plan\n## Boundary Gate\nPASS\n", encoding="utf-8")
        (self.repo / "feature.cs").write_text("class Feature {}\n", encoding="utf-8")
        result = self.quick_result()
        result.update({"outcome": "blocked", "blockers": ["runtime_failure: 原问题仍未关闭"], "issues": []})
        result["verification"] = [{
            "check_id": "runtime_failure", "check": "真实运行错误", "scope": "current feature",
            "command": "fixture-validator", "result": "原失败保留", "status": "failed",
            "evidence": "exit 1: fixture defect", "supersedes": [],
        }]
        with server.mutate_task(task_id) as task:
            task["plan"]["result"] = {"delivery_kind": "implementation", "scope": ["当前功能"]}
            task["execution"].update({
                "status": "needs_attention", "phase": phase, "flowMode": mode,
                "result": result, "completionBlockers": ["runtime_failure: 原问题仍未关闭"],
                "taskChangedFiles": ["feature.cs"],
                "taskChangedFileFingerprints": server.worktree_change_snapshot(self.repo),
                "taskMixedChangedFiles": [], "mode": "standard",
                "history": [{"summary": "原执行历史，不得覆盖"}],
            })
            if phase == "review":
                task["execution"].update({
                    "status": "error", "error": "Review 连接中断",
                    "review": {"verdict": "needs_fix", "findings": [{"title": "原审查问题"}]},
                })
        return task_id

    def choice(self, task_id, identity="repair"):
        choices = server.get_task_copy(task_id)["execution"]["recoveryChoices"]
        self.assertIn(identity, [item["id"] for item in choices["options"]])
        return {"id": identity, "revision": choices["revision"]}

    def post(self, task_id, payload):
        handler = server.WorkflowHandler.__new__(server.WorkflowHandler)
        handler.host_allowed = lambda: True
        handler.token_allowed = lambda: True
        handler.path = f"/api/tasks/{task_id}/execute"
        handler.read_json = lambda: copy.deepcopy(payload)
        handler.send_json = mock.Mock()
        handler.send_error_json = mock.Mock()
        handler.do_POST()
        return handler

    def disk_state(self):
        return {str(path.relative_to(server.TASK_ROOT)): path.read_bytes()
                for path in server.TASK_ROOT.rglob("*") if path.is_file()}

    def assert_rejected_without_mutation(self, task_id, payload):
        before, files = copy.deepcopy(server.TASKS[task_id]), self.disk_state()
        previous_calls = self.launch.call_count
        response = self.post(task_id, payload)
        response.send_error_json.assert_called_once()
        response.send_json.assert_not_called()
        self.assertEqual(server.TASKS[task_id], before)
        self.assertEqual(self.disk_state(), files)
        self.assertEqual(self.launch.call_count, previous_calls)
        return response

    def assert_failed_and_unapproved(self, task_id, before):
        current = server.TASKS[task_id]
        self.assertEqual(current["execution"]["result"]["verification"], before["execution"]["result"]["verification"])
        self.assertEqual(current["execution"].get("history"), before["execution"].get("history"))
        self.assertFalse(current["verification"]["approved"])
        self.assertFalse(current["git"]["committed"])
        self.assertEqual(current["stage"], "execute")

    def test_get_derives_choices_without_persisting_or_changing_evidence(self):
        task_id = self.seed()
        before, files = copy.deepcopy(server.TASKS[task_id]), self.disk_state()
        visible = server.get_task_copy(task_id)
        choices = visible["execution"]["recoveryChoices"]
        self.assertEqual({item["id"] for item in choices["options"]}, {"repair", "verify", "supplement", "scope_check"})
        self.assertIn(choices["recommended"], {item["id"] for item in choices["options"]})
        self.assertTrue(choices["revision"])
        self.assertTrue(choices["context"])
        for option in choices["options"]:
            self.assertTrue(option["label"])
            self.assertTrue(option["description"])
            self.assertTrue(option["submitLabel"])
            self.assertEqual(option["noteRequired"], option["id"] in {"supplement", "scope_check"})
        self.assertEqual(server.TASKS[task_id], before)
        self.assertEqual(self.disk_state(), files)
        self.assertNotIn("recoveryChoices", server.TASKS[task_id]["execution"])

    def test_review_offers_no_scope_check_and_rejects_forged_scope_choice(self):
        task_id = self.seed(phase="review")
        choices = server.get_task_copy(task_id)["execution"]["recoveryChoices"]
        self.assertEqual({item["id"] for item in choices["options"]}, {"repair", "verify", "supplement"})
        self.assert_rejected_without_mutation(task_id, {
            "recoveryChoice": {"id": "scope_check", "revision": choices["revision"]}, "feedback": "扩大范围",
        })

    def test_review_transport_error_without_findings_keeps_its_existing_retry_flow(self):
        task_id = self.seed(phase="review")
        server.TASKS[task_id]["execution"]["review"] = None
        self.assertNotIn("recoveryChoices", server.get_task_copy(task_id)["execution"])
        self.assertTrue(server.should_retry_review_only(server.TASKS[task_id], "", False))

    def test_invalid_and_stale_choices_are_rejected_before_any_input_is_recorded(self):
        task_id = self.seed()
        valid = self.choice(task_id)
        for choice in (None, "repair", [], {}, {"id": "repair"},
                       {"id": "skip-failures", "revision": valid["revision"]},
                       {"id": "repair", "revision": "outdated-revision"}):
            with self.subTest(choice=choice):
                self.assert_rejected_without_mutation(task_id, {"recoveryChoice": choice, "feedback": "不能成为新事实"})

    def test_empty_required_note_is_rejected_and_never_filled_in_by_the_server(self):
        task_id = self.seed()
        for identity in ("supplement", "scope_check"):
            with self.subTest(identity=identity):
                self.assert_rejected_without_mutation(task_id, {"recoveryChoice": self.choice(task_id, identity), "feedback": " \n\t "})

    def test_warning_decision_keeps_original_user_input_and_only_targets_a_strict_failure(self):
        task_id = self.seed()
        check = {"check_id": "skill-audit", "scope": "strict skill audit", "status": "failed",
                 "command": "python3 -B Doc/Skills/skill-health-check/scripts/check_skill_health.py --project-root . --strict",
                 "evidence": "pre-existing warnings", "check": "skill audit", "result": "exit 1", "supersedes": []}
        decision = {"check_id": check["check_id"], "scope": check["scope"], "warnings_sha256": "a" * 64, "count": 2}
        note = "接受这两项已核对的历史告警。"
        self.assert_rejected_without_mutation(task_id, {"recoveryChoice": {
            **self.choice(task_id, "scope_check"), "acceptSkillWarnings": decision}, "feedback": note})
        with server.mutate_task(task_id) as task:
            task["plan"]["markdown"] = "# Approved implementation"
            task["plan"]["result"]["markdown"] = task["plan"]["markdown"]
            task["execution"]["result"]["verification"].append(check)
        selected = {**self.choice(task_id, "scope_check"), "acceptSkillWarnings": decision}
        for refusal in ("先治理", "暂不接受", "我不同意接受这些警告", "接受前必须先清理这些 Cursor 告警"):
            with self.subTest(refusal=refusal):
                self.assert_rejected_without_mutation(task_id, {"recoveryChoice": selected, "feedback": refusal})
        response = self.post(task_id, {"recoveryChoice": {**self.choice(task_id, "scope_check"),
                             "acceptSkillWarnings": decision}, "feedback": note})
        response.send_error_json.assert_not_called()
        task = server.TASKS[task_id]
        event = task["userInputHistory"][-1]
        accepted = task["execution"]["lastRecoveryChoice"]["skillWarningDecision"]
        self.assertEqual(task["execution"]["skillWarningScopeChoice"]["userInput"], event)
        self.assertEqual((event["source"], event["note"]), ("execution", note))
        self.assertEqual(accepted, {**decision, "task_id": task_id, "user_input_id": event["id"],
                         "head": event["context"]["head"],
                         "plan_sha256": server.approved_plan.context(task)["sha256"],
                         "rule_digest": server.task_rules.current_digest(task)})
        self.assertEqual(task["execution"]["result"]["verification"][-1]["status"], "failed")
        refusal = "暂不接受这批历史告警，请先治理。"
        response = self.post(task_id, {"recoveryChoice": {**self.choice(task_id, "scope_check"),
                             "acceptSkillWarnings": decision}, "feedback": refusal})
        response.send_error_json.assert_not_called()
        task = server.TASKS[task_id]
        current = task["execution"]["skillWarningScopeChoice"]
        self.assertEqual(current["userInput"], event)
        self.assertEqual(current["withdrawnBy"], task["userInputHistory"][-1])
        self.assertEqual(current["withdrawnBy"]["note"], refusal)
        self.assertNotIn("skillWarningDecision", task["execution"]["lastRecoveryChoice"])
        self.assertIsNone(server.baseline_skill_checks.bound_warning_decision(task))
        self.assertEqual(server.baseline_skill_checks.bound_warning_decision(task, include_withdrawn=True), accepted)

    def test_malformed_or_oversized_note_is_not_coerced_into_a_user_statement(self):
        task_id = self.seed()
        for note in ({"claim": "fixed"}, ["fixed"], "x" * 4001):
            with self.subTest(note_type=type(note).__name__):
                self.assert_rejected_without_mutation(task_id, {"recoveryChoice": self.choice(task_id, "supplement"), "feedback": note})

    def test_choice_becomes_stale_when_the_reviewed_problem_changes(self):
        task_id = self.seed()
        choice = self.choice(task_id)
        server.TASKS[task_id]["execution"]["completionBlockers"].append("new_failure: 新发现不能沿用旧选择")
        self.assert_rejected_without_mutation(task_id, {"recoveryChoice": choice, "feedback": "旧页面操作"})

    def test_concurrent_job_archive_acceptance_and_wrong_stages_reject_without_mutation(self):
        updates = [
            ("active job", lambda task: task.update(activeJob="execution")),
            ("archived", lambda task: task.update(archivedAt="2026-10-27T12:00:00+08:00")),
            ("approved", lambda task: task["verification"].update(approved=True)),
            ("committed", lambda task: task["git"].update(committed=True)),
            ("discussion", lambda task: task.update(stage="discuss")),
            ("verify", lambda task: task.update(stage="verify")),
            ("commit", lambda task: task.update(stage="commit")),
            ("complete", lambda task: task["execution"].update(status="complete", phase="complete")),
        ]
        for label, update in updates:
            with self.subTest(label=label):
                task_id = self.seed()
                choice = self.choice(task_id)
                update(server.TASKS[task_id])
                self.assertNotIn("recoveryChoices", server.get_task_copy(task_id)["execution"])
                self.assert_rejected_without_mutation(task_id, {"recoveryChoice": choice})

    def test_reset_and_images_cannot_be_smuggled_into_recovery_selection(self):
        task_id = self.seed()
        for extra in ({"resetSession": True}, {"images": [{"name": "fake.png", "base64": "untrusted"}]}):
            with self.subTest(extra=extra):
                self.assert_rejected_without_mutation(task_id, {"recoveryChoice": self.choice(task_id), **extra})

    def test_checkout_owner_and_shutdown_are_rejected_before_auditing_the_choice(self):
        task_id = self.seed()
        selected = self.choice(task_id)
        other_id = "00000000-0000-0000-0000-000000000052"
        server.TASKS[other_id] = {
            "id": other_id, "activeJob": "execution", "worktree": {"path": str(self.repo)},
        }
        try:
            self.assert_rejected_without_mutation(task_id, {"recoveryChoice": selected})
        finally:
            server.TASKS.pop(other_id)
        with mock.patch.object(server.SERVER_SHUTTING_DOWN, "is_set", return_value=True):
            self.assert_rejected_without_mutation(task_id, {"recoveryChoice": selected})

    def test_plan_gate_remains_authoritative_for_a_valid_recovery_choice(self):
        task_id = self.seed()
        server.TASKS[task_id]["plan"]["result"]["blocking_issues"] = ["尚缺批准范围内的真实接口"]
        choices = server.get_task_copy(task_id)["execution"].get("recoveryChoices")
        choice = {"id": "repair", "revision": choices["revision"]} if choices else {"id": "repair", "revision": "old"}
        self.assert_rejected_without_mutation(task_id, {"recoveryChoice": choice})

    def test_checkout_read_failure_does_not_partially_apply_a_valid_selection(self):
        task_id = self.seed()
        selected = self.choice(task_id)
        with mock.patch.object(server, "git_status", side_effect=server.WorkflowError("fixture checkout unavailable")):
            self.assert_rejected_without_mutation(task_id, {"recoveryChoice": selected})

    def test_standard_selection_ignores_stale_fast_radio_and_preserves_auditable_user_note(self):
        task_id = self.seed(mode="standard")
        previous_audit = {"id": "repair", "revision": "historical-revision", "note": "原用户说明"}
        server.TASKS[task_id]["execution"]["recoveryChoiceHistory"] = [copy.deepcopy(previous_audit)]
        before = copy.deepcopy(server.TASKS[task_id])
        selected = self.choice(task_id, "repair")
        note = "只修现有范围，实际失败继续保留"
        with mock.patch.object(server, "execution_job") as standard, mock.patch.object(server, "quick_execution_job") as fast:
            response = self.post(task_id, {"recoveryChoice": selected, "feedback": note, "mode": "fast"})
            response.send_error_json.assert_not_called()
            response.send_json.assert_called_once()
            self.launch.assert_called_once()
            self.launch.call_args.args[2]()
            standard.assert_called_once()
            fast.assert_not_called()
        task = server.TASKS[task_id]
        self.assertEqual(task["execution"]["flowMode"], "standard")
        self.assertTrue(task["execution"]["recheckBlockers"])
        self.assert_failed_and_unapproved(task_id, before)
        audit = task["execution"]["lastRecoveryChoice"]
        self.assertEqual(audit["id"], "repair")
        self.assertEqual(audit["revision"], selected["revision"])
        self.assertEqual(audit["note"], note)
        self.assertEqual(task["execution"]["recoveryChoiceHistory"][-1], audit)
        self.assertEqual(task["execution"]["recoveryChoiceHistory"][0], previous_audit)
        self.assertEqual(task["userInputHistory"][-1]["note"], note)
        self.assertNotEqual(task["userInputHistory"][-1]["note"], audit["instruction"])
        self.assertIn(note, standard.call_args.args[1])
        persisted = json.loads(server.task_file(task_id).read_text(encoding="utf-8"))
        self.assertEqual(persisted["execution"]["lastRecoveryChoice"], audit)
        self.assertNotIn("recoveryChoices", persisted["execution"])

    def test_fast_selection_keeps_fast_flow_and_does_not_mark_existing_failure_passed(self):
        task_id = self.seed(mode="fast")
        before = copy.deepcopy(server.TASKS[task_id])
        with mock.patch.object(server, "execution_job") as standard, mock.patch.object(server, "quick_execution_job") as fast:
            response = self.post(task_id, {"recoveryChoice": self.choice(task_id, "verify"), "mode": "standard"})
            response.send_error_json.assert_not_called()
            self.launch.call_args.args[2]()
            fast.assert_called_once()
            standard.assert_not_called()
        self.assertEqual(server.TASKS[task_id]["execution"]["flowMode"], "fast")
        self.assert_failed_and_unapproved(task_id, before)

    def test_verify_with_existing_review_findings_keeps_the_full_standard_gate(self):
        task_id = self.seed(phase="review")
        before = copy.deepcopy(server.TASKS[task_id])
        with mock.patch.object(server, "execution_job") as standard, mock.patch.object(server, "quick_execution_job") as fast:
            response = self.post(task_id, {"recoveryChoice": self.choice(task_id, "verify"), "mode": "fast"})
            response.send_error_json.assert_not_called()
            self.launch.call_args.args[2]()
            standard.assert_called_once()
            fast.assert_not_called()
            call = standard.call_args
            retry_review_only = call.kwargs.get("retry_review_only", call.args[2] if len(call.args) > 2 else False)
            # A prior needs_fix report must refresh implementation evidence and
            # actual checks before a new independent Review can clear it.
            self.assertFalse(retry_review_only)
        self.assertEqual(server.TASKS[task_id]["execution"]["review"], before["execution"]["review"])
        self.assert_failed_and_unapproved(task_id, before)

    def test_existing_review_findings_cannot_be_bypassed_by_a_stale_fast_mode(self):
        task_id = self.seed(mode="fast", phase="review")
        before = copy.deepcopy(server.TASKS[task_id])
        with mock.patch.object(server, "execution_job") as standard, mock.patch.object(server, "quick_execution_job") as fast:
            response = self.post(task_id, {"recoveryChoice": self.choice(task_id, "repair"), "mode": "fast"})
            response.send_error_json.assert_not_called()
            self.launch.call_args.args[2]()
            standard.assert_called_once()
            fast.assert_not_called()
        current = server.TASKS[task_id]["execution"]
        self.assertEqual(current["flowMode"], "standard")
        self.assertEqual(current["lastRecoveryChoice"]["sourceFlowMode"], "fast")
        self.assertEqual(current["review"], before["execution"]["review"])
        self.assert_failed_and_unapproved(task_id, before)

    def test_selection_without_note_records_only_the_actual_choice_as_user_input(self):
        task_id = self.seed()
        response = self.post(task_id, {"recoveryChoice": self.choice(task_id, "verify")})
        response.send_error_json.assert_not_called()
        task = server.TASKS[task_id]
        audit = task["execution"]["lastRecoveryChoice"]
        event = task["userInputHistory"][-1]
        self.assertEqual(event["note"], "")
        self.assertEqual(event["answers"].get("recovery_choice"), audit["label"])
        self.assertNotIn(audit["instruction"], json.dumps(event, ensure_ascii=False))
        self.assertFalse(task["verification"]["approved"])

    def test_supplement_and_scope_notes_forward_verbatim_without_rewriting_the_approved_plan(self):
        for identity, note in (("supplement", "新日志：still fails"), ("scope_check", "该用户是正常排除人群，请核对现行规则")):
            with self.subTest(identity=identity):
                task_id = self.seed()
                plan = copy.deepcopy(server.TASKS[task_id]["plan"])
                response = self.post(task_id, {"recoveryChoice": self.choice(task_id, identity), "feedback": note})
                response.send_error_json.assert_not_called()
                current = server.TASKS[task_id]
                self.assertEqual(current["plan"], plan)
                self.assertEqual(current["userInputHistory"][-1]["note"], note)
                self.assertEqual(current["execution"]["lastRecoveryChoice"]["note"], note)
                self.assertFalse(current["verification"]["approved"])

    def test_successful_choice_cannot_be_replayed_even_if_launch_has_not_started(self):
        task_id = self.seed()
        selected = self.choice(task_id)
        payload = {"recoveryChoice": selected}
        first = self.post(task_id, payload)
        first.send_error_json.assert_not_called()
        self.assert_rejected_without_mutation(task_id, payload)

    def test_recheck_still_stops_at_an_open_real_failure_after_verify_selection(self):
        task_id = self.seed()
        before = copy.deepcopy(server.TASKS[task_id])
        reply = {"can_continue": False, "summary": "原失败仍可复现", "checks": [{
            "id": "runtime_failure", "status": "open", "finding": "真实运行失败未修复",
            "evidence": ["fixture-validator exit 1"], "next_action": "修复责任方法并重跑",
        }]}
        with mock.patch.object(server, "run_codex_structured", return_value=(reply, "fixture-recheck")), \
                mock.patch.object(server, "run_implementation") as implementation, \
                mock.patch.object(server, "run_review") as review:
            response = self.post(task_id, {"recoveryChoice": self.choice(task_id, "verify")})
            response.send_error_json.assert_not_called()
            self.launch.call_args.args[2]()
            implementation.assert_not_called()
            review.assert_not_called()
        self.assert_failed_and_unapproved(task_id, before)
        self.assertEqual(server.TASKS[task_id]["execution"]["status"], "needs_attention")

    def test_bugfix_recovery_intent_reaches_both_actual_worker_prompts_without_rewriting_history(self):
        for mode in ("standard", "fast"):
            with self.subTest(mode=mode):
                task_id = self.seed(mode=mode)
                original_description = "原 Bug：首胜后面板停滞，保留原存档。"
                task = server.TASKS[task_id]
                task["stage"] = "bugfix"
                task["bugfix"].update(status="running", description=original_description)
                task["execution"]["mode"] = "bugfix"
                before = copy.deepcopy(task)
                note = "本轮新说明 BUGFIX_RECOVERY_NOTE：请在原批准范围继续定向修复。"
                response = self.post(task_id, {"recoveryChoice": self.choice(task_id, "repair"), "feedback": note})
                response.send_error_json.assert_not_called()
                captured = []

                def capture_only(*args, **kwargs):
                    captured.append(args[2] if mode == "fast" else args[1])
                    raise RuntimeError("fixture prompt captured; no model executed")

                runner = "run_app_server_structured" if mode == "fast" else "run_implementation"
                with mock.patch.object(server, "recheck_execution_blockers", return_value=True), \
                        mock.patch.object(server, "resume_rechecked_verification", return_value=False), \
                        mock.patch.object(server, runner, side_effect=capture_only):
                    with self.assertRaisesRegex((RuntimeError, server.PartialWorkflowError), "fixture prompt captured"):
                        self.launch.call_args.args[2]()
                self.assertEqual(len(captured), 1)
                current = server.TASKS[task_id]
                self.assertIn(note, captured[0])
                self.assertIn(current["execution"]["lastRecoveryChoice"]["instruction"], captured[0])
                self.assertIn(original_description, captured[0])
                self.assertEqual(current["bugfix"]["description"], original_description)
                self.assertEqual(current["execution"]["result"]["verification"], before["execution"]["result"]["verification"])
                self.assertEqual(current["execution"].get("history"), before["execution"].get("history"))
                self.assertFalse(current["verification"]["approved"])
                self.assertFalse(current["git"]["committed"])

    def test_full_allowed_user_note_reaches_standard_and_acceptance_fix_prompts(self):
        tail = "END_USER_RULE_保留实际库存扣除规则"
        note = "原始补充：" + "x" * (4000 - len("原始补充：") - len(tail)) + tail
        self.assertEqual(len(note), 4000)
        for mode in ("standard", "fast"):
            for execution_mode in ("standard", "acceptance_fix"):
                with self.subTest(mode=mode, execution_mode=execution_mode):
                    task_id = self.seed(mode=mode)
                    server.TASKS[task_id]["execution"]["mode"] = execution_mode
                    response = self.post(task_id, {"recoveryChoice": self.choice(task_id, "supplement"), "feedback": note})
                    response.send_error_json.assert_not_called()
                    captured = []

                    def capture_only(*args, **kwargs):
                        captured.append(args[2] if mode == "fast" else args[1])
                        raise RuntimeError("fixture prompt captured; no model executed")

                    runner = "run_app_server_structured" if mode == "fast" else "run_implementation"
                    with mock.patch.object(server, "recheck_execution_blockers", return_value=True), \
                            mock.patch.object(server, "resume_rechecked_verification", return_value=False), \
                            mock.patch.object(server, runner, side_effect=capture_only):
                        with self.assertRaisesRegex((RuntimeError, server.PartialWorkflowError), "fixture prompt captured"):
                            self.launch.call_args.args[2]()
                    self.assertEqual(len(captured), 1)
                    self.assertIn(tail, captured[0], "A valid original user constraint was truncated after adding the choice instruction")
                    self.assertIn(note, captured[0])
                    self.assertEqual(server.TASKS[task_id]["userInputHistory"][-1]["note"], note)
                    notes = [item["note"] for item in server.blocker_recovery.latest_user_inputs(server.TASKS[task_id])]
                    self.assertNotIn(server.TASKS[task_id]["execution"]["lastRecoveryChoice"]["instruction"], notes,
                                     "A generated instruction must not return as a legacy user statement")
                    self.assertFalse(server.TASKS[task_id]["verification"]["approved"])

    def test_ordinary_legacy_feedback_remains_a_user_input(self):
        task_id = self.seed()
        task = server.TASKS[task_id]
        task["execution"].update({
            "feedback": "旧版真实用户备注：库存照常扣除。",
            "lastRecoveryChoice": {"instruction": "另一条系统处理说明"},
        })
        inputs = server.blocker_recovery.latest_user_inputs(task)
        self.assertEqual(len(inputs), 1)
        self.assertEqual(inputs[0]["note"], "旧版真实用户备注：库存照常扣除。")
        self.assertEqual(inputs[0]["role"], "user")

    def test_real_user_history_equal_to_a_generated_instruction_is_still_preserved(self):
        task_id = self.seed()
        task = server.TASKS[task_id]
        text = "这段文本由用户实际再次输入。"
        task["execution"].update({"feedback": text, "lastRecoveryChoice": {"instruction": text}})
        original = server.blocker_recovery.record_user_input(
            task, source="execution", note=text, created_at="2026-10-27T14:00:00+08:00",
        )
        inputs = server.blocker_recovery.latest_user_inputs(task)
        self.assertEqual(len(inputs), 1)
        self.assertEqual(inputs[0]["note"], text)
        self.assertEqual(inputs[0]["id"], original["id"])
        self.assertEqual(inputs[0]["time"], original["time"])

    def test_older_audited_choice_instruction_is_not_reintroduced_as_user_feedback(self):
        task_id = self.seed()
        task = server.TASKS[task_id]
        old_instruction = "旧恢复选择的系统处理说明"
        task["execution"].update({
            "feedback": old_instruction,
            "lastRecoveryChoice": {"instruction": "新恢复选择的系统处理说明"},
            "recoveryChoiceHistory": [{"instruction": old_instruction}],
        })
        server.blocker_recovery.record_user_input(
            task, source="execution", note="当时的真实用户补充", answers={"recovery_choice": "补充资料或说明后继续"},
        )
        inputs = server.blocker_recovery.latest_user_inputs(task)
        self.assertEqual([item["note"] for item in inputs], ["当时的真实用户补充"])
        self.assertEqual(inputs[0]["answers"], {"recovery_choice": "补充资料或说明后继续"})


if __name__ == "__main__":
    unittest.main()
