from __future__ import annotations

import copy
import unittest

import device_case_plan
import test_device_commit_gate as fixture

server = fixture.server


class DeviceCasePlanCommitTests(unittest.TestCase):
    for _name in ("setUp", "tearDown", "seed_execution_task", "quick_result", "write", "seed_log_baseline",
                  "failed_log_result", "execute", "old_log", "own_log", "code_path", "scanner_path", "ready",
                  "manual_commit", "no_models", "confirmed", "payload", "observed", "start",
                  "assert_refused_before_device", "recheck", "recheck_payload"):
        locals()[_name] = getattr(fixture.DeviceCommitGateTests, _name)
    log_text = staticmethod(fixture.DeviceCommitGateTests.log_text)

    def test_case_preparation_requires_fresh_same_head_receipt_without_erasing_failure(self):
        task_id, original = self.confirmed(changed=True)
        old_receipt = copy.deepcopy(original["execution"]["commitCheckRecheck"])
        originals = original["execution"]["result"]["manual_cases"]
        payload = {"schemaVersion": 1, "sourceDigest": device_case_plan.digest(originals), "cases": [{
            "id": "UI", "sourceIndexes": list(range(len(originals))), "title": "目标显示", "required": True,
            "priority": "P0", "precondition": "目标应用已安装", "steps": ["检查指定目标"], "expected": "目标文字完整",
            "log_filters": [], "expected_logs": [], "failure_signals": [],
            "automation": {"readiness": "ready", "missingPrerequisites": [],
                           "target": {"description": "本任务目标", "requiredTexts": ["本任务目标"], "forbiddenTargets": []}},
        }]}
        prepared = device_case_plan.apply(server, task_id, payload)
        self.assertTrue(prepared["deviceAcceptance"]["casePlan"]["maintenanceRecheckRequired"])
        self.assertIn("核实并关联当前提交", self.assert_refused_before_device(task_id))
        refreshed = self.recheck(task_id)
        self.assertEqual(refreshed["git"]["commitId"], original["git"]["commitId"])
        self.assertFalse(refreshed["deviceAcceptance"]["casePlan"]["maintenanceRecheckRequired"])
        self.assertEqual(refreshed["execution"]["commitCheckRecheck"]["sourceSignature"], server.commit_check_recheck.source_signature(refreshed))
        self.assertIn(old_receipt, refreshed["execution"]["commitCheckRecheckHistory"])
        self.assertEqual(refreshed["execution"]["result"]["verification"], original["execution"]["result"]["verification"])
        queued = self.start(task_id)
        self.assertEqual(queued["deviceAcceptance"]["runs"][-1]["caseScope"], "subset")
        self.assertFalse(queued["verification"]["approved"])


if __name__ == "__main__":
    unittest.main()
