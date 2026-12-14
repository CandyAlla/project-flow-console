"""Receipt-backed progress gets one status pass, never an alias or a waiver."""
from __future__ import annotations

import copy
import hashlib
import unittest
from unittest import mock

import post_adoption_reconciliation as reconciliation
import recovery_issue_identity
import test_recheck_fresh_verification as fresh

server = fresh.server

# Original Daily blocker shape: the colon is intentionally not parsed as scope.
DAILY = [
    ("DP-CHECK-BANK", "经DP-Q-SOURCE确认的TT源文件、Daily专用资源、Provider及Catalog注册"),
    ("DP-CHECK-MAPPING", "DailyChallengeLevelResolver、BoardTransform、Shape快照bank识别与重建"),
    ("DP-CHECK-QUOTA", "DailyChallengeService.BuildDayState、SaveService完成提交、SessionPersistence入场来源及FlowCoordinator限次跳转"),
    ("DP-CHECK-ENTRY-FAILURE", "DailyChallengeFlowCoordinator广告请求、OpenDailyChallenge、OnPresentationReady和OnOpenFailed"),
    ("DP-CHECK-ANALYTICS", "DailyChallengePanel入口解析、DailyChallengeAnalytics题库映射及Start/Fail/Suc事件参数"),
    ("DP-CHECK-OWNER", "本任务实际改动的Daily模块，以及GameView.cs、BoardView.cs、GamePanel.cs"),
    ("DP-CHECK-AB", "ABTestMgr.Pawdoku.cs、Shared.cs、Finalized.cs、ABTestEvent.cs及DebugPanel中Daily实验入口和消费者"),
    ("DP-CHECK-SCOPE", "本阶段工具记录、证据引用及最终讨论JSON"),
    ("DP-CHECK-UPGRADE-REVIEW", "任务基线b703f42ed5d01070d8e6fccc01e2ec171be66c27至候选实现的Daily题库、快照及存档读写差异"),
    ("DP-CHECK-UPGRADE-REVIEW", "任务基线541a7b2840caa511efdcdc5f73f2ee9002dd7ec5至候选实现的Daily题库、快照及存档读写差异"),
]


class ReconciliationProposalTests(unittest.TestCase):
    def fixture(self):
        rows, originals, checks, recorded = [], [], [], []
        for index, (identity, scope) in enumerate(DAILY):
            finding = identity + "；scope=" + scope + "：当前证据仍为stale，本轮定向检查未覆盖。"
            old_id = "legacy-" + hashlib.sha256(finding.encode()).hexdigest()[:20]
            originals.append({"id": old_id, "finding": finding})
            checks.append({"id": old_id, "finding": finding + "仍待登记当前有效绑定。",
                           "status": "actionable", "evidence": ["original remains"], "next_action": "登记证据"})
            rows.append({"check_id": identity, "scope": scope, "record_id": "record-" + str(index),
                         "route": "passed" if index < 8 else "blocking", "status": "passed",
                         "freshness": {"status": "current" if index < 8 else "stale"},
                         "binding": {"required": True, "phase": "implementation"},
                         "reason_category": "passed" if index < 8 else "stale_evidence", "evidence": ["fixture receipt evidence"]})
            recorded.append({"check_id": identity, "scope": scope, "status": "passed",
                             "verification_context": {"run_id": "adopted" if index < 8 else "historical"}})
        previous = [{**row, "route": "blocking", "freshness": {"status": "stale"}} for row in rows]
        adoption = {"runId": "adopted", "checks": [list(pair) for pair in DAILY[:8]],
                    "closedChecks": reconciliation.closed_checks(previous, rows, recorded[:8])}
        return {"execution": {"automaticRecovery": {"generation": "g"},
                "checkResults": {"items": rows}, "result": {"verification": recorded},
                "blockerRecheck": {"status": "complete", "requestFingerprint": "request",
                    "blockers": originals, "result": {"checks": checks}, "adoptedVerification": adoption}}}

    def test_daily_eight_current_and_two_upgrade_gaps_preserve_all_legacy_ids(self):
        task = self.fixture()
        original = copy.deepcopy(task)
        state = reconciliation.proposal(task)
        self.assertEqual(len(state["payload"]["adopted_current_rows"]), 8)
        self.assertEqual(len(state["payload"]["remaining_blocking_rows"]), 2)
        self.assertEqual(len(state["payload"]["unmapped_original_issues"]), 10)
        self.assertEqual(state["payload"]["unmapped_original_issues"][0]["id"], "legacy-44018943be18a4d4d9b8")
        self.assertEqual(task, original)
        text = reconciliation.prompt(state)
        self.assertIn("verification必须为null", text)
        self.assertIn("不要重跑这些检查", text)

    def test_no_progress_stale_or_missing_receipt_and_same_generation_do_not_repeat(self):
        for kind in ("no_progress", "stale", "receipt", "same_generation", "same_adoption", "known_only"):
            task = self.fixture(); execution = task["execution"]
            if kind == "no_progress": execution["blockerRecheck"]["adoptedVerification"]["closedChecks"] = []
            elif kind == "stale":
                for row in execution["checkResults"]["items"]: row["freshness"]["status"] = "stale"
            elif kind == "receipt":
                for row in execution["result"]["verification"]: row["verification_context"]["run_id"] = "old"
            elif kind == "same_generation": execution["adoptedIssueReconciliation"] = {"generation": "g"}
            elif kind == "same_adoption":
                execution["adoptedIssueReconciliation"] = {"generation": "previous-generation", "sourceRunId": "adopted"}
            else:
                for issue, row in zip(execution["blockerRecheck"]["result"]["checks"], execution["checkResults"]["items"]):
                    issue["id"] = recovery_issue_identity.check_identity(row["check_id"], row["scope"])
            with self.subTest(kind=kind): self.assertIsNone(reconciliation.proposal(task))

    def test_actual_failed_sibling_is_never_closed_or_hidden_by_current_pass(self):
        task = self.fixture(); rows = task["execution"]["checkResults"]["items"]
        failed = {**rows[0], "status": "failed", "route": "blocking", "record_id": "independent-failure"}
        rows.append(failed)
        state = reconciliation.proposal(task)
        self.assertEqual(len(state["payload"]["adopted_current_rows"]), 7)
        self.assertIn(failed["record_id"], [row["record_id"] for row in state["payload"]["remaining_blocking_rows"]])
        self.assertEqual(failed["status"], "failed")

    def test_source_retry_refreshes_current_rows_and_completion_does_not_reactivate(self):
        task = self.fixture(); execution = task["execution"]
        state = reconciliation.proposal(task); execution["adoptedIssueReconciliation"] = state
        execution["blockerRecheck"] = {"status": "error", "postAdoptionReconciliation": state["adoptionFingerprint"]}
        for row in execution["checkResults"]["items"]:
            row.update(route="blocking", freshness={"status": "stale"})
        refreshed = reconciliation.supplement(task)
        self.assertEqual(refreshed["payload"]["adopted_current_rows"], [])
        self.assertEqual(len(refreshed["payload"]["remaining_blocking_rows"]), 10)
        execution["blockerRecheck"]["status"] = "complete"
        self.assertIsNone(reconciliation.supplement(task))

    def test_supplement_cannot_manufacture_new_verification(self):
        with self.assertRaises(ValueError):
            reconciliation.validate_report({"verification": [{"status": "passed"}]}, {"active": True})
        reconciliation.validate_report({"verification": None}, {"active": True})


class ReconciliationFlowTests(unittest.TestCase):
    setUp = fresh.RecheckFreshVerificationTests.setUp
    seed = fresh.RecheckFreshVerificationTests.seed
    response = fresh.RecheckFreshVerificationTests.response

    def mixed_seed(self):
        task_id = self.seed(); task = server.TASKS[task_id]
        originals = [name + "；scope=" + name + " path：当前证据仍为stale，本轮定向检查未覆盖。" for name in ("a", "b")]
        task["execution"]["result"]["blockers"] = originals
        task["execution"]["completionBlockers"] += originals
        return task_id

    def run_report(self, task_id, calls, *, real_failure=False, defect=False):
        calls.append(server.TASKS[task_id]["execution"]["blockerRecheck"].copy())
        if len(calls) == 1:
            result, _ = self.response(task_id)
            for item in result["checks"]:
                item.update(status="actionable", next_action="登记当前有效绑定")
            if real_failure: result["verification"][1]["status"] = "failed"
            return result, None
        self.assertEqual(len(calls), 2)
        report = server.TASKS[task_id]["execution"]["blockerRecheck"]
        self.assertTrue(report.get("postAdoptionReconciliation"))
        return {"can_continue": True, "summary": "Current receipt records settle old registration claims",
                "rule_contract_digest": server.task_rules.current_digest(server.TASKS[task_id]), "verification": None,
                "checks": [{"id": item["id"], "finding": item["finding"],
                            "status": "actionable" if defect else "resolved",
                            "evidence": ["Current a path and b path ledger receipts already recorded; original text checked"],
                            "next_action": "A distinct source defect still needs repair" if defect else ""}
                           for item in report["blockers"]]}, None

    def test_mixed_legacy_registration_gets_one_readonly_pass_before_review_without_implementation(self):
        task_id = self.mixed_seed(); calls = []
        with mock.patch.object(server, "run_codex_structured", side_effect=lambda *a, **k: self.run_report(task_id, calls)) as classify, \
                mock.patch.object(server, "run_implementation") as implement, \
                mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": [],
                    "rule_contract_digest": server.task_rules.current_digest(server.TASKS[task_id])}) as review:
            server.execution_job(task_id, "")
        self.assertEqual(classify.call_count, 2)
        implement.assert_not_called(); review.assert_called_once()
        self.assertEqual(server.TASKS[task_id]["stage"], "verify")
        self.assertEqual(server.TASKS[task_id]["execution"]["automaticRecovery"]["checks"], 1)
        self.assertFalse(server.TASKS[task_id]["verification"]["approved"])

    def test_true_failed_and_unresolved_defect_survive_and_attempt_does_not_repeat(self):
        for kind in ("failed", "defect"):
            with self.subTest(kind=kind):
                task_id = self.mixed_seed(); calls = []
                with mock.patch.object(server, "run_codex_structured", side_effect=lambda *a, **k:
                        self.run_report(task_id, calls, real_failure=kind == "failed", defect=kind == "defect")):
                    # A fresh failed check needs real evidence even when the model
                    # labels the old registration issue resolved. A classified
                    # local defect can proceed to implementation, never to Review.
                    self.assertEqual(server.recheck_execution_blockers(task_id, ""), kind == "defect")
                if kind == "failed":
                    self.assertEqual(server.TASKS[task_id]["execution"]["status"], "needs_attention")
                self.assertEqual(len(calls), 2)
                self.assertFalse(server.prepare_adopted_issue_reconciliation(task_id))
                with mock.patch.object(server, "run_review") as review:
                    self.assertFalse(server.resume_rechecked_verification(task_id))
                review.assert_not_called()
                if kind == "failed":
                    self.assertTrue(any(row["status"] == "failed" for row in server.TASKS[task_id]["execution"]["result"]["verification"]))

    def test_existing_classification_budget_is_not_extended(self):
        task_id = self.mixed_seed(); calls = []
        automatic = server.TASKS[task_id]["execution"]["automaticRecovery"]
        automatic["checks"] = server.recovery_progress.check_limit(automatic)
        with mock.patch.object(server, "run_codex_structured", side_effect=lambda *a, **k: self.run_report(task_id, calls)):
            self.assertTrue(server.recheck_execution_blockers(task_id, ""))
        self.assertEqual(len(calls), 1)
        self.assertNotIn("adoptedIssueReconciliation", server.TASKS[task_id]["execution"])
        self.assertEqual(automatic["repairs"], 0)

    def test_new_user_input_during_supplement_rejects_old_status_but_keeps_adopted_ledger(self):
        task_id = self.mixed_seed(); calls = []
        def response(*args, **kwargs):
            result = self.run_report(task_id, calls)
            if len(calls) == 2:
                server.blocker_recovery.record_user_input(server.TASKS[task_id], source="execution",
                    note="A distinct newly reported defect must remain", created_at="2026-11-06T12:00:00+08:00")
            return result
        with mock.patch.object(server, "run_codex_structured", side_effect=response):
            with self.assertRaises(server.WorkflowError):
                server.recheck_execution_blockers(task_id, "")
        current = server.TASKS[task_id]
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(row["status"] == "passed" for row in current["execution"]["result"]["verification"]))
        self.assertEqual(current["execution"]["blockerRecheck"]["status"], "error")
        self.assertFalse(current["verification"]["approved"])


if __name__ == "__main__":
    unittest.main()
