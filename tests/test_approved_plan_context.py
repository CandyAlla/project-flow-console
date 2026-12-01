"""Immutable approval context cannot be replaced by later worktree notes."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import approved_plan
import test_codex_execution_recovery as cli
import test_app_server_output_recovery as app


APPROVED = "# Approved Plan\nImplementation: independent source-linked samples and counterexamples.\nAcceptance: Unity, device and upgrade execution remain pending.\n"
APPENDED = "\n## Later SV05 acceptance procedure\nRun a real installed build, interrupt every storage write and cold-start twice.\n"


def saved_task(body=APPROVED):
    return {"id": "plan-context", "plan": {"approved": True, "markdown": body,
            "result": {"markdown": body}, "finalPath": "/worktree/plan.md"},
            "execution": {"result": {"verification": [{"status": "failed", "result": "Real defect"}]},
                          "automaticRecovery": {"status": "paused", "enabled": False}},
            "verification": {"approved": False}, "git": {"committed": False}}


class ApprovedPlanContextTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_approved_snapshot_does_not_read_later_runtime_requirements_from_worktree(self):
        task = saved_task()
        current = self.root / "current-plan.md"
        current.write_text(APPROVED + APPENDED)
        task["plan"]["finalPath"] = str(current)
        before = copy.deepcopy(task)
        record = approved_plan.context(task, self.root / "task")
        snapshot = Path(record["snapshot_path"])
        self.assertEqual(snapshot.read_text(), APPROVED)
        self.assertEqual(record["sha256"], hashlib.sha256(APPROVED.encode()).hexdigest())
        self.assertEqual(record["current_worktree_plan"], str(current))
        self.assertEqual(task, before)
        text = approved_plan.prompt(task, directory=self.root / "task")
        self.assertIn("后追加章节本身都不是新批准", text)
        self.assertIn("原批准标准明确要求实际运行时仍须实际证据", text)
        self.assertNotIn("interrupt every storage write", text)
        self.assertEqual(current.read_text(), APPROVED + APPENDED)

    def test_actual_approved_runtime_requirement_and_real_failures_remain_unchanged(self):
        body = "# Approved Plan\nImplementation must execute the agreed runtime oracle before completion.\n"
        task = saved_task(body)
        task["ruleContract"] = {"checks": [{"phase": "implementation", "required": True,
                                               "pass_criteria": "Actual runtime oracle must pass"}]}
        before = copy.deepcopy(task)
        record = approved_plan.context(task, self.root)
        self.assertEqual(Path(record["snapshot_path"]).read_text(), body)
        self.assertIn("真实失败不能因为不在原Plan中而忽略", approved_plan.prompt(task))
        self.assertEqual(task, before)  # Includes failed, pause, phase, required and approvals.

    def test_conflicting_saved_bodies_do_not_choose_an_authority_or_create_a_snapshot(self):
        task = saved_task()
        task["plan"]["result"]["markdown"] = APPROVED + "Must run everything before implementation.\n"
        before = copy.deepcopy(task)
        record = approved_plan.context(task, self.root)
        self.assertEqual(record["status"], "conflicting_saved_bodies")
        self.assertNotIn("snapshot_path", record)
        self.assertFalse(list(self.root.rglob("*.md")))
        self.assertEqual(task, before)

    def test_only_terminal_newlines_are_compatible_and_original_bytes_are_preserved(self):
        task = saved_task()
        task["plan"]["result"]["markdown"] += "\n"
        self.assertEqual(Path(approved_plan.context(task, self.root)["snapshot_path"]).read_bytes(), APPROVED.encode())
        task["plan"]["result"]["markdown"] = APPROVED.replace("Implementation:", "Implementation: ")
        self.assertEqual(approved_plan.context(task)["status"], "conflicting_saved_bodies")

    def test_missing_unapproved_and_invalid_saved_text_never_import_the_live_plan(self):
        current = self.root / "live.md"
        current.write_text("This file says approved but is not a saved approval.")
        for plan, status in (({"approved": False, "markdown": APPROVED}, "unapproved"),
                             ({"approved": True}, "missing_approved_body"),
                             ({"approved": True, "markdown": ["not text"]}, "invalid_saved_body")):
            with self.subTest(status=status):
                task = {"plan": {**plan, "finalPath": str(current)}}
                record = approved_plan.context(task, self.root / status)
                self.assertEqual(record["status"], status)
                self.assertNotIn("snapshot_path", record)
                self.assertFalse((self.root / status).exists())

    def test_existing_snapshot_must_match_and_symbolic_links_are_not_trusted(self):
        task = saved_task()
        snapshot = Path(approved_plan.context(task, self.root)["snapshot_path"])
        snapshot.write_text("Different content at the same name")
        with self.assertRaisesRegex(ValueError, "快照内容已变化"):
            approved_plan.context(task, self.root)
        self.assertEqual(snapshot.read_text(), "Different content at the same name")
        snapshot.unlink()
        target = self.root / "other.md"
        target.write_text(APPROVED)
        snapshot.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "符号链接"):
            approved_plan.context(task, self.root)
        self.assertEqual(target.read_text(), APPROVED)

    def test_new_saved_body_gets_a_new_path_and_large_body_is_not_truncated(self):
        task = saved_task()
        first = approved_plan.context(task, self.root)
        body = APPROVED + ("source and counterexample\n" * 6000) + "Actual approved requirement at the end.\n"
        task["plan"]["markdown"] = body
        task["plan"]["result"]["markdown"] = body
        second = approved_plan.context(task, self.root)
        self.assertNotEqual(first["snapshot_path"], second["snapshot_path"])
        self.assertEqual(Path(first["snapshot_path"]).read_text(), APPROVED)
        self.assertEqual(Path(second["snapshot_path"]).read_text(), body)

    def test_result_only_legacy_saved_body_can_be_referenced_without_changing_approval(self):
        task = saved_task()
        del task["plan"]["markdown"]
        before = copy.deepcopy(task)
        record = approved_plan.context(task, self.root)
        self.assertEqual(record["source"], "plan.result.markdown")
        self.assertEqual(Path(record["snapshot_path"]).read_text(), APPROVED)
        self.assertEqual(task, before)

    def test_original_proposed_front_matter_is_preserved_under_actual_server_approval(self):
        body = "---\nstatus: proposed\n---\n" + APPROVED
        task = saved_task(body)
        record = approved_plan.context(task, self.root)
        self.assertEqual(record["status"], "approved_saved_body")
        self.assertEqual(Path(record["snapshot_path"]).read_text(), body)
        self.assertIn("是否获批取服务端批准记录", approved_plan.prompt(task))
        task["plan"]["approved"] = False
        self.assertEqual(approved_plan.context(task)["status"], "unapproved")


server = cli.server


def prepare_saved_plan(task, repo):
    task["plan"].update(approved=True, markdown=APPROVED, result={"markdown": APPROVED})
    current = repo / "plan.md"
    current.write_text(APPROVED + APPENDED)
    task["plan"]["finalPath"] = str(current)
    task["userInputHistory"] = [{"role": "user", "source": "execution", "note": "Explicit later user requirement remains valid",
                                  "time": "2026-11-06T12:00:00+08:00"}]
    task["execution"]["result"] = {"verification": [{"check": "Existing defect", "status": "failed", "result": "Still unresolved"}]}


class ApprovedPlanCLIRunnerTests(unittest.TestCase):
    setUp = cli.CodexExecutionRecoveryTests.setUp
    tearDown = cli.CodexExecutionRecoveryTests.tearDown
    seed_execution_task = cli.CodexExecutionRecoveryTests.seed_execution_task
    quick_result = cli.CodexExecutionRecoveryTests.quick_result
    run_result = cli.CodexExecutionRecoveryTests.run_result

    def payload(self, slot="execution"):
        if slot == "blocker-recheck-v2":
            return {"can_continue": False, "summary": "An actual issue remains",
                    "checks": [{"id": "existing", "status": "open", "finding": "Actual unresolved issue",
                                "title": "A real issue remains", "plain_finding": "Something is still unresolved.",
                                "evidence": ["Source inspected"], "next_action": "Investigate the actual defect"}],
                    "verification": None}
        return cli.CodexExecutionRecoveryTests.payload(self, slot)

    def test_all_execution_review_and_recheck_slots_receive_the_same_saved_authority(self):
        for mode, slot, schema in (("standard", "execution", "execution"),
                                   ("acceptance_fix", "execution", "acceptance-fix"),
                                   ("bugfix", "execution", "acceptance-fix"),
                                   ("standard", "review", "review"),
                                   ("standard", "blockerRecheck", "blocker-recheck-v2"),
                                   ("standard", "commitBusinessChecks", "execution")):
            with self.subTest(mode=mode, slot=slot):
                task_id = self.seed_execution_task()
                task = server.TASKS[task_id]
                prepare_saved_plan(task, self.repo)
                task["execution"]["mode"] = mode
                original_plan = copy.deepcopy(task["plan"])
                original_failures = copy.deepcopy(task["execution"]["result"])
                _, command, _ = self.run_result(task_id, slot=slot, schema_slot=schema)
                prompt = command[-1]
                self.assertEqual(prompt.count("<approved-plan-authority>"), 1)
                self.assertIn("Explicit later user requirement remains valid", prompt)
                snapshots = list(server.task_dir(task_id).glob("approved-plan-context/*.md"))
                self.assertEqual(len(snapshots), 1)
                self.assertEqual(snapshots[0].read_text(), APPROVED)
                self.assertIn(str(snapshots[0]), prompt)
                self.assertEqual(task["plan"], original_plan)
                self.assertEqual(task["execution"]["result"], original_failures)
                self.assertFalse(task["verification"]["approved"])

    def test_mutable_plan_change_still_invalidates_current_evidence(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        prepare_saved_plan(task, self.repo)
        before = server.execution_recheck_context(task, server.git_status(self.repo))
        snapshot = server.approved_plan_context_prompt(task)
        (self.repo / "plan.md").write_text(APPROVED + APPENDED + "New current evidence\n")
        after = server.execution_recheck_context(task, server.git_status(self.repo))
        self.assertNotEqual(before["plan_digest"], after["plan_digest"])
        self.assertEqual(snapshot, server.approved_plan_context_prompt(task))


class ApprovedPlanAppRunnerTests(unittest.TestCase):
    setUp = app.AppServerOutputRecoveryTests.setUp
    tearDown = app.AppServerOutputRecoveryTests.tearDown
    seed_execution_task = app.AppServerOutputRecoveryTests.seed_execution_task
    quick_result = app.AppServerOutputRecoveryTests.quick_result
    payload = app.AppServerOutputRecoveryTests.payload
    configure_connections = app.AppServerOutputRecoveryTests.configure_connections
    seed_app = app.AppServerOutputRecoveryTests.seed_app
    item = app.AppServerOutputRecoveryTests.item
    command = app.AppServerOutputRecoveryTests.command
    message = app.AppServerOutputRecoveryTests.message
    completion = app.AppServerOutputRecoveryTests.completion
    run_result = app.AppServerOutputRecoveryTests.run_result

    def test_app_execution_gets_saved_plan_and_keeps_real_defect_and_approvals(self):
        task_id = self.seed_app()
        task = server.TASKS[task_id]
        prepare_saved_plan(task, self.repo)
        original = copy.deepcopy(task["execution"]["result"])
        _, params = self.run_result(task_id, [self.command(), self.message(json.dumps(self.payload())), self.completion()])
        prompt = params["input"][0]["text"]
        snapshot = next(server.task_dir(task_id).glob("approved-plan-context/*.md"))
        self.assertIn(str(snapshot), prompt)
        self.assertEqual(snapshot.read_text(), APPROVED)
        self.assertIn("Explicit later user requirement remains valid", prompt)
        self.assertEqual(task["execution"]["result"], original)
        self.assertFalse(task["verification"]["approved"])


if __name__ == "__main__":
    unittest.main()
