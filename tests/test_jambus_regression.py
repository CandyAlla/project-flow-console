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
from scripts import jambus_regression_history as history


class ScenarioTests(unittest.TestCase):
    def test_unknown_inputs_preserve_scenarios_without_claiming_an_outcome(self):
        with tempfile.TemporaryDirectory() as root:
            run = subprocess.run([sys.executable, "-B", checks.__file__, "--worktree", root],
                                 capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 2)
            result = json.loads(run.stdout)
            self.assertEqual(result["status"], "unknown")
            self.assertEqual(set(result["summary"]["unknown"]),
                             {"P10.0", "P36.0", "D06.0", "D11.1", "D18.0", "R10.1", "R19.0"})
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

    def test_rounding_and_read_tolerance_are_distinct(self):
        old = dict(duration=60, persists=True, clamps=False, tolerance=0)
        fixed = dict(old, clamps=True, tolerance=1e-9)
        for stop, legacy in [(37.0, 60), (37.4, 0), (90.001, 60), (90.002, 0), (100.0000003, 0)]:
            trace = {}
            event = dict(lostFocusAt=stop)
            result = checks.restart_run(old, event, trace=trace)
            self.assertEqual(result["restored"], legacy)
            self.assertEqual(trace["savedSeconds"] > 60, legacy == 0)
            self.assertEqual(result["sameProcessSuppressed"], [True, True, True, False])
            result = checks.restart_run(fixed, event, trace=trace)
            self.assertEqual(trace["savedSeconds"], 60)
            self.assertEqual(result["restartSuppressed"], [True, True, True, False])
        for saved, expected in [(40, 40), (60.000000000000014, 60), (60 + 1e-9, 60), (60 + 1.01e-9, 0), (61, 0)]:
            self.assertEqual(checks.restart_run(fixed, {"legacySeconds": saved})["restored"], expected)
            fresh = dict(fixed, persists=False)
            self.assertEqual(checks.restart_run(fresh, {"legacySeconds": saved})["restored"], 0)

    def test_same_process_and_restart_are_independent(self):
        same_inputs = []
        for policy in ("carry", "clear"):
            rows = list(checks.restart_samples(policy))
            same_inputs.append([x for x, _ in rows])
            for x, expected in rows:
                if "lostFocusAt" in x:
                    self.assertEqual(expected["sameProcessSuppressed"], [True, True, True, False])
                    self.assertEqual(expected["restartSuppressed"][0], policy == "carry")
        self.assertEqual(same_inputs[0], same_inputs[1])

    def test_unknown_version_is_not_a_verified_fix(self):
        unseen = {"status": "unknown"}
        self.assertEqual(history.describe("R19", [{"status": "failed"}, unseen]), "insufficient_evidence")
        clear = {"status": "passed", "facts": {"rule": "clear"}}
        self.assertEqual(history.describe("R19", [{"status": "failed"}, unseen, clear]), "no_verified_carry_fix")

    @unittest.skipUnless((history.ROOT / "Diagnostics/AlertReplay-20261224/q8/2/src.json").is_file(),
                         "sealed study packets not installed")
    def test_original_source_reproduces_both_historical_failures(self):
        original = history.replay(None, "R19", "R19")
        self.assertEqual(original["summary"]["closedWhileUnfocused"], {"tested": 10, "failed": 6})
        observed = {(s["input"]["sdk"], s["input"]["lostFocusAt"]) for s in original["samples"]
                    if s["scenario"] == "closedWhileUnfocused" and s["mismatches"]}
        self.assertEqual(observed, {(sdk, at) for sdk in ("Android AdMob", "iOS MAX")
                                   for at in (37.4, 90.002, 100.0000003)})
        paul = history.replay(None, "P36", "P36")
        self.assertEqual(paul["summary"], {"after_date": {"tested": 24, "failed": 24},
                                          "after_install": {"tested": 24, "failed": 0}})
        for sample in paul["samples"]:
            if sample["scenario"] == "after_date":
                self.assertIn("first", sample["mismatches"])
                self.assertEqual("install_day" in sample["mismatches"], sample["input"]["daysUntilRelaunch"] > 0)
                self.assertEqual("upgrade" in sample["mismatches"], sample["input"]["version"] == 4)


@unittest.skipUnless(os.getenv("JAMBUS_REGRESSION_ROOT"),
                     "set JAMBUS_REGRESSION_ROOT to the JamBus reference worktree")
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

    def test_review_snapshot_matches_standalone_diagnostics(self):
        import candidate_observation
        if not (self.root / ".git").exists():
            self.skipTest("snapshot restore requires a Git checkout")
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            task = {}
            candidate_observation.observe(folder, "jambus", self.root, "trial", "review", "before", task)
            self.assertEqual(task, {})
            result = json.loads((folder / "jambus-regression-trial.json").read_text())
            self.assertIs(result.pop("advisory"), True)
            self.assertTrue(result.pop("snapshotId"))
            self.assertEqual(result.pop("runId"), "trial")
            self.assertEqual(result, checks.evaluate(self.root))
            self.assertIn("R19.0", result["summary"]["passed"])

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
        self.assertEqual(missing["summary"]["unknown"], ["R10.1", "R19.0"])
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
        self.assertEqual(result["summary"]["unknown"], ["D06.0", "D11.1", "R10.1", "R19.0"])
        self.assertEqual(result["summary"]["failed"], ["P36.0"])

    def test_reward_plan_and_restart_entry_drift_are_inconclusive(self):
        for key, before, after in [
            ("reward_plan", "重新启动就清零", "规则已变更"),
            ("max_reward", "QueueMaxClose(adInfo?.DisplayIdentifier,", "QueueChanged(adInfo?.DisplayIdentifier,"),
            ("clock", "Clock.Stop();", "Clock.Reset();"),
            ("cooldown", "m_Deadline = deadline;", "m_Deadline = 0;"),
            ("prefs", "MMKV.SaveDouble(key, value);", "return;"),
        ]:
            with self.subTest(key=key):
                result = self.mutated(key, before, after)
                self.assertIn("R19.0", result["summary"]["unknown"])
                self.assertTrue(all(r["actual"] is None for case in result["cases"] if case["id"] == "R19.0"
                                    for r in case["samples"]))

    def test_real_candidate_session_only_discards_legacy_balance(self):
        result = checks.evaluate(self.root)
        case = next(c for c in result["cases"] if c["id"] == "R19.0")
        self.assertEqual(case["status"], "passed")
        self.assertEqual(case["facts"]["rule"], "clear")
        self.assertFalse(case["facts"]["persists"])
        for sample in case["samples"]:
            self.assertEqual(sample["actual"]["restored"], 0)
            if "sdk" in sample["input"]:
                self.assertEqual(sample["actual"]["sameProcessSuppressed"], [True, True, True, False])
                self.assertEqual(sample["actual"]["restartSuppressed"], [False]*4)

    def test_real_fix_and_later_policy_change_use_identical_trigger_rows(self):
        if not (self.root / ".git").exists():
            self.skipTest("historical Git objects require a JamBus checkout")
        fixed, _, changed = history.COMMITS["R19"]
        prior = history.replay(self.root, "R19", fixed)
        revised = history.replay(self.root, "R19", changed)
        self.assertEqual(prior["status"], "passed")
        self.assertEqual(revised["status"], "passed")
        self.assertEqual([row["input"] for row in prior["samples"]], [row["input"] for row in revised["samples"]])
        for row, other in zip(prior["samples"], revised["samples"]):
            if row["scenario"] == "closedWhileUnfocused":
                self.assertEqual(row["trace"]["savedSeconds"], 60)
                self.assertEqual(row["actual"]["restored"], 60)
                self.assertIsNone(other["trace"]["savedSeconds"])
                self.assertEqual(other["actual"]["restored"], 0)


if __name__ == "__main__":
    unittest.main()
