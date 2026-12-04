from __future__ import annotations

import base64
import copy
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SERVER_PATH = Path(__file__).resolve().parents[1] / "server.py"
SPEC = importlib.util.spec_from_file_location("post_commit_acceptance_server", SERVER_PATH)
assert SPEC and SPEC.loader
server = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(server)
import device_acceptance
import device_discovery


# A complete 1x1 PNG, like the images written by the device runner.
SCREENSHOT_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)


class PostCommitAcceptanceTests(unittest.TestCase):
    """Exercise real isolated Git writes and persisted workflow state.

    All tasks, repositories, and evidence used here live in a temporary folder;
    no running controller, model, Appium server, or physical phone is contacted.
    """

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="post-commit-acceptance-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.env = mock.patch.dict(os.environ, {
            "GIT_AUTHOR_NAME": "Acceptance Test",
            "GIT_AUTHOR_EMAIL": "acceptance@example.test",
            "GIT_COMMITTER_NAME": "Acceptance Test",
            "GIT_COMMITTER_EMAIL": "acceptance@example.test",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.git("init", "-b", "main")
        (self.repo / "baseline.txt").write_text("baseline\n", encoding="utf-8")
        self.git("add", "baseline.txt")
        self.git("commit", "-m", "baseline")
        self.base_head = self.git("rev-parse", "HEAD").strip()
        patch = mock.patch.object(server, "TASK_ROOT", self.root / "tasks")
        patch.start()
        self.addCleanup(patch.stop)
        runtime_patch = mock.patch.object(server, "RUNTIME_BASE", self.root / "runtime")
        runtime_patch.start()
        self.addCleanup(runtime_patch.stop)
        for mapping in (server.TASKS, server.ACTIVE_THREADS, server.ACTIVE_PROCESSES,
                        server.ACTIVE_APP_TURNS, server.ACTIVE_APP_CLIENTS):
            mapping.clear()
            self.addCleanup(mapping.clear)
        server.CANCEL_REQUESTED.clear()
        self.addCleanup(server.CANCEL_REQUESTED.clear)
        server.CHECKOUT_GIT_OPERATIONS.clear()
        self.addCleanup(server.CHECKOUT_GIT_OPERATIONS.clear)
        self.task_id = "00000000-0000-0000-0000-000000000092"
        # The workflow fixture has no USB/ADB access. Discovery's own tests prove
        # actual device classification; here an explicit verified fixture backs
        # legacy manually entered Android targets and queued rechecks.
        identity_patch = mock.patch.object(device_discovery, "verify_device_kind", return_value={
            "platform": "android", "deviceId": "test-device-001", "deviceKind": "real", "available": True})
        self.identity_check = identity_patch.start()
        self.addCleanup(identity_patch.stop)

    def git(self, *args: str) -> str:
        result = subprocess.run(["git", *args], cwd=self.repo, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        return result.stdout

    def seed(self, mode: str | None = "device_after_commit", *, approved: bool = False) -> dict:
        task = {
            "id": self.task_id, "title": "提交后双端验收", "updatedAt": "", "events": [],
            "stage": "commit", "maxStageIndex": server.STAGE_INDEX["commit"],
            "activeJob": None, "jobState": "idle", "archivedAt": "",
            "sessions": {}, "paths": {},
            "plan": {"approved": True, "status": "ready", "result": {"blocking_issues": []}},
            "worktree": {"path": str(self.repo), "status": "ready", "branch": "main"},
            "execution": {
                "status": "complete", "flowMode": "standard", "phase": "complete",
                "taskChangedFiles": ["feature.txt"], "completionBlockers": [],
                "result": {"outcome": "completed", "summary": "implemented", "blockers": [],
                           "verification": [{"check": "static", "status": "passed", "result": "ok"}],
                           "manual_cases": [{"title": "主流程", "required": True, "steps": ["进入首页"],
                                             "expected": "首页显示", "expected_logs": [], "failure_signals": []}]},
                "review": {"verdict": "pass", "findings": []},
            },
            "verification": {"approved": approved, "checks": [approved], "revision": 1, "note": ""},
            "git": {**server.git_status(self.repo), "committed": False, "commitId": ""},
            "bugfix": {"status": "idle", "history": []},
        }
        if mode is not None:
            task["acceptanceMode"] = mode
        server.TASKS[self.task_id] = task
        return task

    def add_change(self) -> dict:
        (self.repo / "feature.txt").write_text("implemented\n", encoding="utf-8")
        return server.git_status(self.repo)

    def invoke_commit_operation(self, operation: str, digest: str):
        if operation == "stage":
            return server.stage_task(self.task_id, digest, ["feature.txt"])
        if operation == "commit":
            return server.commit_task(self.task_id, "feat: implemented", digest, ["feature.txt"])
        return server.confirm_manual_commit(self.task_id, digest)

    def test_default_and_legacy_tasks_keep_write_gates_but_allow_manual_registration(self) -> None:
        for mode in (None, "manual_before_commit"):
            for operation in ("stage", "commit", "confirm"):
                with self.subTest(mode=mode, operation=operation):
                    self.seed(mode)
                    status = self.add_change()
                    if operation == "confirm":
                        self.invoke_commit_operation(operation, status["digest"])
                        task = server.TASKS[self.task_id]
                        self.assertTrue(task["git"]["committed"])
                        self.assertFalse(task["verification"]["approved"])
                        self.assertEqual(task["stage"], "verify")
                        self.assertEqual(server.task_state(task), "attention")
                    else:
                        with self.assertRaises(server.WorkflowError):
                            self.invoke_commit_operation(operation, status["digest"])
                    self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.base_head)
                    self.assertEqual(self.git("diff", "--cached", "--name-only"), "")

    def test_default_approved_task_still_completes_commit(self) -> None:
        self.seed("manual_before_commit", approved=True)
        status = self.add_change()
        server.commit_task(self.task_id, "feat: approved", status["digest"], ["feature.txt"])
        task = server.get_task_copy(self.task_id)
        self.assertEqual(task["stage"], "bugfix")
        self.assertTrue(task["verification"]["approved"])
        self.assertEqual(server.task_state(task), "done")

    def test_post_commit_stage_preserves_unrelated_files_and_pending_acceptance(self) -> None:
        self.seed()
        self.add_change()
        (self.repo / "unrelated.txt").write_text("preserve\n", encoding="utf-8")
        status = server.git_status(self.repo)
        task = server.stage_task(self.task_id, status["digest"], ["feature.txt"])
        self.assertEqual(self.git("diff", "--cached", "--name-only").splitlines(), ["feature.txt"])
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.base_head)
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])

    def test_post_commit_commit_stays_pending_and_only_commits_owned_selection(self) -> None:
        self.seed()
        self.add_change()
        (self.repo / "unrelated.txt").write_text("preserve\n", encoding="utf-8")
        status = server.git_status(self.repo)
        commit_id = server.commit_task(self.task_id, "feat: device test candidate", status["digest"], ["feature.txt"])
        task = server.get_task_copy(self.task_id)
        self.assertTrue(task["git"]["committed"])
        self.assertEqual(task["git"]["commitId"], commit_id)
        self.assertEqual(task["stage"], "verify")
        self.assertFalse(task["verification"]["approved"])
        self.assertNotEqual(server.task_state(task), "done")
        self.assertIn("验收", server.next_task_action(task))
        self.assertEqual(self.git("show", "--format=", "--name-only", commit_id).splitlines(), ["feature.txt"])
        self.assertEqual((self.repo / "unrelated.txt").read_text(encoding="utf-8"), "preserve\n")

    def test_post_commit_manual_confirmation_records_head_without_approving(self) -> None:
        self.seed()
        self.add_change()
        self.git("add", "feature.txt")
        self.git("commit", "-m", "feat: external commit")
        status = server.git_status(self.repo)
        commit_id = server.confirm_manual_commit(self.task_id, status["digest"])
        task = server.get_task_copy(self.task_id)
        self.assertEqual(commit_id, status["head"])
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), commit_id)
        self.assertEqual(task["stage"], "verify")
        self.assertFalse(task["verification"]["approved"])
        self.assertNotEqual(server.task_state(task), "done")

    def test_new_mode_keeps_digest_validation_for_every_commit_entry(self) -> None:
        for operation in ("stage", "commit", "confirm"):
            with self.subTest(operation=operation):
                self.seed()
                status = self.add_change()
                (self.repo / "feature.txt").write_text("changed after preview\n", encoding="utf-8")
                with self.assertRaisesRegex(server.WorkflowError, "Git 状态已变化"):
                    self.invoke_commit_operation(operation, status["digest"])
                self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.base_head)
                self.assertEqual(self.git("diff", "--cached", "--name-only"), "")

    def test_registration_preserves_incomplete_implementation_and_write_gates(self) -> None:
        changes = (
            {"status": "needs_attention"},
            {"review": {"verdict": "fail"}},
            {"review": {"verdict": "skipped"}, "flowMode": "standard"},
            {"completionBlockers": ["unresolved implementation"]},
        )
        for change in changes:
            for operation in ("stage", "commit", "confirm"):
                with self.subTest(change=change, operation=operation):
                    task = self.seed()
                    task["execution"].update(copy.deepcopy(change))
                    status = self.add_change()
                    before = copy.deepcopy(task["execution"])
                    if operation == "confirm":
                        self.invoke_commit_operation(operation, status["digest"])
                        self.assertTrue(task["git"]["committed"])
                        self.assertFalse(task["verification"]["approved"])
                        self.assertEqual(task["execution"], before)
                    else:
                        with self.assertRaises(server.WorkflowError):
                            self.invoke_commit_operation(operation, status["digest"])
                    self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.base_head)

    def test_fast_self_check_can_commit_but_does_not_accept_device_tests(self) -> None:
        task = self.seed()
        task["execution"].update({"flowMode": "fast", "review": {"verdict": "skipped"}})
        status = self.add_change()
        server.commit_task(self.task_id, "feat: fast candidate", status["digest"], ["feature.txt"])
        self.assertFalse(server.get_task_copy(self.task_id)["verification"]["approved"])

    def test_review_completion_routes_to_the_selected_acceptance_mode(self) -> None:
        for mode, stage in (("manual_before_commit", "verify"), ("device_after_commit", "commit")):
            with self.subTest(mode=mode):
                task = self.seed(mode)
                self.add_change()
                task["stage"] = "execute"
                task["execution"].update({"review": None,
                    "taskChangedFileFingerprints": server.worktree_change_snapshot(self.repo)})
                with mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}), \
                        mock.patch.object(server, "run_implementation") as implementation:
                    server.execution_job(self.task_id, "", retry_review_only=True)
                implementation.assert_not_called()
                result = server.get_task_copy(self.task_id)
                self.assertEqual(result["stage"], stage)
                self.assertEqual(result["execution"]["status"], "complete")
                self.assertFalse(result["verification"]["approved"])

    def test_fast_execution_routes_to_the_selected_acceptance_mode(self) -> None:
        for mode, stage in (("manual_before_commit", "verify"), ("device_after_commit", "commit")):
            with self.subTest(mode=mode):
                task = self.seed(mode)
                task["stage"] = "execute"
                task["execution"]["taskChangedFiles"] = []
                payload = copy.deepcopy(task["execution"]["result"])
                # Each mode implements a fresh owned file. Reusing the first
                # mode's dirty file correctly triggers mixed-ownership gates.
                filename = f"feature-{mode}.cs"
                payload["changed_files"] = [filename]

                def implement(*args, **kwargs):
                    (self.repo / filename).write_text(f"// {mode}\nclass Feature {{}}\n", encoding="utf-8")
                    return copy.deepcopy(payload), "fake-thread"

                with mock.patch.object(server, "execution_prompt", return_value="fixture implementation"), \
                        mock.patch.object(server, "run_app_server_structured", side_effect=implement):
                    server.quick_execution_job(self.task_id, "")
                result = server.get_task_copy(self.task_id)
                self.assertEqual(result["stage"], stage)
                self.assertEqual(result["execution"]["status"], "complete")
                self.assertFalse(result["verification"]["approved"])

    def test_legacy_manual_verification_endpoint_cannot_bypass_device_evidence(self) -> None:
        task = self.seed()
        task["stage"] = "verify"
        task["git"].update({"committed": True, "commitId": self.base_head})
        with self.assertRaises(server.WorkflowError):
            server.approve_manual_verification(self.task_id, [True], "attempt to bypass device suite")
        self.assertFalse(server.get_task_copy(self.task_id)["verification"]["approved"])

    def test_post_commit_feedback_uses_bugfix_instead_of_precommit_acceptance_fix(self) -> None:
        task = self.seed_committed()
        with self.assertRaises(server.WorkflowError):
            server.ensure_flow_action_allowed(task, "execute", acceptance_fix=True)
        server.ensure_flow_action_allowed(task, "bugfix")

    def test_blocker_recheck_recovery_respects_acceptance_mode(self) -> None:
        for mode, expected_stage in (("manual_before_commit", "verify"), ("device_after_commit", "commit")):
            for fast in (False, True):
                with self.subTest(mode=mode, fast=fast):
                    task = self.seed(mode)
                    (self.repo / "feature.cs").write_text("class Feature {}\n", encoding="utf-8")
                    task["stage"] = "execute"
                    execution = task["execution"]
                    execution.update({"status": "needs_attention", "mode": "acceptance_fix", "recheckBlockers": True,
                                      "taskChangedFiles": ["feature.cs"], "completionBlockers": ["旧阻塞"],
                                      "taskChangedFileFingerprints": server.worktree_change_snapshot(self.repo)})
                    issue = server.blocker_recovery.normalize_blockers(["旧阻塞"])[0]
                    issue.update({"status": "pending_verification", "evidence": ["current source confirms integration"],
                                  "next_action": "在设备验证"})
                    execution["blockerRecheck"] = {"status": "complete",
                        "baseline": server.execution_recheck_context(task, server.git_status(self.repo)),
                        "result": {"can_continue": True, "summary": "已按当前版本核实，运行结果待设备验证。",
                                   "checks": [issue]}}
                    with mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": []}):
                        self.assertTrue(server.resume_rechecked_verification(self.task_id, fast=fast))
                    restored = server.get_task_copy(self.task_id)
                    self.assertEqual(restored["stage"], expected_stage)
                    self.assertFalse(restored["verification"]["approved"])

    def test_mode_can_be_selected_per_task_before_commit(self) -> None:
        task = self.seed("manual_before_commit")
        task["stage"] = "verify"
        server.set_acceptance_mode(self.task_id, "device_after_commit")
        updated = server.get_task_copy(self.task_id)
        self.assertEqual(updated["acceptanceMode"], "device_after_commit")
        self.assertEqual(updated["stage"], "commit")
        self.assertFalse(updated["verification"]["approved"])
        server.set_acceptance_mode(self.task_id, "manual_before_commit")
        reverted = server.get_task_copy(self.task_id)
        self.assertEqual(reverted["stage"], "verify")
        self.assertFalse(reverted["verification"]["approved"])

    def test_bugfix_mode_round_trip_returns_to_manual_verification_without_deadlock(self) -> None:
        task = self.seed("manual_before_commit", approved=True)
        task["stage"] = "bugfix"
        task["execution"]["mode"] = "bugfix"
        task["bugfix"]["status"] = "commit"
        automatic = server.set_acceptance_mode(self.task_id, "device_after_commit")
        self.assertEqual(automatic["stage"], "bugfix")
        self.assertEqual(automatic["bugfix"]["status"], "commit")
        self.assertFalse(automatic["verification"]["approved"])
        manual = server.set_acceptance_mode(self.task_id, "manual_before_commit")
        self.assertEqual(manual["stage"], "bugfix")
        self.assertEqual(manual["bugfix"]["status"], "verify")
        self.assertFalse(manual["verification"]["approved"])
        server.ensure_flow_action_allowed(manual, "verification")
        server.approve_manual_verification(self.task_id, [True], "重新完成本轮人工复验")
        verified = server.get_task_copy(self.task_id)
        self.assertTrue(verified["verification"]["approved"])
        self.assertEqual(verified["bugfix"]["status"], "commit")

    def test_mode_change_rejects_committed_running_archived_and_unknown_values(self) -> None:
        mutations = (
            {"git": {"committed": True, "commitId": self.base_head}},
            {"activeJob": "execution"},
            {"archivedAt": "2026-10-28T01:00:00+08:00"},
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                task = self.seed("manual_before_commit")
                task.update(copy.deepcopy(mutation))
                with self.assertRaises(server.WorkflowError):
                    server.set_acceptance_mode(self.task_id, "device_after_commit")
                self.assertEqual(server.get_task_copy(self.task_id)["acceptanceMode"], "manual_before_commit")
        self.seed("manual_before_commit")
        with self.assertRaises(server.WorkflowError):
            server.set_acceptance_mode(self.task_id, "skip_all_checks")

    def seed_committed(self) -> dict:
        task = self.seed()
        task["stage"] = "verify"
        task["git"].update({"committed": True, "commitId": self.base_head})
        task["deviceAcceptance"] = {"status": "waiting_build", "runs": []}
        return task

    def add_run(self, task: dict, platform: str, *, status: str = "passed", case_status: str | None = None,
                evidence: bool = True, finished: bool = True) -> dict:
        run_id = f"{len(task['deviceAcceptance']['runs']) + 1:032x}"
        evidence_path = server.task_dir(self.task_id) / "device-acceptance" / run_id / "screen.png"
        evidence_path.parent.mkdir(parents=True, exist_ok=True)
        evidence_path.write_bytes(SCREENSHOT_PNG)
        run = {
            "id": run_id, "platform": platform, "commitId": task["git"]["commitId"],
            "caseDigest": device_acceptance.case_digest(task), "status": status,
            "startedAt": "2026-10-28T10:00:00+08:00",
            "finishedAt": "2026-10-28T10:01:00+08:00" if finished else "",
            "cases": [{"index": index, "title": case["title"], "required": case.get("required", True),
                       "status": case_status or status, "reason": "observed result", "steps": [],
                       "evidence": [{"type": "screenshot", "path": str(evidence_path), "label": "observed"}] if evidence else []}
                      for index, case in enumerate(task["execution"]["result"]["manual_cases"])],
        }
        task["deviceAcceptance"]["runs"].append(run)
        return run

    def test_both_platforms_required_before_acceptance_is_completed(self) -> None:
        task = self.seed_committed()
        android = self.add_run(task, "android")
        device_acceptance.recompute(server, task)
        self.assertFalse(task["verification"]["approved"])
        self.assertEqual(task["stage"], "verify")
        ios = self.add_run(task, "ios")
        device_acceptance.recompute(server, task)
        self.assertTrue(task["verification"]["approved"])
        self.assertEqual(task["verification"]["runIds"], [android["id"], ios["id"]])
        self.assertEqual(task["stage"], "bugfix")
        self.assertEqual(task["deviceAcceptance"]["status"], "passed")

    def test_task_can_target_ios_only_without_requiring_an_android_run(self) -> None:
        task = self.seed_committed()
        task["acceptancePlatforms"] = ["ios"]
        self.assertEqual(device_acceptance.required_platforms(task), ["ios"])
        self.add_run(task, "ios")
        device_acceptance.recompute(server, task)
        self.assertTrue(task["verification"]["approved"])
        self.assertEqual(len(task["verification"]["runIds"]), 1)

    def test_target_platforms_are_task_local_and_locked_after_commit(self) -> None:
        self.seed()
        result = server.set_acceptance_mode(self.task_id, "device_after_commit", ["ios"])
        self.assertEqual(result["acceptancePlatforms"], ["ios"])
        self.assertEqual(device_acceptance.required_platforms(result), ["ios"])
        server.TASKS[self.task_id]["git"].update({"committed": True, "commitId": self.base_head})
        with self.assertRaises(server.WorkflowError):
            server.set_acceptance_mode(self.task_id, "device_after_commit", ["android", "ios"])
        self.assertEqual(server.get_task_copy(self.task_id)["acceptancePlatforms"], ["ios"])

    def test_empty_or_unsupported_target_platform_lists_are_rejected(self) -> None:
        for platforms in ([], ["windows"], "ios", [True]):
            with self.subTest(platforms=platforms):
                self.seed()
                with self.assertRaises(server.WorkflowError):
                    server.set_acceptance_mode(self.task_id, "device_after_commit", platforms)

    def test_newer_cancelled_attempt_invalidates_old_pass_without_erasing_history(self) -> None:
        task = self.seed_committed()
        self.add_run(task, "android")
        self.add_run(task, "ios")
        device_acceptance.recompute(server, task)
        self.assertTrue(task["verification"]["approved"])
        latest = self.add_run(task, "android", status="cancelled", case_status="passed")
        device_acceptance.recompute(server, task)
        self.assertFalse(task["verification"]["approved"])
        self.assertEqual(len(task["deviceAcceptance"]["runs"]), 3)
        self.assertEqual(device_acceptance.latest_runs(task)["android"]["id"], latest["id"])

    def test_suite_failure_cancellation_and_missing_evidence_never_approve(self) -> None:
        for overall in ("failed", "blocked", "needs_review", "cancelled", "interrupted", "error", "running", "queued"):
            with self.subTest(overall=overall):
                task = self.seed_committed()
                self.add_run(task, "android")
                self.add_run(task, "ios", status=overall, case_status="passed")
                device_acceptance.recompute(server, task)
                self.assertFalse(task["verification"]["approved"])
        for kwargs in ({"evidence": False}, {"finished": False}, {"case_status": "pending"}):
            with self.subTest(kwargs=kwargs):
                task = self.seed_committed()
                self.add_run(task, "android")
                self.add_run(task, "ios", **kwargs)
                device_acceptance.recompute(server, task)
                self.assertFalse(task["verification"]["approved"])

    def test_changed_commit_or_case_definition_invalidates_old_results(self) -> None:
        for changed in ("commit", "case"):
            with self.subTest(changed=changed):
                task = self.seed_committed()
                self.add_run(task, "android")
                self.add_run(task, "ios")
                device_acceptance.recompute(server, task)
                self.assertTrue(task["verification"]["approved"])
                if changed == "commit":
                    task["git"]["commitId"] = "f" * 40
                else:
                    task["execution"]["result"]["manual_cases"][0]["expected"] = "changed acceptance criterion"
                device_acceptance.recompute(server, task)
                self.assertFalse(task["verification"]["approved"])
                self.assertEqual(device_acceptance.latest_runs(task), {})
                self.assertEqual(len(task["deviceAcceptance"]["runs"]), 2)

    def test_required_case_scope_and_all_optional_fallback_are_preserved(self) -> None:
        task = self.seed_committed()
        task["execution"]["result"]["manual_cases"].append({
            "title": "补充回归", "required": False, "steps": ["optional"], "expected": "optional result",
        })
        for platform in ("android", "ios"):
            run = self.add_run(task, platform)
            run["cases"][1]["status"] = "blocked"
        device_acceptance.recompute(server, task)
        self.assertTrue(task["verification"]["approved"])
        self.assertEqual(task["verification"]["checks"], [True, False])
        for case in task["execution"]["result"]["manual_cases"]:
            case["required"] = False
        for platform in ("android", "ios"):
            run = self.add_run(task, platform)
            run["cases"][1]["status"] = "blocked"
        device_acceptance.recompute(server, task)
        self.assertFalse(task["verification"]["approved"])

    def test_exception_review_preserves_original_automatic_result_and_evidence(self) -> None:
        task = self.seed_committed()
        self.add_run(task, "android")
        ios = self.add_run(task, "ios", status="failed")
        evidence_before = copy.deepcopy(ios["cases"][0]["evidence"])
        result = device_acceptance.review(server, self.task_id, {
            "runId": ios["id"], "caseIndex": 0, "decision": "passed",
            "note": "实际复核首页显示正确，截图中标题和操作入口均可见。",
        })
        reviewed = result["deviceAcceptance"]["runs"][-1]["cases"][0]
        self.assertEqual(reviewed["status"], "passed")
        self.assertEqual(reviewed["automaticStatus"], "failed")
        self.assertEqual([{key: item[key] for key in ("type", "path", "label")} for item in reviewed["evidence"]], evidence_before)
        self.assertEqual(reviewed["review"]["decision"], "passed")
        self.assertTrue(result["verification"]["approved"])

    def test_reviewing_an_optional_case_after_approval_updates_the_case_and_its_issue(self) -> None:
        task = self.seed_committed()
        task["acceptancePlatforms"] = ["ios"]
        result = task["execution"]["result"]
        result["manual_cases"].append({"title": "补充观察", "required": False, "issue_id": "optional"})
        result["issues"] = [{"id": "optional", "status": "pending_verification"}]
        run = self.add_run(task, "ios")
        run["cases"][1]["status"] = "needs_review"
        device_acceptance.recompute(server, task)
        self.assertTrue(task["verification"]["approved"])
        self.assertEqual(task["verification"]["checks"], [True, False])
        approved_at = task["verification"]["approvedAt"]
        task["stage"] = "knowledge"
        with mock.patch.object(server, "now_iso", return_value="2027-01-02T00:00:00+08:00"):
            reviewed = device_acceptance.review(server, self.task_id, {
                "runId": run["id"], "caseIndex": 1, "decision": "passed", "note": "截图已确认补充预期",
            })
        self.assertEqual(reviewed["verification"]["checks"], [True, True])
        self.assertEqual(reviewed["execution"]["result"]["issues"][0]["status"], "resolved")
        self.assertEqual(reviewed["stage"], "knowledge")
        self.assertEqual(reviewed["verification"]["approvedAt"], approved_at)
        self.assertEqual(reviewed["verification"]["runIds"], [run["id"]])

    def test_review_pass_requires_a_readable_screenshot_from_this_case_and_run(self) -> None:
        task = self.seed_committed()
        older = self.add_run(task, "ios")
        run = self.add_run(task, "ios", status="failed")
        entry = run["cases"][0]["evidence"][0]
        screen = Path(entry["path"])
        root = screen.parent
        outside = Path(older["cases"][0]["evidence"][0]["path"])
        wrong_case = root / "case-002" / "observation-000.png"
        wrong_case.parent.mkdir()
        wrong_case.write_bytes(screen.read_bytes())
        (root / "link.png").symlink_to(outside)
        (root / "screen.log").write_bytes(screen.read_bytes())
        (root / "fake.png").write_text("connection lost", encoding="utf-8")
        (root / "truncated.png").write_bytes(screen.read_bytes()[:24])
        unreadable = root / "unreadable.png"
        unreadable.write_bytes(screen.read_bytes())
        screen.unlink()
        payload = {"runId": run["id"], "caseIndex": 0, "decision": "passed", "note": "已核对界面"}
        for path in (str(screen), str(outside), f"../{older['id']}/screen.png", "link.png",
                     "case-002/observation-000.png", "screen.log", "fake.png", "truncated.png", "", None, ["screen.png"]):
            with self.subTest(path=path):
                entry["path"] = path
                before = server.get_task_state_copy(self.task_id)
                with self.assertRaises(server.WorkflowError):
                    device_acceptance.review(server, self.task_id, payload)
                self.assertEqual(server.get_task_state_copy(self.task_id), before)

        entry["path"] = str(unreadable)
        before = server.get_task_state_copy(self.task_id)
        open_path = Path.open

        def deny_screenshot_read(path, *args, **kwargs):
            if path == unreadable.resolve():
                raise PermissionError("fixture denies screenshot access")
            return open_path(path, *args, **kwargs)

        with mock.patch.object(Path, "open", deny_screenshot_read), self.assertRaises(server.WorkflowError):
            device_acceptance.review(server, self.task_id, payload)
        self.assertEqual(server.get_task_state_copy(self.task_id), before)

        entry["path"] = str(screen)
        result = device_acceptance.review(server, self.task_id, {**payload, "decision": "failed", "note": "未能复核到预期画面"})
        self.assertEqual(result["deviceAcceptance"]["runs"][-1]["cases"][0]["review"]["decision"], "failed")
        self.assertFalse(result["verification"]["approved"])

    def test_review_accepts_relative_screenshot_for_selected_case_suite_index(self) -> None:
        task = self.seed_committed()
        cases = task["execution"]["result"]["manual_cases"]
        cases.append({**cases[0], "title": "第二条用例"})
        run = self.add_run(task, "ios", status="failed")
        run.update({"selectedCaseIndexes": [1], "caseScope": "subset"})
        row = run["cases"][1]
        row["suiteIndex"] = 0
        entry = row["evidence"][0]
        screen = Path(entry["path"])
        relative = "case-001/observation-000.png"
        (screen.parent / relative).parent.mkdir()
        screen.rename(screen.parent / relative)
        row["evidence"] = [{**entry, "path": ["invalid"]}, {**entry, "path": "missing.png"}, {**entry, "path": relative}]
        result = device_acceptance.review(server, self.task_id, {
            "runId": run["id"], "caseIndex": 1, "decision": "passed", "note": "本轮截图显示第二条用例的预期画面",
        })
        self.assertEqual(result["deviceAcceptance"]["runs"][-1]["cases"][1]["status"], "passed")
        self.assertFalse(result["verification"]["approved"])

    def test_review_rejects_older_cancelled_and_stale_case_runs(self) -> None:
        for invalid in ("older", "cancelled", "changed_case", "changed_commit"):
            with self.subTest(invalid=invalid):
                task = self.seed_committed()
                run = self.add_run(task, "ios", status="failed")
                if invalid == "older":
                    self.add_run(task, "ios", status="failed")
                elif invalid == "cancelled":
                    run["status"] = "cancelled"
                elif invalid == "changed_case":
                    task["execution"]["result"]["manual_cases"][0]["expected"] = "new expected value"
                else:
                    task["git"]["commitId"] = "f" * 40
                with self.assertRaises(server.WorkflowError):
                    device_acceptance.review(server, self.task_id, {
                        "runId": run["id"], "caseIndex": 0, "decision": "passed", "note": "cannot reuse old evidence",
                    })
                self.assertFalse(server.get_task_copy(self.task_id)["verification"]["approved"])

    def test_review_requires_note_observation_and_exception_state(self) -> None:
        for invalid in ("empty_note", "no_evidence", "already_passed", "bool_index"):
            with self.subTest(invalid=invalid):
                task = self.seed_committed()
                run = self.add_run(task, "ios", status="failed")
                payload = {"runId": run["id"], "caseIndex": 0, "decision": "passed", "note": "observed screen"}
                if invalid == "empty_note":
                    payload["note"] = "  "
                elif invalid == "no_evidence":
                    run["cases"][0]["evidence"] = []
                elif invalid == "already_passed":
                    run["cases"][0]["status"] = "passed"
                else:
                    payload["caseIndex"] = True
                with self.assertRaises(server.WorkflowError):
                    device_acceptance.review(server, self.task_id, payload)
                self.assertFalse(server.get_task_copy(self.task_id)["verification"]["approved"])

    def test_new_commit_keeps_old_run_history_but_requires_new_package_tests(self) -> None:
        task = self.seed_committed()
        self.add_run(task, "android")
        self.add_run(task, "ios")
        device_acceptance.recompute(server, task)
        old_runs = copy.deepcopy(task["deviceAcceptance"]["runs"])
        task["git"]["commitId"] = "f" * 40
        device_acceptance.after_commit(task, server.now_iso())
        self.assertFalse(task["verification"]["approved"])
        self.assertEqual(task["stage"], "verify")
        self.assertEqual(task["deviceAcceptance"]["runs"], old_runs)
        self.assertEqual(task["deviceAcceptance"]["status"], "waiting_build")

    def test_bugfix_cycle_finishes_after_new_package_acceptance_not_after_commit(self) -> None:
        task = self.seed()
        task["stage"] = "bugfix"
        task["execution"]["mode"] = "bugfix"
        task["bugfix"]["status"] = "commit"
        status = self.add_change()
        commit_id = server.commit_task(self.task_id, "fix: device finding", status["digest"], ["feature.txt"])
        task = server.TASKS[self.task_id]
        self.assertEqual(task["stage"], "verify")
        self.assertNotEqual(task["bugfix"]["status"], "complete")
        self.assertFalse(task["verification"]["approved"])
        self.add_run(task, "android")
        self.add_run(task, "ios")
        device_acceptance.recompute(server, task)
        self.assertEqual(task["bugfix"]["status"], "complete")
        self.assertEqual(task["bugfix"]["resultCommit"], commit_id)
        self.assertTrue(task["verification"]["approved"])

    def test_service_recovery_does_not_turn_an_interrupted_run_into_acceptance(self) -> None:
        task = self.seed_committed()
        self.add_run(task, "android")
        run = self.add_run(task, "ios", status="running", case_status="passed", finished=False)
        device_acceptance.recover(task, server.now_iso())
        self.assertEqual(run["status"], "interrupted")
        device_acceptance.recompute(server, task)
        self.assertFalse(task["verification"]["approved"])

    def test_evidence_download_is_scoped_to_the_named_task_and_run(self) -> None:
        task = self.seed_committed()
        run = self.add_run(task, "ios")
        expected = Path(run["cases"][0]["evidence"][0]["path"])
        self.assertEqual(device_acceptance.artifact_path(server, self.task_id, run["id"], "screen.png"), expected.resolve())
        outside = server.task_dir(self.task_id) / "device-acceptance" / "outside.png"
        outside.write_bytes(b"private")
        for run_id, name in ((run["id"], "../outside.png"), ("unrelated-run", "screen.png"),
                             (run["id"], str(outside))):
            with self.subTest(run=run_id, name=name), self.assertRaises(server.WorkflowError):
                device_acceptance.artifact_path(server, self.task_id, run_id, name)

    def test_runner_log_files_are_viewable_as_scoped_evidence(self) -> None:
        task = self.seed_committed()
        run = self.add_run(task, "ios")
        path = server.task_dir(self.task_id) / "device-acceptance" / run["id"] / "case-001" / "device.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("[Fixture] expected screen appeared\n", encoding="utf-8")
        run["cases"][0]["evidence"].append({"type": "log", "path": str(path), "label": "Device logs"})
        result = server.get_task_copy(self.task_id)
        log = result["deviceAcceptance"]["runs"][0]["cases"][0]["evidence"][-1]
        self.assertTrue(log["url"].endswith("/case-001/device.log"))
        self.assertEqual(device_acceptance.artifact_path(server, self.task_id, run["id"], "case-001/device.log"), path.resolve())

    def start_payload(self, platform: str = "android") -> dict:
        return {"platform": platform, "deviceId": "test-device-001", "appId": "com.example.fixture",
                "packageVersion": "1.0.0 (1)", "buildUrl": "https://fir.example.test/game?release_id=abc123",
                "appiumUrl": "http://127.0.0.1:4723", "commitId": self.base_head,
                "installedBuildConfirmed": True}

    def test_start_requires_current_commit_installed_build_and_safe_connection(self) -> None:
        invalid_payloads = (
            {"commitId": "f" * 40}, {"installedBuildConfirmed": False}, {"platform": "desktop"},
            {"deviceId": ""}, {"appId": ""}, {"packageVersion": ""}, {"buildUrl": "javascript:alert(1)"},
            {"buildUrl": "http://["},
            {"buildUrl": "https://user:secret@jenkins.example.test/job/1"},
            {"appiumUrl": "http://remote.example.test:4723"},
        )
        for invalid in invalid_payloads:
            with self.subTest(invalid=invalid):
                task = self.seed_committed()
                with mock.patch.object(server, "launch_job") as launch:
                    with self.assertRaises(server.WorkflowError):
                        server.start_device_acceptance(self.task_id, {**self.start_payload(), **invalid})
                launch.assert_not_called()
                self.assertEqual(task["deviceAcceptance"]["runs"], [])
                self.assertFalse(task["verification"]["approved"])

    def test_start_rejects_a_platform_not_selected_for_this_task(self) -> None:
        task = self.seed_committed()
        task["acceptancePlatforms"] = ["ios"]
        with mock.patch.object(server, "launch_job") as launch:
            with self.assertRaises(server.WorkflowError):
                server.start_device_acceptance(self.task_id, self.start_payload("android"))
        launch.assert_not_called()

    def test_start_and_injected_suite_run_complete_only_after_both_platforms(self) -> None:
        self.seed_committed()

        def suite(config, cases, evidence_dir, decide, emit, cancelled):
            screen = Path(evidence_dir) / "observed.png"
            screen.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
            row = {"index": 0, "title": cases[0]["title"], "required": True, "status": "running",
                   "reason": "running", "steps": [{"action": "tap", "result": "executed"}],
                   "evidence": [{"type": "screenshot", "path": str(screen), "label": "screen"}]}
            emit({"case": row})
            self.assertEqual(server.TASKS[self.task_id]["deviceAcceptance"]["runs"][-1]["cases"][0]["status"], "running")
            row["status"] = "passed"
            return {"status": "passed", "cases": [row], "reason": "observed expected screen", "cleanup_error": ""}

        import device_automation
        import device_model
        with mock.patch.object(device_model, "Decider", return_value=mock.Mock()), \
                mock.patch.object(device_automation, "run_suite", side_effect=suite):
            for platform in ("android", "ios"):
                with self.subTest(platform=platform), mock.patch.object(server, "launch_job") as launch:
                    result = server.start_device_acceptance(self.task_id, self.start_payload(platform))
                    self.assertFalse(result["verification"]["approved"])
                    self.assertEqual(result["deviceAcceptance"]["runs"][-1]["status"], "queued")
                    self.assertEqual(launch.call_args.args[1], "deviceAcceptance")
                    launch.call_args.args[2]()
                    current = server.get_task_copy(self.task_id)
                    self.assertEqual(current["verification"]["approved"], platform == "ios")
                    self.assertEqual(current["deviceAcceptance"]["runs"][-1]["status"], "passed")
                    self.assertTrue(current["deviceAcceptance"]["runs"][-1]["finishedAt"])
        self.assertEqual(len(server.TASKS[self.task_id]["deviceAcceptance"]["runs"]), 2)

    def test_worker_error_cancel_or_cleanup_failure_cannot_close_acceptance(self) -> None:
        import device_automation
        import device_model
        for failure in ("exception", "cancel", "cleanup"):
            with self.subTest(failure=failure):
                task = self.seed_committed()
                self.add_run(task, "android")
                ios = self.add_run(task, "ios", status="queued", case_status="pending", finished=False)

                def suite(*args):
                    if failure == "exception":
                        raise RuntimeError("device disconnected")
                    row = copy.deepcopy(ios["cases"][0])
                    row["status"] = "passed"
                    if failure == "cancel":
                        server.CANCEL_REQUESTED.add(self.task_id)
                    return {"status": "passed", "cases": [row], "cleanup_error": "session close failed" if failure == "cleanup" else ""}

                with mock.patch.object(device_model, "Decider", return_value=mock.Mock()), \
                        mock.patch.object(device_automation, "run_suite", side_effect=suite):
                    device_acceptance.run_job(server, self.task_id, ios["id"],
                                              {"device_id": "test-device-001"}, copy.deepcopy(task["execution"]["result"]["manual_cases"]))
                current = server.get_task_copy(self.task_id)
                self.assertFalse(current["verification"]["approved"])
                self.assertIn(current["deviceAcceptance"]["runs"][-1]["status"], {"blocked", "cancelled"})
                self.assertTrue(current["deviceAcceptance"]["runs"][-1]["finishedAt"])
                server.CANCEL_REQUESTED.discard(self.task_id)

    def test_actual_suite_distinguishes_optional_case_blockage_from_infrastructure_failure(self) -> None:
        import device_model
        import urllib.error
        from test_device_automation import Wire, action

        for scenario in ("optional_blocked", "initialization_failure", "cleanup_failure"):
            with self.subTest(scenario=scenario):
                task = self.seed_committed()
                task["acceptancePlatforms"] = ["android"]
                task["execution"]["result"]["manual_cases"].append({
                    "title": "选测远端功能", "required": False, "steps": ["打开选测入口"],
                    "expected": "选测内容可见", "expected_logs": [], "failure_signals": [],
                })
                wire = Wire()
                wire.fail_delete = scenario == "cleanup_failure"
                transport = wire.open

                def request(request, timeout):
                    if scenario == "initialization_failure" and request.full_url.endswith("/session"):
                        raise urllib.error.HTTPError(request.full_url, 500, "device is unavailable", {}, None)
                    return transport(request, timeout)

                wire.open = request
                choices = iter([action("tap"), action("finish"), action("finish", status="blocked", reason="选测环境暂不可用")])
                decide = lambda observation, screenshot: next(choices)
                with mock.patch.object(device_model, "Decider", return_value=decide), \
                        mock.patch("device_automation.urllib.request.build_opener", return_value=wire), \
                        mock.patch.object(server, "launch_job") as launch:
                    server.start_device_acceptance(self.task_id, self.start_payload("android"))
                    launch.call_args.args[2]()
                current = server.get_task_copy(self.task_id)
                result = current["deviceAcceptance"]["runs"][-1]
                raw_path = server.task_dir(self.task_id) / "device-acceptance" / result["id"] / "run-result.json"
                raw_result = json.loads(raw_path.read_text(encoding="utf-8"))
                self.assertEqual(raw_result["fatal_error"], scenario == "initialization_failure")
                self.assertEqual(bool(raw_result["cleanup_error"]), scenario == "cleanup_failure")
                self.assertEqual(current["verification"]["approved"], scenario == "optional_blocked")
                if scenario == "optional_blocked":
                    self.assertEqual(result["status"], "passed")
                    self.assertEqual(result["automaticStatus"], "blocked")
                    self.assertEqual(result["cases"][0]["status"], "passed")
                    self.assertEqual(result["cases"][1]["status"], "blocked")
                else:
                    self.assertEqual(result["status"], "blocked")
                    self.assertFalse(current["verification"]["approved"])

    def test_task_creation_and_import_default_to_manual_and_preserve_explicit_choice(self) -> None:
        document = self.repo / "plan.md"
        document.write_text("# Imported implementation plan\n\nImplement the requested fixture.\n", encoding="utf-8")
        info = {"path": str(self.repo), "branch": "main", "name": "fixture"}
        with mock.patch.object(server, "launch_job"), \
                mock.patch.object(server, "validate_existing_worktree", return_value=info), \
                mock.patch.object(server, "resolve_existing_document", return_value=document):
            for mode in (None, "manual_before_commit", "device_after_commit"):
                for imported in (False, True):
                    with self.subTest(mode=mode, imported=imported):
                        payload = ({"title": "模式导入", "intakeMode": "existing_plan", "worktreePath": str(self.repo),
                                    "documentPath": str(document)} if imported else
                                   {"title": "模式新建", "sourceType": "paste", "sourceText": "Implement a fixture."})
                        if mode is not None:
                            payload["acceptanceMode"] = mode
                        result = (server.create_imported_task if imported else server.create_task)(payload)
                        self.assertEqual(result["acceptanceMode"], mode or "manual_before_commit")
                        self.assertFalse(result["verification"]["approved"])
                        self.assertFalse(result.get("deviceAcceptance", {}).get("runs"))

    def test_task_creation_and_import_preserve_selected_target_platforms(self) -> None:
        document = self.repo / "ios-plan.md"
        document.write_text("# iOS implementation\n\nImplement the requested fixture.\n", encoding="utf-8")
        info = {"path": str(self.repo), "branch": "main", "name": "fixture"}
        with mock.patch.object(server, "launch_job"), \
                mock.patch.object(server, "validate_existing_worktree", return_value=info), \
                mock.patch.object(server, "resolve_existing_document", return_value=document):
            for imported in (False, True):
                payload = ({"title": "iOS模式导入", "intakeMode": "existing_plan", "worktreePath": str(self.repo),
                            "documentPath": str(document)} if imported else
                           {"title": "iOS模式新建", "sourceType": "paste", "sourceText": "Implement an iOS fixture."})
                payload.update({"acceptanceMode": "device_after_commit", "acceptancePlatforms": ["ios"]})
                result = (server.create_imported_task if imported else server.create_task)(payload)
                self.assertEqual(result["acceptancePlatforms"], ["ios"])
                self.assertFalse(result["verification"]["approved"])


if __name__ == "__main__":
    unittest.main()
