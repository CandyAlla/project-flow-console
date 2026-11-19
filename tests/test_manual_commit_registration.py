"""Register real external Git commits without certifying their quality.

All repositories and task state are temporary. Model calls, quality gates and
maintenance scans are forbidden during registration; Git races stay real.
"""
from __future__ import annotations

import contextlib
import copy
import types
import unittest
from unittest import mock

import test_controller as controller


server = controller.server


class ManualCommitRegistrationTests(unittest.TestCase):
    setUp = controller.ControllerTests.setUp
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task
    quick_result = controller.ControllerTests.quick_result

    def seed(self, *, stage="commit", mode="device_after_commit", recheck="needs_attention"):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        result = self.quick_result()
        result.update({
            "outcome": "blocked", "blockers": ["Original failed runtime check remains open"],
            "issues": [{"id": "runtime.failure", "status": "pending_verification",
                        "finding": "Resume path still needs device verification"}],
            "verification": [
                {"check_id": "logic.old", "check": "Prior source check", "scope": "Feature",
                 "status": "passed", "result": "Passed before the external commit",
                 "evidence": "Original source observation",
                 "verification_context": {"source_revision": "old-source", "run_id": "old-run"}},
                {"check_id": "runtime.failure", "check": "Resume regression", "scope": "Feature",
                 "status": "failed", "result": "Original reproduction failed", "evidence": "Original log"},
                {"check_id": "device.pending", "check": "Device acceptance", "scope": "iOS",
                 "status": "skipped", "result": "Awaiting a device", "evidence": "Not run"},
            ],
        })
        task.update(stage=stage, acceptanceMode=mode)
        task["execution"].update(
            status="complete", phase="complete", result=result,
            review={"verdict": "pass", "summary": "Original implementation review",
                    "findings": [], "verification_gaps": ["Device acceptance pending"]},
            completionBlockers=["Original failed runtime check remains open"],
            checkResults={"can_continue": False, "items": [{"status": "failed", "route": "blocking"}]},
        )
        if recheck:
            task["execution"]["commitBusinessRecheck"] = {
                "status": recheck, "phase": "review", "mode": "committed", "runId": "old-recheck",
                "head": task["git"]["head"], "current": False,
                "basis": {"head": task["git"]["head"], "full_source_revision": "old-source"},
                "error": "Original review failed" if recheck == "needs_attention" else "Old evidence retained",
                "review": {"verdict": "needs_fix", "summary": "Retain the original defect",
                           "findings": [{"severity": "P1", "title": "Original defect",
                                         "file": "feature.cs", "line": 1, "detail": "Still unverified"}]},
            }
        task["verification"].update(approved=False, checks=[False, True], note="Device checks still pending")
        task["deviceAcceptance"] = {"status": "needs_review", "runs": [
            {"id": "old-device-run", "status": "failed", "commitId": task["git"]["head"],
             "cases": [{"status": "failed", "evidence": "Original device failure"}]}]}
        if stage == "bugfix":
            task["bugfix"].update(status="commit", description="Original defect")
        return task_id

    def external_commit(self, text="Externally committed implementation\n"):
        (self.repo / "feature.cs").write_text(text)
        controller.run(["git", "add", "feature.cs"], self.repo)
        controller.run(["git", "commit", "-m", "external implementation"], self.repo)
        return server.git_status(self.repo)

    @contextlib.contextmanager
    def registration_only(self):
        with contextlib.ExitStack() as stack:
            for owner, name in (
                (server, "require_commit_readiness"), (server, "require_knowledge_usage"),
                (server, "blocking_verification_checks"), (server, "run_codex_structured"),
                (server, "run_review"), (server.commit_check_recheck, "refresh_if_needed"),
            ):
                stack.enter_context(mock.patch.object(owner, name,
                    side_effect=AssertionError(f"Registration must not invoke {name}")))
            yield

    def confirm_route(self, task_id, digest):
        replies = []
        handler = types.SimpleNamespace(
            path=f"/api/tasks/{task_id}/commit/confirm-manual",
            host_allowed=lambda: True, token_allowed=lambda: True,
            read_json=lambda: {"digest": digest},
            send_json=lambda body: replies.append((200, body)),
            send_error_json=lambda error, status=400: replies.append((status, {"error": error})),
        )
        server.WorkflowHandler.do_POST(handler)
        return replies[0]

    def assert_evidence_preserved(self, task, before):
        for field in ("result", "review", "completionBlockers", "commitBusinessRecheck"):
            self.assertEqual(task["execution"].get(field), before["execution"].get(field), field)
        self.assertEqual(task["deviceAcceptance"]["runs"], before["deviceAcceptance"]["runs"])
        self.assertFalse(task["verification"]["approved"])

    def assert_git_unchanged(self, expected):
        current = server.git_status(self.repo)
        self.assertEqual({key: current[key] for key in ("head", "digest", "entries", "branch")},
                         {key: expected[key] for key in ("head", "digest", "entries", "branch")})

    def test_failed_stale_and_interrupted_rechecks_do_not_block_head_registration(self):
        for status in ("needs_attention", "complete", "interrupted", "error"):
            with self.subTest(recheck=status):
                task_id = self.seed(recheck=status)
                git = self.external_commit(status + "\n")
                before = copy.deepcopy(server.TASKS[task_id])
                with self.registration_only():
                    self.assertEqual(server.confirm_manual_commit(task_id, git["digest"]), git["head"])
                task = server.TASKS[task_id]
                self.assertTrue(task["git"]["committed"])
                self.assertEqual(task["git"]["commitSource"], "manual")
                self.assertEqual(task["stage"], "verify")
                self.assert_evidence_preserved(task, before)
                self.assert_git_unchanged(git)

    def test_real_external_merge_returns_saved_reports_without_models_or_scans(self):
        task_id = self.seed()
        self.external_commit()
        controller.run(["git", "checkout", "-b", "external-feature"], self.repo)
        (self.repo / "merged.txt").write_text("External branch behavior\n")
        controller.run(["git", "add", "merged.txt"], self.repo)
        controller.run(["git", "commit", "-m", "external feature"], self.repo)
        controller.run(["git", "checkout", "main"], self.repo)
        (self.repo / "main.txt").write_text("Main branch behavior\n")
        controller.run(["git", "add", "main.txt"], self.repo)
        controller.run(["git", "commit", "-m", "main changes"], self.repo)
        controller.run(["git", "merge", "--no-ff", "external-feature", "-m", "external merge"], self.repo)
        git = server.git_status(self.repo)
        parents = server.command_ok(["git", "rev-list", "--parents", "-n", "1", "HEAD"], self.repo).split()
        self.assertEqual(len(parents), 3)
        before = copy.deepcopy(server.TASKS[task_id])
        with self.registration_only(), mock.patch.object(server, "get_task_copy",
                side_effect=AssertionError("Registration must not compute full UI projections")):
            status, response = self.confirm_route(task_id, git["digest"])
        self.assertEqual(status, 200, response)
        self.assertEqual(response["commitId"], git["head"])
        self.assertEqual(response["task"]["detailState"], {"status": "pending"})
        self.assert_evidence_preserved(response["task"], before)
        self.assert_git_unchanged(git)

    def test_bugfix_and_unapproved_manual_acceptance_can_record_without_claiming_acceptance(self):
        for mode in ("device_after_commit", "manual_before_commit"):
            with self.subTest(mode=mode):
                task_id = self.seed(stage="bugfix", mode=mode)
                git = self.external_commit(mode + "\n")
                before = copy.deepcopy(server.TASKS[task_id])
                with self.registration_only():
                    self.assertEqual(server.confirm_manual_commit(task_id, git["digest"]), git["head"])
                task = server.TASKS[task_id]
                self.assert_evidence_preserved(task, before)
                self.assertNotEqual(task["bugfix"]["status"], "complete")
                self.assertEqual(server.task_state(task), "attention")

    def test_stale_digest_active_job_and_uncommitted_working_repair_are_rejected(self):
        task_id = self.seed()
        git = self.external_commit()
        for kind in ("stale_digest", "active_job", "working_repair"):
            with self.subTest(kind=kind):
                task = server.TASKS[task_id]
                task["activeJob"] = "commit_business_recheck" if kind == "active_job" else None
                task["execution"]["commitBusinessRecheck"]["mode"] = (
                    "working_tree" if kind == "working_repair" else "committed")
                if kind == "working_repair":
                    (self.repo / "feature.cs").write_text("Still uncommitted repair\n")
                digest = "old-digest" if kind == "stale_digest" else server.git_status(self.repo)["digest"]
                with self.registration_only(), self.assertRaises(server.WorkflowError):
                    server.confirm_manual_commit(task_id, digest)
                self.assertFalse(task["git"]["committed"])
        self.assertEqual(server.git_status(self.repo)["head"], git["head"])

    def test_later_manual_acceptance_finishes_without_requiring_a_second_commit(self):
        task_id = self.seed(stage="bugfix", mode="manual_before_commit", recheck=None)
        task = server.TASKS[task_id]
        task["execution"].update(result=self.quick_result(), completionBlockers=[])
        task["execution"].pop("checkResults", None)
        git = self.external_commit()
        with self.registration_only():
            server.confirm_manual_commit(task_id, git["digest"])
        self.assertEqual(server.TASKS[task_id]["stage"], "verify")
        server.approve_manual_verification(task_id, [True], "User verified the current implementation")
        task = server.TASKS[task_id]
        self.assertTrue(task["verification"]["approved"])
        self.assertTrue(task["git"]["committed"])
        self.assertEqual(task["git"]["commitId"], git["head"])
        self.assertEqual(task["stage"], "bugfix")
        self.assertEqual(task["bugfix"]["status"], "complete")
        self.assert_git_unchanged(git)

    def test_real_unfinished_merge_cannot_be_registered(self):
        task_id = self.seed()
        self.external_commit()
        controller.run(["git", "checkout", "-b", "unfinished"], self.repo)
        (self.repo / "merge-draft.txt").write_text("Merge draft\n")
        controller.run(["git", "add", "merge-draft.txt"], self.repo)
        controller.run(["git", "commit", "-m", "merge candidate"], self.repo)
        controller.run(["git", "checkout", "main"], self.repo)
        controller.run(["git", "merge", "--no-ff", "--no-commit", "unfinished"], self.repo)
        git = server.git_status(self.repo)
        with self.registration_only(), self.assertRaisesRegex(server.WorkflowError, "未完成的 Git"):
            server.confirm_manual_commit(task_id, git["digest"])
        self.assertFalse(server.TASKS[task_id]["git"]["committed"])
        self.assert_git_unchanged(git)

    def test_same_content_merge_started_during_confirmation_still_blocks_registration(self):
        task_id = self.seed()
        self.external_commit()
        controller.run(["git", "checkout", "-b", "empty-change"], self.repo)
        controller.run(["git", "commit", "--allow-empty", "-m", "empty external commit"], self.repo)
        controller.run(["git", "checkout", "main"], self.repo)
        git = server.git_status(self.repo)
        original_command = server.command_ok

        def start_merge(command, *args, **kwargs):
            result = original_command(command, *args, **kwargs)
            if command[:3] == ["git", "show", "-s"]:
                controller.run(["git", "merge", "--no-ff", "--no-commit", "empty-change"], self.repo)
            return result

        with self.registration_only(), mock.patch.object(server, "command_ok", side_effect=start_merge), \
                self.assertRaisesRegex(server.WorkflowError, "Git.*操作|MERGE_HEAD"):
            server.confirm_manual_commit(task_id, git["digest"])
        self.assertFalse(server.TASKS[task_id]["git"]["committed"])
        self.assert_git_unchanged(git)
        self.assertEqual(server.unfinished_git_operation(self.repo), "MERGE_HEAD")

    def test_changes_while_reading_commit_message_preserve_new_state_and_reject_old_snapshot(self):
        for kind in ("head", "content", "failure", "source", "archive"):
            with self.subTest(kind=kind):
                task_id = self.seed()
                git = self.external_commit(kind + " original\n")
                original_command = server.command_ok

                def concurrent_change(command, *args, **kwargs):
                    value = original_command(command, *args, **kwargs)
                    if command[:3] == ["git", "show", "-s"]:
                        live = server.TASKS[task_id]
                        if kind == "head":
                            controller.run(["git", "commit", "--allow-empty", "-m", "concurrent commit"], self.repo)
                        elif kind == "content":
                            (self.repo / "feature.cs").write_text("Concurrent working change\n")
                        elif kind == "failure":
                            live["execution"]["result"]["verification"].append(
                                {"check_id": "new.failure", "status": "failed", "evidence": "New regression"})
                        elif kind == "source":
                            live["source"] = {"type": "text", "text": "New requirement during confirmation"}
                        else:
                            live["archivedAt"] = "2026-11-12T17:00:00+08:00"
                    return value

                with self.registration_only(), mock.patch.object(server, "command_ok", side_effect=concurrent_change), \
                        self.assertRaises(server.WorkflowError):
                    server.confirm_manual_commit(task_id, git["digest"])
                task = server.TASKS[task_id]
                self.assertFalse(task["git"]["committed"])
                self.assertFalse(task["verification"]["approved"])
                if kind == "failure":
                    self.assertEqual(task["execution"]["result"]["verification"][-1]["check_id"], "new.failure")


if __name__ == "__main__":
    unittest.main()
