"""Prepared device plans retain only their previously authorized external commit."""
import contextlib
import copy
import unittest
from unittest import mock

import device_acceptance
import device_case_plan
import external_commit_registration as registration
import reviewed_external_diagnostics as diagnostics
import task_queue
import test_external_commit_registration as fixture


class ReviewedDeviceCasePreparationTests(unittest.TestCase):
    request = fixture.RegistrationTests.request

    def setUp(self):
        fixture.RegistrationTests.setUp(self)
        self.c.LOCK = contextlib.nullcontext()
        self.c.get_task_copy.side_effect = lambda _: copy.deepcopy(self.task)
        self.c.required_manual_case_indexes.return_value = [0]
        self.task["execution"]["result"]["manual_cases"].append({"title": "升级后恢复原分组", "required": True})
        registration.register(self.c, self.task["id"], self.request())
        self.c.command_ok.return_value = self.task["git"]["commitId"]

    def prepare(self, title="验证安装升级"):
        originals = device_acceptance.cases_for(self.task)
        row = {"id": "upgrade", "title": title, "required": True, "sourceIndexes": list(range(len(originals))),
               "priority": "P0", "precondition": "安装上个版本", "steps": ["升级并重启"],
               "expected": "原分组保持", "log_filters": [], "expected_logs": [], "failure_signals": [],
               "automation": {"readiness": "ready", "missingPrerequisites": [],
                              "target": {"description": "实验分组", "requiredTexts": ["分组"], "forbiddenTargets": []}}}
        return device_case_plan.apply(self.c, self.task["id"], {"schemaVersion": 1,
                    "sourceDigest": device_case_plan.digest(originals), "cases": [row]})

    def test_registration_survives_preparation_and_second_preparation(self):
        receipt = self.task["reviewedExternalRegistration"]
        decision, initial_state = receipt["digest"], receipt["stateDigest"]
        first_cases = device_acceptance.cases_for(self.task)
        self.prepare()
        self.assertEqual(first_cases, self.task["deviceAcceptance"]["casePlan"]["originalCases"])
        self.assertTrue(diagnostics._upgrade_case({"manual_cases": first_cases}))
        self.assertFalse(diagnostics._upgrade_case(self.task["execution"]["result"]))
        self.assertNotEqual(initial_state, receipt["stateDigest"])
        self.assertEqual(initial_state, receipt["registeredStateDigest"])
        self.prepare("复核同一升级要求")
        self.assertEqual(initial_state, receipt["registeredStateDigest"])
        self.assertEqual(decision, receipt["digest"])
        self.assertEqual("pendingTesting", task_queue.queue_state(self.task))
        self.assertTrue(registration.authorized_for_device(self.c, self.task))
        self.assertEqual(([0], True), device_case_plan.selection(self.task, {}))
        device = {"selectedCaseIndexes": [0], "platform": "android", "deviceKind": "real",
                  "buildIdentitySource": "device_observed", "caseScope": "subset", "config": {}}
        with mock.patch.object(device_acceptance, "validate_request", return_value=device):
            updated = device_acceptance.start(self.c, "task", {"commitId": self.head})
        run = updated["deviceAcceptance"]["runs"][-1]
        self.assertEqual((run["status"], run["cases"][0]["title"]), ("queued", "复核同一升级要求"))
        self.c.launch_job.assert_called_once()
        self.assertFalse(self.task["verification"]["approved"])

    def test_edited_and_replaced_cases_cannot_start_or_renew_authorization(self):
        self.prepare()
        before = copy.deepcopy(self.task)
        for kind in ("edit", "replace", "plan", "commit"):
            self.task = copy.deepcopy(before)
            self.c.git_status.return_value = self.status
            cases = self.task["execution"]["result"]["manual_cases"]
            if kind == "edit":
                cases[0]["expected"] = "另一项结果"
            elif kind == "replace":
                cases[:] = [{"id": "different", "required": False}]
            elif kind == "plan":
                self.task["deviceAcceptance"]["casePlan"]["mapping"] = []
            else:
                self.c.git_status.return_value = {**self.status, "head": "other", "digest": "other"}
            with self.subTest(kind=kind):
                self.assertFalse(registration.authorized_for_device(self.c, self.task))
                with self.assertRaises(ValueError):
                    device_acceptance.require_startable(self.c, self.task, {"commitId": self.head})
                with self.assertRaises(ValueError):
                    self.prepare()
                self.assertEqual(before["reviewedExternalRegistration"], self.task["reviewedExternalRegistration"])

    def test_unsealed_replacement_of_originals_cannot_restore_upgrade_qualification(self):
        self.prepare()
        self.prepare("再次归并")
        original = self.task["deviceAcceptance"]["casePlanHistory"][0]["originalCases"]
        # Another plausible upgrade scenario must still match the exact registered bytes.
        original[0]["title"] += "（替代用例）"
        self.assertTrue(diagnostics._upgrade_case({"manual_cases": original}))
        self.assertFalse(registration.authorized_for_device(self.c, self.task))
        with self.assertRaises(ValueError):
            device_acceptance.require_startable(self.c, self.task, {"commitId": self.head})

    def test_concurrent_git_change_does_not_install_or_seal_prepared_cases(self):
        before = copy.deepcopy(self.task)
        self.c.git_status.side_effect = [self.status, {**self.status, "head": "next", "digest": "next"}]
        with self.assertRaisesRegex(ValueError, "Git"):
            self.prepare()
        self.assertEqual(before, self.task)
