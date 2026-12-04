"""Check the attribution against hand-computed task timelines."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone

import measure_cohort as cohort


BASE = datetime(2026, 12, 1, tzinfo=timezone.utc)


def at(seconds):
    return (BASE + timedelta(seconds=seconds)).isoformat()


def blocker(identity, times):
    keys = ("detectedAt", "dispatchedAt", "evidenceReadyAt", "resumedAt")
    return {"taskId": "task", "id": identity, "checkId": identity, "codeDigest": "rev",
            **{key: at(value) if value is not None else None for key, value in zip(keys, times)}}


def task(rows):
    return {"id": "task", "title": "case", "createdAt": at(0), "plan": {},
            "events": [{"time": at(0), "kind": "info", "message": "任务已创建"},
                       {"time": at(120), "kind": "ok", "message": "Plan 执行与 Code Review 已完成，等待人工验收。"}],
            "execution": {"blockerHandoffs": rows},
            "knowledgeUsage": {"runs": [{"createdAt": at(55), "updatedAt": at(65), "status": "completed"}]}}


def span(start, end):
    return {"startedAt": at(start), "endedAt": at(end)}


def full_history(*sleep):
    return {"coverage": [span(0, 120)], "sleep": list(sleep)}


class CohortWaitTests(unittest.TestCase):
    def test_same_stage_union_cross_stage_overlap_and_excluded_calls(self):
        t = task([blocker("A", [10, 30, 50, 90]), blocker("B", [20, 40, 80, 100]),
                  blocker("unknown dispatch", [0, None, None, None])])
        # Mac sleep (60..75) overlaps the AI call (55..65) by five seconds.
        row = cohort.measure(t, BASE + timedelta(seconds=120), full_history(span(60, 75)))
        self.assertEqual(row["awakeSeconds"], 105)
        self.assertEqual(row["waitingSeconds"], 100)
        self.assertEqual(row["waitingBreakdownMs"], {"dispatch": 20000, "collection": 10000, "resume": 20000,
                                                     "overlappingStages": 20000, "unattributed": 30000})

    def test_unknown_middle_point_only_supports_complete_subinterval(self):
        t = task([blocker("correction", [10, None, 95, 135])])
        row = cohort.measure(t, BASE + timedelta(seconds=120), full_history())
        self.assertEqual(row["waitingBreakdownMs"], {"dispatch": 0, "collection": 0, "resume": 25000,
                                                     "overlappingStages": 0, "unattributed": 85000})
        self.assertEqual(sum(row["waitingBreakdownMs"].values()), row["waitingSeconds"] * 1000)

    def test_overlapping_segments_round_to_original_task_total(self):
        t = task([blocker("A", [0, 10.0006, 20.0012, 30.0018]), blocker("B", [50.0024, 51.003, 51.0036, 55])])
        row = cohort.measure(t, BASE + timedelta(seconds=120), full_history())
        self.assertEqual(sum(row["waitingBreakdownMs"].values()), 110000)
        self.assertEqual(row["waitingBreakdownMs"]["overlappingStages"], 0)

    def test_gap_within_task_excludes_only_the_affected_task(self):
        history = {"coverage": [span(0, 80), span(81, 120)], "sleep": []}
        first = task([])
        first["events"][-1]["time"] = at(75)
        cutoff = BASE + timedelta(seconds=120)
        self.assertEqual(cohort.measure(first, cutoff, history)["status"], "measured")
        excluded = cohort.measure(task([]), cutoff, history)
        self.assertEqual(excluded["status"], "incomplete_power_coverage")
        self.assertEqual(excluded["powerCoverageGaps"], [span(80, 81)])
        self.assertNotIn("waitingSeconds", excluded)

    def test_read_failure_preserves_only_archived_coverage_without_writing(self):
        with TemporaryDirectory() as tmp, patch.object(cohort.subprocess, "run", side_effect=PermissionError):
            archive = Path(tmp) / "handoff-power-history.json"
            self.assertEqual(cohort.read_power_history(Path(tmp)), {"coverage": [], "sleep": []})
            archive.write_text(json.dumps({"coverage": [span(0, 120)], "sleep": [span(50, 55)]}))
            before = archive.read_bytes()
            history = cohort.read_power_history(Path(tmp))
            self.assertEqual(history, full_history(span(50, 55)))
            self.assertEqual(archive.read_bytes(), before)

    def test_rotated_log_extends_saved_history_without_joining_an_unknown_gap(self):
        with TemporaryDirectory() as tmp, patch.object(cohort.subprocess, "run"), \
                patch.object(cohort.handoff_power_history, "_snapshot",
                             return_value={"coverage": [span(60, 120)], "sleep": [span(90, 95)]}):
            archive = Path(tmp) / "handoff-power-history.json"
            archive.write_text(json.dumps({"coverage": [span(0, 50)], "sleep": [span(20, 23)]}))
            history = cohort.read_power_history(Path(tmp))
            self.assertEqual(history["sleep"], [span(20, 23), span(90, 95)])
            self.assertEqual(cohort.coverage_gaps(history["coverage"], BASE, BASE + timedelta(seconds=120)),
                             [span(50, 60)])


if __name__ == "__main__":
    unittest.main()
