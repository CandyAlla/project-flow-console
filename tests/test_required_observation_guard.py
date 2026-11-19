"""Observed historical failures must not override approved implementation work."""
from __future__ import annotations

import copy
import unittest

import check_results
import task_rules
import test_baseline_log_checks as fixture_helpers


class RequiredObservationGuardTests(unittest.TestCase):
    def setUp(self):
        # The existing fixture commits a real scanner and unrelated invalid log,
        # then makes owned code/log changes. Classification actually reruns it.
        self.fixture = fixture_helpers.BaselineLogChecksTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.fixture.task["id"] = "required-observation-guard"

    def bind(self, scope, *, required=True):
        task = self.fixture.task
        task_rules.update_from_discussion(task, {"rule_contract": {
            "rules": [{"id": "RULE-LOG", "statement": "维护扫描要求",
                       "applies_to": ["任务交付"], "excludes": [],
                       "expected_behavior": "扫描器退出码必须为 0",
                       "source": "用户明确批准的检查要求"}],
            "checks": [{"check_id": self.fixture.check["check_id"], "scope": scope,
                        "rule_ids": ["RULE-LOG"], "phase": "implementation",
                        "required": required,
                        "pass_criteria": "扫描器退出码必须为 0，不能忽略已存在错误"}],
        }}, "now")
        task_rules.confirm(task, "approved")
        digest = task_rules.current_digest(task)
        task["plan"]["ruleContractDigest"] = digest
        self.fixture.result["rule_contract_digest"] = digest
        self.assertEqual(task_rules.validate_binding(task), [])

    def project(self):
        assessment = self.fixture.classify()
        self.assertIsNotNone(assessment, "Use actual observed baseline evidence")
        return check_results.build(self.fixture.task, self.fixture.result,
                                   self.fixture.context, assessments=[assessment])

    def test_exact_required_implementation_check_remains_blocking(self):
        self.bind(self.fixture.check["scope"])
        before = copy.deepcopy(self.fixture.result)
        contract = self.project()

        self.assertFalse(contract["can_continue"])
        self.assertEqual(len(contract["items"]), 1)
        row = contract["items"][0]
        self.assertEqual((row["status"], row["route"]), ("failed", "blocking"))
        self.assertTrue(row["binding"]["required"])
        self.assertEqual(self.fixture.result, before)

    def test_optional_check_can_still_use_observed_baseline_scope(self):
        self.bind(self.fixture.check["scope"], required=False)
        before = copy.deepcopy(self.fixture.result)
        contract = self.project()

        self.assertTrue(contract["can_continue"])
        self.assertEqual(contract["items"][0]["route"], "notice")
        self.assertEqual(contract["items"][0]["status"], "failed")
        self.assertEqual(self.fixture.result, before)

    def test_same_id_in_another_scope_does_not_satisfy_required_work(self):
        required_scope = "任务日志扫描：必须无错误"
        self.bind(required_scope)
        contract = self.project()

        self.assertFalse(contract["can_continue"])
        self.assertEqual([(row["scope"], row["route"]) for row in contract["items"]],
                         [(self.fixture.check["scope"], "notice"),
                          (required_scope, "blocking")])
        self.assertEqual(contract["items"][1]["source"], "required_contract")


if __name__ == "__main__":
    unittest.main()
