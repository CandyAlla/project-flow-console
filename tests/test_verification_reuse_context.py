"""External requirement evidence must participate in controller pass reuse.

These tests use the real controller context and check projection in an isolated
Git repository. Code and Plan deliberately stay byte-identical in negative
cases: a whole-worktree fingerprint alone cannot establish current evidence.
No model, real task, device or network is involved.
"""
from __future__ import annotations

import copy
from pathlib import Path
import unittest

import test_controller as fixtures


server = fixtures.server


class VerificationReuseContextTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ControllerTests(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.addCleanup(self.fixture.tearDown)
        self.task_id = self.fixture.seed_execution_task()
        self.task = server.TASKS[self.task_id]
        self.plan = self.fixture.repo / "plan.md"
        self.plan.write_text("# Approved plan\nInspect the currently supplied recovery sample.\n", encoding="utf-8")
        self.material = self.fixture.root / "source.md"
        self.material.write_text("sample A: cancel before consumption must retain cursor 0\n", encoding="utf-8")
        self.assertFalse(self.material.is_relative_to(self.fixture.repo))
        self.task["source"] = {"type": "file", "fileName": "source.md", "filePath": str(self.material)}
        self.task["execution"]["feedback"] = "核对当前提供的样本"
        proposal = {
            "rules": [{"id": "sample.rule", "statement": "Validate the supplied recovery sample",
                       "applies_to": ["current sample"], "excludes": [],
                       "expected_behavior": "The sample meets the approved recovery requirement",
                       "source": "User supplied source.md"}],
            "checks": [{"check_id": "sample.current", "scope": "current sample", "rule_ids": ["sample.rule"],
                        "phase": "implementation", "required": True,
                        "pass_criteria": "Inspect the currently supplied sample and feedback"}],
        }
        server.task_rules.update_from_discussion(self.task, {"rule_contract": proposal}, "initial-discussion")
        server.task_rules.confirm(self.task, "initial-approval")
        self.task["plan"]["ruleContractDigest"] = server.task_rules.current_digest(self.task)

    def context(self, run_id):
        self.task["execution"]["lastCodexRun"] = {"runId": run_id}
        return server.execution_verification_context(self.fixture.repo, self.task_id)

    def receipt(self, context):
        return {"check_id": "sample.current", "scope": "current sample", "check": "Current supplied sample",
                "status": "passed", "command": "inspect supplied recovery sample",
                "evidence": "Sample A was inspected against the approved recovery requirement",
                "result": "Current sample inspected", "verification_context": copy.deepcopy(context)}

    def reconcile(self, old, current):
        skipped = {key: copy.deepcopy(value) for key, value in old.items() if key != "verification_context"}
        skipped.update(status="skipped", evidence="", result="Current material has not been inspected this round")
        previous = {"verification": [old], "issues": [], "manual_cases": []}
        update = {"verification": [skipped], "issues": [], "manual_cases": [],
                  "rule_contract_digest": server.task_rules.current_digest(self.task)}
        result = server.merge_acceptance_fix_result(previous, update, context=current)
        self.task["execution"]["result"] = result
        blocking = server.blocking_verification_checks(self.task, result)
        projected = self.task["execution"]["checkResults"]["items"]
        return result, blocking, projected

    def assert_code_and_plan_unchanged(self, before, after):
        for field in ("worktree", "source_revision", "plan_revision", "rule_contract_digest"):
            self.assertEqual(before[field], after[field], field)
        self.assertNotEqual(before["run_id"], after["run_id"])

    def assert_pending(self, old, current):
        result, blocking, rows = self.reconcile(old, current)
        self.assertIn("skipped", [row["status"] for row in result["verification"]])
        self.assertTrue(blocking, "A required non-run must not disappear behind old passing evidence")
        self.assertTrue(any(row["check_id"] == "sample.current" and row["status"] == "skipped"
                            and row["route"] == "blocking" for row in rows))
        self.assertFalse(any(item.get("disposition") == "not_rerun_current_evidence"
                             for item in result["verification_history"]))
        self.assertFalse(self.task["verification"]["approved"])
        self.assertFalse(self.task["git"]["committed"])

    def test_unchanged_material_and_feedback_reuse_the_original_run_receipt(self):
        first = self.context("original-inspection")
        old = self.receipt(first)
        current = self.context("later-report-without-rerun")
        self.assert_code_and_plan_unchanged(first, current)
        self.assertTrue(first.get("reuse_context_revision"))
        self.assertEqual(first["reuse_context_revision"], current["reuse_context_revision"])
        result, blocking, rows = self.reconcile(old, current)
        self.assertEqual(result["verification"], [old])
        self.assertEqual(result["verification"][0]["verification_context"]["run_id"], "original-inspection")
        self.assertEqual(blocking, [])
        self.assertTrue(all(row["route"] == "passed" for row in rows))
        self.assertTrue(any(item["item"]["status"] == "skipped"
                            and item.get("disposition") == "not_rerun_current_evidence"
                            for item in result["verification_history"]))

    def test_external_source_bytes_change_keeps_skipped_and_blocks_with_same_code_and_plan(self):
        first = self.context("sample-a-inspection")
        old = self.receipt(first)
        self.material.write_text("sample B: interrupted consume commit must be replayed once\n", encoding="utf-8")
        current = self.context("sample-b-not-inspected")
        self.assert_code_and_plan_unchanged(first, current)
        self.assertNotEqual(first.get("reuse_context_revision"), current.get("reuse_context_revision"))
        self.assert_pending(old, current)

    def test_user_feedback_change_keeps_skipped_and_blocks_with_same_code_and_plan(self):
        first = self.context("before-new-feedback")
        old = self.receipt(first)
        self.task["execution"]["feedback"] = "同一源码下样本仍然复现重复消费，请按新现象重新核实"
        current = self.context("new-feedback-not-inspected")
        self.assert_code_and_plan_unchanged(first, current)
        self.assertNotEqual(first.get("reuse_context_revision"), current.get("reuse_context_revision"))
        self.assert_pending(old, current)

    def test_new_user_answers_keep_skipped_without_rewriting_approved_plan(self):
        first = self.context("before-answer")
        old = self.receipt(first)
        server.blocker_recovery.record_user_input(self.task, source="discussion", answers={"sample_platform": "iOS"},
                                                  created_at="2026-11-09T12:00:00+08:00")
        current = self.context("answer-not-inspected")
        self.assert_code_and_plan_unchanged(first, current)
        self.assertNotEqual(first.get("reuse_context_revision"), current.get("reuse_context_revision"))
        self.assert_pending(old, current)

    def test_legacy_receipt_without_reuse_context_cannot_suppress_nonrun(self):
        first = self.context("legacy-run")
        old = self.receipt(first)
        old["verification_context"].pop("reuse_context_revision", None)
        current = self.context("new-round")
        self.assert_code_and_plan_unchanged(first, current)
        self.assert_pending(old, current)

    def test_attachment_bytes_change_keeps_skipped_even_when_metadata_and_code_are_unchanged(self):
        content = b"\x89PNG\r\n\x1a\nfixture-sample-a"
        attachments = server.persist_feedback_images(self.task_id,
            [{"name": "sample.png", "mimeType": "image/png", "size": len(content), "content": content}],
            "blocker-recheck")
        self.task["execution"]["attachments"] = attachments
        first = self.context("attachment-a-inspection")
        old = self.receipt(first)
        attachment = Path(attachments[0]["path"])
        attachment.write_bytes(content.replace(b"sample-a", b"sample-b"))
        current = self.context("attachment-b-not-inspected")
        self.assert_code_and_plan_unchanged(first, current)
        self.assertNotEqual(first.get("reuse_context_revision"), current.get("reuse_context_revision"))
        self.assert_pending(old, current)

    def test_duplicate_recording_of_same_user_text_is_not_new_business_evidence(self):
        note = self.task["execution"]["feedback"]
        server.blocker_recovery.record_user_input(self.task, source="execution", note=note,
                                                  created_at="2026-11-09T12:00:00+08:00")
        first = self.context("original-input-inspection")
        old = self.receipt(first)
        server.blocker_recovery.record_user_input(self.task, source="execution", note=note,
                                                  created_at="2026-11-09T12:30:00+08:00")
        current = self.context("repeated-input")
        self.assert_code_and_plan_unchanged(first, current)
        self.assertTrue(first.get("reuse_context_revision"))
        self.assertEqual(first["reuse_context_revision"], current["reuse_context_revision"])
        result, blocking, _ = self.reconcile(old, current)
        self.assertEqual(result["verification"], [old])
        self.assertEqual(blocking, [])

    def test_repeated_failure_report_after_a_fix_is_new_input_not_a_duplicate(self):
        failure = "仍然复现重复消费，请重新核实"
        fixed = "已修复，本轮未再复现"
        self.task["execution"]["feedback"] = ""
        for note, time in ((failure, "12:00:00"), (fixed, "12:10:00")):
            server.blocker_recovery.record_user_input(self.task, source="execution", note=note,
                created_at="2026-11-09T" + time + "+08:00")
        first = self.context("fix-was-checked")
        old = self.receipt(first)
        server.blocker_recovery.record_user_input(self.task, source="execution", note=failure,
            created_at="2026-11-09T12:20:00+08:00")
        current = self.context("recurrence-not-checked")
        self.assert_code_and_plan_unchanged(first, current)
        self.assertNotEqual(first["reuse_context_revision"], current["reuse_context_revision"])
        self.assert_pending(old, current)


if __name__ == "__main__":
    unittest.main()
