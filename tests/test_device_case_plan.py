from __future__ import annotations

import copy
import unittest
from unittest import mock

import device_acceptance
import device_case_plan
import test_post_commit_acceptance as fixture

server = fixture.server


class DeviceCasePlanTests(unittest.TestCase):
    setUp = fixture.PostCommitAcceptanceTests.setUp
    git = fixture.PostCommitAcceptanceTests.git
    seed = fixture.PostCommitAcceptanceTests.seed
    seed_committed = fixture.PostCommitAcceptanceTests.seed_committed
    start_payload = fixture.PostCommitAcceptanceTests.start_payload
    add_run = fixture.PostCommitAcceptanceTests.add_run

    def ready(self):
        task = self.seed_committed()
        original = task["execution"]["result"]["manual_cases"][0]
        task["execution"]["result"]["manual_cases"] = [
            {**copy.deepcopy(original), "title": "明确目标"},
            {**copy.deepcopy(original), "title": "同目标复验", "issue_id": "UI-1"},
            {**copy.deepcopy(original), "title": "存储故障注入"},
        ]
        task["execution"]["result"]["issues"] = [
            {"id": "UI-1", "status": "pending_verification", "finding": "待复验", "next_action": "检查目标", "evidence": ["implemented"]}]
        source = device_acceptance.cases_for(task)
        def case(identity, indexes, readiness):
            return {"id": identity, "sourceIndexes": indexes, "title": identity, "required": True,
                    "priority": "P0", "precondition": "已安装应用", "steps": ["检查指定目标"],
                    "expected": "目标文字完整", "log_filters": [], "expected_logs": [], "failure_signals": [],
                    "automation": {"readiness": readiness, "missingPrerequisites": [] if readiness == "ready" else ["需要受控中断样本"],
                                   "target": {"description": "回流残局", "requiredTexts": ["回流残局"], "forbiddenTargets": ["排行榜"]}}}
        payload = {"schemaVersion": 1, "sourceDigest": device_case_plan.digest(source),
                   "cases": [case("UI", [0, 1], "ready"), case("STORE", [2], "needs_setup")]}
        return task, payload

    def test_explicit_apply_preserves_sources_issues_and_old_run_without_approval(self):
        task, payload = self.ready()
        old = self.add_run(task, "android")
        originals = device_acceptance.cases_for(task)
        old_copy = copy.deepcopy(old)
        result = device_case_plan.apply(server, self.task_id, payload)
        self.assertEqual(len(result["execution"]["result"]["manual_cases"]), 2)
        plan = task["deviceAcceptance"]["casePlan"]
        self.assertEqual(plan["originalCases"], originals)
        self.assertEqual(plan["preparedCaseDigest"], device_acceptance.case_digest(task))
        self.assertEqual(task["deviceAcceptance"]["runs"][0], old_copy)
        self.assertEqual(task["execution"]["result"]["issues"][0]["status"], "pending_verification")
        self.assertEqual(task["execution"]["result"]["manual_cases"][0]["issue_ids"], ["UI-1"])
        self.assertFalse(task["verification"]["approved"])
        self.assertEqual(device_acceptance.latest_runs(task), {})

    def test_missing_source_required_downgrade_and_stale_mapping_rejected_without_mutation(self):
        for kind in ("missing", "optional", "stale", "ready-with-missing", "empty-target", "duplicate-id", "bool-index"):
            task, payload = self.ready()
            if kind == "missing": payload["cases"][0]["sourceIndexes"] = [0]
            elif kind == "optional": payload["cases"][1]["required"] = False
            elif kind == "stale": payload["sourceDigest"] = "old"
            elif kind == "ready-with-missing": payload["cases"][0]["automation"]["missingPrerequisites"] = ["missing"]
            elif kind == "empty-target": payload["cases"][0]["automation"]["target"]["requiredTexts"] = []
            elif kind == "duplicate-id": payload["cases"][1]["id"] = "UI"
            elif kind == "bool-index": payload["cases"][0]["sourceIndexes"] = [True, 0]
            before = copy.deepcopy(task)
            with self.subTest(kind=kind), self.assertRaises(server.WorkflowError):
                device_case_plan.apply(server, self.task_id, payload)
            self.assertEqual(task, before)

    def test_active_and_default_manual_tasks_cannot_be_rewritten(self):
        for key, value in (("activeJob", "deviceAcceptance"), ("jobState", "queued"), ("acceptanceMode", "manual_before_commit"),
                           ("stage", "execute"), ("git", {"committed": False})):
            task, payload = self.ready()
            task[key] = value
            with self.assertRaises(server.WorkflowError):
                device_case_plan.apply(server, self.task_id, payload)

    def test_repeated_preparation_keeps_merged_issue_identity_and_full_history(self):
        task, payload = self.ready()
        device_case_plan.apply(server, self.task_id, payload)
        sources = device_acceptance.cases_for(task)
        payload["sourceDigest"] = device_case_plan.digest(sources)
        payload["cases"][0]["sourceIndexes"] = [0]
        payload["cases"][1]["sourceIndexes"] = [1]
        device_case_plan.apply(server, self.task_id, payload)
        self.assertEqual(device_acceptance.cases_for(task)[0]["issue_ids"], ["UI-1"])
        self.assertEqual(len(task["deviceAcceptance"]["casePlanHistory"][0]["originalCases"]), 3)

    def test_default_task_selection_is_unchanged(self):
        task, _ = self.ready()
        self.assertEqual(device_case_plan.selection(task, {}), ([0, 1, 2], False))
        self.assertEqual(device_case_plan.selection(task, {"caseIndexes": [0]}), ([0], True))

    def test_prepared_default_only_runs_ready_and_keeps_missing_requirements(self):
        task, payload = self.ready()
        device_case_plan.apply(server, self.task_id, payload)
        with mock.patch.object(server, "launch_job") as launch:
            result = server.start_device_acceptance(self.task_id, self.start_payload())
        run = result["deviceAcceptance"]["runs"][-1]
        self.assertEqual(run["selectedCaseIndexes"], [0])
        self.assertEqual(run["caseScope"], "subset")
        self.assertEqual(run["cases"][1]["status"], "not_run")
        self.assertIn("受控中断样本", run["cases"][1]["reason"])
        self.assertTrue(run["cases"][1]["required"])
        launch.assert_called_once()

    def test_unready_selection_and_changed_plan_stop_before_device_discovery(self):
        import device_discovery
        for stale in (False, True):
            task, payload = self.ready()
            device_case_plan.apply(server, self.task_id, payload)
            if stale: task["execution"]["result"]["manual_cases"][0]["title"] = "changed"
            with mock.patch.object(device_discovery, "prepare") as prepare, mock.patch.object(server, "launch_job") as launch:
                with self.assertRaises(server.WorkflowError):
                    server.start_device_acceptance(self.task_id, {**self.start_payload(), "selectionMode": "connected", "caseIndexes": [0] if stale else [1]})
                prepare.assert_not_called()
                launch.assert_not_called()

    def test_ready_only_pass_cannot_close_all_acceptance_or_issues(self):
        task, payload = self.ready()
        device_case_plan.apply(server, self.task_id, payload)
        for platform in ("android", "ios"):
            run = self.add_run(task, platform)
            run.update({"caseScope": "subset", "selectedCaseIndexes": [0]})
        device_acceptance.recompute(server, task)
        self.assertFalse(task["verification"]["approved"])
        self.assertEqual(task["execution"]["result"]["issues"][0]["status"], "pending_verification")


if __name__ == "__main__":
    unittest.main()
