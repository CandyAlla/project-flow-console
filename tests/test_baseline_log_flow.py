from __future__ import annotations

import copy
import textwrap
import unittest
from unittest import mock

import test_controller as controller


server = controller.server


class BaselineLogFlowTests(unittest.TestCase):
    """Exercise the real scope assessment through execution and approval gates.

    The committed fixture scanner is read-only and deterministic. Git ownership,
    file snapshots, command parsing and scanner subprocesses are not mocked;
    only the model and review transports are replaced.
    """

    setUp = controller.ControllerTests.setUp
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task
    quick_result = controller.ControllerTests.quick_result

    old_log = "Doc/logs/2026-10/20261001-100000-other-task-11111111.md"
    own_log = "Doc/logs/2026-10/20261027-100000-current-task-22222222.md"
    code_path = "Assets/Feature.cs"
    scanner_path = "Tools/Docs/search_maintenance_logs.py"

    def write(self, relative, content):
        destination = self.repo / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content, encoding="utf-8")

    @staticmethod
    def log_text(title, *, invalid=False):
        return (
            "---\ncreated: 2026-10-01T10:00:00+08:00\n"
            f"updated: {'invalid' if invalid else '2026-10-27T10:00:00+08:00'}\n"
            "owner: fixture\ntype: feature\nmodules: [ads]\n"
            "platforms: [ios]\nkeys: [EXPERIMENT]\nstate: pending_verification\n"
            f"---\n# {title}\n"
        )

    def seed_log_baseline(self):
        # No external Pawdoku checkout or installed tool is required. The
        # scanner reports metadata errors from actual files, including an own
        # record made invalid by a negative test.
        scanner = textwrap.dedent('''\
            import argparse
            import json
            from pathlib import Path
            import sys

            parser = argparse.ArgumentParser()
            parser.add_argument('--repo-root', required=True)
            parser.add_argument('--format')
            parser.add_argument('--scope', default='all')
            parser.add_argument('--query', default='')
            args = parser.parse_args()
            root = Path(args.repo_root).resolve()
            records, errors = [], []
            for path in sorted((root / 'Doc/logs').rglob('*.md')):
                raw = path.read_text(encoding='utf-8')
                relative = path.relative_to(root).as_posix()
                if 'updated: invalid' in raw:
                    errors.append(relative + ': updated 不是带时区的 ISO 时间')
                if all(term in raw for term in args.query.split()):
                    records.append({'source': 'task', 'path': relative, 'text': raw})
            print(json.dumps({'repo_root': str(root), 'complete': not errors,
                              'errors': errors, 'results': records}))
            sys.exit(1 if errors else 0)
        ''')
        self.write(self.scanner_path, scanner)
        self.write(self.old_log, self.log_text("Historical unrelated task", invalid=True))
        controller.run(["git", "add", self.scanner_path, self.old_log], self.repo)
        controller.run(["git", "commit", "--allow-empty", "-m", "existing metadata baseline"], self.repo)

        task_id = self.seed_execution_task()
        self.write("plan.md", "# Approved implementation plan\n\n"
                   "## Scope\nImplement the current advertising experiment.\n\n"
                   "## Acceptance\nVerify the approved advertising behavior on a device.\n")
        self.write(self.own_log, self.log_text("CurrentExperiment owned log"))
        self.write(self.code_path, "class Feature { public bool Enabled => true; }\n")
        task = server.TASKS[task_id]
        task["plan"]["markdown"] = (self.repo / "plan.md").read_text(encoding="utf-8")
        task["plan"]["result"] = {
            "delivery_kind": "implementation", "scope": ["Implement the current advertising experiment"],
            "acceptance": ["Check the experiment behavior on a device"],
        }
        task["execution"].update({
            "taskChangedFiles": [self.code_path, self.own_log],
            "taskChangedFileFingerprints": server.worktree_change_snapshot(self.repo),
            "taskMixedChangedFiles": [],
        })
        return task_id

    def failed_log_result(self):
        result = self.quick_result()
        result["changed_files"] = [self.code_path, self.own_log]
        result["verification"].append({
            "check_id": "experiment.maintenance-log-search", "check": "任务日志检索",
            "scope": "Doc/logs 全库扫描",
            "command": "python3 -B Tools/Docs/search_maintenance_logs.py --query CurrentExperiment",
            "evidence": "exit 1: historical metadata errors; own record found",
            "status": "failed", "result": "Own log searchable, full scan incomplete", "supersedes": [],
        })
        return result

    def execute(self, task_id, mode="standard", payload=None):
        payload = copy.deepcopy(payload or self.failed_log_result())
        with mock.patch.object(server, "run_implementation", return_value=(payload, None)), \
                mock.patch.object(server, "run_app_server_structured", return_value=(payload, "fixture-thread")), \
                mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}) as review, \
                mock.patch.object(server, "run_codex_structured", side_effect=AssertionError("Unexpected real model route")):
            (server.quick_execution_job if mode == "fast" else server.execution_job)(task_id, "")
        return server.get_task_copy(task_id), review

    def assert_failed_log_preserved(self, task):
        failed = [item for item in task["execution"]["result"]["verification"] if item["status"] == "failed"]
        self.assertTrue(any(item.get("check_id") == "experiment.maintenance-log-search" for item in failed))

    def test_unchanged_unrelated_baseline_reaches_manual_verification_without_approval(self):
        for mode in ("standard", "fast"):
            with self.subTest(mode=mode):
                task_id = self.seed_log_baseline()
                before = server.worktree_change_snapshot(self.repo)

                task, review = self.execute(task_id, mode)

                self.assertEqual(task["stage"], "verify")
                self.assertEqual(task["execution"]["status"], "complete")
                self.assertEqual(task["execution"]["completionBlockers"], [])
                self.assertFalse(task["verification"]["approved"])
                self.assertFalse(task["git"]["committed"])
                self.assertFalse(server.manual_verification_checks_pass(task, []))
                self.assert_failed_log_preserved(task)
                assessment = task["execution"]["baselineLogAssessment"]
                self.assertEqual(assessment["affected_paths"], [self.old_log])
                self.assertEqual(assessment["task_log_paths"], [self.own_log])
                self.assertEqual(server.worktree_change_snapshot(self.repo), before)
                if mode == "standard":
                    review.assert_called_once()
                else:
                    review.assert_not_called()

    def test_manual_approval_uses_same_scope_rule_and_still_requires_all_required_cases(self):
        task_id = self.seed_log_baseline()
        task, _ = self.execute(task_id)
        self.assertEqual(task["stage"], "verify")

        with self.assertRaisesRegex(server.WorkflowError, "P0 / 必测"):
            server.approve_manual_verification(task_id, [False], "Not tested yet")
        self.assertFalse(server.get_task_copy(task_id)["verification"]["approved"])

        server.approve_manual_verification(task_id, [True], "User ran the required device case")

        task = server.get_task_copy(task_id)
        self.assertTrue(task["verification"]["approved"])
        self.assertEqual(task["stage"], "commit")
        self.assertFalse(task["git"]["committed"])
        self.assert_failed_log_preserved(task)

    def test_later_scope_exclusion_note_does_not_reblock_unrelated_failed_logs(self):
        task_id = self.seed_log_baseline()
        with (self.repo / "plan.md").open("a", encoding="utf-8") as stream:
            stream.write("\n## 验收\n不包含全库历史格式清理；历史日志扫描失败继续保留。\n")
        before = server.worktree_change_snapshot(self.repo)

        task, review = self.execute(task_id)

        self.assertEqual(task["stage"], "verify")
        self.assertEqual(task["execution"]["completionBlockers"], [])
        self.assertIn("baselineLogAssessment", task["execution"])
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        self.assert_failed_log_preserved(task)
        self.assertEqual(server.worktree_change_snapshot(self.repo), before)
        review.assert_called_once()

    def test_latest_user_full_scan_requirement_still_blocks_after_scoped_approval(self):
        task_id = self.seed_log_baseline()
        server.TASKS[task_id]["userInputHistory"] = [{
            "role": "user", "note": "请把全库日志修复纳入当前任务，要求全库扫描完整通过。",
            "time": "2026-11-13T12:00:00+08:00",
        }]

        task, review = self.execute(task_id)

        self.assertEqual(task["execution"]["status"], "needs_attention")
        self.assertIn("自动检查未通过：任务日志检索", task["execution"]["completionBlockers"])
        self.assertNotIn("baselineLogAssessment", task["execution"])
        self.assertFalse(task["verification"]["approved"])
        self.assert_failed_log_preserved(task)
        review.assert_not_called()

    def test_compile_failure_blocks_even_when_log_baseline_is_outside_scope(self):
        task_id = self.seed_log_baseline()
        payload = self.failed_log_result()
        payload["verification"].append({
            "check_id": "unity.compile", "check": "Unity 编译", "scope": "iOS client",
            "command": "Unity -batchmode", "evidence": "CS0103 missing required symbol",
            "status": "failed", "result": "Compilation failed", "supersedes": [],
        })

        task, review = self.execute(task_id, payload=payload)

        self.assertEqual(task["stage"], "execute")
        self.assertEqual(task["execution"]["status"], "needs_attention")
        self.assertIn("自动检查未通过：Unity 编译", task["execution"]["completionBlockers"])
        self.assertNotIn("自动检查未通过：任务日志检索", task["execution"]["completionBlockers"])
        self.assertFalse(task["verification"]["approved"])
        self.assert_failed_log_preserved(task)
        review.assert_not_called()

    def test_existing_blocked_task_resumes_after_scoped_recheck_without_model_reimplementation(self):
        for mode in ("standard", "fast"):
            with self.subTest(mode=mode):
                task_id = self.seed_log_baseline()
                payload = self.failed_log_result()
                payload.update({"outcome": "blocked", "blockers": ["全库日志扫描仍失败"]})
                task = server.TASKS[task_id]
                blockers = payload["blockers"] + ["自动检查未通过：任务日志检索"]
                checks = [
                    {**item, "status": "resolved", "evidence": ["已核实为其他任务未改动的旧日志格式问题"],
                     "next_action": "保留失败记录，另行维护旧日志"}
                    for item in server.blocker_recovery.normalize_blockers(blockers)
                ]
                checks.append({
                    "id": "current-device-verification", "status": "pending_verification",
                    "finding": "业务实现待设备验证", "evidence": ["当前任务实现与静态检查已就绪"],
                    "next_action": "运行批准的设备用例并核对预期行为",
                })
                task["execution"].update({
                    "result": payload, "status": "needs_attention", "phase": "implementation",
                    "flowMode": mode, "recheckBlockers": True, "completionBlockers": blockers,
                    "blockerRecheck": {
                        "status": "complete", "baseline": server.execution_recheck_context(task, server.git_status(self.repo)),
                        "result": {"can_continue": True, "checks": checks, "summary": "基线与当前任务分开核实"},
                    },
                })
                before = server.worktree_change_snapshot(self.repo)

                with mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}), \
                        mock.patch.object(server, "run_codex_structured", side_effect=AssertionError("No new model implementation")), \
                        mock.patch.object(server, "run_implementation", side_effect=AssertionError("No new implementation")), \
                        mock.patch.object(server, "run_app_server_structured", side_effect=AssertionError("No new implementation")):
                    self.assertTrue(server.resume_rechecked_verification(task_id, fast=mode == "fast"))

                task = server.get_task_copy(task_id)
                self.assertEqual(task["stage"], "verify")
                self.assertEqual(task["execution"]["status"], "complete")
                self.assertFalse(task["verification"]["approved"])
                self.assertEqual(server.worktree_change_snapshot(self.repo), before)
                self.assert_failed_log_preserved(task)
                self.assertEqual(task["execution"]["recoveryHistory"][-1]["result"]["outcome"], "blocked")
                self.assertTrue(any(case.get("issue_id") == "current-device-verification"
                                    for case in task["execution"]["result"]["manual_cases"]))

    def test_task_owned_log_error_remains_implementation_blocker(self):
        task_id = self.seed_log_baseline()
        self.write(self.own_log, self.log_text("CurrentExperiment owned log", invalid=True))
        server.TASKS[task_id]["execution"]["taskChangedFileFingerprints"] = server.worktree_change_snapshot(self.repo)

        task, review = self.execute(task_id)

        self.assertEqual(task["execution"]["status"], "needs_attention")
        self.assertIn("自动检查未通过：任务日志检索", task["execution"]["completionBlockers"])
        self.assertNotIn("baselineLogAssessment", task["execution"])
        self.assert_failed_log_preserved(task)
        review.assert_not_called()

    def test_explicit_full_library_log_requirement_cannot_be_exempted(self):
        task_id = self.seed_log_baseline()
        server.TASKS[task_id]["plan"]["result"]["acceptance"] = ["全库日志扫描必须完整通过"]

        task, review = self.execute(task_id)

        self.assertEqual(task["execution"]["status"], "needs_attention")
        self.assertNotIn("baselineLogAssessment", task["execution"])
        self.assert_failed_log_preserved(task)
        review.assert_not_called()

    def test_manual_approval_reobserves_files_and_rejects_obsolete_assessment(self):
        for change in ("baseline_file", "owned_log", "compile_failure"):
            with self.subTest(change=change):
                task_id = self.seed_log_baseline()
                task, _ = self.execute(task_id)
                self.assertIn("baselineLogAssessment", task["execution"])
                if change == "baseline_file":
                    with (self.repo / self.old_log).open("a", encoding="utf-8") as handle:
                        handle.write("External update after baseline assessment\n")
                elif change == "owned_log":
                    self.write(self.own_log, self.log_text("CurrentExperiment owned log", invalid=True))
                else:
                    server.TASKS[task_id]["execution"]["result"]["verification"].append({
                        "check": "Unity 编译", "status": "failed", "result": "CS0103",
                    })

                with self.assertRaisesRegex(server.WorkflowError, "未解决的实施问题或失败检查"):
                    server.approve_manual_verification(task_id, [True], "Cannot override actual new failure")

                self.assertFalse(server.get_task_copy(task_id)["verification"]["approved"])

    def test_context_change_during_scan_cannot_authorize_execution(self):
        task_id = self.seed_log_baseline()
        original = server.baseline_log_checks.classify

        def classify_then_change(task, result, context, **kwargs):
            assessment = original(task, result, context, **kwargs)
            self.assertIsNotNone(assessment)
            self.write(self.code_path, "class ConcurrentRewrite {}\n")
            return assessment

        with mock.patch.object(server.baseline_log_checks, "classify", side_effect=classify_then_change):
            task, review = self.execute(task_id)

        self.assertEqual(task["execution"]["status"], "needs_attention")
        self.assertNotIn("baselineLogAssessment", task["execution"])
        self.assert_failed_log_preserved(task)
        review.assert_not_called()

    def test_get_hides_stale_ignored_log_observation_but_keeps_unrelated_new_receipts(self):
        task_id = self.seed_log_baseline()
        ignored = "Doc/logs/private/hidden.md"
        (self.repo / ".git/info/exclude").write_text("Doc/logs/private/\n")
        self.write(ignored, self.log_text("valid ignored log"))
        current, _ = self.execute(task_id)
        self.assertIn("baselineLogAssessment", current["execution"])
        stored = server.TASKS[task_id]["execution"]
        stored["result"]["verification"].append({"check_id": "other", "status": "passed",
                                                 "check": "Unrelated new receipt", "scope": "unrelated"})
        with mock.patch.object(server.baseline_log_checks, "_report", side_effect=AssertionError("GET ran scanner")):
            def route():
                visible = server.get_task_copy(task_id)
                return next(row["route"] for row in visible["execution"]["checkResults"]["items"]
                            if row.get("check_id") == "experiment.maintenance-log-search")
            self.assertEqual(route(), "notice")
            self.write(ignored, self.log_text("invalid ignored log", invalid=True))
            self.assertEqual(route(), "blocking")
            self.write(ignored, self.log_text("valid ignored log"))
            self.assertEqual(route(), "notice")
            self.write("Doc/logs/private/extra.md", self.log_text("new input"))
            self.assertEqual(route(), "blocking")
            self.assertIn("baselineLogAssessment", stored)
            self.assertFalse(server.TASKS[task_id]["verification"]["approved"])

    def test_task_view_and_review_omit_stale_assessment_without_rescanning_or_mutating_history(self):
        for change in ("source", "plan", "failed_check"):
            with self.subTest(change=change):
                task_id = self.seed_log_baseline()
                task, _ = self.execute(task_id)
                self.assertIn("baselineLogAssessment", task["execution"])
                original_task = copy.deepcopy(server.TASKS[task_id])
                original_file = server.task_file(task_id).read_bytes()

                with mock.patch.object(server.baseline_log_checks, "classify", side_effect=AssertionError("GET must not rerun scanner")), \
                        mock.patch.object(server.baseline_log_checks, "_report", side_effect=AssertionError("View must remain lightweight")):
                    # Repeated reads of unchanged evidence retain the useful
                    # assessment without running the repository-wide scanner.
                    for _ in range(2):
                        current = server.get_task_copy(task_id)
                        self.assertIn("baselineLogAssessment", current["execution"])
                        self.assertTrue(server.baseline_log_review_context(current))
                    self.assertEqual(server.TASKS[task_id], original_task)
                    self.assertEqual(server.task_file(task_id).read_bytes(), original_file)

                    if change == "source":
                        self.write(self.code_path, "class RevisedAfterAssessment {}\n")
                    elif change == "plan":
                        server.TASKS[task_id]["plan"]["markdown"] += "\nNew acceptance condition\n"
                    else:
                        check = next(item for item in server.TASKS[task_id]["execution"]["result"]["verification"]
                                     if item.get("check_id") == "experiment.maintenance-log-search")
                        check["evidence"] = "New failure observation after assessment"
                    changed_task = copy.deepcopy(server.TASKS[task_id])

                    visible = server.get_task_copy(task_id)

                    self.assertNotIn("baselineLogAssessment", visible["execution"])
                    self.assertEqual(server.baseline_log_review_context(visible), "")
                    # Review must also reject a raw task containing the stale
                    # field, even if the caller did not go through GET first.
                    self.assertEqual(server.baseline_log_review_context(changed_task), "")
                    self.assert_failed_log_preserved(visible)
                    self.assertEqual(server.TASKS[task_id], changed_task)
                    self.assertIn("baselineLogAssessment", server.TASKS[task_id]["execution"])
                    self.assertEqual(server.task_file(task_id).read_bytes(), original_file)

    def test_saved_notice_follows_current_file_ownership_without_a_rescan(self):
        task_id = self.seed_log_baseline()
        server.TASKS[task_id].update(acceptanceMode="device_after_commit", acceptancePlatforms=["ios"])
        self.execute(task_id)
        self.write(self.code_path, "class Feature { /* externally committed revision */ }")
        controller.run(["git", "add", "--", self.code_path, self.own_log, "plan.md"], self.repo)
        controller.run(["git", "commit", "-m", "External task commit"], self.repo)
        digest = server.git_status(self.repo)["digest"]
        server.commit_check_recheck.refresh(server.DEVICE_CONTROLLER, task_id, digest)
        server.confirm_manual_commit(task_id, digest)
        original = server.get_task_state_copy(task_id)
        actual = original["execution"]["commitCheckRecheck"]["fingerprints"][self.code_path]
        self.assertNotEqual(actual, original["execution"]["taskChangedFileFingerprints"][self.code_path])

        with mock.patch.object(server.baseline_log_checks, "_report", side_effect=AssertionError("GET ran scanner")):
            for change in ("none", "older_notice", "missing", "malformed", "mixed", "error_now_owned", "checker_now_changed"):
                with self.subTest(change=change):
                    live = server.TASKS[task_id] = copy.deepcopy(original)
                    execution = live["execution"]
                    if change == "older_notice":
                        execution["baselineLogAssessment"].pop("task_code_paths")
                    elif change == "missing":
                        execution["taskChangedFileFingerprints"].pop(self.code_path)
                    elif change == "malformed":
                        execution["taskChangedFileFingerprints"][self.own_log] = "invalid"
                    elif change == "mixed":
                        execution["taskMixedChangedFiles"].append(self.code_path)
                    elif change == "error_now_owned":
                        execution["roundChangedFiles"] = [self.old_log]
                    elif change == "checker_now_changed":
                        execution["result"]["changed_files"].append(self.scanner_path)
                    saved = copy.deepcopy(live)
                    visible = server.get_task_copy(task_id)
                    expects_notice = change in {"none", "older_notice"}
                    self.assertEqual("baselineLogAssessment" in visible["execution"], expects_notice)
                    row = next(item for item in visible["execution"]["checkResults"]["items"]
                               if item["check_id"] == "experiment.maintenance-log-search")
                    self.assertEqual(row["route"], "notice" if expects_notice else "blocking")
                    self.assert_failed_log_preserved(visible)
                    self.assertEqual(visible["execution"]["commitCheckRecheck"], original["execution"]["commitCheckRecheck"])
                    self.assertEqual(live, saved)


if __name__ == "__main__":
    unittest.main()
