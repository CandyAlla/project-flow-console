from __future__ import annotations

import json
import re
import subprocess
import unittest

import test_device_discovery_ui as discovery_ui

NODE, ROOT = discovery_ui.NODE, discovery_ui.ROOT


@unittest.skipUnless(NODE, "Node.js required")
class DeviceCommitRecheckUiTests(unittest.TestCase):
    """Exercise the real UI functions with isolated responses; no task or phone access."""

    @classmethod
    def setUpClass(cls):
        discovery_ui.DeviceDiscoveryUiTests.setUpClass.__func__(cls)
        cls.source = (ROOT / "app.js").read_text()
        for name in ("captureVisibleFields", "withAction", "recheckDeviceCommit"):
            match = re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", cls.source, re.M | re.S)
            if not match:
                raise AssertionError(f"Missing UI implementation {name}")
            cls.functions += "\n" + match.group()

    def task(self):
        task = discovery_ui.DeviceDiscoveryUiTests.task(self)
        task["git"].update(head="b" * 40, digest="stale-digest")
        task["execution"] = {"result": {"manual_cases": [{"title": "First"}, {"title": "Second"}]}}
        task["deviceAcceptance"]["currentCaseDigest"] = "same-cases"
        task["deviceAcceptance"]["runs"] = [discovery_ui.DeviceDiscoveryUiTests.device_run(self)]
        return task

    def run_ui(self, expression, setup="", task=None, fields=None):
        script = """
const data=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
let task=data.task,busy=false,currentProjectId='project',deviceDiscovery=null;
const health={capabilities:{deviceAcceptance:true,deviceAcceptanceDiscovery:true,deviceAcceptanceCommitRecheck:true,deviceAcceptanceSubset:true,deviceAcceptanceLogViewer:true}};
const ui={module:'flow',viewStage:'verify',deviceAcceptanceDraft:{},deviceReviewNotes:{}};
const stages=['input','discuss','plan','worktree','execute','verify','commit','bugfix','knowledge'].map(id=>({id,label:id}));
const requests=[],updates=[],toasts=[],saved=[],events=[],deviceArtifactCache=new Map();
const fields=data.fields;
const document={querySelector:selector=>fields[selector.slice(1)],getElementById:id=>fields[id],querySelectorAll:selector=>selector==='[data-device-field]'?Object.values(fields).filter(item=>item.dataset?.deviceField):[]};
const saveUi=()=>{events.push('save');saved.push(structuredClone(ui));};
const render=()=>{},showToast=(...args)=>toasts.push(args),setTask=(next,follow)=>{updates.push({id:next.id,follow});task=next;};
const formatDateTime=value=>value||'',eventLogDetails=()=>'',renderExecutionModeSelector=()=>'',renderFeedbackImageInput=()=>'';
const freshTask=()=>({...structuredClone(task),git:{...task.git,head:'c'.repeat(40),digest:'fresh-digest'}});
let api=async url=>{events.push('get');requests.push({method:'GET',url});return {ok:true,task:freshTask()};};
let post=async (url,payload)=>{events.push('post');requests.push({method:'POST',url,payload});return {ok:true,task:{...structuredClone(task),git:{...task.git,head:payload.head,commitId:payload.head,digest:payload.digest}}};};
""" + self.functions + """
Object.assign(deviceAcceptanceDraft(),{platform:'ios',deviceId:'phone',connectedAppId:'com.fixture',buildUrl:'https://fixture.example/app',caseScope:'subset',caseIndexes:[1],logSource:'logviewer',logviewerUrl:'http://127.0.0.1:8775'});
Object.assign(deviceDiscoveryState(),{loaded:true,devices:[],prepared:{platform:'ios',deviceId:'phone',appId:'com.fixture',packageVersion:'1.0'},preparedKey:devicePreparationKey(deviceAcceptanceDraft())});
""" + setup + f"\n(async()=>{{process.stdout.write(JSON.stringify(await ({expression})));}})().catch(error=>{{console.error(error);process.exitCode=1;}});"
        result = subprocess.run([NODE, "-e", script], input=json.dumps({"task": task or self.task(), "fields": fields or {}}), text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_shows_registered_and_different_head_with_explicit_recovery(self):
        html = self.run_ui("renderDeviceAcceptance()")
        self.assertIn("已关联提交：<code>" + "a" * 40, html)
        self.assertIn("当前 HEAD：<code>" + "b" * 40, html)
        self.assertRegex(html, r'id="recheckDeviceCommit" >核实并关联当前提交')
        self.assertIn("手机安装包与提交的对应关系仍需另行核实", html)
        same = self.run_ui("renderDeviceAcceptance()", "task.git.head=task.git.commitId;")
        self.assertNotIn("当前 HEAD：", same)
        self.assertIn('on("recheckDeviceCommit", "click", recheckDeviceCommit)', self.source)

    def test_refresh_then_recheck_uses_fresh_fingerprint_preserves_phone_draft_and_history(self):
        fields = {"device-connectedAppId": {"value": "com.unsaved.fixture", "dataset": {"deviceField": "connectedAppId"}}}
        result = self.run_ui("recheckDeviceCommit().then(()=>({requests,updates,task,ui,prepared:deviceDiscoveryState().prepared,events,saved,toasts,busy}))", fields=fields)
        self.assertEqual(result["requests"], [
            {"method": "GET", "url": "/api/tasks/task-1/git-status"},
            {"method": "POST", "url": "/api/tasks/task-1/device-acceptance/recheck-commit", "payload": {"commitId": "a" * 40, "head": "c" * 40, "digest": "fresh-digest"}},
        ])
        self.assertEqual(result["updates"], [{"id": "task-1", "follow": False}])
        self.assertEqual(result["task"]["git"]["commitId"], "c" * 40)
        self.assertEqual(result["task"]["deviceAcceptance"]["runs"], self.task()["deviceAcceptance"]["runs"])
        self.assertFalse(result["task"]["verification"]["approved"])
        self.assertEqual(result["ui"]["deviceAcceptanceDraft"]["connectedAppId"], "com.unsaved.fixture")
        self.assertEqual(result["ui"]["deviceAcceptanceDraft"]["deviceId"], "phone")
        self.assertEqual(result["ui"]["deviceAcceptanceDraft"]["caseIndexes"], [1])
        self.assertEqual(result["ui"]["deviceAcceptanceDraft"]["logSource"], "logviewer")
        self.assertFalse(result["ui"]["deviceAcceptanceDraft"]["installedBuildConfirmed"])
        self.assertIsNone(result["prepared"])
        self.assertLess(result["events"].index("save"), result["events"].index("get"))
        self.assertEqual(result["saved"][-1]["deviceAcceptanceDraft"]["connectedAppId"], "com.unsaved.fixture")
        self.assertIn("已核实并关联当前提交", result["toasts"][0][0])
        self.assertFalse(result["busy"])

    def test_unsupported_worker_disables_and_does_not_request(self):
        result = self.run_ui("recheckDeviceCommit().then(()=>({requests,html:renderDeviceAcceptance(),toasts}))", "delete health.capabilities.deviceAcceptanceCommitRecheck;")
        self.assertEqual(result["requests"], [])
        self.assertRegex(result["html"], r'id="recheckDeviceCommit" disabled')
        self.assertIn("服务需空闲后更新并重启", result["html"])
        self.assertIn("服务需空闲后更新并重启", result["toasts"][0][0])

    def test_only_idle_unarchived_committed_device_verification_can_recheck(self):
        for change in ("busy=true;", "task.activeJob='device_acceptance';", "task.jobState='queued';",
                       "task.deviceAcceptance.status='running';", "task.archivedAt='today';", "task.git.committed=false;",
                       "task.acceptanceMode='manual_before_commit';", "task.stage='bugfix';", "ui.viewStage='commit';"):
            with self.subTest(change=change):
                result = self.run_ui("recheckDeviceCommit().then(()=>({requests,html:renderDeviceAcceptance()}))", change)
                self.assertEqual(result["requests"], [])
                self.assertRegex(result["html"], r'id="recheckDeviceCommit" disabled')

    def test_read_or_recheck_error_keeps_task_and_visible_phone_draft(self):
        for action in ("api", "post"):
            with self.subTest(action=action):
                result = self.run_ui("recheckDeviceCommit().then(()=>({task,ui,updates,toasts,busy,prepared:deviceDiscoveryState().prepared}))",
                                     f"{action}=async()=>{{throw Error('当前工作区有未提交改动');}};",
                                     fields={"device-buildUrl": {"value": "https://fixture.example/unsaved", "dataset": {"deviceField": "buildUrl"}}})
                self.assertEqual(result["task"], self.task())
                self.assertEqual(result["updates"], [])
                self.assertEqual(result["ui"]["deviceAcceptanceDraft"]["buildUrl"], "https://fixture.example/unsaved")
                self.assertEqual(result["ui"]["deviceAcceptanceDraft"]["deviceId"], "phone")
                self.assertIn("当前工作区有未提交改动", result["toasts"][0][0])
                self.assertIsNone(result["prepared"])
                self.assertFalse(result["busy"])

    def test_stale_get_or_post_cannot_update_other_task_project_or_commit(self):
        for phase in ("api", "post"):
            for change in ("task={...task,id:'other-task'};", "currentProjectId='other-project';", "task.git.commitId='d'.repeat(40);"):
                with self.subTest(phase=phase, change=change):
                    setup = f"const originalRequest={phase};{phase}=async(...args)=>{{const result=await originalRequest(...args);{change}ui.deviceAcceptanceDraft.deviceId='other-phone';return result;}};"
                    result = self.run_ui("recheckDeviceCommit().then(()=>({requests,updates,toasts,ui}))", setup)
                    self.assertEqual(len(result["requests"]), 1 if phase == "api" else 2)
                    self.assertEqual(result["updates"], [])
                    self.assertEqual(result["toasts"], [])
                    self.assertEqual(result["ui"]["deviceAcceptanceDraft"]["deviceId"], "other-phone")

    def test_changed_or_incomplete_git_snapshot_cannot_post(self):
        for mutation in ("latest.id='other';", "latest.git.commitId='other';", "delete latest.git.head;", "delete latest.git.digest;",
                         "latest.jobState='queued';", "latest.deviceAcceptance.status='running';", "latest.git.committed=false;", "latest.archivedAt='today';"):
            with self.subTest(mutation=mutation):
                result = self.run_ui("recheckDeviceCommit().then(()=>({requests,updates,toasts}))",
                                     "api=async url=>{requests.push({method:'GET',url});const latest=freshTask();" + mutation + "return {task:latest};};")
                self.assertEqual(len(result["requests"]), 1)
                self.assertEqual(result["updates"], [])
                self.assertTrue(result["toasts"][0][1])

    def test_inconsistent_recheck_response_is_not_accepted(self):
        result = self.run_ui("recheckDeviceCommit().then(()=>({task,updates,toasts}))", "post=async()=>({task:freshTask()});")
        self.assertEqual(result["task"]["git"]["commitId"], "a" * 40)
        self.assertEqual(result["updates"], [])
        self.assertIn("提交关联不一致", result["toasts"][0][0])


if __name__ == "__main__":
    unittest.main()
