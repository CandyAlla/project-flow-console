"""A browser must approve the same cases, rules and review round that it displayed."""
import copy
import types
import unittest
from unittest import mock

import test_controller as controller


server = controller.server


class ManualVerificationBasisTests(unittest.TestCase):
    tearDown = controller.ControllerTests.tearDown

    def setUp(self):
        controller.ControllerTests.setUp(self)
        self.key = controller.ControllerTests.seed_execution_task(self)
        self.task = server.TASKS[self.key]
        self.task.update(stage="verify", maxStageIndex=5)
        self.task["execution"].update(status="complete", review={"verdict": "pass"},
                                      result=controller.ControllerTests.quick_result(self))

    def basis(self):
        return server.get_task_copy(self.key)["execution"]["manualCaseRouting"]["approvalBasis"]

    def submit(self, checks, **extra):
        replies = []
        handler = types.SimpleNamespace(
            path=f"/api/tasks/{self.key}/verification",
            host_allowed=lambda: True, token_allowed=lambda: True,
            read_json=lambda: {"checks": checks, "note": "人工复测", **extra},
            send_json=lambda body: replies.append((200, body)),
            send_error_json=lambda error, status=400: replies.append((status, str(error))),
        )
        server.WorkflowHandler.do_POST(handler)
        return replies[0]

    def test_fresh_detail_can_approve_legacy_task_but_snapshot_cannot(self):
        original = copy.deepcopy(self.task)
        basis = self.basis()
        self.assertNotIn("manualCaseRouting", server.get_task_snapshot(self.key)["execution"])
        self.assertEqual(self.task, original)
        self.assertEqual(self.submit([True])[0], 400)
        self.assertFalse(self.task["verification"]["approved"])
        status, response = self.submit([True], approvalBasis=basis)
        self.assertEqual(status, 200, response)
        self.assertTrue(self.task["verification"]["approved"])
        self.assertEqual(self.task["stage"], "commit")
        self.assertNotIn("manualCaseRouting", self.task["execution"])

    def test_approval_rejects_non_boolean_values_in_required_and_optional_slots(self):
        self.task["execution"]["result"]["manual_cases"].append({"title": "附加", "required": False})
        basis = self.basis()
        for values in (["false", False], [1, True], [True, "true"], [True, None], [True]):
            with self.subTest(values=values):
                self.assertEqual(self.submit(values, approvalBasis=basis)[0], 400)
                self.assertFalse(self.task["verification"]["approved"])
        self.assertEqual(self.submit([True, False], approvalBasis=basis)[0], 200)

    def test_same_index_changed_expectation_or_new_round_requires_fresh_review(self):
        first = self.basis()
        self.task["execution"]["result"]["manual_cases"][0]["expected"] = "需要重新验证"
        self.assertNotEqual(self.basis(), first)
        self.assertEqual(self.submit([True], approvalBasis=first)[0], 400)
        second = self.basis()
        self.task["verification"]["revision"] = 2
        self.assertEqual(self.submit([True], approvalBasis=second)[0], 400)
        self.assertFalse(self.task["verification"]["approved"])
        third = self.basis()
        self.task.update(stage="bugfix", bugfix={"status": "verify"})
        self.assertEqual(self.submit([True], approvalBasis=third)[0], 400)
        self.assertEqual(self.submit([True], approvalBasis=self.basis())[0], 200)

    def test_check_is_repeated_inside_write_even_after_http_preflight(self):
        old = self.basis()
        original = server.approve_manual_verification

        def change_review(*args, **kwargs):
            self.task["execution"]["lastCodexRun"] = {"runId": "another-review"}
            return original(*args, **kwargs)

        with mock.patch.object(server, "approve_manual_verification", side_effect=change_review):
            status, message = self.submit([True], approvalBasis=old)
        self.assertEqual(status, 400)
        self.assertIn("验收轮次", message)
        self.assertFalse(self.task["verification"]["approved"])
