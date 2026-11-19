"""Required evidence reaches the real execution and manual acceptance gates.

Reuse the isolated task/worktree fixture by composition so unittest does not
collect the entire imported flow suite a second time. Only external model
responses and the process-slot lease are replaced by that fixture.
"""
from __future__ import annotations

import unittest

import test_task_rules_flow as flow


server = flow.server


class RequiredEvidenceFlowTests(unittest.TestCase):
    def setUp(self):
        self.fixture = flow.TaskRulesFlowTests(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.addCleanup(self.fixture.tearDown)

    def test_empty_implementation_evidence_blocks_execution_and_cannot_be_manually_approved(self):
        fixture = self.fixture
        task_id = fixture.ready_contract()
        payload = fixture.result(task_id)
        payload["verification"][0]["evidence"] = ""
        with fixture.models({
            "execution": payload,
            "recheck": lambda identity, _: fixture.classification(identity, status="open")[0],
        }) as state:
            task = fixture.run_execution(task_id, state)

        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["status"], "needs_attention")
        rows = task["execution"]["checkResults"]["items"]
        required = next(row for row in rows if row["check_id"] == "experiment.counter")
        self.assertEqual((required["status"], required["route"]), ("passed", "blocking"))
        self.assertIn("执行证据", required["reason"])
        raw = next(row for row in task["execution"]["result"]["verification"]
                   if row["check_id"] == "experiment.counter")
        self.assertEqual((raw["status"], raw["evidence"]), ("passed", ""))
        self.assertTrue(raw["command"])
        self.assertEqual(raw["verification_context"]["rule_contract_digest"], task["ruleContract"]["digest"])
        self.assertFalse(any(call["phase"] == "review" for call in state["calls"]))
        with self.assertRaises(server.WorkflowError):
            server.approve_manual_verification(task_id, [True] * 32, "不能用勾选绕过实施证据缺失")
        self.assertFalse(server.get_task_copy(task_id)["verification"]["approved"])
        self.assertFalse(server.get_task_copy(task_id)["git"]["committed"])

    def test_empty_acceptance_evidence_waits_for_real_manual_acceptance_without_blocking_execution(self):
        fixture = self.fixture
        task_id = fixture.ready_contract()
        payload = fixture.result(task_id)
        # Source inspection has evidence but legitimately no shell command.
        payload["verification"][0].update({"command": "", "evidence": "核对主线计数入口：Daily/PvP 在累加前返回。"})
        payload["verification"][1].update({"status": "passed", "command": "", "evidence": " \t\n "})
        with fixture.models({"execution": payload, "review": fixture.review_result}) as state:
            task = fixture.run_execution(task_id, state)

        fixture.assert_pending_acceptance(task, payload["manual_cases"])
        routes = {row["check_id"]: row for row in task["execution"]["checkResults"]["items"]}
        self.assertEqual(routes["experiment.counter"]["route"], "passed")
        self.assertEqual((routes["inventory.runtime"]["status"], routes["inventory.runtime"]["route"]),
                         ("passed", "verification"))
        raw = next(row for row in task["execution"]["result"]["verification"]
                   if row["check_id"] == "inventory.runtime")
        self.assertEqual(raw["evidence"], " \t\n ")
        cases = task["execution"]["result"]["manual_cases"]
        index = next(i for i, case in enumerate(cases) if case.get("rule_check_id") == "inventory.runtime")
        self.assertTrue(cases[index]["required"])
        checked = [True] * len(cases)
        checked[index] = False
        with self.assertRaises(server.WorkflowError):
            server.approve_manual_verification(task_id, checked, "库存还未实测")
        self.assertFalse(server.get_task_copy(task_id)["verification"]["approved"])
        server.approve_manual_verification(task_id, [True] * len(cases), "已逐项实测，Daily/PvP 库存各减少一个")
        accepted = server.get_task_copy(task_id)
        self.assertEqual(accepted["stage"], "commit")
        self.assertTrue(accepted["verification"]["approved"])
        self.assertFalse(accepted["git"]["committed"])

    def test_current_manual_approval_and_commit_recheck_required_evidence(self):
        fixture = self.fixture
        task_id = fixture.ready_contract()
        with fixture.models({"execution": lambda identity, _: fixture.result(identity),
                             "review": fixture.review_result}) as state:
            task = fixture.run_execution(task_id, state)
        self.assertEqual(task["stage"], "verify")
        raw = next(row for row in server.TASKS[task_id]["execution"]["result"]["verification"]
                   if row["check_id"] == "experiment.counter")
        evidence = raw["evidence"]
        raw["evidence"] = None
        checks = [True] * len(task["execution"]["result"]["manual_cases"])
        with self.assertRaisesRegex(server.WorkflowError, "失败检查"):
            server.approve_manual_verification(task_id, checks, "证据缺失时不能通过")
        self.assertFalse(server.get_task_copy(task_id)["verification"]["approved"])
        raw["evidence"] = evidence
        server.approve_manual_verification(task_id, checks, "已逐项运行通过")
        accepted = server.get_task_copy(task_id)
        self.assertEqual(accepted["stage"], "commit")
        server.require_commit_readiness(accepted)
        raw["evidence"] = ""
        with self.assertRaisesRegex(server.WorkflowError, "未解决的检查"):
            server.require_commit_readiness(server.get_task_copy(task_id))
        self.assertEqual(raw["status"], "passed")
        self.assertTrue(server.get_task_copy(task_id)["verification"]["approved"])
        self.assertFalse(server.get_task_copy(task_id)["git"]["committed"])

    def test_rule_rereview_cannot_adopt_pass_after_required_evidence_or_blockers_change(self):
        fixture = self.fixture
        for changed in ("evidence", "skipped", "blockers"):
            with self.subTest(changed=changed):
                task_id = fixture.ready_contract()
                attempts = 0

                def review(identity, _prompt):
                    nonlocal attempts
                    attempts += 1
                    if attempts == 1:
                        return {**fixture.review_result(identity), "rule_contract_digest": "obsolete-version"}
                    with server.mutate_task(identity) as live:
                        result = live["execution"]["result"]
                        row = next(item for item in result["verification"] if item["check_id"] == "experiment.counter")
                        if changed == "evidence":
                            row["evidence"] = ""
                        elif changed == "skipped":
                            row["status"] = "skipped"
                        else:
                            result["blockers"].append("新的当前实现缺口必须继续保留")
                    return fixture.review_result(identity)

                with fixture.models({"execution": fixture.result(task_id), "review": review}) as state:
                    fixture.run_execution(task_id, state)
                    for _ in range(3):
                        server.poll_automatic_execution_recovery()
                        fixture.drain(state)
                task = server.get_task_copy(task_id)
                self.assertEqual(attempts, 2)
                self.assertEqual(task["stage"], "execute")
                self.assertNotEqual(task["execution"]["status"], "complete")
                self.assertNotEqual(task["execution"].get("review"), fixture.review_result(task_id))
                result = task["execution"]["result"]
                row = next(item for item in result["verification"] if item["check_id"] == "experiment.counter")
                if changed == "evidence":
                    self.assertEqual((row["status"], row["evidence"]), ("passed", ""))
                elif changed == "skipped":
                    self.assertEqual(row["status"], "skipped")
                else:
                    self.assertIn("新的当前实现缺口必须继续保留", result["blockers"])
                self.assertFalse(task["verification"]["approved"])
                self.assertFalse(task["git"]["committed"])
                self.assertEqual([call["phase"] for call in state["calls"]].count("execution"), 1)


if __name__ == "__main__":
    unittest.main()
