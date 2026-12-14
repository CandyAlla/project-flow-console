from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import unittest
from unittest import mock

import historical_check_sources
import blocker_recovery
import task_rules
import test_controller as controller


class HistoricalSourceEvidenceTests(unittest.TestCase):
    def setUp(self):
        controller.ControllerTests.setUp(self)
        self.task_id = controller.ControllerTests.seed_execution_task(self)
        self.task = controller.server.TASKS[self.task_id]
        self.source = self.repo / "src/saves/Save.cs"
        self.source.parent.mkdir(parents=True)
        self.source.write_text("historical source\n")
        controller.run(["git", "add", "src"], self.repo)
        controller.run(["git", "commit", "-qm", "original source"], self.repo)
        self.head = controller.server.git_status(self.repo)["head"]
        controller.run(["git", "tag", "1.0.0-ios"], self.repo)

    def tearDown(self):
        controller.ControllerTests.tearDown(self)

    def approve(self, *, legacy=False):
        check = {"check_id": "SAVE", "rule_ids": ["R"], "scope": "历史版本源码对照", "phase": "implementation",
                 "required": True, "pass_criteria": "读取历史版本，并独立审查当前候选"}
        if not legacy:
            check["historical_sources"] = {"revisions": ["task_start"], "paths": ["src/saves/Save.cs"]}
        rule = {"id": "R", "statement": "preserve saves", "applies_to": ["save"], "excludes": [],
                "expected_behavior": "preserve historical format", "source": "saves/Save.cs:1"}
        task_rules.update_from_discussion(self.task, {"rule_contract": {"rules": [rule], "checks": [check]}}, "now")
        self.task["plan"]["ruleContractDigest"] = task_rules.plan_binding(self.task)
        task_rules.confirm(self.task, "now")

    def collect(self):
        return controller.server.prepare_historical_check_sources(controller.server.get_task_state_copy(self.task_id))

    def receipt(self):
        row, = self.task["execution"]["historicalCheckSources"]
        path = Path(row["receipt"])
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), path.stem)
        return path, json.loads(path.read_text())

    def test_worktree_ready_collects_then_normal_worker_receives_same_fixed_objects(self):
        self.approve()
        checkout = self.root / "linked"
        controller.run(["git", "worktree", "add", "-qb", "fixture", str(checkout), self.head], self.repo)
        self.task["worktree"].update(imported=True, path=str(checkout), branch="fixture")
        self.task["plan"]["mode"] = "direct"
        self.task["plan"]["draftPath"] = str(self.repo / "plan.md")
        (self.repo / "plan.md").write_text("# Plan")
        with mock.patch.object(controller.server, "add_job_log"):
            controller.server.worktree_job(self.task_id)
        path, original = self.receipt()
        self.assertEqual(original["task_id"], self.task_id)
        self.assertEqual(original["scope"], "历史版本源码对照")
        self.assertEqual(original["observations"][self.head]["src/saves/Save.cs"],
                         ["100644", hashlib.sha256(b"historical source\n").hexdigest()])
        self.assertIsNone(self.task["execution"]["result"])
        (checkout / "src/saves/Save.cs").write_text("different candidate")
        controller.run(["git", "commit", "-qam", "new candidate"], checkout)
        (checkout / "src/saves/Save.cs").write_text("working tree changed again")
        class StopBeforeModel(Exception):
            pass
        with (mock.patch.object(controller.server, "run_implementation", side_effect=StopBeforeModel) as run,
              mock.patch.object(historical_check_sources.check_dependencies, "manifest", side_effect=AssertionError("already read"))):
            with self.assertRaises(StopBeforeModel):
                controller.server.run_tracked_implementation(self.task_id,
                    controller.server.worktree_change_snapshot(checkout), "run")
        self.assertIn(str(path), run.call_args.args[1])
        self.assertEqual(self.receipt()[1], original)

    def test_legacy_checkout_requires_pinned_start_and_reads_old_tags_without_using_candidate(self):
        self.approve(legacy=True)
        self.task["execution"]["result"] = {"verification": [{"check_id": "SAVE", "status": "failed"}]}
        self.task["worktree"]["base"] = "main"
        self.assertIn("缺少可核实的固定历史提交", self.collect())
        self.assertEqual(self.receipt()[1]["observations"], {})
        self.task["execution"]["initialCheckHead"] = self.head
        self.source.write_text("new content")
        self.collect()
        _, current = self.receipt()
        self.assertEqual(current["refs"]["1.0.0-ios"], self.head)
        self.assertEqual(current["observations"][self.head]["src/saves/Save.cs"][1],
                         hashlib.sha256(b"historical source\n").hexdigest())
        self.assertEqual(self.task["execution"]["result"]["verification"][0]["status"], "failed")

    def test_old_contract_preserves_plan_citations_and_keeps_two_historical_uses_distinct(self):
        self.approve(legacy=True)
        self.source.write_text("migration comparison")
        controller.run(["git", "commit", "-qam", "second source"], self.repo)
        second = controller.server.git_status(self.repo)["head"]
        self.task["plan"]["markdown"] = (f"工具依据 {self.head}；历史迁移依据 {second}。\n"
                                         f"从 {self.head[:8]} 读取检查器；从 {second[:8]} 核对迁移数据。")
        self.collect()
        _, record = self.receipt()
        self.assertEqual(set(record["observations"]), {self.head, second})
        self.assertIn(f"从 {self.head[:8]} 读取检查器", record["plan_citations"][self.head])
        self.assertIn(f"从 {second[:8]} 核对迁移数据", record["plan_citations"][second])
        self.assertEqual(record["observations"][second]["src/saves/Save.cs"][1],
                         hashlib.sha256(b"migration comparison").hexdigest())

    def test_other_task_stale_or_corrupt_receipt_cannot_supply_source_evidence(self):
        self.approve()
        self.task["execution"]["initialCheckHead"] = self.head
        self.collect()
        path, record = self.receipt()
        path.write_text('{"spoof":"passed"}')
        self.collect()
        self.assertEqual(self.receipt()[1], record)
        task = copy.deepcopy(self.task)
        task["id"] = "unrelated"
        with mock.patch.object(historical_check_sources.check_dependencies, "manifest",
                               wraps=historical_check_sources.check_dependencies.manifest) as read:
            observations = historical_check_sources.collect(historical_check_sources.requests(task), path.parent,
                                                            previous=self.task["execution"]["historicalCheckSources"])
        self.assertEqual(read.call_count, 1)
        self.assertNotEqual(observations[0]["receipt"], str(path))
        self.task["plan"]["approved"] = False
        self.assertEqual(self.collect(), "")

    def test_new_source_receipt_invalidates_old_wait_and_subsequent_recheck_is_stable(self):
        self.approve(legacy=True)
        self.task["execution"].update(initialCheckHead=self.head, checkResults={"items": [
            {"check_id": "SAVE", "scope": "历史版本源码对照", "route": "blocking"}]})
        context = controller.server.execution_recheck_context(self.task, controller.server.git_status(self.repo))
        previous = blocker_recovery.recheck_fingerprint(self.task, context)
        waiting = controller.server.automatic_recovery_fingerprint(self.task)
        with mock.patch.object(historical_check_sources, "recovery_basis", return_value=[]):
            self.assertNotEqual(waiting, controller.server.automatic_recovery_fingerprint(self.task))
        self.collect()
        ready = blocker_recovery.recheck_fingerprint(self.task, context)
        self.assertNotEqual(previous, ready)
        self.collect()
        self.assertEqual(ready, blocker_recovery.recheck_fingerprint(self.task, context))
        self.assertEqual(waiting, controller.server.automatic_recovery_fingerprint(self.task))
        controller.run(["git", "tag", "1.1.0-android"], self.repo)
        self.assertNotEqual(waiting, controller.server.automatic_recovery_fingerprint(self.task))
        self.task["execution"]["checkResults"]["items"][0]["scope"] = "另一个范围"
        self.assertEqual([], historical_check_sources.recovery_basis(self.task))

    def saved_route_fixture(self):
        server = controller.server
        self.approve(legacy=True)
        execution = self.task["execution"]
        check = {"check_id": "SAVE", "scope": "历史版本源码对照"}
        execution.update(status="needs_attention", phase="implementation", initialCheckHead=self.head,
                         completionBlockers=["Missing current evidence"],
                         checkResults={"items": [{**check, "route": "passed"}]},
                         result={"verification": [{**check, "status": "passed", "evidence": "old evidence"}]})
        server.arm_automatic_recovery(execution, continuous=False)
        execution["automaticRecovery"]["checks"] = server.recovery_progress.MAX_CHECKS
        server.AUTO_RECOVERY_OBSERVATIONS.pop(self.task_id, None)
        self.addCleanup(server.AUTO_RECOVERY_OBSERVATIONS.pop, self.task_id, None)
        return execution

    def test_no_progress_stop_cannot_be_rearmed_by_a_historical_source_edit(self):
        server = controller.server
        execution = self.saved_route_fixture()
        server.run_automatic_execution_recovery(self.task_id)
        before = copy.deepcopy(execution["automaticRecovery"])
        self.assertEqual(before["stopReason"], "no_progress")
        self.source.write_text("edit after no progress\n")
        self.assertNotEqual(server.automatic_recovery_fingerprint(self.task), before["fingerprint"])
        with mock.patch.object(server, "launch_job") as launch:
            for _ in range(3):
                server.poll_automatic_execution_recovery()
            launch.assert_not_called()
        self.assertEqual(execution["automaticRecovery"], before)

    def test_wakeup_uses_saved_routes_while_execution_sees_current_evidence(self):
        server = controller.server
        execution = self.saved_route_fixture()
        # A legacy observer needs an actual external wait. A finite cycle
        # that ended without an open input instead requires explicit retry.
        execution["recovery"] = blocker_recovery.recovery_state([{
            "id": "historical-source", "status": "open", "finding": "Missing current evidence",
            "evidence": [], "next_action": "Supply the candidate save source for comparison."}])
        projected = server.get_task_copy(self.task_id)
        self.assertEqual(projected["execution"]["checkResults"]["items"][0]["route"], "blocking")
        self.assertNotEqual(server.automatic_recovery_fingerprint(projected),
                            server.automatic_recovery_fingerprint(self.task))

        server.run_automatic_execution_recovery(self.task_id)
        state = execution["automaticRecovery"]
        self.assertEqual(state["status"], "waiting_for_change")
        self.assertEqual(state["stopReason"], "external_input")
        self.assertEqual(state["fingerprint"], server.automatic_recovery_fingerprint(self.task))
        with mock.patch.object(server, "launch_job") as launch, \
                mock.patch.object(server, "run_automatic_execution_recovery") as resume:
            server.poll_automatic_execution_recovery()
            server.poll_automatic_execution_recovery()
            launch.assert_not_called()
            self.source.write_text("first edit\n")
            server.poll_automatic_execution_recovery()
            launch.assert_not_called()
            server.poll_automatic_execution_recovery()
            launch.assert_called_once()
            self.source.write_text("edit during queue\n")
            launch.call_args.args[2]()
            resume.assert_not_called()
            self.assertEqual(execution["automaticRecovery"]["status"], "waiting_for_change")
            launch.reset_mock()
            server.poll_automatic_execution_recovery()
            launch.assert_not_called()
            server.poll_automatic_execution_recovery()
            launch.assert_called_once()
            launch.call_args.args[2]()
            resume.assert_called_once_with(self.task_id)
        self.assertEqual(server.get_task_copy(self.task_id)["execution"]["checkResults"]["items"][0]["route"],
                         "blocking")


if __name__ == "__main__":
    unittest.main()
