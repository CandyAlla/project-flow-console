"""Repair maintenance observations preserve real ownership and failed evidence."""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_controller as controller
import test_commit_business_repair as repair_flow
from test_baseline_log_flow import BaselineLogFlowTests


server = controller.server
observer = server.commit_check_recheck


class CommitRepairMaintenanceScopeTests(unittest.TestCase):
    setUp = controller.ControllerTests.setUp
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task
    quick_result = controller.ControllerTests.quick_result
    write = BaselineLogFlowTests.write
    log_text = staticmethod(BaselineLogFlowTests.log_text)
    seed_log_baseline = BaselineLogFlowTests.seed_log_baseline
    failed_log_result = BaselineLogFlowTests.failed_log_result
    old_log = BaselineLogFlowTests.old_log
    own_log = BaselineLogFlowTests.own_log
    code_path = BaselineLogFlowTests.code_path
    scanner_path = BaselineLogFlowTests.scanner_path
    repair_path = "Assets/Repair.cs"

    def context(self):
        return server.execution_recheck_context(self.task, server.git_status(self.repo))

    def ready(self):
        task_id = self.seed_log_baseline()
        self.task = server.TASKS[task_id]
        contract = {"rules": [{"id": "AD-01", "statement": "Current advertising behavior",
                               "applies_to": ["Feature"], "excludes": [], "expected_behavior": "approved experiment",
                               "source": "fixture requirement"}],
                    "checks": [{"check_id": "AD-CHECK", "scope": "current experiment", "required": True,
                                "phase": "implementation", "rule_ids": ["AD-01"], "pass_criteria": "assertions pass"}]}
        server.task_rules.update_from_discussion(self.task, {"rule_contract": contract}, "fixture-time")
        server.task_rules.confirm(self.task, "fixture-time")
        digest = server.task_rules.current_digest(self.task)
        self.task["plan"]["ruleContractDigest"] = digest
        self.write(self.code_path, "class Feature { public bool Enabled => true; /* approved merge */ }\n")
        controller.run(["git", "add", "-A"], self.repo)
        controller.run(["git", "commit", "-m", "merged historical implementation"], self.repo)
        origin = {"runId": "failed-recheck", "status": "needs_attention",
                  "basis": {**self.context(), **server.verification_evidence_context(self.task)}}
        self.task["execution"].update({"result": self.failed_log_result(),
            "commitBusinessRecheckHistory": [origin],
            "commitBusinessRepair": {"status": "pending", "sourceRunId": origin["runId"],
                                     "head": origin["basis"]["head"], "ruleContractDigest": digest}})
        self.write(self.repair_path, "class Repair { public bool Fixed => true; }\n")
        self.write(self.own_log, self.log_text("CurrentExperiment owned repair log"))
        execution = self.task["execution"]
        execution["taskChangedFiles"].append(self.repair_path)
        # Only the execution controller's observed dirty fingerprints are new.
        execution["taskChangedFileFingerprints"].update(server.worktree_change_snapshot(self.repo))
        return self.task

    def complete(self):
        execution = self.task["execution"]
        review = {"verdict": "pass", "findings": [], "rule_contract_digest": server.task_rules.current_digest(self.task)}
        execution.update({"status": "complete", "flowMode": "standard", "review": review})
        execution["commitBusinessRepair"].update({"status": "complete", "completedAt": "fixture-time",
            "basis": server.verification_evidence_context(self.task), "review": copy.deepcopy(review)})

    def candidate(self):
        return observer.candidate(self.task, self.context())

    def test_pending_and_completed_repairs_project_only_clean_history_without_mutating_task(self):
        self.ready()
        for state in ("pending", "complete"):
            with self.subTest(state=state):
                if state == "complete":
                    self.complete()
                before = copy.deepcopy(self.task)
                candidate = self.candidate()
                self.assertIsNot(candidate, self.task)
                changed = {key for key, value in candidate["execution"]["taskChangedFileFingerprints"].items()
                           if before["execution"]["taskChangedFileFingerprints"].get(key) != value}
                self.assertEqual(changed, {self.code_path})
                assessment = server.baseline_log_checks.classify(candidate, candidate["execution"]["result"], self.context())
                self.assertIsNotNone(assessment)
                self.assertEqual(assessment["affected_paths"], [self.old_log])
                self.assertEqual(self.task, before)
                self.assertEqual(candidate["execution"]["result"], before["execution"]["result"])
                self.assertFalse(self.task["git"]["committed"])
                self.assertFalse(self.task["verification"]["approved"])

    def test_foreign_dirty_path_is_not_owned_by_model_changed_files(self):
        self.ready()
        self.write("foreign.txt", "user draft")
        self.task["execution"]["result"]["changed_files"].append("foreign.txt")
        self.assertIs(self.candidate(), self.task)

    def test_mixed_and_changed_owned_dirty_files_are_rejected(self):
        self.ready()
        self.task["execution"]["taskMixedChangedFiles"] = [self.repair_path]
        self.assertIs(self.candidate(), self.task)
        self.task["execution"]["taskMixedChangedFiles"] = []
        self.write(self.repair_path, "class UnreviewedForeignRepair {}\n")
        self.assertIs(self.candidate(), self.task)

    def test_historical_owned_path_becoming_dirty_cannot_receive_new_ownership(self):
        self.ready()
        self.write(self.code_path, "class ForeignHistoricalEdit {}\n")
        self.task["execution"]["result"]["changed_files"].append(self.code_path)
        self.assertIs(self.candidate(), self.task)

    def test_clean_origin_must_be_recorded_and_cannot_be_invented_from_today(self):
        self.ready()
        origin = self.task["execution"]["commitBusinessRecheckHistory"][0]
        marker = self.task["execution"]["commitBusinessRepair"]
        for patch in ({"changed_files": [self.code_path]}, {"changed_files": None}, {"head": "other-head"}):
            with self.subTest(patch=patch), mock.patch.dict(origin["basis"], patch):
                self.assertIs(self.candidate(), self.task)
        with mock.patch.dict(marker, {"startClean": False}):
            self.assertIs(self.candidate(), self.task)
        with mock.patch.dict(marker, {"startBasis": {**origin["basis"], "head": "other-head"}}):
            self.assertIs(self.candidate(), self.task)
        self.task["execution"]["commitBusinessRecheckHistory"] = []
        self.assertIs(self.candidate(), self.task)

    def test_pending_head_change_is_rejected(self):
        self.ready()
        controller.run(["git", "commit", "--allow-empty", "-m", "unreviewed new head"], self.repo)
        self.assertIs(self.candidate(), self.task)

    def test_completed_same_content_external_commit_keeps_maintenance_observation(self):
        self.ready()
        self.complete()
        original = copy.deepcopy(self.task)
        controller.run(["git", "add", "-A"], self.repo)
        controller.run(["git", "commit", "-m", "external commit of reviewed bytes"], self.repo)
        self.assertFalse(server.git_status(self.repo)["entries"])
        candidate = self.candidate()
        self.assertIsNot(candidate, self.task)
        self.assertIsNotNone(server.baseline_log_checks.classify(candidate, candidate["execution"]["result"], self.context()))
        self.assertEqual(self.task, original)

    def test_completed_changed_content_new_head_cannot_rebind_review(self):
        self.ready()
        self.complete()
        self.write(self.code_path, "class DifferentImplementation {}\n")
        controller.run(["git", "add", "-A"], self.repo)
        controller.run(["git", "commit", "-m", "unreviewed implementation"], self.repo)
        self.assertIs(self.candidate(), self.task)

    def test_completed_changed_plan_or_review_is_rejected_even_at_same_head(self):
        self.ready()
        self.complete()
        self.task["execution"]["review"]["findings"] = [{"title": "unresolved defect"}]
        self.assertIs(self.candidate(), self.task)
        self.task["execution"]["review"]["findings"] = []
        self.write("plan.md", "# Changed approval\n")
        self.assertIs(self.candidate(), self.task)

    def test_hidden_index_flags_and_renamed_history_fail_closed(self):
        self.ready()
        controller.run(["git", "update-index", "--assume-unchanged", self.code_path], self.repo)
        self.assertIs(self.candidate(), self.task)
        controller.run(["git", "update-index", "--no-assume-unchanged", self.code_path], self.repo)
        controller.run(["git", "mv", self.code_path, "Assets/Moved.cs"], self.repo)
        self.assertIs(self.candidate(), self.task)


class CommitRepairMaintenanceFlowTests(unittest.TestCase):
    for _name in ("setUp", "failed", "report", "payload", "repaired_result", "repair"):
        locals()[_name] = getattr(repair_flow.CommitBusinessRepairTests, _name)

    def ready(self):
        identity = repair_flow.CommitBusinessRepairTests.ready(self)
        task = server.TASKS[identity]
        historical = "Assets/Historical.cs"
        self.fixture.write(historical, "class Historical { /* original owned implementation */ }\n")
        task["execution"]["taskChangedFiles"].append(historical)
        task["execution"]["taskChangedFileFingerprints"].update(server.worktree_change_snapshot(self.repo))
        controller.run(["git", "add", historical], self.repo)
        controller.run(["git", "commit", "-m", "original owned implementation"], self.repo)
        self.fixture.write(historical, "class Historical { /* approved external merge */ }\n")
        controller.run(["git", "add", historical], self.repo)
        controller.run(["git", "commit", "-m", "merged historical implementation"], self.repo)
        return identity

    def test_repair_with_old_ownership_survives_external_commit_and_real_confirmation_gate(self):
        identity = self.failed()
        original_hash = server.TASKS[identity]["execution"]["taskChangedFileFingerprints"]["Assets/Historical.cs"]

        def implementation(task_id, prompt):
            result = self.repaired_result(task_id, prompt)
            result["verification"].append(self.fixture.failed_log_result()["verification"][-1])
            return result

        task, _ = self.repair(identity, implementation=implementation)
        self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "complete", task["execution"].get("error"))
        self.assertEqual(task["execution"]["taskChangedFileFingerprints"]["Assets/Historical.cs"], original_hash)
        self.assertIsNotNone(task["execution"].get("baselineLogAssessment"))
        self.assertTrue(any(row["status"] == "failed" for row in task["execution"]["result"]["verification"]))
        controller.run(["git", "add", self.fixture.code_path], self.repo)
        controller.run(["git", "commit", "-m", "external commit of reviewed repair"], self.repo)
        status = server.git_status(self.repo)
        commit = server.confirm_manual_commit(identity, status["digest"])
        self.assertEqual(commit, status["head"])
        current = server.TASKS[identity]
        self.assertEqual(current["stage"], "verify")
        self.assertFalse(current["verification"]["approved"])
        self.assertEqual(current["execution"]["taskChangedFileFingerprints"]["Assets/Historical.cs"], original_hash)
        self.assertTrue(any(row["status"] == "failed" for row in current["execution"]["result"]["verification"]))


if __name__ == "__main__":
    unittest.main()
