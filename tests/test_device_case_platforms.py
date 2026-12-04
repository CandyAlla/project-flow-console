import copy
import json
from pathlib import Path
import unittest
from unittest import mock

import device_acceptance
import device_case_plan
import device_case_platforms
from knowledge_usage_schema import schema_for_usage
import test_device_subset_acceptance as subset
import test_device_discovery_ui as ui_fixture


class CasePlatformTests(unittest.TestCase):
    def test_only_explicit_test_targets_narrow_legacy_rows(self):
        cases = [
            ({"title": "AT-06 Android覆盖升级与存储"}, ("android",)),
            ({"precondition": "Android真正新安装；准备AdMob"}, ("android",)),
            ({"precondition": "Android A/B两组候选样本，能够取得真实CloudX填充。"}, ("android",)),
            ({"precondition": "Android A/B样本，分别满足原广告保护规则。"}, ("android",)),
            ({"rule_check_scope": "提交后自动真机流程执行Android新安装、两组播放"}, ("android",)),
            ({"precondition": "iOS：首次插页赠道具尚未消费时与目标宝箱关组合"}, ("ios",)),
            ({"precondition": "Android/iOS：新安装分组", "platforms": ["ios"]}, ("android", "ios")),
            ({"title": "双端构建及iOS排除", "steps": ["构建Android和iOS"]}, ("android", "ios")),
            ({"precondition": "Android 日志仅作参考"}, ("android", "ios")),
            ({"precondition": "Android设备不适用"}, ("android", "ios")),
            ({"precondition": "Android设备及其他平台都需验证"}, ("android", "ios")),
            ({"precondition": "iOS设备", "steps": ["还要在安卓实测"]}, ("android", "ios")),
            ({"precondition": "手机已安装", "platforms": ["ios"]}, ("android", "ios")),
            ({"precondition": "iOS设备，验证抽奖", "platforms": ["ios"]}, ("ios",)),
        ]
        for case, expected in cases:
            with self.subTest(case=case):
                self.assertEqual(device_case_platforms.scope(case), expected)

    def test_native_device_contract_keeps_old_records_and_nondevice_requests_compatible(self):
        root = Path(__file__).resolve().parents[1]
        for stage in ("execution", "acceptance-fix"):
            stored = json.loads((root / "schemas" / f"{stage}.schema.json").read_text())
            self.assertNotIn("platforms", stored["properties"]["manual_cases"]["items"]["required"])
            for mode in ("device_after_commit", "manual_before_commit"):
                request = subset.server.manual_case_output_schema(stored, {"acceptanceMode": mode})
                item = schema_for_usage(request, False)["properties"]["manual_cases"]["items"]
                self.assertEqual("platforms" in item["required"], mode == "device_after_commit")
                self.assertEqual("platforms" in item["properties"], mode == "device_after_commit")

    def test_prepared_groups_retain_union_of_original_obligations(self):
        originals = [{"precondition": "iOS设备"}, {"precondition": "Android设备"}]
        cases = [{"sourceIndexes": [0, 1], "precondition": "iOS设备"}, {"sourceIndexes": [0]}]
        plan = {"originalCases": originals, "sourceDigest": device_case_plan.digest(originals),
                "preparedCaseDigest": device_case_plan.digest(cases)}
        task = {"execution": {"result": {"manual_cases": cases}}, "deviceAcceptance": {"casePlan": plan}}
        self.assertEqual(device_case_platforms.matrix(task), [("android", "ios"), ("ios",)])
        plan["sourceDigest"] = "stale"
        self.assertEqual(device_case_platforms.matrix(task), [("android", "ios")] * 2)


class PlatformGateTests(unittest.TestCase):
    setUp = subset.DeviceSubsetAcceptanceTests.setUp
    git = subset.DeviceSubsetAcceptanceTests.git
    seed = subset.DeviceSubsetAcceptanceTests.seed
    seed_committed = subset.DeviceSubsetAcceptanceTests.seed_committed
    start_payload = subset.DeviceSubsetAcceptanceTests.start_payload
    suite = subset.DeviceSubsetAcceptanceTests.suite
    execute = subset.DeviceSubsetAcceptanceTests.execute
    add_run = subset.DeviceSubsetAcceptanceTests.add_run

    def seed_cases(self):
        task = self.seed_committed()
        case = task["execution"]["result"]["manual_cases"][0]
        task["execution"]["result"]["manual_cases"] = [
            {**case, "title": title, "precondition": condition, "required": True}
            for title, condition in [("安卓分组", "Android设备"), ("首奖", "iOS设备"), ("共同流程", "双端")]
        ]
        return task

    def start_platform(self, platform, **extra):
        server = subset.server
        with mock.patch.object(server, "launch_job") as launch:
            server.start_device_acceptance(self.task_id, {**self.start_payload(platform), **extra})
        return launch.call_args.args[2]

    def test_real_workflow_runs_original_indexes_and_checks_both_targets(self):
        task = self.seed_cases()
        r = self.execute(self.start_platform("android"))
        self.assertEqual([x["title"] for x in r.call_args.args[1]], ["安卓分组", "共同流程"])
        self.assertFalse(task["verification"]["approved"])
        self.assertEqual(task["deviceAcceptance"]["runs"][-1]["cases"][1]["status"], "not_applicable")

        def failed_common(*args, **kwargs):
            data = self.suite(*args, **kwargs)
            data["status"] = "failed"
            data["cases"][1]["status"] = "failed"
            return data

        self.execute(self.start_platform("ios"), failed_common)
        ios = task["deviceAcceptance"]["runs"][-1]
        self.assertEqual(ios["selectedCaseIndexes"], [1, 2])
        self.assertFalse(task["verification"]["approved"])
        subset.server.review_device_acceptance(self.task_id, {"runId": ios["id"], "caseIndex": 2,
            "decision": "passed", "note": "人工核对本条原始截图与操作，符合共同流程。"})
        self.assertTrue(task["verification"]["approved"])
        self.assertEqual(task["verification"]["checks"], [True] * 3)
        self.assertEqual(ios["cases"][2]["automaticStatus"], "failed")
        self.assertTrue(device_acceptance.platform_runs_pass(task, device_acceptance.latest_runs(task), [0, 1, 2]))

    def test_wrong_platform_selection_and_evidence_do_not_pass(self):
        task = self.seed_cases()
        with self.assertRaisesRegex(subset.server.WorkflowError, "不适用"):
            self.start_platform("ios", caseIndexes=[0])
        self.assertFalse(task["deviceAcceptance"]["runs"])
        self.execute(self.start_platform("ios", caseIndexes=[1, 2]))
        self.assertEqual(task["deviceAcceptance"]["runs"][-1]["status"], "partial")
        self.execute(self.start_platform("android"))
        latest = device_acceptance.latest_runs(task)
        self.assertFalse(device_acceptance.platform_runs_pass(task, latest, [0, 1, 2]))
        # An older full-run failure remains a failure even if the failed case would now be out of scope.
        old = copy.deepcopy(latest["ios"])
        old.update(caseScope="all", status="failed")
        old.pop("applicableCaseIndexes")
        old.pop("selectedCaseIndexes")
        self.assertFalse(device_acceptance.platform_runs_pass(task, {**latest, "ios": old}, [0, 1, 2]))
        task["acceptancePlatforms"] = ["android"]
        self.assertFalse(device_acceptance.platform_runs_pass(task, latest, [0, 1, 2]))


@unittest.skipUnless(ui_fixture.NODE, "Node.js required")
class PlatformUiTests(unittest.TestCase):
    setUpClass = classmethod(ui_fixture.DeviceDiscoveryUiTests.setUpClass.__func__)
    task = ui_fixture.DeviceDiscoveryUiTests.task
    device_run = ui_fixture.DeviceDiscoveryUiTests.device_run
    run_ui = ui_fixture.DeviceDiscoveryUiTests.run_ui

    def test_device_page_uses_selected_platform_and_original_indexes(self):
        task = self.task()
        task["execution"] = {"result": {"manual_cases": [
            {"title": name, "required": True} for name in ("Android实验分组", "iOS首次赠道具", "共同流程")]}}
        task["deviceAcceptance"]["casePlatforms"] = [["android"], ["ios"], ["android", "ios"]]
        html = self.run_ui("renderDeviceAcceptance()", task, "markReady();deviceAcceptanceDraft().caseScope='subset';")
        self.assertIn('data-device-case-index="1"', html)
        self.assertIn('data-device-case-index="2"', html)
        self.assertNotIn('data-device-case-index="0"', html)
        self.assertIn("iOS首次赠道具", html)
        self.assertNotIn("Android实验分组", html)
        android = self.run_ui("renderDeviceAcceptance()", task, "deviceAcceptanceDraft().platform='android';")
        self.assertIn("Android实验分组", android)
        self.assertNotIn("iOS首次赠道具", android)
