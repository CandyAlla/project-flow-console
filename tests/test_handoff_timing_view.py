from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import handoff_power_history as power
import handoff_timing_view as view


BASE = datetime(2026, 12, 1, tzinfo=timezone.utc)


def at(seconds):
    return (BASE + timedelta(seconds=seconds)).isoformat()


def span(start, end):
    return {"startedAt": at(start), "endedAt": at(end)}


def event(seconds, message, kind="info"):
    return {"time": at(seconds), "kind": kind, "message": message}


def fixture():
    task = {"id": "task", "events": [], "execution": {"recoveryIssueHistory": [], "evidenceReviewRuns": [],
                                                     "blockerRecheckHistory": []}}
    execution = task["execution"]
    for n, key in enumerate(("one", "two")):
        offset = 1000*n
        basis = {"head": "head", "code_digest": key, "plan_digest": "plan"}
        check = {"check_id": "C", "scope": "scope"}
        execution["recoveryIssueHistory"].append({"time": at(offset), "basis": dict(basis),
                                                      "original": {"issues": [{"id": view.recovery_issue_identity.check_identity("C", "scope"), "status": "actionable"}]}})
        task["events"].extend([
            event(offset, "执行尚未完成：检查证据尚未满足要求：C；范围：scope", "warning"),
            event(offset + 30, view._DISPATCH + "C"),
            event(offset + 748, "独立审查已登记 1 项证据，继续核实其余检查。"),
            event(offset + 768, "只读复核 1 项阻塞（请求依据有变化）。"),
        ])
        execution["evidenceReviewRuns"].append({
            "taskId": "task", "id": "run-" + key, "checks": [check], "observed": [check],
            "candidate": {"context": dict(basis)}, "startedAt": at(offset+30), "finishedAt": at(offset+733),
            "status": "complete",
        })
        execution["blockerRecheckHistory"].append({"startedAt": at(offset+768), "baseline": dict(basis)})
    return task


class HandoffProjectionTests(unittest.TestCase):
    def test_exact_versions_events_and_partial_sleep_overlap(self):
        task = fixture()
        before = copy.deepcopy(task)
        history = {"coverage": [span(1000, 1800)], "sleep": [span(1010, 1040), span(1035, 1045), span(1740, 1749)]}
        with patch.object(power, "history", return_value=history):
            newest, oldest = view.project(task)["items"]
        self.assertEqual(task, before)
        self.assertEqual(newest["codeVersion"], "two")
        self.assertEqual([newest[k] for k in view._POINTS], [at(1000), at(1030), at(1748), at(1768)])
        self.assertEqual([row["wallMs"] for row in newest["segments"].values()], [30000, 718000, 20000])
        self.assertEqual([row["awakeMs"] for row in newest["segments"].values()], [10000, 695000, 19000])
        self.assertTrue(all(row["awakeMs"] is None for row in oldest["segments"].values()))
        self.assertEqual(oldest["segments"]["resume"]["wallMs"], 20000)

    def test_drift_or_unrelated_activity_never_supplies_missing_points(self):
        task = fixture()
        ex = task["execution"]
        ex["recoveryIssueHistory"][-1]["basis"]["head"] = "another-head"
        ex["blockerRecheckHistory"][-1]["baseline"]["plan_digest"] = "changed-plan"
        newest = view.project(task)["items"][0]
        self.assertIsNone(newest["detectedAt"])
        self.assertIsNone(newest["resumedAt"])
        ex["evidenceReviewRuns"][-1]["observed"] = []
        self.assertIsNone(view.project(task)["items"][0]["evidenceReadyAt"])
        self.assertIsNone(view.project(task)["items"][0]["segments"]["collection"]["wallMs"])

    def test_late_registration_from_another_attempt_is_not_reused(self):
        task = fixture()
        del task["events"][2:4]
        oldest = view.project(task)["items"][-1]
        self.assertIsNone(oldest["evidenceReadyAt"])
        self.assertIsNone(oldest["resumedAt"])

    def test_mixed_versions_merge_only_same_dispatch_and_exact_binding(self):
        task = fixture()
        row = dict(head="head", codeDigest="two", planDigest="plan", checkId="C", scope="scope",
                   dispatchId="run-two", id="live", taskId="task", dispatchedAt=at(1030))
        task["execution"]["blockerHandoffs"] = [row]
        result = view.project(task)["items"]
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["source"], "recorded")
        self.assertEqual(result[0]["evidenceReadyAt"], at(1748))
        row["head"] = "another-head"
        result = view.project(task)["items"]
        self.assertEqual(len(result), 3)
        self.assertIsNone(next(r for r in result if r["source"] == "recorded")["evidenceReadyAt"])


    def test_retry_is_an_attempt_within_recorded_blocker(self):
        task = fixture()
        native = dict(taskId="task", head="head", codeDigest="two", planDigest="plan", checkId="C", scope="scope",
                      id="native", dispatchId="first-try", dispatchedAt=at(1020),
                      attempts=[{"id": "first-try"}, {"id": "run-two"}])
        task["execution"]["blockerHandoffs"] = [native]
        newest, older = view.project(task)["items"]
        self.assertEqual(newest["id"], "native")
        self.assertEqual(newest["dispatchedAt"], at(1020))
        self.assertEqual(newest["evidenceReadyAt"], at(1748))
        self.assertIsNone(newest["detectedAt"])
        self.assertEqual(older["codeDigest"], "one")

    def test_time_on_a_different_issue_cannot_supply_detection(self):
        task = fixture()
        task["execution"]["recoveryIssueHistory"][-1]["original"]["issues"][0]["id"] = "different"
        self.assertIsNone(view.project(task)["items"][0]["detectedAt"])

    def test_resolved_text_needs_current_skipped_receipt_to_be_a_new_gap(self):
        task = fixture()
        ex = task["execution"]
        ex["recoveryIssueHistory"][-1]["original"]["issues"][0]["status"] = "resolved"
        binding = {"source_revision": "src", "plan_revision": "plan"}
        ex["evidenceReviewRuns"][-1]["candidate"]["evidence_context"] = binding
        self.assertIsNone(view.project(task)["items"][0]["detectedAt"])
        entry = {"check_id": "C", "scope": "scope", "status": "skipped",
                 "verification_context": dict(binding, recorded_at=at(998))}
        ex["result"] = {"verification_history": [{"item": entry}]}
        self.assertEqual(view.project(task)["items"][0]["detectedAt"], at(1000))
        ex["result"]["verification"] = [dict(entry, status="passed", verification_context=dict(binding, recorded_at=at(999)))]
        self.assertIsNone(view.project(task)["items"][0]["detectedAt"])

    def test_malformed_old_data_preserves_valid_attempts(self):
        task = fixture()
        ex = task["execution"]
        ex["evidenceReviewRuns"].extend([None, {"taskId": task["id"], "id": "r", "candidate": [],
                                                "checks": [{"check_id": ["C"]}]}])
        ex["recoveryIssueHistory"].append({"basis": [], "time": {}, "original": "broken"})
        task["checkScopeCorrections"] = [None, {"time": [], "request": "bad"}]
        self.assertEqual(len(view.project(task)["items"]), 2)

    def test_old_correction_uses_registered_rule_version_and_leaves_dispatch_unknown(self):
        basis = {"head": "h", "code_digest": "code", "plan_digest": "old-plan"}
        finding = {"id": "I", "finding": "old conflict"}
        first = {"startedAt": at(10), "run": {"runId": "r"}, "baseline": basis, "result": {"checks": [finding]}}
        followup = {"startedAt": at(50), "baseline": dict(basis, plan_digest="corrected-plan"),
                    "result": {"rule_contract_digest": "corrected-rules"}}
        task = {"id": "task", "execution": {"blockerRecheckHistory": [first], "blockerRecheck": followup},
                "events": [event(0, "执行尚未完成：I: conflict", "warning"), event(10, "先只读核实原阻塞"),
                           event(50, "只读复核 2 项阻塞（请求依据有变化）。")],
                "checkScopeCorrections": [{"time": at(40), "request_digest": "audit", "current_digest": "corrected-rules",
                        "request": {"task_id": "task", "previous": {"check_id": "C", "scope": "scope"},
                                    "issue_id": "I", "recheck_run_id": "r"},
                        "original_failure": {"status": "failed", "check_id": "C", "scope": "scope",
                            "verification_context": {"run_id": "r", "plan_revision": "old-plan"}},
                        "open_finding": finding}]}
        row, = view.project(task)["items"]
        self.assertEqual([row.get(k) for k in view._POINTS], [at(0), None, at(40), at(50)])
        followup["result"]["rule_contract_digest"] = "other-rules"
        self.assertIsNone(view.project(task)["items"][0]["resumedAt"])


class PowerHistoryTests(unittest.TestCase):
    def test_rotation_and_missing_power_transition_preserve_unknown_spans(self):
        lines = []
        for seconds, action in [(0, "Assertions    detail"), (4, "Wake    Wake from Standby"),
                                (5, "Sleep     Entering Sleep state"), (10, "DarkWake   DarkWake from Standby"),
                                (16, "Sleep    Entering Sleep state"), (18, "Sleep    Entering Sleep state"),
                                (20, "Wake     Wake from Standby"), (25, "Sleep    Entering Sleep state")]:
            stamp = (BASE + timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S %z")
            lines.append(stamp + " " + action)
        h = power._snapshot("\n".join(lines), BASE + timedelta(seconds=30))
        self.assertEqual(h["coverage"], [span(4, 16), span(18, 25)])
        self.assertEqual(h["sleep"], [span(5, 10), span(18, 20)])

    def test_log_rotation_and_process_restart_retain_separate_windows(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "handoff-power-history.json"
            p.write_text(json.dumps({"coverage": [span(0, 100)], "sleep": [span(40, 50)]}))
            with patch.object(power.sys, "platform", "darwin"), patch.object(power.subprocess, "run") as run, \
                    patch.object(power, "_snapshot", return_value={"coverage": [span(150, 200)], "sleep": []}):
                power.history(tmp, refresh=True)
                power.history(tmp, refresh=True)
                self.assertEqual(run.call_count, 1)
                power._CACHE.pop(p)
                restored = power.history(tmp, until=BASE+timedelta(seconds=200))
                self.assertEqual(run.call_count, 1)
                self.assertEqual(restored["coverage"], [span(0, 100), span(150, 200)])
                self.assertEqual(restored["sleep"], [span(40, 50)])

    def test_power_command_failure_does_not_invent_zero_sleep(self):
        with TemporaryDirectory() as tmp, patch.object(power.sys, "platform", "darwin"), \
                patch.object(power.subprocess, "run", side_effect=OSError) as run:
            for _ in range(2):
                row = view.project(fixture(), runtime_root=tmp)["items"][0]
                self.assertEqual(row["segments"]["dispatch"], {"wallMs": 30000, "awakeMs": None, "sleepMs": None})
            self.assertEqual(run.call_count, 1)
