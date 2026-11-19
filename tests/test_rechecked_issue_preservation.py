"""Readonly recovery must preserve issue evidence through the real repair gate.

Temporary Git/controller fixtures create a failed commit Review, execute its
repair and pause before Review. Only model transports are replaced; the issue
merge, readiness gates, recovery and commit_business_repair.complete are real.
"""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_commit_business_repair_review_handoff as handoff


server = handoff.server


class RecheckedIssuePreservationTests(unittest.TestCase):
    for _name in ("setUp", "ready", "report", "failed", "payload", "repaired_result", "repair", "waiting_review"):
        locals()[_name] = getattr(handoff.CommitBusinessRepairReviewHandoffTests, _name)

    @staticmethod
    def issue(identity, status="resolved", **changes):
        return {"id": identity, "status": status,
                "finding": "Current source has been inspected; runtime acceptance remains separate",
                "evidence": ["Observed current source and completed scoped static check"],
                "next_action": "Run the required candidate regression" if status != "resolved" else "",
                **changes}

    def seed(self):
        identity = self.waiting_review()
        task = server.TASKS[identity]
        execution = task["execution"]
        original = copy.deepcopy(execution["result"]["issues"])
        self.assertTrue(original)
        self.assertTrue(all(row["status"] == "resolved" and row["evidence"] for row in original))
        pending = self.issue("existing-device-regression", "pending_verification",
                             finding="The repaired behavior has not been exercised on a device")
        execution["result"]["issues"].append(pending)
        execution["result"]["manual_cases"].append({
            "issue_id": pending["id"], "title": "Existing device regression", "priority": "P0",
            "required": True, "precondition": "Current candidate installed",
            "steps": ["Run the repaired path"], "expected": "The original failure does not recur",
            "log_filters": [], "expected_logs": [], "failure_signals": ["Original failure recurs"],
        })
        execution.update(recheckBlockers=True, completionBlockers=["transport-resume: stale handoff"])
        execution["result"]["blockers"] = ["transport-resume: stale handoff"]
        baseline = server.execution_recheck_context(task, server.git_status(self.repo))
        execution["blockerRecheck"] = {
            "status": "complete", "baseline": baseline,
            "blockers": [{"id": "transport-resume", "finding": "stale handoff"}],
            "requestFingerprint": server.blocker_recovery.recheck_fingerprint(task, baseline),
            "result": {"can_continue": True, "summary": "Current implementation can proceed to Review",
                       "rule_contract_digest": server.task_rules.current_digest(task),
                       "checks": [self.issue("transport-resume")]},
        }
        return identity, original, pending

    def test_resolved_review_evidence_and_unmentioned_pending_survive_native_recovery(self):
        identity, original, pending = self.seed()
        before = copy.deepcopy(server.TASKS[identity]["execution"]["result"])
        checks = copy.deepcopy(server.TASKS[identity]["execution"]["blockerRecheck"]["result"]["checks"])
        with mock.patch.object(server, "run_review", return_value=self.fixture.review_result(identity)) as review:
            self.assertTrue(server.resume_rechecked_verification(identity))
        review.assert_called_once()
        task = server.get_task_copy(identity)
        issues = {row["id"]: row for row in task["execution"]["result"]["issues"]}
        for row in [*original, pending, *checks]:
            self.assertEqual(issues[row["id"]], row)
        self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "complete")
        self.assertEqual(task["execution"]["result"]["verification"], before["verification"])
        self.assertEqual(task["execution"]["result"]["manual_cases"], before["manual_cases"])
        self.assertIn(before, [row["result"] for row in task["execution"]["recoveryHistory"]])
        case = next(row for row in task["execution"]["result"]["manual_cases"] if row.get("issue_id") == pending["id"])
        self.assertTrue(case["required"])
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])

    def test_same_id_new_pending_supersedes_old_resolved_and_still_blocks_repair_completion(self):
        identity, original, _ = self.seed()
        newer = self.issue(original[0]["id"], "pending_verification",
                           finding="A repeated candidate observation requires a new runtime check",
                           evidence=["Latest observation cannot certify the prior resolution"])
        server.TASKS[identity]["execution"]["blockerRecheck"]["result"]["checks"].append(newer)
        with mock.patch.object(server, "run_review", return_value=self.fixture.review_result(identity)) as review:
            with self.assertRaisesRegex(server.WorkflowError, "原问题尚无关闭证据"):
                server.resume_rechecked_verification(identity)
        review.assert_called_once()
        task = server.get_task_copy(identity)
        matching = [row for row in task["execution"]["result"]["issues"] if row["id"] == newer["id"]]
        self.assertEqual(matching, [newer])
        self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "pending")
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])

    def test_new_open_or_actionable_recheck_does_not_hide_behind_old_resolution(self):
        for status in ("open", "actionable"):
            with self.subTest(status=status):
                identity, original, _ = self.seed()
                newer = self.issue(original[0]["id"], status,
                                   finding="The same issue has a new observed regression",
                                   evidence=["New failing reproduction"], next_action="Repair the new reproduction")
                record = server.TASKS[identity]["execution"]["blockerRecheck"]
                record["result"]["checks"].append(newer)
                record["result"]["can_continue"] = False
                before = copy.deepcopy(server.TASKS[identity]["execution"]["result"])
                with mock.patch.object(server, "run_review") as review:
                    self.assertFalse(server.resume_rechecked_verification(identity))
                review.assert_not_called()
                task = server.get_task_copy(identity)
                self.assertEqual(task["execution"]["result"], before)
                self.assertIn(newer, task["execution"]["blockerRecheck"]["result"]["checks"])
                self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "pending")
                self.assertFalse(task["verification"]["approved"])
                self.assertFalse(task["git"]["committed"])

    def test_omitted_old_open_or_actionable_issue_prevents_recovery(self):
        for status in ("open", "actionable"):
            with self.subTest(status=status):
                identity, _, _ = self.seed()
                unresolved = self.issue("unmentioned-original-failure", status,
                                        finding="An original implementation failure remains unresolved",
                                        evidence=["Original failing reproduction"], next_action="Repair this failure")
                server.TASKS[identity]["execution"]["result"]["issues"].append(unresolved)
                before = copy.deepcopy(server.TASKS[identity]["execution"]["result"])
                with mock.patch.object(server, "run_review") as review:
                    self.assertFalse(server.resume_rechecked_verification(identity))
                review.assert_not_called()
                task = server.get_task_copy(identity)
                self.assertEqual(task["execution"]["result"], before)
                self.assertIn(unresolved, task["execution"]["result"]["issues"])
                self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "pending")
                self.assertFalse(task["verification"]["approved"])
                self.assertFalse(task["git"]["committed"])

    def test_real_failed_check_still_blocks_despite_preserved_resolved_issue_evidence(self):
        identity, original, _ = self.seed()
        failed = {"check_id": "new-real-failure", "scope": "current candidate",
                  "check": "Save recovery", "status": "failed", "command": "python3 verify_save.py",
                  "evidence": "exit 1; reproduced lost save", "result": "Actual regression remains"}
        server.TASKS[identity]["execution"]["result"]["verification"].append(failed)
        with mock.patch.object(server, "run_review") as review:
            self.assertFalse(server.resume_rechecked_verification(identity))
        review.assert_not_called()
        task = server.get_task_copy(identity)
        self.assertIn(failed, task["execution"]["result"]["verification"])
        for row in original:
            self.assertIn(row, task["execution"]["result"]["issues"])
        self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "pending")
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])


if __name__ == "__main__":
    unittest.main()
