"""Evidence-only Review must wait for classified implementation work."""
import copy
import unittest
from unittest import mock

import review_evidence_dispatch as dispatch
import test_review_evidence_dispatch as fixture

server = fixture.server


class ReviewDispatchRepairTests(unittest.TestCase):
    setUp = fixture.ReviewEvidenceTests.setUp
    tearDown = fixture.ReviewEvidenceTests.tearDown
    seed_gap = fixture.ReviewEvidenceTests.seed_gap
    seed_execution_task = fixture.ReviewEvidenceTests.seed_execution_task
    quick_result = fixture.ReviewEvidenceTests.quick_result
    seed = fixture.ReviewEvidenceTests.seed

    def issue(self, identity, status="actionable", action="Repair the callback owner"):
        return {"id": identity, "status": status, "finding": "Current callback loses paid association",
                "evidence": ["feature.cs:1 reproduces the defect"], "next_action": action}

    def test_separate_actionable_defect_blocks_all_evidence_review_entries(self):
        for source in ("result", "recovery", "reportedResult", "recheck"):
            with self.subTest(source=source):
                task, _, _ = self.seed()
                execution = task["execution"]
                issue = self.issue("paid-owner")
                if source in {"result", "recovery"}:
                    execution.setdefault(source, {})["issues"] = [issue]
                else:
                    field = "reportedResult" if source == "reportedResult" else "result"
                    execution["blockerRecheck"] = {"status": "complete", field: {"checks": [issue]}}
                before = copy.deepcopy(task)
                self.assertFalse(dispatch.pending(server, task, active=True))
                with mock.patch.object(server, "run_review") as review:
                    self.assertFalse(dispatch.run(server, task["id"], execution["automaticRecovery"]["generation"]))
                review.assert_not_called()
                for key in ("result", "recovery", "blockerRecheck", "completionBlockers", "review"):
                    self.assertEqual(task["execution"].get(key), before["execution"].get(key))
                self.assertFalse(task["verification"]["approved"])
                self.assertFalse(task["git"]["committed"])

    def test_review_gap_cannot_hide_repair_even_after_status_normalization(self):
        for status in ("actionable", "pending_verification", "resolved"):
            task, _, _ = self.seed()
            execution = task["execution"]
            row = execution["checkResults"]["items"][0]
            issue = self.issue(row["recovery_issue_id"], status, "Repair the callback, then run independent Review")
            execution["blockerRecheck"] = {"status": "complete", "reportedResult": {"checks": [issue]},
                "result": {"checks": [{**issue, "status": "actionable", "next_action": "安排独立审查。"}]}}
            self.assertFalse(dispatch.pending(server, task, active=True))

    def test_administrative_handoff_and_unrelated_failed_scan_can_still_collect_evidence(self):
        task, _, _ = self.seed()
        execution = task["execution"]
        row = execution["checkResults"]["items"][0]
        execution["recovery"] = {"issues": [self.issue(row["recovery_issue_id"], action="安排独立审查。"),
            self.issue("device", "open", "用户在设备验收阶段运行原用例。") ]}
        execution["result"]["verification"].append({"check_id": "old-scan", "scope": "legacy logs",
            "check": "Legacy scan", "status": "failed", "command": "false", "result": "exit 1", "evidence": "exit 1"})
        self.assertTrue(dispatch.pending(server, task, active=True))

    def test_consumed_prior_repair_report_cannot_prevent_current_review(self):
        task, _, _ = self.seed()
        task["execution"]["blockerRecheck"] = {"consumedAt": "previous round",
            "result": {"checks": [self.issue("old-defect")]}}
        self.assertTrue(dispatch.pending(server, task, active=True))

    def test_fresh_same_id_resolution_replaces_old_actionable_but_stale_does_not(self):
        task, _, _ = self.seed()
        execution = task["execution"]
        old = self.issue("fixed-defect")
        execution["result"]["issues"] = [old]
        execution["recovery"] = {"issues": [copy.deepcopy(old)]}
        resolved = self.issue("fixed-defect", "pending_verification", "Device retest remains pending")
        report = {"can_continue": True, "summary": "Current fixed candidate", "checks": [resolved],
                  "rule_contract_digest": server.task_rules.current_digest(task)}
        execution["blockerRecheck"] = {"status": "complete", "baseline": copy.deepcopy(execution["checkResults"]["basis"]),
            "result": report, "reportedResult": copy.deepcopy(report)}
        self.assertTrue(dispatch.pending(server, task, active=True))
        execution["blockerRecheck"]["baseline"]["code_digest"] = "different candidate"
        self.assertFalse(dispatch.pending(server, task, active=True))

    def test_conflicting_projection_cannot_erase_a_current_defect(self):
        task, _, _ = self.seed()
        task["execution"]["result"]["issues"] = [self.issue("owner")]
        task["execution"]["recovery"] = {"issues": [self.issue("owner", "resolved")]}
        self.assertFalse(dispatch.pending(server, task, active=True))

    def test_duplicate_or_malformed_issues_gate_safely_without_throwing(self):
        for source in ("result", "recovery", "reportedResult", "recheck"):
            for items in ([self.issue("duplicate"), self.issue("duplicate", "resolved")],
                          [None], [{"id": ["not a string"]}], "not a list"):
                with self.subTest(source=source, items=items):
                    task, _, _ = self.seed()
                    execution = task["execution"]
                    if source in {"result", "recovery"}:
                        execution.setdefault(source, {})["issues"] = items
                    else:
                        field = "reportedResult" if source == "reportedResult" else "result"
                        execution["blockerRecheck"] = {"status": "complete", field: {"checks": items}}
                    self.assertEqual(dispatch._checks(task), [])


if __name__ == "__main__":
    unittest.main()
