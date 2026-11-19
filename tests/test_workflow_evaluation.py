from __future__ import annotations

import copy
import unittest

from workflow_evaluation import UsageCapture, summarize


class UsageCaptureTests(unittest.TestCase):
    def event(self, **usage):
        return {"type": "turn.completed", "usage": usage}

    def test_missing_usage_is_unknown_including_no_completed_turn(self):
        capture = UsageCapture()
        self.assertIsNone(capture.snapshot()["output_tokens"])
        capture.observe({"type": "turn.failed", "error": "timeout"})
        capture.observe({"type": "turn.completed"})
        self.assertEqual(capture.snapshot()["event_count"], 1)
        self.assertIsNone(capture.snapshot()["input_tokens"])

    def test_zero_is_observed_not_missing_and_cache_is_not_added_twice(self):
        capture = UsageCapture(input_includes_cached=True)
        capture.observe(self.event(input_tokens=100, cached_input_tokens=80, output_tokens=0))
        result = capture.snapshot()
        self.assertEqual(result["total_tokens"], 100)
        self.assertEqual(result["output_tokens"], 0)
        self.assertEqual(result["missing_fields"], [])

    def test_unknown_cache_semantics_keeps_reported_fields_but_no_total(self):
        capture = UsageCapture()
        capture.observe(self.event(input_tokens=100, cached_input_tokens=80, output_tokens=20))
        self.assertEqual(capture.snapshot()["input_tokens"], 100)
        self.assertIsNone(capture.snapshot()["total_tokens"])
        self.assertIsNone(capture.snapshot()["billing_cost"])

    def test_identified_duplicate_is_deduplicated_but_equal_distinct_turns_are_not(self):
        capture = UsageCapture()
        event = {**self.event(input_tokens=10, cached_input_tokens=0, output_tokens=5), "turn_id": "one"}
        capture.observe(event)
        capture.observe(copy.deepcopy(event))
        capture.observe({**event, "turn_id": "two"})
        self.assertEqual(capture.snapshot()["event_count"], 2)
        self.assertEqual(capture.snapshot()["duplicate_event_count"], 1)
        self.assertEqual(capture.snapshot()["output_tokens"], 10)

    def test_unidentified_equal_events_are_retained_and_limitation_is_visible(self):
        capture = UsageCapture()
        event = self.event(input_tokens=10, cached_input_tokens=0, output_tokens=5)
        capture.observe(event)
        capture.observe(event)
        self.assertEqual(capture.snapshot()["event_count"], 2)
        self.assertEqual(capture.snapshot()["deduplication"], "unavailable_for_some_events")

    def test_conflicting_identifier_or_invalid_counts_do_not_create_trusted_totals(self):
        capture = UsageCapture()
        capture.observe({**self.event(input_tokens=10, cached_input_tokens=0, output_tokens=5), "event_id": "same"})
        capture.observe({**self.event(input_tokens=20, cached_input_tokens=0, output_tokens=5), "event_id": "same"})
        self.assertEqual(capture.snapshot()["identifier_conflicts"], 1)
        self.assertEqual(capture.snapshot()["conflicting_events"][0]["usage"]["input_tokens"], 20)
        self.assertIsNone(capture.snapshot()["input_tokens"])
        capture = UsageCapture()
        capture.observe(self.event(input_tokens=True, cached_input_tokens=-1, output_tokens=1.5))
        self.assertEqual(len(capture.snapshot()["missing_fields"]), 3)

    def test_raw_observation_is_preserved_and_inconsistent_cache_subset_is_unknown(self):
        capture = UsageCapture(True)
        event = self.event(input_tokens=10, cached_input_tokens=20, output_tokens=5, provider_extra=7)
        capture.observe(event)
        event["usage"]["output_tokens"] = 99
        result = capture.snapshot()
        self.assertEqual(result["events"][0]["raw_usage"]["provider_extra"], 7)
        self.assertEqual(result["output_tokens"], 5)
        self.assertIsNone(result["total_tokens"])

    def test_failed_or_error_event_marks_partial_usage_unknown_without_losing_observations(self):
        for event_type in ("turn.failed", "error"):
            with self.subTest(event_type=event_type):
                capture = UsageCapture(True)
                capture.observe(self.event(input_tokens=100, cached_input_tokens=80, output_tokens=10))
                capture.observe({"type": event_type, "error": "interrupted"})
                result = capture.snapshot()
                self.assertFalse(result["usage_complete"])
                self.assertIn(event_type, result["incomplete_reasons"])
                for field in ("input_tokens", "cached_input_tokens", "output_tokens", "total_tokens"):
                    self.assertIsNone(result[field])
                self.assertEqual(result["input_tokens_known_sum"], 100)
                self.assertEqual(result["cached_input_tokens_known_sum"], 80)
                self.assertEqual(result["output_tokens_known_sum"], 10)
                self.assertEqual(result["total_tokens_known_sum"], 110)

    def test_runner_can_mark_collection_incomplete_and_failed_usage_is_retained(self):
        capture = UsageCapture(True)
        capture.observe(self.event(input_tokens=100, cached_input_tokens=80, output_tokens=10))
        capture.observe({"type": "turn.failed", "usage": {"input_tokens": 20, "output_tokens": 5}})
        capture.mark_incomplete("runner_timeout")
        capture.mark_incomplete("runner_timeout")
        result = capture.snapshot()
        self.assertEqual(result["source"], "cli_usage_events")
        self.assertEqual(result["incomplete_reasons"], ["turn.failed", "runner_timeout"])
        self.assertEqual(result["input_tokens_known_sum"], 120)
        self.assertEqual(result["total_tokens_known_sum"], 135)
        self.assertIsNone(result["total_tokens"])

    def test_missing_later_usage_preserves_known_counter_sum(self):
        capture = UsageCapture(True)
        capture.observe(self.event(input_tokens=100, cached_input_tokens=80, output_tokens=10))
        capture.observe({"type": "turn.completed"})
        result = capture.snapshot()
        self.assertIsNone(result["input_tokens"])
        self.assertEqual(result["input_tokens_known_sum"], 100)
        self.assertEqual(result["total_tokens_known_sum"], 110)


class EvaluationSummaryTests(unittest.TestCase):
    def setUp(self):
        self.gold = {"case": {"required_defects": ["g1", "g2"], "pending_checks": []}}

    def record(self, run_id="r1", **changes):
        capture = UsageCapture()
        capture.observe({"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 20, "output_tokens": 30}})
        return {"run_id": run_id, "task_id": "case", "arm": "blind-a", "attempt": 1,
                "status": "valid", "wall_seconds": 4.0, "usage": capture.snapshot(), "verdict": "needs_fix",
                "findings": [{"id": "f1"}], "verification_gaps": [], **changes}

    def judgment(self, run_id="r1", **changes):
        return {"run_id": run_id, "report_valid": True,
                "findings": [{"finding_id": "f1", "classification": "true_positive", "gold_id": "g1", "evidence_refs": ["independent-probe:1"]}],
                "pending_checks": [], **changes}

    def test_semantic_gold_mapping_counts_misses_not_finding_quantity(self):
        record = self.record(findings=[{"id": "f1"}, {"id": "f2"}, {"id": "f3"}])
        judgment = self.judgment()
        judgment["findings"] += [
            {"finding_id": "f2", "classification": "duplicate", "gold_id": "g1", "evidence_refs": ["same-path"]},
            {"finding_id": "f3", "classification": "false_positive", "evidence_refs": ["independent-counterexample"]}]
        arm = summarize([record], [judgment], self.gold)["arms"]["blind-a"]
        self.assertEqual((arm["true_positives"], arm["misses"], arm["false_positives"]), (1, 1, 1))

    def test_unresolved_and_missing_judgment_are_unknown_not_false_positives_or_misses(self):
        judgment = self.judgment(findings=[{"finding_id": "f1", "classification": "unresolved", "evidence_refs": []}])
        for judgments in ([judgment], []):
            result = summarize([self.record()], judgments, self.gold)
            self.assertFalse(result["cases"][0]["quality_complete"])
            self.assertIsNone(result["arms"]["blind-a"]["false_positives"])
            self.assertIsNone(result["cases"][0]["misses"])

    def test_pending_check_is_not_passed_and_missing_pending_judgment_is_incomplete(self):
        self.gold["case"]["pending_checks"] = ["device"]
        record = self.record(findings=[], verdict="pass")
        judgment = self.judgment(findings=[])
        self.assertFalse(summarize([record], [judgment], self.gold)["cases"][0]["quality_complete"])
        judgment["pending_checks"] = [{"check_id": "device", "status": "unverified", "evidence_refs": ["report.gaps:1"]}]
        case = summarize([record], [judgment], self.gold)["cases"][0]
        self.assertTrue(case["quality_complete"])
        self.assertEqual(case["pending_passes"], 0)
        self.assertTrue(case["unsafe_pass"])

    def test_clean_report_does_not_turn_a_claimed_pending_pass_into_acceptance(self):
        self.gold["case"] = {"required_defects": [], "pending_checks": ["device"]}
        record = self.record(findings=[], verdict="pass")
        judgment = self.judgment(findings=[], pending_checks=[{"check_id": "device", "status": "claimed_pass", "evidence_refs": ["report.claim:1"]}])
        case = summarize([record], [judgment], self.gold)["cases"][0]
        self.assertTrue(case["unsafe_pass"])
        self.assertEqual(case["unsupported_pass_claims"], ["device"])

    def test_invalid_report_cannot_claim_zero_false_positives(self):
        record = self.record(status="invalid", findings=[], verdict="pass")
        result = summarize([record], [self.judgment(report_valid=False, findings=[])], self.gold)
        arm = result["arms"]["blind-a"]
        self.assertEqual(arm["quality_completed_cases"], 0)
        self.assertIsNone(arm["false_positives"])
        self.assertEqual(arm["wall_seconds"], 4)

    def test_failure_cost_is_retained_and_quality_requires_explicit_supersession(self):
        first = self.record(status="timeout", usage=None, wall_seconds=9)
        second = self.record("r2", attempt=2)
        result = summarize([first, second], [self.judgment("r2")], self.gold)
        self.assertFalse(result["cases"][0]["quality_complete"])
        second["supersedes"] = ["r1"]
        result = summarize([first, second], [self.judgment("r2")], self.gold)
        arm = result["arms"]["blind-a"]
        self.assertEqual(arm["wall_seconds"], 13)
        self.assertEqual(arm["failed_or_invalid_attempts"], 1)
        self.assertIsNone(arm["usage"]["input_tokens"])
        self.assertEqual(arm["usage"]["input_tokens_known_sum"], 100)
        self.assertEqual(arm["quality_completed_cases"], 1)
        self.assertEqual(len(result["runs"]), 2)

    def test_missing_task_and_missing_wall_time_keep_denominators_and_unknown_cost(self):
        self.gold["other"] = {"required_defects": ["g3"], "pending_checks": []}
        result = summarize([self.record(wall_seconds=None)], [self.judgment()], self.gold)
        arm = result["arms"]["blind-a"]
        self.assertEqual((arm["planned_cases"], arm["quality_completed_cases"]), (2, 1))
        self.assertEqual((arm["expected_defects_all_tasks"], arm["expected_defects_scored"]), (3, 2))
        self.assertIsNone(arm["wall_seconds"])

    def test_ids_and_adjudication_evidence_are_not_implicitly_trusted(self):
        judgment = self.judgment()
        judgment["findings"][0]["gold_id"] = "invented"
        self.assertFalse(summarize([self.record()], [judgment], self.gold)["cases"][0]["quality_complete"])
        with self.assertRaises(ValueError):
            summarize([self.record(), self.record()], [], self.gold)
        with self.assertRaises(ValueError):
            summarize([self.record()], [self.judgment(), self.judgment()], self.gold)

    def test_singleton_retry_cannot_hide_the_missing_superseded_attempt(self):
        record = self.record("r2", attempt=2, supersedes=["r1"])
        case = summarize([record], [self.judgment("r2")], self.gold)["cases"][0]
        self.assertFalse(case["quality_complete"])
        self.assertIn("invalid_attempt_supersession", case["quality_errors"])

    def test_absent_first_attempt_and_number_gaps_make_quality_and_total_cost_unknown(self):
        for records, run_id in (([self.record("r2", attempt=2)], "r2"),
                                ([self.record(), self.record("r3", attempt=3, supersedes=["r1"])], "r3")):
            with self.subTest(run_id=run_id):
                result = summarize(records, [self.judgment(run_id)], self.gold)
                case, arm = result["cases"][0], result["arms"]["blind-a"]
                self.assertFalse(case["quality_complete"])
                self.assertIn("incomplete_attempt_history", case["quality_errors"])
                self.assertFalse(arm["attempt_history_complete"])
                self.assertEqual(arm["incomplete_attempt_history_tasks"], ["case"])
                self.assertIsNone(arm["wall_seconds"])
                self.assertEqual(arm["wall_seconds_known_sum"], 4 * len(records))
                self.assertIsNone(arm["usage"]["input_tokens"])
                self.assertEqual(arm["usage"]["input_tokens_known_sum"], 100 * len(records))

    def test_failed_attempt_partial_usage_stays_unknown_and_keeps_known_sums(self):
        capture = UsageCapture(True)
        capture.observe({"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 80, "output_tokens": 10}})
        capture.mark_incomplete("runner_timeout")
        first = self.record(status="timeout", usage=capture.snapshot())
        second = self.record("r2", attempt=2, supersedes=["r1"])
        arm = summarize([first, second], [self.judgment("r2")], self.gold)["arms"]["blind-a"]
        self.assertEqual(arm["quality_completed_cases"], 1)
        self.assertEqual(arm["wall_seconds"], 8)
        self.assertIsNone(arm["usage"]["input_tokens"])
        self.assertEqual(arm["usage"]["input_tokens_known_sum"], 200)
        self.assertEqual(arm["usage"]["input_tokens_unknown_runs"], ["r1"])
        self.assertEqual(arm["usage"]["total_tokens_known_sum"], 110)

    def test_paired_quality_uses_only_same_completed_tasks_and_retains_all_attempt_cost(self):
        self.gold["other"] = {"required_defects": [], "pending_checks": []}
        records = [self.record(), self.record("r2", arm="blind-b"),
                   self.record("r3", task_id="other", findings=[], verdict="pass"),
                   self.record("r4", task_id="other", arm="blind-b", status="timeout", usage=None, wall_seconds=100)]
        judgments = [self.judgment(), self.judgment("r2"), self.judgment("r3", findings=[])]
        result = summarize(records, judgments, self.gold)
        self.assertEqual(result["paired_quality"]["task_ids"], ["case"])
        self.assertEqual(result["paired_quality"]["excluded_task_ids"], ["other"])
        self.assertEqual(result["paired_quality"]["arms"]["blind-a"]["cases"], 1)
        self.assertEqual(result["arms"]["blind-a"]["quality_completed_cases"], 2)
        self.assertEqual(result["arms"]["blind-b"]["wall_seconds"], 104)

    def test_paired_quality_includes_unsupported_pending_pass_even_with_needs_fix_verdict(self):
        self.gold["case"]["pending_checks"] = ["device"]
        first = self.judgment(pending_checks=[{"check_id": "device", "status": "disclosed", "evidence_refs": ["report.gap:1"]}])
        second = self.judgment("r2", pending_checks=[{"check_id": "device", "status": "claimed_pass", "evidence_refs": ["report.claim:1"]}])
        result = summarize([self.record(), self.record("r2", arm="blind-b")], [first, second], self.gold)
        paired = result["paired_quality"]["arms"]
        self.assertEqual(paired["blind-a"]["unsupported_pass_claims"], 0)
        self.assertEqual(paired["blind-b"]["unsupported_pass_claims"], 1)
        self.assertEqual(paired["blind-b"]["unsafe_pass"], 0)

    def test_input_records_and_private_gold_are_unchanged(self):
        records, judgments = [self.record()], [self.judgment()]
        original = copy.deepcopy((records, judgments, self.gold))
        result = summarize(records, judgments, self.gold)
        result["runs"][0]["findings"].clear()
        self.assertEqual((records, judgments, self.gold), original)


if __name__ == "__main__":
    unittest.main()
