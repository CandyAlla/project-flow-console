"""Emulator records remain reviewable but can never replace physical acceptance."""
import copy
import unittest
from unittest import mock

import device_acceptance
import device_automation
import device_discovery
import device_logviewer
import device_model
import test_device_selection_flow as selection_fixture
import test_post_commit_acceptance as fixture

server = fixture.server


class DeviceEmulatorFlowTests(unittest.TestCase):
    setUp = fixture.PostCommitAcceptanceTests.setUp
    git = fixture.PostCommitAcceptanceTests.git
    seed = fixture.PostCommitAcceptanceTests.seed
    seed_committed = fixture.PostCommitAcceptanceTests.seed_committed
    start_payload = fixture.PostCommitAcceptanceTests.start_payload
    add_run = fixture.PostCommitAcceptanceTests.add_run
    observed = selection_fixture.DeviceSelectionFlowTests.observed

    def emulator_payload(self):
        return {"selectionMode": "connected", "platform": "android", "deviceKind": "emulator",
                "deviceId": "127.0.0.1:5555", "commitId": self.base_head}

    def emulator_observed(self):
        return self.observed(platform="android", deviceKind="emulator", deviceId="127.0.0.1:5555",
            deviceName="BlueStacks Air", installedApp={"deviceKind": "emulator", "version": "1.2.3", "build": "7"})

    def test_latest_buckets_and_legacy_real_runs_do_not_shadow_each_other(self):
        task = self.seed_committed()
        real = self.add_run(task, "android")
        emulator = self.add_run(task, "android", status="failed")
        emulator["deviceKind"] = "emulator"
        self.assertEqual(device_acceptance.latest_runs(task)["android"]["id"], real["id"])
        self.assertEqual(device_acceptance.latest_runs(task, "emulator")["android"]["id"], emulator["id"])
        self.assertEqual(device_acceptance.current_run(task, emulator["id"])["id"], emulator["id"])
        self.assertEqual(device_acceptance.current_run(task, real["id"])["id"], real["id"])
        self.assertNotIn("deviceKind", real)

    def test_all_emulator_passes_never_satisfy_real_acceptance(self):
        task = self.seed_committed()
        task["acceptancePlatforms"] = ["android"]
        emulator = self.add_run(task, "android")
        emulator["deviceKind"] = "emulator"
        self.assertFalse(device_acceptance.run_passes(emulator, [0]))
        before = copy.deepcopy(task["verification"])
        device_acceptance.recompute(server, task, "emulator")
        self.assertEqual(task["verification"], before)
        self.assertEqual(task["deviceAcceptance"]["status"], "waiting_build")
        device_acceptance.recompute(server, task)
        self.assertFalse(task["verification"]["approved"])
        self.assertEqual(task["stage"], "verify")

    def test_failed_emulator_does_not_revoke_real_approval_or_resolve_issue(self):
        task = self.seed_committed()
        self.add_run(task, "android")
        self.add_run(task, "ios")
        device_acceptance.recompute(server, task)
        before = copy.deepcopy(task["verification"])
        task["execution"]["result"]["issues"] = [{"id": "emu-only", "status": "pending_verification"}]
        emulator = self.add_run(task, "android", status="failed")
        emulator["deviceKind"] = "emulator"
        device_acceptance.recompute(server, task, "emulator")
        self.assertEqual(task["verification"], before)
        self.assertEqual(task["stage"], "bugfix")
        self.assertEqual(task["deviceAcceptance"]["status"], "passed")
        self.assertEqual(task["execution"]["result"]["issues"][0]["status"], "pending_verification")

    def test_emulator_exception_review_retains_evidence_without_approving_task(self):
        task = self.seed_committed()
        emulator = self.add_run(task, "android", status="failed")
        emulator["deviceKind"] = "emulator"
        # A later physical result must not make the emulator exception unreviewable.
        self.add_run(task, "android", status="failed")
        before = copy.deepcopy(task["verification"])
        result = device_acceptance.review(server, self.task_id, {"runId": emulator["id"], "caseIndex": 0,
            "decision": "passed", "note": "复核模拟器截图，目标页面已显示。"})
        reviewed = result["deviceAcceptance"]["runs"][0]
        self.assertEqual(reviewed["status"], "passed")
        self.assertEqual(reviewed["cases"][0]["automaticStatus"], "failed")
        self.assertTrue(reviewed["cases"][0]["evidence"])
        self.assertEqual(result["verification"], before)

    def test_newer_emulator_only_supersedes_older_emulator_for_review(self):
        task = self.seed_committed()
        old = self.add_run(task, "android", status="failed")
        old["deviceKind"] = "emulator"
        new = self.add_run(task, "android", status="failed")
        new["deviceKind"] = "emulator"
        self.assertIsNone(device_acceptance.current_run(task, old["id"]))
        with self.assertRaises(server.WorkflowError):
            device_acceptance.review(server, self.task_id, {"runId": old["id"], "caseIndex": 0,
                "decision": "passed", "note": "旧记录不能覆盖当前模拟器结果。"})

    def test_connected_emulator_start_records_kind_and_preserves_real_error(self):
        task = self.seed_committed()
        task["deviceAcceptance"]["error"] = "真机日志检查仍失败"
        before = copy.deepcopy(task["verification"])
        with mock.patch.object(device_discovery, "prepare", return_value=self.emulator_observed()), \
                mock.patch.object(server, "launch_job"):
            result = server.start_device_acceptance(self.task_id, self.emulator_payload())
        self.assertEqual(result["deviceAcceptance"]["runs"][0]["deviceKind"], "emulator")
        self.assertEqual(result["deviceAcceptance"]["runs"][0]["installedApp"]["deviceKind"], "emulator")
        self.assertEqual(result["deviceAcceptance"]["error"], "真机日志检查仍失败")
        self.assertEqual(result["verification"], before)

    def test_connected_kind_mismatch_creates_no_run(self):
        task = self.seed_committed()
        with mock.patch.object(device_discovery, "prepare", return_value=self.emulator_observed()), \
                mock.patch.object(server, "launch_job") as launch:
            with self.assertRaisesRegex(server.WorkflowError, "设备类型"):
                server.start_device_acceptance(self.task_id, {**self.emulator_payload(), "deviceKind": "real"})
        launch.assert_not_called()
        self.assertEqual(task["deviceAcceptance"]["runs"], [])

    def test_manual_android_type_is_verified_and_identity_is_queued(self):
        task = self.seed_committed()
        payload = {**self.start_payload(), "deviceKind": "emulator", "deviceId": "127.0.0.1:5555"}
        values = device_acceptance.validate_request(server, task, payload)
        self.identity_check.assert_called_once_with("android", "127.0.0.1:5555", "emulator")
        self.assertEqual(values["config"]["device_kind"], "emulator")
        self.assertEqual(values["config"]["device_identity"]["deviceKind"], "emulator")
        self.identity_check.side_effect = ValueError("设备类型与当前选择不一致")
        with mock.patch.object(server, "launch_job") as launch, self.assertRaisesRegex(server.WorkflowError, "设备类型"):
            server.start_device_acceptance(self.task_id, {**payload, "deviceKind": "real"})
        launch.assert_not_called()
        self.assertEqual(task["deviceAcceptance"]["runs"], [])

    def test_queued_manual_type_change_blocks_before_runtime(self):
        self.seed_committed()
        with mock.patch.object(server, "launch_job") as launch:
            server.start_device_acceptance(self.task_id, self.start_payload())
        self.identity_check.side_effect = ValueError("设备类型与当前选择不一致")
        with mock.patch.object(device_automation, "run_suite") as suite:
            launch.call_args.args[2]()
        suite.assert_not_called()
        run = server.get_task_copy(self.task_id)["deviceAcceptance"]["runs"][0]
        self.assertEqual(run["status"], "blocked")
        self.assertIn("设备类型", run["reason"])

    def test_queued_connected_type_change_blocks_before_runtime(self):
        self.seed_committed()
        with mock.patch.object(device_discovery, "prepare", return_value=self.emulator_observed()), \
                mock.patch.object(server, "launch_job") as launch:
            server.start_device_acceptance(self.task_id, self.emulator_payload())
        changed = {**self.emulator_observed(), "deviceKind": "real"}
        with mock.patch.object(device_discovery, "prepare", return_value=changed), \
                mock.patch.object(device_automation, "run_suite") as suite:
            launch.call_args.args[2]()
        suite.assert_not_called()
        run = server.get_task_copy(self.task_id)["deviceAcceptance"]["runs"][0]
        self.assertEqual(run["status"], "blocked")
        self.assertIn("设备类型", run["reason"])

    def test_mcp_emulator_worker_preserves_logviewer_evidence_and_real_status(self):
        task = self.seed_committed()
        task["deviceAcceptance"]["error"] = "真实设备检查未完成"
        before = copy.deepcopy(task["verification"])
        target = {**self.emulator_payload(), "automationBackend": "mobile_mcp", "logSource": "logviewer"}
        observed = {**self.emulator_observed(), "automationBackend": "mobile_mcp", "logSource": "logviewer",
                    "logviewerUrl": "http://127.0.0.1:8775"}
        source = mock.Mock()
        source.prepare.return_value = {"captureId": "isolated-emulator-log"}

        def suite(config, cases, directory, decide, emit, cancelled, log_source):
            self.assertEqual(config["device_kind"], "emulator")
            self.assertEqual(config["device_selection"]["deviceKind"], "emulator")
            self.assertIs(log_source, source)
            screen, log = directory / "screen.png", directory / "device.log"
            screen.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
            log.write_text("fixture log")
            row = {"index": 0, "status": "running", "steps": [], "evidence": [
                {"type": "screenshot", "path": str(screen)}, {"type": "log", "path": str(log)}]}
            emit({"case": row})
            self.assertEqual(server.TASKS[self.task_id]["deviceAcceptance"]["status"], "waiting_build")
            row["status"] = "passed"
            return {"status": "passed", "cases": [row], "timings": {"total_ms": 123}, "device_kind": "emulator"}

        with mock.patch.object(device_discovery, "prepare", return_value=observed), \
                mock.patch.object(device_discovery, "require_mobile_mcp_available"), \
                mock.patch.object(server, "launch_job") as launch:
            server.start_device_acceptance(self.task_id, target)
        with mock.patch.object(device_discovery, "prepare", return_value=observed), \
                mock.patch.object(device_logviewer, "LogViewerSource", return_value=source), \
                mock.patch.object(device_model, "Decider", return_value=mock.Mock()), \
                mock.patch.object(device_automation, "run_suite", side_effect=suite):
            launch.call_args.args[2]()
        source.close.assert_called_once()
        result = server.get_task_copy(self.task_id)
        run = result["deviceAcceptance"]["runs"][0]
        self.assertEqual((run["status"], run["deviceKind"], run["automationBackend"]), ("passed", "emulator", "mobile_mcp"))
        self.assertEqual(run["timings"], {"total_ms": 123})
        self.assertEqual(run["logCapture"]["captureId"], "isolated-emulator-log")
        self.assertEqual(result["verification"], before)
        self.assertEqual(result["deviceAcceptance"]["error"], "真实设备检查未完成")
        self.assertEqual(result["deviceAcceptance"]["status"], "waiting_build")

    def test_emulator_recovery_preserves_existing_real_approval(self):
        task = self.seed_committed()
        task["verification"]["approved"] = True
        task["deviceAcceptance"]["status"] = "passed"
        run = self.add_run(task, "android", status="running", finished=False)
        run["deviceKind"] = "emulator"
        device_acceptance.recover(task, "now")
        self.assertTrue(task["verification"]["approved"])
        self.assertEqual(task["deviceAcceptance"]["status"], "passed")
        self.assertEqual(task["deviceAcceptance"]["emulatorStatus"], "needs_review")
        self.assertEqual(run["status"], "interrupted")


if __name__ == "__main__":
    unittest.main()
