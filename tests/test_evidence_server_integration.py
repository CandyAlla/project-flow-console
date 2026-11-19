from __future__ import annotations

import copy
import subprocess
import sys
import unittest
from unittest import mock

import test_controller as controller
import task_rules
import verification_results


server = controller.server


class EvidenceServerIntegrationTests(unittest.TestCase):
    tearDown = controller.ControllerTests.tearDown

    def setUp(self):
        controller.ControllerTests.setUp(self)
        for name, value in (("REPO_ROOT", self.repo), ("WORKSPACE_ROOT", self.root),
                            ("DOCS_ROOT", self.root / "docs"), ("HTML_TASK_ROOT", self.root / "html")):
            patch = mock.patch.object(server, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.task_id = controller.ControllerTests.seed_execution_task(self)
        self.task = server.TASKS[self.task_id]
        self.task["acceptanceMode"] = "manual"
        self.task["stage"] = "verify"
        self.task["paths"]["htmlRelative"] = "task.html"
        (self.repo / "plan.md").write_text("# Plan\nUse a tool: inventory -1; experiment count unchanged.\n")
        (self.repo / "task.html").write_text("first controller render")
        (self.repo / "inventory.py").write_text("inventory, experiment_count = 10, 0\ninventory -= 1\nprint(inventory, experiment_count)\n")
        proposal = {
            "rules": [{"id": "inventory.daily", "statement": "Daily 道具照常扣库存", "applies_to": ["Daily"],
                       "excludes": [], "expected_behavior": "库存减一，实验计数不变", "source": "用户明确要求"}],
            "checks": [{"check_id": "inventory.check", "rule_ids": ["inventory.daily"], "scope": "Daily",
                        "phase": "implementation", "required": True, "pass_criteria": "库存为 9，实验计数为 0"}],
        }
        task_rules.update_from_discussion(self.task, {"rule_contract": proposal}, "now")
        task_rules.confirm(self.task, "approved")
        self.digest = task_rules.current_digest(self.task)
        self.task["plan"]["ruleContractDigest"] = self.digest
        observed = subprocess.run([sys.executable, "inventory.py"], cwd=self.repo, capture_output=True, text=True, check=True)
        self.assertEqual(observed.stdout.strip(), "9 0")
        result = {"outcome": "completed", "blockers": [], "issues": [], "rule_contract_digest": self.digest,
                  "changed_files": ["inventory.py"],
                  "verification": [{"check_id": "inventory.check", "scope": "Daily", "check": "库存检查",
                                    "status": "passed", "command": "python3 inventory.py", "result": "库存及计数正确",
                                    "evidence": "exit 0; observed: " + observed.stdout.strip()}],
                  "manual_cases": [{"title": "Daily 道具使用", "steps": ["使用一个道具"], "expected": "库存减一，实验计数不变",
                                    "required": True, "rule_ids": ["inventory.daily"]}]}
        stored = server.merge_acceptance_fix_result({}, result,
                    context=server.execution_verification_context(self.repo, self.task_id))
        self.task["execution"].update({"status": "complete", "phase": "review", "flowMode": "standard",
                                      "result": stored, "taskChangedFiles": ["inventory.py"],
                                      "review": {"verdict": "pass", "findings": [], "rule_contract_digest": self.digest}})

    def approve(self):
        server.approve_manual_verification(self.task_id, [True], "实测库存 10→9，实验计数仍为 0")
        return self.task["verification"]

    def test_current_report_can_continue_but_same_head_source_edit_blocks_read_and_gate(self):
        result = self.task["execution"]["result"]
        before = copy.deepcopy(result)
        self.assertEqual(server.blocking_verification_checks(self.task, result), [])
        self.assertTrue(server.get_task_copy(self.task_id)["execution"]["checkResults"]["can_continue"])
        head = server.git_status(self.repo)["head"]
        (self.repo / "inventory.py").write_text("print(10, 1)\n")
        self.assertEqual(server.git_status(self.repo)["head"], head)
        self.assertTrue(server.blocking_verification_checks(self.task, result))
        projection = server.get_task_copy(self.task_id)["execution"]["checkResults"]
        self.assertFalse(projection["can_continue"])
        self.assertEqual(projection["items"][0]["freshness"]["status"], "stale")
        self.assertEqual(result, before)

    def test_controller_render_is_excluded_while_plan_and_unrelated_doc_changes_are_detected(self):
        first = server.verification_evidence_context(self.task)
        (self.repo / "task.html").write_text("new controller render")
        self.assertEqual(server.verification_evidence_context(self.task), first)
        (self.repo / "plan.md").write_text("# Plan\nA changed approved behavior\n")
        changed_plan = server.verification_evidence_context(self.task)
        self.assertEqual(changed_plan["source_revision"], first["source_revision"])
        self.assertNotEqual(changed_plan["plan_revision"], first["plan_revision"])
        self.assertTrue(server.blocking_verification_checks(self.task, self.task["execution"]["result"]))
        (self.repo / "README.md").write_text("A different project source document\n")
        self.assertNotEqual(server.verification_evidence_context(self.task)["source_revision"], changed_plan["source_revision"])

    def test_explicit_approval_records_exact_source_plan_and_cases_then_commit_accepts(self):
        approval = self.approve()
        self.assertEqual(approval["verification_context"], server.verification_evidence_context(self.task))
        self.assertEqual(approval["case_digest"], verification_results.manual_cases_digest(
            self.task["execution"]["result"]["manual_cases"], self.digest))
        server.require_commit_readiness(self.task)
        trace = server.get_task_copy(self.task_id)["execution"]["checkResults"]["traceability"]["rules"][0]
        self.assertEqual(trace["manual_cases"][0]["status"], "approved")

    def test_legacy_relative_plan_is_checked_when_final_path_is_missing(self):
        self.task['plan'].pop('finalPath')
        before = server.verification_evidence_context(self.task)
        (self.repo / 'plan.md').write_text('# A changed plan identified by planRelative\n')
        after = server.verification_evidence_context(self.task)
        self.assertEqual(before['source_revision'], after['source_revision'])
        self.assertNotEqual(before['plan_revision'], after['plan_revision'])
        self.assertTrue(server.blocking_verification_checks(self.task, self.task['execution']['result']))

    def test_new_approval_cannot_authorize_changed_source_plan_or_case(self):
        for change in ("source", "plan", "case"):
            with self.subTest(change=change):
                self.task["stage"] = "verify"
                approval = copy.deepcopy(self.approve())
                source = (self.repo / "inventory.py").read_text()
                plan = (self.repo / "plan.md").read_text()
                cases = copy.deepcopy(self.task["execution"]["result"]["manual_cases"])
                if change == "source":
                    (self.repo / "inventory.py").write_text("print(10, 1)\n")
                elif change == "plan":
                    (self.repo / "plan.md").write_text("# A different plan\n")
                else:
                    self.task["execution"]["result"]["manual_cases"][0]["expected"] = "New acceptance behavior"
                with self.assertRaisesRegex(server.WorkflowError, "源码、Plan 或人工用例"):
                    server.require_commit_readiness(self.task)
                self.assertEqual(self.task["verification"], approval)
                (self.repo / "inventory.py").write_text(source)
                (self.repo / "plan.md").write_text(plan)
                self.task["execution"]["result"]["manual_cases"] = cases

    def test_historical_approval_without_new_context_is_not_rewritten_or_newly_rejected(self):
        self.task["verification"] = {"approved": True, "checks": [True], "ruleContractDigest": self.digest,
                                     "note": "historical user approval"}
        before = copy.deepcopy(self.task["verification"])
        server.require_commit_readiness(self.task)
        trace = server.get_task_copy(self.task_id)["execution"]["checkResults"]["traceability"]["rules"][0]
        self.assertEqual(trace["manual_cases"][0]["freshness"]["status"], "unknown")
        self.assertEqual(self.task["verification"], before)

    def test_ordinary_staging_and_commit_do_not_invalidate_unchanged_content(self):
        self.approve()
        before = server.verification_evidence_context(self.task)
        controller.run(["git", "add", "inventory.py", "plan.md", "task.html"], self.repo)
        self.assertEqual(server.verification_evidence_context(self.task), before)
        server.require_commit_readiness(self.task)
        controller.run(["git", "commit", "-m", "verified fixture"], self.repo)
        self.assertEqual(server.verification_evidence_context(self.task), before)
        server.require_commit_readiness(self.task)

    def test_unreadable_current_source_is_unknown_and_never_cached_pass(self):
        self.approve()
        with mock.patch.object(verification_results, "source_fingerprint", side_effect=ValueError("unreadable")):
            self.assertEqual(server.verification_evidence_context(self.task), {})
            self.assertTrue(server.blocking_verification_checks(self.task, self.task["execution"]["result"]))
            with self.assertRaises(server.WorkflowError):
                server.require_commit_readiness(self.task)


if __name__ == "__main__":
    unittest.main()
