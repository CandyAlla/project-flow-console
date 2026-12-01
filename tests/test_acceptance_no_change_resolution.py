from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_controller as controller


server = controller.server


class AcceptanceNoChangeResolutionTests(unittest.TestCase):
    setUp = controller.ControllerTests.setUp
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task
    quick_result = controller.ControllerTests.quick_result

    def seed_implemented_task(self, *, blocked: bool = False) -> str:
        task_id = self.seed_execution_task()
        (self.repo / "feature.cs").write_text(
            "class Feature { public bool Eligible(bool parentB) => parentB; }\n",
            encoding="utf-8",
        )
        snapshot = server.worktree_change_snapshot(self.repo)
        previous = self.quick_result()
        previous["manual_cases"] = [
            self.manual_case("合格首装验收"), self.manual_case("已通过的无关流程"),
        ]
        with server.mutate_task(task_id) as task:
            task["stage"] = "execute" if blocked else "verify"
            task["execution"].update({
                "status": "needs_attention" if blocked else "complete",
                "phase": "implementation" if blocked else "complete",
                "mode": "acceptance_fix" if blocked else "standard",
                "result": previous,
                "taskChangedFiles": ["feature.cs"],
                "taskChangedFileFingerprints": snapshot,
                "taskMixedChangedFiles": [],
                "completionBlockers": ["旧误判：必须取得另一合格样本才能修改"] if blocked else [],
            })
            task["verification"] = {
                "approved": False, "checks": [False, True], "note": "", "revision": 2,
            }
        return task_id

    @staticmethod
    def manual_case(title: str) -> dict:
        return {
            "title": title, "required": True, "priority": "P0",
            "precondition": "批准的人群", "steps": ["运行原定验收"],
            "expected": "符合批准规则", "log_filters": [], "expected_logs": [],
            "failure_signals": ["合格人群仍不参与"],
        }

    def explained_result(self) -> dict:
        result = self.quick_result()
        result.update({
            "summary": "Plan 限 Parent B；代码一致，截图 Parent A Legacy 正常排除，无当前缺陷。",
            "changed_files": [],
            "verification": [
                {"check": "反馈人群核对", "result": "截图及代码均证实为正常排除", "status": "passed"},
                {"check": "合格首装真机", "result": "尚未运行，保留人工验收", "status": "skipped"},
            ],
            "manual_cases": [self.manual_case("合格首装验收")],
            "risks": ["合格首装真机验证待执行"],
        })
        return result

    def run_feedback(self, task_id: str, mode: str, payload: dict):
        feedback = "截图是正常不参与的人群，按批准规则核实后继续验收"
        server.prepare_execution_request(
            task_id, False, acceptance_fix=True, feedback=feedback,
            flow_mode=mode, verification_checks=[False, True],
        )
        server.TASKS[task_id]["execution"]["status"] = "queued"
        # This suite isolates zero-write acceptance handling. Automatic recheck
        # routing has its own integration suite and must not call a live model.
        with mock.patch.object(server, "recheck_execution_blockers", return_value=True), \
                mock.patch.object(server, "run_implementation", return_value=(copy.deepcopy(payload), None)) as standard, \
                mock.patch.object(server, "run_app_server_structured", return_value=(copy.deepcopy(payload), "fast-thread")) as fast, \
                mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}) as review:
            (server.execution_job if mode == "standard" else server.quick_execution_job)(
                task_id, feedback, acceptance_fix=True,
            )
        worker = standard if mode == "standard" else fast
        worker.assert_called_once()
        prompt = worker.call_args.args[1 if mode == "standard" else 2]
        self.assertIn("允许本轮零改动返回 outcome=completed、changed_files=[]、blockers=[]", prompt)
        return server.get_task_copy(task_id), review

    def test_scope_is_explicit_and_shared_with_fast_prompt(self) -> None:
        task = server.get_task_copy(self.seed_execution_task())
        # A stale mode field must not grant this exception to initial execution.
        task["execution"]["mode"] = "acceptance_fix"
        initial = server.execution_prompt(task, "首次实现")
        self.assertIn("implementation 任务必须有真实代码、配置或资源变更", initial)
        self.assertNotIn("允许本轮零改动", initial)
        targeted = server.acceptance_fix_prompt(task, "用户观察到没有分组")
        for prompt in (targeted, server.quick_mode_prompt(targeted)):
            with self.subTest(fast=prompt != targeted):
                self.assertIn("本轮 outcome 表示人工验收反馈是否处理完成", prompt)
                self.assertIn("summary 必须说明核实依据", prompt)
                self.assertIn("首次实现尚未完成", prompt)
                self.assertIn("无有效归属证据", prompt)
                self.assertIn("真实代码缺陷、自动检查 failed、未完成接入", prompt)
                self.assertIn("影响实现正确性的必要外部证据缺口", prompt)
                self.assertIn("用户催继续不等于缺陷已解决", prompt)
                self.assertIn("仍待运行的验收", prompt)
                self.assertIn("不得虚构修复或验收通过", prompt)
                self.assertNotIn("只有已授权交付全部完成时", prompt)

    def test_explained_feedback_restores_acceptance_without_any_new_writes(self) -> None:
        for mode in ("standard", "fast"):
            for blocked in (False, True):
                with self.subTest(mode=mode, blocked=blocked):
                    task_id = self.seed_implemented_task(blocked=blocked)
                    before = server.worktree_change_snapshot(self.repo)

                    task, review = self.run_feedback(task_id, mode, self.explained_result())

                    self.assertEqual(server.worktree_change_snapshot(self.repo), before)
                    self.assertEqual(task["stage"], "verify")
                    self.assertEqual(task["execution"]["status"], "complete")
                    self.assertEqual(task["execution"]["completionBlockers"], [])
                    self.assertEqual(task["execution"]["result"]["changed_files"], ["feature.cs"])
                    self.assertEqual(task["execution"]["taskChangedFileFingerprints"], before)
                    if mode == "standard" or not blocked:
                        self.assertEqual(task["execution"]["roundChangedFiles"], [])
                        self.assertEqual(task["execution"]["roundResult"]["changed_files"], [])
                    self.assertFalse(task["verification"]["approved"])
                    self.assertEqual(task["verification"]["checks"], [False, True])
                    self.assertFalse(server.manual_verification_checks_pass(task, task["verification"]["checks"]))
                    self.assertFalse(task["git"]["committed"])
                    self.assertEqual(
                        [case["title"] for case in task["execution"]["result"]["manual_cases"]],
                        ["合格首装验收", "已通过的无关流程"],
                    )
                    self.assertTrue(all(case["required"] for case in task["execution"]["result"]["manual_cases"]))
                    checks = {check["check"]: check for check in task["execution"]["result"]["verification"]}
                    self.assertEqual(checks["合格首装真机"]["status"], "skipped")
                    # An explicit request opts both modes into continuous work
                    # through independent Review, including zero-write repairs.
                    self.assertEqual(task["execution"]["automaticRecovery"]["policy"], "until_review_v1")
                    review.assert_called_once()
                    self.assertEqual(task["execution"]["review"]["verdict"], "pass")
                    if mode == "standard" or not blocked:
                        self.assertEqual(review.call_args.kwargs["changed_files"], [])
                    self.assertEqual(review.call_args.kwargs["timeout_seconds"], server.ACCEPTANCE_FIX_REVIEW_TIMEOUT_SECONDS)

    def test_zero_write_claim_without_valid_implementation_stays_blocked(self) -> None:
        for mode in ("standard", "fast"):
            for evidence in ("none", "docs_only", "unowned", "fingerprint_mismatch", "mixed"):
                with self.subTest(mode=mode, evidence=evidence):
                    task_id = self.seed_execution_task()
                    execution = server.TASKS[task_id]["execution"]
                    execution["result"] = self.quick_result()
                    execution.update({"status": "complete", "phase": "complete"})
                    server.TASKS[task_id]["stage"] = "verify"
                    if evidence != "none":
                        path = "notes.md" if evidence == "docs_only" else "other.cs"
                        (self.repo / path).write_text("existing unrelated content\n", encoding="utf-8")
                        fingerprint = server.worktree_change_snapshot(self.repo)[path]
                        execution["taskChangedFiles"] = [] if evidence == "unowned" else [path]
                        execution["taskChangedFileFingerprints"] = {
                            path: "stale" if evidence == "fingerprint_mismatch" else fingerprint,
                        }
                        execution["taskMixedChangedFiles"] = [path] if evidence == "mixed" else []

                    task, review = self.run_feedback(task_id, mode, self.explained_result())

                    self.assertEqual(task["stage"], "execute")
                    self.assertEqual(task["execution"]["status"], "needs_attention")
                    blockers = "；".join(task["execution"]["completionBlockers"])
                    self.assertIn("仅有文档改动" if evidence == "docs_only" else "未检测到本任务的实际净改动", blockers)
                    self.assertFalse(task["verification"]["approved"])
                    review.assert_not_called()

    def test_real_failures_or_missing_required_evidence_stay_blocked(self) -> None:
        for mode in ("standard", "fast"):
            for problem in ("failed_check", "prior_failed_check", "known_defect", "required_external_evidence", "partial_integration"):
                with self.subTest(mode=mode, problem=problem):
                    task_id = self.seed_implemented_task()
                    payload = self.explained_result()
                    if problem in {"failed_check", "prior_failed_check"}:
                        failed = {"check": "真实接入检查", "result": "必要调用缺失", "status": "failed"}
                        target = payload if problem == "failed_check" else server.TASKS[task_id]["execution"]["result"]
                        target["verification"].append(failed)
                        expected = "自动检查未通过：真实接入检查"
                    else:
                        expected = {
                            "known_defect": "合格 Parent B 的必要接入尚未实现",
                            "required_external_evidence": "决定实现规则的必要后台配置仍不可获取",
                            "partial_integration": "回调接入尚未完成",
                        }[problem]
                        payload.update({
                            "outcome": "partial" if problem == "partial_integration" else "blocked",
                            "blockers": [expected],
                        })

                    task, review = self.run_feedback(task_id, mode, payload)

                    self.assertEqual(task["stage"], "execute")
                    self.assertEqual(task["execution"]["status"], "needs_attention")
                    self.assertIn(expected, task["execution"]["completionBlockers"])
                    self.assertFalse(task["verification"]["approved"])
                    review.assert_not_called()


if __name__ == "__main__":
    unittest.main()
