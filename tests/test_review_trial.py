"""Offline synthetic controls. No project, model, or task controller required."""
import unittest
from unittest.mock import patch

from scripts import review_trial as trial


def history(call, *, kind="review", decision="needs_fix", rejected=False):
    return {
        "id": call, "task": "task", "stage": kind, "status": "completed",
        "decision": "rejected" if rejected else decision, "reported_decision": decision,
        "rejected": rejected, "receipt_sha256": "fixture", "commands": [],
        "expected_failed": 0, "expected_unknown": 0,
    }


def grade(key, priority, rejected=False):
    return {"key": key, "grade": priority, "raw": "P2", "reference": key + "-ref",
            "file": "path", "rejected": rejected}


def review_bodies(grades, closed=()):
    return {"findings": [{} for _ in grades],
            "finding_resolutions": [{"status": "resolved", "finding_id": key + "-ref",
                                     "evidence_refs": ["record"]} for key in closed]}


class ReviewTrialTest(unittest.TestCase):
    def test_known_severe_immediate_and_minor_archived_across_scopes(self):
        for phase in ("day", "night"):
            for scope in ("feature", "dependency", "merged"):
                for value, action in [("P0", "repair_now"), ("P1", "repair_now"),
                                      ("P2", "archive"), ("P3", "archive")]:
                    self.assertEqual(trial.route_finding(value, phase=phase, scope=scope), action)
        self.assertEqual(trial.route_finding("P3", unresolved=True), "repair_now")
        self.assertEqual(trial.route_finding("P2", urgent=True), "repair_now")
        self.assertEqual(trial.route_finding(None, scope="merged"), "night_review")
        self.assertEqual(trial.route_finding(None, scope="merged", phase="night"), "hold_unknown")
        self.assertEqual(trial.route_finding("p1"), "hold_unknown")
        self.assertEqual(trial.route_finding("P2", scope="unknown"), "hold_unknown")

    def test_mixed_batch_kept_and_missing_resolution_cannot_be_dropped(self):
        rows = [history("A1"), history("A2", kind="execution"), history("A3"),
                history("A4", kind="execution")]
        grades = {"A1.0": grade("A1.0", "P1"), "A1.1": grade("A1.1", "P3"),
                  "A3.0": grade("A3.0", "P2")}
        bodies = {"A1": review_bodies([1, 2]), "A2": {"changed_files": ["path"]},
                  "A3": review_bodies([1], ["wrong"]), "A4": {}}
        runs = {r["id"]: {"kind": "review" if r["stage"] == "review" else "client"} for r in rows}
        result, items = trial._reviews(rows, bodies, runs, grades)
        self.assertEqual([r["lane"] for r in result], ["day"] * 4)
        self.assertEqual(items["A1.1"]["action"], "archive")
        bodies["A3"] = review_bodies([1], ["A1.0"])
        result, _ = trial._reviews(rows, bodies, runs, grades)
        self.assertEqual([r["lane"] for r in result], ["day", "day", "day", "archive"])

    def test_rejected_severe_requires_direct_confirmation_even_with_same_file_edit(self):
        rows = [history("A1", rejected=True), history("A2", kind="execution"), history("A3"),
                history("A4", kind="execution"), history("A5", kind="blocker-recheck")]
        grades = {"A1.0": grade("A1.0", "P1", rejected=True), "A3.0": grade("A3.0", "P3")}
        bodies = {"A1": review_bodies([1]), "A2": {"changed_files": ["path"]},
                  "A3": review_bodies([1]), "A4": {}, "A5": {}}
        runs = {r["id"]: {"kind": "client" if r["stage"] == "execution" else r["stage"]} for r in rows}
        with self.assertRaisesRegex(ValueError, "unresolved negative"):
            trial._reviews(rows, bodies, runs, grades)
        bodies["A5"]["checks"] = [{"id": "A1.0-ref", "status": "resolved", "evidence": ["e"]}]
        result, _ = trial._reviews(rows, bodies, runs, grades)
        self.assertEqual(result[0]["reason"], "rejected_leads_only")
        self.assertEqual(result[3]["conditional_on_recheck"], {"A1.0": "A5"})
        self.assertEqual(result[4]["lane"], "day")

    def test_night_then_conditional_repairs_keep_submission_and_technical_checks(self):
        rows = [history("A1", decision="pass"), history("A2"), history("A3", kind="execution"),
                history("A4", kind="blocker-recheck"), history("A5"), history("A6", kind="execution"),
                history("A7", decision="pass")]
        bodies = {"A1": review_bodies([]), "A2": review_bodies([1]),
                  "A3": {"changed_files": ["path"]}, "A4": {}, "A5": review_bodies([1], ["A2.0"]),
                  "A6": {}, "A7": dict(review_bodies([]), external_chain_review={"request": 1})}
        runs = {r["id"]: {"kind": "client" if r["stage"] == "execution" else r["stage"]} for r in rows}
        grades = {"A2.0": grade("A2.0", "P1"), "A5.0": grade("A5.0", "P2")}
        result, evidence = trial._reviews(rows, bodies, runs, grades)
        self.assertEqual([r["lane"] for r in result],
                         ["day", "night_review", "next_day", "day", "next_day", "archive", "day"])
        self.assertEqual(result[-1]["scope"], "commit_chain")
        self.assertEqual(evidence["A2.0"]["action"], "repair_now")
        self.assertEqual(evidence["A5.0"]["action"], "archive")

    def test_minor_chain_cannot_hide_later_severe_issue(self):
        rows = [history("A1"), history("A2")]
        runs = {r["id"]: {"kind": "review"} for r in rows}
        with self.assertRaisesRegex(ValueError, "severe issue"):
            trial._reviews(rows, {"A1": review_bodies([1]), "A2": review_bodies([1])}, runs,
                           {"A1.0": grade("A1.0", "P2"), "A2.0": grade("A2.0", "P0")})

    def test_grade_change_requires_exact_detail_and_explicit_duplicate(self):
        def raw(detail):
            return {"title": "private", "detail": detail, "severity": "P2", "file": "path", "line": 9}
        bodies = {"A1": {"findings": [raw("one")]}}
        oracle = [{"key": "A1.0", "grade": "P1", "detail": "other"}]
        with self.assertRaisesRegex(ValueError, "different finding"):
            trial._grade([history("A1")], bodies, oracle, None)
        oracle[0]["detail"] = "one"
        items = trial._grade([history("A1")], bodies, oracle, None)
        self.assertEqual(items["A1.0"]["grade"], "P1")
        bodies["A1"]["findings"].append(raw("two"))
        with self.assertRaisesRegex(ValueError, "unmatched finding"):
            trial._grade([history("A1")], bodies, oracle, None)

    def test_duplicate_handoff_must_match_original_same_location(self):
        def finding(detail, severity="P3"):
            return {"title": "handoff", "detail": detail, "severity": severity, "file": "file", "line": 7}
        bodies = {"D06": {"findings": [finding("a"), finding("b"), finding("c")]},
                  "D07": {"findings": [finding("d", "P2"), finding("e")]}}
        oracle = [{"key": f"{call}.{i}", "detail": f["detail"], "grade": f["severity"]}
                  for call, body in bodies.items() for i, f in enumerate(body["findings"]) if f["detail"] != "c"]
        ids = {trial._finding_id(f): str(i) for i, f in enumerate(bodies["D06"]["findings"])}
        rows = [history("D06", rejected=True), history("D07")]
        with patch.object(trial, "_rejected_questions", return_value=ids):
            self.assertEqual(trial._grade(rows, bodies, oracle, None)["D06.2"]["alias"], "D07.1")
            bodies["D07"]["findings"][1]["line"] += 1
            with self.assertRaisesRegex(ValueError, "unmatched finding"):
                trial._grade(rows, bodies, oracle, None)

    def test_no_double_count_or_repricing_cancellation(self):
        rows, runs, old, handoffs = [], {}, {}, {}
        for n, lane in enumerate(["day", "archive", "night_review", "next_day", "day"]):
            key = f"A{n}"
            rows.append(dict(id=key, lane=lane, task="A", review=n in (0, 2), repair=n in (1, 3),
                             status="completed" if n < 4 else "cancelled"))
            runs[key] = dict(ms=5000, after=1200, launch=100, live=3700)
            old[key] = dict(ms=5000, after=1200, clock_after=1300, all30_ms=33800 if n < 4 else 5000)
            handoffs[key] = dict(task="A", type="same", original=dict(ended=1300, outside=160, backend=100))
        trial._price(rows, runs, old, handoffs, 2000)
        totals = trial._totals(rows, runs)
        self.assertEqual(rows[-1]["budget_ms"], 5000)
        self.assertEqual(rows[0]["wall_tail_delta_ms"], 100)
        self.assertEqual(totals["day"]["ms"], 10800)
        self.assertEqual(totals["day_with_next_ms"], 16600)
        self.assertEqual(totals["tail_saving_ms"], -3200)
        self.assertEqual(totals["review_work_shifted_ms"], 17400)
        self.assertEqual(totals["day_saving_ms"], 14200)
        self.assertEqual(totals["routine_handoffs_original_ms"], 300)
        runs["A1"]["ms"] += 10
        with self.assertRaisesRegex(ValueError, "inconsistent activity"):
            trial._price(rows, runs, old, handoffs, 2000)

    def test_one_shared_night_with_distinct_measured_and_estimated_cost(self):
        pack = {"plans": {"A": {}, "B": {}}}
        data = {"start_ns": 1, "end_ns": 2000001, "findings": []}
        checks = {"timings_ms": {"W": 2}, "reflog": {"night": ["version", ["A", "B"]]},
                  "findings": []}
        result = trial._night(pack, data, checks, [3, 7], {"A", "B"}, 5, 10)
        self.assertEqual(result["budget_ms"], 22)
        self.assertEqual(result["measured_body_with_budget_ms"], 14)
        self.assertFalse(result["same_as_day_candidate"])
        data["end_ns"] += 1000000
        with self.assertRaisesRegex(ValueError, "clock mismatch"):
            trial._night(pack, data, checks, [3, 7], {"A", "B"}, 5, 10)
