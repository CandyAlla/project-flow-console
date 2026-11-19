"""Reusing evidence must preserve failures, exact scopes and execution provenance."""
import copy
import unittest

import verification_results as results


class VerificationReuseTests(unittest.TestCase):
    def setUp(self):
        self.context = {"worktree": "/isolated/repo", "source_revision": "source-a",
                        "plan_revision": "plan-a", "rule_contract_digest": "rules-a", "run_id": "run-b",
                        "reuse_context_revision": "requirement-and-user-input-a"}
        self.old = {"check_id": "save.once", "scope": "iOS/mainline", "check": "Exact-once save",
                    "status": "passed", "command": "python3 check_save.py", "evidence": "exit 0: 9 cases",
                    "result": "9 passed", "verification_context": {**self.context, "run_id": "run-a"}}
        self.skip = {key: value for key, value in self.old.items() if key != "verification_context"}
        self.skip.update(status="skipped", evidence="", result="Inputs unchanged; not rerun")

    def test_current_pass_is_reused_without_fabricating_a_new_pass_or_losing_nonrun(self):
        before = copy.deepcopy((self.old, self.skip, self.context))
        active, history = results.merge_verification([self.old], [self.skip], context=self.context)
        self.assertEqual(active, [self.old])
        self.assertEqual(active[0]["verification_context"]["run_id"], "run-a")
        self.assertEqual(history[0]["item"]["status"], "skipped")
        self.assertEqual(history[0]["disposition"], "not_rerun_current_evidence")
        self.assertEqual((self.old, self.skip, self.context), before)

    def test_changed_or_unknown_inputs_and_other_scope_keep_the_gap(self):
        for field in ("worktree", "source_revision", "plan_revision", "rule_contract_digest", "reuse_context_revision"):
            for value in ("changed", ""):
                with self.subTest(field=field, value=value):
                    active, _ = results.merge_verification([self.old], [self.skip],
                                                          context={**self.context, field: value})
                    self.assertIn("skipped", [r["status"] for r in active])
        active, _ = results.merge_verification([self.old], [{**self.skip, "scope": "Android/mainline"}],
                                              context=self.context)
        self.assertEqual(len(active), 2)

    def test_missing_evidence_or_run_never_supplies_a_pass(self):
        for old in ({**self.old, "evidence": ""}, {**self.old, "verification_context": {}},
                    {**self.old, "verification_context": {**self.context, "run_id": ""}}):
            active, history = results.merge_verification([old], [self.skip], context=self.context)
            self.assertIn("skipped", [r["status"] for r in active])
            self.assertEqual(history, [])

    def test_failure_survives_in_both_orders_and_nonrun_cannot_close_it(self):
        failed = {**self.skip, "status": "failed", "evidence": "save applied twice"}
        for updates in ([self.skip, failed], [failed, self.skip]):
            active, history = results.merge_verification([self.old], updates, context=self.context)
            self.assertIn("failed", [r["status"] for r in active])
            self.assertFalse(any(r.get("disposition") == "not_rerun_current_evidence" for r in history))

    def test_scoped_current_receipt_survives_unrelated_source_but_not_changed_dependency(self):
        import check_dependencies
        dependency = {"rule_contract_digest": "rules-a", "input_paths_digest": "approved-paths",
                      "dependency_revision": "dependency-a"}
        key = check_dependencies.identity(self.old["check_id"], self.old["scope"])
        context = {**self.context, "source_revision": "unrelated-edit", "check_dependencies": {key: dependency}}
        old = copy.deepcopy(self.old)
        old["verification_context"].update(dependency_mode="approved-inputs-v1",
            input_paths_digest="approved-paths", dependency_revision="dependency-a")
        active, _ = results.merge_verification([old], [self.skip], context=context)
        self.assertEqual(active, [old])
        context["check_dependencies"][key]["dependency_revision"] = "dependency-changed"
        active, _ = results.merge_verification([old], [self.skip], context=context)
        self.assertIn("skipped", [r["status"] for r in active])


if __name__ == '__main__':
    unittest.main()
