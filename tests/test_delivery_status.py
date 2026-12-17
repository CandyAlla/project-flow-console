"""End-to-end read-side invariants. No worker, agent, device or production data."""
import copy
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import delivery_console as console
import delivery_handoff
import delivery_status as status
import device_acceptance
import execution_continuation
import manager_delivery
import server


def pending(**updates):
    task = dict(id="delivery", stage="verify", title="本地验收", acceptanceMode="device_after_commit",
                acceptancePlatforms=["ios", "android"], verification={"approved": False},
                execution={"status": "complete", "phase": "complete", "review": {"verdict": "pass"},
                           "result": {"manual_cases": [{"title": "登录", "required": True}]}},
                deviceAcceptance={"status": "waiting_build", "runs": []}, git={"committed": True})
    task.update(updates)
    return task


class StatusTests(unittest.TestCase):
    def test_clean_wait_and_historical_errors_do_not_hide_current_handoff(self):
        task = pending(sourceRead={"status": "failed"}, discussion={"status": "interrupted"},
                       plan={"status": "error"}, userCommitOverride={"status": "active"})
        task["execution"].update(previousReview={"verdict": "needs_fix"},
                                 automaticRecovery={"status": "paused", "enabled": False})
        view = status.for_task(task)
        self.assertEqual(("external", "device", False), (view["category"], view["action"], view["hold"]))
        self.assertTrue(view["risks"])
        self.assertIsNone(view["preflight"]["ready"], "a saved record alone cannot authorize starting a phone")

    def test_override_only_releases_commit(self):
        for update in [{"status": "interrupted"}, {"completionBlockers": ["still open"]},
                       {"review": {"verdict": "needs_fix"}}, {"review": {}}, {"pendingReviewChecks": ["review"]},
                       {"result": {"issues": [{"status": "actionable"}]}},
                       {"checkResults": {"counts": {"blocking": 1}}},
                       {"commitBusinessRecheck": {"status": "error"}}]:
            with self.subTest(update=update):
                task = pending(userCommitOverride={"status": "active"})
                task["execution"].update(update)
                view = status.for_task(task)
                self.assertEqual(("mine", "preflight", True), (view["category"], view["action"], view["hold"]))
                self.assertIs(view["preflight"]["ready"], False)
                self.assertTrue(view["preflight"]["blockers"])
                self.assertIn("待出包", view["progress"])
                self.assertFalse(task["verification"]["approved"])

    def test_active_paused_failure_external_and_aging_decisions(self):
        task = pending(stage="execute", git={}, execution={"status": "interrupted"})
        self.assertEqual("exception", status.for_task(task)["category"])
        recovery = {"status": "paused", "enabled": False}
        task["execution"]["automaticRecovery"] = recovery
        self.assertEqual("pause", status.for_task(task)["action"])
        recovery.update(status="retry_scheduled", enabled=True)
        self.assertEqual("automatic", status.for_task(task)["category"])
        recovery.update(status="waiting_for_change", stopReason="external_input", externalWaitBasis={"digest": "a"})
        self.assertEqual("external", status.for_task(task)["action"])
        task["directorDecisionPending"] = {}
        self.assertEqual("decision", status.for_task(task)["action"])
        task["jobState"] = "queued"
        self.assertEqual("automatic", status.for_task(task)["category"])
        task["archivedAt"] = "yesterday"
        self.assertEqual("idle", status.for_task(task)["category"])
        self.assertEqual("verify", status.for_task(pending(acceptanceMode="manual_before_commit", git={}))["action"])

    def test_failed_round_survives_unrelated_later_device_work(self):
        task = pending(git={"committed": True, "commitId": "a"*40})
        failure = {"platform": "ios", "deviceKind": "real", "status": "failed", "commitId": "a"*40,
                   "caseDigest": device_acceptance.case_digest(task), "cases": [{"status": "failed", "index": 0}]}
        runs = task["deviceAcceptance"]["runs"]
        runs.extend([failure, dict(failure, status="passed", platform="android", cases=[]),
                     dict(failure, status="passed", deviceKind="emulator")])
        self.assertEqual("repair_device", status.for_task(task)["action"])
        task["git"]["commitId"] = "b"*40
        task["deviceAcceptance"]["status"] = "failed"
        self.assertEqual("external", status.for_task(task)["category"])
        self.assertEqual("repair_device", status.for_task(pending(deviceAcceptance={"status": "failed"}))["action"])

    def test_retest_preserves_real_failure_and_checks_the_current_version(self):
        task = pending(git={"committed": True, "commitId": "a"*40},
                       deviceAcceptance={"status": "failed"})
        moved = {"commit": "a"*40, "checkoutHead": "b"*40, "included": True}
        view = status.for_task(task, candidate=moved)
        self.assertEqual("repair_device", view["action"])
        self.assertIs(view["preflight"]["ready"], False)
        self.assertIn("登记提交不一致", view["preflight"]["blockers"][0])
        with patch.object(device_acceptance, "require_startable", return_value=None) as check:
            view = status.for_task(task, controller=SimpleNamespace(WorkflowError=RuntimeError))
            check.assert_called_once()
        self.assertIs(view["preflight"]["ready"], True)
        self.assertEqual("exception", view["category"])

    def test_live_gate_on_private_copy_and_no_side_effects(self):
        task = pending(git={"committed": True, "commitId": "b"*40})
        original = copy.deepcopy(task)
        context = SimpleNamespace(WorkflowError=RuntimeError)
        def reject(c, value, payload):
            self.assertEqual(payload, {"commitId": task["git"]["commitId"]})
            value["execution"]["checkResults"] = {"new": True}
            raise RuntimeError("当前业务检查已过期")
        with patch.object(device_acceptance, "start", side_effect=AssertionError), \
                patch.object(device_acceptance, "require_startable", side_effect=reject):
            view = status.for_task(task, controller=context)
        self.assertEqual("mine", view["category"])
        self.assertIs(view["preflight"]["ready"], False)
        self.assertEqual(task, original)
        with patch.object(device_acceptance, "require_startable", return_value=None):
            self.assertIs(status.for_task(task, controller=context)["preflight"]["ready"], True)

    def test_no_autostart_for_uncertain_commit_and_branch(self):
        task = pending()
        for code in [{"commit": "a", "included": False}, {"commit": "a", "included": None}]:
            task["git"]["commitId"] = "a"
            view = status.for_task(task, candidate=code)
            self.assertEqual("integrate", view["action"])
            self.assertIsNone(view["preflight"]["ready"])
            self.assertTrue(view["preflight"]["blockers"])

    def test_plan_blockers_are_not_approval_requests_in_the_inbox(self):
        task = {"id": "preparation", "stage": "plan", "plan": {"status": "ready",
                "result": {"blocking_issues": ["接口尚未定义"]}}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root/"project/tasks/preparation/task.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(task))
            row, = console.inbox(root, [dict(id="project", name="Project")])["tasks"]
            self.assertIsNone(row["pendingDecision"])
            self.assertEqual(row["deliveryStatus"], server.task_summary(task)["deliveryStatus"] |
                             {"observed": True})
            self.assertEqual("方案待补齐", row["deliveryStatus"]["progress"])

    def test_saved_review_must_still_match_the_checkout(self):
        task = pending(stage="execute", git={}, worktree={"path": "topic"})
        task["execution"]["commitBusinessRecheck"] = {"mode":"handoff", "status":"complete",
                                                        "head":"a", "pendingRegistration":True}
        code = dict(commit="a",taskHead="a",checkoutHead="a")
        self.assertIn("核对补审范围", status.for_task(task,candidate=code)["next"])
        for field in ("taskHead", "checkoutHead"):
            view = status.for_task(task, candidate={**code,field:"b"})
            self.assertIn("补审后登记",view["next"])
            self.assertIn("已变化",view["risks"][-1])

    def test_views_are_not_saved_and_preview_is_memory_only(self):
        task = pending()
        task["deliveryStatus"] = {"progress": "obsolete"}
        task["nextActionView"] = {"action": "old"}
        with patch.dict(server.TASKS, {task["id"]: task}, clear=True), \
                patch.object(console, "references", side_effect=AssertionError):
            result = server.get_task_snapshot(task["id"])
            self.assertFalse(result["deliveryStatus"]["observed"])
            self.assertNotEqual("obsolete", result["deliveryStatus"]["progress"])
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp)/"task.json"
                with patch.object(server, "task_file", return_value=path), \
                        patch.object(server, "persist_agent_memory"):
                    server.save_task_locked(task)
                saved = json.loads(path.read_bytes())
                self.assertNotIn("deliveryStatus", saved)
                self.assertNotIn("nextActionView", saved)


class MovingHeadTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                                        "-c", "commit.gpgsign=false", *args], text=True, cwd=self.repo).strip()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.repo = self.root / "code"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "feature/9.6")
        self.git("commit", "--allow-empty", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD")
        self.git("checkout", "-qb", "topic")
        self.task = pending(stage="execute", git={"committed": False},
            worktree={"path": str(self.repo), "base": "feature/9.6", "branch": "topic",
                      "preparedCommit": self.base, "status": "ready"})
        self.task["execution"].update(status="interrupted", automaticRecovery={"enabled": False, "status": "paused"})
        self.profile = {"id": "project", "name": "Test", "repoRoot": str(self.repo)}
        self.path = self.root/"project/tasks/delivery/task.json"
        self.path.parent.mkdir(parents=True)
        self.save()

    def save(self):
        self.path.write_text(json.dumps(self.task))

    def commit(self):
        (self.repo/"game").write_text("change")
        self.git("add", "game")
        self.git("commit", "-qm", "implemented")
        return self.git("rev-parse", "HEAD")

    def inbox(self):
        return console.inbox(self.root, [self.profile])["tasks"][0]["deliveryStatus"]

    def test_same_file_new_branch_tip_and_new_integration_are_reobserved_everywhere(self):
        original = self.path.read_bytes()
        self.assertEqual("pause", self.inbox()["action"])
        commit = self.commit()
        external = self.inbox()
        self.assertEqual("reconcile", external["action"])
        self.assertFalse(external["included"])
        self.git("branch", "-f", "feature/9.6", commit)
        inbox = self.inbox()
        self.assertTrue(inbox["included"])
        self.assertFalse(inbox["registered"])
        self.assertEqual(commit, inbox["commit"])
        managed = manager_delivery.task_states(self.root, "project", str(self.repo))["tasks"][0]
        item = console.board(self.root, "project", self.repo, "9.6")["tasks"][0]
        with patch.dict(server.TASKS, {"delivery": self.task}, clear=True), \
                patch.object(server, "REPO_ROOT", self.repo), patch.object(server, "PROJECT_ID", "project"), \
                patch.object(server, "RUNTIME_BASE", self.root):
            worker = server.list_task_summaries()[0]
            handoffs = delivery_handoff.checklist(server.DEVICE_CONTROLLER)[0]
        for row in (worker, item, managed, handoffs):
            self.assertEqual(inbox, row["deliveryStatus"])
        self.assertEqual("reconcile", worker["nextActionView"]["action"])
        self.assertEqual(original, self.path.read_bytes())

    def test_persisted_commit_then_document_only_head_movement(self):
        commit = self.commit()
        self.git("branch", "-f", "feature/9.6", commit)
        self.task.update(stage="verify", git={"committed": True, "commitId": commit})
        self.task["execution"].update(status="complete")
        self.save()
        self.assertEqual("external", self.inbox()["category"])
        (self.repo/"readme.md").write_text("# latest")
        self.git("add", "readme.md")
        self.git("commit", "-qm", "notes")
        after = self.inbox()
        self.assertEqual("mine", after["category"])
        self.assertIn("登记提交不一致", after["preflight"]["blockers"][0])
        self.assertTrue(after["included"])

    def test_started_successor_uses_the_pinned_start_on_retry(self):
        inherited = self.commit()
        self.task["execution"]["initialCheckHead"] = inherited
        self.task["execution"]["automaticRecovery"].update(enabled=True, status="retry_scheduled")
        self.assertEqual("retry", status.for_task(self.task, self.repo)["action"])
        self.assertFalse(status.review_before_recovery(self.task, self.repo))
        self.task["execution"]["automaticRecovery"].update(enabled=False, status="paused")
        self.assertEqual("pause", status.for_task(self.task, self.repo)["action"])
        self.git("commit", "-qm", "new", "--allow-empty")
        own = self.git("rev-parse", "HEAD")
        refs = console.references(self.repo, self.task)
        self.assertEqual((inherited, own), (refs["base"], refs["commit"]))
        self.assertTrue(status.review_before_recovery(self.task, self.repo))
        self.git("checkout", "-qb", "other", self.base)
        self.git("commit", "-qm", "unrelated", "--allow-empty")
        self.task["execution"]["initialCheckHead"] = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "topic")
        self.task["worktree"]["preparedCommit"] = inherited
        self.assertEqual("inspect_commit", status.for_task(self.task, self.repo)["action"])
        self.assertTrue(status.review_before_recovery(self.task, self.repo))

    def test_nonversioned_checklist_and_progress_share_one_git_observation(self):
        head = self.commit()
        self.git("branch", "main", head)
        self.task.update(stage="verify", git={"committed": True, "commitId": head})
        self.task["worktree"]["base"] = "main"
        with patch.dict(server.TASKS, {"delivery": self.task}, clear=True), \
                patch.object(server, "REPO_ROOT", self.repo), patch.object(server, "RUNTIME_BASE", self.root), \
                patch.object(console, "references", wraps=console.references) as read:
            row, = delivery_handoff.checklist(server.DEVICE_CONTROLLER)
            read.assert_called_once()
        for field, expected in (("branch","main"), ("included",True), ("head",head)):
            self.assertEqual(expected, row[field])
            self.assertEqual(expected, row["deliveryStatus"][field])

    def test_retry_and_pending_continuation_do_not_overwrite_found_commits(self):
        for phase in ("retry_scheduled", "continuation_scheduled"):
            self.task["execution"]["automaticRecovery"].update(status=phase, enabled=True, nextRetryAt=0)
            if self.git("rev-parse", "HEAD") == self.base:
                self.assertFalse(status.review_before_recovery(self.task, self.repo))
                self.commit()
            self.assertEqual("reconcile", status.for_task(self.task, self.repo)["action"])
            with patch.dict(server.TASKS, {"delivery": self.task}, clear=True), \
                    patch.object(server, "REPO_ROOT", self.repo), patch.object(server, "launch_job") as launch, \
                    patch.object(server, "hold_idle_task_token_budget", return_value=False), \
                    patch.object(server, "automatic_recovery_authorized", return_value=True):
                server.poll_transport_recovery()
                execution_continuation.poll(server.DEVICE_CONTROLLER)
                launch.assert_not_called()

    def test_repair_is_based_on_this_cycle_not_the_original_branch(self):
        origin = self.commit()
        self.task.update(stage="bugfix", bugfix={"status":"interrupted", "fromCommit":{"startHead": origin}})
        self.save()
        self.assertEqual("pause", self.inbox()["action"])
        self.assertFalse(status.review_before_recovery(self.task,self.repo))
        self.task["execution"].pop("automaticRecovery")
        self.assertEqual("repair", status.for_task(self.task,self.repo)["action"])
        self.git("commit", "-q", "--allow-empty", "-m", "new repair")
        self.assertEqual("inspect_commit", self.inbox()["action"])
        self.assertTrue(status.review_before_recovery(self.task,self.repo))

    def test_same_job_cannot_resume_repairs_over_an_external_commit(self):
        self.commit()
        self.task["execution"].update(status="needs_attention",phase="implementation",
            automaticRecovery={"status":"armed","enabled":True,"generation":"test"})
        with patch.dict(server.TASKS, {"delivery":self.task}, clear=True), \
                patch.object(server, "REPO_ROOT", self.repo), \
                patch.object(server, "get_task_copy", return_value=self.task), \
                patch.object(server, "automatic_recovery_authorized", return_value=True), \
                patch.object(server, "automatic_recovery_eligible", return_value=True), \
                patch.object(server, "automatic_review_recovery_eligible", return_value=True), \
                patch.object(server, "run_automatic_rule_review_recovery", side_effect=AssertionError), \
                patch.object(server, "execution_job", side_effect=AssertionError), \
                patch.object(server, "quick_execution_job", side_effect=AssertionError), \
                patch.object(server, "hold_delivery_recovery", wraps=server.hold_delivery_recovery) as guard:
            server.run_automatic_execution_recovery("delivery")
            execution_continuation.run(server.DEVICE_CONTROLLER,"delivery")
            server.run_automatic_review_recovery("delivery")
            self.assertEqual(guard.call_count, 3)

    def test_new_predecessor_is_not_the_successors_implementation(self):
        commit = self.commit()
        self.task.update(directorRequirementId="new")
        self.task["execution"] = {"status": "idle"}
        self.task["worktree"]["dispatchCommit"] = self.base
        def next_action():
            return status.for_task(self.task, self.repo, upstream=[(self.base, commit)])["action"]
        self.assertEqual("upstream", next_action())
        (self.repo/"game").write_text("other change")
        self.git("commit", "-qam", "different")
        self.assertEqual("reconcile", next_action())

    def test_unavailable_repository_is_not_automatically_retried(self):
        self.assertEqual("inspect_commit", status.for_task(self.task, self.root/"missing")["action"])
        self.assertTrue(status.review_before_recovery(self.task, self.root/"missing"))
        self.assertFalse(status.review_before_recovery(dict(self.task, stage="plan"), self.repo))
