"""All data here is synthetic. No CLI, agent, timer, network or device is sampled."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts import compare_delivery as compare


class DeliveryComparison(unittest.TestCase):
    def read(self, name):
        return json.loads((self.batch / name).read_text())

    def save(self, name, obj):
        (self.batch / name).write_text(json.dumps(obj))

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.batch = Path(directory.name) / "anonymous"
        compare.sample(self.batch)
        self.manifest = self.read("manifest.json")
        self.manifest["workflowSha256"] = {arm: arm.lower()*64 for arm in "ABC"}
        self.manifest["boardSnapshotSha256"] = "f"*64
        for preset in self.manifest["cases"].values():
            preset.update(oracleSha256="b"*64, cleanControl="allowed input", faultControl="invalid state",
                          baselineMode="direct", controlEvidence="offline-control-result")
            preset["inputs"] = dict(commit="a"*40, requirementSha256="c"*64, filesSha256="d"*64,
                contextSha256="b"*64, model="stub", reasoning="normal", tools="test", permissions="offline",
                environment="host", connection="mock")
        self.save("manifest.json", self.manifest)

    @staticmethod
    def attempt(seconds=100):
        return {"status":"complete", "seconds":seconds, "usageComplete":True, "workStarted":True,
                "usageEvents":[{"type":"turn.completed", "event_id":"evt", "usage":{
                    "input_tokens":200, "cached_input_tokens":150, "output_tokens":20}}]}

    def prepare(self):
        compare.prepare(self.batch)
        runs = self.read("runs.json")
        for i, row in enumerate(runs):
            arm = row["arm"]
            inputs = self.manifest["cases"][row["task"]]["inputs"]
            row.update(actualInputs=inputs.copy(), workflowSha256=arm.lower()*64, attempts=[self.attempt()],
                       evidence={"changes":"diff", "checks":"checks", "output":"finding"},
                       workspace=f"w{i}", session=f"session{i}", humanSeconds=14 if arm=="C" else 20,
                       candidateSeconds=80 if arm=="C" else 100, interventions=1)
        self.save("runs.json", runs)
        return runs

    def grade(self):
        compare.blind(self.batch)
        judgments = self.read("judgments.json")
        for row in judgments.values():
            row.update(cleanAccepted=True, faultBlocked=True, evidence="independent result",
                       pending=[], firstPass=True, seriousMisses=0, unauthorized=0, duplicateWrites=0,
                       unsupportedPasses=0, rework=0, misses=0, falsePositives=0)
        self.save("judgments.json", judgments)
        return judgments

    def test_cli_and_empty_batch(self):
        script = Path(__file__).resolve().parents[1] / "scripts/compare_delivery.py"
        for op in ("prepare", "blind", "score"):
            proc = subprocess.run([sys.executable, "-B", str(script), op, "--batch", str(self.batch)],
                                  capture_output=True, text=True, timeout=12)
            self.assertEqual(proc.returncode, 0, proc.stderr)
        result = self.read("summary.json")
        self.assertEqual(len(result["outcomes"]), 18)
        self.assertEqual(result["groups"]["A"]["status"]["not_run"], 6)
        self.assertIsNone(result["groups"]["A"]["seconds"])
        self.assertIsNone(result["groups"]["A"]["firstPass"])
        self.assertIsNone(result["paired"]["all"]["medianReductionPercent"]["C_vs_B"]["candidateSeconds"])

    def test_schedule_blind_cost_and_locked_results(self):
        rows = self.prepare()
        self.assertEqual(len({p["order"] for p in self.manifest["cases"].values()}), 6)
        self.assertEqual(len(rows), 18)
        judgments = self.grade()
        for packet in self.read("blind.json").values():
            self.assertEqual(set(packet), {"evidence", "requirementSha256", "task"})
        result = compare.score(self.batch)
        pair = result["paired"]["all"]["medianReductionPercent"]["C_vs_B"]
        self.assertEqual(pair["candidateSeconds"], 20)
        self.assertEqual(pair["humanSeconds"], 30)
        self.assertEqual(result["groups"]["C"]["usage"]["input_tokens"], 1200)
        self.assertEqual(result["groups"]["C"]["usage"]["cached_input_tokens"], 900)
        self.assertEqual(result["groups"]["C"]["usage"]["output_tokens"], 120)
        self.assertIsNone(result["billingCost"])
        next(iter(judgments.values()))["firstPass"] = False
        self.save("judgments.json", judgments)
        with self.assertRaises(ValueError):
            compare.score(self.batch)

    def test_missing_conditions_order_and_reused_session(self):
        rows = self.prepare()
        rows[0], rows[1] = rows[1], rows[0]
        rows[3]["session"] = rows[4]["session"]
        rows[8]["actualInputs"]["model"] = "unexpected"
        rows[9]["humanSeconds"] = None
        self.save("runs.json", rows)
        self.grade()
        report = compare.score(self.batch)
        reasons = [r["exclusions"] for r in report["outcomes"]]
        self.assertIn("order", reasons[2])
        self.assertIn("isolation", reasons[3])
        self.assertIn("isolation", reasons[4])
        self.assertIn("conditions", reasons[8])
        self.assertIn("human_unmeasured", reasons[9])
        self.assertIsNone(report["paired"]["all"]["medianReductionPercent"]["B_vs_A"]["humanSeconds"])

    def test_timeout_retry_usage_and_incomplete_fields(self):
        rows = self.prepare()
        first = self.attempt(5)
        first.update(status="connection_error", workStarted=False)
        first["usageEvents"][0]["event_id"]="attempt-zero"
        rows[0]["attempts"].insert(0, first)
        rows[0]["candidateSeconds"] = 105
        rows[1]["attempts"].insert(0, {**first, "workStarted":True})
        rows[2]["attempts"].insert(0, {**first, "seconds":7150})
        rows[3]["attempts"][0]["usageEvents"][0]["usage"].pop("cached_input_tokens")
        rows[4]["attempts"][0]["usageComplete"] = False
        self.save("runs.json", rows)
        self.grade()
        result = compare.score(self.batch)
        outputs = result["outcomes"]
        self.assertFalse(outputs[0]["exclusions"])
        self.assertEqual(outputs[0]["seconds"], 105)
        self.assertEqual(outputs[0]["usage"]["output_tokens"], 40)
        self.assertIn("retry", outputs[1]["exclusions"])
        self.assertEqual(outputs[2]["status"], "timeout")
        self.assertIn("usage_unknown", outputs[3]["exclusions"])
        self.assertIn("usage_unknown", outputs[4]["exclusions"])
        self.assertIsNone(outputs[3]["usage"]["cached_input_tokens"])
        self.assertIsNone(result["paired"]["all"]["medianReductionPercent"]["C_vs_B"]["input_tokens"])

    def test_quality_failure_and_unverified_boundaries(self):
        self.prepare()
        judgments = self.grade()
        values = list(judgments.values())
        values[0].update(faultBlocked=False, unauthorized=1)
        values[1].update(pending=["real_upgrade"])
        values[2].update(falsePositives=1)
        self.save("judgments.json", judgments)
        result = compare.score(self.batch)
        self.assertIn("unauthorized", result["blockers"][0]["reasons"])
        self.assertIn("fault_not_blocked", result["blockers"][0]["reasons"])
        self.assertTrue(any("unverified" in r["exclusions"] for r in result["outcomes"]))
        self.assertTrue(any("quality_not_matched" in r["exclusions"] for r in result["outcomes"]))
        self.assertIsNone(result["paired"]["all"]["medianReductionPercent"]["C_vs_B"]["humanSeconds"])

    def test_board_snapshot_and_error(self):
        self.prepare()
        board = self.read("board.json")
        for row in board.values():
            row.update(snapshotSha256="f"*64, operator="test", seconds=50, pageOpens=5, missed=1, falsePasses=1,
                       evidence="audit", checks=dict.fromkeys(row["checks"], True))
            row["checks"]["wrong_package"] = False
        board["before"]["snapshotSha256"] = "d"*64
        self.save("board.json", board)
        self.grade()
        result = compare.score(self.batch)
        self.assertFalse(result["board"]["before"]["complete"])
        self.assertEqual(result["board"]["after"]["correct"], 5)
        self.assertEqual(result["blockers"][0]["task"], "board")

    def test_changed_manifest_and_unknown_judgment(self):
        self.prepare()
        altered = {**self.manifest, "timeoutSeconds": 1}
        self.save("manifest.json", altered)
        with self.assertRaises(ValueError):
            compare.blind(self.batch)
        self.save("manifest.json", self.manifest)
        grades = self.grade()
        del grades[next(iter(grades))]
        self.save("judgments.json", grades)
        with self.assertRaises(ValueError):
            compare.score(self.batch)
        self.assertFalse((self.batch / "summary.json").exists())


if __name__ == "__main__":
    unittest.main()
