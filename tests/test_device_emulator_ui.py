from __future__ import annotations

import unittest

import test_device_discovery_ui as discovery_ui


@unittest.skipUnless(discovery_ui.NODE, "Node.js required")
class DeviceEmulatorUiTests(unittest.TestCase):
    """Separate emulator observations from physical-device acceptance in real UI code."""

    setUpClass = classmethod(discovery_ui.DeviceDiscoveryUiTests.setUpClass.__func__)
    task = discovery_ui.DeviceDiscoveryUiTests.task
    device_run = discovery_ui.DeviceDiscoveryUiTests.device_run

    def run_ui(self, expression, task=None, setup="", fields=None):
        fixtures = """
health.capabilities.deviceAcceptanceEmulators=true;
health.capabilities.deviceAcceptanceMobileMcp=true;
const emulator={...android,deviceId:'127.0.0.1:5555',deviceKind:'emulator',name:'BlueStacks',osVersion:'13'};
const observedKind=device=>({...observed(device),deviceKind:device.deviceKind||'real',automationBackend:deviceAcceptanceDraft().automationBackend,installedApp:{name:'Fixture app',deviceKind:device.deviceKind||'real'}});
const emuReady=()=>{markReady(emulator);deviceAcceptanceDraft().deviceKind='emulator';Object.assign(deviceDiscoveryState(),{devices:[ios,android,emulator],prepared:observedKind(emulator),preparedKey:devicePreparationKey(deviceAcceptanceDraft())});};
"""
        return discovery_ui.DeviceDiscoveryUiTests.run_ui(self, expression, task, fixtures + setup, fields)

    def test_connected_picker_labels_real_and_bluestacks_and_preserves_default(self):
        result = self.run_ui("({draft:deviceAcceptanceDraft(),html:renderDeviceAcceptance()})",
                             setup="Object.assign(deviceDiscoveryState(),{loaded:true,devices:[ios,emulator]});")
        self.assertEqual(result["draft"]["deviceKind"], "real")
        self.assertEqual(result["draft"]["automationBackend"], "appium")
        self.assertIn("选择已连接设备", result["html"])
        self.assertIn("测试设备", result["html"])
        self.assertIn("刷新设备", result["html"])
        self.assertIn("BlueStacks · Android 13 · 模拟器", result["html"])
        self.assertIn("Test iPhone · iOS 26 · 真机", result["html"])

    def test_emulator_selection_preserves_backend_scope_and_visible_draft(self):
        task = self.task()
        task["execution"] = {"result": {"manual_cases": [{"title": "First"}, {"title": "Second"}]}}
        for backend in ("appium", "mobile_mcp"):
            with self.subTest(backend=backend):
                result = self.run_ui("selectConnectedDevice(connectedDeviceKey(emulator)).then(()=>({draft:deviceAcceptanceDraft(),state:deviceDiscoveryState(),requests,html:renderDeviceAcceptance()}))", task,
                                     "markReady();deviceDiscoveryState().devices.push(emulator);Object.assign(deviceAcceptanceDraft(),{caseScope:'subset',caseIndexes:[1],buildUrl:'https://fixture.example/build',automationBackend:'" + backend + "'});post=async(url,payload)=>{requests.push({url,payload});return observedKind(emulator);};")
                self.assertEqual(result["draft"]["deviceKind"], "emulator")
                self.assertEqual(result["draft"]["automationBackend"], backend)
                self.assertEqual(result["draft"]["caseIndexes"], [1])
                self.assertEqual(result["draft"]["buildUrl"], "https://fixture.example/build")
                self.assertEqual(result["requests"][0]["payload"]["deviceKind"], "emulator")
                self.assertIn("开始 Android 模拟器测试", result["html"])
                self.assertIn("不替代 Android 真机验收", result["html"])

    def test_emulator_start_sends_kind_and_does_not_approve_task(self):
        result = self.run_ui("startDeviceAcceptance().then(()=>({requests,toasts,approved:task.verification.approved}))", setup="emuReady();")
        self.assertEqual(result["requests"][0]["payload"]["deviceKind"], "emulator")
        self.assertEqual(result["requests"][0]["payload"]["platform"], "android")
        self.assertFalse(result["approved"])
        self.assertIn("不替代真机验收", result["toasts"][0][0])

    def test_unsupported_worker_disables_emulator_and_rejects_prepare_and_start(self):
        result = self.run_ui("(async()=>{await prepareConnectedDevice();await startDeviceAcceptance();return {requests,html:renderDeviceAcceptance()};})()",
                             setup="emuReady();delete health.capabilities.deviceAcceptanceEmulators;Object.assign(deviceDiscoveryState(),{loaded:true,devices:[emulator]});")
        self.assertEqual(result["requests"], [])
        self.assertRegex(result["html"], r'<option value="android:emulator:127.0.0.1:5555"[^>]*disabled')
        self.assertRegex(result["html"], r'id="startDeviceAcceptance"[^>]*disabled')

    def test_prepare_rejects_changed_device_type(self):
        for mutation in ("delete response.deviceKind;", "response.installedApp.deviceKind='real';"):
            with self.subTest(mutation=mutation):
                result = self.run_ui("prepareConnectedDevice().then(()=>deviceDiscoveryState())",
                                     setup="emuReady();post=async()=>{const response=observedKind(emulator);" + mutation + "return response;};")
                self.assertIsNone(result["prepared"])
                self.assertIn("设备类型已变化", result["prepareError"])

    def test_late_real_response_cannot_overwrite_emulator_with_same_device_id(self):
        result = self.run_ui("""(async()=>{
 const old=selectConnectedDevice(connectedDeviceKey(physical));
 const current=selectConnectedDevice(connectedDeviceKey(emulator));
 pending[1].resolve(observedKind(emulator));await current;
 pending[0].resolve(observedKind(physical));await old;
 return {draft:deviceAcceptanceDraft(),prepared:deviceDiscoveryState().prepared};
})()""", setup="const physical={...android,deviceId:emulator.deviceId,deviceKind:'real'};Object.assign(deviceDiscoveryState(),{loaded:true,devices:[physical,emulator]});const pending=[];post=(url,payload)=>new Promise(resolve=>pending.push({payload,resolve}));")
        self.assertEqual(result["draft"]["deviceKind"], "emulator")
        self.assertEqual(result["prepared"]["deviceKind"], "emulator")

    def test_emulator_latest_does_not_displace_real_acceptance(self):
        task = self.task()
        real = self.device_run("physical", status="passed")
        emu = self.device_run("virtual", status="failed")
        emu["deviceKind"] = "emulator"
        task["deviceAcceptance"]["runs"] = [real, emu]
        result = self.run_ui("({current:task.deviceAcceptance.runs.map(deviceRunCurrent),html:renderDeviceAcceptance()})", task)
        self.assertEqual(result["current"], [True, True])
        coverage = result["html"].split('<div class="summary-grid">', 1)[1].split('</section>', 1)[0]
        self.assertIn("必测项已通过", coverage)
        self.assertIn("Android 模拟器", result["html"])
        self.assertIn("不替代 Android 真机验收", result["html"])

    def test_only_emulator_pass_never_fills_real_coverage(self):
        task = self.task()
        emu = self.device_run("virtual", status="passed")
        emu["deviceKind"] = "emulator"
        task["deviceAcceptance"]["runs"] = [emu]
        html = self.run_ui("renderDeviceAcceptance()", task)
        coverage = html.split('<div class="summary-grid">', 1)[1].split('</section>', 1)[0]
        self.assertNotIn("必测项已通过", coverage)
        self.assertIn("尚未验收", coverage)

    def test_newer_emulator_does_not_close_existing_real_exception_review(self):
        task = self.task()
        real = self.device_run("physical", status="failed")
        emu = self.device_run("virtual", status="passed")
        emu["deviceKind"] = "emulator"
        task["deviceAcceptance"]["runs"] = [real, emu]
        result = self.run_ui("reviewDeviceCase('physical',0,'failed').then(()=>requests)", task,
                             "ui.deviceReviewNotes['physical:0']='Real phone failure still reproduced';")
        self.assertEqual(result[0]["payload"]["runId"], "physical")
        self.assertEqual(result[0]["payload"]["decision"], "failed")

    def test_current_emulator_can_be_reviewed_without_overriding_real_latest(self):
        task = self.task()
        emu = self.device_run("virtual", status="failed")
        emu["deviceKind"] = "emulator"
        real = self.device_run("physical", status="passed")
        task["deviceAcceptance"]["runs"] = [emu, real]
        result = self.run_ui("reviewDeviceCase('virtual',0,'passed').then(()=>({requests,toasts}))", task,
                             "ui.deviceReviewNotes['virtual:0']='Screenshot and log checked';")
        self.assertEqual(result["requests"][0]["payload"]["runId"], "virtual")
        self.assertIn("不计入 Android 真机验收", result["toasts"][0][0])
        later = self.device_run("virtual-new", status="failed")
        later["deviceKind"] = "emulator"
        task["deviceAcceptance"]["runs"].append(later)
        self.assertEqual(self.run_ui("reviewDeviceCase('virtual',0,'passed').then(()=>requests)", task,
                                     "ui.deviceReviewNotes['virtual:0']='Screenshot and log checked';"), [])

    def test_discovery_filters_ios_simulators_and_never_promotes_unknown_kind(self):
        result = self.run_ui("refreshConnectedDevices().then(()=>({devices:deviceDiscoveryState().devices,requests}))",
                             setup="api=async()=>({devices:[{...ios,deviceKind:'emulator'},{...android,deviceKind:'unknown'}]});")
        self.assertEqual(result["devices"], [])
        self.assertEqual(result["requests"], [])


if __name__ == "__main__":
    unittest.main()
