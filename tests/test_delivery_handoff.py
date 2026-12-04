import contextlib
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import delivery_handoff
import device_acceptance
import server
import task_manager


class DeliveryHandoffTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "feature/2.3.0")
        self.git("commit", "--allow-empty", "-qm", "baseline")
        self.git("checkout", "-qb", "candidate")
        self.git("commit", "--allow-empty", "-qm", "candidate")
        self.head = self.git("rev-parse", "HEAD")
        self.task = {"id": "task", "title": "宝箱插页", "stage": "verify", "acceptanceMode": "device_after_commit",
                     "git": {"committed": True, "commitId": self.head},
                     "worktree": {"base": self.git("rev-parse", "HEAD^")}}
        self.c = SimpleNamespace(REPO_ROOT=self.repo, RUNTIME_BASE=root, PROJECT_ID="test",
                                 PROJECT_PROFILE={"repoRoot": str(self.repo)}, LOCK=threading.Lock(),
                                 TASKS={"task": self.task}, WorkflowError=ValueError, mutate_task=self.mutate,
                                 task_plan_blocking_issues=server.task_plan_blocking_issues,
                                 run_command=lambda args, cwd: subprocess.run(args, cwd=cwd, text=True, capture_output=True))
        manager = task_manager.manager_root(root)
        manager.mkdir(parents=True)
        (manager / "settings.json").write_text('{"enabled":true}')
        with contextlib.closing(sqlite3.connect(manager / "manager.sqlite3")) as db:
            db.executescript("CREATE TABLE bindings(requirement_id, project_id, task_id);"
                             "CREATE TABLE requirements(id, project_id, data);"
                             "INSERT INTO bindings VALUES('req','test','task');")
            db.execute("INSERT INTO requirements VALUES('req','test',?)", (json.dumps({"version": "2.3.0"}),))
            db.commit()

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                                        "-c", "commit.gpgsign=false", *args], cwd=self.repo, text=True).strip()

    @contextlib.contextmanager
    def mutate(self, task_id):
        yield self.c.TASKS[task_id]

    def test_group_uses_bound_version_and_frozen_branch_tip(self):
        row, = delivery_handoff.checklist(self.c)
        self.assertEqual(("2.3.0", "feature/2.3.0", False), (row["version"], row["branch"], row["included"]))
        self.assertCountEqual(["ios", "android"], row["platforms"])
        self.git("branch", "-f", row["branch"], self.head)
        row, = delivery_handoff.checklist(self.c)
        self.assertTrue(row["included"])
        self.assertEqual(self.head, row["head"])
        self.assertFalse(self.task.get("verification", {}).get("approved"))

    def test_durable_decision_summary_tracks_publication_and_approval(self):
        task = {"id": "manual", "stage": "discuss", "discussion": {"status": "ready", "questionPublication": "v2",
                "messages": [{"role": "user", "questionPublication": "v1", "answers": {"Q": "Earlier answer"}}],
                "result": {"questions": [{"id": "Q", "question": "Which release?"},
                    {"id": "T", "question": "Where is the code?", "evidence_review": {"remaining_lookup": "Read source"}}]}}}
        from_disk = lambda: server.task_summary(json.loads(json.dumps(task)))["pendingDecision"]
        self.assertEqual(from_disk(), {"stage": "discuss", "questions": ["Which release?"]})
        task["discussion"]["messages"].append({"role": "user", "questionPublication": "v2", "answers": {"Q": "2.3"}})
        self.assertIsNone(from_disk())
        task.update(stage="plan", directorRequirementId="managed", plan={"status": "ready", "approved": False})
        self.assertIsNone(from_disk())
        task["handoffSchedule"] = {"requirePlanApproval": True}
        self.assertEqual(from_disk(), {"stage": "plan", "questions": []})
        task["supplementalMaterials"] = {"request": {"id": "new-version", "status": "pending"}}
        self.assertIsNone(from_disk())
        del task["supplementalMaterials"]
        task["plan"]["approved"] = True
        self.assertIsNone(from_disk())

    def test_missing_platforms_respect_commit_device_and_case_scope(self):
        run = {"platform": "ios", "commitId": self.head, "caseDigest": device_acceptance.case_digest(self.task)}
        self.task["deviceAcceptance"] = {"runs": [run, dict(run, platform="android", deviceKind="emulator"),
                                                  dict(run, platform="android", commitId="previous")]}
        row, = delivery_handoff.checklist(self.c)
        self.assertEqual(["android"], row["platforms"])
        self.task["archivedAt"] = "yesterday"
        self.assertEqual([], delivery_handoff.checklist(self.c))

    def test_director_names_the_next_owner_from_the_checked_branch_and_current_real_runs(self):
        reason = lambda: delivery_handoff.director_device_wait(self.c, self.task, "2.3.0")
        self.assertIn("整合负责人核对出包分支 feature/2.3.0", reason())
        self.git("branch", "-f", "feature/2.3.0", self.head)
        self.assertIn("出包负责人核对 Android、iOS 候选包", reason())
        run = {"platform": "ios", "commitId": self.head, "caseDigest": device_acceptance.case_digest(self.task)}
        self.task["deviceAcceptance"] = {"runs": [dict(run, deviceKind="emulator")]}
        self.assertIn("出包负责人核对 Android、iOS 候选包", reason())
        self.task["deviceAcceptance"]["runs"].append(dict(run, status="needs_review"))
        self.assertIn("出包负责人核对 Android 候选包", reason())
        self.assertIn("iOS 的已有真机记录由验收负责人复核", reason())
        with patch.object(self.c, "run_command", side_effect=subprocess.TimeoutExpired("git", 30)):
            self.assertIn("包含关系待核实", reason())
        self.task["handoffSchedule"] = {"buildBranch": "missing"}
        self.assertIn("包含关系待核实", reason())
        self.task["deviceAcceptance"]["runs"].append(dict(run, platform="android", status="failed"))
        self.assertIn("Android 「整轮验收（未记录失败用例）」", reason())
        self.assertIn("完整复测", reason())
        self.assertIn("iOS 的已有真机记录由验收负责人复核", reason())
        self.assertNotIn("verification", self.task)

    def test_appointment_never_approves_plan_and_checks_stale_writes(self):
        self.task.update(stage="plan", plan={"status": "ready", "approved": False})
        payload = {"field": "planReviewAt", "previous": "", "value": "2026-12-04T17:30:00+08:00",
                   "basis": delivery_handoff.checklist(self.c)[0]["approvalBasis"]}
        delivery_handoff.update(self.c, "task", payload)
        self.assertEqual("2026-12-04T09:30:00+00:00", self.task["handoffSchedule"]["planReviewAt"])
        with self.assertRaises(ValueError):
            delivery_handoff.update(self.c, "task", {**payload, "value": ""})
        self.assertFalse(self.task["plan"]["approved"])
        for field, value in (("planReviewAt", "17:30"), ("buildBranch", "unknown"), ([], "")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                delivery_handoff.update(self.c, "task", {"field": field, "value": value, "previous": ""})
        self.task["plan"]["approved"] = True
        with self.assertRaises(ValueError):
            delivery_handoff.update(self.c, "task", payload)

    def test_managed_task_can_request_or_clear_human_signoff_without_a_date(self):
        self.task.update(stage="plan", directorRequirementId="req", plan={"status": "ready"})
        def row():
            return delivery_handoff.checklist(self.c)[0]
        self.assertTrue(row()["directorApproval"])
        payload = {"field": "planReviewAt", "value": "", "previous": "", "basis": row()["approvalBasis"]}
        delivery_handoff.update(self.c, "task", {**payload, "requirePlanApproval": True})
        self.assertTrue(row()["planReady"])
        with self.assertRaises(ValueError):
            delivery_handoff.update(self.c, "task", {**payload, "requirePlanApproval": False})
        delivery_handoff.update(self.c, "task", {**payload, "basis": row()["approvalBasis"], "requirePlanApproval": False})
        self.assertTrue(row()["directorApproval"])

    def test_blocked_draft_is_not_presented_as_ready_and_new_draft_expires_editor(self):
        self.task.update(stage="plan", plan={"status": "ready", "result": {"blocking_issues": ["配置缺失"]}})
        row, = delivery_handoff.checklist(self.c)
        self.assertTrue(row["planBlocked"])
        self.assertFalse(row["planReady"])
        self.task["plan"]["result"] = {"blocking_issues": []}
        self.assertTrue(delivery_handoff.checklist(self.c)[0]["planReady"])
        with self.assertRaises(ValueError):
            delivery_handoff.update(self.c, "task", {"field": "planReviewAt", "value": "",
                                                    "previous": "", "basis": row["approvalBasis"]})

    def test_unbound_manually_selected_branch_and_unknown_target(self):
        with patch.object(task_manager, "bound_task_versions", return_value={}):
            row, = delivery_handoff.checklist(self.c)
            self.assertIsNone(row["included"])
            payload = {"field": "buildBranch", "value": "candidate", "previous": "", "basis": row["buildBasis"]}
            self.task["git"]["commitId"] = self.git("rev-parse", "HEAD^")
            with self.assertRaises(ValueError):
                delivery_handoff.update(self.c, "task", payload)
            self.task["git"]["commitId"] = self.head
            delivery_handoff.update(self.c, "task", payload)
            row, = delivery_handoff.checklist(self.c)
            self.assertTrue(row["included"])
