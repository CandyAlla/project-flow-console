"""A completed recheck request remains evidence, not a new repair command."""
from __future__ import annotations

import copy
import unittest

import test_review_recovery as fixtures


server = fixtures.server


class ReviewRepairFeedbackTests(unittest.TestCase):
    for _name in (
        "setUp", "tearDown", "seed_waiting_review", "seed_case", "seed_log_baseline",
        "seed_execution_task", "quick_result", "write", "implementation_result",
        "concrete_review", "old_log", "own_log", "code_path", "scanner_path",
        "services", "drain", "assert_pending_acceptance",
    ):
        locals()[_name] = getattr(fixtures.ReviewRecoveryTests, _name)
    log_text = staticmethod(fixtures.ReviewRecoveryTests.log_text)

    def seed_prior_request(self):
        identity, payload = self.seed_waiting_review()
        task = server.TASKS[identity]
        prior = ("本轮只读核实五项阻塞，checks 必须逐字保留五个 ID。"
                 "产品要求：无合法候选时保留原盘，不调用旧救助；双端各自 50/50。"
                 "未授权 Unity 编译和发布。")
        task["execution"]["automaticRecovery"].update(feedback=prior, repairKind="review")
        task["userInputHistory"] = [{"role": "user", "source": "execution", "note": prior,
                                     "answers": {}, "time": "2026-12-10T20:10:47+08:00"}]
        with server.mutate_task(identity):
            pass
        return identity, payload, prior

    def assert_request_partition(self, prompt, prior, current_tag="round-delta"):
        delta = prompt.split(f"<{current_tag}>", 1)[1].split(f"</{current_tag}>", 1)[0]
        history = prompt.split("<prior-round-request>", 1)[1].split("</prior-round-request>", 1)[0]
        self.assertNotIn(prior, delta)
        self.assertIn(prior, history)
        self.assertIn("实际修复仍存在的问题", delta)
        self.assertIn("不是本轮新增的阶段指令", history)
        self.assertIn("真实用户的持续只读", history)
        self.assertIn("不得由本提示解除", history)

    def repair_response(self, payload, prior):
        def implement(_identity, prompt, *_args, **_kwargs):
            self.assert_request_partition(prompt, prior)
            self.write(self.code_path, "class Feature { public bool Repaired => true; }\n")
            return copy.deepcopy(payload), None
        return implement

    def test_automatic_repair_does_not_reissue_completed_readonly_request(self):
        identity, payload, prior = self.seed_prior_request()
        original_inputs = copy.deepcopy(server.TASKS[identity]["userInputHistory"])
        with self.services(
            implementation=self.repair_response(payload, prior),
            classification=AssertionError("Concrete Review repair must not become another recheck"),
        ) as calls:
            server.run_automatic_review_recovery(identity)
        task = server.get_task_copy(identity)
        calls["standard"].assert_called_once()
        calls["model"].assert_not_called()
        calls["review"].assert_called_once()
        self.assert_pending_acceptance(task, payload["manual_cases"])
        self.assertEqual(task["userInputHistory"], original_inputs)
        self.assertEqual(task["execution"]["automaticRecovery"]["feedback"], prior)

    def test_direct_execution_continuation_also_separates_stored_request(self):
        identity, payload, prior = self.seed_prior_request()
        with self.services(
            implementation=self.repair_response(payload, prior),
            classification=AssertionError("Direct repair must retain its implementation route"),
        ) as calls:
            server.execution_job(identity, prior, retry_review_only=False)
        calls["standard"].assert_called_once()
        calls["review"].assert_called_once()
        self.assert_pending_acceptance(server.get_task_copy(identity), payload["manual_cases"])

    def assert_specialized_repair_preserves_request(self, mode, current_tag):
        identity, payload, prior = self.seed_prior_request()
        task = server.TASKS[identity]
        task["execution"].update(mode=mode, feedback=prior)
        if mode == "bugfix":
            task["stage"] = "bugfix"
            task["bugfix"].update(status="running", description="原 Bug 复现和修复范围必须保留。")
        with server.mutate_task(identity):
            pass
        original_inputs = copy.deepcopy(task["userInputHistory"])

        def implement(_identity, prompt, *_args, **_kwargs):
            self.assert_request_partition(prompt, prior, current_tag)
            if mode == "bugfix":
                self.assertIn("原 Bug 复现和修复范围必须保留。", prompt)
            self.write(self.code_path, "class Feature { public bool Repaired => true; }\n")
            return copy.deepcopy(payload), None

        with self.services(
            implementation=implement,
            classification=AssertionError("Concrete Review repair must retain the original mode"),
        ) as calls:
            server.run_automatic_review_recovery(identity)
        task = server.get_task_copy(identity)
        calls["standard"].assert_called_once()
        calls["review"].assert_called_once()
        self.assertEqual(task["execution"]["status"], "complete")
        self.assertEqual(task["execution"]["mode"], mode)
        self.assertEqual(task["userInputHistory"], original_inputs)
        self.assertEqual(task["execution"]["automaticRecovery"]["feedback"], prior)
        self.assertFalse(task["verification"]["approved"])

    def test_acceptance_repair_preserves_prior_product_supplements(self):
        self.assert_specialized_repair_preserves_request("acceptance_fix", "acceptance-feedback")

    def test_bugfix_repair_preserves_prior_product_supplements(self):
        self.assert_specialized_repair_preserves_request("bugfix", "current-bugfix-feedback")

    def test_new_product_feedback_stays_current_and_history_is_unchanged(self):
        identity, _payload, prior = self.seed_prior_request()
        task = server.get_task_copy(identity)
        feedback = "本轮修复保存问题；继续保留无候选时不触发旧救助，禁止扩大到其他任务。"
        before = copy.deepcopy(task)
        prompt = server.execution_prompt(task, feedback)
        delta = prompt.split("<round-delta>", 1)[1].split("</round-delta>", 1)[0]
        history = prompt.split("<prior-round-request>", 1)[1].split("</prior-round-request>", 1)[0]
        self.assertIn(feedback, delta)
        self.assertNotIn(prior, delta)
        self.assertIn(prior, history)
        self.assertEqual(task, before)

    def test_explicit_verify_intent_cannot_be_promoted_to_automatic_repair(self):
        identity, _payload, _prior = self.seed_prior_request()
        choices = server.get_task_copy(identity)["execution"]["recoveryChoices"]
        server.prepare_execution_request(identity, False, feedback="持续只读；本轮不要修改代码。",
            recovery_choice={"id": "verify", "revision": choices["revision"]})
        task = server.TASKS[identity]
        task["execution"].update(status="needs_attention", phase="review", reviewStatus="complete",
                                  review=self.concrete_review())
        self.assertTrue(server.blocker_recovery.readonly_verification(task["execution"]))
        with self.services(
            implementation=AssertionError("A real verify request cannot start a writer"),
            classification=AssertionError("This recovery entry should not run a recheck"),
            review=AssertionError("This recovery entry should not run a reviewer"),
        ) as calls:
            server.run_automatic_review_recovery(identity)
        calls["standard"].assert_not_called()
        calls["review"].assert_not_called()
        self.assertTrue(server.blocker_recovery.readonly_verification(server.TASKS[identity]["execution"]))
        self.assertFalse(server.TASKS[identity]["verification"]["approved"])


if __name__ == "__main__":
    unittest.main()
