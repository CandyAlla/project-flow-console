"""Asynchronous Commit keeps real Git writes and gates, without live services.

The endpoint/job scheduling is exercised with temporary Git repositories. Only
external model transport in the working-receipt fixture is replaced; readiness,
source observations, Git staging/commit, and acceptance gates remain real.
"""
from __future__ import annotations

import contextlib
import copy
import json
import threading
import time
import unittest
from unittest import mock

import commit_operations
import test_post_commit_acceptance as acceptance
import test_commit_working_recheck as working


class AsyncCommitTests(unittest.TestCase):
    def setUp(self):
        self.fixture = acceptance.PostCommitAcceptanceTests(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.server = acceptance.server
        self.server.SERVER_SHUTTING_DOWN.clear()
        self.task_id = self.fixture.task_id
        self.task = self.fixture.seed()
        self.status = self.fixture.add_change()
        self.before = copy.deepcopy(self.task)
        self.payload = {"message": "fix: asynchronous reviewed change", "digest": self.status["digest"],
                        "paths": ["feature.txt"], "requestId": "async-commit-test-1"}
        self.threads = []
        real_thread = threading.Thread

        def capture_thread(*args, **kwargs):
            thread = real_thread(*args, **kwargs)
            self.threads.append(thread)
            return thread

        for patcher in (
            mock.patch.object(self.server, "global_job_slot", side_effect=lambda *_: contextlib.nullcontext()),
            mock.patch.object(self.server.threading, "Thread", side_effect=capture_thread),
            mock.patch.object(self.server.traceback, "print_exc"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.drain)

    def drain(self):
        for thread in self.threads:
            if thread.ident is not None:
                thread.join(timeout=20)
                self.assertFalse(thread.is_alive(), "Isolated Commit worker did not finish")

    def post(self, payload=None):
        handler = self.server.WorkflowHandler.__new__(self.server.WorkflowHandler)
        handler.path = f"/api/tasks/{self.task_id}/commit"
        handler.host_allowed = lambda: True
        handler.token_allowed = lambda: True
        handler.read_json = lambda: copy.deepcopy(self.payload if payload is None else payload)
        handler.send_json = mock.Mock()
        handler.send_error_json = mock.Mock()
        handler.do_POST()
        return handler

    def start(self, payload=None):
        return commit_operations.start(self.server.DEVICE_CONTROLLER, self.task_id,
                                       copy.deepcopy(self.payload if payload is None else payload))

    def view(self, identity=None):
        return commit_operations.view(self.server.DEVICE_CONTROLLER, self.task_id, identity)

    def assert_saved_success(self):
        operation = self.view()
        self.assertEqual(operation["status"], "succeeded", operation)
        current = self.server.get_task_state_copy(self.task_id)
        stored = json.loads(self.server.task_file(self.task_id).read_text())
        commit_id = self.fixture.git("rev-parse", "HEAD").strip()
        self.assertNotEqual(commit_id, self.fixture.base_head)
        for task in (current, stored):
            self.assertTrue(task["git"]["committed"])
            self.assertEqual(task["git"]["commitId"], commit_id)
            self.assertEqual(task["commitOperation"]["commitId"], commit_id)
            self.assertEqual(task["commitOperation"]["status"], "succeeded")
            self.assertEqual(task["stage"], "verify")
            self.assertFalse(task["verification"]["approved"])
            self.assertEqual(task["deviceAcceptance"]["status"], "waiting_build")
            self.assertEqual(task["execution"]["result"], self.before["execution"]["result"])
        self.assertEqual(self.fixture.git("status", "--porcelain"), "")
        return operation

    def test_http_202_returns_before_gate_finishes_then_real_commit_preserves_acceptance(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        readiness = self.server.require_commit_readiness

        def wait_then_check(task):
            entered.set()
            if not release.wait(5):
                raise AssertionError("HTTP request did not release the background gate")
            return readiness(task)

        with mock.patch.object(self.server, "require_commit_readiness", side_effect=wait_then_check), \
                mock.patch.object(self.server, "get_task_copy", side_effect=AssertionError("full UI projection on Commit")):
            started = time.monotonic()
            handler = self.post()
            elapsed = time.monotonic() - started
            self.assertFalse(handler.send_error_json.called, handler.send_error_json.call_args)
            handler.send_json.assert_called_once()
            reply, status = handler.send_json.call_args.args
            self.assertEqual(status, 202)
            self.assertIn("operation", reply)
            self.assertLess(elapsed, 1.0, "Commit must not wait for its real readiness gate")
            self.assertTrue(entered.wait(3), "Real gate did not run in background")
            self.assertEqual(self.fixture.git("rev-parse", "HEAD").strip(), self.fixture.base_head)
            self.assertIn(self.view()["status"], {"queued", "running"})
            release.set()
            self.drain()
        self.assert_saved_success()

    def test_concurrent_duplicate_requests_create_only_one_git_commit(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        readiness = self.server.require_commit_readiness
        command = self.server.run_command
        commits = []

        def wait_then_check(task):
            entered.set()
            if not release.wait(5):
                raise AssertionError("duplicate test failed to release worker")
            return readiness(task)

        def counted(command_args, *args, **kwargs):
            if command_args[:2] == ["git", "commit"]:
                commits.append(list(command_args))
            return command(command_args, *args, **kwargs)

        with mock.patch.object(self.server, "require_commit_readiness", side_effect=wait_then_check), \
                mock.patch.object(self.server, "run_command", side_effect=counted):
            first = self.start()
            self.assertTrue(entered.wait(3))
            repeats, failures = [], []

            def repeat():
                try:
                    repeats.append(self.start())
                except Exception as exc:
                    failures.append(exc)

            callers = [threading.Thread(target=repeat) for _ in range(4)]
            for thread in callers:
                thread.start()
            for thread in callers:
                thread.join(timeout=3)
                self.assertFalse(thread.is_alive())
            self.assertEqual(failures, [])
            self.assertEqual([item["id"] for item in repeats], [first["id"]] * 4)
            release.set()
            self.drain()
            again = self.start()
            self.assertEqual(again["id"], first["id"])
            self.assertEqual(again["status"], "succeeded")
        self.assertEqual(len(commits), 1)
        self.assertEqual(self.fixture.git("rev-list", "--count", "HEAD").strip(), "2")
        self.assert_saved_success()

    def test_same_request_id_with_changed_payload_cannot_submit(self):
        with mock.patch.object(self.server, "launch_job") as launch:
            first = self.start()
            altered = {**self.payload, "message": "different intention"}
            with self.assertRaises(self.server.WorkflowError):
                self.start(altered)
            self.assertEqual(launch.call_count, 1)
            self.assertEqual(self.view()["id"], first["id"])
        self.assertEqual(self.fixture.git("rev-parse", "HEAD").strip(), self.fixture.base_head)

    def test_real_failure_is_not_hidden_by_saved_pass_projection(self):
        failure = {"check_id": "actual.compile", "check": "Compilation", "scope": "Feature",
                   "status": "failed", "command": "compile", "evidence": "CS0103",
                   "result": "real compiler regression"}
        self.task["execution"]["result"]["verification"].append(copy.deepcopy(failure))
        self.task["execution"]["checkResults"] = {"can_continue": True, "items": []}
        self.start()
        self.drain()
        operation = self.view()
        self.assertEqual(operation["status"], "failed", operation)
        self.assertTrue(operation["error"])
        self.assertEqual(self.fixture.git("rev-parse", "HEAD").strip(), self.fixture.base_head)
        self.assertEqual(self.fixture.git("diff", "--cached", "--name-only"), "")
        self.assertIn(failure, self.task["execution"]["result"]["verification"])
        self.assertFalse(self.task["verification"]["approved"])
        self.assertFalse(self.task["git"]["committed"])

    def test_manual_before_commit_keeps_real_approval_gate(self):
        self.task["acceptanceMode"] = "manual_before_commit"
        self.start()
        self.drain()
        self.assertEqual(self.view()["status"], "failed")
        self.assertIn("人工验收", self.view()["error"])
        self.assertFalse(self.task["verification"]["approved"])
        self.assertEqual(self.fixture.git("rev-parse", "HEAD").strip(), self.fixture.base_head)

    def test_new_failure_after_readiness_aborts_before_git_write(self):
        readiness = self.server.require_commit_readiness
        failure = {"check_id": "new.failure", "check": "New failure", "scope": "current",
                   "status": "failed", "command": "check", "evidence": "new regression", "result": "failed"}

        def change_after_check(task):
            readiness(task)
            with self.server.mutate_task(self.task_id) as live:
                live["execution"]["result"]["verification"].append(copy.deepcopy(failure))

        with mock.patch.object(self.server, "require_commit_readiness", side_effect=change_after_check):
            self.start()
            self.drain()
        self.assertEqual(self.view()["status"], "failed", self.view())
        self.assertEqual(self.fixture.git("rev-parse", "HEAD").strip(), self.fixture.base_head)
        self.assertEqual(self.fixture.git("diff", "--cached", "--name-only"), "")
        self.assertIn(failure, self.task["execution"]["result"]["verification"])
        self.assertFalse(self.task["git"]["committed"])

    def test_worktree_change_after_readiness_is_not_committed(self):
        readiness = self.server.require_commit_readiness

        def change_after_check(task):
            readiness(task)
            (self.fixture.repo / "feature.txt").write_text("unreviewed source\n")

        with mock.patch.object(self.server, "require_commit_readiness", side_effect=change_after_check):
            self.start()
            self.drain()
        self.assertEqual(self.view()["status"], "failed", self.view())
        self.assertEqual(self.fixture.git("rev-parse", "HEAD").strip(), self.fixture.base_head)
        self.assertEqual(self.fixture.git("diff", "--cached", "--name-only"), "")
        self.assertEqual((self.fixture.repo / "feature.txt").read_text(), "unreviewed source\n")

    def test_operation_get_is_memory_only_and_cannot_mutate_saved_state(self):
        with mock.patch.object(self.server, "launch_job"):
            operation = self.start()
        handler = self.server.WorkflowHandler.__new__(self.server.WorkflowHandler)
        handler.path = f"/api/tasks/{self.task_id}/commit-operation/{operation['id']}"
        handler.host_allowed = lambda: True
        handler.token_allowed = lambda: True
        handler.send_json = mock.Mock()
        handler.send_error_json = mock.Mock()
        handler.send_error = mock.Mock()
        original = copy.deepcopy(self.task["commitOperation"])
        with mock.patch.object(self.server, "get_task_copy", side_effect=AssertionError("no details")), \
                mock.patch.object(self.server, "git_status", side_effect=AssertionError("no Git scan")), \
                mock.patch.object(self.server.verification_results, "source_fingerprint", side_effect=AssertionError("no source scan")):
            handler.do_GET()
            value = self.view(operation["id"])
        self.assertFalse(handler.send_error_json.called, handler.send_error_json.call_args)
        self.assertFalse(handler.send_error.called, handler.send_error.call_args)
        response = handler.send_json.call_args.args[0]
        self.assertEqual(response["operation"]["id"], operation["id"])
        value["status"] = "succeeded"
        self.assertEqual(self.task["commitOperation"], original)

    def test_restart_marks_interrupted_and_same_request_never_replays_git(self):
        with mock.patch.object(self.server, "launch_job") as launch:
            operation = self.start()
            self.task["commitOperation"].update({"status": "running", "phase": "committing"})
            snapshot = copy.deepcopy(self.task["execution"]["result"])
            self.assertTrue(commit_operations.recover(self.task, "2026-11-09T17:00:00+08:00"))
            self.assertEqual(self.task["commitOperation"]["status"], "interrupted")
            # load_tasks clears stale activeJob; recovery must not queue writes.
            self.task.update({"activeJob": None, "jobState": "idle"})
            resumed = self.start()
            self.assertEqual(resumed["id"], operation["id"])
            self.assertEqual(resumed["status"], "interrupted")
            self.assertEqual(launch.call_count, 1)
        self.assertEqual(self.task["execution"]["result"], snapshot)
        self.assertFalse(self.task["verification"]["approved"])
        self.assertEqual(self.fixture.git("rev-parse", "HEAD").strip(), self.fixture.base_head)

    def test_source_edit_after_staging_does_not_enter_git_commit(self):
        command = self.server.run_command

        def edit_after_add(args, *rest, **kwargs):
            result = command(args, *rest, **kwargs)
            if args[:3] == ["git", "add", "-A"]:
                (self.fixture.repo / "feature.txt").write_text("unreviewed edit after staging\n")
            return result

        with mock.patch.object(self.server, "run_command", side_effect=edit_after_add):
            self.start()
            self.drain()
        self.assertEqual(self.view()["status"], "failed")
        self.assertEqual(self.fixture.git("rev-parse", "HEAD").strip(), self.fixture.base_head)
        self.assertFalse(self.task["git"]["committed"])

    def test_new_failure_during_final_precommit_source_read_stops_git(self):
        observe = self.server.verification_results.source_fingerprint
        failure = {"check": "late real regression", "status": "failed", "result": "must remain open"}
        injected = []

        def inject_after_read(*args, **kwargs):
            result = observe(*args, **kwargs)
            if self.task.get("commitOperation", {}).get("phase") == "staging" and not injected:
                injected.append(True)
                with self.server.mutate_task(self.task_id) as live:
                    live["execution"]["result"]["verification"].append(copy.deepcopy(failure))
            return result

        with mock.patch.object(self.server.verification_results, "source_fingerprint", side_effect=inject_after_read):
            self.start()
            self.drain()
        self.assertTrue(injected)
        self.assertEqual(self.view()["status"], "failed")
        self.assertEqual(self.fixture.git("rev-parse", "HEAD").strip(), self.fixture.base_head)
        self.assertIn(failure, self.task["execution"]["result"]["verification"])

    def test_new_decision_at_last_precommit_gate_stops_worker_without_creating_commit(self):
        progress = commit_operations.progress

        def publish_before_phase(c, task_id, operation_id, phase, **values):
            if phase == "committing":
                with c.mutate_task(task_id) as live:
                    live["directorDecisionPending"] = {}
            return progress(c, task_id, operation_id, phase, **values)

        with mock.patch.object(commit_operations, "progress", side_effect=publish_before_phase):
            self.start()
            self.drain()
        self.assertEqual(self.view()["status"], "failed")
        self.assertIn("业务决定", self.view()["error"])
        self.assertFalse(self.view()["mayHaveCreatedCommit"])
        self.assertFalse(self.task["git"]["committed"])
        self.assertEqual(self.fixture.git("rev-parse", "HEAD").strip(), self.fixture.base_head)

    def test_explicit_new_request_can_retry_restart_before_git_write(self):
        with mock.patch.object(self.server, "launch_job"):
            original = self.start()
        self.assertTrue(commit_operations.recover(self.task, self.server.now_iso()))
        operation = self.start({**self.payload, "requestId": "explicit-new-attempt"})
        self.assertNotEqual(operation["id"], original["id"])
        self.drain()
        self.assert_saved_success()
        old = self.start(self.payload)
        self.assertEqual(old["id"], original["id"])
        self.assertEqual(old["status"], "interrupted")
        self.assertEqual(self.fixture.git("rev-list", "--count", "HEAD").strip(), "2")

    def test_uncertain_write_is_not_cleared_merely_because_head_is_unchanged(self):
        with mock.patch.object(self.server, "launch_job"):
            original = self.start()
        self.task["commitOperation"].update(status="running", phase="committing", mayHaveCreatedCommit=True,
            beforeHead=self.fixture.base_head, sourceRevision=self.server.verification_results.source_fingerprint(self.fixture.repo),
            reviewedPaths=["feature.txt"])
        commit_operations.recover(self.task, self.server.now_iso())
        result_before = copy.deepcopy(self.task["execution"]["result"])
        operation = commit_operations.reconcile(self.server.DEVICE_CONTROLLER, self.task_id, original["id"])
        self.assertEqual(operation["status"], "needs_attention")
        self.assertEqual(operation["reconciliationHistory"][-1]["disposition"], "unresolved")
        with self.assertRaises(self.server.WorkflowError):
            self.start({**self.payload, "requestId": "do-not-replay"})
        self.assertEqual(self.task["execution"]["result"], result_before)
        self.assertEqual(self.fixture.git("rev-parse", "HEAD").strip(), self.fixture.base_head)

    def test_staging_only_interruption_reconciles_without_writing_git(self):
        with mock.patch.object(self.server, "launch_job"):
            original = self.start()
        self.task["commitOperation"].update(status="running", phase="staging", mayHaveCreatedCommit=False)
        self.fixture.git("add", "--", "feature.txt")
        commit_operations.recover(self.task, self.server.now_iso())
        before = self.fixture.git("status", "--porcelain")
        operation = commit_operations.reconcile(self.server.DEVICE_CONTROLLER, self.task_id, original["id"])
        self.assertEqual(operation["status"], "failed")
        self.assertEqual(self.fixture.git("status", "--porcelain"), before)
        self.start({**self.payload, "requestId": "new-request-after-observation",
                    "digest": self.server.git_status(self.fixture.repo)["digest"]})
        self.drain()
        self.assert_saved_success()

    def test_reconcile_finds_created_candidate_then_real_manual_confirmation_closes_only_it(self):
        with mock.patch.object(self.server, "launch_job"):
            original = self.start()
        self.task["commitOperation"].update(status="running", phase="committing", mayHaveCreatedCommit=True,
            beforeHead=self.fixture.base_head, sourceRevision=self.server.verification_results.source_fingerprint(self.fixture.repo),
            reviewedPaths=["feature.txt"])
        self.fixture.git("add", "--", "feature.txt")
        self.fixture.git("commit", "-m", self.payload["message"])
        commit_id = self.fixture.git("rev-parse", "HEAD").strip()
        commit_operations.recover(self.task, self.server.now_iso())
        operation = commit_operations.reconcile(self.server.DEVICE_CONTROLLER, self.task_id, original["id"])
        self.assertEqual(operation["createdCommitId"], commit_id)
        self.assertNotEqual(operation["status"], "succeeded")
        self.assertFalse(self.task["git"]["committed"])
        self.server.confirm_manual_commit(self.task_id, self.server.git_status(self.fixture.repo)["digest"])
        self.assertEqual(self.view()["status"], "succeeded")
        self.assertEqual(self.view()["commitId"], commit_id)
        self.assertFalse(self.task["verification"]["approved"])
        self.assertEqual(self.fixture.git("rev-list", "--count", "HEAD").strip(), "2")

    def test_confirmation_of_another_commit_does_not_claim_old_operation_succeeded(self):
        with mock.patch.object(self.server, "launch_job"):
            self.start()
        self.task["commitOperation"].update(status="needs_attention", createdCommitId="0" * 40)
        self.fixture.git("add", "--", "feature.txt")
        self.fixture.git("commit", "-m", "another explicitly confirmed commit")
        self.server.confirm_manual_commit(self.task_id, self.server.git_status(self.fixture.repo)["digest"])
        self.assertTrue(self.task["git"]["committed"])
        self.assertEqual(self.view()["status"], "needs_attention")
        self.assertEqual(self.view()["commitId"], "")


class AsyncWorkingReceiptTests(unittest.TestCase):
    @contextlib.contextmanager
    def reviewed_repair(self):
        fixture = working.WorkingRecheckTests(methodName="runTest")
        fixture.setUp()
        try:
            def drain_models(state):
                for thread in state["threads"]:
                    thread.join(timeout=60)
                    self.assertFalse(thread.is_alive(), "Working-repair fixture did not finish")
            with mock.patch.object(fixture.fixture, "drain", side_effect=drain_models):
                task_id = fixture.dirty()
                task, _ = fixture.working(task_id)
                self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "complete")
                yield fixture, task_id, task
        finally:
            fixture.doCleanups()

    def finish(self, server, task_id):
        thread = server.ACTIVE_THREADS.get(task_id)
        if thread:
            thread.join(timeout=60)
            self.assertFalse(thread.is_alive(), "Working Commit did not finish")
        return commit_operations.view(server.DEVICE_CONTROLLER, task_id)

    def payload(self, fixture, task):
        return {"message": "fix: async working repair", "digest": task["git"]["digest"],
                "paths": [fixture.fixture.code_path], "requestId": "working-async-1"}

    def test_real_working_receipt_commits_exact_reviewed_content(self):
        with self.reviewed_repair() as (fixture, task_id, task):
            server = working.server
            original_cases = copy.deepcopy(task["execution"]["result"]["manual_cases"])
            with mock.patch.object(server, "global_job_slot", side_effect=lambda *_: contextlib.nullcontext()):
                commit_operations.start(server.DEVICE_CONTROLLER, task_id, self.payload(fixture, task))
                operation = self.finish(server, task_id)
            self.assertEqual(operation["status"], "succeeded", operation)
            live = server.get_task_state_copy(task_id)
            self.assertEqual(live["execution"]["commitBusinessRecheckHistory"][-1]["commitProof"], "exact_reviewed_content")
            self.assertEqual(live["execution"]["result"]["manual_cases"], original_cases)
            self.assertFalse(live["verification"]["approved"])
            self.assertEqual(live["stage"], "verify")
            self.assertFalse(server.git_status(fixture.repo)["entries"])

    def test_new_failure_after_git_created_is_needs_attention_not_success_or_retry(self):
        with self.reviewed_repair() as (fixture, task_id, task):
            server = working.server
            observe = server.commit_business_recheck._observe_maintenance
            injected = []

            def concurrent_failure(c, candidate, **kwargs):
                blocked = observe(c, candidate, **kwargs)
                if kwargs.get("working") is False:
                    with server.mutate_task(task_id) as live:
                        live["execution"]["result"]["verification"][0].update(
                            status="failed", result="new independent failure after commit")
                        live["execution"]["commitBusinessRecheck"].update(
                            status="needs_attention", error="new failure must survive")
                    injected.append(True)
                return blocked

            payload = self.payload(fixture, task)
            with mock.patch.object(server, "global_job_slot", side_effect=lambda *_: contextlib.nullcontext()), \
                    mock.patch.object(server.commit_business_recheck, "_observe_maintenance", side_effect=concurrent_failure):
                first = commit_operations.start(server.DEVICE_CONTROLLER, task_id, payload)
                operation = self.finish(server, task_id)
            self.assertEqual(injected, [True])
            self.assertEqual(operation["status"], "needs_attention", operation)
            live = server.get_task_state_copy(task_id)
            stored = json.loads(server.task_file(task_id).read_text())
            current_head = server.git_status(fixture.repo)["head"]
            self.assertNotEqual(current_head, task["git"]["head"])
            self.assertEqual(operation["createdCommitId"], current_head)
            for result in (live, stored):
                self.assertFalse(result["git"]["committed"])
                self.assertEqual(result["git"]["createdCommitId"], current_head)
                self.assertEqual(result["execution"]["result"]["verification"][0]["status"], "failed")
                self.assertFalse(result["verification"]["approved"])
            with mock.patch.object(server, "launch_job", side_effect=AssertionError("must not replay Git")):
                repeat = commit_operations.start(server.DEVICE_CONTROLLER, task_id, payload)
            self.assertEqual(repeat["id"], first["id"])
            self.assertEqual(repeat["status"], "needs_attention")
            self.assertEqual(server.git_status(fixture.repo)["head"], current_head)


if __name__ == "__main__":
    unittest.main()
