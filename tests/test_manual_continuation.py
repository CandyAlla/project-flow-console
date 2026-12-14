"""Run the manual handoffs against isolated Git, saved state and normal job dispatch."""
from __future__ import annotations

import concurrent.futures
import hashlib
from pathlib import Path
import threading
import unittest
from unittest import mock

import manual_continuation as continuation
import test_worktree_base_branch as base


c = base.server


class ManualContinuationTests(unittest.TestCase):
    def setUp(self):
        base.WorktreeBaseBranchTests.setUp(self)
        for name in ("execution_job", "quick_execution_job"):
            worker = mock.patch.object(c, name)
            worker.start()
            self.addCleanup(worker.stop)

    tearDown = base.WorktreeBaseBranchTests.tearDown
    seed_execution_task = base.WorktreeBaseBranchTests.seed_execution_task
    prepare_task = base.WorktreeBaseBranchTests.prepare_task
    git = base.WorktreeBaseBranchTests.git

    def staged(self):
        identity = self.prepare_task()
        task = c.TASKS[identity]
        task.update(stage="plan", source={"type": "paste", "text": "CloudX 广告底价"}, intake={"mode": "new"})
        task["plan"].update(approved=False, result={}, markdown="# Approved plan\n")
        return identity, task

    def save(self, identity, kind, enabled=True, **values):
        offer = continuation.offer(c, c.get_task_state_copy(identity), kind)
        return continuation.update(c, identity, {**offer, "kind": kind, "enabled": enabled, "mode": "standard", **values})

    def drain(self, identity):
        with c.LOCK:
            worker = c.ACTIVE_THREADS.get(identity)
        if worker:
            worker.join(10)
            self.assertFalse(worker.is_alive())
        task = c.get_task_state_copy(identity)
        for part in ["plan", "worktree", "execution"]:
            self.assertNotEqual(task[part].get("status"), "error", task[part].get("error"))
        return task

    def test_ready_cloudx_discussion_starts_only_draft_after_explicit_grant(self):
        identity, task = self.staged()
        task["stage"] = "discuss"
        task["discussion"].update(threadId="discussion", result={"questions": [], "technical_checks": [], "blocking_issues": [], "ready_for_plan": True})
        with mock.patch.object(c, "plan_job") as planner:
            continuation.poll(c)
            planner.assert_not_called()
            task["discussion"]["result"].update(questions=[{"id": "product"}], ready_for_plan=False)
            self.save(identity, "draft")
            continuation.poll(c)
            planner.assert_not_called()
            task["discussion"]["result"].update(questions=[], ready_for_plan=True)
            with concurrent.futures.ThreadPoolExecutor(2) as pool:
                list(pool.map(lambda _: continuation.poll(c), range(2)))
            self.drain(identity)
            continuation.poll(c)
            planner.assert_called_once_with(identity, {}, "")
            self.assertFalse(task["plan"]["approved"])

    def test_approved_plan_creates_isolated_tree_and_starts_exactly_one_selected_mode(self):
        identity, task = self.staged()
        self.save(identity, "execute")
        record = task["manualContinuation"]["execute"]
        with mock.patch.object(c, "execution_job") as standard, mock.patch.object(c, "quick_execution_job") as fast:
            continuation.poll(c)
            self.assertFalse(Path(task["worktree"]["path"]).exists())
            # Rehydrate the saved authorization just as the controller does on restart.
            del c.TASKS[identity]
            c.load_tasks()
            c.approve_plan(identity)
            continuation.poll(c)
            prepared = self.drain(identity)
            self.assertEqual(prepared['worktree']['status'], 'ready', prepared['manualContinuation'])
            self.assertEqual(prepared["git"]["head"], record["target"]["head"])
            self.assertTrue(Path(prepared["plan"]["finalPath"]).is_file())
            continuation.poll(c)
            result = self.drain(identity)
            self.assertEqual(result["manualContinuation"]["execute"]["status"], "started", result["manualContinuation"])
            continuation.poll(c)
            standard.assert_called_once()
            fast.assert_not_called()

    def test_changed_plan_branch_or_material_requires_fresh_grant(self):
        identity, task = self.staged()
        offer = continuation.offer(c, task, "execute")
        task["plan"]["markdown"] = "# new scope"
        with self.assertRaises(c.WorkflowError):
            continuation.update(c, identity, {**offer, "kind": "execute", "enabled": True, "mode": "fast"})
        self.save(identity, "execute")
        self.git("commit", "--allow-empty", "-m", "changed base")
        c.approve_plan(identity)
        continuation.poll(c)
        self.assertEqual(task["manualContinuation"]["execute"]["status"], "attention")
        self.assertFalse(Path(task["worktree"]["path"]).exists())
        task.update(stage="discuss")
        self.save(identity, "draft")
        task["source"]["text"] = "different request"
        continuation.poll(c)
        self.assertEqual(task["manualContinuation"]["draft"]["status"], "attention")

    def test_existing_tree_revoke_between_worktree_and_execution(self):
        identity, task = self.staged()
        c.approve_plan(identity)
        tree = self.root / "worktrees" / "explicit-existing"
        tree.parent.mkdir(parents=True, exist_ok=True)
        self.git("worktree", "add", "-b", "existing-task", str(tree), "main")
        c.select_existing_worktree(identity, str(tree))
        observed, resume = threading.Event(), threading.Event()
        def pause_after_binding(_task):
            observed.set()
            resume.wait()

        with mock.patch.object(c, "prepare_historical_check_sources", side_effect=pause_after_binding), \
                mock.patch.object(c, "start_ordinary_execution") as dispatch:
            before = continuation.offer(c, task, "execute")
            try:
                old = self.save(identity, "execute", mode="fast")["manualContinuation"]["execute"]
                self.assertTrue(old["target"]["existing"])
                self.assertTrue(observed.wait(30), (task["worktree"], task["manualContinuation"]))
                self.assertEqual(task["worktree"]["status"], "ready")
                with self.assertRaises(c.WorkflowError):
                    continuation.update(c, identity, {**before, "kind": "execute", "enabled": False})
                self.save(identity, "execute", False)
            finally:
                with c.LOCK:
                    worker = c.ACTIVE_THREADS.get(identity)
                resume.set()
                if worker:
                    worker.join(30)
                    self.assertFalse(worker.is_alive(), "工作树交接线程没有退出")
            self.assertEqual(task["manualContinuation"]["execute"]["status"], "revoked")
            continuation.poll(c)
            dispatch.assert_not_called()

    def test_reopened_task_does_not_inherit_previous_authorization(self):
        identity, task = self.staged()
        self.save(identity, "execute")
        c.archive_task(identity)
        c.restore_task(identity)
        c.approve_plan(identity)
        continuation.poll(c)
        self.assertEqual(task["manualContinuation"]["execute"]["status"], "revoked")
        self.assertFalse(Path(task["worktree"]["path"]).exists())

    def test_queued_worktree_rechecks_the_authorized_tip_before_writing(self):
        identity, task = self.staged()
        self.save(identity, "execute")
        slots = threading.BoundedSemaphore(1)
        with mock.patch.object(c, "JOB_SLOTS", slots):
            slots.acquire()
            try:
                c.approve_plan(identity)
                self.assertEqual(task["activeJob"], "worktree")
                self.git("commit", "--allow-empty", "-m", "base advanced while waiting for a slot")
                with c.LOCK:
                    worker = c.ACTIVE_THREADS[identity]
            finally:
                slots.release()
            worker.join(8)
            self.assertFalse(worker.is_alive())
        self.assertFalse(Path(task["worktree"]["path"]).exists())
        self.assertIn("授权", task["worktree"]["error"])

    def test_new_director_decision_stops_an_armed_manual_task_before_checkout_or_execution(self):
        identity, task = self.staged()
        self.save(identity, "execute")
        grant = task["manualContinuation"]["execute"]
        task["directorDecisionPending"] = {}
        self.assertEqual(continuation.client_bases(task), {})
        self.assertFalse(continuation.offer(c, task, "execute")["canArm"])
        with self.assertRaises(c.WorkflowError):
            continuation.validate_dispatched(c, task, "execution", ("execute", grant["id"], "armed"))
        with self.assertRaisesRegex(c.WorkflowError, "业务决定"):
            continuation.ensure_target(c, task, grant)
        with mock.patch.object(c, "launch_job") as launch:
            continuation.poll(c)
            launch.assert_not_called()
        self.assertFalse(Path(task["worktree"]["path"]).exists())

    def test_created_tasks_require_independent_grants(self):
        payload = {"title": "手动起草", "sourceType": "paste", "sourceText": "核实广告时机", "baseBranch": "main"}
        with mock.patch.object(c, "launch_job"):
            ordinary = c.create_task(payload)
            granted = c.create_task({**payload, "autoDraft": True})
            self.assertNotIn("manualContinuation", ordinary)
            self.assertEqual(set(granted["manualContinuation"]), {"draft"})
            self.assertEqual(granted["manualContinuation"]["draft"]["status"], "armed")

    def test_new_material_after_execution_queued_cannot_launch_or_trigger_recovery(self):
        identity, task = self.staged()
        c.approve_plan(identity)
        c.worktree_job(identity)
        slots = threading.BoundedSemaphore(1)
        with mock.patch.object(c, "JOB_SLOTS", slots), mock.patch.object(c, "execution_job") as execute:
            slots.acquire()
            try:
                self.save(identity, "execute")
                self.assertEqual(task["activeJob"], "execution")
                task["supplementalMaterials"] = {"request": {"id": "new-book", "status": "pending"}}
                with c.LOCK:
                    worker = c.ACTIVE_THREADS[identity]
            finally:
                slots.release()
            worker.join(8)
            execute.assert_not_called()
            self.assertFalse(worker.is_alive())
        self.assertEqual(task["manualContinuation"]["execute"]["status"], "attention")
        self.assertFalse(task["execution"]["automaticRecovery"]["enabled"])

    def test_queued_manual_dispatch_rejects_new_evidence_without_an_automatic_retry(self):
        identity, task = self.staged()
        c.approve_plan(identity)
        c.worktree_job(identity)
        slots = threading.BoundedSemaphore(1)
        with mock.patch.object(c, "JOB_SLOTS", slots), mock.patch.object(c, "run_automatic_execution_recovery") as retry:
            slots.acquire()
            try:
                self.save(identity, "execute")
                with c.LOCK:
                    worker = c.ACTIVE_THREADS[identity]
                    # The approved Plan and manual grant are unchanged. Only
                    # the queued dispatch's own evidence version has expired.
                    task["execution"]["checkResults"] = {"items": [{"check_id": "late-failure", "status": "failed"}]}
            finally:
                slots.release()
            worker.join(30)
            self.assertFalse(worker.is_alive())
            continuation.poll(c)
            c.poll_automatic_execution_recovery()
            c.execution_job.assert_not_called()
            c.quick_execution_job.assert_not_called()
            retry.assert_not_called()
        updated = c.get_task_state_copy(identity)
        self.assertEqual(updated["manualContinuation"]["execute"]["status"], "attention")
        self.assertEqual(updated["execution"]["dispatchHistory"][-1]["status"], "failed")
        self.assertEqual(updated["execution"]["automaticRecovery"]["status"], "paused")
        self.assertFalse(updated["execution"]["automaticRecovery"]["enabled"])

    def test_supplemental_version_and_failed_or_unread_material_gate_plan_and_handoff(self):
        identity, task = self.staged()
        task["discussion"].update(status="ready", result={"ready_for_plan": True, "questions": [], "blocking_issues": []})
        data = "广告底价第 2 版".encode()
        sha = hashlib.sha256(data).hexdigest()
        folder = c.task_dir(identity) / "supplemental-materials"
        folder.mkdir(parents=True)
        path = folder / (sha + ".txt")
        path.write_bytes(data)
        task["supplementalMaterials"] = {
            "request": {"id": "v2-read", "status": "ready", "inputId": "product-2"},
            "current": {"sheets/sample/floors": {"sha256": sha, "revision": "2"}}}
        for section in ("discussion", "plan"):
            task[section]["supplementalMaterialBasis"] = c.supplemental_materials.basis(task)
        self.save(identity, "execute")
        old = task["supplementalMaterials"]["request"]
        for changed in ({"id": "v3-read", "status": "pending"}, {"id": "v3-read", "status": "failed"},
                        {**old, "id": "v3-read"}, {**old, "id": "v3-read", "status": "invalid"}):
            with self.subTest(changed=changed):
                task["supplementalMaterials"]["request"] = changed
                with self.assertRaisesRegex(c.WorkflowError, "补充材料"):
                    c.require_discussion_ready(task)
                with self.assertRaisesRegex(c.WorkflowError, "补充材料"):
                    c.approve_plan(identity)
        continuation.poll(c)
        self.assertEqual(task["manualContinuation"]["execute"]["status"], "attention")
        self.assertFalse(Path(task["worktree"]["path"]).exists())
        task["supplementalMaterials"]["request"] = old
        path.write_bytes(b"corrupt local snapshot")
        with self.assertRaisesRegex(c.WorkflowError, "不可核验"):
            c.approve_plan(identity)

    def test_grant_http_route_reads_and_revokes_the_displayed_revision(self):
        identity, task = self.staged()
        handler = mock.Mock(spec=c.WorkflowHandler)
        handler.host_allowed.return_value = True
        handler.token_allowed.return_value = True
        handler.path = f"/api/tasks/{identity}/manual-continuation/execute"
        c.WorkflowHandler.do_GET(handler)
        grant = handler.send_json.call_args.args[0]["offer"]
        handler.path = f"/api/tasks/{identity}/manual-continuation"
        handler.read_json = lambda: {**grant, "kind": "execute", "mode": "standard", "reviewMethod": "challenge", "enabled": True}
        c.WorkflowHandler.do_POST(handler)
        self.assertEqual(task["manualContinuation"]["execute"]["reviewMethod"], "challenge")
        handler.read_json = lambda: {**grant, "kind": "execute", "enabled": False}
        c.WorkflowHandler.do_POST(handler)
        handler.send_error_json.assert_called()
        self.assertEqual(task["manualContinuation"]["execute"]["status"], "armed")

    def test_preapproved_execution_requires_approval_of_the_displayed_plan(self):
        identity, task = self.staged()
        self.save(identity, "execute")
        handler = mock.Mock(spec=c.WorkflowHandler)
        handler.host_allowed.return_value = handler.token_allowed.return_value = True
        handler.path = f"/api/tasks/{identity}/plan/approve"
        handler.read_json.return_value = {"approved": True}
        c.WorkflowHandler.do_POST(handler)
        self.assertFalse(task["plan"]["approved"])
        self.assertIn("当前方案", handler.send_error_json.call_args.args[0])
        stale = continuation.plan_scope(task)
        task["plan"]["markdown"] += "\nA newly published condition"
        handler.read_json.return_value = {"approved": True, "approvalScope": stale}
        c.WorkflowHandler.do_POST(handler)
        self.assertFalse(task["plan"]["approved"])
        self.assertIn("已变化", handler.send_error_json.call_args.args[0])

    def test_director_and_legacy_tasks_require_no_migration(self):
        identity, task = self.staged()
        self.assertNotIn("manualContinuation", task)
        task["directorRequirementId"] = "managed"
        with self.assertRaises(c.WorkflowError):
            self.save(identity, "execute")
        continuation.poll(c)
        self.assertNotIn("manualContinuation", task)
