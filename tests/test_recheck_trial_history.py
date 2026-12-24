"""Synthetic, isolated controls for pre-call evidence and post-call scoring."""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from scripts import recheck_trial_history as history


def checksum(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


class HistoryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.task = {"id": "task", "knowledgeUsage": {"runs": []}, "execution": {}}
        self.rows, self.runs = [], {}
        self.finding = {"title": "private title", "severity": "P1", "file": "private file",
                        "detail": "private detail"}
        self.call("T1", "review", {"findings": [self.finding]}, "needs_fix")
        self.call("T2", "blocker-recheck", {
            "checks": [{"id": "legacy", "status": "actionable", "finding": "private finding"}],
            "verification": [{"check_id": "A", "scope": "private scope",
                              "command": "private command", "status": "failed"}]}, "can_continue")
        self.call("T3", "execution", {"issues": [{"id": "legacy", "status": "resolved"}]},
                  "ready_for_verification")
        self.runs["T3"]["kind"] = "nochange"

    def call(self, key, stage, body, decision):
        pos = len(self.rows)
        path = self.root / (key + ".json")
        path.write_text(json.dumps(body), encoding="utf-8")
        self.runs[key] = {
            "started": f"2020-01-01T01:00:{pos * 2:02d}+00:00",
            "ended": f"2020-01-01T01:00:{pos * 2 + 1:02d}+00:00",
            "kind": stage, "ms": 1000, "after": 20,
        }
        self.task["knowledgeUsage"]["runs"].append({"id": key, "promptHash": checksum(key)})
        self.rows.append({
            "id": key, "stage": stage, "run": key, "task": "task", "status": "completed",
            "receipt": str(path), "receipt_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "issues": [], "decision": decision, "reported_decision": decision, "rejected": False,
            "checkpoint": False, "checkpoint_count": 0, "commands": [], "expected_failed": 0,
            "expected_unknown": 0, "adoptions": [], "findings": [], "resolutions": [],
        })

    def project(self):
        return list(history._task_rows(self.task, self.rows, self.runs))

    def test_current_receipt_and_nochange_label_cannot_leak_to_policy(self):
        first = self.project()
        self.assertNotIn("private", json.dumps(first))
        self.assertIn("dispatch_not_retained", first[1]["before"]["gaps"])
        self.assertEqual(first[1]["before"]["issues"], [])
        self.assertEqual(first[2]["before"]["stage"], "execution")
        self.assertNotIn("nochange", json.dumps(first[2]["before"]))
        self.assertEqual(first[2]["actual"]["kind"], "nochange")
        old = first[1]["before"]
        self.runs["T2"].update(ms=5, after=4)
        self.rows[1].update(decision="rejected", rejected=True)
        self.task["execution"]["recheckDiagnosticsHistory"] = [{
            "status": "rejected", "kind": "report_invalid", "run": {"runId": "T2"},
            "summary": "不得替换本次未派发的项目 private", "recorded_at": self.runs["T2"]["ended"],
        }]
        path = Path(self.rows[1]["receipt"])
        path.write_text('{"checks":[{"id":"new","status":"resolved"}]}', encoding="utf-8")
        self.rows[1]["receipt_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.runs["T3"]["kind"] = "client"
        second = self.project()
        self.assertEqual(old, second[1]["before"])
        self.assertTrue(second[2]["before"]["prior"]["rejected"])
        self.assertEqual(second[1]["actual"]["rejection"]["reason"], "outside_dispatched_scope")
        self.assertEqual(second[2]["before"]["prior"]["rejection"], second[1]["actual"]["rejection"])
        self.assertNotIn("private", json.dumps(second))
        self.assertEqual(second[1]["actual"]["decision"], "rejected")
        self.assertNotEqual(first[2]["before"], second[2]["before"])

    def test_previous_report_visible_without_sharing_mutable_data(self):
        rows = self.project()
        before = rows[2]["before"]
        self.assertEqual(len(before["obligations"]), 2)
        self.assertEqual({x["origin"] for x in before["obligations"]}, {"review", "check"})
        self.assertEqual(before["prior"]["verification"][0]["status"], "failed")
        rows[1]["actual"]["checks"][0]["status"] = "resolved"
        self.assertEqual(before["prior"]["checks"][0]["status"], "actionable")

    def test_rejects_wrong_hash_and_unsafe_paths(self):
        path = Path(self.rows[0]["receipt"])
        path.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "source hash mismatch"):
            self.project()
        link = self.root / "receipt-link"
        link.symlink_to(path)
        with self.assertRaisesRegex(ValueError, "unsafe source"):
            history._load(link, checksum({}))

    def test_later_receipt_never_used_on_overlapping_calls(self):
        self.runs["T1"]["ended"] = "2020-01-01T01:00:05+00:00"
        with self.assertRaisesRegex(ValueError, "overlapping task"):
            self.project()

    def test_paul_reader_rejects_an_unpinned_copy(self):
        target = self.root / ".runtime/jambus/tasks/7e2af27d-other"
        target.mkdir(parents=True)
        (target / "task.json").write_text('{"execution":{}}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "source hash mismatch"):
            history.load_paul(self.root)

    def test_two_ad_steps_come_from_the_contract_and_plan(self):
        steps = ["Tools/Checks/check_android_paul.py", "Tools/Checks/check_ad_events.py"]
        check = {"check_id": "L-ADS", "scope": "private", "phase": "implementation", "required": True,
                 "pass_criteria": "复跑现有广告事件检查",
                 "input_dependencies": {"complete": True, "paths": steps}}
        contract = {"checks": [check]}
        plan = "`python3 -B Tools/Checks/check_ad_events.py`"
        self.assertEqual(history._requirements(contract, plan)[0]["steps"], ["ads", "ad_events"])
        self.assertEqual(history._requirements(contract, "")[0]["steps"], [])
        check["input_dependencies"]["complete"] = False
        self.assertEqual(history._requirements(contract, plan)[0]["steps"], [])
        command = f"python3 -B {steps[0]} --only ads"
        self.assertEqual(history._steps(command), ["ads"])
        self.assertEqual(history._steps(command + f" && python3 -B {steps[1]}"), ["ads", "ad_events"])
        self.assertFalse(history._steps("echo " + command))

    def test_checkpoint_uses_only_preexisting_inventory_and_bound_version(self):
        cp = {"startedAt": "2020-01-01T01:00:01+00:00", "requested": [{"id": "legacy"}],
              "basis": {"approved": True, "worktree": "private"},
              "requestDigest": checksum([{"id": "legacy"}])}
        start = datetime.fromisoformat(self.runs["T2"]["started"])
        original = history._checkpoint(cp, start)
        cp.update(status="cancelled", commands=[{"exitCode": 0}], coverage=[{"status": "resolved"}])
        self.assertEqual(original, history._checkpoint(cp, start))
        self.assertNotIn("private", json.dumps(original))
        cp["requested"] = []
        with self.assertRaisesRegex(ValueError, "request digest"):
            history._checkpoint(cp, start)
        cp["startedAt"] = "2020-01-01T01:00:03+00:00"
        with self.assertRaisesRegex(ValueError, "late checkpoint"):
            history._checkpoint(cp, start)

    def test_dispatch_preserves_prior_failure_and_distinguishes_evidence_change(self):
        basis = {key: key + "-private" for key in
                 ("worktree", "head", "code_digest", "plan_digest", "attachment_digest")}
        facts = {"basis": {k: checksum(v) for k, v in basis.items()}, "issues": [
            {"issueId": "legacy", "claimDigests": ["claim"]}], "reasons": ["fresh_recheck_requested"],
            "previousRequestStatus": "error", "previousRequestFingerprint": "prior",
            "issueEvidence": {"legacy": {"digest": "new", "basisKind": "whole_candidate"}}}
        record = {"dispatch": facts, "baseline": basis, "startedAt": self.runs["T1"]["started"],
                  "requestFingerprint": "new-request", "blockers": [{"id": "legacy"}],
                  "modelBlockers": [{"id": "legacy"}], "retainedChecks": []}
        start = datetime.fromisoformat(self.runs["T2"]["started"])
        negative = {checksum("legacy"): {"rejected": True, "status": "open", "evidence": "older"}}
        before = history._dispatch(record, None, start, negative, "prior")
        self.assertTrue(before["prior_linked"])
        issue = before["issues"][0]
        self.assertTrue(issue["prior"]["rejected"])
        self.assertNotEqual(issue["prior"]["evidence"], issue["evidence"])
        self.assertFalse(history._dispatch(record, None, start, negative, "other")["prior_linked"])
        record["retainedChecks"] = [{"id": "legacy"}]
        with self.assertRaisesRegex(ValueError, "ownership"):
            history._dispatch(record, None, start, negative, "prior")
        record["baseline"]["head"] = "changed"
        with self.assertRaisesRegex(ValueError, "basis mismatch"):
            history._dispatch(record, None, start, negative, "prior")
