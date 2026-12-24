"""Use real job admission, task replacement and SQLite. Never run an actual model."""
import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

import run_observation as timing
import run_performance as perf
import shadow_observation as shadow
from shadow_verification import Journal, digest, verify
import test_shadow_integration as fixtures

server = fixtures.server


@mock.patch.dict(os.environ, PROJECT_FLOW_SHADOW="1")
class JobTests(fixtures.ControllerCase):
    def run_calls(self, app=False):
        case = self.fixture(fixtures.app.AppServerOutputRecoveryTests if app else fixtures.cli.CodexExecutionRecoveryTests)
        server.TASK_ROOT = case.root / server.PROJECT_ID / "tasks"
        task = case.seed_app() if app else case.seed_execution_task()
        directory = server.task_dir(task)
        release = threading.Event()

        def run():
            release.wait(5)
            if app:
                item = {"id": "cmd", "type": "commandExecution", "command": "git diff --check"}
                case.run_result(task, [dict(case.item(item), method="item/started"),
                    case.item(dict(item, status="completed", exitCode=0, aggregatedOutput="ok")),
                    case.message(json.dumps(case.payload())), case.completion()])
            else:
                item = {"id": "cmd", "type": "command_execution", "command": "git diff --check"}
                for _ in range(2):
                    case.run_result(task, items=[{"type": "turn.started"}, {"type": "item.started", "item": item},
                        {"type": "item.completed", "item": dict(item, status="completed", exit_code=0,
                                                               aggregated_output="ok")}])

        with mock.patch.object(case, "root", directory), mock.patch.object(
                server, "global_job_slot", side_effect=lambda _: contextlib.nullcontext()):
            server.launch_job(task, "ask", run)
            thread = server.ACTIVE_THREADS[task]
            release.set()
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive())
        self.assertTrue(shadow.drain())
        state = json.loads((directory / "task.json").read_text())
        self.assertFalse(state["verification"]["approved"])
        self.assertIsNone(state["activeJob"])
        job = state["runtimeObservability"]["history"][-1]
        self.assertEqual(job["state"], "completed")
        self.assertEqual(len(job["runIds"]), 1 if app else 2)
        with contextlib.closing(Journal(directory / shadow.NAME, readonly=True)) as db:
            results = [db.latest(key) for key in job["runIds"]]
        self.assertEqual([r["notice"]["status"] for r in results], ["completed"] if app else ["next_call", "completed"])
        for result in results:
            self.assertEqual(result["notice"]["job"], job["id"])
            self.assertEqual(result["notice"]["authority"], "none")
            self.assertGreaterEqual(result["ready"]["decisionToReadyMs"], 0)
        return task, directory, job

    def test_cli_successive_decisions_api_permission_and_late_rejection(self):
        task, directory, job = self.run_calls()
        path = "/api/tasks/" + task + "/performance"
        handler = mock.Mock(path=path)
        handler.token_allowed.return_value = False
        server.WorkflowHandler.do_GET(handler)
        handler.send_error_json.assert_called_once()
        handler.send_json.assert_not_called()
        handler.token_allowed.return_value = True
        server.WorkflowHandler.do_GET(handler)
        report = handler.send_json.call_args.args[0]
        self.assertEqual(report["summary"]["completed"], 2)
        self.assertEqual(report["summary"]["awaiting"], {})
        self.assertEqual(report["summary"]["metricsMs"]["previousReplyToBackend"]["count"], 1)
        self.assertEqual(report["summary"]["metricsMs"]["decisionToNextBackend"]["count"], 1)
        self.assertEqual(report["summary"]["metricsMs"]["decisionToNextBackend"]["missing"], 0)
        for row in report["calls"]:
            spans = row["ms"]
            self.assertGreaterEqual(spans["replyToDecision"], spans["replyToRunnerReturn"] - .002)
            self.assertAlmostEqual(spans["replyToReady"], spans["replyToDecision"] + spans["decisionToReady"], places=2)
            self.assertAlmostEqual(spans["replyToReady"], sum(row["phasesMs"].values()), places=2)
            self.assertIsNone(spans["providerToReady"])
        for secret in (task, job["id"], "git diff", "fresh-test-thread", "Check the current"):
            self.assertNotIn(secret, json.dumps(report))
        shadow.disposition(directory, job["runIds"][0], "rejected")
        self.assertTrue(shadow.drain())
        late = perf.snapshot([server.TASK_ROOT])["summary"]
        self.assertEqual(late["outcomes"], {"completed": 1, "rejected": 1})
        self.assertEqual(late["metricsMs"]["replyToReady"]["count"], 1)

    def test_app_real_save_and_capture_loss(self):
        task, directory, job = self.run_calls(app=True)
        snapshot = perf.snapshot([server.TASK_ROOT])
        self.assertEqual(snapshot["summary"]["byTransport"]["app-server"]["count"], 1, snapshot)
        self.assertGreaterEqual(snapshot["calls"][0]["peakDepth"], 1)
        flag = directory / shadow.NAME / ("loss-" + digest(job["runIds"][0]))
        flag.touch()
        after = perf.snapshot([server.TASK_ROOT])
        self.assertEqual(after["summary"]["awaiting"], {"conflict": 1})
        self.assertIsNone(after["calls"][0]["ms"]["replyToReady"])

    def test_failed_persistence_or_foreign_job_cannot_publish_notice(self):
        with tempfile.TemporaryDirectory() as root, timing.job(root, "job"), mock.patch.object(shadow, "decision") as send:
            @timing.monitored("cli")
            def run():
                timing.bind(Path(root), "run", "review", {"id": Path(root).name}, project="sample")
                timing.persisted("run", "completed")
            run()
            timing.state_saved({"id": Path(root).name, "runtimeObservability":
                {"history": [{"id": "stale", "state": "completed", "runIds": ["run"]}]}})
            timing.job_saved("completed")
            send.assert_not_called()
            self.assertTrue(shadow.drain())

    def test_timestamp_interruption_retry_and_wrong_binding(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            shadow.begin(directory, "test", directory.name, "run", "job", "cli", "review")
            shadow.finish(directory, "run", "cancelled")
            self.assertTrue(shadow.drain())
            with contextlib.closing(Journal(directory / shadow.NAME)) as db:
                decision = {"phase": "decision", "terminal": "cancelled", "run": "run", "job": "job",
                            "status": "cancelled", "clock": "epoch", "clockNs": time.monotonic_ns()}
                db.append("run", [decision])
                frozen = db.freeze("run")
                wrong = verify([*frozen[2][:-1], json.dumps(dict(decision, job="wrong"))])
                self.assertIn("decision_binding_mismatch", wrong["issues"])
                self.assertNotIn("notice", wrong)
                result = verify(frozen[2])
                # Interrupt only the clock write. A duplicate must not invent a later endpoint.
                db.db.execute("CREATE TRIGGER interrupt BEFORE INSERT ON ready_times BEGIN SELECT RAISE(FAIL,'full'); END")
                with self.assertRaisesRegex(perf.sqlite3.Error, "full"):
                    db.save("run", frozen, result, clock="epoch")
                db.db.execute("DROP TRIGGER interrupt")
            with contextlib.closing(Journal(directory / shadow.NAME)) as db:
                self.assertTrue(db.save("run", frozen, result, clock="epoch"))
                self.assertNotIn("ready", db.latest("run"))
                self.assertEqual(db.latest("run")["notice"]["status"], "cancelled")
                db.append("run", [{"phase": "disposition", "decision": "rejected"}])
                self.assertIsNone(db.latest("run"))
                self.assertFalse(db.save("run", frozen, result))
                newer = db.freeze("run")
                db.save("run", newer, verify(newer[2]), clock="new-process")
                self.assertIsNone(db.latest("run")["ready"]["decisionToReadyMs"])
                db.db.execute("UPDATE ready_times SET stamp='{}'")
                with self.assertRaisesRegex(ValueError, "timestamp"):
                    db.latest("run")


class MetricTests(unittest.TestCase):
    def sample(self, index, duration, **changes):
        timed = {"runId": "r", "jobId": "j", "kind": "run", "transport": "cli" if index % 2 else "app-server",
                 "startUnixMs": index, "replyReceivedUnixMs": 1000, "localTailMs": 10,
                 "points": {"lastReplyReceived": 400, "replyProcessing": 405, "runnerReturned": 410},
                 "outcome": "returned", "returnedUnixMs": index + 1200, **changes}
        report = {"terminal": "completed", "notice": {"run": "r", "job": "j", "replyToDecisionMs": duration - 1},
                  "ready": {"decisionToReadyMs": 1}, "evidence": "incomplete"}
        return perf.measure(str(index), timed, report, None, False, 50000)

    def test_p95_slow_ids_exact_threshold_and_no_cherry_picking(self):
        rows = [self.sample(i, 20000 if i < 95 else 30000) for i in range(100)]
        self.assertEqual(perf.summarize(rows)["summary"]["last100"]["localBudget"], "within")
        self.assertEqual(perf.summarize(rows, {"missingLogs": 1})["summary"]["last100"]["localBudget"], "unverified")
        unknown = self.sample(110, 20, returnedUnixMs=None, startUnixMs=None)
        self.assertEqual(perf.summarize([unknown, *rows])["summary"]["last100"]["localBudget"], "unverified")
        rows.append(self.sample(100, 30001, providerReplyUnixMs=900))
        out = perf.summarize(rows)["summary"]
        self.assertEqual(out["last100"]["localBudget"], "exceeded")
        self.assertEqual(out["last100"]["replyToReadyMs"]["p95Ms"], 30000)
        self.assertEqual(out["slow"], ["100"])
        self.assertEqual(rows[-1]["slow"], "decision")
        self.assertEqual(rows[-1]["ms"]["providerToReady"], 30101)
        rows.extend([self.sample(101, 500, localTailMs=None), self.sample(102, 50, outcome="cancelled")])
        out = perf.summarize(rows)["summary"]
        self.assertEqual(out["last100"]["replyToReadyMs"]["missing"], 1)
        self.assertEqual(out["last100"]["localBudget"], "unverified")
        self.assertEqual(out["outcomes"], {"completed": 102, "cancelled": 1})

    def test_missing_runner_and_corrupt_input_remain_visible(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root) / "task"
            directory.mkdir()
            timing._write(directory, {"kind":"admitted", "shadowExpected":True, "runId":"r", "transport":"cli"})
            timing._write(directory, {"kind":"reply", "runId":"r", "replyReceivedUnixMs":time.time_ns() // 1000000 - 31000})
            with (directory / "run-timing.jsonl").open("a") as out:
                out.write("{")
            result = perf.snapshot([Path(root)])
            self.assertEqual(result["summary"]["invalidTimingLines"], 1)
            self.assertEqual(result["calls"][0]["slow"], "pending_runner")
            self.assertIsNone(result["calls"][0]["ms"]["replyToReady"])

    def test_ingress_precedes_processing_and_duplicate_does_not_shorten_wait(self):
        with tempfile.TemporaryDirectory() as root:
            @timing.monitored("cli")
            def run():
                timing.bind(root, "run", "review", {})
                event = {"type": "item.completed", "item": {"type": "agent_message", "id": "q",
                         "text": "sensitive", "completed_at_ms": 1790000000000}}
                stamp = time.monotonic_ns()
                timing.received(event, stamp, queued_ns=stamp, queue_depth=9)
                timing.received(event, stamp + 1_000_000_000)
                timing.received(dict(event, item=dict(event["item"], phase="commentary", text="ignore")))
            run()
            raw = (Path(root) / "run-timing.jsonl").read_text()
            data = json.loads(raw.splitlines()[-1])
            self.assertNotIn("sensitive", raw)
            self.assertEqual(raw.count('"kind":"reply"'), 1)
            self.assertEqual(data["peakQueueDepth"], 9)
            self.assertEqual(data["providerReplyUnixMs"], 1790000000000)
            self.assertGreaterEqual(data["localTailMs"], 0)

    def test_queued_reply_visible_during_slow_work_and_out_of_order_duplicates(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "run-timing.jsonl"

            @timing.monitored("app-server")
            def run():
                timing.bind(root, "run", "review", {})
                queue = timing.Notifications()
                queue.turn = ("thread", "current")

                def event(turn, identity, text):
                    return {"method": "item/completed", "params": {"threadId": "thread", "turnId": turn,
                            "item": {"type": "agentMessage", "id": identity, "text": text}}}

                queue.put(event("old", "a", "wrong"))
                queue.get()
                self.assertNotIn('"kind":"reply"', path.read_text())
                with timing.span("sourceFingerprint"):
                    queue.put(event("current", "a", "one"))
                    queue.put(event("current", "b", "two"))
                    queue.put(event("current", "a", "one"))
                    self.assertEqual(path.read_text().count('"kind":"reply"'), 2)
                for _ in range(3):
                    current = queue.get()
                    timing.received(current, queue.received, queued_ns=queue.queued, queue_depth=queue.depth)
                timing.received(event("current", "b", "different"))
            run()
            lines = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual(lines[-1]["replyReceivedUnixMs"], lines[-2]["replyReceivedUnixMs"])
            self.assertTrue(lines[-1]["replyConflict"])
            self.assertIn("sourceFingerprint", lines[-1]["tailSpansMs"])


@unittest.skipUnless(shutil.which("node"), "Node.js required")
class DisplayTests(unittest.TestCase):
    def test_panel_ignores_stale_refresh_and_stops_after_collapse(self):
        js = (Path(__file__).resolve().parents[1] / "app.js").read_text()
        functions = "\n".join(re.search(r"^  function " + name + r"\(.*?^  \}", js, re.M | re.S).group()
                              for name in ("monitorPerformance", "performanceDetails"))
        code = """
const assert = require('node:assert/strict');
let task = {id:'abc'}, currentProjectId = 'one', scheduled = [], resolve;
const output = {}, panel = {dataset:{runPerformance:'abc'}, open:true, isConnected:true, querySelector:()=>output};
const window = {setTimeout: fn => scheduled.push(fn)};
const api = path => {assert.equal(path, '/api/tasks/abc/performance'); return new Promise(r => resolve=r);};
const report = {summary:{calls:1,completed:1,last100:{completed:1,replyToReadyMs:{count:1,missing:0}},
  evidence:{},metricsMs:{},slow:['abcdef'],awaiting:{}},calls:[{id:'abcdef',transport:'cli',ms:{replyToReady:35000},
  slow:'ingress',phasesMs:{ingress:34000}}]};
(async () => {
  monitorPerformance({target:panel}); currentProjectId='two'; resolve(report); await Promise.resolve();
  assert.equal(output.textContent, undefined);
  monitorPerformance({target:panel}); resolve(report); await Promise.resolve();
  assert.match(output.textContent, /接收后等待处理 34.00 秒/);
  panel.open=false; monitorPerformance({target:panel}); scheduled.pop()(); assert.equal(scheduled.length,0);
})().catch(err => {console.error(err); process.exitCode=1;});
"""
        subprocess.run(["node", "-e", functions + code], check=True, timeout=10)
