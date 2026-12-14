from __future__ import annotations

import copy
import unittest

import recovery_progress as progress


class RecoveryProgressTests(unittest.TestCase):
    def view(self, blocked=("a", "b"), *, stale=(), evidence=True, inputs="same"):
        rows = [{"check_id": name, "scope": "approved", "route": "blocking" if name in blocked else "passed",
                 "evidence": ["executed"] if evidence else [],
                 "freshness": {"status": "stale" if name in stale else "current"}}
                for name in ("a", "b")]
        return progress.snapshot({"execution": {"checkResults": {"items": rows}}}, {"approved": inputs})

    def test_closed_current_gate_earns_one_bounded_attempt(self):
        state = {"repairs": 1}
        self.assertTrue(progress.record(state, self.view(), self.view(("b",)), at="now"))
        self.assertEqual(progress.repair_limit(state), 2)
        self.assertFalse(progress.record(state, self.view(), self.view(("b",)), at="later"))
        self.assertEqual(progress.repair_limit(state), 2)
        state["repairs"] = 2
        self.assertTrue(progress.record(state, self.view(("b",)), self.view(()), at="later"))
        self.assertEqual(progress.repair_limit(state), 3)
        self.assertEqual(progress.check_limit(state), 4)

    def test_unchanged_churn_stale_missing_evidence_and_changed_inputs_do_not_earn_budget(self):
        before = self.view()
        for after in (self.view(), self.view(("b",), stale=("a",)),
                      self.view(("b",), evidence=False), self.view(("b",), inputs="new rules")):
            with self.subTest(after=after):
                self.assertEqual(progress.progress(before, after), [])
        removed = self.view(("b",))
        removed["closed"] = []
        self.assertEqual(progress.progress(before, removed), [])

    def test_new_failure_and_invalid_contract_stop_continuation(self):
        before, after = self.view(("a",)), self.view(("b",))
        self.assertEqual(progress.progress(before, after), [])
        after = self.view(())
        after["contract_valid"] = False
        self.assertEqual(progress.progress(before, after), [])

    def test_independent_review_must_reduce_findings_without_new_failures(self):
        before, after = self.view(()), self.view(())
        before.update(review=["one", "two"], review_valid=True, review_verdict="needs_fix")
        after.update(review=["two"], review_valid=True, review_verdict="needs_fix")
        self.assertEqual(progress.progress(before, after, review=True), ["review:one"])
        changed = copy.deepcopy(after)
        changed["review"] = ["rewritten title"]
        self.assertEqual(progress.progress(before, changed, review=True), [])
        changed = copy.deepcopy(after)
        changed["review_verdict"] = None
        self.assertEqual(progress.progress(before, changed, review=True), [])

    def test_continuous_repairs_stop_after_two_receipts_without_a_closure(self):
        state = {"policy": "until_review_v1", "repairs": 8, "checks": 9}
        before = self.view()
        self.assertFalse(progress.record(state, before, before, at="one"))
        self.assertFalse(progress.stalled(state))
        self.assertEqual(progress.repair_limit(state), 9)
        self.assertFalse(progress.record(state, before, before, at="replay"))
        self.assertEqual(state["noProgressRepairs"], 1)
        state["repairs"] += 1
        self.assertFalse(progress.record(state, before, before, at="two"))
        self.assertTrue(progress.stalled(state))
        self.assertEqual(progress.repair_limit(state), state["repairs"])
        self.assertEqual(progress.check_limit(state), state["checks"])

    def test_trustworthy_closure_resets_consecutive_counter(self):
        state = {"policy": "until_review_v1", "repairs": 1}
        before = self.view()
        progress.record(state, before, before, at="one")
        state["repairs"] = 2
        self.assertTrue(progress.record(state, before, self.view(("b",)), at="two"))
        self.assertEqual(state["noProgressRepairs"], 0)
        self.assertFalse(progress.stalled(state))
        self.assertEqual(state["completedRepairCycles"], 2)


if __name__ == "__main__":
    unittest.main()
