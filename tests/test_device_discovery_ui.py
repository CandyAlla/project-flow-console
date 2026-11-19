from __future__ import annotations

import json
import re
import unittest

import test_device_acceptance_ui as legacy_ui

NODE, ROOT = legacy_ui.NODE, legacy_ui.ROOT


@unittest.skipUnless(NODE, "Node.js required")
class DeviceDiscoveryUiTests(unittest.TestCase):
    """Isolated UI contract tests: no server, Appium, USB, or real task access."""

    @classmethod
    def setUpClass(cls):
        legacy_ui.DeviceAcceptanceUiTests.setUpClass.__func__(cls)
        source = (ROOT / "app.js").read_text()
        for name in (
            "deviceDiscoveryState", "connectedDeviceKey", "devicePreparationKey",
            "invalidateDevicePreparation", "connectedDevicePayload", "refreshConnectedDevices",
            "selectConnectedDevice", "prepareConnectedDevice", "renderConnectedDeviceSetup",
        ):
            match = re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", source, re.M | re.S)
            if not match:
                raise AssertionError(f"Missing UI implementation {name}")
            cls.functions += "\n" + match.group()

    task = legacy_ui.DeviceAcceptanceUiTests.task
    device_run = legacy_ui.DeviceAcceptanceUiTests.device_run

    def run_ui(self, expression, task=None, setup="", fields=None):
        prelude = """
let deviceDiscovery=null;
health.capabilities.deviceAcceptanceDiscovery=true;
let api=async()=>({devices:[],warnings:[],defaults:{}});
const ios={platform:'ios',deviceId:'ios-fixture',name:'Test iPhone',model:'Test',osVersion:'26',state:'connected',available:true};
const android={platform:'android',deviceId:'android-fixture',name:'Test Android',model:'Test',osVersion:'16',state:'device',available:true};
const observed=device=>({ok:true,platform:device.platform,deviceId:device.deviceId,appId:'com.fixture.game',packageVersion:device.platform==='ios'?'1.0 (10)':'2.0 (20)',installedApp:{name:'Fixture app'},buildIdentitySource:'device_observed',packageCommitVerified:false});
const markReady=(device=ios)=>{const draft=deviceAcceptanceDraft();Object.assign(draft,{platform:device.platform,deviceId:device.deviceId});const state=deviceDiscoveryState();Object.assign(state,{loaded:true,devices:[ios,android],prepared:observed(device),preparedKey:devicePreparationKey(draft)});return state;};
"""
        return legacy_ui.DeviceAcceptanceUiTests.run_ui(self, expression, task, prelude + setup, fields)

    def test_connected_start_only_requires_selected_observed_device(self):
        result = self.run_ui("startDeviceAcceptance().then(()=>({requests,approved:task.verification.approved}))", setup="markReady();")
        self.assertEqual(len(result["requests"]), 1)
        payload = result["requests"][0]["payload"]
        self.assertEqual(payload["selectionMode"], "connected")
        self.assertEqual(payload["platform"], "ios")
        self.assertEqual(payload["deviceId"], "ios-fixture")
        self.assertEqual(payload["commitId"], "a" * 40)
        for field in ("installedBuildConfirmed", "packageVersion", "installedApp", "packageCommitVerified"):
            self.assertNotIn(field, payload)
        self.assertFalse(payload.get("buildUrl"))
        self.assertFalse(result["approved"])

    def test_connected_start_rejects_unprepared_and_stale_device_metadata(self):
        for setup in ("", "markReady();deviceAcceptanceDraft().deviceId='android-fixture';",
                      "markReady();deviceAcceptanceDraft().connectedAppId='com.changed';",
                      "markReady();deviceDiscoveryState().devices[0].available=false;"):
            with self.subTest(setup=setup):
                self.assertEqual(self.run_ui("startDeviceAcceptance().then(()=>requests)", setup=setup), [])

    def test_device_context_changes_discard_preparation(self):
        for change in ("task.git.commitId='b'.repeat(40);", "task.id='task-2';", "currentProjectId='elsewhere';",
                       "task.acceptancePlatforms=['ios'];", "task.deviceAcceptance.currentCaseDigest='new';",
                       "health.capabilities.deviceAcceptanceDiscovery=false;"):
            with self.subTest(change=change):
                self.assertTrue(self.run_ui("(()=>{const before=markReady();" + change + "return deviceDiscoveryState()!==before && !deviceDiscoveryState().prepared;})()"))

    def test_connected_selection_preserves_original_subset_indexes(self):
        task = self.task()
        task["execution"] = {"result": {"manual_cases": [{"title": "First"}, {"title": "Second"}]}}
        result = self.run_ui("startDeviceAcceptance().then(()=>requests)", task,
                             "markReady(android);Object.assign(deviceAcceptanceDraft(),{caseScope:'subset',caseIndexes:[1],logSource:'logviewer',logviewerUrl:'http://127.0.0.1:8775'});deviceDiscoveryState().preparedKey=devicePreparationKey(deviceAcceptanceDraft());")
        self.assertEqual(result[0]["payload"]["caseIndexes"], [1])
        self.assertEqual(result[0]["payload"]["logSource"], "logviewer")
        self.assertEqual(result[0]["payload"]["logviewerUrl"], "http://127.0.0.1:8775")

    def test_unavailable_devices_show_reasons_and_disable_start(self):
        for devices, text in (([], "未发现"), ([{"state": "offline", "reason": "设备离线"}], "设备离线"),
                              ([{"state": "unauthorized", "reason": "请在手机上允许 USB 调试"}], "允许 USB 调试")):
            setup = "Object.assign(deviceDiscoveryState(),{loaded:true,devices:" + json.dumps([
                {"platform": "android", "deviceId": "unavailable", "name": "Test phone", "available": False, **item}
                for item in devices]) + "});"
            html = self.run_ui("renderConnectedDeviceSetup(deviceAcceptanceDraft(),false,false,'')", setup=setup)
            self.assertIn(text, html)
            self.assertRegex(html, r'id="startDeviceAcceptance"[^>]*disabled')
            self.assertNotIn('id="device-installedBuildConfirmed"', html)

    def test_missing_installed_app_does_not_enable_start(self):
        result = self.run_ui("prepareConnectedDevice().then(()=>({state:deviceDiscoveryState(),requests,html:renderConnectedDeviceSetup(deviceAcceptanceDraft(),false,false,'')}))",
                             setup="markReady();post=async()=>{throw new Error('测试应用尚未安装');};")
        self.assertIsNone(result["state"]["prepared"])
        self.assertIn("尚未安装", result["state"]["prepareError"])
        self.assertRegex(result["html"], r'id="startDeviceAcceptance"[^>]*disabled')

    def test_out_of_order_prepare_response_cannot_overwrite_current_selection(self):
        result = self.run_ui("""(async()=>{
 const old=selectConnectedDevice(connectedDeviceKey(ios));
 const current=selectConnectedDevice(connectedDeviceKey(android));
 pending[1].resolve(observed(android));await current;
 pending[0].resolve(observed(ios));await old;
 return {selected:deviceAcceptanceDraft().deviceId,prepared:deviceDiscoveryState().prepared};
})()""", setup="markReady();const pending=[];post=(url,payload)=>new Promise(resolve=>pending.push({payload,resolve}));")
        self.assertEqual(result["selected"], "android-fixture")
        self.assertEqual(result["prepared"]["deviceId"], "android-fixture")
        self.assertEqual(result["prepared"]["packageVersion"], "2.0 (20)")

    def test_previous_task_prepare_response_cannot_pollute_new_task(self):
        result = self.run_ui("""(async()=>{
 const old=prepareConnectedDevice();
 task={...task,id:'task-2'};markReady(android);
 const current=prepareConnectedDevice();
 pending[1].resolve(observed(android));await current;
 pending[0].resolve(observed(ios));await old;
 return {taskId:task.id,state:deviceDiscoveryState(),selected:deviceAcceptanceDraft().deviceId};
})()""", setup="markReady();const pending=[];post=(url,payload)=>new Promise(resolve=>pending.push({url,payload,resolve}));")
        self.assertEqual(result["taskId"], "task-2")
        self.assertEqual(result["selected"], "android-fixture")
        self.assertEqual(result["state"]["prepared"]["deviceId"], "android-fixture")
        self.assertIn("task-2", result["state"]["context"])

    def test_refresh_autoselects_only_available_device_and_uses_server_defaults(self):
        result = self.run_ui("refreshConnectedDevices().then(()=>({draft:deviceAcceptanceDraft(),state:deviceDiscoveryState(),requests}))",
                             setup="api=async()=>({devices:[ios,{...android,available:false,state:'offline'}],warnings:[],defaults:{appiumUrl:'http://127.0.0.1:4725',logSource:'logviewer',logviewerUrl:'http://127.0.0.1:8775'}});post=async(url,payload)=>{requests.push({url,payload});return observed(ios);};")
        self.assertEqual(result["draft"]["deviceId"], "ios-fixture")
        self.assertEqual(result["draft"]["platform"], "ios")
        self.assertEqual(result["requests"][0]["payload"]["appiumUrl"], "http://127.0.0.1:4725")
        self.assertEqual(result["requests"][0]["payload"]["logSource"], "logviewer")
        self.assertEqual(result["state"]["prepared"]["packageVersion"], "1.0 (10)")


if __name__ == "__main__":
    unittest.main()
