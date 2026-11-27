import copy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import director_execution
import recheck_evidence
import server
import task_rules
from director_store import DirectorStore
from task_manager import Manager
from test_recheck_evidence_partition import approved_task
from test_task_manager import MAPPING, result


class DirectorReceiptRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.task = approved_task([{"check_id": "D3-CHECK-REVIEW", "scope": "review scope", "phase": "implementation"}])
        self.task_id = self.task["id"]
        self.task.update(stage="execute", worktree={"path": str(Path(__file__).parent), "status": "ready"},
                         verification={"approved": False, "note": "real device still pending"})
        self.task["userInputHistory"] = []
        self.status = {"head": "base", "digest": "code", "entries": []}
        self.queued = []
        self.recheck = mock.Mock(return_value=False)
        self.review_gate = mock.Mock()
        patch = mock.patch.multiple(server, TASKS={self.task_id: self.task}, save_task_locked=mock.Mock(),
                                    task_plan_blocking_issues=mock.Mock(return_value=[]), CANCEL_REQUESTED=set(),
                                    git_status=mock.Mock(return_value=self.status), launch_job=self.queue,
                                    recheck_execution_blockers=self.recheck, resume_rechecked_verification=self.review_gate)
        patch.start()
        self.addCleanup(patch.stop)
        self.basis = server.execution_recheck_context(self.task, self.status)
        self.binding = task_rules.check_binding(self.task, "D3-CHECK-REVIEW", "review scope")
        self.command = "for file in a b; do\n  cat \"$file\"\ndone"
        self.run = {"sessionSlot": "blockerRecheck", "finishedAt": "now", "runId": "first", "toolCompletions": 1,
                    "commandExecutions": [{"command": self.command, "exitCode": 0}]}
        self.raw = {"can_continue": True, "rule_contract_digest": self.binding["rule_contract_digest"],
                    "checks": [{"id": "gap", "status": "resolved"}, {"id": "device", "status": "pending_verification"}],
                    "verification": [{"check_id": "D3-CHECK-REVIEW", "scope": "review scope", "status": "passed",
                                      "command": "cat a b", "evidence": "Observed a and b"}]}
        self.accepted = copy.deepcopy(self.raw)
        self.accepted.update(can_continue=False)
        self.accepted["checks"][0]["status"] = "open"
        self.record = {"status": "complete", "baseline": self.basis, "run": self.run,
                       "reportedResult": self.raw, "result": self.accepted, "verificationAdoptionDiagnostics":
                       recheck_evidence.partition_updates(self.task, self.raw, self.run)["diagnostics"]}
        self.row = {"route": "blocking", "status": "passed", "reason_category": "stale_evidence",
                    "binding": self.binding, "scope": "review scope", "check_id": "D3-CHECK-REVIEW",
                    "recovery_issue_id": "gap"}
        self.task["execution"] = {"status": "needs_attention", "phase": "implementation",
                                  "error": "实施阻塞", "result": {"issues": [{"id": "device", "status": "actionable"}]},
                                  "recovery": {"issues": copy.deepcopy(self.accepted["checks"])},
                                  "checkResults": {"basis": self.basis.copy(), "items": [self.row]},
                                  "blockerRecheck": self.record,
                                  "automaticRecovery": {"enabled": True, "status": "waiting_for_change",
                                                        "generation": "original", "stopReason": "external_input"}}

    def queue(self, task_id, job, callback):
        self.assertEqual((task_id, job), (self.task_id, "execution"))
        self.task.update(activeJob=job, jobState="queued")
        self.queued.append(callback)

    def step(self, authorized=lambda: True):
        return director_execution._step(server, copy.deepcopy(self.task), authorized)

    def wait_again(self):
        self.task.update(activeJob=None, jobState="idle")
        self.task["execution"]["automaticRecovery"]["status"] = "waiting_for_change"
        self.run["runId"] = "a completely new run"

    def test_real_receipt_shape_retries_readonly_and_never_promotes_a_rephrased_command(self):
        retained = copy.deepcopy((self.record, self.row, self.task["verification"]))
        self.assertEqual(self.step()[0], "running")
        execution = self.task["execution"]
        self.assertTrue(execution["automaticRecovery"]["readOnlyVerification"])
        self.assertTrue(execution["recheckBlockers"] and execution["forceBlockerRecheck"])
        self.queued[0]()
        prompt = self.recheck.call_args.args[1]
        self.assertIn("原样复制", prompt)
        self.assertIn("D3-CHECK-REVIEW", prompt)
        self.review_gate.assert_not_called()
        server.run_automatic_execution_recovery(self.task_id)
        self.assertEqual((self.record, self.row, self.task["verification"]), retained)
        self.assertEqual(self.task["userInputHistory"], [])
        self.wait_again()
        state, reason = self.step()
        self.assertEqual(state, "blocked")
        self.assertIn("D3-CHECK-REVIEW", reason)
        self.assertIn("成功回执", reason)
        self.assertEqual(len(self.queued), 1)

    def test_exact_current_command_hands_off_to_existing_review_gate(self):
        self.recheck.return_value = True
        self.step()
        self.queued[0]()
        corrected = copy.deepcopy(self.raw)
        corrected["verification"][0]["command"] = self.command
        self.assertEqual(recheck_evidence.partition_updates(self.task, corrected, self.run)["diagnostics"][0]["code"],
                         "current_implementation_result")
        self.review_gate.assert_called_once_with(self.task_id)
        self.assertFalse(self.task["verification"]["approved"])

    def test_current_binding_current_ledger_and_isolated_receipt_disagreement_are_required(self):
        for target, change in [
            (self.raw["checks"][1], {"status": "open"}),
            (self.accepted["checks"][1], {"status": "actionable"}),
            (self.row, {"binding": None}), (self.row, {"scope": "different scope"}),
            (self.row, {"status": "failed"}), (self.row, {"reason_category": "failed"}),
            (self.task["execution"], {"review": {"verdict": "needs_fix"}}),
            (self.task["execution"]["result"], {"issues": [{"id": "business", "status": "open"}]}),
            (self.task["execution"]["checkResults"]["basis"], {"plan_digest": "new basis"}),
            (self.raw["verification"][0], {"evidence": ""}), (self.raw, {"rule_contract_digest": "old"}),
            (self.raw["verification"][0], {"command": self.command}),
            (self.record["verificationAdoptionDiagnostics"][0], {"code": "nonzero_exit"}),
            (self.record, {"verificationAdoptionDiagnostics": [*self.record["verificationAdoptionDiagnostics"],
                                                               {"disposition": "preserved_unverified_failure"}]})]:
            with self.subTest(change=change), mock.patch.dict(target, change):
                self.assertEqual(self.step()[0], "blocked")
                self.assertFalse(self.queued)

    def test_stop_cancel_and_queued_generation_or_input_changes_do_not_start_a_model(self):
        automatic = self.task["execution"]["automaticRecovery"]
        for change in [{"status": "paused"}, {"enabled": False}, {"stopReason": "user_stop"}]:
            with self.subTest(change=change), mock.patch.dict(automatic, change):
                self.assertEqual(self.step()[0], "blocked")
        server.CANCEL_REQUESTED.add(self.task_id)
        self.assertEqual(self.step()[0], "blocked")
        server.CANCEL_REQUESTED.clear()
        self.step()
        state = self.task["execution"]["automaticRecovery"]
        with mock.patch.dict(state, {"generation": "superseded"}):
            self.queued[0]()
        with mock.patch.dict(self.status, {"digest": "changed while queued"}):
            self.queued[0]()
        self.assertEqual(state["status"], "waiting_for_change")
        self.assertFalse(self.task["execution"]["directorReceiptRetry"]["attempted"])
        self.task["userInputHistory"].append({"role": "user", "note": "new real input"})
        self.queued[0]()
        self.task["userInputHistory"].clear()
        server.CANCEL_REQUESTED.add(self.task_id)
        self.queued[0]()
        self.recheck.assert_not_called()

    def test_dispatched_worker_runs_after_real_scheduler_lease_finishes_and_director_pauses(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "settings.json").write_text('{"enabled":true}')
            catalog = Manager(root).connect_source("sample", result([
                {"key": "a", "title": "Check implementation", "version": "2.2.0", "owner": "A"}]), MAPPING, {})
            requirement = catalog["requirements"][0]["id"]
            store = DirectorStore(root)
            store.configure("sample", "2.2.0", enabled=True)
            store.select("sample", "2.2.0", requirement, True)
            claim = store.claim("sample", "2.2.0", requirement)
            lease = ("sample", "2.2.0", requirement, claim["token"])
            self.assertTrue(store.still_authorized(*lease))
            self.assertEqual(self.step(lambda: store.still_authorized(*lease))[0], "running")
            self.assertTrue(store.finish(*lease, "running", task_id=claim["taskId"]))
            store.configure("sample", "2.2.0", enabled=False)
            self.assertFalse(store.still_authorized(*lease))
            self.queued[0]()
            self.recheck.assert_called_once()
            server.run_automatic_execution_recovery(self.task_id)
            self.assertEqual(self.task["execution"]["automaticRecovery"]["status"], "waiting_for_change")

    def test_declined_queue_keeps_original_budget_and_actual_inputs_rearm_one_attempt(self):
        with mock.patch.object(server, "launch_job", side_effect=server.WorkflowError("queue stopped")):
            with self.assertRaises(server.WorkflowError):
                self.step()
        self.assertNotIn("directorReceiptRetry", self.task["execution"])
        self.assertEqual(self.step()[0], "running")
        self.queued[-1]()
        self.wait_again()
        self.assertEqual(self.step()[0], "blocked")
        self.task["userInputHistory"].append({"role": "user", "note": "new evidence"})
        self.assertEqual(self.step()[0], "running")
        self.queued[-1]()
        self.wait_again()
        self.assertEqual(self.step()[0], "blocked")
        self.status["digest"] = "new checkout"
        self.assertEqual(self.step()[0], "running")
