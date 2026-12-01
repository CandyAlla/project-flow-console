"""Discussion rules survive actual planning, execution and acceptance gates.

Run: python3 -m unittest discover -s tests -p 'test_task_rules_flow.py' -v

External model responses, the process-slot lease and recovery-policy selection
are replaced. This suite exercises the legacy bounded cycle; continuous
execution has its own controller tests. Each test owns a linked Git worktree
and task directory. No live task, project, model service or Unity session is used.
"""
from __future__ import annotations

import contextlib
import copy
import threading
import unittest
from pathlib import Path
from unittest import mock

import test_controller as controller
import test_recovery_end_to_end as recovery


server = controller.server


class TaskRulesFlowTests(unittest.TestCase):
    for _name in (
        "write", "quick_result", "seed_log_baseline", "failed_log_result",
        "paired_failed_result", "assert_failed_unchanged", "implementation_result",
        "classification", "assert_pending_acceptance", "old_log", "own_log",
        "code_path", "scanner_path",
    ):
        locals()[_name] = getattr(recovery.RecoveryEndToEndTests, _name)
    log_text = staticmethod(recovery.RecoveryEndToEndTests.log_text)

    def setUp(self):
        recovery.RecoveryEndToEndTests.setUp(self)
        main_repo = self.repo
        self.repo = self.root / "isolated-worktree"
        controller.run(["git", "worktree", "add", "-b", "rules-fixture", str(self.repo)], main_repo)
        for name, value in (
            ("REPO_ROOT", main_repo), ("WORKSPACE_ROOT", self.root),
            ("DOCS_ROOT", self.root / "docs"), ("HTML_TASK_ROOT", self.root / "html"),
        ):
            patch = mock.patch.object(server, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    tearDown = recovery.RecoveryEndToEndTests.tearDown

    def seed_execution_task(self, task_id="00000000-0000-0000-0000-000000000051"):
        identity = controller.ControllerTests.seed_execution_task(self, task_id)
        task = server.TASKS[identity]
        task["worktree"].update({"imported": True, "branch": "rules-fixture"})
        task["acceptanceMode"] = "manual"
        return identity

    @staticmethod
    def proposal():
        # The expected policy comes directly from the user's two decisions:
        # exclude Daily/PvP from experiment counters, keep inventory deductions.
        return {
            "rules": [{
                "id": "activity.main-only", "statement": "只有主线开局计入实验活动次数",
                "applies_to": ["主线关卡"], "excludes": ["Daily", "PvP"],
                "expected_behavior": "Daily/PvP 的开局、道具使用和复活均不增加实验计数",
                "source": "用户明确：PVP和Daily都不计入。",
            }, {
                "id": "inventory.normal", "statement": "使用道具照常扣除实际库存",
                "applies_to": ["主线关卡", "Daily", "PvP"], "excludes": [],
                "expected_behavior": "使用一个道具扣除一个库存；不参与实验不等于免费使用",
                "source": "用户后续更正：照常扣。",
            }],
            "checks": [{
                "check_id": "experiment.counter", "rule_ids": ["activity.main-only"],
                "scope": "MainGame experiment counters", "phase": "implementation",
                "required": True, "pass_criteria": "源代码所有计数入口均排除 Daily/PvP",
            }, {
                "check_id": "inventory.runtime", "rule_ids": ["inventory.normal"],
                "scope": "Daily/PvP inventory on current build", "phase": "acceptance",
                "required": True, "pass_criteria": "分别使用道具并确认实际库存减少一个",
            }],
        }

    def discussion_result(self, proposal=None):
        return {
            "summary": "主线计入实验，Daily/PvP 排除计数但库存照常扣除。",
            "worktree_slug": "main-counter-inventory-rules",
            "confirmed_facts": ["PVP和Daily都不计入实验。", "使用道具照常扣实际库存。"],
            "assumptions": [], "questions": [], "blocking_issues": [],
            "technical_checks": [], "ready_for_plan": True,
            "rule_contract": copy.deepcopy(proposal if proposal is not None else self.proposal()),
        }

    def seed_discussion(self):
        task_id = self.seed_log_baseline()
        task = server.TASKS[task_id]
        task["title"] = "主线实验活动与道具库存"
        task["stage"] = "discuss"
        task["discussion"] = {"status": "idle", "messages": [], "result": None, "threadId": None}
        task["plan"] = {"status": "idle", "approved": False, "markdown": "", "result": None}
        task["source"] = {"type": "text", "text": "PVP和Daily都不计入；使用道具照常扣。"}
        return task_id

    def post(self, task_id, action, payload=None):
        handler = server.WorkflowHandler.__new__(server.WorkflowHandler)
        handler.host_allowed = lambda: True
        handler.token_allowed = lambda: True
        handler.path = f"/api/tasks/{task_id}/{action}"
        handler.read_json = lambda: copy.deepcopy(payload or {})
        handler.send_json = mock.Mock()
        handler.send_error_json = mock.Mock()
        handler.do_POST()
        return handler

    def assert_post_ok(self, handler):
        self.assertFalse(handler.send_error_json.called, handler.send_error_json.call_args)
        handler.send_json.assert_called_once()

    @contextlib.contextmanager
    def models(self, replies, *, continuous=False):
        """Keep real workers/gates with an explicit recovery policy for this suite."""
        created, calls = [], []
        real_thread = threading.Thread
        real_arm_recovery = server.arm_automatic_recovery

        def capture_thread(*args, **kwargs):
            thread = real_thread(*args, **kwargs)
            created.append(thread)
            return thread

        def reply(task_id, operation, command, cwd, output, kind, **kwargs):
            phase = "recheck" if "blocker-recheck" in str(output) else kind
            if phase == "discussion" and operation == "plan":
                phase = "plan"
            calls.append({"phase": phase, "prompt": command[-1], "task_id": task_id})
            self.assertIn(phase, replies, f"Unexpected model boundary: {phase}")
            behavior = replies[phase]
            payload = behavior(task_id, command[-1]) if callable(behavior) else behavior
            payload = copy.deepcopy(payload)
            if phase == "recheck":
                # The real transport's dynamic schema requires this field for
                # tasks with rules; keep this mocked boundary equally strict.
                payload.setdefault("rule_contract_digest", server.task_rules.current_digest(server.get_task_copy(task_id)))
            return payload, f"isolated-{phase}-session"

        with mock.patch.object(server, "run_codex_structured", side_effect=reply), \
                mock.patch.object(server, "run_app_server_structured", side_effect=AssertionError("Unexpected fast transport")), \
                mock.patch.object(server, "global_job_slot", side_effect=lambda *_a: contextlib.nullcontext()), \
                mock.patch.object(server, "arm_automatic_recovery", side_effect=lambda execution, feedback="", **_kwargs:
                                  real_arm_recovery(execution, feedback, continuous=continuous)), \
                mock.patch.object(server.threading, "Thread", side_effect=capture_thread), \
                mock.patch.object(server.traceback, "print_exc"):
            state = {"threads": created, "calls": calls}
            try:
                yield state
            finally:
                self.drain(state)

    def drain(self, state):
        # Jobs can enqueue a continuation while the current worker is exiting.
        index = 0
        while index < len(state["threads"]):
            state["threads"][index].join(timeout=20)
            self.assertFalse(state["threads"][index].is_alive(), "Fixture worker did not finish")
            index += 1

    def discuss(self, task_id, state):
        server.launch_job(task_id, "discussion", lambda: server.initial_discussion_job(task_id))
        self.drain(state)
        task = server.get_task_copy(task_id)
        self.assertEqual(task["discussion"]["status"], "ready", task["discussion"].get("error"))
        self.assertEqual(task["ruleContract"]["status"], "draft")
        return task

    def approve_direct(self, task_id):
        response = self.post(task_id, "plan/direct")
        self.assert_post_ok(response)
        task = server.get_task_copy(task_id)
        self.assertEqual(task["ruleContract"]["status"], "confirmed")
        self.assertEqual(task["plan"]["ruleContractDigest"], task["ruleContract"]["digest"])
        return task

    def ready_contract(self, proposal=None):
        task_id = self.seed_discussion()
        with self.models({"discussion": self.discussion_result(proposal)}) as state:
            self.discuss(task_id, state)
            self.approve_direct(task_id)
        return task_id

    def result(self, task_id, *, finding="", outcome="completed"):
        payload = self.implementation_result(finding=finding, outcome=outcome)
        payload["rule_contract_digest"] = server.TASKS[task_id]["ruleContract"]["digest"]
        payload["verification"] = [{
            "check_id": "experiment.counter", "check": "主线计数代码检查",
            "scope": "MainGame experiment counters", "status": "passed",
            "command": "python3 Tools/verify_counter.py", "evidence": "exit 0: Daily/PvP excluded",
            "result": "计数入口检查通过", "supersedes": [],
        }, {
            "check_id": "inventory.runtime", "check": "Daily/PvP库存实测",
            "scope": "Daily/PvP inventory on current build", "status": "skipped",
            "command": "", "evidence": "当前构建尚未执行人工验收",
            "result": "实现已完成，待人工运行", "supersedes": [],
        }]
        for item in payload["manual_cases"]:
            item["rule_ids"] = ["activity.main-only", "inventory.normal"]
        return payload

    def recorded_result(self, task_id):
        """Build stored evidence through the same server-side stamping as a worker."""
        return server.merge_acceptance_fix_result(
            {}, self.result(task_id),
            context=server.execution_verification_context(self.repo, task_id),
        )

    def review_result(self, task_id, _prompt=""):
        task = server.get_task_copy(task_id)
        payload = {"verdict": "pass", "summary": "Reviewed approved counter and inventory paths",
                   "findings": [], "verification_gaps": ["当前构建待人工验收"],
                   "rule_contract_digest": task["ruleContract"]["digest"]}
        request = (task.get("execution") or {}).get("reviewObligationRequest")
        if server.review_obligations.required(request):
            # This helper explicitly represents a successful external reviewer.
            # Bind its response at call time; models() never repairs arbitrary
            # replies, including deliberately missing/wrong metadata fixtures.
            payload.update(finding_resolution_digest=request["request_digest"], finding_resolutions=[{
                "finding_id": item["finding_id"], "status": "resolved",
                "detail": "Synthetic successful reviewer response: fixture source satisfies the original finding.",
                "evidence_refs": [f"{self.code_path}:1"],
            } for item in request.get("obligations", [])])
        return payload

    def run_execution(self, task_id, state):
        response = self.post(task_id, "execute", {"flowMode": "standard"})
        self.assert_post_ok(response)
        self.drain(state)
        return server.get_task_copy(task_id)

    def assert_prompt_contract(self, state, phase, task):
        prompts = [item["prompt"] for item in state["calls"] if item["phase"] == phase]
        self.assertTrue(prompts, phase)
        for prompt in prompts:
            self.assertIn(task["ruleContract"]["digest"], prompt)
            self.assertIn("activity.main-only", prompt)
            self.assertIn("inventory.normal", prompt)
            self.assertIn("Daily", prompt)
            self.assertIn("扣除", prompt)

    def test_standard_plan_to_manual_acceptance_and_real_commit_share_confirmed_rules(self):
        task_id = self.seed_discussion()
        plan = {"summary": "Implement approved rules", "markdown": "# Plan\n\nImplement main counters.",
                "html": "<!doctype html><html><body>Approved flow</body></html>",
                "delivery_kind": "implementation", "blocking_issues": [],
                "scope": ["主线活动计数与道具库存"], "acceptance": ["验收Daily/PvP计数与扣库存"]}
        with self.models({"discussion": self.discussion_result(), "plan": plan,
                          "execution": lambda identity, _: self.result(identity),
                          "review": self.review_result}) as state:
            discussed = self.discuss(task_id, state)
            digest = discussed["ruleContract"]["digest"]
            server.launch_job(task_id, "plan", lambda: server.plan_job(task_id, {}, ""))
            self.drain(state)
            planned = server.get_task_copy(task_id)
            self.assertEqual(planned["plan"]["ruleContractDigest"], digest)
            self.assertIn(digest, Path(planned["plan"]["draftPath"]).read_text())
            self.assertEqual(planned["ruleContract"]["status"], "draft")
            self.assert_post_ok(self.post(task_id, "plan/approve"))
            self.assert_post_ok(self.post(task_id, "worktree"))
            self.drain(state)
            task = self.run_execution(task_id, state)

        self.assert_pending_acceptance(task, self.result(task_id)["manual_cases"])
        self.assertEqual(task["ruleContract"]["digest"], digest)
        self.assertEqual(task["ruleContract"]["status"], "confirmed")
        for phase in ("plan", "execution", "review"):
            self.assert_prompt_contract(state, phase, task)
        required_case = next(case for case in task["execution"]["result"]["manual_cases"]
                             if case.get("rule_check_id") == "inventory.runtime")
        self.assertTrue(required_case["required"])
        self.assertEqual(required_case["rule_ids"], ["inventory.normal"])
        with self.assertRaises(server.WorkflowError):
            server.approve_manual_verification(task_id, [False] * 31, "未运行")
        with self.assertRaises(server.WorkflowError):
            server.approve_manual_verification(task_id, [True] * 31, "旧清单通过但新增规则用例未测")
        case_count = len(task["execution"]["result"]["manual_cases"])
        server.approve_manual_verification(task_id, [True] * case_count, "逐项运行主线/Daily/PvP并确认库存正确")
        status = server.git_status(self.repo)
        commit = server.commit_task(task_id, "test: preserve approved counter rules", status["digest"],
                                    [self.code_path, self.own_log])
        committed = server.get_task_copy(task_id)
        self.assertTrue(committed["git"]["committed"])
        self.assertEqual(server.git_status(self.repo)["head"], commit)
        self.assertEqual(committed["ruleContract"], task["ruleContract"])
        self.assertEqual(committed["execution"]["result"]["rule_contract_digest"], digest)
        self.assertTrue(committed["verification"]["approved"])

    def test_direct_plan_still_inherits_rules_and_runs_independent_review(self):
        task_id = self.ready_contract()
        with self.models({"execution": lambda identity, _: self.result(identity),
                          "review": self.review_result}) as state:
            task = self.run_execution(task_id, state)
        self.assert_pending_acceptance(task, self.result(task_id)["manual_cases"])
        self.assertEqual(task["plan"]["mode"], "direct")
        self.assertEqual(task["execution"]["review"]["verdict"], "pass")
        self.assert_prompt_contract(state, "execution", task)
        self.assert_prompt_contract(state, "review", task)
        self.assertEqual(sum(row["phase"] == "review" for row in state["calls"]), 1)

    def test_direct_request_final_note_is_clarified_once_before_confirming_current_rules(self):
        task_id = self.seed_discussion()
        old = self.proposal()
        old["rules"][1].update({"statement": "使用道具不扣实际库存", "expected_behavior": "Daily/PvP道具免费使用",
                                "source": "用户早先回答：使用道具也不扣实际库存。"})
        with self.models({"discussion": self.discussion_result(old)}) as state:
            previous = self.discuss(task_id, state)["ruleContract"]
        with self.models({"discussion": self.discussion_result()}) as state:
            response = self.post(task_id, "plan/direct", {"note": "照常扣，之前不扣实际库存的回答作废"})
            self.assert_post_ok(response)
            self.drain(state)
        task = server.get_task_copy(task_id)
        self.assertIsNone(task["activeJob"])
        self.assertEqual(task["stage"], "execute", task["discussion"].get("error"))
        self.assertEqual(task["plan"]["mode"], "direct")
        self.assertEqual(task["ruleContract"]["status"], "confirmed")
        self.assertEqual(task["plan"]["ruleContractDigest"], task["ruleContract"]["digest"])
        self.assertNotEqual(task["ruleContract"]["digest"], previous["digest"])
        self.assertEqual(task["ruleContract"]["history"][-1]["rules"], previous["rules"])
        current = next(rule for rule in task["ruleContract"]["rules"] if rule["id"] == "inventory.normal")
        self.assertEqual(current["expected_behavior"], self.proposal()["rules"][1]["expected_behavior"])
        self.assertEqual([item["phase"] for item in state["calls"]], ["discussion"])
        self.assertIn("照常扣，之前不扣实际库存的回答作废", state["calls"][0]["prompt"])
        self.assertFalse(task["verification"]["approved"])

    def test_repeated_discussion_retains_omitted_rules_and_explicit_correction_archives_prior_version(self):
        task_id = self.seed_discussion()
        with self.models({"discussion": self.discussion_result()}) as state:
            original = self.discuss(task_id, state)["ruleContract"]
        omitted = self.discussion_result({"rules": [], "checks": []})
        with self.models({"discussion": omitted}):
            server.continue_discussion_job(task_id, {}, "继续核实主线计数")
        self.assertEqual(server.TASKS[task_id]["ruleContract"], original)
        replacement = copy.deepcopy(self.proposal()["rules"][1])
        replacement.update({"id": "inventory.normal-v2", "supersedes": ["inventory.normal"],
                            "source": "用户再次明确更正：仍照常扣，重试不能扣两次。",
                            "expected_behavior": "每次有效使用只扣一次，重试不重复扣库存"})
        with self.models({"discussion": self.discussion_result({"rules": [replacement], "checks": []})}):
            server.continue_discussion_job(task_id, {}, "仍照常扣，重试不能扣两次")
        changed = server.TASKS[task_id]["ruleContract"]
        self.assertEqual(changed["revision"], original["revision"] + 1)
        self.assertEqual({item["id"] for item in changed["rules"]}, {"activity.main-only", "inventory.normal-v2"})
        self.assertEqual(changed["history"][-1]["digest"], original["digest"])
        self.assertEqual(changed["history"][-1]["rules"], original["rules"])
        self.assertEqual(next(item for item in changed["checks"] if item["check_id"] == "inventory.runtime")["rule_ids"],
                         ["inventory.normal-v2"])
        self.assertEqual(changed["status"], "draft")

    def test_skipped_required_implementation_blocks_but_acceptance_waits_for_manual_verification(self):
        task_id = self.ready_contract()
        payload = self.result(task_id)
        payload["verification"][0].update({"status": "skipped", "evidence": "静态实施自检尚未执行"})
        task = server.TASKS[task_id]
        blockers = server.blocking_verification_checks(task, payload)
        self.assertEqual([row["check_id"] for row in blockers], ["experiment.counter"])
        routes = {item["check_id"]: item["route"] for item in task["execution"]["checkResults"]["items"]}
        self.assertEqual(routes["experiment.counter"], "blocking")
        self.assertEqual(routes["inventory.runtime"], "verification")
        self.assertEqual([row["status"] for row in payload["verification"]], ["skipped", "skipped"])

    def test_missing_implementation_result_cannot_be_hidden_by_omitting_the_check(self):
        task_id = self.ready_contract()
        payload = self.result(task_id)
        payload["verification"] = [row for row in payload["verification"] if row["check_id"] != "experiment.counter"]
        original = copy.deepcopy(payload)
        blockers = server.blocking_verification_checks(server.TASKS[task_id], payload)
        self.assertTrue(any(row["check_id"] == "experiment.counter" for row in blockers))
        self.assertEqual(payload, original)

    def test_missing_acceptance_result_remains_visible_without_becoming_implementation_failure(self):
        task_id = self.ready_contract()
        payload = self.recorded_result(task_id)
        payload["verification"] = [row for row in payload["verification"] if row["check_id"] != "inventory.runtime"]
        original = copy.deepcopy(payload)
        self.assertEqual(server.blocking_verification_checks(server.TASKS[task_id], payload), [])
        rows = server.TASKS[task_id]["execution"]["checkResults"]["items"]
        pending = next(row for row in rows if row["check_id"] == "inventory.runtime")
        self.assertEqual(pending["route"], "verification")
        self.assertEqual(payload, original)

    def test_rule_exclusion_and_optional_binding_cannot_waive_real_failed_check(self):
        proposal = self.proposal()
        proposal["checks"][0].update({"required": False, "phase": "acceptance"})
        task_id = self.ready_contract(proposal)
        payload = self.result(task_id)
        payload["verification"][0].update({"status": "failed", "evidence": "exit 1: Daily incremented counter",
                                           "route": "notice", "source": "observed", "rule_ids": ["activity.main-only"]})
        original = copy.deepcopy(payload["verification"][0])
        blockers = server.blocking_verification_checks(server.TASKS[task_id], payload)
        self.assertIn(original, blockers)
        row = server.TASKS[task_id]["execution"]["checkResults"]["items"][0]
        self.assertEqual((row["status"], row["route"], row["source"]), ("failed", "blocking", "reported"))
        self.assertEqual(payload["verification"][0], original)

    def test_foreign_rule_reference_in_discussion_cannot_replace_valid_contract(self):
        task_id = self.ready_contract()
        original = copy.deepcopy(server.TASKS[task_id]["ruleContract"])
        invalid = self.proposal()
        invalid["checks"][0]["rule_ids"] = ["invented.approval"]
        with self.models({"discussion": self.discussion_result(invalid)}):
            with self.assertRaises(ValueError):
                server.continue_discussion_job(task_id, {}, "继续核实")
        self.assertEqual(server.TASKS[task_id]["ruleContract"], original)

    def test_rule_change_expires_previous_scope_evidence_without_erasing_failed_history(self):
        task_id = self.ready_contract()
        task = server.TASKS[task_id]
        payload = self.recorded_result(task_id)
        failed = self.failed_log_result()["verification"][-1]
        payload["verification"].append(copy.deepcopy(failed))
        task["execution"]["result"] = copy.deepcopy(payload)
        self.assertEqual(server.blocking_verification_checks(task, task["execution"]["result"]), [])
        assessment = copy.deepcopy(task["execution"]["baselineLogAssessment"])
        before = server.execution_recheck_context(task, server.git_status(self.repo))
        self.assertIn("baselineLogAssessment", server.get_task_copy(task_id)["execution"])
        old_plan = copy.deepcopy(task["plan"])
        correction = copy.deepcopy(self.proposal()["rules"][0])
        correction.update({"source": "用户补充：重试同一局不重复增加实验活动次数。",
                           "expected_behavior": "仅主线新局计入实验；重试同局不重复计数，Daily/PvP仍不计入"})
        with self.models({"discussion": self.discussion_result({"rules": [correction], "checks": []})}):
            server.continue_discussion_job(task_id, {}, "重试同一局不重复计数")
        changed = server.get_task_copy(task_id)
        after = server.execution_recheck_context(server.TASKS[task_id], server.git_status(self.repo))
        self.assertEqual(before["code_digest"], after["code_digest"])
        self.assertEqual(before["head"], after["head"])
        self.assertNotEqual(before["plan_digest"], after["plan_digest"])
        self.assertEqual(changed["plan"], old_plan)
        self.assertNotIn("baselineLogAssessment", changed["execution"])
        self.assertFalse(server.baseline_log_checks.matches(failed, assessment, after))
        self.assertEqual(server.TASKS[task_id]["execution"]["result"], payload)
        self.assertEqual(server.TASKS[task_id]["execution"]["baselineLogAssessment"], assessment)
        self.assertFalse(changed["verification"]["approved"])
        self.assertTrue(server.task_rules.validate_binding(server.TASKS[task_id]))

    def test_plan_approval_rejects_rules_changed_after_plan_generation(self):
        task_id = self.seed_discussion()
        plan = {"summary": "Original Plan", "markdown": "# Plan\nMain counters only.",
                "html": "<!doctype html><html><body>Plan</body></html>", "blocking_issues": []}
        with self.models({"discussion": self.discussion_result(), "plan": plan}) as state:
            self.discuss(task_id, state)
            server.plan_job(task_id, {}, "")
        previous = copy.deepcopy(server.TASKS[task_id]["ruleContract"])
        replacement = copy.deepcopy(self.proposal()["rules"][1])
        replacement.update({"source": "用户补充：同一次道具操作重试只扣一次库存。",
                            "expected_behavior": "正常扣库存，但重复回调不能重复扣除"})
        with self.models({"discussion": self.discussion_result({"rules": [replacement], "checks": []})}):
            server.continue_discussion_job(task_id, {}, "重复回调不能重复扣除")
        response = self.post(task_id, "plan/approve")
        response.send_error_json.assert_called_once()
        response.send_json.assert_not_called()
        task = server.get_task_copy(task_id)
        self.assertFalse(task["plan"]["approved"])
        self.assertEqual(task["ruleContract"]["status"], "draft")
        self.assertEqual(task["plan"]["ruleContractDigest"], previous["digest"])
        self.assertNotEqual(task["ruleContract"]["digest"], previous["digest"])

    def test_wrong_or_missing_result_digest_and_foreign_manual_rule_cannot_reach_acceptance(self):
        for invalid in ("missing_digest", "wrong_digest", "foreign_manual_rule"):
            with self.subTest(invalid=invalid):
                task_id = self.ready_contract()
                payload = self.result(task_id)
                if invalid == "missing_digest":
                    payload.pop("rule_contract_digest")
                elif invalid == "wrong_digest":
                    payload["rule_contract_digest"] = "another-approved-task-digest"
                else:
                    payload["manual_cases"][0]["rule_ids"] = ["invented.approval"]
                original = copy.deepcopy(payload)
                with self.models({"execution": payload,
                                  "recheck": lambda identity, _: self.classification(identity, status="open")[0]}) as state:
                    task = self.run_execution(task_id, state)
                self.assertEqual(task["stage"], "execute")
                self.assertFalse(task["verification"]["approved"])
                self.assertFalse(task["git"]["committed"])
                self.assertGreater(task["execution"]["checkResults"]["counts"]["blocking"], 0)
                self.assertFalse(any(item["phase"] == "review" for item in state["calls"]))
                # Invalid transport metadata is evidence of a mismatch, not a
                # license to overwrite the model's report with the right hash.
                self.assertEqual(task["execution"]["result"].get("rule_contract_digest"),
                                 original.get("rule_contract_digest"))
                self.assertEqual(task["execution"]["result"]["manual_cases"][:31], original["manual_cases"])

    def test_repair_omitting_digest_cannot_borrow_previous_successful_result_binding(self):
        task_id = self.ready_contract()
        with self.models({"execution": lambda identity, _: self.result(identity),
                          "review": self.review_result}) as state:
            original = self.run_execution(task_id, state)
        self.assertEqual(original["stage"], "verify")
        missing = self.result(task_id)
        missing.pop("rule_contract_digest")
        missing["changed_files"] = []
        missing["summary"] = "反馈按当前规则已核实，无需修改代码"
        with self.models({"execution": missing, "review": self.review_result,
                          "recheck": lambda identity, _: self.classification(identity, status="open")[0]}) as state:
            response = self.post(task_id, "execute", {"flowMode": "standard", "feedback": "继续核对Daily排除计数规则"})
            self.assert_post_ok(response)
            self.drain(state)
        task = server.get_task_copy(task_id)
        self.assertEqual(task["stage"], "execute")
        self.assertFalse(task["verification"]["approved"])
        self.assertNotEqual(task["execution"]["result"].get("rule_contract_digest"), task["ruleContract"]["digest"])
        self.assertGreater(task["execution"]["checkResults"]["counts"]["blocking"], 0)
        self.assertFalse(any(item["phase"] == "review" for item in state["calls"]))
        self.assertEqual(task["execution"]["result"]["manual_cases"][:31], original["execution"]["result"]["manual_cases"][:31])

    def test_new_result_header_cannot_recertify_old_passed_check_after_rule_change(self):
        task_id = self.ready_contract()
        with self.models({"execution": lambda identity, _: self.result(identity),
                          "review": self.review_result}) as state:
            first = self.run_execution(task_id, state)
        self.assertEqual(first["stage"], "verify")
        old_row = copy.deepcopy(next(row for row in first["execution"]["result"]["verification"]
                                     if row["check_id"] == "experiment.counter"))
        old_digest = first["ruleContract"]["digest"]
        # Seed a reopened discussion retaining the previous delivery. The
        # ordinary UI correctly refuses clicking an already completed stage;
        # this case tests evidence reuse once a new revision is approved.
        with server.mutate_task(task_id) as reopened:
            reopened["stage"] = "discuss"
            reopened["plan"]["approved"] = False
        correction = copy.deepcopy(self.proposal()["rules"][0])
        correction.update({"source": "用户新增同局重试规则：同一关局重试不重复计数。",
                           "expected_behavior": "主线有效新局计入，Daily/PvP及同局重试均不重复计入"})
        with self.models({"discussion": self.discussion_result({"rules": [correction], "checks": []})}):
            server.continue_discussion_job(task_id, {}, "同一关局重试不重复计数")
            self.approve_direct(task_id)
        update = self.result(task_id)
        update["verification"] = [row for row in update["verification"] if row["check_id"] != "experiment.counter"]
        update["changed_files"] = []
        with self.models({"execution": update, "review": self.review_result,
                          "recheck": lambda identity, _: self.classification(identity, status="open")[0]}) as state:
            self.assert_post_ok(self.post(task_id, "execute", {
                "flowMode": "standard", "feedback": "按刚批准的新规则核实原实现",
            }))
            self.drain(state)
        task = server.get_task_copy(task_id)
        self.assertEqual(task["stage"], "execute")
        self.assertFalse(task["verification"]["approved"])
        self.assertNotEqual(task["ruleContract"]["digest"], old_digest)
        self.assertEqual(task["execution"]["result"]["rule_contract_digest"], task["ruleContract"]["digest"])
        current_row = next(row for row in task["execution"]["result"]["verification"]
                           if row["check_id"] == "experiment.counter")
        self.assertEqual(current_row, old_row)
        routed = next(row for row in task["execution"]["checkResults"]["items"]
                      if row["check_id"] == "experiment.counter")
        self.assertEqual((routed["status"], routed["route"]), ("passed", "blocking"))
        self.assertFalse(any(item["phase"] == "review" for item in state["calls"]))

    def test_actual_scope_observation_preserves_failed_ledger_and_rule_bound_manual_cases(self):
        task_id = self.ready_contract()
        payload = self.result(task_id)
        failures = self.paired_failed_result()["verification"][-2:]
        payload["verification"] += copy.deepcopy(failures)
        with self.models({"execution": payload, "review": self.review_result}) as state:
            task = self.run_execution(task_id, state)
        self.assert_pending_acceptance(task, payload["manual_cases"])
        self.assert_failed_unchanged(task, failures)
        failed_rows = [row for row in task["execution"]["checkResults"]["items"] if row["status"] == "failed"]
        self.assertEqual(len(failed_rows), 2)
        self.assertTrue(all((row["route"], row["source"]) == ("notice", "observed") for row in failed_rows))
        self.assertFalse(self.output_sink.exists())

    def test_normal_exclusion_and_existing_fix_automatically_resume_once_under_same_rules(self):
        for status in ("resolved", "pending_verification"):
            with self.subTest(status=status):
                task_id = self.ready_contract()
                payload = self.result(task_id, finding="counter-report: Daily未增加实验计数；库存照常扣，待当前构建复测", outcome="blocked")
                with self.models({"execution": payload, "review": self.review_result,
                                  "recheck": lambda identity, _: self.classification(identity, status=status)[0]}) as state:
                    task = self.run_execution(task_id, state)
                    for _ in range(3):
                        server.poll_automatic_execution_recovery()
                    self.drain(state)
                self.assert_pending_acceptance(task, payload["manual_cases"])
                self.assertEqual(task["execution"]["automaticRecovery"]["repairs"], 0)
                self.assertEqual(sum(item["phase"] == "execution" for item in state["calls"]), 1)
                self.assertEqual(sum(item["phase"] == "recheck" for item in state["calls"]), 1)
                self.assertEqual(sum(item["phase"] == "review" for item in state["calls"]), 1)
                self.assert_prompt_contract(state, "recheck", task)
                self.assertEqual(task["execution"]["result"]["rule_contract_digest"], task["ruleContract"]["digest"])

    def approve_fixture_rule_amendment(self, task_id):
        """Seed a confirmed amendment, retaining the actual old delivery/approval.

        This isolates the downstream gate from the separate draft-Plan gate;
        it does not pretend an already completed UI stage can be clicked again.
        """
        change = copy.deepcopy(self.proposal()["rules"][0])
        change.update({"expected_behavior": "主线新局计数，同局重试与Daily/PvP均不重复计数",
                       "source": "用户明确补充并批准：同局重试不重复计数。"})
        with server.mutate_task(task_id) as task:
            server.task_rules.update_from_discussion(task, {"rule_contract": {"rules": [change], "checks": []}},
                                                     server.now_iso())
            task["plan"]["ruleContractDigest"] = server.task_rules.current_digest(task)
            server.task_rules.confirm(task, server.now_iso())

    def test_old_manual_approval_does_not_authorize_commit_after_confirmed_rule_change(self):
        task_id = self.ready_contract()
        with self.models({"execution": lambda identity, _: self.result(identity),
                          "review": self.review_result}) as state:
            ready = self.run_execution(task_id, state)
        count = len(ready["execution"]["result"]["manual_cases"])
        server.approve_manual_verification(task_id, [True] * count, "已按原规则逐项验收")
        original = server.get_task_copy(task_id)
        self.assertEqual(original["stage"], "commit")
        self.assertEqual(original["verification"]["ruleContractDigest"], original["ruleContract"]["digest"])
        server.require_commit_readiness(original)
        status = server.git_status(self.repo)
        self.approve_fixture_rule_amendment(task_id)
        changed = server.get_task_copy(task_id)
        self.assertTrue(changed["verification"]["approved"])
        self.assertEqual(changed["verification"], original["verification"])
        self.assertFalse(server.task_rules.validate_binding(changed))
        with self.assertRaisesRegex(server.WorkflowError, "Code Review"):
            server.require_commit_readiness(changed)
        # Once an independent Review has actually returned the new digest,
        # the old human approval must still be rejected by its own gate.
        with self.models({"review": self.review_result}):
            refreshed_review = server.run_review(task_id)
        with server.mutate_task(task_id) as reviewed:
            reviewed["execution"]["review"] = refreshed_review
        changed = server.get_task_copy(task_id)
        self.assertFalse(server.task_rules.review_binding(changed))
        self.assertEqual(changed["verification"], original["verification"])
        with self.assertRaisesRegex(server.WorkflowError, "原人工验收"):
            server.require_commit_readiness(changed)
        with self.assertRaisesRegex(server.WorkflowError, "原人工验收"):
            server.commit_task(task_id, "test: reject obsolete approval", status["digest"], [self.code_path])
        final = server.get_task_copy(task_id)
        self.assertEqual(final["stage"], "commit")
        self.assertFalse(final["git"]["committed"])
        self.assertEqual(final["execution"]["result"], original["execution"]["result"])
        self.assertEqual(server.git_status(self.repo)["digest"], status["digest"])
        self.assertEqual(server.git_status(self.repo)["head"], status["head"])

    def test_old_device_run_cannot_approve_unchanged_cases_under_new_rules(self):
        task_id = self.ready_contract()
        server.TASKS[task_id].update({"acceptanceMode": "device_after_commit", "acceptancePlatforms": ["ios"]})
        with self.models({"execution": lambda identity, _: self.result(identity),
                          "review": self.review_result}) as state:
            ready = self.run_execution(task_id, state)
        self.assertEqual(ready["stage"], "commit")
        status = server.git_status(self.repo)
        commit = server.commit_task(task_id, "test: device acceptance rule binding", status["digest"],
                                    [self.code_path, self.own_log])
        task = server.TASKS[task_id]
        self.assertEqual(task["stage"], "verify")
        self.assertFalse(task["verification"]["approved"])
        cases = copy.deepcopy(task["execution"]["result"]["manual_cases"])
        digest = server.device_acceptance.case_digest(task)
        screen = server.task_dir(task_id) / "device-acceptance" / "fixture-run" / "screen.png"
        screen.parent.mkdir(parents=True, exist_ok=True)
        screen.write_bytes(b"\x89PNG\r\n\x1a\nsynthetic fixture evidence")
        run = {"id": "fixture-run", "platform": "ios", "deviceKind": "real",
               "commitId": commit, "caseDigest": digest, "status": "passed",
               "startedAt": "2026-10-30T11:00:00+08:00", "finishedAt": "2026-10-30T11:01:00+08:00",
               "cases": [{"index": index, "title": case["title"], "status": "passed",
                          "evidence": [{"type": "screenshot", "path": str(screen)}]}
                         for index, case in enumerate(cases)]}
        task["deviceAcceptance"]["runs"].append(copy.deepcopy(run))
        server.device_acceptance.recompute(server.DEVICE_CONTROLLER, task)
        self.assertTrue(task["verification"]["approved"])
        self.assertEqual(server.device_acceptance.latest_runs(task)["ios"], run)
        self.approve_fixture_rule_amendment(task_id)
        task = server.TASKS[task_id]
        self.assertEqual(task["git"]["commitId"], commit)
        self.assertEqual(task["execution"]["result"]["manual_cases"], cases)
        self.assertNotEqual(server.device_acceptance.case_digest(task), digest)
        self.assertEqual(server.device_acceptance.latest_runs(task), {})
        server.device_acceptance.recompute(server.DEVICE_CONTROLLER, task)
        self.assertFalse(task["verification"]["approved"])
        self.assertEqual(task["stage"], "verify")
        self.assertEqual(task["deviceAcceptance"]["status"], "waiting_build")
        self.assertEqual(task["deviceAcceptance"]["runs"], [run])
        with self.assertRaisesRegex(server.WorkflowError, "当前.*用例版本"):
            server.review_device_acceptance(task_id, {"runId": run["id"], "caseIndex": 0,
                                                      "decision": "passed", "note": "尝试沿用旧设备证据"})
        self.assertFalse(server.TASKS[task_id]["verification"]["approved"])

    def test_standard_worker_retains_wrong_or_missing_review_digest_without_entering_acceptance(self):
        for bad_digest in (None, "unrelated-review-rules"):
            with self.subTest(bad_digest=bad_digest):
                task_id = self.ready_contract()
                review = self.review_result(task_id)
                if bad_digest is None:
                    review.pop("rule_contract_digest")
                else:
                    review["rule_contract_digest"] = bad_digest
                with self.models({"execution": lambda identity, _: self.result(identity),
                                  "review": review}) as state:
                    task = self.run_execution(task_id, state)
                    for _ in range(3):
                        server.poll_automatic_execution_recovery()
                    self.drain(state)
                task = server.get_task_copy(task_id)
                self.assertEqual(task["execution"]["review"], review)
                self.assertEqual(task["execution"]["status"], "needs_attention")
                self.assertEqual(task["execution"]["phase"], "review")
                self.assertTrue(task["execution"]["reviewBindingErrors"])
                self.assertEqual(task["stage"], "execute")
                self.assertFalse(task["verification"]["approved"])
                self.assertFalse(task["git"]["committed"])
                self.assertEqual(sum(row["phase"] == "review" for row in state["calls"]), 2)
                self.assertEqual(task["execution"]["automaticRecovery"]["ruleReviewRetries"], 1)
                self.assertEqual(task["execution"]["automaticRecovery"]["status"], "waiting_for_change")
                cases = task["execution"]["result"]["manual_cases"]
                with self.assertRaises(server.WorkflowError):
                    server.approve_manual_verification(task_id, [True] * len(cases), "不能跳过当前规则Review")
                self.assertEqual(server.TASKS[task_id]["execution"]["review"], review)

    def test_fast_request_after_bad_review_only_retries_standard_review_and_restores_acceptance(self):
        task_id = self.ready_contract()
        payload = self.result(task_id)
        payload["issues"] = [{"id": "inventory-device-retest", "status": "pending_verification",
                              "finding": "实现已就绪，当前设备库存扣除仍待运行复验",
                              "evidence": ["当前源码已核对Daily/PvP计数排除与库存扣除入口"],
                              "next_action": "在当前构建分别使用Daily/PvP道具，确认库存减一且实验次数不变"}]
        bad_review = {**self.review_result(task_id), "rule_contract_digest": "obsolete-review-version"}
        with self.models({"execution": payload, "review": bad_review}) as state:
            blocked = self.run_execution(task_id, state)
        self.assertEqual(blocked["stage"], "execute")
        self.assertEqual(blocked["execution"]["review"], bad_review)
        self.assertTrue(blocked["execution"]["reviewBindingErrors"])
        original_result = copy.deepcopy(blocked["execution"]["result"])
        before = server.git_status(self.repo)
        # Supplying fast cannot waive an already required independent Review.
        # No implementation transport is provided in this second request.
        with self.models({"review": self.review_result}) as state:
            self.assert_post_ok(self.post(task_id, "execute", {"mode": "fast", "feedback": ""}))
            self.drain(state)
        final = server.get_task_copy(task_id)
        self.assertEqual([call["phase"] for call in state["calls"]], ["review"])
        self.assertEqual(final["execution"]["flowMode"], "standard")
        self.assertEqual(final["stage"], "verify")
        self.assertEqual(final["execution"]["status"], "complete")
        self.assertEqual(final["execution"]["review"]["rule_contract_digest"], final["ruleContract"]["digest"])
        self.assertFalse(final["execution"]["reviewBindingErrors"])
        self.assertEqual(final["execution"]["previousReview"], bad_review)
        self.assertEqual(final["execution"]["result"], original_result)
        self.assertEqual(final["execution"]["result"]["manual_cases"][:31], payload["manual_cases"])
        self.assertEqual(final["execution"]["result"]["issues"][0]["status"], "pending_verification")
        self.assertFalse(final["verification"]["approved"])
        self.assertFalse(final["git"]["committed"])
        self.assertEqual(server.git_status(self.repo)["digest"], before["digest"])
        self.assertEqual(server.git_status(self.repo)["head"], before["head"])

    def test_existing_bad_review_blocks_manual_approval_and_commit_even_with_old_approval(self):
        task_id = self.ready_contract()
        with self.models({"execution": lambda identity, _: self.result(identity),
                          "review": self.review_result}) as state:
            ready = self.run_execution(task_id, state)
        good_review = copy.deepcopy(ready["execution"]["review"])
        bad_review = {**good_review, "rule_contract_digest": "obsolete-review-contract"}
        server.TASKS[task_id]["execution"]["review"] = copy.deepcopy(bad_review)
        cases = ready["execution"]["result"]["manual_cases"]
        with self.assertRaises(server.WorkflowError):
            server.approve_manual_verification(task_id, [True] * len(cases), "实施通过不能代替Review对齐")
        self.assertFalse(server.TASKS[task_id]["verification"]["approved"])
        self.assertEqual(server.TASKS[task_id]["execution"]["review"], bad_review)
        # Establish an actual prior approval, then retain it while the stored
        # Review is stale. Commit must independently recheck Review provenance.
        server.TASKS[task_id]["execution"]["review"] = good_review
        server.approve_manual_verification(task_id, [True] * len(cases), "当前规则实施与Review均通过，人工已验")
        original_approval = copy.deepcopy(server.TASKS[task_id]["verification"])
        status = server.git_status(self.repo)
        for bad_digest in (None, "obsolete-review-contract"):
            with self.subTest(bad_digest=bad_digest):
                review = copy.deepcopy(good_review)
                if bad_digest is None:
                    review.pop("rule_contract_digest")
                else:
                    review["rule_contract_digest"] = bad_digest
                server.TASKS[task_id]["execution"]["review"] = copy.deepcopy(review)
                task = server.get_task_copy(task_id)
                with self.assertRaises(server.WorkflowError):
                    server.require_commit_readiness(task)
                with self.assertRaises(server.WorkflowError):
                    server.commit_task(task_id, "test: reject mismatched review", status["digest"], [self.code_path])
                final = server.get_task_copy(task_id)
                self.assertEqual(final["stage"], "commit")
                self.assertEqual(final["verification"], original_approval)
                self.assertEqual(final["execution"]["review"], review)
                self.assertFalse(final["git"]["committed"])
                self.assertEqual(server.git_status(self.repo)["digest"], status["digest"])
                self.assertEqual(server.git_status(self.repo)["head"], status["head"])

    def test_existing_bad_review_blocks_device_mode_commit_and_implementation_gate(self):
        task_id = self.ready_contract()
        server.TASKS[task_id].update({"acceptanceMode": "device_after_commit", "acceptancePlatforms": ["ios"]})
        with self.models({"execution": lambda identity, _: self.result(identity),
                          "review": self.review_result}) as state:
            ready = self.run_execution(task_id, state)
        self.assertEqual(ready["stage"], "commit")
        server.require_commit_readiness(ready)
        good_review = copy.deepcopy(ready["execution"]["review"])
        status = server.git_status(self.repo)
        for bad_digest in (None, "obsolete-review-contract"):
            with self.subTest(bad_digest=bad_digest):
                review = copy.deepcopy(good_review)
                if bad_digest is None:
                    review.pop("rule_contract_digest")
                else:
                    review["rule_contract_digest"] = bad_digest
                server.TASKS[task_id]["execution"]["review"] = copy.deepcopy(review)
                task = server.get_task_copy(task_id)
                with self.assertRaises(server.WorkflowError):
                    server.device_acceptance.require_implementation(server.DEVICE_CONTROLLER, task, for_device=True)
                with self.assertRaises(server.WorkflowError):
                    server.require_commit_readiness(task)
                with self.assertRaises(server.WorkflowError):
                    server.commit_task(task_id, "test: reject stale device review", status["digest"], [self.code_path])
                self.assertEqual(server.TASKS[task_id]["execution"]["review"], review)
                self.assertEqual(server.TASKS[task_id]["stage"], "commit")
                self.assertFalse(server.TASKS[task_id]["git"]["committed"])
                self.assertFalse(server.TASKS[task_id]["verification"]["approved"])
                self.assertEqual(server.git_status(self.repo)["digest"], status["digest"])

    def test_legacy_task_without_rule_contract_keeps_review_acceptance_and_commit_working(self):
        task_id = self.seed_log_baseline()
        self.assertNotIn("ruleContract", server.TASKS[task_id])
        payload = self.implementation_result(finding="", outcome="completed")
        review = {"verdict": "pass", "summary": "Legacy approved implementation reviewed",
                  "findings": [], "verification_gaps": []}
        with self.models({"execution": payload, "review": review}) as state:
            task = self.run_execution(task_id, state)
        self.assert_pending_acceptance(task, payload["manual_cases"])
        self.assertEqual(task["execution"]["review"], review)
        server.approve_manual_verification(task_id, [True] * 31, "旧任务按原规则完成验收")
        status = server.git_status(self.repo)
        commit = server.commit_task(task_id, "test: preserve legacy review flow", status["digest"],
                                    [self.code_path, self.own_log])
        self.assertTrue(server.TASKS[task_id]["git"]["committed"])
        self.assertTrue(server.TASKS[task_id]["verification"]["approved"])
        self.assertEqual(server.git_status(self.repo)["head"], commit)


if __name__ == "__main__":
    unittest.main()
