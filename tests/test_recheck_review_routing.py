"""Current repair work cannot be hidden by a second missing-evidence check."""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_review_before_required_reuse as reuse


server = reuse.server


class RecheckReviewRoutingTests(unittest.TestCase):
    setUp = reuse.ReviewBeforeRequiredReuseTests.setUp
    seed = reuse.ReviewBeforeRequiredReuseTests.seed
    rechecked = reuse.ReviewBeforeRequiredReuseTests.rechecked
    proposal = staticmethod(reuse.ReviewBeforeRequiredReuseTests.proposal)
    review_result = reuse.ReviewBeforeRequiredReuseTests.review_result

    def add_check(self, identity, issue):
        recheck = server.TASKS[identity]["execution"]["blockerRecheck"]
        recheck["blockers"].append({"id": issue["id"], "finding": issue["finding"]})
        recheck["result"]["checks"].append(issue)

    def assert_no_review(self, identity):
        before = copy.deepcopy(server.TASKS[identity])
        with mock.patch.object(server, "run_review") as review:
            self.assertFalse(server.resume_rechecked_verification(identity))
        review.assert_not_called()
        after = server.TASKS[identity]
        self.assertEqual(after["execution"]["result"], before["execution"]["result"])
        self.assertEqual(after["execution"]["blockerRecheck"], before["execution"]["blockerRecheck"])
        self.assertFalse(after["verification"]["approved"])
        self.assertFalse(after["git"]["committed"])

    def test_missing_evidence_with_a_separate_actionable_defect_goes_to_repair(self):
        for issue_id in ("save-overwrite", "review-finding-current-defect"):
            with self.subTest(issue_id=issue_id):
                identity = self.seed()
                self.add_check(identity, self.fixture.issue("actionable", identity=issue_id,
                    finding="A failed journal write leaves ordinary save enabled",
                    next_action="Repair the cache guard and rerun failure cases"))
                self.assert_no_review(identity)

    def seed_failing_review(self, identity):
        execution = server.TASKS[identity]["execution"]
        execution["review"] = {"verdict": "needs_fix", "findings": [{
            "file": "feature.cs", "line": 1, "severity": "P1", "title": "Save loses the protected board",
            "detail": "The current cache permits a normal save after a journal write failure."}]}
        self.rechecked(identity)
        return server.blocker_recovery.review_finding_issues(execution["review"])[0]

    def test_needs_fix_without_same_finding_repair_evidence_does_not_review(self):
        identity = self.seed()
        self.seed_failing_review(identity)
        self.assert_no_review(identity)

    def test_needs_fix_with_each_finding_repaired_can_review_without_closing_runtime_gate(self):
        for status in ("resolved", "pending_verification"):
            with self.subTest(status=status):
                identity = self.seed()
                finding = self.seed_failing_review(identity)
                self.add_check(identity, self.fixture.issue(status, identity=finding["id"],
                    finding="Cache guard repaired; persistent-store runtime cases remain unrun",
                    evidence=["feature.cs:1 guards normal saves after a failed journal write"],
                    next_action="Complete the original runtime recovery cases after Review"))
                with mock.patch.object(server, "run_review", return_value=self.review_result(identity)) as review:
                    self.assertTrue(server.resume_rechecked_verification(identity))
                review.assert_called_once()
                self.assertEqual(server.TASKS[identity]["execution"]["result"]["verification"][0]["status"], "skipped")
                self.assertFalse(server.TASKS[identity]["verification"]["approved"])

    def test_incomplete_needs_fix_report_cannot_be_satisfied_by_a_synthetic_resolution(self):
        identity = self.seed()
        server.TASKS[identity]["execution"]["review"] = {"verdict": "needs_fix", "findings": []}
        self.rechecked(identity)
        self.add_check(identity, self.fixture.issue("resolved", identity="review-report-incomplete"))
        self.assert_no_review(identity)

    def test_same_review_check_id_cannot_hide_repair_before_review(self):
        identity = self.fixture.seed_recovery("resolved")
        task = server.TASKS[identity]
        task["source"] = {"type": "text", "text": "Preserve the selected level"}
        proposal = self.proposal("完成独立审查。")
        proposal["checks"][0]["executor"] = "independent_review"
        server.task_rules.update_from_discussion(task, {"rule_contract": proposal}, "draft")
        server.task_rules.confirm(task, "approved")
        digest = server.task_rules.current_digest(task)
        task["plan"]["ruleContractDigest"] = digest
        task["execution"]["mode"] = "implementation"
        task["execution"]["result"].update(rule_contract_digest=digest, verification=[{
            "check_id": "save.recovery", "scope": "persistent journal and cursor", "status": "skipped",
            "check": "Required independent Review", "command": "", "evidence": ""}])
        self.rechecked(identity)
        gap = task["execution"]["blockerRecheck"]["result"]["checks"][-1]
        gap.update(finding="当前保存保护仍有缺陷。", next_action="先修复存档覆盖，再安排独立审查。")
        self.assert_no_review(identity)
        gap.update(finding="仅缺本轮独立审查结果。", next_action="安排独立审查。")
        with mock.patch.object(server, "run_review", return_value=self.review_result(identity)) as review:
            self.assertTrue(server.resume_rechecked_verification(identity))
        review.assert_called_once()

    def test_ordinary_gap_id_cannot_hide_repair_or_external_preconditions(self):
        for status in ("actionable", "pending_verification", "resolved"):
            for action in ("先修复存档覆盖，再安排独立审查。",
                           "Repair the journal guard, then run independent review",
                           "Modify the cache guard and rerun storage cases",
                           "先取得产品批准，再安排独立审查。"):
                with self.subTest(status=status, action=action):
                    identity = self.seed()
                    gap = server.TASKS[identity]["execution"]["blockerRecheck"]["result"]["checks"][-1]
                    gap.update(status=status, next_action=action)
                    self.assert_no_review(identity)

    def test_rejected_review_handoff_cannot_turn_readonly_verification_into_repair(self):
        identity = self.seed()
        execution = server.TASKS[identity]["execution"]
        execution["automaticRecovery"]["readOnlyVerification"] = True
        self.add_check(identity, self.fixture.issue("actionable", identity="save-overwrite",
            finding="Failed journal writes still permit ordinary saves", next_action="Repair the guard"))
        before = copy.deepcopy(execution["result"])
        with mock.patch.object(server, "recheck_execution_blockers", return_value=True), \
                mock.patch.object(server, "run_implementation") as implementation, \
                mock.patch.object(server, "run_review") as review:
            server.execution_job(identity, "")
            server.run_automatic_execution_recovery(identity)
        implementation.assert_not_called()
        review.assert_not_called()
        self.assertEqual(execution["result"], before)
        self.assertEqual(execution["automaticRecovery"]["status"], "waiting_for_change")
        self.assertFalse(server.TASKS[identity]["verification"]["approved"])


if __name__ == "__main__":
    unittest.main()
