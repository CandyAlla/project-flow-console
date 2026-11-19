"""Approved check inputs through real workers and acceptance gates.

The composed fixture owns an isolated linked Git worktree and persisted task.
Only external model responses and the process-slot lease are replaced. These
tests validate orchestration and evidence binding, not a Unity/runtime check.
"""
from __future__ import annotations

import copy
import unittest

import test_task_rules_flow as flow


server = flow.server


class ScopedEvidenceFlowTests(unittest.TestCase):
    def setUp(self):
        self.fixture = flow.TaskRulesFlowTests(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.addCleanup(self.fixture.tearDown)

    def ready(self, *, scope=None, failed=False):
        fixture = self.fixture
        proposal = fixture.proposal()
        counter = proposal["checks"][0]
        counter["input_dependencies"] = {"paths": ["Assets", "Tools/verify_counter.py"], "complete": True}
        if scope is not None:
            counter["scope"] = scope
        task_id = fixture.ready_contract(proposal)
        payload = fixture.result(task_id)
        payload["verification"][0]["scope"] = counter["scope"]
        if failed:
            payload["verification"][0].update(status="failed", evidence="exit 1: current counter includes Daily")
        with fixture.models({"execution": payload, "review": fixture.review_result,
                             "recheck": lambda identity, _: fixture.classification(identity, status="open")[0]}) as state:
            task = fixture.run_execution(task_id, state)
        return task_id, task, payload

    def contract(self, task_id):
        task = server.get_task_copy(task_id)
        blocked = server.blocking_verification_checks(task, task["execution"]["result"])
        return task, blocked, next(row for row in task["execution"]["checkResults"]["items"]
                                   if row["check_id"] == "experiment.counter")

    def test_task_log_change_preserves_exact_scope_business_evidence_and_manual_gate(self):
        scope = " MainGame experiment counters "
        task_id, ready, payload = self.ready(scope=scope)
        self.fixture.assert_pending_acceptance(ready, payload["manual_cases"])
        original_cases = copy.deepcopy(ready["execution"]["result"]["manual_cases"])
        original_verification = copy.deepcopy(ready["verification"])
        original_raw = copy.deepcopy(ready["execution"]["result"]["verification"])
        counter = next(row for row in original_raw if row["check_id"] == "experiment.counter")
        self.assertEqual(counter["scope"], scope)
        self.assertEqual(counter["verification_context"]["dependency_mode"], "approved-inputs-v1")

        path = self.fixture.repo / self.fixture.own_log
        path.write_text(path.read_text() + "\nTask progress note; business inputs unchanged.\n")
        current = server.verification_evidence_context(server.get_task_copy(task_id))
        self.assertNotEqual(current["source_revision"], counter["verification_context"]["source_revision"])
        observed, blocked, row = self.contract(task_id)
        self.assertEqual(blocked, [])
        self.assertEqual((row["scope"], row["route"], row["freshness"]["status"]), (scope, "passed", "current"))
        self.assertEqual(observed["execution"]["result"]["verification"], original_raw)
        self.assertEqual(observed["execution"]["result"]["manual_cases"], original_cases)
        self.assertEqual(observed["verification"], original_verification)
        with self.assertRaises(server.WorkflowError):
            server.approve_manual_verification(task_id, [False] * len(original_cases), "尚未实际人工验收")
        self.assertFalse(server.get_task_copy(task_id)["verification"]["approved"])
        server.approve_manual_verification(task_id, [True] * len(original_cases), "测试用户逐项确认当前构建通过")
        final = server.get_task_copy(task_id)
        self.assertEqual(final["stage"], "commit")
        self.assertTrue(final["verification"]["approved"])
        self.assertFalse(final["git"]["committed"])

    def test_requirement_material_change_invalidates_scoped_pass(self):
        task_id, ready, _ = self.ready()
        original_raw = copy.deepcopy(ready['execution']['result']['verification'])
        with server.mutate_task(task_id) as live:
            live['source'] = {'type': 'text', 'text': 'Changed requirement: Daily now has a different rule.'}
        current, blocked, row = self.contract(task_id)
        self.assertTrue(blocked)
        self.assertEqual((row['route'], row['freshness']['status']), ('blocking', 'stale'))
        self.assertEqual(current['execution']['result']['verification'], original_raw)
        cases = current['execution']['result']['manual_cases']
        with self.assertRaises(server.WorkflowError):
            server.approve_manual_verification(task_id, [True] * len(cases), 'Old checks cannot approve new requirements')
        self.assertFalse(server.get_task_copy(task_id)['verification']['approved'])

    def test_dependency_edit_and_directory_addition_block_old_pass_and_manual_approval(self):
        task_id, ready, _ = self.ready()
        self.assertEqual(ready["stage"], "verify")
        code = self.fixture.repo / self.fixture.code_path
        original = code.read_bytes()
        count = len(ready["execution"]["result"]["manual_cases"])
        original_raw = copy.deepcopy(ready["execution"]["result"]["verification"])

        code.write_bytes(original + b"\n// Current dependency changed.\n")
        for kind in ("modified", "added"):
            with self.subTest(kind=kind):
                if kind == "added":
                    code.write_bytes(original)
                    (code.parent / "NewConsumer.cs").write_text("class NewConsumer {}\n")
                task, blocked, row = self.contract(task_id)
                self.assertTrue(blocked)
                self.assertEqual((row["status"], row["route"], row["freshness"]["status"]),
                                 ("passed", "blocking", "stale"))
                self.assertEqual(task["execution"]["result"]["verification"], original_raw)
                with self.assertRaisesRegex(server.WorkflowError, "失败检查"):
                    server.approve_manual_verification(task_id, [True] * count, "旧检查不能批准已改变输入")
                self.assertFalse(server.get_task_copy(task_id)["verification"]["approved"])
                self.assertFalse(server.get_task_copy(task_id)["git"]["committed"])

    def test_log_change_cannot_hide_actual_required_failure_or_clear_manual_cases(self):
        task_id, blocked_task, payload = self.ready(failed=True)
        self.assertEqual(blocked_task["stage"], "execute")
        self.assertEqual(blocked_task["execution"]["status"], "needs_attention")
        original = copy.deepcopy(blocked_task["execution"]["result"]["verification"])
        cases = copy.deepcopy(blocked_task["execution"]["result"]["manual_cases"])
        path = self.fixture.repo / self.fixture.own_log
        path.write_text(path.read_text() + "\nMore reporting does not repair a failure.\n")
        task, blocked, row = self.contract(task_id)
        self.assertTrue(blocked)
        self.assertEqual((row["status"], row["route"]), ("failed", "blocking"))
        self.assertEqual(task["execution"]["result"]["verification"], original)
        self.assertEqual(task["execution"]["result"]["manual_cases"], cases)
        self.assertEqual(cases[:31], payload["manual_cases"])
        with self.assertRaises(server.WorkflowError):
            server.approve_manual_verification(task_id, [True] * len(cases), "未关闭失败时不能验收")
        self.assertFalse(server.get_task_copy(task_id)["verification"]["approved"])

    def test_confirmed_dependency_rule_change_does_not_rebind_existing_pass(self):
        task_id, ready, _ = self.ready()
        self.assertEqual(ready["stage"], "verify")
        before = copy.deepcopy(ready["execution"]["result"]["verification"])
        old_digest = ready["ruleContract"]["digest"]
        with server.mutate_task(task_id) as task:
            check = copy.deepcopy(task["ruleContract"]["checks"][0])
            check["input_dependencies"]["paths"].append("ProjectSettings")
            server.task_rules.update_from_discussion(task, {"rule_contract": {"rules": [], "checks": [check]}},
                                                     server.now_iso())
            task["plan"]["ruleContractDigest"] = server.task_rules.current_digest(task)
            server.task_rules.confirm(task, server.now_iso())
        task, blocked, row = self.contract(task_id)
        self.assertNotEqual(task["ruleContract"]["digest"], old_digest)
        self.assertTrue(blocked)
        self.assertEqual((row["status"], row["route"]), ("passed", "blocking"))
        self.assertEqual(task["execution"]["result"]["verification"], before)
        with self.assertRaises(server.WorkflowError):
            server.approve_manual_verification(task_id, [True] * len(ready["execution"]["result"]["manual_cases"]),
                                               "新批准范围仍需新检查")
        self.assertFalse(server.get_task_copy(task_id)["verification"]["approved"])
        self.assertFalse(server.get_task_copy(task_id)["git"]["committed"])


if __name__ == "__main__":
    unittest.main()
