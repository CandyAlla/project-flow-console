"""First evidence gaps dispatch to their approved producers and resume delivery."""
import copy
import subprocess
import unittest
from unittest import mock

import test_required_review_handoff as fixtures


server = fixtures.server


class FirstLocalEvidenceTests(unittest.TestCase):
    setUp = fixtures.RequiredReviewHandoffTests.setUp
    tearDown = fixtures.RequiredReviewHandoffTests.tearDown
    seed_execution_task = fixtures.RequiredReviewHandoffTests.seed_execution_task
    quick_result = fixtures.RequiredReviewHandoffTests.quick_result
    seed_gap = fixtures.RequiredReviewHandoffTests.seed_gap

    def run_candidate(self, *, with_receipt):
        task_id, digest, scope = self.seed_gap(executor="local_check", scope="candidate source")
        task = server.TASKS[task_id]
        execution = task["execution"]
        server.arm_automatic_recovery(execution, "", continuous=True)
        task.update(activeJob="execution", jobState="running")
        execution["flowMode"] = "standard"
        requests = []

        def inspect(identity, operation, command, cwd, output, slot, **kwargs):
            self.assertEqual((identity, slot), (task_id, "blockerRecheck"))
            self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
            self.assertIn("本轮派给你的本地取证项", command[-1])
            classification = execution["blockerRecheck"]
            dispatched, = classification["dispatch"]["issues"]
            self.assertEqual(dispatched["responsibility"], "local_check")
            self.assertEqual(dispatched["check"]["scope"], scope)
            self.assertEqual(dispatched["check"]["check_id"], "source-review")
            requests.append(dispatched)
            actual = subprocess.run(["cat", "feature.cs"], cwd=cwd, check=True, capture_output=True, text=True)
            run = {"sessionSlot": slot, "finishedAt": server.now_iso(), "runId": "local-run",
                   "toolCompletions": 1, "commandExecutions": [{"command": "cat feature.cs", "exitCode": actual.returncode}]}
            classification["run"] = run
            return {"can_continue": True, "summary": "已读取本次源码", "rule_contract_digest": digest,
                    "verification": [{"check_id": "source-review", "scope": scope, "check": "源码核实",
                                      "status": "passed", "command": "cat feature.cs" if with_receipt else "cat other.cs",
                                      "evidence": actual.stdout, "result": "已核实 Feature 类", "supersedes": []}],
                    "checks": [{"id": dispatched["issueId"], "status": "resolved", "finding": "已核实源码",
                                "evidence": [actual.stdout], "next_action": "继续独立 Review"}]}, None

        review = {"verdict": "pass", "summary": "已审查当前源码", "findings": [],
                  "verification_gaps": [], "rule_contract_digest": digest}
        with mock.patch.object(server, "run_codex_structured", side_effect=inspect), \
             mock.patch.object(server, "run_implementation", side_effect=AssertionError("Unexpected implementation")), \
             mock.patch.object(server, "run_review", return_value=review) as reviewer:
            server.run_automatic_execution_recovery(task_id)
        self.assertEqual(len(requests), 1)
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        return task, reviewer.call_count

    def test_receipt_on_current_candidate_resumes_directly_to_review(self):
        task, reviews = self.run_candidate(with_receipt=True)
        self.assertEqual((task["stage"], reviews), ("verify", 1))
        record, = task["execution"]["result"]["verification"]
        self.assertEqual(record["verification_context"]["run_id"], "local-run")
        self.assertEqual(record["scope"], "candidate source")

    def test_other_command_receipt_keeps_check_open(self):
        task, reviews = self.run_candidate(with_receipt=False)
        self.assertEqual((task["stage"], reviews), ("execute", 0))
        execution = task["execution"]
        self.assertEqual(execution["automaticRecovery"]["status"], "waiting_for_change")
        self.assertEqual(execution["result"]["verification"][0]["status"], "skipped")
        record, = [r for r in execution["blockerHandoffs"] if r["checkId"] == "source-review"]
        self.assertIsNone(record["evidenceReadyAt"])
        self.assertIsNone(record["resumedAt"])

    def test_a_prior_dispatch_only_covers_its_candidate_and_full_scope(self):
        task_id, _, scope = self.seed_gap(executor="local_check", scope="candidate source")
        execution = server.TASKS[task_id]["execution"]
        basis = execution["checkResults"]["basis"]
        assigned = {"responsibility": "local_check", "check": {"check_id": "source-review", "scope": "previous scope"}}
        execution["blockerRecheck"] = {"status": "complete", "baseline": copy.deepcopy(basis),
                                       "dispatch": {"issues": [assigned]}}
        def pending():
            return [row["scope"] for row in server.blocker_recovery.new_local_evidence_gaps(execution, basis)]
        self.assertEqual(pending(), [scope])
        assigned["check"]["scope"] = scope
        self.assertEqual(pending(), [])
        execution["blockerRecheck"]["baseline"]["code_digest"] = "older-candidate"
        self.assertEqual(pending(), [scope])

    def test_first_round_collects_review_and_local_evidence_then_completes(self):
        task_id, _, scope = self.seed_gap()
        task = server.TASKS[task_id]
        contract = task.pop("ruleContract")
        independent, = contract["checks"]
        local = {**independent, "scope": "candidate class declaration", "executor": "local_check",
                 "pass_criteria": "The candidate source declares Feature"}
        server.task_rules.update_from_discussion(task, {"rule_contract": {
            "rules": contract["rules"], "checks": [independent, local]}}, "proposal")
        server.task_rules.confirm(task, "approved")
        digest = server.task_rules.current_digest(task)
        task["plan"]["ruleContractDigest"] = digest
        execution = task["execution"]
        result = execution["result"]
        result["rule_contract_digest"] = digest
        self.assertTrue(server.hold_incomplete_execution(task, result, server.worktree_change_snapshot(self.repo), [], False))
        server.arm_automatic_recovery(execution, continuous=True)
        task.update(activeJob="execution", jobState="running")
        calls = []

        def produce(identity, operation, command, cwd, _output, slot, **kwargs):
            self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
            calls.append(slot)
            receipt = {"runId": "run-" + str(len(calls)), "sessionSlot": slot, "toolCompletions": 1,
                       "finishedAt": server.now_iso()}
            if slot == "review":
                execution["lastCodexRun"] = receipt
                report = {"verdict": "pass", "summary": "Checked source", "findings": [],
                          "verification_gaps": [], "rule_contract_digest": digest}
                if calls.count("review") == 1:
                    self.assertIn(scope, command[-1])
                    report["check_reviews"] = [{"check_id": independent["check_id"], "scope": scope,
                        "status": "passed", "result": "Inspected Feature", "evidence_refs": ["feature.cs:1"]}]
                return report, "independent-review"
            self.assertEqual(slot, "blockerRecheck")
            request = execution["blockerRecheck"]
            self.assertIn("本轮派给你的本地取证项", command[-1])
            content = subprocess.check_output(["cat", "feature.cs"], cwd=cwd, text=True)
            request["run"] = {**receipt, "commandExecutions": [{"command": "cat feature.cs", "exitCode": 0}]}
            return {"can_continue": True, "summary": "Checked current candidate", "rule_contract_digest": digest,
                    "verification": [{"check_id": local["check_id"], "scope": local["scope"], "check": "Feature",
                        "status": "passed", "command": "cat feature.cs", "evidence": content, "result": content,
                        "supersedes": []}],
                    "checks": [{**copy.deepcopy(issue), "status": "resolved", "evidence": [content],
                        "next_action": "继续交付"} for issue in request["blockers"]]}, "local-worker"

        with mock.patch.object(server, "run_codex_structured", side_effect=produce), \
                mock.patch.object(server, "run_implementation", side_effect=AssertionError("Unexpected implementation")):
            server.run_automatic_execution_recovery(task_id)
        # The local prerequisite must finish before the independent evidence
        # request. The final code review is a separate obligation.
        self.assertEqual(calls, ["blockerRecheck", "review", "review"])
        rows = {row["scope"]: row for row in execution["result"]["verification"]}
        self.assertEqual(rows[scope]["verification_context"]["run_id"], "run-2")
        self.assertEqual(rows[local["scope"]]["verification_context"]["run_id"], "run-1")
        handoffs = {r["scope"]: r for r in execution["blockerHandoffs"] if r["checkId"] == "source-review"}
        for expected_scope, producer, next_phase in ((scope, "independent_reviewer", "review"),
                                                     (local["scope"], "local_check", "review")):
            record = handoffs[expected_scope]
            self.assertEqual((task_id, producer, next_phase), (record["taskId"], record["producer"], record["resumePhase"]))
            times = [record[key] for key in ("detectedAt", "dispatchedAt", "evidenceReadyAt", "resumedAt")]
            self.assertTrue(all(times))
            self.assertEqual(sorted(times), times)
            self.assertEqual(record["codeDigest"], execution["checkResults"]["basis"]["code_digest"])
        self.assertEqual(task["stage"], "verify")
        self.assertFalse(task["verification"]["approved"])
