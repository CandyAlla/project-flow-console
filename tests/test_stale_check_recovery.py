"""Dispatch missing Review evidence without clearing expired or failed checks."""
import copy
import unittest
from unittest import mock

import test_director_required_review as required_review


server = required_review.server


class StaleCheckRecoveryTests(unittest.TestCase):
    setUp = required_review.DirectorRequiredReviewTests.setUp
    seed_review_gap = required_review.DirectorRequiredReviewTests.seed_review_gap
    prepare_sole_check = required_review.DirectorRequiredReviewTests.prepare_sole_check

    def prepare(self, *, executor="independent_review", status="skipped", freshness="stale", criteria=None):
        check = copy.deepcopy(self.task["ruleContract"]["checks"][0])
        check.update(executor=executor, pass_criteria=criteria or "逐项核对候选保存链与历史格式兼容性，记录来源和结论。")
        server.task_rules.update_from_discussion(self.task,
            {"rule_contract": {"rules": [], "checks": [check]}}, "explicit-executor")
        server.task_rules.confirm(self.task, "approved-executor")
        digest = server.task_rules.current_digest(self.task)
        self.task["plan"]["ruleContractDigest"] = digest
        e = self.task["execution"]
        e["result"]["rule_contract_digest"] = digest
        record = e["result"]["verification"][0]
        record.update(status=status, command="python3 storage_check.py", evidence="Earlier source-linked check output")
        context = {**server.verification_evidence_context(self.task), "run_id": "original-check-run"}
        if status == "passed":
            if freshness == "stale": context["source_revision"] = "previous-source-content"
            elif freshness == "unknown": context.pop("source_revision")
        record["verification_context"] = context
        e["blockerRecheck"]["result"]["rule_contract_digest"] = digest
        e["blockerRecheck"]["reportedResult"]["rule_contract_digest"] = digest
        e = self.prepare_sole_check("open")
        e["blockerRecheck"]["baseline"] = copy.deepcopy(e["checkResults"]["basis"])
        return e, e["checkResults"]["items"][0]

    def assert_unapproved(self):
        self.assertEqual(self.task["stage"], "execute")
        self.assertFalse(self.task["verification"]["approved"])
        self.assertFalse(self.task["git"]["committed"])

    def test_explicit_reviewer_routes_without_matching_prose(self):
        e, row = self.prepare()
        self.assertNotRegex(row["binding"]["pass_criteria"], server.director_check_recovery.REQUIRED_REVIEW)
        self.assertTrue(server.director_check_recovery.bound_review_check(self.task, row))
        self.assertTrue(server.director_check_recovery.sole_review_check(self.task, [row]))
        self.assertEqual(server.director_check_recovery.local_checks(e, review_task=self.task), [row])
        self.assertEqual(server.workflow_review_gate.director_review_requirements(self.task, self.checks),
                         [{key: row["binding"][key] for key in ("check_id", "scope", "pass_criteria")}])
        self.assertEqual(row["route"], "blocking")
        self.assert_unapproved()

    def test_explicit_local_executor_does_not_become_review_from_description(self):
        e, row = self.prepare(executor="local_check", criteria="完成独立Review并关闭范围内发现。")
        self.assertRegex(row["binding"]["pass_criteria"], server.director_check_recovery.REQUIRED_REVIEW)
        self.assertFalse(server.director_check_recovery.bound_review_check(self.task, row))
        self.assertFalse(server.workflow_review_gate.director_review_requirements(self.task, self.checks))
        original = copy.deepcopy(e["result"]["verification"])
        with mock.patch.object(server, "run_review") as review:
            self.assertFalse(server.resume_rechecked_verification(self.identity))
        review.assert_not_called()
        self.assertEqual(e["result"]["verification"], original)
        self.assert_unapproved()

    def test_expired_pass_is_evidence_work_and_remains_blocking(self):
        for freshness in ("stale", "unknown"):
            with self.subTest(freshness=freshness):
                e, row = self.prepare(status="passed", freshness=freshness)
                before = copy.deepcopy(e)
                self.assertEqual(row["status"], "passed")
                self.assertEqual(row["route"], "blocking")
                self.assertEqual(row["freshness"]["status"], freshness)
                self.assertTrue(server.director_check_recovery.missing_check_evidence(row))
                self.assertTrue(server.director_check_recovery.sole_review_check(self.task, [row]))
                self.assertEqual(server.director_check_recovery.local_checks(e, review_task=self.task), [row])
                self.assertTrue(server.workflow_review_gate.director_review_requirements(self.task, self.checks))
                self.assertEqual(e, before)
                self.assert_unapproved()

    def test_real_failure_cannot_take_the_expired_pass_review_shortcut(self):
        e, row = self.prepare(status="failed")
        self.assertEqual(row["route"], "blocking")
        self.assertFalse(server.director_check_recovery.missing_check_evidence(row))
        self.assertFalse(server.director_check_recovery.sole_review_check(self.task, [row]))
        self.assertFalse(server.workflow_review_gate.director_review_requirements(self.task, self.checks))
        original = copy.deepcopy(e["result"]["verification"])
        with mock.patch.object(server, "run_review") as review:
            self.assertFalse(server.resume_rechecked_verification(self.identity))
        review.assert_not_called()
        self.assertEqual(e["result"]["verification"], original)
        self.assertEqual(e["result"]["verification"][0]["status"], "failed")
        self.assert_unapproved()

    def test_only_recognized_missing_evidence_can_route_a_pass(self):
        check = server.director_check_recovery.missing_check_evidence
        for status, reason, freshness in (("failed", "missing_evidence", "unknown"),
                ("passed", "passed", "stale"), ("passed", "stale_evidence", "current"),
                ("passed", "missing_evidence", ""), ("passed", "rule_mismatch", "stale")):
            with self.subTest(status=status, reason=reason, freshness=freshness):
                self.assertFalse(check({"status": status, "reason_category": reason,
                                        "freshness": {"status": freshness}}))

    def test_real_resume_reviews_expired_pass_but_does_not_refresh_it(self):
        e, row = self.prepare(status="passed")
        original = copy.deepcopy(e["result"]["verification"])
        review_result = {"verdict": "pass", "findings": [],
                        "rule_contract_digest": server.task_rules.current_digest(self.task)}
        with mock.patch.object(server, "run_review", return_value=review_result) as review, \
                mock.patch.object(server, "run_implementation") as implementation:
            self.assertTrue(server.resume_rechecked_verification(self.identity))
        review.assert_called_once()
        implementation.assert_not_called()
        self.assertTrue(e["reviewBeforeRequiredCheck"]["passed"])
        self.assertEqual(e["result"]["verification"], original)
        self.assertEqual(e["result"]["verification"][0]["verification_context"]["run_id"], "original-check-run")
        self.assertEqual(e["reviewBeforeRequiredCheck"]["requiredChecksRemainBlocking"][0]["id"], "storage")
        self.assertEqual(e["checkResults"]["counts"]["blocking"], 1)
        self.assert_unapproved()

    def test_changed_claim_still_rejects_late_review_for_expired_evidence(self):
        e, _ = self.prepare(status="passed")
        original = copy.deepcopy(e["result"]["verification"])
        def obsolete(*args, **kwargs):
            e["directorCheckRecovery"]["attempted"] = False
            return {"verdict": "pass", "findings": [],
                    "rule_contract_digest": server.task_rules.current_digest(self.task)}
        with mock.patch.object(server, "run_review", side_effect=obsolete):
            with self.assertRaisesRegex(server.WorkflowError, "Review 期间"):
                server.resume_rechecked_verification(self.identity)
        self.assertEqual(e["result"]["verification"], original)
        self.assertFalse(e["reviewBeforeRequiredCheck"].get("passed"))
        self.assert_unapproved()


if __name__ == "__main__":
    unittest.main()
