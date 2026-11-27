"""Every recheck variant obeys current server rows without losing raw reports."""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_baseline_log_recovery as baseline
import test_recheck_fresh_verification as fresh

server = fresh.server


def classified(task_id, status):
    task = server.TASKS[task_id]
    blockers = task["execution"]["blockerRecheck"]["blockers"]
    report = {"can_continue": status != "open", "summary": "A classification-only report",
              "checks": [{**item, "status": status, "evidence": ["model classification before server projection"],
                          "next_action": "Keep investigating" if status == "open" else ""} for item in blockers],
              "verification": None}
    if server.task_rules.current_digest(task):
        report["rule_contract_digest"] = server.task_rules.current_digest(task)
    return report, None


class CurrentProjectionAuthorityTests(unittest.TestCase):
    setUp = fresh.RecheckFreshVerificationTests.setUp
    seed = fresh.RecheckFreshVerificationTests.seed
    response = fresh.RecheckFreshVerificationTests.response

    def test_recheck_delivers_configured_deadlines_to_the_read_only_runner(self):
        task_id = self.seed()
        original = copy.deepcopy(server.TASKS[task_id]["execution"]["result"])
        with mock.patch.object(server, "BLOCKER_RECHECK_IDLE_TIMEOUT_SECONDS", 613), \
                mock.patch.object(server, "BLOCKER_RECHECK_HARD_TIMEOUT_SECONDS", 1823), \
                mock.patch.object(server, "run_codex_structured",
                                  side_effect=lambda *a, **k: classified(task_id, "open")) as runner:
            self.assertFalse(server.recheck_execution_blockers(task_id, ""))
        args, kwargs = runner.call_args
        self.assertEqual(args[2][args[2].index("--sandbox") + 1], "read-only")
        self.assertEqual(kwargs["timeout_seconds"], 613)
        self.assertEqual(kwargs["hard_timeout_seconds"], 1823)
        self.assertIs(kwargs["progress_timeout"], True)
        self.assertEqual(server.TASKS[task_id]["execution"]["result"], original)
        self.assertFalse(server.TASKS[task_id]["verification"]["approved"])

    def test_current_pass_overrides_wrong_open_even_without_new_verification(self):
        task_id = self.seed()
        with mock.patch.object(server, "run_codex_structured", side_effect=lambda *a, **k: self.response(task_id)):
            self.assertTrue(server.recheck_execution_blockers(task_id, ""))
        task = server.TASKS[task_id]
        task["execution"].update(forceBlockerRecheck=True, recheckBlockers=True)
        before = copy.deepcopy(task["execution"]["result"])
        def wrong_open(*args, **kwargs):
            prompt = args[2][-1]
            self.assertIn(server.check_results.approved_criteria_instruction(), prompt)
            return classified(task_id, "open")
        with mock.patch.object(server, "run_codex_structured", side_effect=wrong_open):
            self.assertTrue(server.recheck_execution_blockers(task_id, ""))
        recheck = task["execution"]["blockerRecheck"]
        self.assertFalse(recheck["reportedResult"]["can_continue"])
        self.assertTrue(all(item["status"] == "open" for item in recheck["reportedResult"]["checks"]))
        self.assertTrue(all(item["status"] == "resolved" for item in recheck["result"]["checks"]))
        self.assertEqual(task["execution"]["result"], before)
        self.assertFalse(task["verification"]["approved"])

    def test_true_failure_reopens_optimistic_resolution_without_new_verification(self):
        task_id = self.seed()
        before = copy.deepcopy(server.TASKS[task_id]["execution"]["result"])
        with mock.patch.object(server, "run_codex_structured", side_effect=lambda *a, **k: classified(task_id, "resolved")):
            self.assertFalse(server.recheck_execution_blockers(task_id, ""))
        task = server.TASKS[task_id]
        recheck = task["execution"]["blockerRecheck"]
        self.assertTrue(all(item["status"] == "resolved" for item in recheck["reportedResult"]["checks"]))
        self.assertTrue(all(item["status"] == "open" for item in recheck["result"]["checks"]))
        self.assertFalse(recheck["result"]["can_continue"])
        self.assertEqual(task["execution"]["result"], before)
        with mock.patch.object(server, "run_review") as review:
            self.assertFalse(server.resume_rechecked_verification(task_id))
        review.assert_not_called()

    def test_explicit_actionable_fix_still_resumes_implementation(self):
        task_id = self.seed()
        before = copy.deepcopy(server.TASKS[task_id]["execution"]["result"])
        def actionable(*args, **kwargs):
            report, thread = classified(task_id, "actionable")
            for issue in report["checks"]:
                issue["next_action"] = "Repair the identified source defect and rerun this check"
            return report, thread
        with mock.patch.object(server, "run_codex_structured", side_effect=actionable):
            self.assertTrue(server.recheck_execution_blockers(task_id, ""))
        task = server.TASKS[task_id]
        self.assertEqual(task["execution"]["result"], before)
        self.assertTrue(all(item["status"] == "actionable"
                            for item in task["execution"]["blockerRecheck"]["result"]["checks"]))
        self.assertFalse(task["verification"]["approved"])

    def test_guidance_does_not_change_required_contract_or_pass_skipped_checks(self):
        task_id = self.seed(); task = server.TASKS[task_id]
        before = copy.deepcopy(task)
        for acceptance_fix in (False, True):
            text = server.execution_completion_instruction(task, acceptance_fix=acceptance_fix)
            self.assertIn(server.check_results.approved_criteria_instruction(), text)
            self.assertIn("不得额外把C#编译、Unity运行", text)
            self.assertIn("不修改phase、required或通过标准", text)
            self.assertIn("缺历史包或人工结果留到acceptance", text)
        self.assertEqual(task, before)
        result = copy.deepcopy(task["execution"]["result"])
        for row in result["verification"]:
            row.update(status="skipped", evidence="", result="Actual required evidence not yet available")
        self.assertTrue(server.blocking_verification_checks(task, result))
        self.assertTrue(all(row["route"] == "blocking" for row in task["execution"]["checkResults"]["items"]))


class CurrentObservedNoticeTests(unittest.TestCase):
    def setUp(self):
        self.fixture = baseline.BaselineLogRecoveryTests(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.addCleanup(self.fixture.tearDown)

    def test_real_server_notice_closes_only_exact_known_open_and_keeps_failed_history(self):
        for variant in ("known_only", "unknown", "real_failure"):
            with self.subTest(variant=variant):
                task_id = self.fixture.seed_completed_recheck(extra_failure=variant == "real_failure")
                task = server.TASKS[task_id]; execution = task["execution"]
                server.blocking_verification_checks(task, execution["result"])
                rows = execution["checkResults"]["items"]
                originals = [{"id": row["recovery_issue_id"], "finding": server.check_results.blocker_message(row)}
                             for row in rows if row.get("status") == "failed"]
                if variant == "unknown":
                    originals.append({"id": "independent-product-incident", "finding": "An unrelated source defect remains"})
                execution.update(blockerRecheck={}, forceBlockerRecheck=True, recheckBlockers=True,
                                 completionBlockers=[item["id"] + ": " + item["finding"] for item in originals])
                before = copy.deepcopy(execution["result"])
                with mock.patch.object(server, "run_codex_structured", side_effect=lambda *a, **k: classified(task_id, "open")):
                    self.assertEqual(server.recheck_execution_blockers(task_id, ""), variant == "known_only")
                report = task["execution"]["blockerRecheck"]
                self.assertTrue(all(item["status"] == "open" for item in report["reportedResult"]["checks"]))
                observed = {row["recovery_issue_id"] for row in task["execution"]["checkResults"]["items"] if row["route"] == "notice"}
                for check in report["result"]["checks"]:
                    self.assertEqual(check["status"], "resolved" if check["id"] in observed else "open")
                self.assertEqual(task["execution"]["result"], before)
                self.assertFalse(task["verification"]["approved"])


if __name__ == "__main__":
    unittest.main()
