"""Failed commit checks return to scoped execution without losing their gate."""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_commit_business_recheck as base


server = base.server


class CommitBusinessRepairTests(unittest.TestCase):
    for _name in ("setUp", "ready", "report"):
        locals()[_name] = getattr(base.CommitBusinessRecheckTests, _name)

    def failed(self, *, review_failure=False, bugfix=False, committed=False):
        identity = self.ready()
        if committed:
            server.TASKS[identity].update(stage="verify")
            server.TASKS[identity]["git"].update(
                committed=True, commitId=server.command_ok(["git", "rev-parse", "HEAD^"], self.repo),
                commitSource="controller", message="previous registered delivery", confirmedAt="fixture-time")
        if bugfix:
            server.TASKS[identity].update(stage="bugfix", bugfix={"status": "commit", "description": "original bugfix scope"})
        report = self.report(identity)
        review = None
        if review_failure:
            review = {**self.fixture.review_result(identity), "verdict": "needs_fix",
                      "findings": [{"severity": "P1", "title": "counter regression", "detail": "Daily is counted",
                                    "file": self.fixture.code_path, "line": 1}]}
        else:
            report["verification"][0].update(status="failed", result="Daily wrongly counted")
        task, _ = base.CommitBusinessRecheckTests.start(self, identity, checks=report, review=review)
        self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "needs_attention")
        return identity

    def payload(self, identity):
        return {"runId": server.TASKS[identity]["execution"]["commitBusinessRecheck"]["runId"],
                "digest": server.git_status(self.repo)["digest"]}

    def queue_only(self, identity):
        with mock.patch.object(server, "launch_job") as launch:
            task = server.commit_business_repair.start(server.DEVICE_CONTROLLER, identity, self.payload(identity))
        launch.assert_called_once()
        return task

    def repaired_result(self, identity, prompt):
        self.assertIn("提交业务复核后的定向返修", prompt)
        path = self.repo / self.fixture.code_path
        path.write_text(path.read_text() + "\n// actual scoped repair\n")
        payload = self.fixture.result(identity)
        record = server.TASKS[identity]["execution"]["commitBusinessRepair"]
        self.assertIn(record["mergeContext"]["path"], prompt)
        payload["issues"] = [{**row, "status": "resolved", "evidence": ["Current source excludes Daily"],
                              "next_action": ""} for row in record["reviewIssues"]]
        return payload

    def repair(self, identity, *, implementation=None, review=None):
        with self.fixture.models({"execution": implementation or self.repaired_result,
                                  "review": review or self.fixture.review_result}) as calls, \
                mock.patch.object(server, "run_automatic_execution_recovery"):
            handler = self.fixture.post(identity, "commit/repair", self.payload(identity))
            self.fixture.assert_post_ok(handler)
            self.fixture.drain(calls)
        return server.get_task_copy(identity), calls

    def test_queue_transfers_failure_and_history_before_unlocking_execution(self):
        identity = self.failed()
        original = copy.deepcopy(server.TASKS[identity])
        before_git = server.git_status(self.repo)
        task = self.queue_only(identity)
        record = task["execution"]["commitBusinessRepair"]
        receipt = original["execution"]["commitBusinessRecheck"]
        self.assertEqual(record["sourceRunId"], receipt["runId"])
        self.assertNotIn("commitBusinessRecheck", task["execution"])
        self.assertEqual(task["execution"]["commitBusinessRecheckHistory"][-1], receipt)
        failure = next(row for row in task["execution"]["result"]["verification"] if row["status"] == "failed")
        self.assertEqual(failure["result"], "Daily wrongly counted")
        self.assertEqual(failure["verification_context"]["source_revision"], receipt["basis"]["source_revision"])
        self.assertEqual(failure["verification_context"]["run_id"], receipt["runId"])
        self.assertTrue(task["execution"]["result"]["verification_history"])
        self.assertEqual(task["stage"], "execute")
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        after_git = server.git_status(self.repo)
        self.assertEqual({key: after_git[key] for key in ("digest", "head", "entries")},
                         {key: before_git[key] for key in ("digest", "head", "entries")})
        with self.assertRaises(server.WorkflowError):
            server.require_commit_readiness(task)
        with self.assertRaisesRegex(server.WorkflowError, "快速模式"):
            server.prepare_execution_request(identity, False, flow_mode="fast")

    def test_committed_failure_starts_bug_cycle_and_preserves_registered_delivery(self):
        identity = self.failed(committed=True)
        original = copy.deepcopy(server.TASKS[identity])
        git_before = server.git_status(self.repo)
        task = self.queue_only(identity)
        self.assertEqual(task["stage"], "bugfix")
        self.assertEqual(task["bugfix"]["status"], "running")
        self.assertEqual(task["bugfix"]["fromCommit"]["commitId"], original["git"]["commitId"])
        self.assertEqual(task["bugfix"]["fromCommit"]["startHead"], git_before["head"])
        self.assertEqual(task["bugfix"]["fromCommit"]["message"], original["git"]["message"])
        self.assertEqual(task["execution"]["commitBusinessRecheckHistory"][-1], original["execution"]["commitBusinessRecheck"])
        self.assertTrue(any(row["status"] == "failed" for row in task["execution"]["result"]["verification"]))
        self.assertEqual(task["execution"]["taskChangedFiles"], [])
        self.assertFalse(task["git"]["committed"])
        self.assertEqual(task["execution"]["result"]["manual_cases"], original["execution"]["result"]["manual_cases"])
        self.assertEqual(server.git_status(self.repo)["digest"], git_before["digest"])
        with self.assertRaises(server.WorkflowError):
            server.require_commit_readiness(task)

    def test_committed_repair_requires_new_review_and_never_commits_or_accepts(self):
        identity = self.failed(committed=True)
        registered = server.TASKS[identity]["git"]["commitId"]
        head = server.git_status(self.repo)["head"]
        task, calls = self.repair(identity)
        self.assertEqual([row["phase"] for row in calls["calls"]], ["execution", "review"])
        self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "complete", task["execution"].get("error"))
        self.assertEqual(task["stage"], "bugfix")
        self.assertEqual(task["bugfix"]["status"], "commit")
        self.assertEqual(task["bugfix"]["fromCommit"]["commitId"], registered)
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        self.assertEqual(server.git_status(self.repo)["head"], head)
        server.require_commit_readiness(task)

    def test_committed_false_positive_can_close_without_manufacturing_edits(self):
        identity = self.failed(committed=True, review_failure=True)
        before = server.git_status(self.repo)
        task, calls = self.repair(identity, implementation=self.no_write_result)
        self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "complete", task["execution"].get("error"))
        self.assertEqual([row["phase"] for row in calls["calls"]], ["execution", "review"])
        self.assertIn("当前已提交 HEAD " + before["head"], calls["calls"][1]["prompt"])
        self.assertEqual(server.git_status(self.repo)["digest"], before["digest"])
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])

    def test_committed_stale_scope_or_dirty_candidate_never_starts_repair(self):
        for kind in ("source", "run", "digest", "acceptance", "stage", "active", "original_commit"):
            with self.subTest(kind=kind):
                identity = self.failed(committed=True)
                payload = self.payload(identity)
                task = server.TASKS[identity]
                if kind == "source":
                    path = self.repo / self.fixture.code_path
                    path.write_text(path.read_text() + "\n// external change\n")
                    payload["digest"] = server.git_status(self.repo)["digest"]
                elif kind in {"run", "digest"}:
                    payload["runId" if kind == "run" else "digest"] = "stale"
                elif kind == "acceptance":
                    task["acceptanceMode"] = "manual_before_commit"
                elif kind == "stage":
                    task["stage"] = "commit"
                elif kind == "active":
                    task["activeJob"] = "execution"
                elif kind == "original_commit":
                    task["git"]["commitId"] = "f" * 40
                before = copy.deepcopy(task)
                with mock.patch.object(server, "launch_job") as launch:
                    with self.assertRaises((server.WorkflowError, ValueError)):
                        server.commit_business_repair.start(server.DEVICE_CONTROLLER, identity, payload)
                launch.assert_not_called()
                self.assertEqual(server.TASKS[identity], before)

    def test_controller_repair_instruction_is_not_a_new_user_decision(self):
        identity = self.failed()
        instruction = server.commit_business_repair.INSTRUCTION
        with server.mutate_task(identity) as live:
            server.blocker_recovery.record_user_input(live, source="execution", note=instruction)
        # Real users may use exactly the controller's wording. Keep that input.
        before = copy.deepcopy(server.TASKS[identity]["userInputHistory"])
        old_inputs = server.blocker_recovery.latest_user_inputs(server.TASKS[identity])
        # Recheck legitimately binds the new user decision before repair.
        report = self.report(identity)
        report["verification"][0].update(status="failed", result="Daily wrongly counted")
        base.CommitBusinessRecheckTests.start(self, identity, checks=report)
        with mock.patch.object(server, "launch_job") as launch, \
                mock.patch.object(server, "execution_job") as worker:
            server.commit_business_repair.start(server.DEVICE_CONTROLLER, identity, self.payload(identity))
            launch.call_args.args[2]()
        worker.assert_called_once_with(identity, instruction)
        self.assertEqual(server.TASKS[identity]["userInputHistory"], before)
        self.assertEqual(server.blocker_recovery.latest_user_inputs(server.TASKS[identity]), old_inputs)
        with server.mutate_task(identity) as live:
            server.blocker_recovery.record_user_input(live, source="execution", note=instruction + " 新的真实要求")
        self.assertNotEqual(server.blocker_recovery.latest_user_inputs(server.TASKS[identity]), old_inputs)

    def test_fresh_execution_and_review_restore_commit_without_git_write(self):
        identity = self.failed()
        head = server.git_status(self.repo)["head"]
        def implementation(task_id, prompt):
            self.assertIn("独立 Review 由控制台", prompt)
            self.assertIn("不要为完成独立 Review 自行启动子代理", prompt)
            self.assertIn("不得返回 partial/blocked", prompt)
            result = self.repaired_result(task_id, prompt)
            result["risks"].append("独立 Review 尚未运行，由控制台继续")
            return result

        def review(task_id, prompt):
            pending = server.get_task_copy(task_id)
            self.assertEqual(pending["execution"]["result"]["outcome"], "completed")
            self.assertIn("独立 Review 尚未运行，由控制台继续", pending["execution"]["result"]["risks"])
            with self.assertRaisesRegex(server.WorkflowError, "返修"):
                server.commit_business_repair.require_ready(server.DEVICE_CONTROLLER, pending)
            return self.fixture.review_result(task_id, prompt)

        task, calls = self.repair(identity, implementation=implementation, review=review)
        self.assertEqual([row["phase"] for row in calls["calls"]], ["execution", "review"])
        self.assertIn(task["execution"]["commitBusinessRepair"]["mergeContext"]["path"], calls["calls"][1]["prompt"])
        self.assertEqual(task["execution"]["status"], "complete", task["execution"].get("error"))
        self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "complete")
        self.assertEqual(task["stage"], "commit")
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        self.assertEqual(server.git_status(self.repo)["head"], head)
        self.assertEqual([row["path"] for row in task["git"]["taskEntries"]], [self.fixture.code_path])
        server.require_commit_readiness(task)
        failures = [row["item"] for row in task["execution"]["result"]["verification_history"]
                    if row["item"]["status"] == "failed"]
        self.assertEqual(failures[-1]["result"], "Daily wrongly counted")
        status = server.stage_task(identity, task["git"]["digest"], [self.fixture.code_path])
        server.require_commit_readiness(status)
        commit = server.commit_task(identity, "fix: scoped business repair", status["git"]["digest"], [self.fixture.code_path])
        final = server.get_task_copy(identity)
        self.assertEqual(final["git"]["commitId"], commit)
        self.assertEqual(final["stage"], "verify")
        self.assertFalse(final["verification"]["approved"])

    def test_omitted_skipped_wrong_scope_and_empty_command_keep_failure_blocking(self):
        for kind in ("omit", "skipped", "scope", "command"):
            with self.subTest(kind=kind):
                identity = self.failed()
                def result(task_id, prompt):
                    payload = self.repaired_result(task_id, prompt)
                    if kind == "omit":
                        payload["verification"] = payload["verification"][1:]
                    else:
                        payload["verification"][0]["status" if kind == "skipped" else kind] = (
                            "skipped" if kind == "skipped" else "wrong" if kind == "scope" else "")
                    return payload
                task, calls = self.repair(identity, implementation=result)
                self.assertEqual(task["stage"], "execute")
                self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "pending")
                self.assertEqual([row["phase"] for row in calls["calls"]], ["execution"])
                self.assertTrue(any(row["status"] == "failed" for row in task["execution"]["result"]["verification"]))
                with self.assertRaises(server.WorkflowError):
                    server.require_commit_readiness(task)

    def test_review_findings_are_carried_and_must_close_with_new_independent_review(self):
        identity = self.failed(review_failure=True)
        old = copy.deepcopy(server.TASKS[identity]["execution"]["commitBusinessRecheck"]["review"])
        def checked_review(task_id, prompt):
            self.assertIn("counter regression", prompt)
            return self.fixture.review_result(task_id)
        task, _ = self.repair(identity, review=checked_review)
        self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "complete", task["execution"].get("error"))
        self.assertEqual(task["execution"]["commitBusinessRecheckHistory"][-1]["review"], old)
        self.assertTrue(all(row["status"] == "resolved" for row in task["execution"]["result"]["issues"]))

    def test_new_needs_fix_or_contradictory_pass_with_findings_never_unlocks(self):
        for verdict in ("needs_fix", "pass"):
            with self.subTest(verdict=verdict):
                identity = self.failed()
                review = {**self.fixture.review_result(identity), "verdict": verdict,
                          "findings": [{"priority": "P1", "title": "still broken", "body": "Daily counter wrong"}]}
                task, _ = self.repair(identity, review=review)
                self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "pending")
                with self.assertRaises(server.WorkflowError):
                    server.require_commit_readiness(task)

    def test_prior_review_findings_survive_a_later_failed_check_without_new_review(self):
        identity = self.failed(review_failure=True)
        failed = self.report(identity)
        failed["verification"][0].update(status="failed", result="second check failed before Review")
        task, _ = base.CommitBusinessRecheckTests.start(self, identity, checks=failed)
        self.assertNotIn("review", task["execution"]["commitBusinessRecheck"])
        task, calls = self.repair(identity)
        marker = task["execution"]["commitBusinessRepair"]
        self.assertEqual(marker["reviewFindings"][0]["title"], "counter regression")
        self.assertEqual(marker["status"], "complete", task["execution"].get("error"))
        self.assertTrue(marker["reviewIssues"])
        self.assertIn("counter regression", calls["calls"][1]["prompt"])

    def test_stale_or_unavailable_requests_do_not_mutate_or_launch(self):
        for kind in ("digest", "run", "source", "active", "archive", "committed", "shutdown", "owner", "rules"):
            with self.subTest(kind=kind):
                identity = self.failed()
                payload = self.payload(identity)
                task = server.TASKS[identity]
                if kind in {"digest", "run"}:
                    payload["digest" if kind == "digest" else "runId"] = "obsolete"
                elif kind == "source":
                    path = self.repo / self.fixture.code_path
                    path.write_text(path.read_text() + "\n// external edit\n")
                    payload["digest"] = server.git_status(self.repo)["digest"]
                elif kind == "active":
                    task["activeJob"] = "ask"
                elif kind == "archive":
                    task["archivedAt"] = "now"
                elif kind == "committed":
                    task["git"]["committed"] = True
                elif kind == "rules":
                    task["ruleContract"]["digest"] = "changed"
                before = copy.deepcopy(task)
                with mock.patch.object(server, "launch_job") as launch, \
                        mock.patch.object(server.SERVER_SHUTTING_DOWN, "is_set", return_value=kind == "shutdown"), \
                        mock.patch.object(server, "checkout_execution_owner", return_value="other" if kind == "owner" else None):
                    with self.assertRaises((server.WorkflowError, ValueError)):
                        server.commit_business_repair.start(server.DEVICE_CONTROLLER, identity, payload)
                launch.assert_not_called()
                self.assertEqual(server.TASKS[identity], before)

    def test_launch_failure_restores_report_and_is_retryable(self):
        identity = self.failed()
        before = copy.deepcopy(server.TASKS[identity])
        with mock.patch.object(server, "launch_job", side_effect=server.WorkflowError("queue unavailable")):
            with self.assertRaisesRegex(server.WorkflowError, "queue unavailable"):
                server.commit_business_repair.start(server.DEVICE_CONTROLLER, identity, self.payload(identity))
        after = server.TASKS[identity]
        for key in ("stage", "execution", "verification", "git", "userInputHistory"):
            self.assertEqual(after.get(key), before.get(key))
        self.queue_only(identity)

    def test_same_request_cannot_queue_twice(self):
        identity = self.failed()
        payload = self.payload(identity)
        with mock.patch.object(server, "launch_job") as launch:
            server.commit_business_repair.start(server.DEVICE_CONTROLLER, identity, payload)
            with self.assertRaises(server.WorkflowError):
                server.commit_business_repair.start(server.DEVICE_CONTROLLER, identity, payload)
        launch.assert_called_once()

    def test_completed_repair_cannot_reuse_changed_source_or_old_review(self):
        identity = self.failed()
        task, _ = self.repair(identity)
        server.require_commit_readiness(task)
        path = self.repo / self.fixture.code_path
        path.write_text(path.read_text() + "\n// unreviewed external edit\n")
        with self.assertRaises(server.WorkflowError):
            server.require_commit_readiness(server.get_task_copy(identity))

    def test_external_same_content_commit_can_be_confirmed_without_another_recheck(self):
        identity = self.failed()
        task, _ = self.repair(identity)
        base.controller.run(["git", "add", "--", self.fixture.code_path], self.repo)
        base.controller.run(["git", "commit", "-m", "external scoped repair"], self.repo)
        status = server.git_status(self.repo)
        commit = server.confirm_manual_commit(identity, status["digest"])
        self.assertEqual(commit, status["head"])
        self.assertEqual(server.TASKS[identity]["stage"], "verify")
        self.assertFalse(server.TASKS[identity]["verification"]["approved"])

    def test_bugfix_commit_failure_repairs_latest_report_without_losing_original_scope(self):
        identity = self.failed(bugfix=True)
        task, calls = self.repair(identity)
        self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "complete", task["execution"].get("error"))
        self.assertEqual(task["stage"], "bugfix")
        self.assertEqual(task["bugfix"]["status"], "commit")
        self.assertEqual(task["bugfix"]["description"], "original bugfix scope")
        implementation = next(row["prompt"] for row in calls["calls"] if row["phase"] == "execution")
        self.assertIn("Daily wrongly counted", implementation)
        self.assertIn("original bugfix scope", implementation)
        self.assertIn("独立 Review 由控制台", implementation)
        server.require_commit_readiness(task)

    def test_old_passes_even_with_current_bytes_cannot_replace_a_new_run(self):
        identity = self.failed()
        self.queue_only(identity)
        task = server.TASKS[identity]
        marker = task["execution"]["commitBusinessRepair"]
        payload = self.fixture.result(identity)
        current = server.verification_evidence_context(task)
        for row in payload["verification"]:
            row["verification_context"] = {**current, "run_id": marker["previousEvidenceRunIds"][0]}
        task["execution"].update(result=payload, review=self.fixture.review_result(identity), flowMode="standard")
        with self.assertRaisesRegex(server.WorkflowError, "不能复用旧通过记录"):
            server.commit_business_repair.complete(server.DEVICE_CONTROLLER, task)
        self.assertEqual(marker["status"], "pending")

    def no_write_result(self, identity, prompt):
        self.assertIn("允许零写入", prompt)
        result = self.fixture.result(identity)
        result.update(summary="已读取当前已提交源码，原报告误判；批准要求均满足，无需改动。", changed_files=[])
        result["issues"] = [{**row, "status": "resolved", "evidence": ["Current committed source satisfies this finding"],
                              "next_action": ""} for row in server.TASKS[identity]["execution"]["commitBusinessRepair"]["reviewIssues"]]
        return result

    def test_zero_write_false_positive_gets_committed_source_review_and_manual_confirmation(self):
        identity = self.failed()
        before = server.git_status(self.repo)
        task, calls = self.repair(identity, implementation=self.no_write_result)
        self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "complete", task["execution"].get("error"))
        self.assertEqual(task["stage"], "commit")
        self.assertEqual([row["phase"] for row in calls["calls"]], ["execution", "review"])
        self.assertIn("当前已提交 HEAD " + before["head"], calls["calls"][1]["prompt"])
        self.assertIn(self.fixture.code_path, calls["calls"][1]["prompt"])
        self.assertIn("不能将 git diff 为空", calls["calls"][1]["prompt"])
        self.assertEqual(server.git_status(self.repo)["digest"], before["digest"])
        self.assertFalse(task["verification"]["approved"])
        self.assertEqual(server.confirm_manual_commit(identity, before["digest"]), before["head"])
        self.assertFalse(server.TASKS[identity]["verification"]["approved"])

    def test_zero_write_missing_skipped_old_run_or_open_issue_still_blocks_before_review(self):
        for kind in ("missing", "skipped", "old_run", "open_issue"):
            with self.subTest(kind=kind):
                identity = self.failed()
                def output(task_id, prompt):
                    result = self.no_write_result(task_id, prompt)
                    if kind == "missing":
                        result["verification"] = result["verification"][1:]
                    elif kind == "skipped":
                        result["verification"][0]["status"] = "skipped"
                    elif kind == "open_issue":
                        result["issues"] = [{"id": "still-open", "finding": "Actual source defect", "status": "open",
                                             "evidence": [], "next_action": "Repair source"}]
                    return result
                original_context = server.execution_verification_context
                def context(root, task_id=""):
                    observed = original_context(root, task_id)
                    if kind == "old_run":
                        observed["run_id"] = server.TASKS[task_id]["execution"]["commitBusinessRepair"]["sourceEvidenceRunId"]
                    return observed
                with mock.patch.object(server, "execution_verification_context", side_effect=context):
                    task, calls = self.repair(identity, implementation=output)
                self.assertEqual(task["stage"], "execute")
                self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "pending")
                self.assertEqual([row["phase"] for row in calls["calls"]], ["execution"])

    def test_zero_write_review_failure_or_head_change_never_unlocks(self):
        for kind in ("review_failure", "head_before_review", "head_during_review"):
            with self.subTest(kind=kind):
                identity = self.failed()
                def output(task_id, prompt):
                    result = self.no_write_result(task_id, prompt)
                    if kind == "head_before_review":
                        base.controller.run(["git", "commit", "--allow-empty", "-m", "external head changed"], self.repo)
                    return result
                def review(task_id, prompt):
                    if kind == "head_during_review":
                        base.controller.run(["git", "commit", "--allow-empty", "-m", "external head changed during review"], self.repo)
                    result = self.fixture.review_result(task_id)
                    if kind == "review_failure":
                        result.update(verdict="needs_fix", findings=[{"priority": "P1", "title": "still wrong", "body": "Current behavior fails"}])
                    return result
                task, _ = self.repair(identity, implementation=output, review=review)
                self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "pending")
                self.assertFalse(task["git"]["committed"])
                with self.assertRaises(server.WorkflowError):
                    server.require_commit_readiness(task)

    def test_zero_write_exception_does_not_apply_to_ordinary_delivery_or_document_only_changes(self):
        identity = self.ready()
        task = server.get_task_copy(identity)
        blockers = server.execution_completion_blockers(task, task["execution"]["result"], {}, [])
        self.assertTrue(any("实际净改动" in row for row in blockers))
        identity = self.failed()
        def docs_only(task_id, prompt):
            result = self.no_write_result(task_id, prompt)
            path = self.repo / "Doc/repair-note.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("Documentation only; no implementation\n")
            # An unreported new file is mixed ownership, not a documentation-only delivery.
            result.update(changed_files=["Doc/repair-note.md"], summary="仅补充返修说明。")
            return result
        task, calls = self.repair(identity, implementation=docs_only)
        self.assertEqual(task["stage"], "execute")
        self.assertTrue(any("仅有文档改动" in row for row in task["execution"]["completionBlockers"]))
        self.assertEqual([row["phase"] for row in calls["calls"]], ["execution"])

    def test_zero_write_completion_uses_candidate_issue_evidence_without_rewriting_live_result(self):
        identity = self.failed()
        self.queue_only(identity)
        task = server.get_task_copy(identity)
        issue = {"id": "original-feedback", "finding": "Old report needs verification", "status": "actionable",
                 "evidence": [], "next_action": "Inspect current committed implementation"}
        task["execution"]["result"]["issues"] = [issue]
        output = self.fixture.result(identity)
        output["issues"] = [{**issue, "status": "resolved", "evidence": ["Current code and checks prove expected behavior"],
                             "next_action": ""}]
        candidate = server.merge_acceptance_fix_result(task["execution"]["result"], output,
                                                       context=server.execution_verification_context(self.repo, identity))
        blockers = server.execution_completion_blockers(task, candidate, {}, [])
        self.assertEqual(blockers, [])
        self.assertEqual(task["execution"]["result"]["issues"], [issue])
        self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "pending")

    def failed_external_requirement(self):
        identity = self.ready()
        path = self.fixture.root / f"approved-requirement-{self.round}.md"
        path.write_text("Only main-game counters; Daily and PvP are excluded.\n")
        server.TASKS[identity]["source"] = {"type": "file", "filePath": str(path)}
        report = self.report(identity)
        report["verification"][0].update(status="failed", result="Daily wrongly counted")
        base.CommitBusinessRecheckTests.start(self, identity, checks=report)
        return identity, path

    def test_external_requirement_changed_or_missing_blocks_zero_write_before_review(self):
        for missing in (False, True):
            with self.subTest(missing=missing):
                identity, path = self.failed_external_requirement()
                before = server.git_status(self.repo)
                def changed(task_id, prompt):
                    output = self.no_write_result(task_id, prompt)
                    if missing:
                        path.unlink()
                    else:
                        path.write_text("The original requirement changed outside the checkout.\n")
                    return output
                task, calls = self.repair(identity, implementation=changed)
                self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "pending")
                self.assertEqual([row["phase"] for row in calls["calls"]], ["execution"])
                self.assertEqual(server.git_status(self.repo)["digest"], before["digest"])
                self.assertFalse(task["git"]["committed"])

    def test_external_requirement_changed_or_missing_invalidates_completed_repair(self):
        for missing in (False, True):
            with self.subTest(missing=missing):
                identity, path = self.failed_external_requirement()
                task, _ = self.repair(identity, implementation=self.no_write_result)
                self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "complete")
                server.require_commit_readiness(task)
                before = server.git_status(self.repo)
                if missing:
                    path.unlink()
                else:
                    path.write_text("The same file now contains a different requirement.\n")
                with self.assertRaisesRegex(server.WorkflowError, "原始需求材料"):
                    server.require_commit_readiness(server.get_task_copy(identity))
                original = copy.deepcopy(server.TASKS[identity]["execution"])
                self.assertEqual(server.confirm_manual_commit(identity, before["digest"]), before["head"])
                self.assertEqual(server.git_status(self.repo)["digest"], before["digest"])
                self.assertTrue(server.TASKS[identity]["git"]["committed"])
                self.assertFalse(server.TASKS[identity]["verification"]["approved"])
                self.assertEqual(server.TASKS[identity]["execution"], original)

    def test_first_version_marker_uses_archived_requirement_origin_without_inventing_evidence(self):
        identity, path = self.failed_external_requirement()
        def first_version(task_id, prompt):
            marker = server.TASKS[task_id]["execution"]["commitBusinessRepair"]
            for field in ("startBasis", "startClean", "reviewPaths"):
                marker.pop(field, None)
            return self.repaired_result(task_id, prompt)
        task, _ = self.repair(identity, implementation=first_version)
        self.assertEqual(task["execution"]["commitBusinessRepair"]["status"], "complete", task["execution"].get("error"))
        marker = server.TASKS[identity]["execution"]["commitBusinessRepair"]
        marker["basis"].pop("requirement_revision")
        server.require_commit_readiness(server.get_task_copy(identity))
        self.assertNotIn("requirement_revision", marker["basis"], "Compatibility must not rewrite an old receipt")
        history = server.TASKS[identity]["execution"].pop("commitBusinessRecheckHistory")
        with self.assertRaisesRegex(server.WorkflowError, "缺少可核对"):
            server.require_commit_readiness(server.get_task_copy(identity))
        server.TASKS[identity]["execution"]["commitBusinessRecheckHistory"] = history
        path.write_text("A new document cannot become the historical origin.\n")
        with self.assertRaisesRegex(server.WorkflowError, "原始需求材料已变化"):
            server.require_commit_readiness(server.get_task_copy(identity))

    def test_new_business_recheck_can_refresh_changed_requirement_after_complete_repair(self):
        identity, path = self.failed_external_requirement()
        task, _ = self.repair(identity, implementation=self.no_write_result)
        origin = task["execution"]["commitBusinessRepair"]["basis"]["requirement_revision"]
        path.write_text("Only main-game counters; Daily and PvP are excluded. Clarified unchanged policy.\n")
        with self.assertRaisesRegex(server.WorkflowError, "原始需求材料已变化"):
            server.require_commit_readiness(server.get_task_copy(identity))
        task, calls = base.CommitBusinessRecheckTests.start(self, identity)
        self.assertEqual([row["phase"] for row in calls["calls"]], ["commitBusinessChecks", "review"])
        self.assertTrue(task["execution"]["commitBusinessRecheck"]["current"])
        self.assertNotEqual(task["execution"]["commitBusinessRecheck"]["basis"]["requirement_revision"], origin)
        server.require_commit_readiness(task)
        self.assertFalse(task["git"]["committed"])


if __name__ == "__main__":
    unittest.main()
