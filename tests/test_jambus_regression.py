"""Static regressions and optional real-source controls (JAMBUS_REGRESSION_ROOT)."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import jambus_regression as checks


class ScenarioTests(unittest.TestCase):
    def test_unknown_inputs_preserve_scenarios_without_claiming_an_outcome(self):
        with tempfile.TemporaryDirectory() as root:
            run = subprocess.run([sys.executable, "-B", checks.__file__, "--worktree", root],
                                 capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 2)
            result = json.loads(run.stdout)
            self.assertEqual(result["status"], "unknown")
            self.assertEqual(set(result["summary"]["unknown"]),
                             {"P10.0", "P36.0", "D06.0", "D11.1", "D18.0", "R10.1"})
            for case in result["cases"]:
                self.assertTrue(case["unavailable"])
                self.assertTrue(case["samples"])
                for row in case["samples"]:
                    self.assertIsNone(row["actual"])
                    self.assertTrue(row["expected"])
                    self.assertTrue(row["input"])
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_recovery_before_and_after_exit_are_independent(self):
        facts = {"throttle_frames_only": True, "home_retries": True, "retry_at_ms": 1000}
        early = {"storage_recovers_ms": 100, "exit_ms": 200, "home_ms": 0, "in_level": True}
        late = dict(early, storage_recovers_ms=300, home_ms=3000)
        for row in early, late:
            self.assertFalse(checks.boundary_run(facts, row)["failure_requests_ad"])
        self.assertTrue(checks.boundary_run(dict(facts, throttle_frames_only=False), early)["failure_requests_ad"])
        self.assertTrue(checks.boundary_run(dict(facts, home_retries=False), late)["failure_requests_ad"])
        self.assertTrue(checks.boundary_run(facts, dict(late, in_level=False))["failure_requests_ad"])

    def test_foreground_excludes_time_suspended_at_callback(self):
        x = {"foreground_ms": 60000, "delay_ms": 5000, "background_ms": 0}
        actual = {"duration_ms": 60000, "native": False}
        self.assertEqual(checks.reward_run(actual, x), {"suppressed": True, "remaining_ms": 5000})
        self.assertEqual(checks.reward_run(actual, dict(x, background_ms=5000))["remaining_ms"], 0)
        self.assertEqual(checks.reward_run(dict(actual, native=True), x)["suppressed"], False)

    def test_install_recovery_does_not_count_repeated_draws(self):
        facts = {"save_in_memory": True, "retry_same_launch": True}
        x = {"primary": False, "backup": False, "draw": 1}
        self.assertEqual(checks.d0_run(facts, x),
                         {"assigned_at_start": True, "exposures": 1, "install_date": 20261221,
                          "group_after_restart": 1})
        self.assertEqual(checks.d0_run(dict(facts, retry_same_launch=False), x)["exposures"], 0)


@unittest.skipUnless(os.getenv("JAMBUS_REGRESSION_ROOT"),
                     "set JAMBUS_REGRESSION_ROOT to the JamBus f655a8ed reference worktree")
class CandidateTests(unittest.TestCase):
    """Read real inputs once. Apply each mutation only in memory, never in the game checkout."""

    @classmethod
    def setUpClass(cls):
        cls.root = Path(os.environ["JAMBUS_REGRESSION_ROOT"])
        cls.raw = {path: checks.read_candidate(cls.root, path) for path in checks.FILES.values()}

    def mutated(self, key, before, after):
        path = checks.FILES[key]
        self.assertIn(before.encode(), self.raw[path])
        files = {**self.raw, path: self.raw[path].replace(before.encode(), after.encode(), 1)}
        with patch.object(checks, "read_candidate", side_effect=lambda root, name: files[name]):
            return checks.evaluate(self.root)

    def test_real_candidate_detects_install_date_and_upgrade_loss(self):
        run = subprocess.run([sys.executable, "-B", checks.__file__, "--worktree", self.root],
                             capture_output=True, text=True, timeout=15)
        self.assertEqual(run.returncode, 1)
        result = json.loads(run.stdout)
        self.assertEqual(result["summary"]["failed"], ["P36.0"])
        self.assertEqual(result["summary"]["unknown"], [])
        samples = next(c["samples"] for c in result["cases"] if c["id"] == "P36.0")
        self.assertEqual({(r["input"]["eligibility_write"], r["input"]["cut"]) for r in samples},
                         {(written, cut) for written in (True, False) for cut in ("after_date", "after_install")})
        for row in samples:
            failed = row["input"]["cut"] == "after_date"
            self.assertEqual(row["status"], "failed" if failed else "passed")
            self.assertEqual(row["actual"]["install_day"], 2 if failed else 1)
            self.assertEqual(row["actual"]["exposures"], 1)
            self.assertEqual(row["actual"]["upgrade"], not failed and row["input"]["version"] == 4)

    def test_source_regressions_do_not_pass(self):
        cases = [
            ("android", "CPlayerPrefs.GetBool(PaulFirstOpenPendingKey) ||", "false ||", "P10.0"),
            ("policy", "frameUpdate && UnityEngine.Time.realtimeSinceStartupAsDouble < s_RetryAt",
             "UnityEngine.Time.realtimeSinceStartupAsDouble < s_RetryAt", "D06.0"),
            ("home", "D0InterstitialProtection.RetryPendingSave(frameUpdate: true);", "", "D11.1"),
            ("shared", "InstallData.D0FirstOpenDayThisLaunch = day;", "", "D18.0"),
            ("helper", "receipt.NativeClosedForegroundSeconds ?? JamAdProtection.ForegroundSeconds",
             "JamAdProtection.ForegroundSeconds", "R10.1"),
        ]
        for key, before, after, label in cases:
            with self.subTest(case=label):
                result = self.mutated(key, before, after)
                self.assertIn(label, result["summary"]["failed"])
                self.assertNotIn(label, result["summary"]["unknown"])
                samples = next(c["samples"] for c in result["cases"] if c["id"] == label)
                self.assertEqual({r["status"] for r in samples}, {"failed", "passed"})

    def test_unrecognized_branch_and_missing_callback_do_not_reuse_green_evidence(self):
        mutated = self.mutated("policy", "RetryPendingSave(frameUpdate);", "return; RetryPendingSave(frameUpdate);")
        self.assertEqual(mutated["summary"]["unknown"], ["D06.0", "D11.1"])
        missing = self.mutated("helper", "RecordRewardCooldown(ad);", "// RecordRewardCooldown(ad);")
        self.assertEqual(missing["summary"]["unknown"], ["R10.1"])
        self.assertNotEqual(missing["inputs_digest"], mutated["inputs_digest"])
        for key in ("keys", "settings"):
            result = self.mutated(key, "game_app_install_date", "other_date")
            self.assertEqual(result["summary"]["unknown"], ["P10.0", "P36.0"])

    def test_concurrent_change_or_missing_checker_invalidates_affected_evidence(self):
        seen = set()

        def read(root, path):
            if path == checks.FILES["boundary_check"]:
                raise FileNotFoundError
            if path == checks.FILES["cooldown"] and path in seen:
                return self.raw[path] + b"\n"
            seen.add(path)
            return self.raw[path]

        with patch.object(checks, "read_candidate", side_effect=read):
            result = checks.evaluate(self.root)
        self.assertEqual(result["summary"]["unknown"], ["D06.0", "D11.1", "R10.1"])
        self.assertEqual(result["summary"]["failed"], ["P36.0"])


if __name__ == "__main__":
    unittest.main()
