from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Node.js required")
class DeviceAcceptanceUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = (ROOT / "app.js").read_text()
        names = (
            "escapeHTML", "callout", "flowStages", "deviceStageReached", "currentStageId",
            "activeFlowStageId", "isCompletedStage", "isCompletedStageView", "isReadOnlyStageView",
            "renderSteps", "summaryFromTask", "queueStateFor", "taskStateLabel", "jobLabel", "renderAcceptanceModeControl",
            "changeTaskAcceptanceMode", "deviceRequiredPlatforms", "deviceCasePlan", "deviceCaseReadiness", "deviceCaseApplies", "isRequiredManualCase", "requiredManualIndexes", "deviceReadyCaseIndexes", "deviceCasePlanError", "renderDeviceCaseReadiness", "deviceAcceptanceDraft", "deviceAcceptanceStatus", "deviceEvidenceUrl",
            "renderDeviceEvidence", "deviceRunCurrent", "deviceCaseReviewAllowed", "deviceRunPartial", "renderDeviceStep", "renderDeviceRun", "renderDeviceAcceptance", "renderCaseSteps", "renderReviewedExternalReceipt", "renderReviewedExternalBlockers",
            "captureDeviceAcceptanceFields", "startDeviceAcceptance", "reviewDeviceCase", "openDeviceBugfix",
            "deviceResultBinding", "deviceResultRecheckPayload", "renderDeviceResultRecheck", "recheckDeviceResult",
            "renderVerify", "commitPathEntries", "commitWorkingTreeSelection", "commitIncludesReviewedRepairs", "reviewedCommitSelection", "renderCommit", "commitBusinessRecheckState", "commitBusinessRepairState", "renderCommitBusinessRecheck", "renderUnifiedCheckResults", "textItems", "startDiscussion", "openDeviceArtifact", "effectiveManualCases",
        )
        cls.functions = "\n".join(re.search(
            rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", source, re.M | re.S
        ).group() for name in names)

    def run_ui(self, expression, task=None, setup="", fields=None):
        script = """
const data = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
let task = data.task, busy = false, currentProjectId = 'project', hubMode = false, hubToken = 'hub', token = 'secret';
const ui = {module:'flow', viewStage:task?.stage || 'input', deviceAcceptanceDraft:{}, deviceReviewNotes:{},
  bugfixDescription:'', commitMessage:'', commitConfirmed:false, commitSelectedPaths:null,
  title:'test', intakeMode:'new', workflowMode:'standard', sourceType:'paste', sourceText:'test change', sourceUrl:'', baseBranch:'main',
  existingDocumentPath:'/tmp/plan.md', existingWorktreePath:'/tmp/worktree', existingDocumentText:'', existingRequirementSource:'path'};
const stages = ['input','discuss','plan','worktree','execute','verify','commit','bugfix','knowledge'].map(id => ({id,label:id,title:id,description:id}));
const requests=[], toasts=[], renders=[], deviceArtifactUrls=new Set(),deviceArtifactCache=new Map();
const health={ok:true,capabilities:{deviceAcceptance:true,deviceAcceptanceSubset:true,deviceAcceptanceLogViewer:true},paths:{docs:'/tmp/docs'},project:{id:'project',defaultBaseBranch:'main'}};
const fields=data.fields || {};
const document={querySelector:selector=>fields[selector.slice(1)],getElementById:id=>fields[id],querySelectorAll:()=>[],createElement:tag=>({tag})};
const stepsEl={innerHTML:''};
const saveUi=()=>{}, render=()=>renders.push(true), captureVisibleFields=()=>{}, formatDateTime=value=>value || '',
  eventLogDetails=()=>'', renderExecutionModeSelector=()=>'',renderFeedbackImageInput=()=>'',
  hasSourceReadStep=()=>false,sourceReadyForDiscussion=()=>true, taskViewSnapshot=()=>({}), renderVerification=()=>'<manual-verification>';
const showToast=(...values)=>toasts.push(values), withAction=async action=>action(), setTask=value=>{task=value;};
let post=async (url,payload)=>{requests.push({url,payload});return {task};};
let selectedPlanFile=null, selectedFile=null;
const projectApiPath=(path,project)=>`/api/projects/${project || currentProjectId}${path.slice(4)}`;
""" + self.functions + "\n" + setup + f"\n(async()=>{{process.stdout.write(JSON.stringify(await ({expression})));}})().catch(e=>{{console.error(e);process.exitCode=1;}});"
        result = subprocess.run([NODE, "-e", script], input=json.dumps({"task": task or self.task(), "fields": fields or {}}), text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def task(self, mode="device_after_commit", committed=True, stage="verify"):
        return {"id": "task-1", "title": "Device task", "stage": stage, "maxStageIndex": 7,
                "acceptanceMode": mode, "activeJob": None, "verification": {"approved": False},
                "git": {"committed": committed, "commitId": "a" * 40 if committed else "", "entries": [],
                        "taskEntries": [{"path": "feature.cs", "code": " M"}], "taskChangeOwnershipKnown": True, "branch": "test"},
                "worktree": {"path": "/tmp/worktree", "name": "test"}, "deviceAcceptance": {"status": "idle", "runs": []}, "bugfix": {"status": "idle"}}

    def device_run(self, run_id="r1", platform="android", status="failed", commit_id=None):
        return {"id": run_id, "platform": platform, "status": status, "commitId": commit_id or "a" * 40,
                "buildUrl": "https://jenkins.example/123/", "packageVersion": "1.2.3", "deviceId": "phone-1", "finishedAt": "2026-10-28T12:00:00+08:00",
                "cases": [{"index": 0, "title": "start <game>", "required": True, "status": status,
                           "reason": "actual <reason>", "steps": [{"action": "tap", "x": 50}],
                           "evidence": [{"type": "screenshot", "label": "after <tap>", "url": f"/api/tasks/task-1/device-acceptance/artifacts/{run_id}/after.png"}]}]}

    def test_default_order_and_device_order_are_separate(self):
        old = self.task(mode="manual_before_commit", committed=False, stage="commit")
        self.assertEqual(self.run_ui("flowStages().map(x=>x.id)", old)[5:7], ["verify", "commit"])
        self.assertEqual(self.run_ui("flowStages().map(x=>x.id)")[5:7], ["commit", "verify"])
        self.assertEqual(self.run_ui("renderVerify()", old), "<manual-verification>")

    def test_case_steps_show_approved_operation_and_expected_only_for_current_case(self):
        task = self.task()
        case = {"title": "升级验证", "required": True, "steps": ["按 Plan UP03 测试"], "expected": "保存进度"}
        task["execution"] = {"result": {"manual_cases": [case]}, "manualCaseRouting": {
            "manual_cases": [dict(case)], "source_cases": [dict(case)],
            "approvedPlanReferences": {"0": {"rows": [{"id": "UP03", "step_index": 0,
                "operation": "覆盖 <候选包>", "expected": "进度 & 分组保留"}]}}}}
        html = self.run_ui("renderDeviceAcceptance()", task)
        self.assertIn("批准方案 · UP03", html)
        self.assertIn("覆盖 &lt;候选包&gt;", html)
        self.assertIn("预期：进度 &amp; 分组保留", html)
        task["execution"]["result"]["manual_cases"][0] = {**case, "steps": ["更换候选"]}
        self.assertNotIn("批准方案 · UP03", self.run_ui("renderDeviceAcceptance()", task))

    def test_precommit_device_navigation_does_not_infer_acceptance_from_old_index(self):
        task = self.task(committed=False, stage="commit")
        task["maxStageIndex"] = 6
        result = self.run_ui("(()=>{ui.viewStage='verify';renderSteps();return {stage:currentStageId(),complete:isCompletedStage('verify'),html:stepsEl.innerHTML};})()", task)
        self.assertEqual(result["stage"], "commit")
        self.assertFalse(result["complete"])
        self.assertRegex(result["html"], r'data-stage-jump="verify" disabled')
        self.assertLess(result["html"].index('data-stage-jump="commit"'), result["html"].index('data-stage-jump="verify"'))

    def test_retained_diagnostics_and_authorization_only_for_registered_device_commit(self):
        task = self.task()
        task["git"].update(commitSource="reviewed_external", head="a" * 40)
        task["reviewedExternalRegistration"] = {"head": "a" * 40, "reason": "<待设备核实>",
            "at": "2026-12-03T12:00:00+08:00", "reviewId": "review-1", "blockers": [
                {"id": "save-risk", "label": "<升级检查>", "scope": "存储契约报告"}]}
        html = self.run_ui("renderVerify()", task)
        for value in ("登记时保留的未通过检查", "&lt;待设备核实&gt;", "&lt;升级检查&gt;", "存储契约报告"):
            self.assertIn(value, html)
        self.assertNotIn("<升级检查>", html)
        task["git"]["commitId"] = "b" * 40
        self.assertNotIn("外部提交登记记录", self.run_ui("renderVerify()", task))
        task["git"].update(commitId="a" * 40, head="b" * 40)
        self.assertNotIn("外部提交登记记录", self.run_ui("renderVerify()", task))
        task["git"].update(commitId="a" * 40, committed=False)
        self.assertNotIn("外部提交登记记录", self.run_ui("renderVerify()", task))

    def test_committed_task_remains_pending_and_verification_is_editable(self):
        result = self.run_ui("({stage:activeFlowStageId(),readonly:isReadOnlyStageView('verify'),complete:isCompletedStage('commit'),summary:summaryFromTask(task),label:taskStateLabel(summaryFromTask(task))})")
        self.assertEqual(result["stage"], "verify")
        self.assertFalse(result["readonly"])
        self.assertTrue(result["complete"])
        self.assertEqual(result["summary"]["state"], "attention")
        self.assertEqual(result["label"], "待真机验收")
        self.assertEqual(self.run_ui("summaryFromTask(task).state", setup="task.verification.approved=true;"), "done")

    def test_mode_change_is_task_scoped_and_locked_after_commit_or_while_running(self):
        expression = "changeTaskAcceptanceMode('device_after_commit').then(()=>requests)"
        old = self.task(mode="manual_before_commit", committed=False, stage="execute")
        requests = self.run_ui(expression, old)
        self.assertEqual(requests, [{"url": "/api/tasks/task-1/acceptance-mode", "payload": {"mode": "device_after_commit", "platforms": ["android", "ios"]}}])
        old["activeJob"] = "execution"
        self.assertEqual(self.run_ui(expression, old), [])
        old["activeJob"] = None
        old["git"]["committed"] = True
        self.assertEqual(self.run_ui(expression, old), [])

    def test_new_and_imported_task_payloads_keep_selected_mode(self):
        for intake in ("new", "existing_plan", "existing_requirement"):
            result = self.run_ui("startDiscussion().then(()=>requests)", setup=f"ui.acceptanceMode='device_after_commit';ui.acceptancePlatforms=['ios'];ui.intakeMode={json.dumps(intake)};")
            self.assertEqual(result[0]["payload"]["acceptanceMode"], "device_after_commit")
            self.assertEqual(result[0]["payload"]["acceptancePlatforms"], ["ios"])
        result = self.run_ui("startDiscussion().then(()=>requests)")
        self.assertEqual(result[0]["payload"]["acceptanceMode"], "manual_before_commit")
        self.assertEqual(result[0]["payload"]["acceptancePlatforms"], ["android", "ios"])

    def test_platform_only_change_is_saved_and_locked_after_commit(self):
        task = self.task(committed=False, stage="execute")
        expression = "changeTaskAcceptanceMode('device_after_commit',['ios']).then(()=>requests)"
        result = self.run_ui(expression, task)
        self.assertEqual(result, [{"url": "/api/tasks/task-1/acceptance-mode", "payload": {"mode": "device_after_commit", "platforms": ["ios"]}}])
        task["git"]["committed"] = True
        self.assertEqual(self.run_ui(expression, task), [])
        self.assertRegex(self.run_ui("renderAcceptanceModeControl()", task), r'id="taskAcceptancePlatforms" disabled')

    def test_single_platform_limits_coverage_and_execution_choice(self):
        for platform, label, excluded in (("ios", "iOS", "Android"), ("android", "Android", "iOS")):
            with self.subTest(platform=platform):
                task = self.task()
                task["acceptancePlatforms"] = [platform]
                task["deviceAcceptance"]["requiredPlatforms"] = [platform]
                result = self.run_ui("({html:renderDeviceAcceptance(),draft:deviceAcceptanceDraft()})", task)
                coverage = result["html"].split('data-section-title="测试包与设备"')[0]
                self.assertIn(label, coverage)
                self.assertNotIn(excluded, coverage)
                options = re.search(r'<select id="device-platform".*?</select>', result["html"]).group()
                self.assertIn(f'value="{platform}" selected', options)
                self.assertNotIn(excluded, options)
                self.assertEqual(result["draft"]["platform"], platform)

    def test_target_platform_change_invalidates_old_device_confirmation(self):
        result = self.run_ui("(()=>{Object.assign(deviceAcceptanceDraft(),{platform:'android',installedBuildConfirmed:true});task.acceptancePlatforms=['ios'];return deviceAcceptanceDraft();})()")
        self.assertEqual(result["platform"], "ios")
        self.assertFalse(result["installedBuildConfirmed"])

    def test_older_backend_blocks_device_creation_import_mode_and_start(self):
        for intake in ("new", "existing_plan", "existing_requirement"):
            with self.subTest(intake=intake):
                result = self.run_ui("startDiscussion().then(()=>({requests,toasts}))", setup=f"health.capabilities={{}};ui.acceptanceMode='device_after_commit';ui.intakeMode={json.dumps(intake)};")
                self.assertEqual(result["requests"], [])
                self.assertIn("服务需空闲后重启", result["toasts"][0][0])
        pending = self.task(committed=False, stage="execute")
        result = self.run_ui("changeTaskAcceptanceMode('device_after_commit',['ios']).then(()=>({requests,html:renderAcceptanceModeControl()}))", pending, "health.capabilities={};")
        self.assertEqual(result["requests"], [])
        self.assertRegex(result["html"], r'id="taskAcceptanceMode" disabled')
        self.assertIn("服务需空闲后重启", result["html"])
        setup = "health.capabilities={};Object.assign(deviceAcceptanceDraft(),{buildUrl:'https://jenkins.example/1/',packageVersion:'1',deviceId:'phone',appId:'game',installedBuildConfirmed:true});"
        result = self.run_ui("startDeviceAcceptance().then(()=>({requests,html:renderDeviceAcceptance()}))", setup=setup)
        self.assertEqual(result["requests"], [])
        self.assertRegex(result["html"], r'id="startDeviceAcceptance"[^>]*disabled')
        self.assertIn("服务需空闲后重启", result["html"])
        manual = self.run_ui("startDiscussion().then(()=>requests)", setup="health.capabilities={};")
        self.assertEqual(manual[0]["payload"]["acceptanceMode"], "manual_before_commit")

    def test_device_page_does_not_offer_manual_global_approval(self):
        html = self.run_ui("renderDeviceAcceptance()")
        self.assertIn("测试包 / 分发链接", html)
        self.assertIn("Android", html)
        self.assertIn("iOS", html)
        self.assertIn("逐条", html)
        self.assertNotIn('id="approveVerification"', html)
        self.assertNotIn('data-manual-check', html)
        self.assertRegex(html, r'id="startDeviceAcceptance"[^>]*disabled')

    def test_recheck_uses_existing_platform_receipts_and_reports_current_blocker(self):
        task = self.task()
        task["verification"]["revision"] = 7
        ios = dict(self.device_run("i", "ios", "passed"), caseDigest="cases")
        android = dict(self.device_run("a", "android", "passed"), caseDigest="cases")
        emulator = dict(android, id="emulator", deviceKind="emulator")
        task["deviceAcceptance"].update(status="waiting_implementation", currentCaseDigest="cases",
                                        runs=[ios, android, emulator], error="导出检查失败")
        setup = "health.capabilities.deviceAcceptanceResultRecheck=true;"
        result = self.run_ui("recheckDeviceResult().then(()=>({html:renderDeviceAcceptance(), requests, toasts}))", task, setup)
        self.assertEqual(result["requests"], [{"url": "/api/tasks/task-1/device-acceptance/recheck-result",
            "payload": {"commitId": "a" * 40, "caseDigest": "cases", "runIds": ["a", "i"], "revision": 7}}])
        self.assertIn('id="recheckDeviceResult"', result["html"])
        self.assertNotIn("请先安装测试包到手机", result["html"])
        self.assertIn(["导出检查失败", True], result["toasts"])
        decision = self.run_ui("renderDeviceAcceptance()", task, setup + "task.deviceAcceptance.status='waiting_decision';")
        self.assertIn("任务等待业务决定复核", decision)
        self.assertIn('id="recheckDeviceResult"', decision)
        for mutation in ("task.archivedAt='today';", "task.manualCompletion={at:'today'};",
                         "task.jobState='queued';", "task.deviceAcceptance.currentCaseDigest='new';",
                         "task.deviceAcceptance.runs[0].caseScope='subset';", "delete health.capabilities.deviceAcceptanceResultRecheck;"):
            with self.subTest(mutation=mutation):
                self.assertEqual(self.run_ui("recheckDeviceResult().then(()=>[requests,renderDeviceResultRecheck()])",
                                             task, setup + mutation), [[], ""])

    def test_recheck_of_an_existing_approval_is_scoped_to_the_active_task_view(self):
        task = self.task(stage="knowledge")
        task["verification"].update(approved=True, source="device_acceptance", revision=8, runIds=["i"])
        task["acceptancePlatforms"] = ["ios"]
        task["deviceAcceptance"].update(status="passed", currentCaseDigest="cases",
            runs=[dict(self.device_run("i", "ios", "passed"), caseDigest="cases")])
        setup = "health.capabilities.deviceAcceptanceResultRecheck=true;"
        self.assertIn('id="recheckDeviceResult"', self.run_ui("renderDeviceResultRecheck()", task, setup))
        self.assertEqual(self.run_ui("renderDeviceResultRecheck()", task, setup + "ui.viewStage='verify';"), "")
        self.assertEqual(self.run_ui("renderDeviceResultRecheck()", task, setup + "task.verification.runIds=['old'];"), "")
        stale = self.run_ui("recheckDeviceResult().then(()=>({toasts,task}))", task, setup +
            "post=async()=>{const previous=task;task={id:'other-task'};return {task:previous};};")
        self.assertEqual(stale["task"]["id"], "other-task")
        self.assertEqual(stale["toasts"], [])
        for change in ("reply.deviceAcceptance.runs[0].id='later';",
                       "reply.deviceAcceptance.currentCaseDigest='changed';", "reply.verification.revision=50;",
                       "reply.verification.runIds=['old'];", "reply.verification.source='manual';"):
            with self.subTest(change=change):
                response = self.run_ui("recheckDeviceResult().then(()=>null,e=>e.message)", task, setup +
                    "post=async()=>{const reply=structuredClone(task);reply.verification.runIds=['i'];"
                    + change + "return {task:reply};};")
                self.assertIn("核实期间已变化", response)
        happy = self.run_ui("recheckDeviceResult().then(()=>toasts)", task,
            setup + "post=async()=>{const reply=structuredClone(task);reply.verification.runIds=['i'];return {task:reply};};")
        self.assertIn("核验通过", happy[0][0])

    def test_confirmed_start_binds_exact_commit_and_does_not_approve(self):
        setup = "Object.assign(deviceAcceptanceDraft(),{buildUrl:'https://fir.example.test/game?release_id=abc123',packageVersion:'1.0',deviceId:'phone',appId:'game.id',installedBuildConfirmed:true});"
        result = self.run_ui("startDeviceAcceptance().then(()=>({requests,approved:task.verification.approved,draft:ui.deviceAcceptanceDraft}))", setup=setup)
        payload = result["requests"][0]["payload"]
        self.assertEqual(result["requests"][0]["url"], "/api/tasks/task-1/device-acceptance/start")
        self.assertEqual(payload["commitId"], "a" * 40)
        self.assertEqual(payload["buildUrl"], "https://fir.example.test/game?release_id=abc123")
        self.assertTrue(payload["installedBuildConfirmed"])
        self.assertNotIn("boundCommitId", payload)
        self.assertFalse(result["approved"])
        self.assertFalse(result["draft"]["installedBuildConfirmed"])

    def test_new_commit_invalidates_installed_build_confirmation(self):
        result = self.run_ui("(()=>{deviceAcceptanceDraft().installedBuildConfirmed=true;task.git.commitId='new';return deviceAcceptanceDraft();})()")
        self.assertFalse(result["installedBuildConfirmed"])
        self.assertEqual(self.run_ui("startDeviceAcceptance().then(()=>requests)"), [])

    def test_subset_and_logviewer_payload_keep_original_case_indexes(self):
        task = self.task()
        task["execution"] = {"result": {"manual_cases": [{"title": "first"}, {"title": "second"}, {"title": "third"}]}}
        setup = "Object.assign(deviceAcceptanceDraft(),{buildUrl:'https://fir.example/app',packageVersion:'1',deviceId:'phone',appId:'app.id',installedBuildConfirmed:true,caseScope:'subset',caseIndexes:[2],logSource:'logviewer',logviewerUrl:'http://127.0.0.1:8775'});"
        result = self.run_ui("startDeviceAcceptance().then(()=>requests)", task, setup)
        self.assertEqual(result[0]["payload"]["caseIndexes"], [2])
        self.assertEqual(result[0]["payload"]["logSource"], "logviewer")
        self.assertEqual(result[0]["payload"]["logviewerUrl"], "http://127.0.0.1:8775")

    def test_old_backend_cannot_silently_run_full_suite_for_subset_request(self):
        task = self.task()
        task["execution"] = {"result": {"manual_cases": [{"title": "first"}]}}
        common = "health.capabilities={deviceAcceptance:true};Object.assign(deviceAcceptanceDraft(),{buildUrl:'https://fir.example/app',packageVersion:'1',deviceId:'phone',appId:'app.id',installedBuildConfirmed:true});"
        for extra, message in (("ui.deviceAcceptanceDraft.caseScope='subset';", "不支持选择部分用例"),
                               ("ui.deviceAcceptanceDraft.logSource='logviewer';", "不支持 LogViewer")):
            result = self.run_ui("startDeviceAcceptance().then(()=>({requests,toasts}))", task, common + extra)
            self.assertEqual(result["requests"], [])
            self.assertIn(message, result["toasts"][0][0])
        request = self.run_ui("startDeviceAcceptance().then(()=>requests)", task, common)[0]
        self.assertNotIn("caseIndexes", request["payload"])
        self.assertEqual(request["payload"]["logSource"], "appium")

    def test_partial_pass_never_renders_platform_as_fully_accepted(self):
        task = self.task()
        run = self.device_run(status="passed")
        run.update({"caseScope": "subset", "selectedCaseIndexes": [0]})
        run["cases"].append({"index": 1, "title": "optional", "required": False, "status": "not_run", "evidence": []})
        task["deviceAcceptance"]["runs"] = [run]
        html = self.run_ui("renderDeviceAcceptance()", task)
        self.assertIn("本次部分用例，尚非整套验收", html)
        self.assertIn("本轮未测试", html)
        self.assertNotIn("必测项已通过", html)

    def test_case_definition_change_resets_subset_and_installation_confirmation(self):
        task = self.task()
        task["execution"] = {"result": {"manual_cases": [{"title": "first"}, {"title": "second"}]}}
        result = self.run_ui("(()=>{Object.assign(deviceAcceptanceDraft(),{caseScope:'subset',caseIndexes:[1],installedBuildConfirmed:true});task.deviceAcceptance.currentCaseDigest='changed';return deviceAcceptanceDraft();})()", task)
        self.assertEqual(result["caseScope"], "all")
        self.assertEqual(result["caseIndexes"], [0])
        self.assertFalse(result["installedBuildConfirmed"])

    def test_history_is_readonly_and_evidence_is_escaped_authenticated_on_demand(self):
        task = self.task()
        task["deviceAcceptance"]["runs"] = [self.device_run("old"), self.device_run("new")]
        html = self.run_ui("renderDeviceAcceptance()", task)
        self.assertIn("start &lt;game&gt;", html)
        self.assertIn("actual &lt;reason&gt;", html)
        self.assertIn("历史记录，不计入本次验收", html)
        self.assertNotIn('data-device-review-run="old"', html)
        self.assertIn('data-device-review-run="new"', html)
        self.assertIn('data-device-artifact="/api/tasks/', html)
        self.assertNotIn('<img src="/api/', html)
        unsafe = self.run_ui("renderDeviceEvidence([{type:'screenshot',url:'javascript:alert(1)',label:'<img onerror=evil>'}])")
        self.assertNotIn("javascript:", unsafe)
        self.assertNotIn("<img onerror", unsafe)

    def test_review_requires_reason_and_rejects_historical_round(self):
        task = self.task()
        task["deviceAcceptance"]["runs"] = [self.device_run("old"), self.device_run("new")]
        self.assertEqual(self.run_ui("reviewDeviceCase('new',0,'passed').then(()=>requests)", task), [])
        setup = "ui.deviceReviewNotes={'new:0':'checked screenshot and log','old:0':'old note'};"
        result = self.run_ui("(async()=>{await reviewDeviceCase('old',0,'passed');await reviewDeviceCase('new',0,'passed');return requests;})()", task, setup)
        self.assertEqual(result, [{"url": "/api/tasks/task-1/device-acceptance/review", "payload": {"runId": "new", "caseIndex": 0, "decision": "passed", "note": "checked screenshot and log"}}])

    def test_failure_feedback_contains_package_and_round_evidence(self):
        task = self.task()
        task["deviceAcceptance"]["runs"] = [self.device_run()]
        result = self.run_ui("(()=>{openDeviceBugfix('r1');return ui;})()", task)
        self.assertTrue(result["deviceBugfixOpen"])
        for expected in ("r1", "https://jenkins.example/123/", "phone-1", "after.png", "a" * 40):
            self.assertIn(expected, result["bugfixDescription"])

    def test_commit_text_distinguishes_implementation_from_device_acceptance(self):
        html = self.run_ui("renderCommit()", self.task(committed=False, stage="commit"))
        self.assertIn("提交后仍需打包并完成目标平台真机验收", html)
        self.assertNotIn("我已确认文件选择、自动验证和人工验收结果", html)
        self.assertNotIn('id="backToVerify"', html)
        old = self.run_ui("renderCommit()", self.task(mode="manual_before_commit", committed=False, stage="commit"))
        self.assertIn("我已确认文件选择、自动验证和人工验收结果", old)
        completed = self.run_ui("renderCommit()")
        self.assertIn('id="goDeviceAcceptance"', completed)

    def test_platform_summary_uses_latest_current_commit_run_only(self):
        task = self.task()
        task["deviceAcceptance"]["runs"] = [self.device_run("android-old", status="passed"), self.device_run("android-current", status="failed"), self.device_run("ios-old", platform="ios", status="passed", commit_id="old-commit")]
        html = self.run_ui("renderDeviceAcceptance()", task)
        top = html.split('data-section-title="测试包与设备"')[0]
        self.assertNotIn("必测项已通过", top)
        self.assertIn("尚未验收", top)
        self.assertIn("失败", top)

    def test_changed_case_digest_makes_old_same_commit_run_readonly(self):
        task = self.task()
        old = self.device_run()
        old["caseDigest"] = "old-cases"
        task["deviceAcceptance"].update(currentCaseDigest="current-cases", runs=[old])
        result = self.run_ui("({current:deviceRunCurrent(task.deviceAcceptance.runs[0]),html:renderDeviceAcceptance()})", task)
        self.assertFalse(result["current"])
        self.assertNotIn('data-device-review-run="r1"', result["html"])

    def test_interrupted_or_cleanup_failed_runs_cannot_be_reviewed_to_pass(self):
        for status, cleanup in (("cancelled", ""), ("interrupted", ""), ("error", ""), ("blocked", "session cleanup failed")):
            with self.subTest(status=status, cleanup=cleanup):
                task = self.task()
                run = self.device_run(status=status)
                run["cleanupError"] = cleanup
                run["cases"][0]["status"] = "needs_review"
                task["deviceAcceptance"]["runs"] = [run]
                result = self.run_ui("reviewDeviceCase('r1',0,'passed').then(()=>({requests,html:renderDeviceRun(task.deviceAcceptance.runs[0])}))", task, "ui.deviceReviewNotes={'r1:0':'checked'};")
                self.assertEqual(result["requests"], [])
                self.assertRegex(result["html"], r'data-device-review-decision="passed" disabled')
                if cleanup:
                    self.assertIn("设备会话未正常关闭", result["html"])

    def test_environment_failure_without_screenshot_cannot_be_approved(self):
        task = self.task()
        run = self.device_run(status="blocked")
        run["cases"][0]["evidence"] = [{"type": "log", "url": "/api/tasks/task-1/device-acceptance/artifacts/r1/error.log"}]
        task["deviceAcceptance"]["runs"] = [run]
        result = self.run_ui("reviewDeviceCase('r1',0,'passed').then(()=>({requests,html:renderDeviceRun(task.deviceAcceptance.runs[0])}))", task, "ui.deviceReviewNotes={'r1:0':'server never connected'};")
        self.assertEqual(result["requests"], [])
        self.assertRegex(result["html"], r'data-device-review-decision="passed" disabled')
        self.assertRegex(result["html"], r'data-device-review-decision="failed" disabled')

    def test_platform_does_not_report_pass_for_missing_evidence_or_incomplete_run(self):
        for status, finished, screenshot in (("blocked", True, True), ("failed", True, True), ("needs_review", True, True), ("passed", False, True), ("passed", True, False)):
            with self.subTest(status=status, finished=finished, screenshot=screenshot):
                task = self.task()
                run = self.device_run(status=status)
                run["cases"][0]["status"] = "passed"
                if not finished:
                    run.pop("finishedAt")
                if not screenshot:
                    run["cases"][0]["evidence"] = []
                task["deviceAcceptance"]["runs"] = [run]
                html = self.run_ui("renderDeviceAcceptance()", task)
                coverage = html.split('data-section-title="测试包与设备"')[0]
                self.assertNotIn("必测项已通过", coverage)
                if status == "passed":
                    self.assertIn("验收记录不完整，需重测", coverage)

    def test_platform_pass_requires_every_planned_required_case(self):
        task = self.task()
        task["execution"] = {"result": {"manual_cases": [{"title": "first", "required": True}, {"title": "missing", "required": True}]}}
        task["deviceAcceptance"]["runs"] = [self.device_run(status="passed")]
        html = self.run_ui("renderDeviceAcceptance()", task)
        self.assertIn("验收记录不完整，需重测", html)
        self.assertNotIn("必测项已通过", html)

    def test_step_rows_describe_real_action_and_execution_status(self):
        html = self.run_ui("renderDeviceStep({action:{action:'tap',x:20,y:40,reason:'打开关卡'},status:'executed'})")
        self.assertIn("点击 (20, 40) · 已执行", html)
        self.assertIn("打开关卡", html)
        self.assertNotIn('"action"', html)

    def test_authenticated_artifact_preview_survives_rerender(self):
        setup = """
const target={children:[],replaceChildren(node){this.children=[node];}};
const button={dataset:{deviceArtifact:'/api/tasks/task-1/device-acceptance/artifacts/r1/check.log',deviceArtifactKind:'log'},
  disabled:false,isConnected:true,textContent:'log',parentElement:{querySelector:()=>target}};
global.fetch=async (url,options)=>{requests.push({url,options});return {ok:true,blob:async()=>new Blob(['verified <log>'],{type:'text/plain'})};};
"""
        result = self.run_ui("openDeviceArtifact(button).then(()=>({requests,html:renderDeviceEvidence([{type:'log',url:button.dataset.deviceArtifact}])}))", setup=setup)
        self.assertEqual(result["requests"][0]["options"]["headers"]["X-Requirement-Flow-Token"], "secret")
        self.assertTrue(result["requests"][0]["url"].startswith("/api/projects/project/tasks/"))
        self.assertNotIn("secret", result["requests"][0]["url"])
        self.assertIn("verified &lt;log&gt;", result["html"])


if __name__ == "__main__":
    unittest.main()
