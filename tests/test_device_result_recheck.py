import copy
import unittest
from pathlib import Path
from unittest import mock

import device_acceptance
import device_automation
import device_model
import director_execution
import director_scheduler
from test_device_automation import png
import test_director_scheduler as scheduler_fixture
import test_post_commit_acceptance as device_fixture


server = device_fixture.server


class DeviceResultRecheckTests(unittest.TestCase):
    def setUp(self):
        self.fixture = device_fixture.PostCommitAcceptanceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.task_id = self.fixture.task_id
        self.task = self.fixture.seed_committed()
        self.task["acceptancePlatforms"] = ["android"]
        self.failure = {"check_id": "reward.claim", "scope": "task", "check": "奖励到账",
                        "status": "failed", "result": "领取后余额未增加", "evidence": "fixture assertion failed"}

    def post(self, payload):
        handler = server.WorkflowHandler.__new__(server.WorkflowHandler)
        handler.host_allowed = handler.token_allowed = lambda: True
        handler.path = f"/api/tasks/{self.task_id}/device-acceptance/recheck-result"
        handler.read_json = lambda: payload
        handler.send_json = mock.Mock()
        handler.send_error_json = mock.Mock()
        handler.do_POST()
        return handler

    def test_late_business_failure_blocks_approval_and_same_runs_recover_without_a_device(self):
        def suite(config, cases, evidence_dir, decide, emit, cancelled):
            with server.mutate_task(self.task_id) as live:
                live["execution"]["result"]["verification"].append(self.failure.copy())
            screen = Path(evidence_dir) / "observed.png"
            screen.write_bytes(png())
            return {"status": "passed", "cases": [{"index": 0, "status": "passed",
                    "evidence": [{"type": "screenshot", "path": str(screen)}]}]}

        with mock.patch.object(device_model, "Decider", return_value=mock.Mock()), \
                mock.patch.object(device_automation, "run_suite", side_effect=suite) as run_suite, \
                mock.patch.object(server, "launch_job") as launch:
            server.start_device_acceptance(self.task_id, self.fixture.start_payload())
            launch.call_args.args[2]()
            self.assertEqual(run_suite.call_count, 1)
            self.assertFalse(self.task["verification"]["approved"])
            self.assertEqual(self.task["deviceAcceptance"]["status"], "waiting_implementation")
            self.assertIn("reward.claim", self.task["deviceAcceptance"]["error"])
            self.assertIn("暂不能批准任务验收", self.task["deviceAcceptance"]["error"])
            runs = copy.deepcopy(self.task["deviceAcceptance"]["runs"])
            self.assertEqual(runs[0]["status"], "passed")
            self.assertEqual(self.task["execution"]["result"]["verification"][-1], self.failure)
            with self.assertRaisesRegex(server.WorkflowError, "reward.claim"):
                director_execution._step(server, server.get_task_state_copy(self.task_id), lambda: True)
            binding = device_acceptance.result_binding(self.task)
            self.post({**binding, "runIds": ["old-run"]}).send_error_json.assert_called_once()
            self.post({**binding, "revision": binding["revision"] + 1}).send_error_json.assert_called_once()
            self.post({**binding, "caseDigest": "old-cases"}).send_error_json.assert_called_once()
            self.post({**binding, "commitId": "old-commit"}).send_error_json.assert_called_once()
            with server.mutate_task(self.task_id) as live:
                live["execution"]["result"]["verification"][-1].update(status="passed", result="复查到账")
            response = self.post(binding)
            response.send_error_json.assert_not_called()
            self.assertTrue(response.send_json.call_args.args[0]["task"]["verification"]["approved"])
            self.assertEqual(self.task["deviceAcceptance"]["runs"], runs)
            self.assertEqual(self.task["verification"]["runIds"], binding["runIds"])
            self.assertEqual(director_execution._step(server, server.get_task_state_copy(self.task_id), lambda: True)[0],
                             "completed")
            self.assertEqual(launch.call_count, 1)
            self.assertEqual(run_suite.call_count, 1)

    def test_director_revokes_old_receipt_and_idempotent_recheck_preserves_knowledge_and_bugfix(self):
        self.fixture.add_run(self.task, "android")
        self.task["bugfix"]["status"] = "verify"
        device_acceptance.recompute(server, self.task)
        self.assertTrue(self.task["verification"]["approved"])
        self.task["stage"] = "knowledge"
        before = copy.deepcopy(self.task)
        result = self.post(device_acceptance.result_binding(self.task))
        result.send_error_json.assert_not_called()
        self.assertEqual(self.task, before)
        self.task["execution"]["result"]["verification"].append(self.failure)
        with self.assertRaisesRegex(server.WorkflowError, "reward.claim"):
            director_execution._acceptance(server, self.task)
        self.assertTrue(self.task["verification"]["approved"])
        with self.assertRaisesRegex(server.WorkflowError, "reward.claim"):
            director_execution._step(server, server.get_task_state_copy(self.task_id), lambda: True)
        self.assertFalse(self.task["verification"]["approved"])
        self.assertEqual(self.task["stage"], "verify")
        self.assertEqual(self.task["bugfix"], before["bugfix"])
        self.assertEqual(self.task["deviceAcceptance"]["runs"], before["deviceAcceptance"]["runs"])
        self.task["execution"]["result"]["verification"].pop()
        self.assertEqual(director_execution._step(server, server.get_task_state_copy(self.task_id), lambda: True)[0],
                         "completed")
        self.assertTrue(self.task["verification"]["approved"])
        self.assertEqual(self.task["stage"], "knowledge")

    def test_recheck_rejects_changed_receipt_manual_approval_and_concurrent_task_update(self):
        self.fixture.add_run(self.task, "android")
        device_acceptance.recompute(server, self.task)
        binding = device_acceptance.result_binding(self.task)
        with mock.patch.dict(self.task["verification"], source="manual"), mock.patch.dict(self.task, stage="knowledge"):
            self.post(binding).send_error_json.assert_called_once()
            self.assertEqual(self.task["verification"]["source"], "manual")
        with mock.patch.dict(self.task["verification"], runIds=["previous-device-run"]):
            self.post(binding).send_error_json.assert_called_once()
            self.assertEqual(self.task["verification"]["runIds"], ["previous-device-run"])
        compute = device_acceptance.recompute
        def compute_during_update(c, candidate, **options):
            self.assertFalse(server.LOCK._is_owned())
            compute(c, candidate, **options)
            with server.mutate_task(self.task_id) as live:
                live["execution"]["result"]["verification"].append(self.failure)
        with mock.patch.object(device_acceptance, "recompute", side_effect=compute_during_update):
            self.post(binding).send_error_json.assert_called_once()
        self.assertEqual(self.task["execution"]["result"]["verification"][-1], self.failure)

    def test_cached_selected_device_completion_rechecks_and_recovers_in_the_version_queue(self):
        queue = scheduler_fixture.VersionDispatchTests()
        queue.setUp()
        self.addCleanup(queue.doCleanups)
        queue.settings(enabled=True)
        queue.select(queue.a, True)
        queue.select(queue.c, True)
        queue.outcomes.update({queue.a: "completed", queue.c: "completed"})
        queue.tick()
        self.task_id = queue.ids[queue.a]
        self.fixture.task_id = self.task_id
        self.task["id"] = self.task_id
        server.TASKS[self.task_id] = self.task
        self.fixture.add_run(self.task, "android")
        device_acceptance.recompute(server, self.task)
        self.task["updatedAt"] = "2020-01-01T00:00:00Z"
        self.task["execution"]["result"]["verification"].append(self.failure)
        def tick():
            director_scheduler.dispatch_version(server, queue.store, queue.manager, queue.project, queue.version,
                                                lambda: queue.analysis, director_execution.advance)
            return {row["requirementId"]: row for row in queue.snapshot()["items"]}
        rows = tick()
        self.assertEqual(rows[queue.a]["status"], "blocked", rows[queue.a]["reason"])
        self.assertIn("reward.claim", rows[queue.a]["reason"])
        self.assertFalse(self.task["verification"]["approved"])
        self.assertEqual(rows[queue.c]["status"], "completed")
        runs = copy.deepcopy(self.task["deviceAcceptance"]["runs"])
        self.task["execution"]["result"]["verification"].pop()
        self.assertEqual(tick()[queue.a]["status"], "completed")
        self.assertTrue(self.task["verification"]["approved"])
        self.assertEqual(self.task["deviceAcceptance"]["runs"], runs)
