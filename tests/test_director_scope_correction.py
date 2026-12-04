import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import codex_output
import director_execution
import director_scope_correction as director
import execution_continuation
import task_rules
from test_check_scope_correction import fixture, server


class ImmediateScopeCorrectionTests(unittest.TestCase):
    def setUp(self):
        task, request = fixture()
        self.task, self.request = task, request
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        task["worktree"] = {"path": self.temp.name, "status": "ready"}
        self.context = task["execution"]["blockerRecheck"]["baseline"]
        self.context["worktree"] = self.temp.name
        self.queue = []

        def launch(task_id, kind, callback):
            self.assertEqual((task_id, kind), (task["id"], "execution"))
            task.update(activeJob=kind, jobState="queued")
            task["execution"]["status"] = "queued"
            self.queue.append(callback)

        def output(task_id, name):
            return Path(self.temp.name, name + ".json")
        self.produce = mock.Mock(side_effect=self.output)
        injected = mock.patch.multiple(server, TASKS={task["id"]: task}, CANCEL_REQUESTED=set(),
                                       save_task_locked=mock.Mock(), task_plan_blocking_issues=mock.Mock(return_value=[]),
                                       git_status=mock.Mock(), execution_recheck_context=mock.Mock(return_value=self.context),
                                       launch_job=launch, run_codex_structured=self.produce, structured_output_path=output)
        injected.start()
        self.addCleanup(injected.stop)

    def output(self, task_id, operation, command, cwd, output, **kw):
        self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
        materials = json.loads(output.with_suffix(".materials.json").read_text())
        self.assertIn(self.request["decision_quote"], materials["approved_plan"])
        self.assertIn(self.request["previous"]["scope"], materials["open_findings"][0]["finding"])
        proposal = {key: self.request[key] for key in ("replacement", "decision_quote", "coverage", "clarification")}
        result = {"outcome": "correction", "detail": "", "proposal": {**proposal, "acceptance": None}}
        schema = json.loads(output.with_suffix(".input-schema.json").read_text())
        return codex_output.parse_structured_output(json.dumps(result), schema)[0], None

    def step(self):
        return director_execution._step(server, copy.deepcopy(self.task), lambda: True)

    def test_first_finding_registers_and_dispatches_without_new_inputs_or_baseline_change(self):
        director.register(server, self.task)
        director.register(server, self.task)
        self.assertEqual(1, len(self.task["events"]))
        self.assertEqual("pending", self.task["execution"]["directorScopeCorrection"]["status"])
        self.assertEqual("running", self.step()[0])
        self.queue.pop()()
        self.assertTrue(self.produce.called)
        execution = self.task["execution"]
        self.assertEqual(execution["directorScopeCorrection"]["status"], "applied")
        record, = execution["blockerHandoffs"]
        self.assertEqual(record["checkId"], "ANCHOR")
        self.assertEqual(record["scope"], self.request["previous"]["scope"])
        self.assertEqual(record["producer"], "scope_correction")
        self.assertEqual(self.task["checkScopeCorrections"][0]["handoffId"], record["dispatchId"])
        self.assertTrue(record["detectedAt"] and record["dispatchedAt"] and record["evidenceReadyAt"])
        self.assertIsNone(record["resumedAt"])
        self.assertFalse(task_rules.check_binding(self.task, "ANCHOR", self.request["previous"]["scope"]))
        self.assertEqual(self.task["checkScopeCorrections"][0]["original_failure"]["status"], "failed")
        self.assertEqual(execution["automaticRecovery"]["status"], "armed")
        self.assertTrue(execution["forceBlockerRecheck"])
        self.assertEqual(self.task["userInputHistory"][0]["note"], "按 PRD 做")
        self.assertTrue(any(row["status"] == "failed" for row in execution["result"]["verification"]))

    def test_unresolved_product_choice_is_shown_and_deduplicated_for_old_waiting_task(self):
        self.produce.side_effect = None
        self.produce.return_value = ({"outcome": "product_decision", "detail": "产品尚未确定：重置后沿用哪个锚点？",
                                      "proposal": None}, None)
        self.assertEqual("running", self.step()[0])
        self.queue.pop()()
        self.task.update(activeJob=None, jobState="idle")
        self.assertEqual(self.step(), ("blocked", "产品尚未确定：重置后沿用哪个锚点？"))
        self.assertFalse(self.queue)
        self.assertNotIn("checkScopeCorrections", self.task)
        row, = self.task["execution"]["blockerHandoffs"]
        self.assertEqual([a["producer"] for a in row["attempts"]], ["scope_correction", "product"])
        self.assertIsNone(row["evidenceReadyAt"])
        audit = director.correction.apply(server, self.task["id"], self.request)
        self.assertEqual(audit["handoffId"], row["attempts"][-1]["id"])
        self.assertEqual(row["evidenceDispatchId"], audit["handoffId"])
        self.assertIsNone(row["resumedAt"])

    def test_approved_pasted_requirement_without_discussion_message_supplies_real_authority(self):
        task = self.task
        body = ("已批准的背景材料。" * 5000) + task.pop("sourceRead")["snapshot"]["body"]
        task["source"] = {"type": "paste", "text": body}
        task["userInputHistory"] = []
        task.update(stage="plan", maxStageIndex=server.STAGE_INDEX["plan"])
        task["plan"].update(approved=False, status="ready")
        with (mock.patch.object(server, "get_task_copy", side_effect=server.get_task_state_copy),
              mock.patch.object(server, "ensure_flow_action_allowed"), mock.patch.object(server, "worktree_preview", return_value="")):
            server.approve_plan(task["id"])
        task["stage"] = "execute"
        self.assertEqual(task["plan"]["approvedSourceTextDigest"], hashlib.sha256(body.encode()).hexdigest())
        self.assertEqual(self.step()[0], "running")
        self.queue.pop()()
        audit = task["checkScopeCorrections"][0]
        self.assertEqual((audit["source_kind"], audit["authority"]["kind"], audit["user_input"]), ("paste", "approved_plan", {}))
        self.assertEqual(audit["authority"]["confirmed_at"], task["ruleContract"]["history"][-1]["confirmed_at"])

    def test_changed_paste_cannot_use_an_old_approval_even_with_valid_quotes(self):
        task = self.task
        body = task.pop("sourceRead")["snapshot"]["body"]
        task["source"] = {"type": "paste", "text": body + "此后另行补充的需求。"}
        task["plan"]["approvedSourceTextDigest"] = self.request["source_digest"]
        self.assertEqual(self.step()[0], "running")
        self.queue.pop()()
        self.assertNotIn("checkScopeCorrections", task)
        self.assertEqual(task["execution"]["directorScopeCorrection"]["status"], "missing_evidence")

    def test_reloaded_legacy_paste_requires_exact_full_saved_plan_source_block(self):
        for shortened in (True, False):
            with self.subTest(shortened=shortened):
                task, _ = fixture()
                task["worktree"] = self.task["worktree"]
                task["execution"]["blockerRecheck"]["baseline"] = self.context
                body = task.pop("sourceRead")["snapshot"]["body"]
                task["plan"]["markdown"] += "\n<requirement>\n其他仍有效的要求。\n" + body + "\n</requirement>"
                task["source"] = {"type": "paste", "text": body if shortened else "其他仍有效的要求。\n" + body}
                saved = Path(self.temp.name, "task.json")
                saved.write_text(json.dumps(task, ensure_ascii=False), encoding="utf-8")
                self.task.clear()
                self.task.update(json.loads(saved.read_text(encoding="utf-8")))
                self.assertNotIn("approvedSourceTextDigest", self.task["plan"])
                self.assertEqual(self.step()[0], "running")
                self.queue.pop()()
                self.assertEqual("checkScopeCorrections" in self.task, not shortened)

    def test_pause_and_late_stale_code_cannot_publish_a_correction(self):
        def stale(*args, **kwargs):
            result = self.output(*args, **kwargs)
            server.execution_recheck_context.return_value = {**self.context, "code_digest": "later"}
            return result
        self.produce.side_effect = stale
        self.assertEqual("running", self.step()[0])
        self.queue.pop()()
        self.assertNotIn("checkScopeCorrections", self.task)
        self.produce.assert_called_once()
        self.task.update(activeJob=None, jobState="idle")
        server.execution_recheck_context.return_value = self.context
        self.task["execution"]["automaticRecovery"]["status"] = "paused"
        self.assertEqual(self.step()[0], "blocked")
        self.assertFalse(self.queue)

    def test_unrelated_failure_cannot_dispatch_and_missing_original_requests_a_receipt(self):
        task = copy.deepcopy(self.task)
        task["execution"]["blockerRecheck"]["result"]["checks"][0]["finding"] = "缓存取高导致真实缺陷"
        self.assertIsNone(director.candidate(task))
        self.task["execution"]["result"]["verification"].pop(0)
        self.assertTrue(director.candidate(self.task)["needs_receipt"])

    def test_correction_precedes_review_both_on_entry_and_when_first_found_by_recheck(self):
        for registered_at_entry in (True, False):
            with self.subTest(registered_at_entry=registered_at_entry):
                task = self.task
                execution = task["execution"]
                execution.pop("directorScopeCorrection", None)
                execution["automaticRecovery"].update(status="armed", checks=0)
                task["activeJob"] = "execution"
                both = {"route": "blocking", "next_step": "independent_review"}
                execution["checkResults"] = {"items": [both] if registered_at_entry else []}
                if registered_at_entry:
                    director.register(server, task)
                def classify(*_):
                    execution["checkResults"]["items"] = [both]
                    director.register(server, task)
                    return False
                with (mock.patch.object(server, "get_task_copy", side_effect=server.get_task_state_copy),
                      mock.patch.object(server, "hold_stalled_review", return_value=False),
                      mock.patch.object(server, "automatic_recovery_fingerprint", return_value="before-correction"),
                      mock.patch.object(server, "prepare_direct_check_recovery", return_value=False),
                      mock.patch.object(server, "recheck_execution_blockers", side_effect=classify) as recheck,
                      mock.patch.object(server, "can_handoff_required_review", return_value=True) as final_review,
                      mock.patch.object(execution_continuation.review_evidence_dispatch, "pending",
                                        side_effect=lambda *_a, **_k: bool(execution["checkResults"]["items"])),
                      mock.patch.object(execution_continuation.review_evidence_dispatch, "run") as collect_review):
                    execution_continuation.run(server, task["id"])
                self.assertEqual(recheck.call_count, 0 if registered_at_entry else 1)
                self.assertEqual(execution["automaticRecovery"]["stopReason"], "approved_check_conflict")
                self.assertEqual(execution["automaticRecovery"]["status"], "waiting_for_change")
                final_review.assert_not_called()
                collect_review.assert_not_called()

    def test_cancelled_or_superseded_worker_cannot_apply_a_late_report_after_queue_release(self):
        def late(*args, **kwargs):
            result = self.output(*args, **kwargs)
            self.task["activeJob"] = None
            self.task["execution"]["automaticRecovery"]["generation"] = "later"
            return result
        self.produce.side_effect = late
        self.assertEqual(self.step()[0], "running")
        self.queue.pop()()
        self.assertNotIn("checkScopeCorrections", self.task)
        self.assertEqual(self.task["execution"]["automaticRecovery"]["generation"], "later")

    def test_named_conflict_with_an_older_failure_dispatches_matching_readonly_receipt_once(self):
        receipt = self.task["execution"]["result"]["verification"][0]["verification_context"].copy()
        receipt["run_id"] = "old-run"
        self.task["execution"]["result"]["verification"][0]["verification_context"] = receipt
        self.assertTrue(director.candidate(self.task)["needs_receipt"])
        with mock.patch.object(server, "recheck_execution_blockers", return_value=False) as recheck:
            self.assertEqual(self.step()[0], "running")
            self.queue.pop()()
            recheck.assert_called_once()
            self.assertIn(self.request["previous"]["scope"], recheck.call_args.args[1])
        self.produce.assert_not_called()
        self.task.update(activeJob=None, jobState="idle")
        self.task["execution"]["blockerRecheck"]["run"]["runId"] = "new-run"
        self.assertEqual(self.step()[0], "blocked")
        receipt["run_id"] = "new-run"
        self.assertEqual(self.step()[0], "running")
        self.queue.pop()()
        self.assertEqual(self.task["execution"]["directorScopeCorrection"]["status"], "applied")

    def test_transient_service_failure_is_retried_without_a_product_question(self):
        self.produce.side_effect = server.ExecutionServiceError("暂时断线", code="disconnected")
        self.assertEqual(self.step()[0], "running")
        self.queue.pop()()
        self.task.update(activeJob=None, jobState="idle")
        self.assertEqual(self.step()[0], "waiting")
        self.assertNotIn("checkScopeCorrections", self.task)
        record = self.task["execution"]["directorScopeCorrection"]
        self.assertEqual(record["status"], "retry_wait")
        with mock.patch.object(server.time, "time", return_value=record["nextRetryAt"] + 1):
            self.produce.side_effect = self.output
            self.assertEqual(self.step()[0], "running")
            self.queue.pop()()
        self.assertEqual(record["status"], "applied")

    def test_restart_restores_only_interrupted_readonly_correction_and_respects_user_pause(self):
        director.register(server, self.task)
        execution = self.task["execution"]
        state = execution["automaticRecovery"]
        record = execution["directorScopeCorrection"]
        record["status"] = "checking"
        state.update(status="paused")
        self.assertFalse(execution_continuation.restore(server, self.task))
        self.assertEqual(state["status"], "paused")
        state["interruptedByShutdown"] = True
        self.assertTrue(execution_continuation.restore(server, self.task))
        self.assertEqual((state["status"], record["status"]), ("waiting_for_change", "pending"))
        with mock.patch.object(server, "execution_job") as implementation:
            self.assertEqual(self.step()[0], "running")
            self.queue.pop()()
            implementation.assert_not_called()
        self.assertEqual(record["status"], "applied")

    def test_later_execute_message_only_carries_forward_unchanged_approval(self):
        task = self.task
        user = task["userInputHistory"][0]
        followup = {**user, "id": "continue", "time": "2026-11-26", "source": "execution", "note": "继续按原方案"}
        task["userInputHistory"].append(followup)
        self.assertEqual(self.step()[0], "running")
        self.queue.pop()()
        audit = task["checkScopeCorrections"][0]
        self.assertEqual(audit["authority"]["kind"], "approved_plan")
        self.assertEqual(audit["user_input"], followup)

    def test_later_execute_message_with_new_product_condition_cannot_use_old_approval(self):
        task = self.task
        user = task["userInputHistory"][0]
        task["userInputHistory"].append({**user, "id": "changed", "time": "2026-11-26", "source": "execution",
                                         "note": "继续按原方案，但是改用缓存高价"})
        self.assertEqual(self.step()[0], "running")
        self.queue.pop()()
        self.assertNotIn("checkScopeCorrections", task)


if __name__ == "__main__":
    unittest.main()
