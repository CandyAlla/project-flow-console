"""Handoff measurements follow the issue, candidate and accepted producer."""
import unittest

import handoff_timing as timing


class BlockerHandoffTests(unittest.TestCase):
    def test_duplicate_and_late_callbacks_never_complete_another_scope_or_candidate(self):
        task = {"id": "task"}
        first = {"head": "head", "code_digest": "one", "plan_digest": "plan"}
        second = {**first, "code_digest": "two"}
        checks = timing.check_issues([{"check_id": "check", "scope": s} for s in ("android", "ios")])
        timing.detect(task, first, checks, "01")
        timing.detect(task, first, checks, "02")
        timing.dispatch(task, first, checks, "local_check", "claim-1", "03")
        timing.dispatch(task, first, checks[:1], "local_check", "retry", "04")
        timing.ready(task, "claim-1", checks, "05")
        timing.ready(task, "retry", checks[:1], "06")
        timing.detect(task, second, checks[:1], "07")
        timing.dispatch(task, second, checks[:1], "local_check", "claim-2", "08")
        timing.resume(task, second, "review", "09")
        timing.resume(task, first, "blocker_recheck", "10")
        timing.dispatch(task, first, checks[:1], "local_check", "retry", "11")
        rows = task["execution"]["blockerHandoffs"]
        self.assertEqual(len(rows), 3)
        self.assertEqual([r["detectedAt"] for r in rows], ["01", "01", "07"])
        self.assertEqual([r["evidenceReadyAt"] for r in rows], ["06", "05", None])
        self.assertEqual([r["resumedAt"] for r in rows], ["10", "10", None])
        self.assertEqual([a["id"] for a in rows[0]["attempts"]], ["claim-1", "retry"])
        timing.detect(task, first, checks[:1], "12")
        self.assertEqual(rows[-1]["round"], 2)
        self.assertIsNone(rows[-1]["dispatchedAt"])

    def test_plan_correction_resumes_only_on_the_observed_replacement(self):
        task = {"id": "task"}
        old = {"head": "head", "code_digest": "one", "plan_digest": "old"}
        changed = {**old, "plan_digest": "corrected"}
        issues = [{"issueId": "conflict", "check": {"check_id": "max", "scope": "anchor"}}]
        timing.dispatch(task, old, issues, "scope_correction", "claim", "02")
        timing.ready(task, "claim", issues, "03", resume_basis=changed)
        timing.resume(task, old, "review", "04")
        record, = task["execution"]["blockerHandoffs"]
        self.assertIsNone(record["detectedAt"])  # The original discovery predates instrumentation.
        self.assertIsNone(record["resumedAt"])
        timing.resume(task, changed, "blocker_recheck", "05")
        self.assertEqual(record["resumedAt"], "05")

    def test_repair_report_needs_current_independent_evidence_for_each_finding(self):
        task = {"id": "task"}
        old = {"head": "HEAD", "code_digest": "original"}
        repaired = {**old, "code_digest": "repaired"}
        report = {"verdict": "needs_fix", "findings": [
            {"file": "feature.cs", "title": name, "severity": "P1", "detail": "Lost state"}
            for name in ("First failure", "Second failure")]}
        issues = timing.findings(report)
        timing.detect(task, old, issues, "01")
        timing.implementation_started(task, old, "repair", "02", report)
        timing.bind_repair_candidate(task, "repair", report, repaired)
        rows = task["execution"]["blockerHandoffs"]
        self.assertFalse(any(r["evidenceReadyAt"] for r in rows))
        review = {"finding_resolutions": [{"finding_id": issues[0]["issueId"], "status": "resolved",
                                           "evidence_refs": ["feature.cs:2"]},
                                          {"finding_id": issues[1]["issueId"], "status": "needs_fix",
                                           "evidence_refs": ["feature.cs:3"]}]}
        run = {"runId": "review", "sessionSlot": "review"}
        audit = {"raw": review, "run": run, "errors": ["invalid candidate"]}
        task["execution"].update(reviewObligations=audit, lastCodexRun=run)
        timing.register_finding_resolutions(task, repaired, review, "03")
        audit["errors"] = []
        timing.register_finding_resolutions(task, old, review, "04")
        self.assertFalse(any(r["evidenceReadyAt"] for r in rows))
        timing.register_finding_resolutions(task, repaired, review, "05")
        timing.resume(task, repaired, "verify", "06")
        self.assertEqual([(r["evidenceReadyAt"], r["resumedAt"]) for r in rows], [("05", "06"), (None, None)])
        self.assertEqual(rows[0]["evidenceRunId"], "review")
