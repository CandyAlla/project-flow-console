"""Exercise the diagnostic entry points with private stand-ins for archived tasks."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from scripts.shadow_replay import inspect, replay
import shadow_observation as shadow


class ReplayTests(unittest.TestCase):
    def test_four_tasks_repeat_safely_and_do_not_turn_a_failure_into_a_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            receipt = Path(tmp) / "result.json"
            raw = b'{"can_continue":true,"summary":"PRIVATE MESSAGE"}'
            receipt.write_bytes(raw)
            data = [dict(id=str(i), task="task-" + str(i), run="run-" + str(i), job="job", job_status="completed",
                         stage="blocker-recheck", status="completed", transport="cli", rejected=True,
                         decision="rejected", baseline_decision="can_continue", checkpoint=False, checkpoint_count=0,
                         findings=[], resolutions=[], adoptions=[], issues=[], expected_commands=1,
                         expected_failed=1, expected_unknown=1, receipt=str(receipt),
                         receipt_sha256=hashlib.sha256(raw).hexdigest(),
                         commands=[dict(id="22", start=100, end=100, exit=None, status="failed",
                                        redacted_digest="original")]) for i in range(4)]
            result = replay(data)
            self.assertFalse(result["conflicts"])
            self.assertEqual(len(result["archivedDifferences"]), 4)
            self.assertEqual(result["summary"]["outcomes"], {"rejected": 4})
            self.assertEqual(result["summary"]["unknownExit"], 4)
            self.assertEqual(sum(result["faultsDetected"].values()), 20)
            self.assertEqual(len(result["passes"]), 3)
            self.assertEqual(result["passes"][2]["deliveredFacts"], 2*result["passes"][0]["uniqueFacts"])
            self.assertNotIn("PRIVATE MESSAGE", json.dumps(result))
            self.assertEqual(receipt.read_bytes(), raw)
            self.assertEqual(list(Path(tmp).iterdir()), [receipt])


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tasks = Path(self.temp.name)/"sample"/"tasks"
        self.directory = self.tasks/"task"
        self.directory.mkdir(parents=True)
        self.state = {"id":"task", "knowledgeUsage":{"runs":[
            {"id":"run", "stage":"review", "transport":"cli", "status":"completed"}]}}
        self.save()
        self.receipt = self.directory/"receipt.json"
        self.receipt.write_text('{"verdict":"pass"}')
        self.addCleanup(shadow.drain)
        patch = mock.patch.dict(os.environ, PROJECT_FLOW_SHADOW="1")
        patch.start()
        self.addCleanup(patch.stop)

    def save(self):
        (self.directory/"task.json").write_text(json.dumps(self.state))

    def produce(self):
        shadow.begin(self.directory, "sample", "task", "run", "job", "cli", "review")
        shadow.output(self.directory, "run", self.receipt, exit_code=0)
        shadow.finish(self.directory, "run", "completed")
        self.assertTrue(shadow.drain())

    def result(self):
        return inspect(self.tasks)["calls"][0]["result"]

    def test_no_samples_and_switch_off_are_visible(self):
        with mock.patch.dict(os.environ, PROJECT_FLOW_SHADOW="0"):
            self.produce()
        shadow.disposition(self.directory, "missing", "rejected")
        self.assertFalse((self.directory/shadow.NAME).exists())
        self.assertEqual(inspect(self.tasks)["summary"]["sample"], "no_samples")

    def test_shared_slots_across_projects_and_queued_tasks_keep_separate_receipts(self):
        # The same run ID is deliberate. A worker must always reopen its own
        # task's log, including the second wave waiting for a read slot.
        gate = threading.Barrier(4)
        original = shadow.verify
        readers = set()
        def verify_together(frozen):
            readers.add(threading.get_ident())
            gate.wait(timeout=5)
            return original(frozen)
        with mock.patch.object(shadow, "verify", verify_together):
            for i in range(8):
                project = "game" + str(i % 2)
                directory = Path(self.temp.name) / project / "tasks" / str(i)
                directory.mkdir(parents=True)
                run = {"id":"run", "status":"completed", "transport":"cli", "stage":"review"}
                state = {"id":str(i), "knowledgeUsage":{"runs":[run]}}
                (directory/"task.json").write_text(json.dumps(state))
                payload = {"verdict":"pass" if i % 2 else "needs_fix"}
                path = directory / "result.json"
                path.write_text(json.dumps(payload))
                shadow.begin(directory, project, str(i), "run", "job", "cli", "review")
                shadow.output(directory, "run", path, exit_code=0)
                shadow.validated(directory, "run", payload)
                shadow.finish(directory, "run", "completed")
            self.assertTrue(shadow.drain(timeout=15))
        self.assertEqual(len(readers), 4)
        for project, expected in [("game0","needs_fix"),("game1","pass")]:
            results = inspect(Path(self.temp.name) / project / "tasks")
            self.assertEqual(results["summary"]["conflicts"], 0)
            self.assertEqual([r["result"]["observed"] for r in results["calls"]], [expected]*4)

    def test_missing_admission_and_omitted_command_cannot_hide_in_an_empty_queue(self):
        timing = self.directory / "run-timing.jsonl"
        entry = {"kind": "admitted", "runId": "run", "shadowExpected": True}
        timing.write_text(json.dumps(entry))
        self.assertEqual(inspect(self.tasks)["summary"]["missingCalls"], 1)
        self.produce()
        entry.update(kind="run", stage="review", transport="cli", jobId="job",
                     commandEdges=[{"event":"item.started", "itemDigest":"missing"}])
        timing.write_text(json.dumps(entry))
        self.assertIn("timing_edge_mismatch", self.result()["issues"])

    def test_normalized_report_drift_does_not_authorize_raw_verdict(self):
        self.produce()
        shadow.validated(self.directory, "run", {"verdict":"needs_fix"})
        self.assertTrue(shadow.drain())
        self.assertIn("normalized_report_differs", self.result()["gaps"])
        self.assertEqual(self.result()["authority"], "none")

    def test_late_rejection_matches_controller_and_replaces_earlier_observation(self):
        self.produce()
        self.assertEqual(self.result()["observed"], "pass")
        self.assertEqual(inspect(self.tasks)["summary"]["evidence"], {"incomplete":1})
        self.state["execution"] = {"recheckDiagnosticsHistory":[{"run":{"runId":"run"}, "status":"rejected"}]}
        self.save()
        self.assertIn("unobserved_rejection", self.result()["issues"])
        old = (self.directory/"task.json").read_bytes()
        shadow.disposition(self.directory, "run", "rejected")
        self.assertTrue(shadow.drain())
        self.assertEqual(self.result()["observed"], "rejected")
        self.assertFalse(self.result()["issues"])
        self.assertEqual((self.directory/"task.json").read_bytes(), old)
        self.receipt.write_text('{"verdict":"needs_fix"}')
        self.assertIn("receipt_drift", self.result()["issues"])

    def test_failed_late_capture_is_visible_after_process_memory_is_lost(self):
        self.produce()
        with mock.patch.object(shadow.Journal, "append", side_effect=OSError("disk full")), self.assertLogs(shadow.LOG):
            shadow.disposition(self.directory, "run", "rejected")
        shadow._losses.discard((str(self.directory), "run"))
        self.assertIn("capture_failed", self.result()["issues"])
        self.assertEqual(inspect(self.tasks)["summary"]["lossMarkers"], 1)

    def test_open_run_is_not_counted_as_complete_and_next_admission_recovers_diagnostics(self):
        shadow.begin(self.directory,"sample","task","run","job","cli","review")
        self.assertEqual(inspect(self.tasks)["summary"]["pending"], 1)
        shadow.begin(self.directory,"sample","task","run2","job","cli","review")
        self.assertTrue(shadow.drain())
        self.assertIn("unfinished",self.result()["gaps"])
        self.assertEqual(inspect(self.tasks)["summary"]["pending"], 2)


if __name__ == "__main__":
    unittest.main()
