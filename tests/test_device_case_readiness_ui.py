from __future__ import annotations

import unittest

import test_device_discovery_ui as fixture


@unittest.skipUnless(fixture.NODE, "Node.js required")
class DeviceCaseReadinessUiTests(unittest.TestCase):
    setUpClass = classmethod(fixture.DeviceDiscoveryUiTests.setUpClass.__func__)
    task = fixture.DeviceDiscoveryUiTests.task
    device_run = fixture.DeviceDiscoveryUiTests.device_run

    def plan_task(self):
        task = self.task()
        task["execution"] = {"result": {"manual_cases": [
            {"id": "RSL-UI", "title": "回流实验英文按钮", "required": True, "sourceIndexes": [0, 46],
             "precondition": "应用已安装", "steps": ["打开回流实验"], "expected": "A / Off、B / Reset、C / Easier 清晰显示",
             "automation": {"readiness": "ready", "missingPrerequisites": [],
                            "target": {"description": "只检查回流残局清档实验", "requiredTexts": ["回流残局清档", "A / Off"], "forbiddenTargets": ["排行榜跨期合并"]}}},
            {"id": "RSL-STORAGE", "title": "存储发布中断恢复", "required": True, "sourceIndexes": [3, 17],
             "automation": {"readiness": "needs_setup", "missingPrerequisites": ["需要带备份的历史残局与逐写点故障注入入口"], "target": {"description": "存储恢复"}}},
            {"id": "RSL-EXTERNAL", "title": "构建与平台证据", "required": True, "sourceIndexes": [35, 41, 43],
             "automation": {"readiness": "external", "missingPrerequisites": ["需要 Unity 构建及 Firebase 后台证据"], "target": {"description": "外部记录"}}},
        ]}}
        task["deviceAcceptance"].update({"currentCaseDigest": "prepared-digest", "casePlan": {
            "schemaVersion": 1, "sourceDigest": "old-digest", "preparedCaseDigest": "prepared-digest",
            "originalCount": 47, "caseCount": 3, "preparedAt": "2026-10-29T10:00:00+08:00"}})
        return task

    def run_ui(self, expression, task=None, setup="", fields=None):
        return fixture.DeviceDiscoveryUiTests.run_ui(self, expression, task or self.plan_task(),
            "health.capabilities.deviceAcceptanceCasePlan=true;" + setup, fields)

    def test_prepared_task_defaults_to_ready_without_changing_backend_or_logs(self):
        result = self.run_ui("({draft:deviceAcceptanceDraft(),html:renderDeviceAcceptance()})")
        self.assertEqual(result["draft"]["caseScope"], "ready")
        self.assertEqual(result["draft"]["caseIndexes"], [0])
        self.assertEqual(result["draft"]["automationBackend"], "appium")
        self.assertEqual(result["draft"]["logSource"], "appium")
        self.assertIn('value="ready" selected', result["html"])
        self.assertNotIn('value="all"', result["html"])
        self.assertIn("原 47 条整理为 3 条", result["html"])
        self.assertIn("可自动执行 1 条，缺前置条件 1 条，外部验收 1 条", result["html"])

    def test_preparation_conditions_and_merge_provenance_are_visible(self):
        html = self.run_ui("renderDeviceAcceptance()")
        for text in ("合并原用例 2 条（1、47）", "只检查回流残局清档实验", "目标识别文字：回流残局清档 · A / Off",
                     "需要带备份的历史残局与逐写点故障注入入口", "需要 Unity 构建及 Firebase 后台证据", "合并重复用例不减少必测要求"):
            self.assertIn(text, html)
        self.assertIn('<details open><summary>查看本次测试用例', html)

    def test_start_only_sends_ready_indexes_with_preserved_logviewer(self):
        result = self.run_ui("startDeviceAcceptance().then(()=>({requests,approved:task.verification.approved}))",
            setup="markReady(android);Object.assign(deviceAcceptanceDraft(),{logSource:'logviewer',logviewerUrl:'http://127.0.0.1:8775'});deviceDiscoveryState().preparedKey=devicePreparationKey(deviceAcceptanceDraft());")
        self.assertEqual(len(result["requests"]), 1)
        payload = result["requests"][0]["payload"]
        self.assertEqual(payload["caseIndexes"], [0])
        self.assertEqual(payload["logSource"], "logviewer")
        self.assertEqual(payload["logviewerUrl"], "http://127.0.0.1:8775")
        self.assertFalse(result["approved"])

    def test_missing_or_external_conditions_cannot_be_checked(self):
        html = self.run_ui("renderDeviceAcceptance()", setup="deviceAcceptanceDraft().caseScope='subset';")
        self.assertRegex(html, r'data-device-case-index="1"[^>]*disabled')
        self.assertRegex(html, r'data-device-case-index="2"[^>]*disabled')
        self.assertNotRegex(html, r'data-device-case-index="0"[^>]*disabled')
        result = self.run_ui("startDeviceAcceptance().then(()=>({requests,toasts}))",
            setup="markReady();Object.assign(deviceAcceptanceDraft(),{caseScope:'subset',caseIndexes:[1,2]});")
        self.assertEqual(result["requests"], [])
        self.assertIn("至少选择一条可自动执行", result["toasts"][0][0])

    def test_stale_all_scope_cannot_start_missing_prerequisite_cases(self):
        result = self.run_ui("startDeviceAcceptance().then(()=>requests)",
            setup="markReady();Object.assign(deviceAcceptanceDraft(),{caseScope:'all',caseIndexes:[0,1,2]});")
        self.assertEqual(result[0]["payload"]["caseIndexes"], [0])

    def test_no_ready_cases_disables_start_but_preserves_requirements(self):
        task = self.plan_task()
        task["execution"]["result"]["manual_cases"][0]["automation"].update({"readiness": "needs_setup", "missingPrerequisites": ["缺少可见入口"]})
        result = self.run_ui("startDeviceAcceptance().then(()=>({requests,html:renderDeviceAcceptance(),required:task.execution.result.manual_cases.map(x=>x.required)}))", task, "markReady();")
        self.assertEqual(result["requests"], [])
        self.assertEqual(result["required"], [True, True, True])
        self.assertIn("当前没有可自动执行的用例", result["html"])
        self.assertRegex(result["html"], r'id="startDeviceAcceptance"[^>]*disabled')

    def test_ready_claim_with_missing_condition_fails_closed(self):
        task = self.plan_task()
        task["execution"]["result"]["manual_cases"][0]["automation"]["missingPrerequisites"] = ["尚未准备旧档"]
        result = self.run_ui("startDeviceAcceptance().then(()=>({requests,draft:deviceAcceptanceDraft()}))", task, "markReady();")
        self.assertEqual(result["requests"], [])
        self.assertEqual(result["draft"]["caseIndexes"], [])

    def test_old_worker_never_falls_back_to_full_suite(self):
        for capability in ("deviceAcceptanceCasePlan", "deviceAcceptanceSubset"):
            with self.subTest(capability=capability):
                result = self.run_ui("startDeviceAcceptance().then(()=>({requests,html:renderDeviceAcceptance()}))",
                    setup=f"markReady();delete health.capabilities.{capability};")
                self.assertEqual(result["requests"], [])
                self.assertIn("不会启动整套用例", result["html"])
                self.assertRegex(result["html"], r'id="startDeviceAcceptance"[^>]*disabled')

    def test_stale_plan_blocks_start_and_preserves_device_choice(self):
        result = self.run_ui("startDeviceAcceptance().then(()=>({requests,html:renderDeviceAcceptance(),draft:deviceAcceptanceDraft()}))",
            setup="markReady();task.deviceAcceptance.currentCaseDigest='changed';")
        self.assertEqual(result["requests"], [])
        self.assertIn("整理结果已过期", result["html"])
        self.assertEqual(result["draft"]["deviceId"], "ios-fixture")

    def test_maintenance_recheck_required_blocks_start_but_keeps_recheck_available(self):
        result = self.run_ui("startDeviceAcceptance().then(()=>({requests,html:renderDeviceAcceptance()}))",
            setup="markReady();health.capabilities.deviceAcceptanceCommitRecheck=true;task.deviceAcceptance.casePlan.maintenanceRecheckRequired=true;")
        self.assertEqual(result["requests"], [])
        self.assertIn("原维护核实证据已过期", result["html"])
        self.assertIn("核实并关联当前提交", result["html"])
        self.assertRegex(result["html"], r'id="startDeviceAcceptance"[^>]*disabled')
        self.assertNotRegex(result["html"], r'id="recheckDeviceCommit"[^>]*disabled')
        resumed = self.run_ui("startDeviceAcceptance().then(()=>requests)",
            setup="markReady();task.deviceAcceptance.casePlan.maintenanceRecheckRequired=false;")
        self.assertEqual(resumed[0]["payload"]["caseIndexes"], [0])

    def test_old_run_is_labeled_and_cannot_be_reviewed_or_count_as_pass(self):
        task = self.plan_task()
        old = self.device_run(status="passed")
        old["caseDigest"] = "old-digest"
        task["deviceAcceptance"]["runs"] = [old]
        result = self.run_ui("({html:renderDeviceAcceptance(),current:deviceRunCurrent(task.deviceAcceptance.runs[0])})", task)
        self.assertFalse(result["current"])
        self.assertIn("整理前 / 旧版用例记录", result["html"])
        self.assertNotIn("必测项已通过", result["html"])
        self.assertNotIn('data-device-review-run=', result["html"])

    def test_ready_only_pass_is_partial_not_whole_acceptance(self):
        task = self.plan_task()
        run = self.device_run(status="passed")
        run.update({"caseDigest": "prepared-digest", "caseScope": "subset", "selectedCaseIndexes": [0]})
        for i in (1, 2):
            run["cases"].append({"index": i, "title": f"Missing {i}", "required": True, "status": "not_run", "evidence": []})
        task["deviceAcceptance"]["runs"] = [run]
        html = self.run_ui("renderDeviceAcceptance()", task)
        self.assertIn("部分用例，尚未整套验收", html)
        self.assertIn("缺前置条件和外部验收项继续保留", html)
        self.assertNotIn("必测项已通过", html)
        self.assertNotIn("目标平台真机验收已通过", html)

    def test_unprepared_tasks_and_manual_mode_keep_original_defaults(self):
        for task in (self.task(), {**self.plan_task(), "acceptanceMode": "manual_before_commit"}):
            with self.subTest(mode=task["acceptanceMode"]):
                result = self.run_ui("({draft:deviceAcceptanceDraft(),html:renderDeviceAcceptance()})", task)
                self.assertEqual(result["draft"]["caseScope"], "all")
                self.assertIn("整套用例（默认）", result["html"])
                self.assertNotIn('value="ready"', result["html"])
                self.assertNotIn("缺前置条件 1 条", result["html"])

    def test_model_failure_categories_and_retries_are_specific(self):
        for category, label in (("model_transport", "模型连接中断"), ("model_timeout", "模型判断超时"), ("model_format", "模型返回格式异常")):
            task = self.plan_task()
            run = self.device_run(status="blocked")
            run["caseDigest"] = "prepared-digest"
            run["cases"][0].update({"blocker_category": category, "model_retries": [{"category": "format", "reason": "重复字段 <test>"}]})
            task["deviceAcceptance"]["runs"] = [run]
            html = self.run_ui("renderDeviceRun(task.deviceAcceptance.runs[0])", task)
            self.assertIn(label, html)
            self.assertIn("模型恢复记录 · 1", html)
            self.assertIn("格式修正：重复字段 &lt;test&gt;", html)
            self.assertIn("不重复已经执行的手机动作", html)
            self.assertIn("尚不能认定产品失败", html)
        task["deviceAcceptance"]["runs"][0]["cases"][0].update({"blocker_category": "", "verdict_guard": "target_unconfirmed"})
        self.assertIn("测试目标尚未确认", self.run_ui("renderDeviceRun(task.deviceAcceptance.runs[0])", task))

    def test_prerequisite_and_target_text_is_escaped(self):
        task = self.plan_task()
        for case in task["execution"]["result"]["manual_cases"]:
            case["automation"]["target"]["description"] = '<img src=x onerror="evil()">'
            case["automation"]["target"]["requiredTexts"] = ["<script>evil()</script>"]
        task["execution"]["result"]["manual_cases"][1]["automation"]["missingPrerequisites"] = ["<svg onload=evil()>"]
        html = self.run_ui("renderDeviceAcceptance()", task)
        self.assertNotIn("<script>evil()", html)
        self.assertNotIn("<svg onload", html)
        self.assertNotIn("<img src=x", html)
        self.assertIn("&lt;script&gt;evil()&lt;/script&gt;", html)


if __name__ == "__main__":
    unittest.main()
