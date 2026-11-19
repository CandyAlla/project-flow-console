"""Isolated workflow checks: discovered devices are observations, not build attestations."""
import copy
import unittest
from unittest import mock

import device_acceptance
import device_automation
import device_discovery
import test_post_commit_acceptance as fixture

server = fixture.server


class DeviceSelectionFlowTests(unittest.TestCase):
    setUp = fixture.PostCommitAcceptanceTests.setUp
    git = fixture.PostCommitAcceptanceTests.git
    seed = fixture.PostCommitAcceptanceTests.seed
    seed_committed = fixture.PostCommitAcceptanceTests.seed_committed

    def selection(self, **values):
        return {"selectionMode": "connected", "platform": "ios", "deviceId": "physical-001",
                "commitId": self.base_head, **values}

    def observed(self, **values):
        return {"platform": "ios", "deviceId": "physical-001", "deviceName": "Test iPhone",
                "appId": "com.example.ios", "packageVersion": "1.2.3 (7)",
                "appiumUrl": "http://127.0.0.1:4723", "logSource": "appium",
                "installedApp": {"appId": "com.example.ios", "version": "1.2.3", "build": "7",
                                 "source": "devicectl"}, **values}

    def test_start_needs_only_selection_and_ignores_forged_client_identity(self):
        self.seed_committed()
        with mock.patch.object(device_discovery, "prepare", return_value=self.observed()) as prepare, \
                mock.patch.object(server, "launch_job") as launch:
            result = server.start_device_acceptance(self.task_id, self.selection(
                packageVersion="forged", installedApp={"version": "fake"}, packageCommitVerified=True,
                buildIdentitySource="user_confirmed", installedBuildConfirmed=False))
        prepare.assert_called_once()
        self.assertEqual(launch.call_count, 1)
        run = result["deviceAcceptance"]["runs"][0]
        self.assertEqual(run["packageVersion"], "1.2.3 (7)")
        self.assertEqual(run["installedApp"]["version"], "1.2.3")
        self.assertEqual(run["buildUrl"], "")
        self.assertEqual(run["buildIdentitySource"], "device_observed")
        self.assertFalse(run["packageCommitVerified"])
        self.assertFalse(result["verification"]["approved"])

    def test_disconnected_device_does_not_create_run_or_job(self):
        task = self.seed_committed()
        with mock.patch.object(device_discovery, "prepare", side_effect=ValueError("手机已断开，请重新连接")), \
                mock.patch.object(server, "launch_job") as launch:
            with self.assertRaisesRegex(server.WorkflowError, "手机已断开"):
                server.start_device_acceptance(self.task_id, self.selection())
        launch.assert_not_called()
        self.assertEqual(task["deviceAcceptance"]["runs"], [])

    def test_invalid_selection_mode_is_a_workflow_error(self):
        self.seed_committed()
        with mock.patch.object(device_discovery, "prepare") as prepare:
            with self.assertRaisesRegex(server.WorkflowError, "设备选择方式无效"):
                server.start_device_acceptance(self.task_id, self.selection(selectionMode=[]))
        prepare.assert_not_called()

    def test_platform_commit_and_implementation_gates_precede_discovery(self):
        for change in ("platform", "commit", "implementation"):
            with self.subTest(change=change):
                task = self.seed_committed()
                payload = self.selection()
                if change == "platform":
                    task["acceptancePlatforms"] = ["android"]
                elif change == "commit":
                    payload["commitId"] = "f" * 40
                else:
                    task["execution"]["completionBlockers"] = ["unresolved"]
                with mock.patch.object(device_discovery, "prepare") as prepare:
                    with self.assertRaises(server.WorkflowError):
                        server.start_device_acceptance(self.task_id, payload)
                prepare.assert_not_called()

    def test_prepare_is_read_only_and_checks_platform_scope(self):
        task = self.seed_committed()
        before = copy.deepcopy(task)
        with mock.patch.object(device_discovery, "prepare", return_value=self.observed()), \
                mock.patch.object(server, "launch_job") as launch:
            value = device_acceptance.prepare_device(server.DEVICE_CONTROLLER, self.task_id, self.selection())
        self.assertEqual(value["appId"], "com.example.ios")
        self.assertEqual(task, before)
        launch.assert_not_called()
        task["acceptancePlatforms"] = ["android"]
        with mock.patch.object(device_discovery, "prepare") as prepare:
            with self.assertRaisesRegex(server.WorkflowError, "验收范围"):
                device_acceptance.prepare_device(server.DEVICE_CONTROLLER, self.task_id, self.selection())
        prepare.assert_not_called()

    def test_task_changes_during_device_read_are_not_lost(self):
        for change in ("case", "busy", "commit"):
            with self.subTest(change=change):
                task = self.seed_committed()
                def observe(*args):
                    if change == "case":
                        task["execution"]["result"]["manual_cases"][0]["expected"] = "new expectation"
                    elif change == "busy":
                        task["activeJob"] = "execution"
                    else:
                        task["git"]["commitId"] = "f" * 40
                    return self.observed()
                with mock.patch.object(device_discovery, "prepare", side_effect=observe), \
                        mock.patch.object(server, "launch_job") as launch:
                    with self.assertRaises(server.WorkflowError):
                        server.start_device_acceptance(self.task_id, self.selection())
                launch.assert_not_called()
                self.assertEqual(task["deviceAcceptance"]["runs"], [])

    def test_changed_install_while_queued_stops_before_any_phone_action(self):
        self.seed_committed()
        with mock.patch.object(device_discovery, "prepare", return_value=self.observed()), \
                mock.patch.object(server, "launch_job") as launch:
            server.start_device_acceptance(self.task_id, self.selection())
        callback = launch.call_args.args[2]
        with mock.patch.object(device_discovery, "prepare", return_value=self.observed(packageVersion="1.3.0 (8)")), \
                mock.patch.object(device_automation, "run_suite") as run_suite:
            callback()
        run_suite.assert_not_called()
        task = server.get_task_copy(self.task_id)
        run = task["deviceAcceptance"]["runs"][0]
        self.assertEqual(run["status"], "blocked")
        self.assertIn("版本发生变化", run["reason"])
        self.assertFalse(task["verification"]["approved"])

    def test_subset_selection_remains_partial(self):
        task = self.seed_committed()
        with mock.patch.object(device_discovery, "prepare", return_value=self.observed()), \
                mock.patch.object(server, "launch_job"):
            result = server.start_device_acceptance(self.task_id, self.selection(caseIndexes=[0]))
        run = result["deviceAcceptance"]["runs"][0]
        self.assertEqual(run["caseScope"], "subset")
        self.assertTrue(device_acceptance.partial_run(run))
        self.assertEqual(run["commitId"], task["git"]["commitId"])

    def test_optional_link_still_rejects_credentials_and_invalid_urls(self):
        for link in ("javascript:alert(1)", "https://name:password@example.com/app", "http://["):
            with self.subTest(link=link):
                self.seed_committed()
                with mock.patch.object(device_discovery, "prepare", return_value=self.observed()), \
                        mock.patch.object(server, "launch_job") as launch:
                    with self.assertRaises(server.WorkflowError):
                        server.start_device_acceptance(self.task_id, self.selection(buildUrl=link))
                launch.assert_not_called()


class DeviceSelectionRouteTests(unittest.TestCase):
    class Handler:
        def __init__(self, path, payload=None, allowed=True):
            self.path, self.payload, self.allowed = path, payload or {}, allowed
            self.value, self.status = None, None
        def host_allowed(self): return True
        def token_allowed(self): return self.allowed
        def origin_allowed(self): return True
        def read_json(self): return self.payload
        def send_json(self, value, status=200): self.value, self.status = value, status
        def send_error_json(self, message, status=400): self.send_json({"ok": False, "error": message}, status)

    def test_device_routes_require_token_and_preserve_observation_response(self):
        task_id = "00000000-0000-0000-0000-000000000092"
        for method, suffix, function, response in (
            ("GET", "devices", "discover_devices", {"devices": [], "warnings": ["未连接手机"]}),
            ("POST", "prepare", "prepare_device", {"packageVersion": "1.2.3 (7)"}),
        ):
            for allowed in (False, True):
                with self.subTest(method=method, allowed=allowed):
                    handler = self.Handler(f"/api/tasks/{task_id}/device-acceptance/{suffix}", allowed=allowed)
                    with mock.patch.object(device_acceptance, function, return_value=response) as call:
                        getattr(server.WorkflowHandler, "do_" + method)(handler)
                    self.assertEqual(handler.status, 200 if allowed else 403)
                    self.assertEqual(call.call_count, int(allowed))
                    if allowed:
                        self.assertEqual(handler.value, {"ok": True, **response})


if __name__ == "__main__":
    unittest.main()
