"""Real workers/gates; only external model calls are replaced in isolated Git."""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_automatic_recovery as automatic
import test_controller as controller

server = controller.server


class ProgressiveRecoveryFlowTests(unittest.TestCase):
    setUp = automatic.AutomaticRecoveryTests.setUp
    tearDown = automatic.AutomaticRecoveryTests.tearDown

    def seed(self):
        task_id = controller.ControllerTests.seed_execution_task(self)
        task = server.TASKS[task_id]
        proposal = {"rules": [{"id": "business", "statement": "Both paths must work", "applies_to": ["all"],
                    "excludes": [], "expected_behavior": "a and b each return true", "source": "approved task"}],
                    "checks": [{"check_id": name, "scope": name + " path", "rule_ids": ["business"],
                                "phase": "implementation", "required": True, "pass_criteria": "returns true",
                                "input_dependencies": {"paths": [name + ".cs"], "complete": True}}
                               for name in ("a", "b")]}
        server.task_rules.update_from_discussion(task, {"rule_contract": proposal}, "proposed")
        server.task_rules.confirm(task, "approved")
        task["plan"]["ruleContractDigest"] = server.task_rules.current_digest(task)
        for name in ("a", "b"):
            (self.repo / (name + ".cs")).write_text("return false;\n")
        task["execution"]["taskChangedFiles"] = ["a.cs", "b.cs"]
        task["execution"]["taskChangedFileFingerprints"] = server.worktree_change_snapshot(self.repo)
        result = self.payload(task_id, ())
        result["verification"] = [self.check(name, "failed") for name in ("a", "b")]
        result = server.merge_acceptance_fix_result({}, result, context=server.execution_verification_context(self.repo, task_id))
        task["execution"].update(status="needs_attention", phase="implementation", result=result,
                                  flowMode="standard", mode="standard", taskMixedChangedFiles=[])
        server.hold_incomplete_execution(task, result, server.worktree_change_snapshot(self.repo), [], False)
        server.arm_automatic_recovery(task["execution"])
        return task_id

    def check(self, name, status):
        return {"check_id": name, "scope": name + " path", "check": name + " behavior", "status": status,
                "command": "inspect " + name + ".cs", "result": status,
                "evidence": "actual fixture result for " + name + ": " + status}

    def payload(self, task_id, passed):
        result = controller.ControllerTests.quick_result(self)
        result.update(outcome="completed" if len(passed) == 2 else "partial", blockers=[], issues=[],
                      rule_contract_digest=server.task_rules.current_digest(server.TASKS[task_id]),
                      changed_files=[name + ".cs" for name in passed],
                      verification=[self.check(name, "passed") for name in passed])
        return result

    def test_two_actual_repairs_finish_without_repeated_read_only_classification(self):
        task_id = self.seed()
        calls = []
        def implement(*args, **kwargs):
            name = ("a", "b")[len(calls)]
            calls.append(name)
            (self.repo / (name + ".cs")).write_text("return true;\n")
            return self.payload(task_id, calls), None
        with mock.patch.object(server, "run_implementation", side_effect=implement), \
                mock.patch.object(server, "run_codex_structured") as classify, \
                mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": [],
                    "rule_contract_digest": server.task_rules.current_digest(server.TASKS[task_id])}) as review:
            server.run_automatic_execution_recovery(task_id)
        task = server.get_task_copy(task_id)
        self.assertEqual(calls, ["a", "b"])
        classify.assert_not_called()
        review.assert_called_once()
        self.assertEqual((task["stage"], task["execution"]["status"]), ("verify", "complete"))
        self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], 2)
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        history = task["execution"]["result"].get("verification_history") or []
        self.assertTrue(any(row.get("item", {}).get("status") == "failed" for row in history))

    def test_no_progress_and_external_gap_stop_without_losing_failures(self):
        task_id = self.seed()
        def classify(*args, **kwargs):
            blockers = server.TASKS[task_id]["execution"]["blockerRecheck"]["blockers"]
            return {"can_continue": False, "summary": "needs external fixture", "checks": [
                {"id": item["id"], "status": "open", "finding": item["finding"], "evidence": ["fixture unavailable"],
                 "next_action": "provide the unavailable fixture"} for item in blockers],
                "rule_contract_digest": server.task_rules.current_digest(server.TASKS[task_id])}, None
        with mock.patch.object(server, "run_implementation", return_value=(self.payload(task_id, ()), None)) as implement, \
                mock.patch.object(server, "run_codex_structured", side_effect=classify), \
                mock.patch.object(server, "run_review") as review:
            server.run_automatic_execution_recovery(task_id)
        implement.assert_called_once()
        review.assert_not_called()
        task = server.get_task_copy(task_id)
        self.assertEqual(task["execution"]["automaticRecovery"]["status"], "waiting_for_change")
        self.assertEqual(sum(row["status"] == "failed" for row in task["execution"]["result"]["verification"]), 2)
        self.assertFalse(task["verification"]["approved"])
        with mock.patch.object(server, "run_implementation") as repeated:
            server.run_automatic_execution_recovery(task_id)
            repeated.assert_not_called()

    def test_refreshed_check_evidence_closes_legacy_aliases_and_hands_off_without_reimplementation(self):
        task_id = self.seed()
        task = server.TASKS[task_id]
        result = server.merge_acceptance_fix_result(task["execution"]["result"], self.payload(task_id, ("a", "b")),
                        context=server.execution_verification_context(self.repo, task_id))
        task["execution"]["result"] = result
        for row in result["verification"]:
            row["verification_context"]["dependency_revision"] = "old-source"
        server.hold_incomplete_execution(task, result, server.worktree_change_snapshot(self.repo), [], False)
        self.assertTrue(any("检查证据尚未满足要求" in message for message in task["execution"]["completionBlockers"]))
        task["execution"]["result"] = server.merge_acceptance_fix_result(result, self.payload(task_id, ("a", "b")),
                        context=server.execution_verification_context(self.repo, task_id))
        def classify(*args, **kwargs):
            originals = server.TASKS[task_id]["execution"]["blockerRecheck"]["blockers"]
            return {"can_continue": True, "summary": "all current records checked", "checks": [
                {"id": item["id"], "status": "resolved", "finding": item["finding"],
                 "evidence": ["current check ledger has complete evidence"], "next_action": "continue independent Review"}
                for item in originals], "rule_contract_digest": server.task_rules.current_digest(task)}, None
        with mock.patch.object(server, "run_implementation") as implement, \
                mock.patch.object(server, "run_codex_structured", side_effect=classify), \
                mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": [],
                    "rule_contract_digest": server.task_rules.current_digest(task)}) as review:
            server.run_automatic_execution_recovery(task_id)
        implement.assert_not_called()
        review.assert_called_once()
        latest = server.get_task_copy(task_id)
        self.assertEqual(latest["stage"], "verify")
        self.assertFalse(latest["verification"]["approved"])


if __name__ == "__main__":
    unittest.main()
