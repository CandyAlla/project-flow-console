"""Real delivery gates re-observe the bytes that closed prior findings."""
import copy
import subprocess
import unittest

import test_review_obligations_flow as fixture

server = fixture.server


class ReviewClosureFreshnessTests(unittest.TestCase):
    for _name in ("setUp", "tearDown", "quick_result", "previous", "prepare_panel", "response", "run_review"):
        locals()[_name] = getattr(fixture.ReviewObligationsFlowTests, _name)

    def ready(self, contract=True):
        self.prepare_panel()
        if contract:
            proposal = {"rules": [{"id": "panel.readonly", "statement": "Reading does not write",
                "applies_to": ["panel"], "excludes": [], "expected_behavior": "No player state changes",
                "source": "User requirement"}], "checks": [{"check_id": "panel.acceptance",
                "rule_ids": ["panel.readonly"], "scope": "panel", "phase": "acceptance",
                "required": True, "pass_criteria": "Verify player state after reading"}]}
            server.task_rules.update_from_discussion(self.task, {"rule_contract": proposal}, server.now_iso())
            self.task["plan"]["ruleContractDigest"] = server.task_rules.plan_binding(self.task)
            server.task_rules.confirm(self.task, server.now_iso())
        digest = server.task_rules.current_digest(self.task)
        result = self.task["execution"]["result"]
        result["verification"] = []
        if digest:
            result["rule_contract_digest"] = digest
            self.task["execution"]["result"] = server.ensure_rule_acceptance_cases(self.task, result)
        report, _ = self.run_review(lambda: {**self.response(), **({"rule_contract_digest": digest} if digest else {})})
        self.task["execution"].update(review=report, status="complete", phase="complete", flowMode="standard")
        self.task["stage"] = "verify"
        self.assertEqual(server.current_review_binding(self.task), [])
        return copy.deepcopy(self.task["execution"]["reviewObligations"])

    def approve(self):
        checks = [True] * len(self.task["execution"]["result"].get("manual_cases", []))
        server.approve_manual_verification(self.task_id, checks, "User checked the cases")

    def assert_blocks(self):
        self.assertTrue(server.current_review_binding(self.task))
        with self.assertRaisesRegex(server.WorkflowError, "版本已变化"):
            self.approve()
        with self.assertRaisesRegex(server.WorkflowError, "版本已变化"):
            server.require_commit_readiness(self.task)
        self.assertFalse(self.task["verification"]["approved"])

    def test_changed_reviewed_file_blocks_acceptance_and_commit_under_confirmed_rules(self):
        record = self.ready()
        (self.repo / "panel.cs").write_text("class Panel { public bool ReadOnly => false; }\n")
        self.assert_blocks()
        view = server.get_task_copy(self.task_id)["execution"]["reviewObligationsView"]
        self.assertTrue(view["requires_review"])
        self.assertEqual(view["items"][0]["status"], "unverified")
        self.assertEqual(self.task["execution"]["reviewObligations"], record)

    def test_legacy_task_with_new_closure_receipt_also_checks_current_bytes(self):
        self.ready(contract=False)
        (self.repo / "panel.cs").unlink()
        self.assert_blocks()

    def test_hidden_finding_file_is_reobserved_when_git_does_not_change(self):
        (self.repo / ".gitignore").write_text("panel.cs\n")
        self.ready()
        before = server.git_status(self.repo)["digest"]
        (self.repo / "panel.cs").write_text("class Panel { public bool ReadOnly => false; }\n")
        self.assertEqual(server.git_status(self.repo)["digest"], before)
        self.assert_blocks()

    def test_original_material_change_invalidates_closure(self):
        self.ready()
        self.task["source"]["text"] += " Also preserve the current account."
        self.assert_blocks()

    def test_device_delivery_gate_rejects_changed_finding_bytes(self):
        self.ready()
        self.task.update(acceptanceMode="device_after_commit", acceptancePlatforms=["ios"])
        (self.repo / "panel.cs").write_text("class Panel { public bool ReadOnly => false; }\n")
        with self.assertRaisesRegex(server.WorkflowError, "版本已变化"):
            server.device_acceptance.require_implementation(server.DEVICE_CONTROLLER, self.task)

    def test_unreadable_finding_input_does_not_reuse_saved_closure(self):
        self.ready()
        (self.repo / "panel.cs").unlink()
        (self.repo / "panel.cs").symlink_to(self.repo / "feature.cs")
        self.assert_blocks()

    def test_new_review_must_cover_the_reopened_finding(self):
        self.ready()
        (self.repo / "panel.cs").write_text("class Panel { public bool ReadOnly => false; }\n")
        digest = server.task_rules.current_digest(self.task)
        report, prompt = self.run_review(lambda: {**self.response(), "rule_contract_digest": digest}, previous={})
        self.assertIn("Debug mutates state", prompt)
        self.assertEqual(len(report["finding_resolutions"]), 1)
        self.task["execution"]["review"] = report
        self.assertEqual(server.current_review_binding(self.task), [])

    def test_staging_and_committing_identical_bytes_preserves_closure(self):
        self.ready()
        for arguments in (["add", "."], ["-c", "user.name=Fixture", "-c",
                "user.email=fixture@localhost", "commit", "-qm", "Reviewed candidate"]):
            subprocess.run(["git", *arguments], cwd=self.repo, check=True, capture_output=True)
            self.assertEqual(server.current_review_binding(self.task), [])
        self.approve()
        server.require_commit_readiness(self.task)


if __name__ == "__main__":
    unittest.main()
