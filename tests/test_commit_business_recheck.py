"""Existing commits receive fresh scoped evidence and an independent review.

Temporary Git repositories exercise the real gates and HTTP job route; only
the external model transport is replaced. No live task or Unity is touched.
"""
from __future__ import annotations

import copy
import json
import threading
import unittest
from unittest import mock

import test_controller as controller
import test_task_rules_flow as flow


server = flow.server


class CommitBusinessRecheckTests(unittest.TestCase):
    def setUp(self):
        self.fixture = flow.TaskRulesFlowTests(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.addCleanup(self.fixture.tearDown)
        self.repo = self.fixture.repo
        self.round = 0

    def ready(self):
        fixture = self.fixture
        self.round += 1
        task_id = fixture.ready_contract()
        with fixture.models({"execution": lambda identity, _: fixture.result(identity),
                             "review": fixture.review_result}) as state:
            fixture.run_execution(task_id, state)
        task = server.TASKS[task_id]
        task.update({"acceptanceMode": "device_after_commit", "stage": "commit"})
        # A real external change/commit makes prior passing evidence stale.
        path = self.repo / fixture.code_path
        path.write_text(path.read_text() + f"\n// approved external merge {self.round}\n")
        controller.run(["git", "add", "-A"], self.repo)
        controller.run(["git", "commit", "-m", "external merge fixture"], self.repo)
        self.assertFalse(server.git_status(self.repo)["entries"])
        with self.assertRaises(server.WorkflowError):
            server.require_commit_readiness(server.get_task_copy(task_id))
        return task_id

    def report(self, task_id, _prompt=""):
        row = self.fixture.result(task_id)["verification"][0]
        row.update({"result": "本轮已检查当前提交的计数实现", "evidence": "本轮读取 Feature.cs，核对 Daily/PvP 前置排除。"})
        return {"summary": "当前已提交业务实现通过静态检查", "rule_contract_digest": server.task_rules.current_digest(server.TASKS[task_id]),
                "verification": [row]}

    def start(self, task_id, *, checks=None, review=None):
        with self.fixture.models({"commitBusinessChecks": checks or self.report,
                                  "review": review or self.fixture.review_result}) as state:
            status = server.git_status(self.repo)
            handler = self.fixture.post(task_id, "commit/recheck-business", {"digest": status["digest"], "head": status["head"]})
            self.fixture.assert_post_ok(handler)
            self.fixture.drain(state)
        return server.get_task_copy(task_id), state

    def test_fresh_checks_and_new_independent_review_allow_manual_confirmation_only(self):
        task_id = self.ready()
        before = copy.deepcopy(server.TASKS[task_id])
        status = server.git_status(self.repo)
        with mock.patch.object(server, "run_implementation", side_effect=AssertionError("read only")), \
                mock.patch.object(server, "execution_job", side_effect=AssertionError("no repair workflow")):
            task, calls = self.start(task_id)
        receipt = task["execution"]["commitBusinessRecheck"]
        self.assertEqual(receipt["status"], "complete", receipt)
        self.assertTrue(receipt["current"])
        self.assertEqual([item["phase"] for item in calls["calls"]], ["commitBusinessChecks", "review"])
        self.assertIn("当前已提交 HEAD " + status["head"], calls["calls"][1]["prompt"])
        self.assertIn("不能将 git diff 为空", calls["calls"][1]["prompt"])
        for call in calls["calls"]:
            self.assertIn(receipt["mergeContext"]["path"], call["prompt"])
        self.assertEqual(task["stage"], "commit")
        self.assertFalse(task["git"]["committed"])
        self.assertEqual(task["verification"], before["verification"])
        self.assertEqual(task["execution"]["result"]["manual_cases"], before["execution"]["result"]["manual_cases"])
        self.assertEqual(task["execution"]["taskChangedFileFingerprints"], before["execution"]["taskChangedFileFingerprints"])
        self.assertEqual(receipt["previousResult"], before["execution"]["result"])
        self.assertEqual(receipt["previousReview"], before["execution"]["review"])
        self.assertTrue(task["execution"]["result"]["verification_history"])
        self.assertEqual(server.git_status(self.repo)["digest"], status["digest"])
        server.require_commit_readiness(task)
        self.assertEqual(server.confirm_manual_commit(task_id, status["digest"]), status["head"])
        self.assertEqual(server.TASKS[task_id]["stage"], "verify")
        self.assertFalse(server.TASKS[task_id]["verification"]["approved"])

    def test_committed_task_can_refresh_checks_and_review_without_rebinding_or_acceptance(self):
        task_id = self.ready()
        old_head = server.command_ok(["git", "rev-parse", "HEAD^"], self.repo)
        with server.mutate_task(task_id) as task:
            task["stage"] = "verify"
            task["git"].update(committed=True, commitId=old_head)
        before = copy.deepcopy(server.TASKS[task_id])
        status = server.git_status(self.repo)
        task, calls = self.start(task_id)
        record = task["execution"]["commitBusinessRecheck"]
        self.assertEqual(record["status"], "complete", record)
        self.assertTrue(record["current"])
        self.assertEqual([row["phase"] for row in calls["calls"]], ["commitBusinessChecks", "review"])
        self.assertEqual(record["head"], status["head"])
        self.assertEqual(task["stage"], "verify")
        self.assertEqual(task["git"], before["git"])
        self.assertEqual(task["verification"], before["verification"])
        self.assertEqual(server.TASKS[task_id].get("deviceAcceptance"), before.get("deviceAcceptance"))
        self.assertEqual(task["execution"]["result"]["manual_cases"], before["execution"]["result"]["manual_cases"])
        self.assertEqual(server.git_status(self.repo)["digest"], status["digest"])
        for action in ("execute", "stage", "commit", "commit/confirm-manual"):
            with self.subTest(action=action), self.assertRaises(server.WorkflowError):
                server.ensure_flow_action_allowed(task, action)
        with self.assertRaises(server.WorkflowError):
            server.commit_business_recheck._allowed(server.DEVICE_CONTROLLER, task, working=True)

    def test_committed_task_failed_recheck_keeps_previous_delivery_and_review(self):
        task_id = self.ready()
        with server.mutate_task(task_id) as task:
            task["stage"] = "verify"
            task["git"].update(committed=True, commitId=server.git_status(self.repo)["head"])
        before = copy.deepcopy(server.TASKS[task_id])
        report = self.report(task_id)
        report["verification"][0].update(status="failed", result="Current candidate regressed")
        task, calls = self.start(task_id, checks=lambda *_: report)
        self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "needs_attention")
        self.assertEqual([row["phase"] for row in calls["calls"]], ["commitBusinessChecks"])
        self.assertEqual(task["execution"]["result"], before["execution"]["result"])
        self.assertEqual(task["execution"]["review"], before["execution"]["review"])
        self.assertEqual(task["git"], before["git"])
        self.assertEqual(task["verification"], before["verification"])

    def test_failed_current_candidate_recheck_blocks_device_gate_despite_old_pass(self):
        task_id = self.ready()
        with server.mutate_task(task_id) as task:
            task["stage"] = "verify"
            task["git"].update(committed=True, commitId=server.git_status(self.repo)["head"])
        task, _ = self.start(task_id)
        server.device_acceptance.require_implementation(server.DEVICE_CONTROLLER, task, for_device=True)
        before = copy.deepcopy(task["execution"]["result"])
        failed = self.report(task_id)
        failed["verification"][0].update(status="failed", result="New check detects a same-candidate defect")
        with mock.patch.object(server.evidence_reuse, "select_checks", return_value=([], server.commit_business_recheck._targets(task))):
            task, _ = self.start(task_id, checks=lambda *_: failed)
        self.assertEqual(task["execution"]["result"], before)
        self.assertEqual(task["execution"]["review"]["verdict"], "pass")
        with self.assertRaisesRegex(server.WorkflowError, "业务检查与独立 Review"):
            server.device_acceptance.require_implementation(server.DEVICE_CONTROLLER, task, for_device=True)
        failed_review = {**self.fixture.review_result(task_id), "verdict": "needs_fix",
                         "findings": [{"priority": "P1", "title": "current defect", "body": "A lifecycle regression remains"}]}
        with mock.patch.object(server.evidence_reuse, "reusable_review", return_value=None):
            task, _ = self.start(task_id, review=lambda *_: failed_review)
        self.assertEqual(task["execution"]["commitBusinessRecheck"]["review"]["verdict"], "needs_fix")
        self.assertEqual(task["execution"]["review"]["verdict"], "pass")
        with self.assertRaisesRegex(server.WorkflowError, "业务检查与独立 Review"):
            server.device_acceptance.require_implementation(server.DEVICE_CONTROLLER, task, for_device=True)

    def test_retry_carries_actual_previous_failures_without_adopting_them(self):
        task_id = self.ready()
        failed = self.report(task_id)
        failed["verification"][0].update(status="failed", result="合并后旧脚本断言失败，必须调查")
        task, _ = self.start(task_id, checks=lambda *_: failed)
        previous = copy.deepcopy(task["execution"]["result"])
        def investigate(identity, prompt):
            self.assertIn("合并后旧脚本断言失败，必须调查", prompt)
            self.assertEqual(server.TASKS[identity]["execution"]["result"], previous)
            return self.report(identity)
        task, _ = self.start(task_id, checks=investigate)
        record = task["execution"]["commitBusinessRecheck"]
        self.assertEqual(record["status"], "complete")
        self.assertEqual(record["previousFailures"], failed["verification"])
        self.assertEqual(task["execution"]["commitBusinessRecheckHistory"][-1]["checksReport"], failed)

    def test_changed_merge_packet_stops_before_review_or_result_adoption(self):
        from pathlib import Path
        task_id = self.ready()
        original = copy.deepcopy(server.TASKS[task_id]["execution"]["result"])
        def corrupt(identity, prompt):
            packet = server.TASKS[identity]["execution"]["commitBusinessRecheck"]["mergeContext"]
            Path(packet["path"]).write_text('{"untrusted": true}')
            return self.report(identity)
        task, calls = self.start(task_id, checks=corrupt)
        self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "error")
        self.assertEqual(task["execution"]["result"], original)
        self.assertEqual([item["phase"] for item in calls["calls"]], ["commitBusinessChecks"])

    def test_review_failure_remains_blocking_for_writes_but_manual_head_can_be_recorded(self):
        task_id = self.ready()
        before = copy.deepcopy(server.TASKS[task_id]["execution"])
        review = {**self.fixture.review_result(task_id), "verdict": "needs_fix",
                  "findings": [{"priority": "P1", "title": "missing merge behavior", "body": "source counter path incorrect"}]}
        task, _ = self.start(task_id, review=review)
        receipt = task["execution"]["commitBusinessRecheck"]
        self.assertEqual(receipt["status"], "needs_attention")
        self.assertEqual(receipt["review"], review)
        self.assertEqual(task["execution"]["result"], before["result"])
        self.assertEqual(task["execution"]["review"], before["review"])
        with self.assertRaisesRegex(server.WorkflowError, "业务检查与独立 Review"):
            server.require_commit_readiness(task)
        status = server.git_status(self.repo)
        self.assertEqual(server.confirm_manual_commit(task_id, status["digest"]), status["head"])
        self.assertEqual(server.TASKS[task_id]["execution"]["commitBusinessRecheck"]["review"], review)
        self.assertFalse(server.TASKS[task_id]["verification"]["approved"])

    def test_changed_owned_files_and_failed_maintenance_are_reobserved_for_new_result_and_review(self):
        task_id = self.ready()
        failed = next(item for item in self.fixture.failed_log_result()["verification"] if item["status"] == "failed")
        with server.mutate_task(task_id) as task:
            task["execution"]["result"]["verification"].append(copy.deepcopy(failed))
        status = server.git_status(self.repo)
        server.commit_check_recheck.refresh(server.DEVICE_CONTROLLER, task_id, status["digest"])
        original = copy.deepcopy(server.TASKS[task_id]["execution"])
        task, _ = self.start(task_id)
        execution = task["execution"]
        self.assertEqual(execution["commitBusinessRecheck"]["status"], "complete", execution["commitBusinessRecheck"])
        self.assertEqual(execution["taskChangedFileFingerprints"], original["taskChangedFileFingerprints"])
        self.assertEqual(execution["checkResults"]["counts"]["blocking"], 0)
        self.assertEqual(execution["checkResults"]["counts"]["notice"], 1)
        self.assertIn(failed, execution["result"]["verification"])
        self.assertNotEqual(execution["commitCheckRecheck"]["sourceSignature"], original["commitCheckRecheck"]["sourceSignature"])
        self.assertEqual(execution["commitCheckRecheck"]["sourceSignature"], server.commit_check_recheck.source_signature(task))
        server.require_commit_readiness(task)
        self.assertEqual(server.confirm_manual_commit(task_id, status["digest"]), status["head"])

    def test_skipped_or_failed_business_check_never_starts_review_or_replaces_old_evidence(self):
        for check_status in ("failed", "skipped"):
            with self.subTest(check_status=check_status):
                task_id = self.ready()
                before = copy.deepcopy(server.TASKS[task_id]["execution"]["result"])
                report = self.report(task_id)
                report["verification"][0]["status"] = check_status
                task, calls = self.start(task_id, checks=report)
                self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "needs_attention")
                self.assertEqual(task["execution"]["result"], before)
                self.assertEqual([item["phase"] for item in calls["calls"]], ["commitBusinessChecks"])

    def test_missing_duplicate_wrong_scope_and_empty_evidence_are_rejected(self):
        for kind in ("missing", "duplicate", "scope", "evidence", "rule"):
            with self.subTest(kind=kind):
                task_id = self.ready()
                report = self.report(task_id)
                if kind == "missing":
                    report["verification"] = []
                elif kind == "duplicate":
                    report["verification"] *= 2
                elif kind == "rule":
                    report["rule_contract_digest"] = "old"
                else:
                    report["verification"][0][kind] = "" if kind == "evidence" else "wrong scope"
                task, calls = self.start(task_id, checks=report)
                self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "error")
                self.assertEqual(len(calls["calls"]), 1)
                self.assertFalse(task["git"]["committed"])

    def test_declared_skipped_acceptance_reminders_stay_raw_and_never_replace_acceptance(self):
        task_id = self.ready()
        original = copy.deepcopy(server.TASKS[task_id]["execution"]["result"])
        acceptance = copy.deepcopy(self.fixture.result(task_id)["verification"][1])
        acceptance.update({"command": "", "evidence": "",
                           "result": "本轮仅静态核实，设备验收仍未执行；保留原人工用例。"})

        def checks(identity, prompt):
            schemas = sorted(server.task_dir(identity).glob("commit-business-checks-*.schema.json"))
            schema = json.loads(schemas[-1].read_text())
            self.assertEqual(schema["properties"]["verification"]["items"]["properties"]["check_id"]["enum"],
                             ["experiment.counter"])
            report = self.report(identity)
            report["verification"].append(copy.deepcopy(acceptance))
            return report

        task, calls = self.start(task_id, checks=checks)
        receipt = task["execution"]["commitBusinessRecheck"]
        self.assertEqual(receipt["status"], "complete", receipt)
        self.assertEqual(len(calls["calls"]), 2)
        self.assertIn(acceptance, receipt["checksReport"]["verification"])
        result = task["execution"]["result"]
        original_acceptance = next(item for item in original["verification"] if item["check_id"] == "inventory.runtime")
        self.assertEqual([item for item in result["verification"] if item["check_id"] == "inventory.runtime"],
                         [original_acceptance])
        self.assertEqual(result["manual_cases"], original["manual_cases"])
        self.assertFalse(task["verification"]["approved"])

    def test_failed_business_with_declared_skipped_acceptance_reports_real_failure_without_review(self):
        task_id = self.ready()
        before = copy.deepcopy(server.TASKS[task_id]["execution"]["result"])
        report = self.report(task_id)
        report["verification"][0].update({"status": "failed", "result": "当前源码存在已定位业务缺陷"})
        report["verification"].append({**copy.deepcopy(self.fixture.result(task_id)["verification"][1]),
                                       "command": "", "evidence": ""})
        task, calls = self.start(task_id, checks=report)
        receipt = task["execution"]["commitBusinessRecheck"]
        self.assertEqual(receipt["status"], "needs_attention")
        self.assertEqual(receipt["checksReport"], report)
        self.assertEqual(task["execution"]["result"], before)
        self.assertEqual([item["phase"] for item in calls["calls"]], ["commitBusinessChecks"])
        self.assertFalse(task["git"]["committed"])

    def test_extra_acceptance_checks_cannot_pass_fail_change_scope_hide_missing_or_repeat(self):
        task_id = self.ready()
        task = server.get_task_copy(task_id)
        before = copy.deepcopy(task)
        acceptance = copy.deepcopy(self.fixture.result(task_id)["verification"][1])
        for kind in ("passed", "failed", "scope", "unknown", "duplicate", "nonstring_evidence", "list_evidence",
                     "empty_business_evidence", "empty_result", "missing_business"):
            with self.subTest(kind=kind):
                report = self.report(task_id)
                extra = copy.deepcopy(acceptance)
                if kind in {"passed", "failed"}:
                    extra["status"] = kind
                elif kind == "scope":
                    extra["scope"] = "unapproved acceptance scope"
                elif kind == "unknown":
                    extra["check_id"] = "unknown.acceptance"
                elif kind == "nonstring_evidence":
                    extra["evidence"] = None
                elif kind == "list_evidence":
                    extra["evidence"] = []
                elif kind == "empty_business_evidence":
                    report["verification"][0]["evidence"] = " "
                elif kind == "empty_result":
                    extra["result"] = " "
                elif kind == "missing_business":
                    report["verification"] = []
                report["verification"].append(extra)
                if kind == "duplicate":
                    report["verification"].append(copy.deepcopy(extra))
                with self.assertRaises(server.WorkflowError):
                    server.commit_business_recheck._check_output(server.DEVICE_CONTROLLER, task, report)
        self.assertEqual(task, before)

    def test_source_change_during_check_or_review_never_adopts_report(self):
        for phase in ("checks", "review"):
            with self.subTest(phase=phase):
                task_id = self.ready()
                before = copy.deepcopy(server.TASKS[task_id]["execution"])

                def change(identity, prompt):
                    path = self.repo / "README.md"
                    path.write_text(path.read_text() + "external concurrent change\n")
                    return self.report(identity) if phase == "checks" else self.fixture.review_result(identity)

                task, _ = self.start(task_id, checks=change if phase == "checks" else None,
                                     review=change if phase == "review" else None)
                self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "error")
                self.assertEqual(task["execution"]["result"], before["result"])
                self.assertEqual(task["execution"]["review"], before["review"])

    def test_new_task_failure_during_review_is_preserved(self):
        task_id = self.ready()

        def changed(identity, prompt):
            with server.mutate_task(identity) as live:
                live["execution"]["result"]["blockers"].append("new user failure")
            return self.fixture.review_result(identity)

        task, _ = self.start(task_id, review=changed)
        self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "error")
        self.assertIn("new user failure", task["execution"]["result"]["blockers"])

    def test_new_head_after_success_invalidates_review_even_with_same_content(self):
        task_id = self.ready()
        self.start(task_id)
        controller.run(["git", "commit", "--allow-empty", "-m", "new head"], self.repo)
        task = server.get_task_copy(task_id)
        self.assertFalse(task["execution"]["commitBusinessRecheck"]["current"])
        with self.assertRaises(server.WorkflowError):
            server.require_commit_readiness(task)
        receipt = copy.deepcopy(server.TASKS[task_id]["execution"]["commitBusinessRecheck"])
        status = server.git_status(self.repo)
        self.assertEqual(server.confirm_manual_commit(task_id, status["digest"]), status["head"])
        self.assertEqual(server.TASKS[task_id]["execution"]["commitBusinessRecheck"], receipt)
        self.assertFalse(server.TASKS[task_id]["verification"]["approved"])

    def test_new_user_input_or_execution_feedback_invalidates_completed_receipt(self):
        task_id = self.ready()
        task, _ = self.start(task_id)
        self.assertTrue(task["execution"]["commitBusinessRecheck"]["current"])
        original = copy.deepcopy(server.TASKS[task_id])
        with server.mutate_task(task_id) as live:
            server.blocker_recovery.record_user_input(live, source="execution", note="新补充：Daily 仍然复现")
        self.assertFalse(server.get_task_copy(task_id)["execution"]["commitBusinessRecheck"]["current"])
        server.TASKS[task_id] = copy.deepcopy(original)
        with server.mutate_task(task_id) as live:
            live["execution"]["feedback"] = "新反馈，原审查后补充"
        self.assertFalse(server.get_task_copy(task_id)["execution"]["commitBusinessRecheck"]["current"])

    def test_external_requirement_file_bytes_invalidate_receipt_at_same_path(self):
        task_id = self.ready()
        requirement = self.fixture.root / "external-requirement.md"
        requirement.write_text("Daily/PvP excluded from experiment counters.\n")
        with server.mutate_task(task_id) as task:
            task["source"] = {"type": "existing_file", "filePath": str(requirement)}
        task, _ = self.start(task_id)
        self.assertTrue(task["execution"]["commitBusinessRecheck"]["current"])
        status = server.git_status(self.repo)
        requirement.write_text("The same requirement path now has different approved behavior.\n")
        self.assertEqual(server.git_status(self.repo)["digest"], status["digest"])
        self.assertFalse(server.get_task_copy(task_id)["execution"]["commitBusinessRecheck"]["current"])
        with self.assertRaises(server.WorkflowError):
            server.require_commit_readiness(server.get_task_copy(task_id))
        receipt = copy.deepcopy(server.TASKS[task_id]["execution"]["commitBusinessRecheck"])
        self.assertEqual(server.confirm_manual_commit(task_id, status["digest"]), status["head"])
        self.assertEqual(server.TASKS[task_id]["execution"]["commitBusinessRecheck"], receipt)
        self.assertFalse(server.TASKS[task_id]["verification"]["approved"])

    def test_dirty_checkout_and_stale_request_are_rejected_without_queue(self):
        task_id = self.ready()
        status = server.git_status(self.repo)
        for payload in ({"digest": "old"}, {"digest": status["digest"], "head": "old"}):
            handler = self.fixture.post(task_id, "commit/recheck-business", payload)
            self.assertTrue(handler.send_error_json.called)
        (self.repo / "foreign.txt").write_text("uncommitted\n")
        handler = self.fixture.post(task_id, "commit/recheck-business", {"digest": server.git_status(self.repo)["digest"]})
        self.assertTrue(handler.send_error_json.called)
        self.assertNotIn("commitBusinessRecheck", server.TASKS[task_id]["execution"])

    def test_retry_after_review_failure_runs_both_new_sessions_and_preserves_history(self):
        task_id = self.ready()
        failing = {**self.fixture.review_result(task_id), "verdict": "needs_fix", "findings": [{
            "severity": "P2", "title": "failed-load leaves cycle open",
            "file": str(self.repo / self.fixture.code_path), "line": 1,
            "detail": "Close only after pending requests settle.",
        }]}
        self.start(task_id, review=failing)
        task, calls = self.start(task_id)
        self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "complete")
        self.assertEqual(len(calls["calls"]), 2)
        for call in calls["calls"]:
            self.assertIn("failed-load leaves cycle open", call["prompt"])
        self.assertEqual(task["execution"]["commitBusinessRecheckHistory"][-1]["review"], failing)

    def test_cancel_running_check_preserves_delivery_and_retries_fresh(self):
        task_id = self.ready()
        before = copy.deepcopy(server.TASKS[task_id]["execution"]["result"])

        def cancelled(identity, prompt):
            server.cancel_task(identity)
            return self.report(identity)

        task, calls = self.start(task_id, checks=cancelled)
        self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "interrupted")
        self.assertEqual(task["execution"]["result"], before)
        self.assertEqual(len(calls["calls"]), 1)
        self.assertFalse(task["activeJob"])
        task, _ = self.start(task_id)
        self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "complete")

    def test_queued_cancel_and_restart_have_retryable_states(self):
        task_id = self.ready()
        with self.fixture.models({}) as state, mock.patch.object(server, "JOB_SLOTS", threading.Semaphore(0)) as slots:
            handler = self.fixture.post(task_id, "commit/recheck-business", {"digest": server.git_status(self.repo)["digest"]})
            self.fixture.assert_post_ok(handler)
            server.cancel_task(task_id)
            slots.release()
            self.fixture.drain(state)
        self.assertEqual(server.TASKS[task_id]["execution"]["commitBusinessRecheck"]["status"], "interrupted")
        for status in ("queued", "running"):
            task = copy.deepcopy(server.TASKS[task_id])
            task["execution"]["commitBusinessRecheck"]["status"] = status
            server.commit_business_recheck.recover(task, "restart")
            self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "interrupted")

    def test_worktree_reservation_blocks_git_and_other_execution(self):
        task_id = self.ready()

        def checks(identity, prompt):
            with self.assertRaises(server.WorkflowError):
                with server.checkout_git_operation(identity):
                    self.fail("Git operation acquired running verification checkout")
            other = copy.deepcopy(server.TASKS[identity])
            other["id"] = "00000000-0000-0000-0000-000000000099"
            other["activeJob"] = None
            self.assertEqual(server.checkout_execution_owner(other), identity)
            return self.report(identity)

        task, _ = self.start(task_id, checks=checks)
        self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "complete")

    def validation_error(self, task_id):
        task = server.TASKS[task_id]
        report = self.report(task_id)
        report["verification"][0]["status"] = "failed"
        report["verification"].append({**copy.deepcopy(self.fixture.result(task_id)["verification"][1]),
                                       "command": "", "evidence": ""})
        output = server.task_dir(task_id) / "commit-business-checks-123456.json"
        output.write_text(json.dumps(report, ensure_ascii=False))
        run_id = "fixture-completed-checks-run"
        task.setdefault("knowledgeUsage", {}).setdefault("runs", []).append({
            "id": run_id, "status": "completed", "transport": "cli", "cwd": str(self.repo), "outputApplied": True})
        task["execution"]["commitBusinessRecheck"] = {
            "status": "error", "phase": "checks", "runId": "original-request",
            "error": "业务复核未逐项覆盖全部必需检查，原结果保留。", "summary": "正在核实", "finishedAt": "original-finished-at",
            "checksReport": report, "checksRun": {"runId": run_id, "sessionSlot": "commitBusinessChecks",
                "outputPath": str(output), "toolCompletions": 3, "finishedAt": "original-run-finished-at"},
            "basis": server.commit_business_recheck.basis(server.DEVICE_CONTROLLER, task),
            "sourceSignature": server.commit_business_recheck.signature(task),
        }
        return task, output

    def test_trusted_failed_report_recovery_changes_only_validation_state_and_never_calls_model(self):
        task_id = self.ready()
        task, output = self.validation_error(task_id)
        before = copy.deepcopy(task)
        with mock.patch.object(server, "run_codex_structured", side_effect=AssertionError("must reuse existing failed report")), \
                mock.patch.object(server, "run_review", side_effect=AssertionError("never review failed checks")), \
                mock.patch.object(server, "launch_job", side_effect=AssertionError("must not launch")):
            self.assertTrue(server.commit_business_recheck.recover(task, "recovered-at", server.DEVICE_CONTROLLER))
            recovered = task["execution"]["commitBusinessRecheck"]
            self.assertEqual(recovered["status"], "needs_attention")
            self.assertIn("1 项未通过", recovered["error"])
            self.assertEqual(recovered["validationRecovery"], {
                "previousError": before["execution"]["commitBusinessRecheck"]["error"], "at": "recovered-at"})
            for key in ("runId", "checksReport", "checksRun", "basis", "sourceSignature", "finishedAt"):
                self.assertEqual(recovered[key], before["execution"]["commitBusinessRecheck"][key])
            # Compare every non-receipt task field, including original review,
            # evidence contexts, acceptance, Git, and all history.
            stripped = copy.deepcopy(task)
            stripped["execution"]["commitBusinessRecheck"] = before["execution"]["commitBusinessRecheck"]
            self.assertEqual(stripped, before)
            snapshot = copy.deepcopy(task)
            self.assertFalse(server.commit_business_recheck.recover(task, "later", server.DEVICE_CONTROLLER))
            self.assertEqual(task, snapshot)

    def test_failed_report_recovery_rejects_drift_forgery_all_pass_and_other_errors(self):
        task_id = self.ready()
        original, output = self.validation_error(task_id)
        original = copy.deepcopy(original)
        report = original["execution"]["commitBusinessRecheck"]["checksReport"]
        for kind in ("feedback", "basis", "output", "outside", "symlink", "incomplete", "unapplied", "no_tools",
                     "unknown_run", "all_pass", "review_phase", "other_error", "unknown_extra", "acceptance_pass"):
            with self.subTest(kind=kind):
                task = copy.deepcopy(original)
                record = task["execution"]["commitBusinessRecheck"]
                output.write_text(json.dumps(report, ensure_ascii=False))
                if kind == "feedback":
                    task["execution"]["feedback"] = "new user feedback"
                elif kind == "basis":
                    record["basis"]["head"] = "different-head"
                elif kind == "output":
                    output.write_text(json.dumps({**report, "summary": "tampered"}, ensure_ascii=False))
                elif kind == "outside":
                    outside = self.fixture.root / "commit-business-checks-outside.json"
                    outside.write_text(output.read_text())
                    record["checksRun"]["outputPath"] = str(outside)
                elif kind == "symlink":
                    linked = output.with_name("commit-business-checks-linked.json")
                    linked.symlink_to(output)
                    record["checksRun"]["outputPath"] = str(linked)
                elif kind == "incomplete":
                    task["knowledgeUsage"]["runs"][-1]["status"] = "interrupted"
                elif kind == "unapplied":
                    task["knowledgeUsage"]["runs"][-1]["outputApplied"] = False
                elif kind == "no_tools":
                    record["checksRun"]["toolCompletions"] = 0
                elif kind == "unknown_run":
                    record["checksRun"]["runId"] = "invented-run"
                elif kind == "review_phase":
                    record["phase"] = "review"
                elif kind == "other_error":
                    record["error"] = "unrelated service error"
                else:
                    if kind == "all_pass":
                        record["checksReport"]["verification"][0]["status"] = "passed"
                    elif kind == "unknown_extra":
                        record["checksReport"]["verification"][1]["check_id"] = "unknown-check"
                    else:
                        record["checksReport"]["verification"][1]["status"] = "passed"
                    output.write_text(json.dumps(record["checksReport"], ensure_ascii=False))
                before = copy.deepcopy(task)
                self.assertFalse(server.commit_business_recheck.recover(task, "now", server.DEVICE_CONTROLLER))
                self.assertEqual(task, before)
        output.write_text(json.dumps(report, ensure_ascii=False))
        path = self.repo / self.fixture.code_path
        path.write_text(path.read_text() + "\n// actual source drift\n")
        before = copy.deepcopy(original)
        self.assertFalse(server.commit_business_recheck.recover(original, "now", server.DEVICE_CONTROLLER))
        self.assertEqual(original, before)

    def test_load_tasks_persists_trusted_failed_validation_recovery(self):
        task_id = self.ready()
        task, output = self.validation_error(task_id)
        with server.mutate_task(task_id):
            pass
        before = copy.deepcopy(task["execution"])
        with mock.patch.object(server, "run_codex_structured", side_effect=AssertionError("must not rerun")), \
                mock.patch.object(server, "run_review", side_effect=AssertionError("must not review")):
            server.TASKS.clear()
            server.load_tasks()
        stored = json.loads((server.task_dir(task_id) / "task.json").read_text())
        receipt = stored["execution"]["commitBusinessRecheck"]
        self.assertEqual(receipt["status"], "needs_attention")
        self.assertEqual(stored["execution"]["result"], before["result"])
        self.assertEqual(stored["execution"]["review"], before["review"])
        self.assertEqual(receipt["checksReport"], before["commitBusinessRecheck"]["checksReport"])
        self.assertEqual(receipt["finishedAt"], "original-finished-at")
        self.assertFalse(stored["git"]["committed"])


if __name__ == "__main__":
    unittest.main()
