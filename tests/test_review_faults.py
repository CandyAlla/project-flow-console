"""Run the new client in temporary directories. No production or archived inputs."""
import errno
import hashlib
import json
import subprocess
import unittest
from unittest import mock

from scripts import review_faults as trial


class ReviewFaultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = trial.build()
        cls.rows = cls.report["samples"]

    def test_trials_use_same_candidate_for_boundaries_and_distinct_revisions_for_recurring_faults(self):
        self.assertEqual(self.report["authority"], "none")
        self.assertFalse(self.report["automaticReleaseValidated"])
        self.assertIsNone(self.report["realP0Recall"])
        self.assertEqual(self.report["invalidFixtures"], 0)
        self.assertEqual(self.report["processes"], 212)
        self.assertEqual(self.report["injectedSeverity"], {"P0": 5, "P1": 4})
        self.assertEqual(len(self.rows), 72)
        for case in {row["case"] for row in self.rows}:
            group = [row for row in self.rows if row["case"] == case]
            self.assertEqual(len({row["candidate"] for row in group}), 4)
            for phase in ("control", "first", "fixed", "recurrence"):
                pair = [row for row in group if row["phase"] == phase]
                self.assertEqual({row["input"] for row in pair}, {"trigger", "boundary"})
                self.assertEqual(len({row["candidate"] for row in pair}), 1)
                for row in pair:
                    self.assertEqual(row["trace"]["candidate"], row["candidate"])
                    frozen = json.dumps(row["trace"], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                    self.assertEqual(hashlib.sha256(frozen.encode()).hexdigest(), row["traceSha256"])
                    self.assertEqual(row["expected"] != row["actual"],
                                     phase in ("first", "recurrence") and row["input"] == "trigger")

    def test_two_recovery_sequences_preserve_bytes_on_three_errors_then_retry_once(self):
        sequences = [r["trace"]["events"] for r in self.rows if r["phase"] == "fixed"
                     and r["trace"]["events"][0]["input"][3] == "partial"]
        self.assertEqual(len(sequences), 2)
        for events in sequences:
            self.assertEqual([e["public"]["errno"] for e in events[:3]], [errno.ENOSPC, errno.EIO, errno.EACCES])
            self.assertEqual(events[0]["pendingBytes"], 9)
            self.assertGreater(events[1]["pendingBytes"], 9)
            self.assertEqual([e["public"]["result"] for e in events],
                             ["failed", "failed", "failed", "read", "paid", "read"])
            self.assertEqual(len(set(e["activeSha256"] for e in events[:4])), 1)
            self.assertNotEqual(events[4]["activeSha256"], events[3]["activeSha256"])
            self.assertEqual(events[5]["activeSha256"], events[4]["activeSha256"])
            self.assertEqual(events[5]["durable"]["coins"], 15)
            self.assertEqual(events[5]["durable"]["paid"], ["a"])
            self.assertEqual(events[5]["pendingBytes"], 0)

    def test_incomplete_write_can_actually_corrupt_json_and_crash_the_next_start(self):
        broken = [r for r in self.rows if r["phase"] == "first"
                  and r["trace"]["events"][0]["durable"] is None]
        self.assertEqual(len(broken), 1)
        for event in broken[0]["trace"]["events"][:2]:
            self.assertEqual(event["exit"], 1)
            self.assertEqual(event["public"]["exception"], "json.decoder.JSONDecodeError")

    def test_process_exit_before_and_after_replace_has_different_recovery_and_same_final_wallet(self):
        cases = {row["trace"]["events"][0]["exit"]: row["trace"]["events"] for row in self.rows
                 if row["phase"] == "fixed" and row["trace"]["events"][0]["exit"] in (73, 74)}
        self.assertEqual(set(cases), {73, 74})
        before, after = cases[73], cases[74]
        self.assertGreater(before[0]["pendingBytes"], 0)
        self.assertEqual(after[0]["pendingBytes"], 0)
        self.assertEqual([e[1]["public"]["coins"] for e in (before, after)], [10, 15])
        self.assertEqual([e[2]["public"]["result"] for e in (before, after)], ["paid", "duplicate"])
        self.assertEqual(before[-1]["durable"], after[-1]["durable"])
        self.assertEqual(after[-1]["durable"]["coins"], 15)

    def test_independent_views_do_not_collapse_local_misses_and_unexecuted_defects(self):
        for phase in ("first", "recurrence"):
            summary = self.report["summary"][phase]
            for arm, wanted in (("featureOnly", (4, 2, 3)), ("withDependencies", (6, 2, 1)),
                                ("global", (9, 0, 0))):
                counts = summary[arm]
                self.assertEqual((counts["detected"], counts["missed"], counts["unexaminedDefects"]), wanted)
                self.assertFalse(counts["false_positive"])
            self.assertEqual(summary["withDependencies"]["injectedBySeverity"]["P0"],
                             {"detected": 3, "missed": 2, "not_run": 0})
        for phase in ("control", "fixed"):
            summary = self.report["summary"][phase]
            self.assertEqual(summary["global"]["normal"], 18)
            for counts in summary.values():
                self.assertEqual(counts["normal"] + counts["not_run"], 18)
                self.assertFalse(counts["false_positive"])

    def test_adding_missing_consumer_changes_local_coverage_without_relabeling_the_candidate(self):
        row = next(r for r in self.rows if r["phase"] == "first" and r["target"] == "advert" and r["injected"])
        self.assertEqual(row["checks"]["withDependencies"]["state"], "not_run")
        fixed_graph = {"reward": ["ad_gate"], "ad_gate": ["reward", "advert"]}
        results = trial.compare(trial.encode(row["trace"]), row["candidate"], row["traceSha256"],
                                row["owner"], row["target"], fixed_graph)
        self.assertEqual(results["withDependencies"]["finding"][0], 3)
        self.assertEqual(results["global"]["finding"], row["checks"]["global"]["finding"])
        self.assertEqual(results["featureOnly"]["notRun"], "outside_feature")

    def test_hidden_entitlement_loss_caught_from_disk_without_a_feature_finding(self):
        row = next(r for r in self.rows if r["phase"] == "first" and r["trace"]["seed"].get("pass"))
        self.assertEqual(row["actual"], "saved/4/10 locked/4/10")
        self.assertFalse(row["trace"]["events"][0]["durable"]["member"])
        self.assertEqual(row["checks"]["withDependencies"]["state"], "missed")
        self.assertEqual(row["checks"]["global"]["finding"][0], 1)
        # Neither inspector should get a mutation label or the expected transcript.
        self.assertEqual(set(row["trace"]), {"candidate", "seed", "events"})

    def test_foreign_version_or_changed_observation_is_rejected_before_comparison(self):
        row = self.rows[0]
        raw = trial.encode(row["trace"])
        with mock.patch.object(trial, "feature_check") as local, mock.patch.object(trial, "global_check") as whole:
            for version, data in (("foreign", raw), (row["candidate"], raw + b" ")):
                with self.assertRaises(trial.EvidenceDrift):
                    trial.compare(data, version, row["traceSha256"], row["owner"], row["target"], {})
            local.assert_not_called()
            whole.assert_not_called()

    def test_detector_can_fail_or_raise_false_alarm_without_contaminating_other_check(self):
        case = trial.CASES[0]
        with mock.patch.object(trial, "feature_check", return_value=None):
            faulty = trial.sample(case, "first", False, {})
        self.assertEqual(faulty["checks"]["withDependencies"]["state"], "missed")
        self.assertEqual(faulty["checks"]["global"]["state"], "detected")
        with mock.patch.object(trial, "global_check", return_value=[1, "false alarm"]):
            normal = trial.sample(case, "first", True, {})
        self.assertEqual(normal["checks"]["global"]["state"], "false_positive")
        self.assertEqual(normal["checks"]["withDependencies"]["state"], "normal")
        with mock.patch.object(trial, "global_check", side_effect=TimeoutError):
            partial = trial.sample(case, "first", False, {})
        self.assertEqual(partial["checks"]["global"]["state"], "not_run")
        self.assertEqual(partial["checks"]["withDependencies"]["state"], "detected")

    def test_unexecuted_or_unactivated_fault_is_never_counted_as_successful_detection(self):
        case = trial.CASES[0]
        with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("fixture", 5)):
            timeout = trial.sample(case, "first", False, {})
        with mock.patch.object(trial, "candidate", return_value=trial.CLIENT.encode()):
            inactive = trial.sample(case, "first", False, {})
        for sample in (timeout, inactive):
            self.assertIn("invalid", sample)
            self.assertTrue(all(value["state"] == "not_run" for value in sample["checks"].values()))
