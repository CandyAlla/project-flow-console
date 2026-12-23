"""Review repairs may update attributed execution notes, never the approved Plan."""
import copy
import json
import unittest
from unittest import mock

import test_controller as fixtures
import write_ownership


server = fixtures.server
PLAN = "Doc/plans/active/plan.md"
SOURCE = "feature.cs"


def finding(path, line):
    return {"file": path, "line": line, "title": "Update stale result",
            "detail": "The recorded result contradicts the current implementation."}


class BoundPlanReviewScopeTests(unittest.TestCase):
    tearDown = fixtures.ControllerTests.tearDown

    def setUp(self):
        fixtures.ControllerTests.setUp(self)
        self.repo = self.repo.resolve()
        task_id = fixtures.ControllerTests.seed_execution_task(self)
        self.task = server.TASKS[task_id]
        self.execution = self.task["execution"]
        server.arm_automatic_recovery(self.execution, continuous=True)
        draft = self.root / "draft.md"
        draft.write_text("# Plan\n\nKeep the approved requirement.\n", encoding="utf-8")
        self.task["paths"]["planRelative"] = PLAN
        self.task["plan"].update(draftPath=str(draft), markdown=draft.read_text(encoding="utf-8"))
        self.plan = server.bind_plan_to_worktree(self.task, self.repo)
        self.task["plan"]["finalPath"] = str(self.plan)
        server.add_event(self.task, f"Worktree 已创建并绑定 Plan：{self.repo}", "ok")
        self.initial = self.plan.read_text(encoding="utf-8")
        self.first_note = len(self.initial.splitlines()) + 1
        self._record_changes(self.initial + "## 实施记录\n分组核查未完成。\n")
        self.execution.update(phase="review", status="needs_attention", reviewStatus="complete",
                              review={"verdict": "needs_fix", "findings": [
                                  finding(PLAN, self.first_note + 1), finding(SOURCE, 1)]})

    def _record_changes(self, text):
        before = server.worktree_change_snapshot(self.repo)
        previous = self.execution.get("implementationAttempt")
        if previous:
            self.execution.setdefault("implementationAttemptHistory", []).append(previous)
        attempt_id = "repair" if previous else "implementation"
        write_ownership.begin(self.execution, attempt_id, self.repo, server.now_iso())
        write_ownership.start(self.execution, "run-" + attempt_id, self.repo, server.now_iso())
        self.plan.write_text(text, encoding="utf-8")
        (self.repo / SOURCE).write_text("class Feature {}\n", encoding="utf-8")
        after = server.worktree_change_snapshot(self.repo)
        observation = write_ownership.reconcile(
            self.task, before, after, reported_files=[PLAN, SOURCE], attempt_id=attempt_id, at=server.now_iso())
        self.execution["implementationAttempt"] = {
            "id": attempt_id, "worktree": str(self.repo), "status": "completed",
            "ownershipVersion": write_ownership.VERSION, "beforeSnapshot": before, "afterSnapshot": after,
            **{key: observation[key] for key in ("changedFiles", "attributedChangedFiles", "unattributedChangedFiles")}}

    def test_attributed_note_and_source_allow_repair_without_staging_the_plan(self):
        snapshot = server.worktree_change_snapshot(self.repo)
        self.assertEqual(self.execution["boundPlanReceipt"]["fingerprint"], snapshot[PLAN])
        before = copy.deepcopy(self.task)
        self.assertEqual(server.review_repair_scope_problem(self.task), "")
        self.assertEqual(self.task, before)
        self.assertEqual(server.task_stageable_files(self.task, snapshot), ([SOURCE], []))
        self.assertEqual(server.execution_delivery_paths(self.task, snapshot, []), [SOURCE])

    def test_event_rollover_keeps_binding_and_last_79_events_for_note_repairs(self):
        binding = copy.deepcopy(self.task["events"][-1])
        for index in range(180):
            server.add_event(self.task, f"step {index}")
        events = self.task["events"]
        self.assertEqual(len(events), 80)
        self.assertEqual(events[0], binding)
        self.assertEqual([event["message"] for event in events[1:]], [f"step {i}" for i in range(101, 180)])
        self._record_changes(self.initial + "## 实施记录\n已完成复测。\n")
        self.assertEqual(self.execution["taskMixedChangedFiles"], [])
        self.assertEqual(server.review_repair_scope_problem(self.task), "")
        self.assertNotIn(PLAN, self.execution["taskChangedFiles"])

    def test_event_rollover_leaves_a_recent_rebinding_in_place(self):
        original = self.task["events"][-1]
        for index in range(40):
            server.add_event(self.task, f"before {index}")
        server.add_event(self.task, original["message"], "ok")
        rebinding = self.task["events"][-1]
        for index in range(39):
            server.add_event(self.task, f"after {index}")
        events = self.task["events"]
        self.assertEqual(len(events), 80)
        self.assertEqual(events[0]["message"], "before 0")
        self.assertIs(events[40], rebinding)
        self.assertEqual(events[-1]["message"], "after 38")

    def test_event_rollover_never_recreates_or_pins_an_unrelated_binding(self):
        for defect in ("missing", "other_path", "not_ok", "imported", "no_worktree"):
            with self.subTest(defect=defect):
                task = copy.deepcopy(self.task)
                if defect == "missing":
                    task["events"].clear()
                elif defect == "other_path":
                    task["events"][-1]["message"] += "-other"
                elif defect == "not_ok":
                    task["events"][-1]["kind"] = "warning"
                elif defect == "imported":
                    task["worktree"]["imported"] = True
                else:
                    task.pop("worktree")
                for index in range(81):
                    server.add_event(task, f"step {index}")
                self.assertEqual([event["message"] for event in task["events"]], [f"step {i}" for i in range(1, 81)])

    def test_another_repair_preserves_the_first_and_last_note_boundaries(self):
        self._record_changes(self.initial + "## 实施记录\n第一次修复。\n复测结果有误。\n")
        for line in (self.first_note, self.first_note + 2):
            with self.subTest(line=line):
                self.execution["review"]["findings"] = [finding(PLAN, line)]
                self.assertEqual(server.review_repair_scope_problem(self.task), "")
        self.assertNotIn(PLAN, self.execution["taskChangedFiles"])

    def test_automatic_recovery_dispatches_both_findings_with_the_original_review(self):
        self.task.update(activeJob="execution", jobState="running")
        review = copy.deepcopy(self.execution["review"])
        with mock.patch.object(server, "execution_job") as dispatch, \
                mock.patch.object(server, "record_automatic_recovery_progress"):
            server.run_automatic_review_recovery(self.task["id"])
        dispatch.assert_called_once()
        self.assertEqual(self.execution["automaticRecovery"]["status"], "repairing")
        self.assertEqual(self.execution["reviewRepairHistory"][-1]["review"], review)
        self.assertEqual(self.execution["review"], review)

    def test_only_lines_inside_execution_notes_are_repairable(self):
        lines = self.initial.splitlines()
        for line in (1, 3, lines.index("## 控制台执行绑定") + 1, self.first_note - 1,
                     self.first_note + 2, 0, -1, True, None, "12"):
            with self.subTest(line=line):
                self.execution["review"]["findings"] = [finding(PLAN, line)]
                self.assertTrue(server.review_repair_scope_problem(self.task))

    def test_receipt_and_attempt_must_match_the_bound_worktree(self):
        for defect in ("missing", "origin", "fingerprint", "attemptId", "path", "beforeSnapshot",
                       "afterSnapshot", "mixed", "unknown", "imported", "unapproved", "event"):
            with self.subTest(defect=defect):
                task = copy.deepcopy(self.task)
                execution = task["execution"]
                if defect == "missing":
                    del execution["boundPlanReceipt"]
                elif defect in ("origin", "fingerprint", "attemptId", "path"):
                    execution["boundPlanReceipt"][defect] = "unrelated"
                elif defect in ("beforeSnapshot", "afterSnapshot"):
                    execution["implementationAttempt"][defect][PLAN] = "different"
                elif defect in ("mixed", "unknown"):
                    field = "taskMixedChangedFiles" if defect == "mixed" else "taskUnattributedChangedFiles"
                    execution[field] = [PLAN]
                elif defect == "imported":
                    task["worktree"]["imported"] = True
                elif defect == "unapproved":
                    task["plan"]["approved"] = False
                elif defect == "event":
                    task["events"].clear()
                self.assertTrue(server.review_repair_scope_problem(task))

    def test_approved_body_must_be_intact_even_if_a_writer_reports_the_change(self):
        self._record_changes(self.initial.replace("Keep the approved", "Replace the approved") +
                             "## 实施记录\n本轮已复测。\n")
        self.assertTrue(server.review_repair_scope_problem(self.task))

    def test_later_edit_to_a_note_invalidates_its_receipt(self):
        with self.plan.open("a", encoding="utf-8") as stream:
            stream.write("Someone else added this.\n")
        self.assertTrue(server.review_repair_scope_problem(self.task))

    def test_plan_does_not_authorize_another_dirty_finding(self):
        (self.repo / "other.md").write_text("unrelated\n", encoding="utf-8")
        self.execution["review"]["findings"].append(finding("other.md", 1))
        self.assertIn("other.md", server.review_repair_scope_problem(self.task))

    def test_link_to_the_same_notes_is_not_a_repair_target(self):
        (self.repo / "link.md").symlink_to(self.plan)
        self.execution["review"]["findings"] = [finding("link.md", self.first_note + 1)]
        self.assertTrue(server.review_repair_scope_problem(self.task))

    def _start_repair(self):
        self.task.update(activeJob="execution", jobState="running")
        self.execution.update(status="running", phase="implementation", mode="standard",
                              result={"summary": "Existing evidence", "changed_files": [SOURCE, PLAN]})
        self.execution.pop("reviewStatus")
        self.execution["automaticRecovery"].update(status="repairing", repairKind="review", repairs=1)
        return server.worktree_change_snapshot(self.repo)

    def _writer(self, task_id, prompt, **kwargs):
        server.write_run_start(task_id, "repair-run", self.repo)
        self.plan.write_text(self.initial + "## 实施记录\n已复测正式分组表。\n", encoding="utf-8")
        return {"summary": "Repaired", "changed_files": [PLAN]}, "thread"

    def test_tracked_repair_can_correct_notes_only_with_a_fresh_receipt(self):
        before = self._start_repair()
        with mock.patch.object(server, "run_implementation", side_effect=self._writer):
            report, _, after, guard = server.run_tracked_implementation(
                self.task["id"], before, "Correct the execution notes.", review_repair=True)
        self.assertEqual(report["summary"], "Repaired")
        self.assertNotEqual(before[PLAN], after[PLAN])
        receipt = self.execution["boundPlanReceipt"]
        self.assertEqual(receipt["attemptId"], guard["attemptId"])
        self.assertEqual(receipt["fingerprint"], after[PLAN])
        self.assertEqual(server.task_stageable_files(self.task, after), ([SOURCE], []))

    def test_tracked_repair_captures_but_rejects_edits_to_approved_text(self):
        before = self._start_repair()
        original = copy.deepcopy(self.execution["result"])

        def rewrite(*args, **kwargs):
            result = self._writer(*args, **kwargs)
            text = self.plan.read_text(encoding="utf-8")
            self.plan.write_text(text.replace("Keep the approved", "Change the approved"), encoding="utf-8")
            return result

        with mock.patch.object(server, "run_implementation", side_effect=rewrite) as run:
            with self.assertRaises(server.WorkflowError):
                server.run_tracked_implementation(self.task["id"], before, "Repair notes.", review_repair=True)
        run.assert_called_once()
        saved = json.loads(server.task_file(self.task["id"]).read_text(encoding="utf-8"))["execution"]
        attempt = saved["implementationAttempt"]
        self.assertIn(PLAN, attempt["changedFiles"])
        self.assertEqual(attempt["afterSnapshot"], server.worktree_change_snapshot(self.repo))
        self.assertEqual(saved["result"], original)
        self.assertNotIn(PLAN, saved["taskChangedFiles"])

    def test_edit_between_preflight_and_dispatch_blocks_the_writer(self):
        before = self._start_repair()
        with self.plan.open("a", encoding="utf-8") as stream:
            stream.write("External change before dispatch.\n")
        with mock.patch.object(server, "run_implementation", return_value=({}, "thread")) as run:
            with self.assertRaises(server.WorkflowError):
                server.run_tracked_implementation(self.task["id"], before, "Repair notes.", review_repair=True)
        run.assert_not_called()
