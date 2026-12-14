"""A partial independent report may be corrected once by a current recheck."""
import copy
from datetime import datetime, timedelta
import json
import unittest
from unittest import mock

import director_execution
import review_evidence_dispatch as dispatch
import test_review_evidence_dispatch as fixture

server = fixture.server


class PartialReviewContinuationTests(unittest.TestCase):
    setUp = fixture.ReviewEvidenceTests.setUp
    tearDown = fixture.ReviewEvidenceTests.tearDown
    seed_gap = fixture.ReviewEvidenceTests.seed_gap
    seed_execution_task = fixture.ReviewEvidenceTests.seed_execution_task
    quick_result = fixture.ReviewEvidenceTests.quick_result

    def seed_partial(self):
        identity, digest, scope = self.seed_gap()
        task = server.TASKS[identity]
        rules = task.pop("ruleContract")
        second = {**rules["checks"][0], "check_id": "upgrade-review", "scope": "historical load paths"}
        server.task_rules.update_from_discussion(task, {"rule_contract": {
            "rules": rules["rules"], "checks": [*rules["checks"], second]}}, "now")
        server.task_rules.confirm(task, "approved")
        digest = server.task_rules.current_digest(task)
        task["plan"]["ruleContractDigest"] = digest
        execution = task["execution"]
        execution["result"].update(rule_contract_digest=digest, outcome="blocked",
            blockers=["Existing full delivery gate still needs evidence"],
            verification=[*execution["result"]["verification"], {
                "check_id": second["check_id"], "scope": second["scope"], "status": "skipped",
                "check": "Upgrade source review", "command": "", "evidence": "", "result": "Pending"}])
        server.blocking_verification_checks(task, execution["result"])
        server.arm_automatic_recovery(execution, continuous=True)
        task["activeJob"] = "execution"
        with mock.patch.object(server, "run_codex_structured", side_effect=self.reviewer(task, second_pass=False)):
            self.assertTrue(dispatch.run(server, identity, execution["automaticRecovery"]["generation"]))
        task.update(activeJob=None, jobState="idle", directorRequirementId="approved-requirement")
        execution["automaticRecovery"].update(status="waiting_for_change", stopReason="local_check_evidence")
        first = execution["evidenceReviewRuns"][-1]
        self.assertEqual(first["status"], "complete")
        self.assertEqual([c["check_id"] for c in first["observed"]], ["source-review"])
        self.assertFalse(dispatch.pending(server, task))
        self.add_recheck(task)
        return task

    def reviewer(self, task, *, second_pass):
        def respond(identity, _operation, command, _cwd, _path, slot, **kwargs):
            self.assertEqual(slot, "review")
            self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
            checks = dispatch.active_checks(identity)
            self.assertTrue(checks)
            if second_pass:
                self.assertEqual([check["check_id"] for check in checks], ["upgrade-review"])
                self.assertIn("已定位可用资料", command[-1])
                self.assertIn("historical-source-evidence", command[-1])
            task["execution"]["lastCodexRun"] = {"sessionSlot": "review",
                "runId": "second-independent" if second_pass else "first-independent",
                "finishedAt": server.now_iso(), "toolCompletions": 3}
            return {"verdict": "pass", "summary": "Current source inspected", "findings": [],
                    "verification_gaps": ["Real upgrade requires original packages and devices"],
                    "rule_contract_digest": server.task_rules.current_digest(task),
                    "check_reviews": [{"check_id": check["check_id"], "scope": check["scope"],
                        "status": "passed" if second_pass or check["check_id"] == "source-review" else "skipped",
                        "result": "Actual source inspected" if second_pass else "Partial review",
                        "evidence_refs": ["feature.cs:1"]} for check in checks]}, "review-thread"
        return respond

    def add_recheck(self, task):
        execution = task["execution"]
        row = next(row for row in execution["checkResults"]["items"] if row["check_id"] == "upgrade-review")
        issue = {"id": row["recovery_issue_id"], "status": "actionable",
                 "finding": "Existing historical source permits independent Review",
                 "evidence": ["historical-source-evidence: old format and current candidate identified"],
                 "next_action": "安排独立审查。"}
        report = {"can_continue": True, "summary": "Only the unobserved source check needs Review",
                  "checks": [issue], "rule_contract_digest": server.task_rules.current_digest(task)}
        path = server.task_dir(task["id"]).resolve() / "blocker-recheck-999.json"
        path.write_text(json.dumps(report))
        at = datetime.fromisoformat(execution["evidenceReviewRuns"][-1]["finishedAt"]) + timedelta(seconds=1)
        execution["blockerRecheck"] = {"status": "complete", "startedAt": at.isoformat(),
            "baseline": copy.deepcopy(execution["checkResults"]["basis"]),
            "blockers": [{"id": issue["id"], "finding": issue["finding"]}],
            "run": {"sessionSlot": "blockerRecheck", "runId": "current-recheck",
                "finishedAt": at.isoformat(), "toolCompletions": 3, "outputPath": str(path)},
            "reportedResult": copy.deepcopy(report), "result": copy.deepcopy(report),
            "acceptedResultFingerprint": server.execution_result_fingerprint(task)}
        execution["recovery"] = server.blocker_recovery.recovery_state([issue])

    def test_fresh_recheck_routes_only_skipped_sibling_to_formal_review(self):
        task = self.seed_partial()
        execution = task["execution"]
        original_gate = copy.deepcopy((task["verification"], task["git"], execution["result"]["blockers"]))
        queue = []
        def enqueue(task_id, job, callback):
            self.assertEqual((task_id, job), (task["id"], "execution"))
            task.update(activeJob=job, jobState="queued")
            execution["status"] = "queued"
            queue.append(callback)
        with mock.patch.object(server, "launch_job", side_effect=enqueue), \
                mock.patch.object(server, "run_implementation", side_effect=AssertionError("No writer")), \
                mock.patch.object(server, "can_handoff_required_review", return_value=True), \
                mock.patch.object(server, "run_codex_structured", side_effect=self.reviewer(task, second_pass=True)) as review:
            self.assertTrue(dispatch.pending(server, task))
            status, _ = director_execution._step(server, copy.deepcopy(task), lambda: True)
            self.assertEqual(status, "review")
            self.assertEqual(len(queue), 1)
            self.assertTrue(queue[0]())
            review.assert_called_once()
        self.assertNotIn("directorCheckRecovery", execution)
        self.assertEqual((task["verification"], task["git"], execution["result"]["blockers"]), original_gate)
        self.assertEqual(execution["evidenceReviewRuns"][-1]["recheckContinuation"]["runId"], "current-recheck")
        self.assertTrue(all(row["status"] == "passed" for row in execution["result"]["verification"]))
        self.assertFalse(dispatch.pending(server, task, active=True))

    def test_stale_unbound_or_prerequisite_recheck_does_not_create_retry(self):
        task = self.seed_partial()
        original = copy.deepcopy(task)
        for scenario in ("basis", "fingerprint", "receipt", "before_review", "accepted_action",
                         "source_action", "source_file", "external", "repair", "paused"):
            with self.subTest(scenario=scenario):
                current = copy.deepcopy(original)
                e = current["execution"]
                r = e["blockerRecheck"]
                if scenario == "basis": r["baseline"]["code_digest"] = "different"
                if scenario == "fingerprint": r["acceptedResultFingerprint"] = "stale"
                if scenario == "receipt": r["run"]["toolCompletions"] = 0
                if scenario == "before_review": r["startedAt"] = "2000-01-01T00:00:00+00:00"
                if scenario == "accepted_action": r["result"]["checks"][0]["next_action"] = "先修复存档覆盖，再安排独立审查。"
                if scenario == "source_action": r["reportedResult"]["checks"][0]["next_action"] = "先取得产品批准，再安排独立审查。"
                if scenario == "source_file": r["run"]["outputPath"] += ".missing"
                if scenario == "external": r["result"]["checks"][0].update(status="open", next_action="等待产品批准")
                if scenario == "repair": e["result"]["issues"] = [{"id": "repair", "status": "actionable",
                    "finding": "Save overwrites original", "next_action": "Repair save guard", "evidence": ["feature.cs:1"]}]
                if scenario == "paused": e["automaticRecovery"]["status"] = "paused"
                self.assertFalse(dispatch.pending(server, current))

    def test_second_skipped_report_cannot_loop_with_another_recheck_id(self):
        task = self.seed_partial()
        execution = task["execution"]
        task.update(activeJob="execution", jobState="queued")
        execution["status"] = "queued"
        with mock.patch.object(server, "run_codex_structured", side_effect=self.reviewer(task, second_pass=False)) as review:
            self.assertTrue(dispatch.run(server, task["id"], execution["automaticRecovery"]["generation"]))
            review.assert_called_once()
        task.update(activeJob=None, jobState="idle")
        execution["automaticRecovery"].update(status="waiting_for_change", stopReason="local_check_evidence")
        self.add_recheck(task)
        execution["blockerRecheck"]["run"]["runId"] = "repeated-recheck"
        self.assertFalse(dispatch.pending(server, task))
        # A deliberately queued run must also respect dispatch deduplication.
        task.update(activeJob="execution", jobState="queued")
        execution["status"] = "queued"
        with mock.patch.object(server, "run_review") as review, mock.patch.object(server, "execution_job") as writer:
            self.assertFalse(dispatch.run(server, task["id"], execution["automaticRecovery"]["generation"]))
        review.assert_not_called()
        writer.assert_not_called()

    def test_transport_retry_continues_the_same_corrective_producer(self):
        task = self.seed_partial()
        execution = task["execution"]
        generation = execution["automaticRecovery"]["generation"]
        task.update(activeJob="execution", jobState="queued")
        execution["status"] = "queued"
        error = server.ExecutionServiceError("Review timed out", code="timeout")
        with mock.patch.object(server, "run_review", side_effect=error):
            with self.assertRaises(server.ExecutionServiceError):
                dispatch.run(server, task["id"], generation)
        execution.update(phase="review", status="running")
        execution["automaticRecovery"]["status"] = "retrying"
        with mock.patch.object(server, "run_codex_structured", side_effect=self.reviewer(task, second_pass=True)) as reviewer:
            self.assertTrue(dispatch.resume_interrupted(server, task, generation))
            reviewer.assert_called_once()
        self.assertEqual([r["status"] for r in execution["evidenceReviewRuns"]],
                         ["complete", "interrupted", "complete"])
        self.assertEqual(execution["evidenceReviewRuns"][-1]["recheckContinuation"]["runId"], "current-recheck")

    def test_supplemental_review_check_keeps_child_run_provenance(self):
        task = self.seed_partial()
        execution = task["execution"]
        generation = execution["automaticRecovery"]["generation"]
        task.update(activeJob="execution", jobState="queued")
        execution["status"] = "queued"
        model = self.reviewer(task, second_pass=True)
        def supplemented(*args, **kwargs):
            report, thread = model(*args, **kwargs)
            execution["lastCodexRun"]["reportRecovery"] = {"kind": "reportSupplement", "status": "validated",
                "addedCheckReviews": copy.deepcopy(report["check_reviews"]),
                "run": {"runId": "supplemental-review-run", "finishedAt": server.now_iso(),
                        "sessionSlot": "reportSupplement", "toolCompletions": 1}}
            return report, thread
        with mock.patch.object(server, "run_codex_structured", side_effect=supplemented):
            self.assertTrue(dispatch.run(server, task["id"], generation))
        row = next(row for row in execution["result"]["verification"] if row["check_id"] == "upgrade-review")
        self.assertEqual(row["verification_context"]["run_id"], "supplemental-review-run")


if __name__ == "__main__":
    unittest.main()
