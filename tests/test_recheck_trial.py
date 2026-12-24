"""Both synthetic controls and optional, read-only historical contract checks."""
import copy
import json
import unittest

from scripts import recheck_trial as trial
from scripts.recheck_trial_history import _digest, _issue, load_paul


def before():
    basis = {k: _digest(k) for k in trial.BASIS}
    item = dict(check_id="X", scope="s", records=["r"], evidence="e", basis_kind="check_dependencies",
                claim="c")
    return dict(stage="blocker-recheck", prior=dict(status="completed", rejected=False, date="2026-01-01",
                rule_digest="rules", checkpoint_basis=basis.copy(), verification=[], failed=0, unknown=0),
                required=[], date="2026-01-01", approved=True, request_digest="d", rule_digest="rules",
                requested=["a"], dispatch=True, checkpoint_basis=basis, gaps=[], issues=[
                    dict(item, id="a", prior=dict(item, status="resolved", rejected=False), model=True)],
                obligations=[], prior_linked=True, previous_request_status="complete", reasons=[], changed_inputs=[])


def after():
    return dict(kind="blocker-recheck", status="completed", checks=[dict(id="a", status="resolved")],
                rule_digest="rules", commands=1, command_evidence=[dict(id="one", freshness="current", before="a",
                after="a", output="digest")], decision="can_continue", reported_decision="can_continue",
                rejected=False, failed=0, unknown=0, changed_files=0, verification=[], receipt_sha256="digest")


class TestComparison(unittest.TestCase):
    def test_equal_input_only_predicts_evidence_not_authority(self):
        p = trial.plan(before())
        self.assertEqual(p["items"][0]["delta"], [])
        self.assertEqual(p["gaps"], ["model_judgment_requested"])
        self.assertEqual(trial.reconcile(p, after())["flags"], [])
        for field in ("scope", "records", "claim", "evidence", "check_id", "basis_kind"):
            b = before()
            b["issues"][0][field] = "changed"
            self.assertIn(field, trial.plan(b)["items"][0]["delta"])

    def test_pre_call_excludes_unknown_authorization_and_cross_day(self):
        for k, value, reason in [("date", "2026-01-02", "date_changed_or_unknown"),
                                 ("approved", None, "unbound_request"),
                                 ("prior_linked", False, "no_link_to_completed_dispatch"),
                                 ("requested", ["z"], "unbound_issue_set"),
                                 ("reasons", ["fresh_recheck_requested"], "fresh_recheck_requested")]:
            self.assertIn(reason, trial.plan(dict(before(), **{k: value}))["gaps"])
        b = before()
        b["checkpoint_basis"]["feedback"] = "new"
        self.assertIn("previous_basis_missing_or_changed", trial.plan(b)["gaps"])
        b["prior"]["rejected"] = True
        self.assertIn("untrusted_previous_result", trial.plan(b)["gaps"])

    def test_check_scope_must_match(self):
        row = {"issueId": "a", "check": {"scope": "x", "check_id": "id"}}
        snap = {"a": {"version": 3, "scope": "x", "check_id": "id", "digest": "d"}}
        self.assertEqual(_issue(row, snap, {"a"}, set(), {})["basis_kind"], "check_dependencies")
        row["check"]["scope"] = "foreign"
        with self.assertRaises(ValueError):
            _issue(row, snap, {"a"}, set(), {})

    def test_full_failed_command_survives_partial_pass(self):
        b = before()
        failed = dict(id="G", scope="group", status="failed", command="full", digest="1")
        b["prior"]["verification"] = [failed.copy()]
        a = after()
        a["verification"] = [dict(failed, command="part", status="passed"), failed]
        result = trial.reconcile(trial.plan(b), a)
        self.assertEqual(result["priorFailureComparison"][0]["sameCommandStatuses"], ["failed"])
        self.assertIn("verification_failed", result["flags"])

    def test_scope_and_status_for_composite_check(self):
        check = dict(id="ads", scope="s", steps=["sdk", "event"], executor="local_check", required=True)
        step = dict(id="ads", scope="s", steps=["sdk"], status="passed")
        self.assertEqual(trial.missing_steps([check], [step])[0]["missing"], ["event"])
        self.assertFalse(trial.missing_steps([check], [dict(step, steps=["sdk", "event"])]))
        b, a = before(), after()
        b["required"], b["prior"]["verification"] = [check], [step]
        for v in (dict(step, steps=check["steps"], scope="other"),
                  dict(step, steps=check["steps"], status="failed"), step):
            a["verification"] = [v]
            self.assertIn("missing_local_steps", trial.reconcile(trial.plan(b), a)["flags"])

    def test_invalid_receipt_or_changed_command(self):
        p = trial.plan(before())
        for key, value, reason in [
            ("status", "cancelled", "rejected_or_incomplete"), ("rejected", True, "rejected_or_incomplete"),
            ("rule_digest", "later", "rule_mismatch"), ("unknown", 1, "command_exits_need_triage"),
            ("checks", [], "unmatched_items"), ("changed_files", 1, "changed_files"),
            ("checks", [dict(id="a", status="pending_verification")], "status_changes"),
            ("checks", [dict(id="a", status="resolved"), dict(id="z", status="open")], "unmatched_items")]:
            self.assertIn(reason, trial.reconcile(p, dict(after(), **{key: value}))["flags"])
        for key in ("freshness", "after", "output"):
            a = after()
            a["command_evidence"][0][key] = ""
            self.assertIn("command_binding_incomplete", trial.reconcile(p, a)["flags"])
        with self.assertRaises(ValueError):
            trial.reconcile(p, dict(after(), checks=after()["checks"] * 2))


@unittest.skipUnless((trial.ROOT / "Diagnostics/WeeklyCallStudy-20261223/runs.json").exists()
                     and any((trial.ROOT / ".runtime/jambus/tasks").glob("7e2af27d-*/task.json")),
                     "requires private frozen study")
class TestFrozenHistory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = trial.replay()
        cls.rows = {v["id"]: v for v in trial.load()}
        cls.exe = load_paul()

    def test_raw_calls_and_rejected_reports(self):
        s = self.data
        self.assertEqual((s["preCallScreened"], len(s["rounds"]), s["formalCallsSkipped"]), (100, 34, 0))
        self.assertEqual(s["receiptHistory"], {"first": 64, "same": 190, "changed": 70})
        self.assertEqual(s["summary"]["blocker-recheck"]["afterTailBudgetMs"], 7835127)
        self.assertEqual(s["summary"]["nochange"]["afterTailBudgetMs"], 2911937)
        self.assertEqual(s["summary"]["nochange"]["exactHandoffInventory"], ["P32"])
        self.assertEqual(s["summary"]["blocker-recheck"]["sameItemInputs"], 9)
        self.assertEqual(s["summary"]["blocker-recheck"]["noDispatchReceiptCount"], 162)
        self.assertEqual(s["summary"]["blocker-recheck"]["dispatchedItems"], {"model": 157, "retained": 9})
        self.assertEqual(s["paul"]["sixRoundsAfterTailBudgetMs"], 2177643)
        self.assertNotIn("/Users/", json.dumps(s))
        for old, new in [("P17", "P18"), ("P23", "P24")]:
            rejection = s["rounds"][old]["after"]["rejection"]
            self.assertEqual(rejection["reason"], "outside_dispatched_scope")
            self.assertEqual(rejection, s["rounds"][new]["before"]["previousRejection"])

    def test_special_cases(self):
        p = self.data["paul"]
        self.assertEqual(p["P09"]["advertising"][0]["missing"], ["ad_events"])
        self.assertTrue(p["P09"]["advertising"][0]["reportedFull"])
        self.assertEqual({r["case"] for r in p["P16_P17"]["P15Reported"]}, {"day_one", "next_day"})
        self.assertEqual(p["P23"]["owners"], {"retained": 9, "model": 8})
        self.assertEqual(p["P23"]["P22FailedChecks"][0]["sameCommandStatuses"], ["failed"])
        self.assertEqual(p["P31"], dict(statusMatches=22, changedEvidence=13, sameInputs=9,
                                        sameRequestBody=False, requiresFreshReview=True))
        self.assertEqual(p["P32"]["observedAfter"], {"resolved": 18, "pending_verification": 5})
        self.assertEqual(len(p["P32"]["retained"]), 9)
        self.assertEqual(p["P32"]["inventoryBefore"]["pending_verification"], 1)
        self.assertEqual({k: len(v["after"]["extra"]) for k, v in self.data["rounds"].items()
                          if v["before"]["work"] == "item_comparison" and v["after"]["extra"]},
                         {"P24": 1, "P26": 2, "D15": 1, "D22": 1})

    def test_detects_unbound_handoff_or_promotion(self):
        # Only clone the changed branch of the large task archive.
        old = self.exe
        for key, index, field, value in [("implementationAttemptHistory", 5, "beforeSnapshot", {}),
                                         ("evidenceReviewRuns", 2, "checks", []),
                                         ("blockerRecheckHistory", 5, "postAdoptionReconciliation", "changed")]:
            seq = list(old[key])
            seq[index] = dict(seq[index], **{field: value})
            with self.assertRaises(ValueError):
                trial.handoff(dict(old, **{key: seq}), self.rows, self.data["rounds"])
        updated = copy.deepcopy(self.rows["P32"])
        pending = next(i for i in updated["actual"]["issues"] if i["status"] == "pending_verification")
        pending["status"] = "resolved"
        with self.assertRaisesRegex(ValueError, "obligation"):
            trial.handoff(old, dict(self.rows, P32=updated), self.data["rounds"])
