"""Recovery must enable retesting without closing an unresolved incident."""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_controller as controller


server = controller.server


class RecoveryRoutingTests(unittest.TestCase):
    setUp = controller.ControllerTests.setUp
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task
    quick_result = controller.ControllerTests.quick_result

    @staticmethod
    def issue(status="pending_verification", identity="first_win_incident", **overrides):
        return {
            "id": identity, "status": status,
            "finding": "首胜打卡修复后尚未复测" if status == "pending_verification" else "Parent A Legacy 按批准规则不参与",
            "evidence": ["当前实现与批准范围一致；重置路径修复已落在本任务文件"],
            "next_action": "使用原测试存档完成首胜打卡，确认 Continue 后可正常进入下一关",
            **overrides,
        }

    def seed_recovery(self, status="pending_verification", evidence_kind="code"):
        task_id = self.seed_execution_task()
        path = "notes.md" if evidence_kind == "docs" else "feature.cs"
        (self.repo / path).write_text("class Feature { public bool Eligible(bool parentB) => parentB; }\n")
        snapshot = server.worktree_change_snapshot(self.repo)
        result = self.quick_result()
        result.update({"outcome": "blocked", "blockers": ["first_win_incident: 原反馈尚未关闭"], "changed_files": [path]})
        result["manual_cases"] = [
            {"title": "原问题复验" if i == 0 else f"既有必测 {i}", "required": True,
             "priority": "P0", "steps": ["按批准范围运行"], "expected": "符合批准规则"}
            for i in range(10)
        ]
        with server.mutate_task(task_id) as task:
            task["execution"].update({
                "status": "needs_attention", "phase": "implementation", "mode": "acceptance_fix",
                "recheckBlockers": True, "result": result,
                "completionBlockers": ["first_win_incident: 原反馈尚未关闭"],
                "taskChangedFiles": [] if evidence_kind == "unowned" else [path],
                "taskChangedFileFingerprints": {} if evidence_kind == "none" else snapshot,
                "taskMixedChangedFiles": [path] if evidence_kind == "mixed" else [],
            })
            task["verification"] = {"approved": False, "checks": [False] + [True] * 9, "revision": 1, "note": ""}
            baseline = server.execution_recheck_context(task, server.git_status(self.repo))
            task["execution"]["blockerRecheck"] = {
                "status": "complete", "baseline": baseline,
                "requestFingerprint": server.blocker_recovery.recheck_fingerprint(task, baseline),
                "blockers": [{"id": "first_win_incident", "finding": "原反馈尚未关闭"}],
                "result": {"can_continue": status != "open", "summary": "已核实", "checks": [self.issue(status)]},
            }
        return task_id

    def assert_unapproved(self, task):
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])

    def test_expected_exclusion_and_fixed_pending_resume_both_workers_without_another_edit_round(self):
        for status in ("resolved", "pending_verification"):
            for fast in (False, True):
                with self.subTest(status=status, fast=fast):
                    task_id = self.seed_recovery(status)
                    before = server.get_task_copy(task_id)
                    before_files = server.worktree_change_snapshot(self.repo)
                    with mock.patch.object(server, "run_implementation") as implementation, \
                            mock.patch.object(server, "run_app_server_structured") as quick, \
                            mock.patch.object(server, "run_codex_structured") as recheck, \
                            mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}) as review:
                        worker = server.quick_execution_job if fast else server.execution_job
                        worker(task_id, "")
                    implementation.assert_not_called()
                    quick.assert_not_called()
                    recheck.assert_not_called()
                    self.assertEqual(review.call_count, 0 if fast else 1)
                    after = server.get_task_copy(task_id)
                    self.assertEqual(after["stage"], "verify")
                    self.assertEqual(after["execution"]["status"], "complete")
                    self.assertEqual(after["execution"]["completionBlockers"], [])
                    self.assertEqual(after["execution"]["recoveryHistory"][-1]["result"], before["execution"]["result"])
                    self.assertEqual(server.worktree_change_snapshot(self.repo), before_files)
                    cases = after["execution"]["result"]["manual_cases"]
                    self.assertEqual(cases[:10], before["execution"]["result"]["manual_cases"])
                    self.assertEqual(after["verification"]["checks"][:10], [False] + [True] * 9)
                    if status == "pending_verification":
                        self.assertEqual(len(cases), 11)
                        self.assertTrue(cases[-1]["required"])
                        self.assertEqual(cases[-1]["issue_id"], "first_win_incident")
                        self.assertFalse(after["verification"]["checks"][-1])
                        self.assertEqual(after["execution"]["result"]["issues"][0]["status"], "pending_verification")
                    self.assert_unapproved(after)

    def test_real_failed_verification_is_not_retired_by_resolved_or_pending_labels(self):
        for status in ("resolved", "pending_verification"):
            task_id = self.seed_recovery(status)
            failed = {"check": "首胜真实回归", "status": "failed", "result": "下一关未启动"}
            server.TASKS[task_id]["execution"]["result"]["verification"].append(failed)
            with mock.patch.object(server, "run_review") as review:
                self.assertFalse(server.resume_rechecked_verification(task_id))
            task = server.get_task_copy(task_id)
            self.assertIn(failed, task["execution"]["result"]["verification"])
            self.assertEqual(task["stage"], "execute")
            review.assert_not_called()
            self.assert_unapproved(task)

    def test_source_corrected_compile_incident_stays_required_pending_acceptance(self):
        task_id = self.seed_recovery('pending_verification')
        live = server.TASKS[task_id]
        issue = live['execution']['blockerRecheck']['result']['checks'][0]
        issue.update(finding='原 CS1739 编译失败保留；对应参数名源码已修正，尚未重新编译',
                     evidence=['当前方法定义与调用参数名逐字匹配；原报错对应修前参数名',
                               '用户编译和实际运行均未复测，不宣称通过'],
                     next_action='按原报错平台编译当前候选，核对 CS1739 消失并保留完整编译结果')
        before = copy.deepcopy(live['execution']['result'])
        with mock.patch.object(server, 'run_review', return_value={'verdict': 'pass', 'findings': []}):
            self.assertTrue(server.resume_rechecked_verification(task_id))
        task = server.get_task_copy(task_id)
        self.assertEqual(task['stage'], 'verify')
        case = next(item for item in task['execution']['result']['manual_cases']
                    if item.get('issue_id') == issue['id'])
        self.assertTrue(case['required'])
        self.assertIn('CS1739', str(case))
        self.assertEqual(task['execution']['recoveryHistory'][-1]['result'], before)
        self.assert_unapproved(task)
        with self.assertRaises(server.WorkflowError):
            server.approve_manual_verification(task_id, [False] * len(task['execution']['result']['manual_cases']), '')

    def test_open_actionable_missing_evidence_or_omitted_problem_cannot_resume(self):
        for kind in ("open", "actionable", "no_evidence", "omitted", "no_next_action"):
            with self.subTest(kind=kind):
                task_id = self.seed_recovery()
                checks = server.TASKS[task_id]["execution"]["blockerRecheck"]["result"]["checks"]
                if kind in {"open", "actionable"}:
                    checks[0]["status"] = kind
                elif kind == "no_evidence":
                    checks[0]["evidence"] = []
                elif kind == "omitted":
                    checks[0]["id"] = "unrelated"
                else:
                    checks[0]["next_action"] = ""
                with mock.patch.object(server, "run_review") as review:
                    self.assertFalse(server.resume_rechecked_verification(task_id))
                review.assert_not_called()
                task = server.get_task_copy(task_id)
                self.assertEqual(task["execution"]["result"]["outcome"], "blocked")
                self.assert_unapproved(task)

    def test_unowned_docs_only_missing_fingerprint_or_mixed_changes_cannot_resume(self):
        for evidence in ("unowned", "docs", "none", "mixed"):
            with self.subTest(evidence=evidence):
                task_id = self.seed_recovery(evidence_kind=evidence)
                with mock.patch.object(server, "run_review") as review:
                    self.assertFalse(server.resume_rechecked_verification(task_id, fast=True))
                review.assert_not_called()
                self.assertEqual(server.get_task_copy(task_id)["stage"], "execute")
                self.assert_unapproved(server.get_task_copy(task_id))

    def test_changed_code_or_plan_invalidates_previous_recheck_basis(self):
        for path in ("feature.cs", "plan.md"):
            with self.subTest(path=path):
                task_id = self.seed_recovery()
                (self.repo / path).write_text("new edit after recheck\n")
                with mock.patch.object(server, "run_review") as review:
                    self.assertFalse(server.resume_rechecked_verification(task_id))
                review.assert_not_called()
                self.assert_unapproved(server.get_task_copy(task_id))

    def test_review_failure_preserves_findings_without_entering_acceptance(self):
        task_id = self.seed_recovery()
        review_result = {"verdict": "needs_fix", "findings": [{"title": "回调仍可丢失", "priority": "P1"}]}
        with mock.patch.object(server, "run_review", return_value=review_result):
            self.assertTrue(server.resume_rechecked_verification(task_id))
        task = server.get_task_copy(task_id)
        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["phase"], "review")
        self.assertEqual(task["execution"]["status"], "needs_attention")
        self.assertEqual(task["execution"]["review"], review_result)
        self.assert_unapproved(task)

    def test_fast_resume_does_not_silence_known_failed_review(self):
        for slot in ("review", "previousReview"):
            with self.subTest(slot=slot):
                task_id = self.seed_recovery()
                failed_review = {"verdict": "needs_fix", "findings": [{"title": "合格用户漏分组", "priority": "P1"}]}
                server.TASKS[task_id]["execution"][slot] = copy.deepcopy(failed_review)
                with mock.patch.object(server, "run_review", return_value=copy.deepcopy(failed_review)) as review:
                    server.resume_rechecked_verification(task_id, fast=True)
                review.assert_called_once()
                task = server.get_task_copy(task_id)
                self.assertEqual(task["execution"]["review"], failed_review)
                self.assertNotEqual(task["stage"], "verify")
                self.assert_unapproved(task)

    def test_code_changes_during_review_cannot_enter_acceptance(self):
        task_id = self.seed_recovery()
        def concurrent_edit(*_args, **_kwargs):
            (self.repo / "feature.cs").write_text("concurrent user edit\n")
            return {"verdict": "pass", "findings": []}
        with mock.patch.object(server, "run_review", side_effect=concurrent_edit):
            with self.assertRaisesRegex(server.WorkflowError, "代码发生变化"):
                server.resume_rechecked_verification(task_id)
        task = server.get_task_copy(task_id)
        self.assertNotEqual(task["stage"], "verify")
        self.assert_unapproved(task)
        self.assertEqual((self.repo / "feature.cs").read_text(), "concurrent user edit\n")

    def prepare_fresh_recheck(self):
        task_id = self.seed_recovery()
        server.TASKS[task_id]["execution"].pop("blockerRecheck", None)
        return task_id

    def test_unchanged_open_recheck_is_cached_but_new_feedback_runs_again(self):
        task_id = self.prepare_fresh_recheck()
        output = {"can_continue": False, "summary": "需后台有效映射", "checks": [self.issue("open")]}
        with mock.patch.object(server, "run_codex_structured", return_value=(output, None)) as model:
            self.assertFalse(server.recheck_execution_blockers(task_id, "后台尚未导出"))
            self.assertFalse(server.recheck_execution_blockers(task_id, "后台尚未导出"))
            self.assertEqual(model.call_count, 1)
            task = server.get_task_copy(task_id)
            self.assertTrue(task["execution"]["recovery"]["unchanged"])
            self.assertFalse(server.recheck_execution_blockers(task_id, "新导出已添加到任务附件"))
            self.assertEqual(model.call_count, 2)
        self.assert_unapproved(server.get_task_copy(task_id))

    def test_new_user_reproduction_rechecks_previously_resolved_or_pending_problem(self):
        for status in ("resolved", "pending_verification"):
            with self.subTest(status=status):
                task_id = self.prepare_fresh_recheck()
                original = {"can_continue": True, "summary": "可复验", "checks": [self.issue(status)]}
                reproduced = {"can_continue": True, "summary": "原反馈已复现，需要定向修复", "checks": [self.issue("actionable")]}
                with mock.patch.object(server, "run_codex_structured", side_effect=[(original, None), (reproduced, None)]) as model:
                    self.assertTrue(server.recheck_execution_blockers(task_id, "修复后还没重新试"))
                    self.assertTrue(server.recheck_execution_blockers(task_id, "刚刚复测，原问题仍然出现"))
                    self.assertEqual(model.call_count, 2)
                self.assertFalse(server.resume_rechecked_verification(task_id, fast=True))
                self.assert_unapproved(server.get_task_copy(task_id))

    def test_resolved_problem_does_not_reenter_active_queue_on_unchanged_input(self):
        task_id = self.seed_recovery("resolved")
        task = server.get_task_copy(task_id)
        context = server.execution_recheck_context(task, server.git_status(self.repo))
        self.assertEqual(server.blocker_recovery.current_recheck_blockers(task["execution"], context), [])
        with mock.patch.object(server, "run_codex_structured") as model:
            self.assertTrue(server.recheck_execution_blockers(task_id, ""))
        model.assert_not_called()

    def test_ready_outcome_never_bypasses_real_issue_or_failed_check(self):
        task_id = self.seed_recovery()
        task = server.get_task_copy(task_id)
        snapshot = server.worktree_change_snapshot(self.repo)
        candidate = copy.deepcopy(task["execution"]["result"])
        candidate.update({"outcome": "ready_for_verification", "blockers": [], "issues": [self.issue()]})
        self.assertEqual(server.execution_completion_blockers(task, candidate, snapshot, []), [])
        for status in ("open", "actionable"):
            candidate["issues"] = [self.issue(status)]
            self.assertTrue(server.execution_completion_blockers(task, candidate, snapshot, []))
        candidate["issues"] = [self.issue("resolved")]
        candidate["verification"].append({"check": "真实失败", "status": "failed", "result": "失败"})
        self.assertTrue(server.execution_completion_blockers(task, candidate, snapshot, []))

    def test_ready_outcome_requires_nonblank_closure_or_retest_evidence(self):
        task_id = self.seed_recovery()
        task = server.get_task_copy(task_id)
        snapshot = server.worktree_change_snapshot(self.repo)
        for status in ("resolved", "pending_verification"):
            for evidence in ([], [""], ["  "]):
                with self.subTest(status=status, evidence=evidence):
                    candidate = copy.deepcopy(task["execution"]["result"])
                    candidate.update({"outcome": "ready_for_verification", "blockers": [],
                                      "issues": [self.issue(status, evidence=evidence)]})
                    self.assertTrue(server.execution_completion_blockers(task, candidate, snapshot, []))

    def test_partial_recovery_cannot_bypass_real_failures_or_missing_ownership(self):
        for problem in ("failed", "open", "actionable", "unowned", "docs", "review", "previousReview"):
            with self.subTest(problem=problem):
                task_id = self.seed_recovery(evidence_kind=problem if problem in {"unowned", "docs"} else "code")
                execution = server.TASKS[task_id]["execution"]
                execution.update({"status": "partial", "flowMode": "fast", "recheckBlockers": False,
                                  "completionBlockers": [], "checkpoint": {"reason": "超时"}})
                execution.pop("blockerRecheck", None)
                execution["result"].update({"outcome": "completed", "blockers": [], "issues": []})
                if problem == "failed":
                    execution["result"]["verification"].append({"check": "真实失败", "status": "failed", "result": "回调未到达"})
                elif problem in {"open", "actionable"}:
                    execution["result"]["issues"] = [self.issue(problem)]
                elif problem in {"review", "previousReview"}:
                    execution[problem] = {"verdict": "needs_fix", "findings": [{"title": "错误回调尚未修复", "priority": "P1"}]}
                before = server.get_task_copy(task_id)
                with self.assertRaises(server.WorkflowError):
                    server.accept_partial_acceptance_fix(task_id)
                task = server.get_task_copy(task_id)
                self.assertEqual(task["stage"], "execute")
                self.assertEqual(task["execution"]["result"], before["execution"]["result"])
                self.assert_unapproved(task)

    def run_repair_worker(self, task_id, payload, fast=False):
        execution = server.TASKS[task_id]["execution"]
        execution["recheckBlockers"] = False
        execution.pop("blockerRecheck", None)
        with mock.patch.object(server, "run_implementation", return_value=(copy.deepcopy(payload), None)), \
                mock.patch.object(server, "run_app_server_structured", return_value=(copy.deepcopy(payload), "repair-run")), \
                mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}):
            worker = server.quick_execution_job if fast else server.execution_job
            worker(task_id, "本轮重跑针对原反馈的检查", acceptance_fix=True)
        return server.get_task_copy(task_id)

    def test_actual_same_check_new_run_can_replace_failure_and_continue_in_both_workers(self):
        for fast in (False, True):
            with self.subTest(fast=fast):
                task_id = self.seed_recovery()
                old = {
                    "check": "完整历史验证器", "check_id": "history.full", "scope": "iOS/linear",
                    "command": "python3 Tools/verify_history.py", "evidence": "exit 1: missing callback",
                    "result": "missing callback", "status": "failed", "supersedes": [],
                    "verification_context": {"run_id": "older-run", "source_revision": "older-source"},
                }
                execution = server.TASKS[task_id]["execution"]
                execution["result"].update({"outcome": "completed", "blockers": [], "verification": [old]})
                execution["completionBlockers"] = ["自动检查未通过：完整历史验证器"]
                payload = self.quick_result()
                payload.update({"outcome": "ready_for_verification", "issues": [self.issue()],
                                "verification": [{**old, "check": "历史完整回归", "status": "passed",
                                                  "result": "17 assertions passed", "evidence": "exit 0: 17 assertions passed"}]})
                task = self.run_repair_worker(task_id, payload, fast=fast)
                self.assertEqual(task["stage"], "verify")
                self.assertEqual(task["execution"]["completionBlockers"], [])
                result = task["execution"]["result"]
                self.assertFalse(any(item["status"] == "failed" for item in result["verification"]))
                self.assertEqual(result["verification_history"][0]["item"], old)
                self.assertNotEqual(result["verification"][0]["verification_context"]["run_id"], "older-run")
                self.assertEqual(result["verification"][0]["verification_context"]["source_revision"], server.git_status(self.repo)["digest"])
                self.assert_unapproved(task)

    def test_renewed_pending_issue_resets_old_pass_even_when_agent_omits_its_manual_case(self):
        for fast in (False, True):
            with self.subTest(fast=fast):
                task_id = self.seed_recovery()
                execution = server.TASKS[task_id]["execution"]
                pending = self.issue()
                previous = execution["result"]
                previous.update({"outcome": "completed", "blockers": [], "issues": [pending]})
                previous["manual_cases"] = server.blocker_recovery.pending_manual_cases([pending], previous["manual_cases"])
                server.TASKS[task_id]["verification"]["checks"] = [True] * len(previous["manual_cases"])
                payload = self.quick_result()
                payload.update({"outcome": "ready_for_verification", "issues": [pending],
                                "manual_cases": [copy.deepcopy(previous["manual_cases"][0])]})
                task = self.run_repair_worker(task_id, payload, fast=fast)
                self.assertEqual(task["stage"], "verify")
                cases = task["execution"]["result"]["manual_cases"]
                pending_index = next(i for i, case in enumerate(cases) if case.get("issue_id") == pending["id"])
                unaffected_index = next(i for i, case in enumerate(cases) if case["title"] == "既有必测 9")
                self.assertFalse(task["verification"]["checks"][pending_index])
                self.assertTrue(task["verification"]["checks"][unaffected_index])
                self.assert_unapproved(task)

    def test_structured_plain_alphabetic_id_matches_generated_completion_text(self):
        task_id = self.seed_recovery("resolved")
        execution = server.TASKS[task_id]["execution"]
        execution["completionBlockers"] = ["incident: 原反馈尚未关闭"]
        execution["result"]["blockers"] = ["incident: 原反馈尚未关闭"]
        execution["result"]["issues"] = [self.issue("actionable", identity="incident")]
        recheck = execution["blockerRecheck"]
        recheck["blockers"] = [{"id": "incident", "finding": "原反馈尚未关闭"}]
        recheck["result"]["checks"] = [self.issue("resolved", identity="incident")]
        with mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}):
            self.assertTrue(server.resume_rechecked_verification(task_id))
        self.assertEqual(server.get_task_copy(task_id)["stage"], "verify")
        self.assert_unapproved(server.get_task_copy(task_id))

    def test_ordinary_workers_keep_recheck_pending_issue_when_implementation_only_updates_actionable_item(self):
        for fast in (False, True):
            with self.subTest(fast=fast):
                task_id = self.seed_recovery()
                execution = server.TASKS[task_id]["execution"]
                execution["mode"] = "standard"
                execution["completionBlockers"] = ["repair_a: 需要修复", "retest_b: 修后待复验"]
                execution["result"]["blockers"] = list(execution["completionBlockers"])
                execution["result"]["issues"] = []
                recheck = execution["blockerRecheck"]
                actionable = self.issue("actionable", identity="repair_a", finding="需要修复")
                pending = self.issue("pending_verification", identity="retest_b", finding="修后待复验")
                recheck["blockers"] = [{"id": item["id"], "finding": item["finding"]} for item in (actionable, pending)]
                recheck["result"] = {"can_continue": True, "summary": "继续A的实现，B保留复验", "checks": [actionable, pending]}
                recheck["requestFingerprint"] = server.blocker_recovery.recheck_fingerprint(server.TASKS[task_id], recheck["baseline"])
                payload = self.quick_result()
                payload.update({"outcome": "ready_for_verification", "issues": [self.issue("resolved", identity="repair_a", finding="A已修复")]})
                with mock.patch.object(server, "run_implementation", return_value=(copy.deepcopy(payload), None)) as standard, \
                        mock.patch.object(server, "run_app_server_structured", return_value=(copy.deepcopy(payload), "mixed-repair")) as quick, \
                        mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}), \
                        mock.patch.object(server, "run_codex_structured") as model:
                    worker = server.quick_execution_job if fast else server.execution_job
                    worker(task_id, "")
                (quick if fast else standard).assert_called_once()
                model.assert_not_called()
                task = server.get_task_copy(task_id)
                self.assertEqual(task["stage"], "verify")
                result = task["execution"]["result"]
                issues = {item["id"]: item for item in result["issues"]}
                self.assertEqual(issues["repair_a"]["status"], "resolved")
                self.assertEqual(issues["retest_b"]["status"], "pending_verification")
                self.assertEqual(issues["retest_b"]["next_action"], pending["next_action"])
                pending_index = next(i for i, case in enumerate(result["manual_cases"]) if case.get("issue_id") == "retest_b")
                original_index = next(i for i, case in enumerate(result["manual_cases"]) if case["title"] == "原问题复验")
                unaffected_index = next(i for i, case in enumerate(result["manual_cases"]) if case["title"] == "既有必测 9")
                self.assertTrue(result["manual_cases"][pending_index]["required"])
                self.assertFalse(task["verification"]["checks"][pending_index])
                self.assertFalse(task["verification"]["checks"][original_index])
                self.assertTrue(task["verification"]["checks"][unaffected_index])
                self.assert_unapproved(task)

    def test_explicit_external_evidence_refresh_bypasses_cache_once_and_stays_readonly(self):
        task_id = self.seed_recovery("open")
        server.prepare_execution_request(task_id, False, recheck_blockers=True, force_recheck=True)
        output = {"can_continue": True, "summary": "外部证据已补充", "checks": [self.issue("resolved")]}
        with mock.patch.object(server, "run_codex_structured", return_value=(output, None)) as model:
            self.assertTrue(server.recheck_execution_blockers(task_id, ""))
            model.assert_called_once()
            command = model.call_args.args[2]
            self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
            self.assertFalse(server.get_task_copy(task_id)["execution"].get("forceBlockerRecheck"))
            self.assertTrue(server.recheck_execution_blockers(task_id, ""))
            model.assert_called_once()
        self.assert_unapproved(server.get_task_copy(task_id))

    def exercise_interrupted_implementation_and_ordinary_retry(self, fast):
        task_id = self.seed_recovery()
        task = server.TASKS[task_id]
        execution = task["execution"]
        execution["mode"] = "standard"
        execution["completionBlockers"] = ["repair_a: 需要修复", "retest_b: 修后待复验"]
        failed = {"check": "原始真实失败", "status": "failed", "result": "缺少必要回调"}
        execution["result"].update({
            "outcome": "blocked", "blockers": list(execution["completionBlockers"]),
            "verification": [copy.deepcopy(failed)], "issues": [],
        })
        original_cases = copy.deepcopy(execution["result"]["manual_cases"])
        actionable = self.issue("actionable", identity="repair_a", finding="需要修复")
        pending = self.issue("pending_verification", identity="retest_b", finding="修后待复验")
        recheck = execution["blockerRecheck"]
        recheck["blockers"] = [{"id": item["id"], "finding": item["finding"]} for item in (actionable, pending)]
        recheck["result"] = {"can_continue": True, "summary": "继续A，保留B", "checks": [actionable, pending]}
        recheck["requestFingerprint"] = server.blocker_recovery.recheck_fingerprint(task, recheck["baseline"])
        worker = server.quick_execution_job if fast else server.execution_job
        worker_tool = "run_app_server_structured" if fast else "run_implementation"
        with mock.patch.object(server, worker_tool, side_effect=server.WorkflowError("执行超时，未返回新结果")), \
                mock.patch.object(server, "run_review") as review, \
                mock.patch.object(server, "run_codex_structured") as model:
            with self.assertRaises(server.WorkflowError):
                worker(task_id, "")
        review.assert_not_called()
        model.assert_not_called()
        interrupted = server.get_task_copy(task_id)
        interrupted_result = interrupted["execution"]["result"]
        self.assertIsInstance(interrupted_result, dict)
        self.assertIn(failed, interrupted_result["verification"])
        self.assertEqual(interrupted_result["manual_cases"][:10], original_cases)
        self.assertEqual({item["id"]: item["status"] for item in interrupted_result["issues"]},
                         {"repair_a": "actionable", "retest_b": "pending_verification"})
        self.assertTrue(any(case.get("issue_id") == "retest_b" and case["required"]
                            for case in interrupted_result["manual_cases"]))
        self.assert_unapproved(interrupted)

        # The job dispatcher records the thrown transport error before the user
        # performs an ordinary retry; it must not clear the saved evidence.
        server.TASKS[task_id]["execution"].update({"status": "error", "error": "执行超时，未返回新结果"})
        server.prepare_execution_request(task_id, False, flow_mode="fast" if fast else "standard")
        prepared = server.get_task_copy(task_id)
        self.assertNotIn("blockerRecheck", prepared["execution"])
        self.assertTrue(prepared["execution"]["blockerRecheckHistory"])
        self.assertEqual(prepared["execution"]["result"]["issues"], interrupted_result["issues"])
        self.assertIn(failed, prepared["execution"]["result"]["verification"])

        payload = self.quick_result()
        payload.update({"outcome": "ready_for_verification", "issues": [self.issue("resolved", identity="repair_a", finding="A已修复")]})
        with mock.patch.object(server, worker_tool, return_value=(copy.deepcopy(payload), "retry-thread")), \
                mock.patch.object(server, "run_review") as retry_review, \
                mock.patch.object(server, "run_codex_structured") as retry_model:
            worker(task_id, "")
        retry_review.assert_not_called()
        retry_model.assert_not_called()
        after = server.get_task_copy(task_id)
        self.assertEqual(after["stage"], "execute")
        self.assertEqual(after["execution"]["status"], "needs_attention")
        self.assertIn("自动检查未通过：原始真实失败", after["execution"]["completionBlockers"])
        result = after["execution"]["result"]
        self.assertIn(failed, result["verification"])
        self.assertEqual({item["id"]: item["status"] for item in result["issues"]},
                         {"repair_a": "resolved", "retest_b": "pending_verification"})
        for original in original_cases:
            self.assertIn(original, result["manual_cases"])
        self.assertTrue(any(case.get("issue_id") == "retest_b" and case["required"] for case in result["manual_cases"]))
        self.assert_unapproved(after)

    def test_standard_timeout_and_ordinary_retry_preserve_failed_checks_and_recheck_obligations(self):
        self.exercise_interrupted_implementation_and_ordinary_retry(fast=False)

    def test_fast_timeout_and_ordinary_retry_preserve_failed_checks_and_recheck_obligations(self):
        self.exercise_interrupted_implementation_and_ordinary_retry(fast=True)

    def test_successful_resolution_is_not_revived_by_old_recheck_on_later_acceptance_retry(self):
        for fast in (False, True):
            with self.subTest(fast=fast):
                task_id = self.seed_recovery()
                task = server.TASKS[task_id]
                execution = task["execution"]
                execution["mode"] = "standard"
                execution["completionBlockers"] = ["repair_a: 需要修复", "retest_b: 修后待复验"]
                execution["result"]["blockers"] = list(execution["completionBlockers"])
                actionable = self.issue("actionable", identity="repair_a", finding="需要修复")
                pending = self.issue("pending_verification", identity="retest_b", finding="修后待复验")
                recheck = execution["blockerRecheck"]
                recheck["blockers"] = [{"id": item["id"], "finding": item["finding"]} for item in (actionable, pending)]
                recheck["result"] = {"can_continue": True, "summary": "继续A，保留B", "checks": [actionable, pending]}
                recheck["requestFingerprint"] = server.blocker_recovery.recheck_fingerprint(task, recheck["baseline"])
                payload = self.quick_result()
                payload.update({"outcome": "ready_for_verification", "issues": [self.issue("resolved", identity="repair_a", finding="A已修复")]})
                worker = server.quick_execution_job if fast else server.execution_job
                with mock.patch.object(server, "run_implementation", return_value=(copy.deepcopy(payload), None)) as standard, \
                        mock.patch.object(server, "run_app_server_structured", return_value=(copy.deepcopy(payload), "first-run")) as quick, \
                        mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}), \
                        mock.patch.object(server, "run_codex_structured") as model:
                    worker(task_id, "")
                    first = server.get_task_copy(task_id)
                    self.assertEqual(first["stage"], "verify")
                    self.assertTrue(first["execution"]["blockerRecheck"].get("consumedAt"))
                    self.assertFalse(first["execution"]["recheckBlockers"])
                    server.prepare_execution_request(
                        task_id, False, acceptance_fix=True, feedback="继续复验B，不修改A的已确认结论",
                        flow_mode="fast" if fast else "standard", verification_checks=first["verification"]["checks"],
                    )
                    prepared = server.get_task_copy(task_id)
                    self.assertEqual({item["id"]: item["status"] for item in prepared["execution"]["result"]["issues"]},
                                     {"repair_a": "resolved", "retest_b": "pending_verification"})
                    self.assertFalse(prepared["execution"]["recheckBlockers"])
                    second_payload = self.quick_result()
                    second_payload.update({"outcome": "ready_for_verification", "issues": []})
                    standard.return_value = (copy.deepcopy(second_payload), None)
                    quick.return_value = (copy.deepcopy(second_payload), "second-run")
                    worker(task_id, "继续复验B，不修改A的已确认结论", acceptance_fix=True)
                model.assert_not_called()
                final = server.get_task_copy(task_id)
                self.assertEqual(final["stage"], "verify")
                self.assertEqual(final["execution"]["completionBlockers"], [])
                result = final["execution"]["result"]
                self.assertEqual({item["id"]: item["status"] for item in result["issues"]},
                                 {"repair_a": "resolved", "retest_b": "pending_verification"})
                pending_index = next(i for i, case in enumerate(result["manual_cases"]) if case.get("issue_id") == "retest_b")
                self.assertTrue(result["manual_cases"][pending_index]["required"])
                self.assertFalse(final["verification"]["checks"][pending_index])
                self.assert_unapproved(final)


if __name__ == "__main__":
    unittest.main()
