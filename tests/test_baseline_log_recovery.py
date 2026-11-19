"""Scope recovery uses real local scanner evidence, never check names alone."""
from __future__ import annotations

import copy
import contextlib
import json
import shlex
import unittest
from unittest import mock

import test_baseline_log_flow as fixtures
import test_controller as controller


server = controller.server


class BaselineLogRecoveryTests(unittest.TestCase):
    setUp = fixtures.BaselineLogFlowTests.setUp
    tearDown = fixtures.BaselineLogFlowTests.tearDown
    seed_execution_task = fixtures.BaselineLogFlowTests.seed_execution_task
    quick_result = fixtures.BaselineLogFlowTests.quick_result
    write = fixtures.BaselineLogFlowTests.write
    log_text = staticmethod(fixtures.BaselineLogFlowTests.log_text)
    seed_log_baseline = fixtures.BaselineLogFlowTests.seed_log_baseline
    failed_log_result = fixtures.BaselineLogFlowTests.failed_log_result
    execute = fixtures.BaselineLogFlowTests.execute
    old_log = fixtures.BaselineLogFlowTests.old_log
    own_log = fixtures.BaselineLogFlowTests.own_log
    code_path = fixtures.BaselineLogFlowTests.code_path
    scanner_path = fixtures.BaselineLogFlowTests.scanner_path

    def paired_failed_result(self):
        result = self.failed_log_result()
        first = result["verification"][-1]
        first["check"] = "Maintenance log scan"
        first["command"] += " --scope task --format json"
        self.output_sink = self.root / "unused-scan-output.json"
        result["verification"].append({
            **copy.deepcopy(first), "scope": "Doc/logs repository scan",
            "command": first["command"] + " > " + shlex.quote(str(self.output_sink)),
            "evidence": "exit 1: same historical metadata errors; redirected JSON report",
        })
        return result

    @contextlib.contextmanager
    def prohibit_models(self, *, review_verdict="pass"):
        with mock.patch.object(server, "run_codex_structured", side_effect=AssertionError("No model recheck")), \
                mock.patch.object(server, "run_implementation", side_effect=AssertionError("No implementation")), \
                mock.patch.object(server, "run_app_server_structured", side_effect=AssertionError("No app model")), \
                mock.patch.object(server, "run_review", return_value={"verdict": review_verdict, "findings": []}) as review:
            yield review

    def assert_unapproved(self, task):
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])

    def assert_failed_unchanged(self, task, originals):
        failed = [item for item in task["execution"]["result"]["verification"] if item.get("status") == "failed"]
        self.assertEqual(len(failed), len(originals))
        # Execution may append its own verification_context; the original
        # command, observation, scope and failed outcome must all survive.
        for original in originals:
            matches = [current for current in failed
                       if current.get("check_id") == original.get("check_id")
                       and current.get("scope") == original.get("scope")
                       and current.get("command") == original.get("command")]
            self.assertEqual(len(matches), 1)
            self.assertEqual({key: matches[0][key] for key in original}, original)

    def seed_completed_recheck(self, *, mode="standard", extra_failure=False):
        task_id = self.seed_log_baseline()
        result = self.paired_failed_result()
        result["outcome"] = "ready_for_verification"
        if extra_failure:
            result["verification"].append({
                **copy.deepcopy(result["verification"][-1]), "scope": "current task runtime",
                "command": "python3 Tools/verify_current_feature.py", "evidence": "exit 1: required callback absent",
                "result": "The current feature fails its contract",
            })
        blockers = ["自动检查未通过：Maintenance log scan"]
        originals = server.blocker_recovery.normalize_blockers(blockers)
        checks = [{
            **originals[0], "status": "resolved", "evidence": ["Observed unchanged unrelated log metadata"],
            "next_action": "Keep the failed scan in history; maintain unrelated logs separately",
        }, {
            "id": "current-runtime-acceptance", "status": "pending_verification",
            "finding": "Current implementation has not been run on a device",
            "evidence": ["Current source and approved Plan inspected"],
            "next_action": "Run the approved feature case on the current device build",
        }]
        task = server.TASKS[task_id]
        execution = task["execution"]
        execution.update({
            "result": result, "status": "needs_attention", "phase": "implementation",
            "flowMode": mode, "recheckBlockers": True, "completionBlockers": blockers,
        })
        context = server.execution_recheck_context(task, server.git_status(self.repo))
        complete = {
            "status": "complete", "startedAt": "2026-10-28T11:20:00+08:00",
            "finishedAt": "2026-10-28T11:21:00+08:00", "baseline": context,
            "blockers": originals, "requestFingerprint": server.blocker_recovery.recheck_fingerprint(task, context, ""),
            "result": {"can_continue": True, "checks": checks, "summary": "Unrelated baseline; runtime checks pending"},
        }
        execution["blockerRecheck"] = complete
        return task_id

    def seed_transport_error_after_completed_recheck(self):
        task_id = self.seed_completed_recheck()
        task = server.TASKS[task_id]
        execution = task["execution"]
        original_case = execution["result"]["manual_cases"][0]
        execution["result"]["manual_cases"] = [
            {**copy.deepcopy(original_case), "title": f"Previously required case {index + 1}"}
            for index in range(31)
        ]
        complete = copy.deepcopy(execution["blockerRecheck"])
        # Represent the preceding server version's narrower observation. It
        # recognized the plain command but not the redirected duplicate.
        server.blocking_verification_checks(task, execution["result"])
        previous_assessment = copy.deepcopy(execution["baselineLogAssessment"])
        previous_assessment["checks"] = previous_assessment["checks"][:1]
        previous_assessment["check_ids"] = previous_assessment["check_ids"][:1]
        complete["baseline"]["baseline_log_assessment"] = previous_assessment
        complete["requestFingerprint"] = server.blocker_recovery.recheck_fingerprint(task, complete["baseline"], "")
        error = {
            "status": "error", "startedAt": "2026-10-28T11:22:00+08:00",
            "baseline": copy.deepcopy(complete["baseline"]),
            "requestFingerprint": complete["requestFingerprint"],
            "blockers": copy.deepcopy(complete["result"]["checks"]),
            "error": "unexpected status 503 Service Unavailable: fixture transport outage",
            "run": {"runId": "synthetic-503-run", "toolCompletions": 0},
        }
        execution.update({
            "status": "error", "phase": "blocker_recheck", "error": error["error"],
            "blockerRecheckHistory": [complete], "blockerRecheck": error,
        })
        return task_id

    def test_fresh_recheck_persists_coherent_projection_before_model_reads_task(self):
        task_id = self.seed_completed_recheck()
        live = server.TASKS[task_id]
        context = server.execution_recheck_context(live, server.git_status(self.repo))
        live['execution']['checkResults'] = server.check_results.build(live, live['execution']['result'], context)
        live['execution']['forceBlockerRecheck'] = True
        original = copy.deepcopy(live['execution']['result'])

        def inspect_recheck(*_args, **_kwargs):
            raw = json.loads(server.task_file(task_id).read_text())
            visible = server.get_task_copy(task_id)
            self.assertEqual(raw['execution']['checkResults'], visible['execution']['checkResults'])
            self.assertEqual(raw['execution']['checkResults']['counts']['notice'], 2)
            self.assertEqual(raw['execution']['checkResults']['counts']['blocking'], 0)
            self.assertEqual(raw['execution']['result'], original)
            checks = [{**item, 'status': 'open', 'evidence': ['Synthetic unresolved evidence'],
                       'next_action': 'Keep investigating current facts'}
                      for item in raw['execution']['blockerRecheck']['blockers']]
            return {'can_continue': False, 'summary': 'Still requires evidence', 'checks': checks}, None

        with mock.patch.object(server, 'run_codex_structured', side_effect=inspect_recheck) as model:
            self.assertFalse(server.recheck_execution_blockers(task_id, ''))
        model.assert_called_once()
        self.assertEqual(server.TASKS[task_id]['execution']['result'], original)
        self.assert_unapproved(server.TASKS[task_id])

    def test_resuming_candidate_persists_coherent_projection_before_review(self):
        task_id = self.seed_completed_recheck()
        live = server.TASKS[task_id]
        context = server.execution_recheck_context(live, server.git_status(self.repo))
        live['execution']['checkResults'] = server.check_results.build(live, live['execution']['result'], context)
        original = copy.deepcopy(live['execution']['result'])

        def inspect_review(*_args, **_kwargs):
            raw = json.loads(server.task_file(task_id).read_text())
            visible = server.get_task_copy(task_id)
            self.assertEqual(raw['execution']['checkResults'], visible['execution']['checkResults'])
            self.assertEqual(raw['execution']['checkResults']['counts']['notice'], 2)
            self.assertEqual(raw['execution']['checkResults']['counts']['blocking'], 0)
            self.assertEqual(raw['execution']['result']['verification'], original['verification'])
            self.assertEqual(raw['execution']['result']['manual_cases'][:len(original['manual_cases'])], original['manual_cases'])
            self.assertEqual(raw['execution']['phase'], 'review')
            self.assert_unapproved(raw)
            return {'verdict': 'pass', 'findings': []}

        with mock.patch.object(server, 'run_review', side_effect=inspect_review) as review, \
                mock.patch.object(server, 'run_codex_structured', side_effect=AssertionError('No model recheck')):
            self.assertTrue(server.resume_rechecked_verification(task_id))
        review.assert_called_once()
        self.assertEqual(server.TASKS[task_id]['stage'], 'verify')
        self.assert_unapproved(server.TASKS[task_id])

    def test_new_input_source_or_same_id_failure_prevents_stale_projection_write(self):
        for change in ('new_failure', 'user_input', 'source'):
            with self.subTest(change=change):
                task_id = self.seed_completed_recheck()
                live = server.TASKS[task_id]
                context = server.execution_recheck_context(live, server.git_status(self.repo))
                prior = server.check_results.build(live, live['execution']['result'], context)
                live['execution']['checkResults'] = copy.deepcopy(prior)
                live['execution']['forceBlockerRecheck'] = True
                old_gate = server.blocking_verification_checks
                failure = {**copy.deepcopy(live['execution']['result']['verification'][-1]),
                           'scope': 'current business callback', 'command': 'python3 verify_callback.py',
                           'result': 'Actual current callback failed'}

                def scan_then_change(task, result, round_paths=()):
                    blocked = old_gate(task, result, round_paths)
                    with server.mutate_task(task_id) as current:
                        if change == 'new_failure':
                            current['execution']['result']['verification'].append(copy.deepcopy(failure))
                        elif change == 'user_input':
                            server.blocker_recovery.record_user_input(current, source='execution', note='Still fails on device')
                        else:
                            self.write(self.code_path, 'class Feature { public bool Enabled => false; }\n')
                    return blocked

                with self.prohibit_models(), mock.patch.object(server, 'blocking_verification_checks', side_effect=scan_then_change):
                    with self.assertRaises(server.WorkflowError):
                        server.recheck_execution_blockers(task_id, '')
                raw = json.loads(server.task_file(task_id).read_text())
                self.assertEqual(raw['execution']['checkResults'], prior)
                if change == 'new_failure':
                    self.assertIn(failure, raw['execution']['result']['verification'])
                if change == 'user_input':
                    self.assertEqual(raw['userInputHistory'][-1]['note'], 'Still fails on device')
                self.assert_unapproved(raw)

    def assert_fresh_recheck_required(self, task_id, feedback=""):
        """A fresh model answer is synthetic, explicitly open, and cannot recover."""
        before = copy.deepcopy(server.TASKS[task_id]["execution"]["result"])
        checks = copy.deepcopy(server.TASKS[task_id]["execution"]["blockerRecheck"]["blockers"])
        for check in checks:
            check.update({"status": "open", "evidence": ["New evidence still requires investigation"],
                          "next_action": "Investigate the current reported failure"})
        reply = {"can_continue": False, "summary": "Current facts require a new investigation", "checks": checks}
        with mock.patch.object(server, "run_codex_structured", return_value=(reply, None)) as model, \
                mock.patch.object(server, "run_implementation", side_effect=AssertionError("No implementation")), \
                mock.patch.object(server, "run_app_server_structured", side_effect=AssertionError("No app model")), \
                mock.patch.object(server, "run_review", side_effect=AssertionError("No Review before closure")):
            self.assertFalse(server.recheck_execution_blockers(task_id, feedback))
        model.assert_called_once()
        task = server.get_task_copy(task_id)
        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["result"], before)
        self.assert_unapproved(task)
        return task

    def test_same_id_with_plain_and_redirected_commands_restores_manual_verification(self):
        for mode in ("standard", "fast"):
            with self.subTest(mode=mode):
                task_id = self.seed_log_baseline()
                result = self.paired_failed_result()
                originals = copy.deepcopy(result["verification"][-2:])
                before = server.worktree_change_snapshot(self.repo)

                task, review = self.execute(task_id, mode=mode, payload=result)

                self.assertEqual(task["stage"], "verify")
                self.assertEqual(task["execution"]["status"], "complete")
                self.assertEqual(task["execution"]["completionBlockers"], [])
                self.assertEqual(len(task["execution"]["baselineLogAssessment"]["checks"]), 2)
                indexes = task["execution"]["baselineLogAssessment"]["verification_indexes"]
                self.assertEqual(len(indexes), 2)
                self.assertEqual({task["execution"]["result"]["verification"][i]["scope"] for i in indexes},
                                 {item["scope"] for item in originals})
                self.assert_failed_unchanged(task, originals)
                self.assert_unapproved(task)
                self.assertFalse(server.manual_verification_checks_pass(task, []))
                self.assertEqual(server.worktree_change_snapshot(self.repo), before)
                self.assertFalse(self.output_sink.exists(), "The original shell redirection must never execute")
                self.assertEqual(review.call_count, int(mode == "standard"))

    def test_recovery_reobserves_both_failed_rows_without_changing_failed_results(self):
        task_id = self.seed_completed_recheck()
        originals = copy.deepcopy(server.TASKS[task_id]["execution"]["result"]["verification"][-2:])
        before = server.worktree_change_snapshot(self.repo)

        with self.prohibit_models() as review:
            self.assertTrue(server.resume_rechecked_verification(task_id))

        task = server.get_task_copy(task_id)
        self.assertEqual(task["stage"], "verify")
        self.assertEqual(task["execution"]["status"], "complete")
        self.assert_failed_unchanged(task, originals)
        self.assert_unapproved(task)
        self.assertEqual(server.worktree_change_snapshot(self.repo), before)
        self.assertFalse(self.output_sink.exists())
        cases = task["execution"]["result"]["manual_cases"]
        index = next(i for i, case in enumerate(cases) if case.get("issue_id") == "current-runtime-acceptance")
        self.assertTrue(cases[index]["required"])
        self.assertFalse(task["verification"]["checks"][index])
        review.assert_called_once()

    def test_same_name_and_id_business_failure_is_not_exempted_or_hidden_by_resolution(self):
        task_id = self.seed_completed_recheck(extra_failure=True)
        original = copy.deepcopy(server.TASKS[task_id]["execution"]["result"])

        with self.prohibit_models() as review:
            self.assertFalse(server.resume_rechecked_verification(task_id))

        task = server.get_task_copy(task_id)
        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["result"], original)
        self.assert_unapproved(task)
        issues = task["execution"]["recovery"]["issues"]
        identities = [item["id"] for item in issues]
        self.assertEqual(len(identities), len(set(identities)), "A true failure must replace its stale resolved label")
        self.assertEqual(task["execution"]["recovery"]["status"], "actionable")
        self.assertTrue(any(item["status"] == "actionable" for item in issues))
        review.assert_not_called()

    def test_changed_own_log_or_head_cannot_reuse_old_resolution(self):
        for change in ("owned_log", "head"):
            with self.subTest(change=change):
                task_id = self.seed_completed_recheck()
                original = copy.deepcopy(server.TASKS[task_id]["execution"]["result"])
                if change == "owned_log":
                    self.write(self.own_log, self.log_text("CurrentExperiment owned log", invalid=True))
                    server.TASKS[task_id]["execution"]["taskChangedFileFingerprints"] = server.worktree_change_snapshot(self.repo)
                else:
                    controller.run(["git", "commit", "--allow-empty", "-m", "new unrelated HEAD"], self.repo)

                with self.prohibit_models() as review:
                    self.assertFalse(server.resume_rechecked_verification(task_id))

                task = server.get_task_copy(task_id)
                self.assertEqual(task["stage"], "execute")
                self.assertEqual(task["execution"]["result"], original)
                self.assert_unapproved(task)
                review.assert_not_called()

    def test_transport_failure_reuses_current_complete_evidence_and_preserves_both_histories(self):
        task_id = self.seed_transport_error_after_completed_recheck()
        before = copy.deepcopy(server.TASKS[task_id])
        original_error = before["execution"]["blockerRecheck"]
        original_complete = before["execution"]["blockerRecheckHistory"][-1]
        original_result = before["execution"]["result"]
        before_files = server.worktree_change_snapshot(self.repo)

        with self.prohibit_models() as review:
            server.execution_job(task_id, "")

        task = server.get_task_copy(task_id)
        execution = task["execution"]
        self.assertEqual(task["stage"], "verify")
        self.assertEqual(execution["status"], "complete")
        self.assertEqual(len(execution["baselineLogAssessment"]["checks"]), 2)
        self.assert_failed_unchanged(task, original_result["verification"][-2:])
        self.assert_unapproved(task)
        self.assertEqual(server.worktree_change_snapshot(self.repo), before_files)
        self.assertFalse(self.output_sink.exists())
        history = execution["blockerRecheckHistory"]
        self.assertIn(original_error, history, "Transport failure remains a separate historical incident")
        self.assertIn(original_complete, history, "Earlier successful observation retains its original evidence")
        self.assertEqual(execution["recoveryHistory"][-1]["result"], original_result)
        self.assertEqual(execution["result"]["manual_cases"][:len(original_result["manual_cases"])],
                         original_result["manual_cases"])
        self.assertTrue(any(case.get("issue_id") == "current-runtime-acceptance"
                            for case in execution["result"]["manual_cases"]))
        self.assertFalse(any(task["verification"]["checks"]))
        review.assert_called_once()

    def test_new_user_failure_feedback_does_not_reuse_complete_history(self):
        task_id = self.seed_transport_error_after_completed_recheck()

        task = self.assert_fresh_recheck_required(task_id, "修复后仍然卡住，今天又复现了")

        self.assertEqual(task["execution"]["blockerRecheck"]["result"]["can_continue"], False)

    def test_new_failure_report_arriving_during_scan_cannot_be_overwritten_by_old_snapshot(self):
        task_id = self.seed_transport_error_after_completed_recheck()
        before = copy.deepcopy(server.TASKS[task_id])
        original_scanner_gate = server.blocking_verification_checks
        reported = False
        note = "修复后仍发生真实运行失败"

        def scan_then_report(task, result, round_paths=()):
            nonlocal reported
            blocking = original_scanner_gate(task, result, round_paths)
            if not reported:
                reported = True
                with server.mutate_task(task_id) as live:
                    server.blocker_recovery.record_user_input(live, source="execution", note=note)
            return blocking

        with self.prohibit_models() as review, \
                mock.patch.object(server, "blocking_verification_checks", side_effect=scan_then_report):
            with self.assertRaises(server.WorkflowError):
                server.recheck_execution_blockers(task_id, "")

        task = server.get_task_copy(task_id)
        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["blockerRecheck"], before["execution"]["blockerRecheck"])
        self.assertEqual(task["execution"]["blockerRecheckHistory"], before["execution"]["blockerRecheckHistory"])
        self.assertEqual(task["execution"]["result"], before["execution"]["result"])
        self.assertTrue(any(item.get("note") == note for item in task["userInputHistory"]))
        self.assert_unapproved(task)
        review.assert_not_called()

    def test_new_failed_result_during_delivery_gate_prevents_recovery_commit(self):
        task_id = self.seed_transport_error_after_completed_recheck()
        before = copy.deepcopy(server.TASKS[task_id])
        original_gate = server.execution_completion_blockers
        failure = {
            "check_id": "runtime.newly-observed", "check": "Current device regression",
            "scope": "current feature", "command": "", "status": "failed",
            "evidence": "New user device run observed the flow stop", "result": "Flow did not continue",
        }

        def check_then_report(task, result, snapshot, paths):
            blockers = original_gate(task, result, snapshot, paths)
            with server.mutate_task(task_id) as live:
                live["execution"]["result"]["verification"].append(copy.deepcopy(failure))
                server.blocker_recovery.record_user_input(live, source="execution", note="复测仍失败，已记录新的失败结果")
            return blockers

        with self.prohibit_models() as review, \
                mock.patch.object(server, "execution_completion_blockers", side_effect=check_then_report):
            with self.assertRaises(server.WorkflowError):
                server.execution_job(task_id, "")

        task = server.get_task_copy(task_id)
        self.assertEqual(task["stage"], "execute")
        self.assert_unapproved(task)
        self.assert_failed_unchanged(task, before["execution"]["result"]["verification"][-2:] + [failure])
        self.assertNotIn("recoveryHistory", task["execution"])
        self.assertIn(before["execution"]["blockerRecheck"], task["execution"]["blockerRecheckHistory"])
        self.assertTrue(any(item.get("note") == "复测仍失败，已记录新的失败结果" for item in task["userInputHistory"]))
        review.assert_not_called()

    def test_new_failure_during_review_cannot_be_covered_by_a_passing_review_response(self):
        task_id = self.seed_transport_error_after_completed_recheck()
        before = copy.deepcopy(server.TASKS[task_id])
        failure = {
            "check_id": "runtime.newly-observed", "check": "Current device regression",
            "scope": "current feature", "command": "", "status": "failed",
            "evidence": "A new current device run failed during independent Review", "result": "Flow stopped again",
        }

        def review_then_report(*_args, **_kwargs):
            with server.mutate_task(task_id) as live:
                live["execution"]["result"]["verification"].append(copy.deepcopy(failure))
                server.blocker_recovery.record_user_input(live, source="execution", note="Review 期间复测仍然失败")
            return {"verdict": "pass", "findings": []}

        with self.prohibit_models() as review:
            review.side_effect = review_then_report
            with self.assertRaises(server.WorkflowError):
                server.execution_job(task_id, "")

        task = server.get_task_copy(task_id)
        self.assertEqual(task["stage"], "execute")
        self.assertNotEqual(task["execution"]["status"], "complete")
        self.assert_unapproved(task)
        self.assert_failed_unchanged(task, before["execution"]["result"]["verification"][-2:] + [failure])
        self.assertEqual(task["execution"]["recoveryHistory"][-1]["result"], before["execution"]["result"])
        self.assertIn(before["execution"]["blockerRecheck"], task["execution"]["blockerRecheckHistory"])
        self.assertTrue(any(item.get("note") == "Review 期间复测仍然失败" for item in task["userInputHistory"]))
        review.assert_called_once()

    def test_new_same_id_business_failure_after_complete_history_requires_new_recheck(self):
        task_id = self.seed_transport_error_after_completed_recheck()
        result = server.TASKS[task_id]["execution"]["result"]
        result["verification"].append({
            **copy.deepcopy(result["verification"][-1]), "scope": "current task runtime",
            "command": "python3 Tools/verify_current_feature.py",
            "evidence": "exit 1: current runtime behavior is incorrect",
            "result": "New task-owned failure observed after the earlier completed recheck",
        })

        task = self.assert_fresh_recheck_required(task_id)

        self.assertTrue(any(item.get("scope") == "current task runtime" and item["status"] == "failed"
                            for item in task["execution"]["result"]["verification"]))

    def test_changed_basis_does_not_reuse_complete_history_after_transport_failure(self):
        for change in ("owned_log", "head", "plan"):
            with self.subTest(change=change):
                task_id = self.seed_transport_error_after_completed_recheck()
                if change == "owned_log":
                    self.write(self.own_log, self.log_text("CurrentExperiment owned log", invalid=True))
                    server.TASKS[task_id]["execution"]["taskChangedFileFingerprints"] = server.worktree_change_snapshot(self.repo)
                elif change == "head":
                    controller.run(["git", "commit", "--allow-empty", "-m", "changed baseline HEAD"], self.repo)
                else:
                    self.write("plan.md", "# Plan\n## Acceptance\nVerify the updated behavior on a device.\n")

                self.assert_fresh_recheck_required(task_id)

    def test_consumed_complete_history_cannot_authorize_a_second_recovery(self):
        task_id = self.seed_transport_error_after_completed_recheck()
        server.TASKS[task_id]["execution"]["blockerRecheckHistory"][-1]["consumedAt"] = "2026-10-28T11:21:30+08:00"

        self.assert_fresh_recheck_required(task_id)

    def test_unresolved_or_unevidenced_recent_history_cannot_restore_older_resolved_history(self):
        for change in ("open", "actionable", "missing_evidence"):
            with self.subTest(change=change):
                task_id = self.seed_transport_error_after_completed_recheck()
                history = server.TASKS[task_id]["execution"]["blockerRecheckHistory"]
                history.append(copy.deepcopy(history[-1]))
                latest = history[-1]["result"]
                if change == "missing_evidence":
                    latest["checks"][0]["evidence"] = []
                else:
                    latest["checks"][0]["status"] = change
                    latest["can_continue"] = False

                self.assert_fresh_recheck_required(task_id)


if __name__ == "__main__":
    unittest.main()
