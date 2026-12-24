"""A lookup may be shared only inside one evaluation of the same evidence."""
import copy
import json
import unittest
from unittest import mock

import blocker_recovery as recovery
import recheck_evidence
import recovery_issue_identity as identity
import task_rules
import test_recheck_fresh_verification as flow
from test_recheck_evidence_partition import approved_task


def receipt_fixture(count):
    pairs = [{"check_id": "check", "scope": f"scope-{i}", "phase": "implementation"}
             for i in range(count)]
    task = approved_task(pairs)
    context = {"worktree": "/fixture", "source_revision": "candidate", "plan_revision": "plan",
               "reuse_context_revision": "unchanged", "approved_plan_revision": "plan",
               "rule_contract_digest": task_rules.current_digest(task)}
    rows, updates, issues, claims = [], [], [], []
    for i, pair in enumerate(pairs):
        issue_id = identity.check_identity("check", pair["scope"])
        issues.append({"id": issue_id, "status": "resolved", "finding": f"issue {i}",
                       "evidence": ["verified"]})
        claims.append({"issueId": issue_id, "claimDigests": [f"claim-{i}"]})
        rows.append({"check_id": "check", "scope": pair["scope"], "source": "reported",
                     "status": "passed", "route": "passed", "record_id": f"record-{i}",
                     "verification_index": i, "recovery_issue_id": issue_id,
                     "binding": {**pair, "required": True}})
        updates.append({"check_id": "check", "scope": pair["scope"], "status": "passed",
                        "command": f"inspect {i}", "evidence": f"observed {i}"})
    task["execution"] = {
        "checkResults": {"items": rows},
        "result": {"verification": [{**row, "verification_context": {**context, "run_id": "batch"}}
                                    for row in updates]}}
    run = {"runId": "batch", "sessionSlot": "blockerRecheck", "finishedAt": "now",
           "toolCompletions": count,
           "commandExecutions": [{"command": row["command"], "exitCode": 0} for row in updates]}
    previous = {"status": "complete", "result": {"checks": issues}, "run": run,
                "reportedResult": {"verification": updates},
                "dispatch": {"issues": claims},
                "dependencyObservation": {"revision": "unchanged", "checks": {}},
                "adoptedVerification": {"checks": [["check", row["scope"]] for row in rows]}}
    return task, issues, previous, {"issues": claims, "changedInputs": []}, context


class RecheckBatchTests(unittest.TestCase):
    def test_multi_scope_receipt_partitioned_once_and_revalidated_on_next_decision(self):
        args = receipt_fixture(22)
        task, issues, previous, _, context = args
        before = copy.deepcopy(args)
        with mock.patch.object(recheck_evidence, "partition_updates", wraps=recheck_evidence.partition_updates) as split, \
             mock.patch.object(recheck_evidence, "command_text", wraps=recheck_evidence.command_text) as parse, \
             mock.patch.object(task_rules, "_load", wraps=task_rules._load) as load:
            result = recovery.reusable_recheck_issues(*args)
        self.assertEqual(set(result), {issue["id"] for issue in issues})
        self.assertEqual((split.call_count, parse.call_count, load.call_count), (1, 44, 1))
        self.assertEqual(before, args)
        # Same command, earlier/later failures and other scopes cannot be discarded.
        run = previous["run"]
        run["commandExecutions"].insert(0, {"command": "inspect 5", "exitCode": 3})
        task["execution"]["result"]["verification"][3]["evidence"] = "not in original receipt"
        second = recovery.reusable_recheck_issues(*args)
        self.assertEqual(set(result) - set(second), {issues[3]["id"], issues[5]["id"]})
        context["source_revision"] = "changed"
        self.assertEqual(recovery.reusable_recheck_issues(*args), {})

    def test_supplement_cannot_borrow_parent_success_or_merge_same_command(self):
        task, _, report, _, _ = receipt_fixture(3)
        updates = report["reportedResult"]["verification"]
        run = report["run"]
        run["reportRecovery"] = {"status": "validated", "kind": "reportSupplement",
            "originalVerification": updates[:1], "addedVerification": updates[1:],
            "run": {"runId": "supplement", "sessionSlot": "reportSupplement",
                    "finishedAt": "later", "toolCompletions": 2,
                    "commandExecutions": [{"command": "inspect 1", "exitCode": 1},
                                          {"command": "inspect 1", "exitCode": 0}]}}
        result = recheck_evidence.partition_updates(task, report["reportedResult"], run)
        self.assertEqual(result["verified"], updates[:1])
        self.assertEqual([d["code"] for d in result["diagnostics"]],
                         ["current_implementation_result", "nonzero_exit", "missing_current_receipt"])
        task["plan"]["ruleContractDigest"] = "different"
        self.assertFalse(recheck_evidence.partition_updates(task, report["reportedResult"], run)["verified"])

    def test_recheck_dispatch_indexes_current_ledger_once_and_keeps_duplicates_distinct(self):
        task, issues, _, _, context = receipt_fixture(23)
        execution = task["execution"]
        execution["completionBlockers"] = issues
        execution["result"]["issues"] = [{**issue, "status": "open"} for issue in issues]
        before = copy.deepcopy(task)
        with mock.patch.object(identity, "annotate_rows", wraps=identity.annotate_rows) as annotate:
            dispatch = recovery.recheck_dispatch(task, context, "", issues, {},
                force_requested=False, rejected_checks=[], invalid_previous_report=False)
        annotate.assert_called_once()
        self.assertEqual([i["check"]["scope"] for i in dispatch["issues"]], [f"scope-{i}" for i in range(23)])
        self.assertTrue(all(len(i["claimDigests"]) == 2 for i in dispatch["issues"]))
        self.assertEqual(before, task)

    def test_prompt_only_links_assigned_exact_scopes_and_does_not_copy_private_output(self):
        def issue(key, scope):
            return {"issueId": key, "check": {"check_id": "same", "scope": scope}, "reasons": []}
        dispatch = {"issues": [issue("one", "A"), issue("two", "A"),
                               {"issueId": "rejected-id", "reasons": ["rejected_report_finding"]}],
                    "reusedIssues": [issue("retained", "A ")]}
        execution = {"result": {"verification_history": [
            {"item": {"check_id": "same", "scope": scope, "status": status, "command": "private command"}}
            for scope, status in [("A ", "failed"), ("A", "failed"), ("A", "passed"), ("A", "failed")]]},
            "recheckDiagnostics": {"status": "rejected", "kind": "material_changed", "summary": "private error"}}
        before = copy.deepcopy((execution, dispatch))
        text = recovery.recheck_batch_prompt(execution, dispatch)
        groups = json.loads(next(line for line in text.splitlines() if line.startswith("[{")))
        self.assertEqual(groups, [{"check_id": "same", "scope": "A", "issue_ids": ["one", "two"],
                                   "historical_failures": [1, 3]}])
        self.assertIn("原材料变化", text)
        self.assertIn("rejected-id", text)
        self.assertNotIn("private", text)
        self.assertNotIn("retained", text)
        self.assertEqual(before, (execution, dispatch))
        execution["recheckDiagnostics"]["status"] = "superseded"
        self.assertNotIn("拒收", recovery.recheck_batch_prompt(execution, dispatch))


class RecheckBatchFlowTests(unittest.TestCase):
    setUp = flow.RecheckFreshVerificationTests.setUp
    seed = flow.RecheckFreshVerificationTests.seed

    def test_read_only_dispatch_keeps_rejected_failure_and_original_evidence_together(self):
        server = flow.server
        task_id = self.seed()
        task = server.TASKS[task_id]
        execution = task["execution"]
        old_result = copy.deepcopy(execution["result"])
        rejected = {"verification": [{**self.fixture.check("a", "failed"), "result": "Restart fails"}]}
        execution["recheckDiagnostics"] = server.recheck_rejections.diagnostic(
            rejected, kind="source_changed", message="private diagnostic", baseline={}, current_basis={},
            run={}, at="old", blockers=[])

        def respond(_task, _stage, command, _root, _output, slot, **_kwargs):
            self.assertEqual(slot, "blockerRecheck")
            self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
            prompt = command[-1]
            self.assertIn("候选代码变化", prompt)
            self.assertIn('"rejected_ids": ["rejected-check-', prompt)
            self.assertIn("当天与次日", prompt)
            self.assertIn("Restart fails", prompt)
            self.assertIn("actual fixture result for a: failed", prompt)
            self.assertNotIn("private diagnostic", prompt)
            assigned = execution["blockerRecheck"]["modelBlockers"]
            self.assertTrue(any(i["id"].startswith("rejected-check-") for i in assigned))
            return {"can_continue": False, "summary": "still blocked",
                    "rule_contract_digest": task["plan"]["ruleContractDigest"],
                    "checks": [{**item, "status": "open", "next_action": "Verify the original scenario"}
                               for item in assigned]}, None
        with mock.patch.object(server, "run_codex_structured", side_effect=respond) as runner:
            self.assertFalse(server.recheck_execution_blockers(task_id, ""))
        runner.assert_called_once()
        self.assertEqual(execution["result"], old_result)
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
