"""Exercise intake-to-execution handoffs using isolated Git and real dispatch."""
from __future__ import annotations

import base64
import concurrent.futures
import copy
from pathlib import Path
import threading
import time
import unittest
from unittest import mock

import manual_continuation as continuation
import test_controller as helpers


c = helpers.server


class DirectExecutionModeTests(unittest.TestCase):
    def setUp(self):
        helpers.ControllerTests.setUp(self)
        for name, value in (("WORKTREES_ROOT", self.root / "worktrees"),
                            ("HTML_TASK_ROOT", self.root / "html"),
                            ("INITIALIZE_SUBMODULES", False)):
            patcher = mock.patch.object(c, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.execution = mock.patch.object(c, "execution_job")
        self.execute = self.execution.start()
        self.addCleanup(self.execution.stop)
        self.quick = mock.patch.object(c, "quick_execution_job")
        self.fast = self.quick.start()
        self.addCleanup(self.quick.stop)
        # This suite verifies dispatch, not an artificial success report from an AI.
        recovery = mock.patch.object(c, "run_automatic_execution_recovery")
        recovery.start()
        self.addCleanup(recovery.stop)

    tearDown = helpers.ControllerTests.tearDown

    @staticmethod
    def payload(**overrides):
        return {"title": "提示停留时间调整", "workflowMode": "direct", "sourceType": "paste",
                "sourceText": "将现有提示停留时间从两秒改为一秒。", "baseBranch": "main", **overrides}

    @staticmethod
    def result(**overrides):
        return {"summary": "已确认只调整提示停留时间。", "worktree_slug": "hint-display-duration",
                "confirmed_facts": ["提示现有停留时间为两秒，本次改为一秒。"], "assumptions": [],
                "questions": [], "technical_checks": [], "blocking_issues": [],
                "ready_for_plan": True, **overrides}

    def create_pending(self, **overrides):
        with mock.patch.object(c, "launch_job"), mock.patch.object(c, "start_source_read"):
            task = c.create_task(self.payload(**overrides))
        return task["id"], c.TASKS[task["id"]]

    def ready(self, task, **overrides):
        task["discussion"].update(status="ready", threadId="discussion-session",
                                   result=self.result(**overrides))
        context = c.planning_code_context(task)
        task["discussion"].update(codeContext=context,
                                   evidenceReviewBasis=c.discussion_input_basis(task, context))

    def drain(self, identity):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            with c.LOCK:
                worker = c.ACTIVE_THREADS.get(identity)
            if worker:
                worker.join(max(0.01, deadline - time.monotonic()))
                self.assertFalse(worker.is_alive(), "background handoff did not finish")
            with c.LOCK:
                active = c.ACTIVE_THREADS.get(identity)
            if active is None:
                break
        task = c.get_task_state_copy(identity)
        for part in ("discussion", "plan", "worktree", "execution"):
            self.assertNotEqual(task[part].get("status"), "error", task[part].get("error"))
        return task

    def discussion_stub(self, result):
        return mock.patch.object(c, "run_planning_read", return_value=(copy.deepcopy(result), "discussion-session"))

    def test_normal_intake_ready_discussion_automatically_reaches_standard_execution(self):
        with self.discussion_stub(self.result()), mock.patch.object(c, "shared_memory_context", return_value=""), \
                mock.patch.object(c, "plan_job") as full_plan:
            task = c.create_task(self.payload())
            current = self.drain(task["id"])
        self.assertEqual(current["intake"]["workflowMode"], "direct")
        self.assertEqual(current["stage"], "execute", current.get("manualContinuation"))
        self.assertEqual(current["plan"]["mode"], "direct")
        self.assertEqual(current["manualContinuation"]["direct"]["status"], "handed_off")
        self.assertEqual(current["manualContinuation"]["execute"]["status"], "started")
        self.execute.assert_called_once()
        self.fast.assert_not_called()
        full_plan.assert_not_called()
        sheet = Path(current["plan"]["finalPath"])
        self.assertTrue(sheet.resolve().is_relative_to(c.task_dir(task["id"]).resolve()))
        self.assertTrue(sheet.is_file())
        self.assertFalse((Path(current["worktree"]["path"]) / current["paths"]["planRelative"]).exists())
        self.assertFalse(current["verification"]["approved"])
        self.assertFalse(current["git"]["committed"])
        self.assertTrue(current["execution"]["automaticRecovery"]["enabled"])

    def test_questions_wait_and_answered_discussion_automatically_continues(self):
        identity, task = self.create_pending()
        self.ready(task, questions=[{"id": "timing", "question": "停留多久？"}], ready_for_plan=False)
        continuation.poll(c)
        self.execute.assert_not_called()
        self.assertEqual(task["manualContinuation"]["direct"]["status"], "armed")
        self.assertFalse(Path(task["worktree"]["path"]).exists())
        with self.discussion_stub(self.result()), mock.patch.object(c, "shared_memory_context", return_value=""):
            c.launch_job(identity, "discussion", lambda: c.continue_discussion_job(identity, {"timing": "one-second"}, "只调整停留时间"))
            current = self.drain(identity)
        self.assertEqual(current["stage"], "execute", current.get("manualContinuation"))
        self.execute.assert_called_once()
        self.assertIn("只调整停留时间", Path(current["plan"]["finalPath"]).read_text())

    def test_contradictory_ready_flag_never_bypasses_questions_or_technical_blockers(self):
        identity, task = self.create_pending()
        for changes in (
            {"questions": [{"id": "scope"}]},
            {"blocking_issues": ["缺少实施所需配置"]},
            {"technical_checks": [{"id": "T1", "status": "blocked", "finding": "配置尚未核实", "next_action": "补齐配置"}]},
        ):
            with self.subTest(changes=changes):
                self.ready(task, **changes)
                continuation.poll(c)
                self.assertEqual(task["stage"], "discuss")
                self.assertEqual(task["manualContinuation"]["direct"]["status"], "armed")
                self.assertFalse(Path(task["worktree"]["path"]).exists())
        self.execute.assert_not_called()

    def test_pending_runtime_verification_does_not_block_implementation_or_approve_acceptance(self):
        identity, task = self.create_pending()
        self.ready(task, technical_checks=[{"id": "T1", "status": "pending_verification", "finding": "修改后需要真机验证", "evidence": ["已查看现有提示流程"], "next_action": "真机观察停留一秒后消失"}])
        continuation.poll(c)
        current = self.drain(identity)
        self.execute.assert_called_once()
        self.assertFalse(current["verification"]["approved"])
        self.assertIn("真机观察停留一秒后消失", Path(current["plan"]["finalPath"]).read_text())

    def test_restart_and_concurrent_poll_dispatch_only_once(self):
        identity, task = self.create_pending()
        self.ready(task)
        c.save_task_locked(task)
        del c.TASKS[identity]
        c.load_tasks()
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _: continuation.poll(c), range(2)))
        self.drain(identity)
        continuation.poll(c)
        self.drain(identity)
        continuation.poll(c)
        self.execute.assert_called_once()
        self.fast.assert_not_called()

    def test_revoke_through_http_route_prevents_automatic_start(self):
        identity, task = self.create_pending()
        handler = mock.Mock(spec=c.WorkflowHandler)
        handler.host_allowed.return_value = handler.token_allowed.return_value = True
        handler.path = f"/api/tasks/{identity}/manual-continuation/direct"
        c.WorkflowHandler.do_GET(handler)
        offer = handler.send_json.call_args.args[0]["offer"]
        self.assertTrue(offer["enabled"])
        self.assertFalse(offer["canArm"])
        handler.path = f"/api/tasks/{identity}/manual-continuation"
        handler.read_json.return_value = {**offer, "kind": "direct", "enabled": False}
        c.WorkflowHandler.do_POST(handler)
        handler.send_error_json.assert_not_called()
        self.ready(task)
        continuation.poll(c)
        self.assertEqual(task["manualContinuation"]["direct"]["status"], "revoked")
        self.assertFalse(Path(task["worktree"]["path"]).exists())
        self.execute.assert_not_called()

    def test_changed_material_or_acceptance_settings_require_manual_continuation(self):
        for changes in ({"source": {"type": "paste", "text": "增加另一个功能"}},
                        {"acceptanceMode": "device_after_commit"}):
            with self.subTest(changes=changes):
                identity, task = self.create_pending()
                self.ready(task)
                task.update(changes)
                continuation.poll(c)
                self.assertEqual(task["manualContinuation"]["direct"]["status"], "attention")
                self.assertFalse(Path(task["worktree"]["path"]).exists())
        self.execute.assert_not_called()

    def test_stale_discussion_evidence_cannot_start(self):
        identity, task = self.create_pending()
        self.ready(task)
        task["discussion"]["evidenceReviewBasis"] = "obsolete-discussion-evidence"
        continuation.poll(c)
        self.assertEqual(task["manualContinuation"]["direct"]["status"], "attention")
        self.assertIn("讨论依据已更新", task["manualContinuation"]["direct"]["error"])
        self.execute.assert_not_called()

    def test_missing_discussion_evidence_cannot_start(self):
        identity, task = self.create_pending()
        self.ready(task)
        task["discussion"].pop("evidenceReviewBasis")
        continuation.poll(c)
        self.assertEqual(task["manualContinuation"]["direct"]["status"], "attention")
        self.assertFalse(Path(task["worktree"]["path"]).exists())
        self.execute.assert_not_called()

    def test_base_tip_changed_during_handoff_cannot_create_worktree(self):
        identity, task = self.create_pending()
        self.ready(task)
        prepare = c.prepare_direct_execution

        def advance_base_after_preparation(*args, **kwargs):
            result = prepare(*args, **kwargs)
            helpers.run(["git", "commit", "--allow-empty", "-m", "base moved"], self.repo)
            return result

        with mock.patch.object(c, "prepare_direct_execution", side_effect=advance_base_after_preparation):
            continuation.poll(c)
        self.assertEqual(task["manualContinuation"]["direct"]["status"], "attention")
        self.assertNotIn("execute", task["manualContinuation"])
        self.assertEqual(task["stage"], "discuss")
        self.assertFalse(task["plan"]["approved"])
        self.assertFalse(Path(task["worktree"]["path"]).exists())
        self.execute.assert_not_called()

    def test_revoke_queued_worktree_grant_prevents_writes(self):
        identity, task = self.create_pending()
        self.ready(task)
        slots = threading.BoundedSemaphore(1)
        with mock.patch.object(c, "JOB_SLOTS", slots):
            slots.acquire()
            try:
                continuation.poll(c)
                self.assertEqual(task["activeJob"], "worktree")
                offer = continuation.offer(c, task, "execute")
                continuation.update(c, identity, {**offer, "kind": "execute", "enabled": False})
                with c.LOCK:
                    worker = c.ACTIVE_THREADS[identity]
            finally:
                slots.release()
            worker.join(10)
            self.assertFalse(worker.is_alive())
        self.assertFalse(Path(task["worktree"]["path"]).exists())
        self.assertNotEqual(task["manualContinuation"]["execute"]["status"], "started")
        self.execute.assert_not_called()

    def test_answer_with_new_supplemental_document_is_rechecked_then_continues(self):
        identity, task = self.create_pending()
        self.ready(task, questions=[{"id": "timing", "question": "停留多久？"}], ready_for_plan=False)
        note = "按补充说明修改：https://example.feishu.cn/docx/timerDetails"
        records = {"docx/timerDetails": {"url": "https://example.feishu.cn/docx/timerDetails",
                   "title": "提示停留时间", "body": "现有提示改为停留一秒。", "revision": "2", "unreadAttachments": []}}
        with self.discussion_stub(self.result()), mock.patch.object(c, "shared_memory_context", return_value=""), \
                mock.patch.object(c.supplemental_materials, "fetch", return_value=(records, set())):
            c.launch_job(identity, "discussion", lambda: c.continue_discussion_job(identity, {"timing": "one-second"}, note))
            current = self.drain(identity)
        self.assertEqual(current["stage"], "execute", current.get("manualContinuation"))
        self.assertEqual(current["supplementalMaterials"]["request"]["status"], "ready")
        self.assertEqual(current["plan"]["supplementalMaterialBasis"], c.supplemental_materials.basis(current))
        self.execute.assert_called_once()

    def test_runtime_sheet_tamper_while_execution_waits_cannot_launch(self):
        identity, task = self.create_pending()
        self.ready(task)
        with mock.patch.object(c, "start_ordinary_execution"):
            continuation.poll(c)
            current = self.drain(identity)
        sheet = Path(current["plan"]["finalPath"])
        sheet.write_text(sheet.read_text() + "\nUnapproved change\n")
        continuation.poll(c)
        self.assertEqual(task["manualContinuation"]["execute"]["status"], "attention")
        self.execute.assert_not_called()

    def test_direct_supports_files_and_links_but_unread_source_cannot_execute(self):
        for source in (
            {"sourceType": "file", "fileName": "requirement.md", "fileBase64": base64.b64encode(b"# Timer change\n").decode()},
            {"sourceType": "link", "sourceUrl": "https://example.com/requirement", "sourceReader": "manual_import"},
        ):
            with self.subTest(source=source):
                identity, task = self.create_pending(**source)
                self.assertEqual(task["manualContinuation"]["direct"]["status"], "armed")
                if source["sourceType"] == "link":
                    self.ready(task)
                    continuation.poll(c)
                    self.assertEqual(task["manualContinuation"]["direct"]["status"], "attention")
                    self.assertFalse(Path(task["worktree"]["path"]).exists())
        self.execute.assert_not_called()

    def test_first_link_source_import_then_normal_discussion_automatically_executes(self):
        url = "https://example.com/requirement"
        task = c.create_task(self.payload(sourceType="link", sourceUrl=url, sourceReader="manual_import"))
        identity = task["id"]
        self.assertEqual(task["manualContinuation"]["direct"]["revision"], 0)
        self.assertTrue(task["manualContinuation"]["direct"]["firstRead"])
        self.assertEqual(task["sourceRead"]["status"], "blocked")
        imported = c.import_source_document(identity, {
            "title": "提示停留时间调整", "url": url,
            "body": "# 提示停留时间\n将现有提示停留时间从两秒改为一秒。",
            "sections": ["提示停留时间"], "missingSections": [], "missingAttachments": [], "coverage": "complete",
        })
        self.assertEqual(imported["sourceRead"]["revision"], 1)
        self.assertEqual(imported["sourceRead"]["status"], "ready")
        self.assertEqual(imported["manualContinuation"]["direct"]["status"], "armed")
        with self.discussion_stub(self.result()), mock.patch.object(c, "shared_memory_context", return_value=""):
            c.continue_from_source(identity)
            current = self.drain(identity)
        self.assertEqual(current["stage"], "execute", current.get("manualContinuation"))
        self.assertEqual(current["discussion"]["sourceRevision"], 1)
        self.assertEqual(current["manualContinuation"]["execute"]["status"], "started")
        self.assertEqual(c.source_snapshot_path(current).read_text(), imported["sourceRead"]["snapshot"]["body"])
        self.execute.assert_called_once()
        self.fast.assert_not_called()

    def test_uploaded_file_through_normal_discussion_automatically_executes(self):
        content = "# 提示停留时间\n将现有提示停留时间从两秒改为一秒。".encode()
        with self.discussion_stub(self.result()), mock.patch.object(c, "shared_memory_context", return_value=""):
            task = c.create_task(self.payload(sourceType="file", fileName="requirement.md",
                                              fileBase64=base64.b64encode(content).decode()))
            current = self.drain(task["id"])
        self.assertEqual(current["stage"], "execute", current.get("manualContinuation"))
        self.assertEqual(Path(current["source"]["filePath"]).read_bytes(), content)
        self.assertEqual(current["manualContinuation"]["execute"]["status"], "started")
        self.execute.assert_called_once()
        self.fast.assert_not_called()

    def test_other_modes_remain_manual_and_conflicting_automation_is_rejected(self):
        for mode in ("standard", "quick"):
            identity, task = self.create_pending(workflowMode=mode)
            self.ready(task)
            continuation.poll(c)
            self.assertNotIn("manualContinuation", task)
            self.assertFalse(Path(task["worktree"]["path"]).exists())
        for incompatible in ({"autoDraft": True}, {"planReviewAt": "2026-12-10T09:00:00+08:00"}):
            with self.assertRaises(c.WorkflowError):
                self.create_pending(**incompatible)
        self.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
