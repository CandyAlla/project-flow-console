"""Optional backend integration; all phones, transports and services are fixtures."""
from types import SimpleNamespace
import unittest
from unittest import mock

import device_acceptance
import device_automation
import device_discovery
import device_logviewer
import device_model
import test_device_discovery as discovery_fixture
import test_device_selection_flow as flow_fixture

server = flow_fixture.server


class MobileMcpDiscoveryTests(unittest.TestCase):
    setUp = discovery_fixture.DeviceDiscoveryTests.setUp
    prepare = discovery_fixture.DeviceDiscoveryTests.prepare

    def test_both_platforms_read_install_and_logviewer_without_appium(self):
        self.http.appium_ready = False
        for platform in ("ios", "android"):
            with self.subTest(platform=platform), mock.patch.object(
                    device_discovery, "require_mobile_mcp_available") as installed:
                self.http.urls.clear()
                result = self.prepare(platform, automationBackend="mobile_mcp", logSource="logviewer",
                                      appiumUrl="unused-invalid-address")
            installed.assert_called_once()
            self.assertEqual(result["automationBackend"], "mobile_mcp")
            self.assertEqual(result["logSource"], "logviewer")
            self.assertTrue(result["packageVersion"])
            self.assertTrue(result["readiness"]["mobileMcpInstalled"])
            self.assertFalse(result["readiness"]["driverSessionVerified"])
            self.assertFalse(result["readiness"]["appiumServerReachable"])
            self.assertTrue(all(url.endswith("/api/status") for url in self.http.urls))
            self.assertFalse(result["packageCommitVerified"])

    def test_default_still_requires_appium_service(self):
        self.http.appium_ready = False
        with mock.patch.object(device_discovery, "require_mobile_mcp_available") as installed:
            with self.assertRaisesRegex(RuntimeError, "Appium"):
                self.prepare()
        installed.assert_not_called()

    def test_mobile_mcp_requires_explicit_logviewer_before_device_reads(self):
        for source in (None, "appium", [], "invalid"):
            payload = {} if source is None else {"logSource": source}
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, "LogViewer"):
                self.prepare(automationBackend="mobile_mcp", **payload)
        self.assertEqual(self.wire.commands, [])

    def test_missing_mcp_or_logviewer_never_falls_back(self):
        with mock.patch.object(device_discovery, "require_mobile_mcp_available",
                               side_effect=RuntimeError("Mobile MCP 尚未安装")):
            with self.assertRaisesRegex(RuntimeError, "Mobile MCP"):
                self.prepare(automationBackend="mobile_mcp", logSource="logviewer")
        self.http.log_ready = False
        with mock.patch.object(device_discovery, "require_mobile_mcp_available"):
            with self.assertRaises(RuntimeError):
                self.prepare(automationBackend="mobile_mcp", logSource="logviewer")

    def test_availability_only_inspects_fixed_install(self):
        package = SimpleNamespace(available=mock.Mock(return_value=True))
        with mock.patch.dict("sys.modules", {"device_mobile_mcp": package}):
            device_discovery.require_mobile_mcp_available()
            package.available.assert_called_once_with()
            package.available.return_value = False
            with self.assertRaisesRegex(RuntimeError, "尚未安装"):
                device_discovery.require_mobile_mcp_available()


class MobileMcpFlowTests(unittest.TestCase):
    setUp = flow_fixture.DeviceSelectionFlowTests.setUp
    git = flow_fixture.DeviceSelectionFlowTests.git
    seed = flow_fixture.DeviceSelectionFlowTests.seed
    seed_committed = flow_fixture.DeviceSelectionFlowTests.seed_committed
    selection = flow_fixture.DeviceSelectionFlowTests.selection
    observed = flow_fixture.DeviceSelectionFlowTests.observed

    def mcp_selection(self, **values):
        return self.selection(automationBackend="mobile_mcp", logSource="logviewer", **values)

    def mcp_observed(self, **values):
        return self.observed(automationBackend="mobile_mcp", logSource="logviewer",
                             logviewerUrl="http://127.0.0.1:8775", **values)

    def queue(self):
        self.seed_committed()
        with mock.patch.object(device_discovery, "prepare", return_value=self.mcp_observed()), \
                mock.patch.object(device_discovery, "require_mobile_mcp_available"), \
                mock.patch.object(server, "launch_job") as launch:
            result = server.start_device_acceptance(self.task_id, self.mcp_selection(caseIndexes=[0]))
        return result, launch.call_args.args[2]

    def test_default_preserves_appium_and_does_not_require_mcp(self):
        self.seed_committed()
        with mock.patch.object(device_discovery, "prepare", return_value=self.observed()), \
                mock.patch.object(device_discovery, "require_mobile_mcp_available") as installed, \
                mock.patch.object(server, "launch_job"):
            result = server.start_device_acceptance(self.task_id, self.selection())
        installed.assert_not_called()
        self.assertEqual(result["deviceAcceptance"]["runs"][0]["automationBackend"], "appium")
        self.assertEqual(result["deviceAcceptance"]["runs"][0]["logSource"], "appium")

    def test_invalid_backend_or_log_choice_rejected_before_discovery(self):
        self.seed_committed()
        for extra in ({"automationBackend": []}, {"automationBackend": "other"},
                      {"automationBackend": "mobile_mcp"},
                      {"automationBackend": "mobile_mcp", "logSource": "appium"}):
            with self.subTest(extra=extra), mock.patch.object(device_discovery, "prepare") as prepare, \
                    mock.patch.object(server, "launch_job") as launch:
                with self.assertRaises(server.WorkflowError):
                    server.start_device_acceptance(self.task_id, self.selection(**extra))
            prepare.assert_not_called()
            launch.assert_not_called()

    def test_mobile_mcp_keeps_logviewer_evidence_subset_and_timings(self):
        result, callback = self.queue()
        run = result["deviceAcceptance"]["runs"][0]
        self.assertEqual(run["automationBackend"], "mobile_mcp")
        self.assertEqual(run["logSource"], "logviewer")
        self.assertEqual(run["caseScope"], "subset")
        source = mock.Mock()
        source.prepare.return_value = {"captureId": "fixture-owned-capture"}
        timings = {"total_ms": 100, "decision_ms": 80, "action_ms": 3}
        case_timings = {"decision_ms": 80, "action_ms": 3}
        suite_result = {"status": "passed", "timings": timings, "cases": [
            {"index": 0, "status": "passed", "timings": case_timings,
             "evidence": [{"type": "screenshot", "path": "fixture.png"}]}]}
        with mock.patch.object(device_discovery, "prepare", return_value=self.mcp_observed()) as prepare, \
                mock.patch.object(device_logviewer, "LogViewerSource", return_value=source), \
                mock.patch.object(device_model, "Decider", return_value=mock.Mock()), \
                mock.patch.object(device_automation, "run_suite", return_value=suite_result) as suite:
            callback()
        config = suite.call_args.args[0]
        self.assertEqual(config["automation_backend"], "mobile_mcp")
        self.assertEqual(config["device_selection"]["automationBackend"], "mobile_mcp")
        self.assertEqual(prepare.call_args.args[2]["automationBackend"], "mobile_mcp")
        self.assertIs(suite.call_args.kwargs["log_source"], source)
        source.prepare.assert_called_once()
        source.close.assert_called_once()
        result = server.get_task_copy(self.task_id)
        run = result["deviceAcceptance"]["runs"][0]
        self.assertEqual(run["timings"], timings)
        self.assertEqual(run["cases"][0]["timings"], case_timings)
        self.assertEqual(run["status"], "partial")
        self.assertFalse(result["verification"]["approved"])

    def test_mismatched_prepared_backend_cannot_start(self):
        self.seed_committed()
        with mock.patch.object(device_discovery, "prepare", return_value=self.observed()), \
                mock.patch.object(server, "launch_job") as launch:
            with self.assertRaisesRegex(server.WorkflowError, "操作方式"):
                server.start_device_acceptance(self.task_id, self.mcp_selection())
        launch.assert_not_called()

    def test_prepared_log_source_cannot_silently_downgrade(self):
        self.seed_committed()
        observed = self.mcp_observed()
        observed["logSource"] = "appium"
        with mock.patch.object(device_discovery, "prepare", return_value=observed), \
                mock.patch.object(device_discovery, "require_mobile_mcp_available"), \
                mock.patch.object(server, "launch_job") as launch:
            with self.assertRaisesRegex(server.WorkflowError, "未保留 LogViewer"):
                server.start_device_acceptance(self.task_id, self.mcp_selection())
        launch.assert_not_called()

    def test_queued_backend_change_stops_before_logs_or_device_actions(self):
        _, callback = self.queue()
        with mock.patch.object(device_discovery, "prepare", return_value=self.observed()), \
                mock.patch.object(device_logviewer, "LogViewerSource") as source, \
                mock.patch.object(device_automation, "run_suite") as suite:
            callback()
        source.assert_not_called()
        suite.assert_not_called()
        run = server.get_task_copy(self.task_id)["deviceAcceptance"]["runs"][0]
        self.assertEqual(run["status"], "blocked")
        self.assertIn("操作方式发生变化", run["reason"])


if __name__ == "__main__":
    unittest.main()
