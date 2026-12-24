"""Independent controls for the diagnostic review trial. No runner or historical commands."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import review_trial_cases as trial
from scripts.review_trial_history import Archive, FIRST, project


class TrialTests(unittest.TestCase):
    def test_mixed_priorities_low_priority_only_and_non_business_holds(self):
        mixed = trial.classify_batch(["P3", "P0", "P1", "P2"], "v2", "v2", True)
        self.assertEqual(mixed["actions"], ["archive", "repair_now", "repair_now", "archive"])
        self.assertTrue(mixed["businessRepair"])
        low = trial.classify_batch(["P2", "P3"], "v2", "v2", True)
        self.assertEqual(low["actions"], ["archive", "archive"])
        self.assertFalse(any(low[k] for k in ("businessRepair", "authorizationHold", "versionHold")))
        outdated = trial.classify_batch(["P2"], "v2", "v1", False)
        self.assertFalse(outdated["businessRepair"])
        self.assertTrue(outdated["authorizationHold"] and outdated["versionHold"])
        self.assertTrue(trial.classify_batch(["?"], "v2", "v2", True)["unclassified"])

    def test_probes_observe_failure_not_the_mutation_label(self):
        with self.assertRaises(TypeError):
            trial.exercise("reward", "unsafe_callback")
        self.assertEqual(trial.exercise("reward", "intact"), {"coins": 0})
        self.assertEqual(trial.exercise("save", "premature_replace"), {"restored": None})
        self.assertEqual(trial.exercise("save", "intact")["restored"], {"level": 24, "coins": 9})
        self.assertTrue(trial.exercise("progress", "lost_unlock")["cycle"])
        self.assertEqual(trial.exercise("progress", "intact")["progress"], "next_level")
        self.assertEqual(trial.exercise("cooldown", "consume_early"), {"shown": [10, 20]})
        self.assertEqual(trial.exercise("cooldown", "intact"), {"shown": [20]})
        self.assertEqual(trial.grade({"shown": [20]}, {"shown": [10, 20]}), "P1")
        self.assertIsNone(trial.grade({"caption": ""}, {"caption": ""}))

    def test_day_dependency_and_merged_only_faults_are_not_silent_passes(self):
        results = trial.evaluate_injections()
        day, repaired, replay, merged = (results[k] for k in ("first", "repair", "relapse", "merged"))
        self.assertEqual(day["injectedP0"], 3)
        self.assertEqual(day["counts"], dict(detected=6, missed=0, falsePositives=0, normal=6, notRun=2))
        self.assertEqual(day["unexaminedSevere"], ["colour"])
        self.assertEqual(repaired["counts"]["normal"], 12)
        self.assertEqual(repaired["counts"]["detected"], 0)
        self.assertEqual(replay["counts"], day["counts"])
        self.assertEqual(merged["counts"]["detected"], 7)
        self.assertEqual(merged["counts"]["normal"], 7)
        self.assertEqual(merged["counts"]["notRun"], 0)
        actions = {v["feature"]: v["action"] for v in merged["checks"] if v["sample"] == "candidate"}
        self.assertEqual(actions, dict(reward="repair_now", save="repair_now", progress="repair_now",
                                      cooldown="repair_now", colour="repair_now", debug="archive", caption="archive"))
        without = trial.evaluate_injections(dependencies={})["first"]
        self.assertCountEqual(without["unexaminedSevere"], ["cooldown", "colour"])
        # Even a cycle in the impact graph must terminate and retain downstream checks.
        cyclic = trial.evaluate_injections(dependencies={"reward": {"ad"}, "ad": {"cooldown", "reward"}})
        self.assertEqual(cyclic["first"]["counts"], day["counts"])

    def test_wrong_routing_and_broken_detector_are_detected_independently(self):
        bypass = trial.evaluate_injections(router=lambda *args, **kw: "archive")
        self.assertEqual(bypass["first"]["counts"]["detected"], 6)
        self.assertCountEqual(bypass["first"]["unsafeRoute"], ["reward", "progress", "save", "cooldown"])
        with patch.object(trial, "grade", return_value=None):
            failed = trial.evaluate_injections()["merged"]
            self.assertEqual(failed["counts"]["missed"], 7)
        with patch.object(trial, "grade", return_value="P1"):
            self.assertEqual(trial.evaluate_injections()["repair"]["counts"]["falsePositives"], 12)

    def test_absent_or_foreign_blind_keys_are_not_hits(self):
        result = trial.score(["P10.0", "P10.1"], ["P10.1", "P10.1"])
        self.assertEqual(result["hits"], 1)
        self.assertEqual(result["missed"], ["P10.0"])
        self.assertIn("D18.0", result["outsideCohort"])
        self.assertIsNone(result["falsePositives"])
        with self.assertRaises(ValueError):
            trial.score(["P10.0"], ["P10.1"])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.html"
            path.write_text("<table><tr></tr></table>")
            with self.assertRaises(ValueError):
                trial.reported_repeats(path)

    def test_changed_inputs_do_not_validate_against_their_own_answers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / FIRST / "manifest.json"
            path.parent.mkdir(parents=True)
            path.write_text('{"oracle":"newly-invented"}')
            with self.assertRaisesRegex(ValueError, "changed study input"):
                Archive(tmp)

    def test_same_case_changes_with_source_and_missing_branch_fails_closed(self):
        name = "StrategyAdmobReward"
        source = "private async void OnAdLoaded(int i) { await UniTask.SwitchToMainThread(); }"
        self.assertEqual(project("P10.1", {name: source})[0][1:], (False, True))
        edited = source.replace("}", "bool expired=Time.realtimeSinceStartupAsDouble>deadline; }")
        self.assertEqual(project("P10.1", {name: edited})[0][1:], (False, False))
        self.assertEqual(project("P27.0", {name: edited})[0][1:], (True, False))
        with self.assertRaises(ValueError):
            project("P10.1", {name: "// await UniTask.SwitchToMainThread();"})


@unittest.skipUnless((trial.ROOT / "Diagnostics" / FIRST / "oracle.json").is_file(), "private archive absent")
class ArchiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = trial.build(trial.ROOT / "Diagnostics")

    def test_16_old_triggers_with_controls_14_comparisons_two_not_run(self):
        history = self.result["history"]
        self.assertEqual(len(history["reproduced"]), 16)
        self.assertEqual(history["recheckMatches"], 14)
        self.assertEqual(history["noRecheck"], ["P36.0", "R19.0"])
        self.assertEqual(history["recheckDifferences"], [])
        for item in history["cases"]:
            probes = item["reportedVersion"]["checks"]
            self.assertEqual({v["difference"] for v in probes}, {True, False})
            if item["recheck"]["state"] != "not_run":
                self.assertEqual([(v["input"], v["expected"]) for v in probes],
                                 [(v["input"], v["expected"]) for v in item["recheck"]["checks"]])
        self.assertEqual(self.result["policy"]["gradeCounts"], {"P1": 16, "P2": 9, "P3": 3})
        self.assertEqual(self.result["policy"]["actions"], {"repair_now": 16, "archive": 12})

    def test_blind_scores_do_not_count_probes_or_other_night_version(self):
        d = self.result["discovery"]
        self.assertEqual(d["continuityFirst"]["b"]["hits"], 8)
        self.assertEqual(d["followup"]["accepted"]["hits"], 10)
        self.assertEqual(d["retrospectiveUnion"]["combined"]["missed"], ["D06.0", "R10.1"])
        self.assertEqual(d["dayCounterfactual"]["D18.0"], "放行候选可复现，白天漏检")
        self.assertFalse(d["night"]["sameDayCandidate"])
        self.assertIsNone(d["night"]["sameVersionDetected"])
        self.assertIsNone(d["realP0Recall"])
        self.assertEqual(self.result["authority"], "none")
        self.assertFalse(self.result["automaticReleaseValidated"])
