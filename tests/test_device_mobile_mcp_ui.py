from __future__ import annotations

import json
import re
import unittest

import test_device_discovery_ui as discovery_ui


@unittest.skipUnless(discovery_ui.NODE, "Node.js required")
class DeviceMobileMcpUiTests(unittest.TestCase):
    """Exercise actual UI transitions without services, models, or phones."""

    @classmethod
    def setUpClass(cls):
        discovery_ui.DeviceDiscoveryUiTests.setUpClass.__func__(cls)
        cls.source = (discovery_ui.ROOT / "app.js").read_text()
        cls.functions += "\n" + re.search(
            r"^  function changeDeviceAutomationBackend\([^\n]*\) \{.*?^  \}",
            cls.source, re.M | re.S,
        ).group()

    task = discovery_ui.DeviceDiscoveryUiTests.task
    device_run = discovery_ui.DeviceDiscoveryUiTests.device_run

    def run_ui(self, expression, task=None, setup="", fields=None):
        return discovery_ui.DeviceDiscoveryUiTests.run_ui(
            self, expression, task,
            "health.capabilities.deviceAcceptanceMobileMcp=true;" + setup, fields,
        )

    def test_old_drafts_and_existing_runs_keep_appium_default(self):
        result = self.run_ui("({draft:deviceAcceptanceDraft(),html:renderDeviceAcceptance()})")
        self.assertEqual(result["draft"]["automationBackend"], "appium")
        self.assertEqual(result["draft"]["logSource"], "appium")
        self.assertRegex(result["html"], r'value="appium" selected>Appium（默认）')
        self.assertIn("操作 Appium", self.run_ui("renderDeviceRun(task.deviceAcceptance.runs[0])", setup="task.deviceAcceptance.runs=[" + json.dumps(self.device_run()) + "];"))

    def test_switch_to_mcp_preserves_scope_and_device_but_invalidates_prepare(self):
        task = self.task()
        task["execution"] = {"result": {"manual_cases": [{"title": "First"}, {"title": "Second"}]}}
        result = self.run_ui("(()=>{changeDeviceAutomationBackend('mobile_mcp');return {draft:deviceAcceptanceDraft(),state:deviceDiscoveryState(),html:renderDeviceAcceptance(),requests};})()", task,
                             "markReady();Object.assign(deviceAcceptanceDraft(),{caseScope:'subset',caseIndexes:[1],installedBuildConfirmed:true});")
        self.assertEqual(result["draft"]["automationBackend"], "mobile_mcp")
        self.assertEqual(result["draft"]["logSource"], "logviewer")
        self.assertEqual(result["draft"]["caseIndexes"], [1])
        self.assertEqual(result["draft"]["deviceId"], "ios-fixture")
        self.assertFalse(result["draft"]["installedBuildConfirmed"])
        self.assertIsNone(result["state"]["prepared"])
        self.assertEqual(result["requests"], [])
        self.assertRegex(result["html"], r'id="device-logSource"[^>]*disabled')
        self.assertNotIn('id="device-appiumUrl"', result["html"])
        self.assertRegex(result["html"], r'id="startDeviceAcceptance"[^>]*disabled')

    def test_missing_capability_disables_mcp_and_cannot_prepare_or_start(self):
        result = self.run_ui("(async()=>{changeDeviceAutomationBackend('mobile_mcp');const defaultBackend=deviceAcceptanceDraft().automationBackend;deviceAcceptanceDraft().automationBackend='mobile_mcp';await prepareConnectedDevice();await startDeviceAcceptance();return {defaultBackend,requests,toasts,html:renderDeviceAcceptance()};})()",
                             setup="markReady();delete health.capabilities.deviceAcceptanceMobileMcp;")
        self.assertEqual(result["defaultBackend"], "appium")
        self.assertEqual(result["requests"], [])
        self.assertRegex(result["html"], r'value="mobile_mcp"[^>]*disabled')
        self.assertTrue(any("不支持 Mobile MCP" in item[0] for item in result["toasts"]))

    def test_mcp_connected_payload_keeps_logviewer_without_appium_dependency(self):
        result = self.run_ui("(async()=>{await prepareConnectedDevice();await startDeviceAcceptance();return {requests,approved:task.verification.approved};})()",
                             setup="markReady();Object.assign(deviceAcceptanceDraft(),{automationBackend:'mobile_mcp',appiumUrl:''});post=async(url,payload)=>{requests.push({url,payload});return url.endsWith('/prepare')?{...observed(ios),automationBackend:'mobile_mcp'}:{task};};")
        self.assertEqual(len(result["requests"]), 2)
        for request in result["requests"]:
            self.assertEqual(request["payload"]["automationBackend"], "mobile_mcp")
            self.assertEqual(request["payload"]["logSource"], "logviewer")
            self.assertEqual(request["payload"]["logviewerUrl"], "http://127.0.0.1:8775")
            self.assertNotIn("appiumUrl", request["payload"])
            self.assertEqual(request["payload"]["deviceId"], "ios-fixture")
        self.assertFalse(result["approved"])

    def test_backend_change_discards_inflight_prepare(self):
        result = self.run_ui("(async()=>{const pending=prepareConnectedDevice();changeDeviceAutomationBackend('mobile_mcp');resolveOld(observed(ios));await pending;return {state:deviceDiscoveryState(),draft:deviceAcceptanceDraft()};})()",
                             setup="markReady();let resolveOld;post=()=>new Promise(resolve=>{resolveOld=resolve;});")
        self.assertIsNone(result["state"]["prepared"])
        self.assertEqual(result["draft"]["automationBackend"], "mobile_mcp")

    def test_prepare_refuses_wrong_backend_response(self):
        result = self.run_ui("prepareConnectedDevice().then(()=>({state:deviceDiscoveryState(),requests}))",
                             setup="markReady();deviceAcceptanceDraft().automationBackend='mobile_mcp';post=async()=>observed(ios);")
        self.assertIsNone(result["state"]["prepared"])
        self.assertIn("操作方式已变化", result["state"]["prepareError"])

    def test_refresh_defaults_cannot_remove_mcp_logviewer(self):
        result = self.run_ui("refreshConnectedDevices().then(()=>({draft:deviceAcceptanceDraft(),requests}))",
                             setup="deviceAcceptanceDraft().automationBackend='mobile_mcp';api=async()=>({devices:[ios],defaults:{logSource:'appium'}});post=async(url,payload)=>{requests.push({url,payload});return {...observed(ios),automationBackend:'mobile_mcp'};};")
        self.assertEqual(result["draft"]["logSource"], "logviewer")
        self.assertEqual(result["requests"][0]["payload"]["logSource"], "logviewer")

    def test_run_history_names_actual_backend_and_log_source(self):
        task = self.task()
        run = self.device_run()
        run.update(automationBackend="mobile_mcp", logSource="logviewer")
        task["deviceAcceptance"]["runs"] = [run]
        html = self.run_ui("renderDeviceRun(task.deviceAcceptance.runs[0])", task)
        self.assertIn("操作 Mobile MCP · 日志 LogViewer", html)

    def test_manual_selection_mcp_start_does_not_require_appium_url(self):
        result = self.run_ui("startDeviceAcceptance().then(()=>requests)", setup="""
delete health.capabilities.deviceAcceptanceDiscovery;
Object.assign(deviceAcceptanceDraft(),{automationBackend:'mobile_mcp',platform:'ios',deviceId:'phone',appId:'com.fixture',appiumUrl:'',packageVersion:'1.0',buildUrl:'https://fixture.example/app',installedBuildConfirmed:true});
""")
        self.assertEqual(result[0]["payload"]["automationBackend"], "mobile_mcp")
        self.assertEqual(result[0]["payload"]["logSource"], "logviewer")
        self.assertNotIn("appiumUrl", result[0]["payload"])


if __name__ == "__main__":
    unittest.main()
