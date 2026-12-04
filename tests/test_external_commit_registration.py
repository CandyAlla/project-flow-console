import contextlib
import copy
import unittest
from unittest import mock

import device_acceptance
import external_commit_registration as register
import reviewed_external_diagnostics as diagnostics
import task_queue


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        base, self.head = "b" * 40, "a" * 40
        basis = {"head": self.head, "worktree": "/task", "code_digest": "git", "plan_digest": "plan"}
        command = f"python3 -B Tools/check_save_upgrade_risks.py --base {base} --json"
        evidence = ["MANUAL_UPGRADE_REQUIRED、RED，候选包必须实测覆盖升级。"]
        self.issue = {"id": "gap", "status": "open", "evidence": evidence}
        case = {"title": "升级后保留原分组", "required": True, "precondition": "准备真实旧包和残局。",
                "steps": ["保留数据执行跳版本及连续覆盖升级。"], "expected": "原进度保持。",
                "failure_signals": ["覆盖安装后丢失进度。"]}
        recheck = {"status": "complete", "finishedAt": "now", "result": {"checks": [self.issue]}, "baseline": basis,
                   "run": {"sessionSlot": "blockerRecheck", "runId": "run", "threadId": "thread", "finishedAt": "now",
                           "toolCompletions": 1, "commandExecutions": [{"command": command, "exitCode": 2}]}}
        self.task = {"id": "task", "stage": "execute", "jobState": "idle", "worktree": {"path": "/task"},
                     "knowledgeUsage": {"runs": [{"id": "run", "threadId": "thread", "stage": "blocker-recheck",
                                                  "status": "completed", "outputApplied": True}]},
                     "acceptanceMode": "device_after_commit", "acceptancePlatforms": ["android"],
                     "plan": {"approved": True}, "ruleContract": {"digest": "rules"}, "verification": {"approved": False},
                     "git": {"committed": False}, "execution": {
                         "status": "needs_attention", "result": {"outcome": "ready_for_verification", "issues": [],
                             "manual_cases": [case]},
                         "completionBlockers": ["gap: 需要核实"],
                         "blockerRecheck": recheck,
                         "recovery": {"issues": [self.issue]}, "checkResults": {"items": [{
                             "recovery_issue_id": "gap", "record_id": "record", "check_id": "scan",
                             "check": "存档升级风险扫描", "status": "failed", "reason_category": "failed",
                             "command": command, "context": {"current": basis}, "freshness": {"status": "current"},
                             "route": "blocking", "scope": "起点到当前工作区，含未跟踪文件", "evidence": evidence}]}}}
        self.c = mock.Mock()
        self.c.WorkflowError = ValueError
        self.status = {"head": self.head, "entries": [], "digest": "git"}
        self.c.git_status.return_value = self.status
        self.c.unfinished_git_operation.return_value = ""
        self.c.current_review_binding.return_value = []
        self.c.get_task_state_copy.side_effect = lambda _: copy.deepcopy(self.task)
        self.c.GIT_WRITE_LOCK = contextlib.nullcontext()
        self.c.checkout_git_operation.side_effect = lambda _: contextlib.nullcontext()
        self.c.mutate_task.side_effect = lambda _: contextlib.nullcontext(self.task)
        self.c.now_iso.return_value = "now"
        self.c.command_ok.return_value = "feat: experiment"
        self.enter = contextlib.ExitStack()
        self.addCleanup(self.enter.close)
        patch = lambda path, **kw: self.enter.enter_context(mock.patch.object(path[0], path[1], **kw))
        self.review = patch((register.reviewed_external_commit, "find_review"), return_value={"id": "review"})
        patch((register.task_rules, "validate_binding"), return_value=[])
        self.binding = patch((register.task_rules, "check_binding"), return_value=None)
        patch((register.task_rules, "current_digest"), return_value="rules")
        patch((register.commit_business_recheck, "require_current"))
        patch((diagnostics, "_git"), return_value=f"{self.head} {base}\n".encode())
        patch((diagnostics, "_manual_report"), return_value=True)

    def request(self):
        view = register.candidate(self.c, self.task)
        self.assertIsNotNone(view)
        return {**view, "reason": "同一历史失败保留，升级由真机复验。"}

    def test_records_real_head_and_retains_evidence_for_device_admission(self):
        payload = self.request()
        result = copy.deepcopy(self.task["execution"])
        self.assertEqual(self.head, register.register(self.c, "task", payload))
        self.assertEqual(result, self.task["execution"])
        self.assertFalse(self.task["verification"]["approved"])
        self.assertEqual("waiting_build", self.task["deviceAcceptance"]["status"])
        self.assertEqual("pendingTesting", task_queue.queue_state(self.task))
        self.assertTrue(register.authorized_for_device(self.c, self.task))
        self.c.command_ok.return_value = self.head
        device_acceptance.require_startable(self.c, self.task, {"commitId": self.head})
        device_acceptance.require_implementation(self.c, self.task, for_device=True)
        self.assertEqual(self.head, register.register(self.c, "task", payload))
        self.c.add_event.assert_called_once()
        self.task["execution"]["recovery"]["issues"].append({"id": "new", "status": "actionable"})
        self.assertFalse(register.authorized_for_device(self.c, self.task))
        with self.assertRaises(ValueError):
            register.register(self.c, "task", payload)
        with self.assertRaises(ValueError):
            device_acceptance.require_implementation(self.c, self.task, for_device=True)

    def test_rejects_empty_reason_stale_and_incomplete_decisions(self):
        payload = self.request()
        for key, value in (("reason", " "), ("head", "old"), ("digest", "old"), ("reviewId", "other"),
                           ("blockerIds", []), ("blockerIds", ["different"])):
            with self.subTest(key=key), self.assertRaises(ValueError):
                register.register(self.c, "task", {**payload, key: value})
        self.assertEqual("execute", self.task["stage"])
        self.assertFalse(self.task["git"]["committed"])
        self.c.add_event.assert_not_called()

    def test_pending_director_decision_invalidates_already_displayed_registration(self):
        payload = self.request()
        self.task["directorDecisionPending"] = {}
        self.assertIsNone(register.candidate(self.c, self.task))
        with self.assertRaises(ValueError):
            register.register(self.c, "task", payload)
        self.assertFalse(self.task["git"]["committed"])
        self.c.add_event.assert_not_called()

    def test_real_device_results_complete_only_the_current_registered_delivery(self):
        self.task["acceptancePlatforms"] = ["android", "ios"]
        result = self.task["execution"]["result"]
        result["issues"].append({"id": "upgrade", "status": "pending_verification"})
        result["manual_cases"][0]["issue_id"] = "upgrade"
        register.register(self.c, "task", self.request())
        self.c.required_manual_case_indexes.return_value = [0]
        digest = device_acceptance.case_digest(self.task)
        runs = self.task["deviceAcceptance"]["runs"]
        for platform in self.task["acceptancePlatforms"]:
            runs.append({"id": platform, "platform": platform, "commitId": self.head, "caseDigest": digest,
                         "status": "passed", "deviceKind": "real", "finishedAt": "now",
                         "cases": [{"index": 0, "status": "passed", "evidence": [{"type": "screenshot"}]}]})
            if platform == "android":
                device_acceptance.recompute(self.c, self.task)
                self.assertFalse(self.task["verification"]["approved"])
                self.assertNotIn("acceptedStateDigest", self.task["reviewedExternalRegistration"])

        stale = copy.deepcopy(self.task)
        stale["execution"]["result"]["issues"].append({"id": "upgrade-broken", "status": "actionable"})
        device_acceptance.recompute(self.c, stale)
        self.assertFalse(stale["verification"]["approved"])
        self.assertEqual("attention", task_queue.queue_state(stale))

        device_acceptance.recompute(self.c, self.task)
        self.assertTrue(self.task["verification"]["approved"])
        self.assertEqual("resolved", result["issues"][0]["status"])
        self.assertEqual([0], self.task["reviewedExternalRegistration"]["acceptedRequiredCaseIndexes"])
        self.assertEqual("done", task_queue.queue_state(self.task))
        old_runs = copy.deepcopy(runs)
        self.c.require_current_director_decision.side_effect = ValueError("等待确认同一决定")
        device_acceptance.recompute(self.c, self.task)
        self.assertFalse(self.task["verification"]["approved"])
        self.assertEqual(self.task["deviceAcceptance"]["status"], "waiting_decision")
        self.c.require_current_director_decision.side_effect = None
        changed = copy.deepcopy(self.task)
        changed["execution"]["result"]["issues"].append({"id": "new-failure", "status": "actionable"})
        device_acceptance.recompute(self.c, changed)
        self.assertFalse(changed["verification"]["approved"])
        device_acceptance.recompute(self.c, self.task)
        self.assertTrue(self.task["verification"]["approved"])
        self.assertEqual("done", task_queue.queue_state(self.task))
        self.assertEqual(self.task["deviceAcceptance"]["runs"], old_runs)
        self.assertEqual(len(result["issues"][0]["evidence"]), 1)
        for observation in (mock.patch.object(diagnostics, "_manual_report", return_value=False),
                            mock.patch.dict(self.status, head="c" * 40),
                            mock.patch.object(register.reviewed_external_commit, "find_review", return_value=None)):
            evidence_changed = copy.deepcopy(self.task)
            with observation:
                device_acceptance.recompute(self.c, evidence_changed)
                self.assertFalse(evidence_changed["verification"]["approved"])
                self.assertEqual(evidence_changed["deviceAcceptance"]["status"], "waiting_implementation")
            device_acceptance.recompute(self.c, evidence_changed)
            self.assertTrue(evidence_changed["verification"]["approved"])

    def test_rejects_active_jobs_missing_review_and_known_business_failures(self):
        self.task["activeJob"] = "execution"
        self.assertIsNone(register.candidate(self.c, self.task))
        self.task["activeJob"] = None
        self.review.return_value = None
        self.assertIsNone(register.candidate(self.c, self.task))
        self.review.return_value = {"id": "review"}
        self.binding.return_value = {"required": True}
        self.assertIsNone(register.candidate(self.c, self.task))
        self.binding.return_value = None
        self.task["execution"]["result"]["issues"].append({"id": "lost-save", "status": "actionable"})
        self.assertIsNone(register.candidate(self.c, self.task))

    def test_new_head_or_diagnostic_evidence_invalidates_confirmation(self):
        payload = self.request()
        self.task["execution"]["checkResults"]["items"][0]["record_id"] = "new evidence"
        with self.assertRaises(ValueError):
            register.register(self.c, "task", payload)
        self.task["execution"]["checkResults"]["items"][0]["record_id"] = "record"
        self.c.git_status.side_effect = [self.status, self.status, {**self.status, "head": "new", "digest": "new"}]
        with self.assertRaises(ValueError):
            register.register(self.c, "task", payload)
        self.assertFalse(self.task["git"]["committed"])
