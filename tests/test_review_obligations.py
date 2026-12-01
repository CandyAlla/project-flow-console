"""Retained findings cannot disappear behind a scoped Review's overall pass."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import unittest

import blocker_recovery
from codex_output import parse_structured_output
import review_obligations as obligations


class ReviewObligationTests(unittest.TestCase):
    def setUp(self):
        self.findings = [
            {"severity": "P1", "title": "A late ad callback rewards the next request", "line": 20,
             "file": "Assets/AdsHelper.cs", "detail": "The old callback reads the new request's global reward handler."},
            {"severity": "P2", "title": "Read-only debug display writes the real group", "line": 30,
             "file": "Assets/DebugPanel.cs", "detail": "The group button persists a replacement group on click."},
            {"severity": "P3", "title": "New debug item is not first in its section", "line": 31,
             "file": "Assets/DebugPanel.cs", "detail": "The new item follows two pre-existing experiments."},
        ]
        self.previous = {"verdict": "needs_fix", "findings": copy.deepcopy(self.findings),
                         "verification_gaps": ["Device, Firebase and old-package upgrade are pending."]}
        self.basis = {"worktree": "/repo", "head": "a" * 40, "code_digest": "b" * 64,
                      "plan_digest": "c" * 64, "rule_contract_digest": "d" * 64}
        self.request = obligations.request(self.previous, self.basis)

    def report(self):
        return {"verdict": "pass", "summary": "All prior source findings rechecked; runtime acceptance pending.",
                "findings": [], "verification_gaps": ["Device, Firebase and real upgrade remain pending."],
                "finding_resolution_digest": self.request["request_digest"],
                "finding_resolutions": [
                    {"finding_id": row["finding_id"], "status": "resolved",
                     "detail": "Read current source and checked the original trigger and subsequent operation.",
                     "evidence_refs": [row["finding"]["file"] + ":25", "python3 check_callback.py; review.log:4"]}
                    for row in self.request["obligations"]]}

    def test_stable_identity_matches_existing_blocker_and_ignores_line_changes(self):
        execution = {"automaticRecovery": {"readOnlyVerification": True}, "review": self.previous}
        existing = blocker_recovery.review_blockers(execution)
        self.assertEqual({row["id"] for row in existing},
                         {row["finding_id"] for row in self.request["obligations"]})
        moved = copy.deepcopy(self.findings[0])
        moved["line"] += 500
        self.assertEqual(obligations.finding_id(moved), obligations.finding_id(self.findings[0]))
        moved["detail"] += " A new failure mode."
        self.assertNotEqual(obligations.finding_id(moved), obligations.finding_id(self.findings[0]))

    def test_scoped_review_cannot_hide_two_unreviewed_debug_findings(self):
        report = self.report()
        report["summary"] = "Ad callback fixed. Two debug issues were outside the whitelist and remain unreviewed."
        for row in report["finding_resolutions"][1:]:
            row.update(status="needs_review", detail="Original file is outside this review's whitelist.", evidence_refs=[])
        errors = obligations.validate(report, self.request, self.basis)
        self.assertEqual(len(errors), 2)
        self.assertTrue(all("不据此重复实施" in error for error in errors))
        self.assertEqual(report["verdict"], "pass")  # Raw report retained, not silently rewritten.
        self.assertEqual(report["findings"], [])

    def test_omitted_duplicate_unknown_and_blank_rows_do_not_close_previous_findings(self):
        for kind in ("missing_field", "omitted", "duplicate", "unknown", "blank", "extra"):
            with self.subTest(kind=kind):
                report = self.report()
                if kind == "missing_field": report.pop("finding_resolutions")
                if kind == "omitted": report["finding_resolutions"].pop()
                if kind == "duplicate": report["finding_resolutions"][1] = report["finding_resolutions"][0].copy()
                if kind == "unknown": report["finding_resolutions"][0]["finding_id"] = "review-finding-" + "0" * 20
                if kind == "blank": report["finding_resolutions"][0]["detail"] = " "
                if kind == "extra": report["finding_resolutions"][0]["approved"] = True
                self.assertTrue(obligations.validate(report, self.request, self.basis))

    def test_valid_current_closures_leave_runtime_acceptance_pending(self):
        report = self.report()
        before = copy.deepcopy(report)
        self.assertEqual(obligations.validate(report, self.request, self.basis), [])
        self.assertEqual(report, before)
        record = obligations.assessment(report, self.request, self.basis, {"runId": "independent-review"})
        task = {"execution": {"review": report, "reviewObligations": record}}
        view = obligations.view(task)
        self.assertFalse(view["requires_review"])
        self.assertFalse(view["legacy"])
        self.assertEqual([row["status"] for row in view["items"]], ["resolved"] * 3)
        self.assertEqual(report["verification_gaps"], before["verification_gaps"])

    def test_each_current_candidate_input_change_rejects_old_closure(self):
        for field in self.basis:
            with self.subTest(field=field):
                changed = {**self.basis, field: "changed"}
                self.assertTrue(obligations.validate(self.report(), self.request, changed))
        for changed in (None, {}):
            self.assertTrue(obligations.validate(self.report(), self.request, changed))

    def test_digest_cannot_substitute_for_coverage_or_evidence(self):
        for refs in ([], ["Resolved"], ["Agent says all fixed"], [" "]):
            report = self.report()
            report["finding_resolutions"][0]["evidence_refs"] = refs
            self.assertTrue(obligations.validate(report, self.request, self.basis))
        report = self.report()
        report["finding_resolution_digest"] = "0" * 64
        self.assertTrue(obligations.validate(report, self.request, self.basis))
        changed = copy.deepcopy(self.request)
        changed["obligations"].pop()
        self.assertTrue(obligations.validate(self.report(), changed, self.basis))

    def test_known_defect_must_remain_a_finding_and_repaired_finding_cannot_remain_open(self):
        report = self.report()
        report["finding_resolutions"][0]["status"] = "needs_fix"
        self.assertTrue(obligations.validate(report, self.request, self.basis))
        report.update(verdict="needs_fix", findings=[copy.deepcopy(self.findings[0])])
        report["findings"][0]["line"] = 35
        self.assertEqual(obligations.validate(report, self.request, self.basis), [])
        report["finding_resolutions"][0]["status"] = "resolved"
        self.assertTrue(obligations.validate(report, self.request, self.basis))

    def test_prior_malformed_findings_are_not_silently_dropped(self):
        for previous in ({"verdict": "needs_fix", "findings": []},
                         {"verdict": "needs_fix", "findings": [None]},
                         {"verdict": "needs_fix", "findings": "bad"}):
            request = obligations.request(previous, self.basis)
            self.assertTrue(obligations.required(request))
            self.assertTrue(obligations.validate(self.report(), request, self.basis))

    def test_retry_keeps_malformed_input_errors_when_latest_report_has_no_findings(self):
        for findings in ([None], [self.findings[0], None], "invalid"):
            with self.subTest(findings=findings):
                original = {"verdict": "needs_fix", "findings": copy.deepcopy(findings)}
                first = obligations.request(original, self.basis)
                snapshot = copy.deepcopy(first)
                self.assertTrue(first["errors"])
                self.assertEqual(first["source_records"], [{"origin": "previous_review", "value": original}])
                latest = {"verdict": "pass", "summary": "No new findings", "findings": [],
                          "verification_gaps": []}
                for _ in range(2):
                    retry = obligations.request(latest, self.basis, pending_request=first)
                    self.assertTrue(obligations.required(retry))
                    self.assertEqual(retry["errors"], first["errors"])
                    self.assertEqual(retry["obligations"], first["obligations"])
                    self.assertEqual(retry["source_records"], first["source_records"])
                    latest.update(finding_resolution_digest=retry["request_digest"], finding_resolutions=[
                        {"finding_id": row["finding_id"], "status": "resolved", "detail": "Read current source.",
                         "evidence_refs": [row["finding"]["file"] + ":25"]}
                        for row in retry["obligations"]])
                    self.assertEqual(obligations.validate(latest, retry, self.basis), retry["errors"])
                    self.assertIn(retry["errors"][0], obligations.prompt(retry))
                    first = retry
                self.assertEqual(first, snapshot)
                self.assertEqual(original["findings"], findings)

    def test_retry_cannot_erase_error_by_rewriting_pending_request_or_using_new_basis(self):
        pending = obligations.request({"verdict": "needs_fix", "findings": [None]}, self.basis)
        corrected_basis = {**self.basis, "code_digest": "e" * 64}
        retry = obligations.request({}, corrected_basis, pending_request=pending)
        self.assertEqual(retry["errors"], pending["errors"])
        self.assertNotEqual(retry["request_digest"], pending["request_digest"])
        tampered = copy.deepcopy(pending)
        tampered["errors"] = []
        retry = obligations.request({}, self.basis, pending_request=tampered)
        self.assertTrue(retry["errors"])
        self.assertTrue(obligations.required(retry))

    def test_retry_deduplicates_known_findings_without_clearing_prior_input_error(self):
        first = obligations.request({"verdict": "needs_fix", "findings": [*self.findings, None]}, self.basis)
        previous_snapshot = copy.deepcopy(self.previous)
        retry = obligations.request(self.previous, self.basis, pending_request=first)
        self.assertEqual(retry["obligations"], first["obligations"])
        self.assertEqual(retry["errors"], first["errors"])
        self.assertEqual(self.previous, previous_snapshot)

    def test_known_issue_repeated_by_commit_review_is_deduplicated(self):
        request = obligations.request(self.previous, self.basis, self.previous["findings"])
        self.assertEqual(len(request["obligations"]), 3)
        self.assertEqual(request, self.request)

    def test_legacy_view_preserves_completed_task_and_labels_missing_records(self):
        task = {"stage": "verify", "git": {"committed": True},
                "execution": {"status": "complete", "review": {"verdict": "pass", "findings": []},
                              "previousReview": self.previous}}
        before = copy.deepcopy(task)
        view = obligations.view(task)
        self.assertTrue(view["legacy"])
        self.assertFalse(view["requires_review"])
        self.assertEqual(len(view["items"]), 3)
        self.assertTrue(all(row["status"] == "unverified" for row in view["items"]))
        self.assertEqual(task, before)

    def test_a_different_raw_report_cannot_reuse_saved_closures(self):
        report = self.report()
        record = obligations.assessment(report, self.request, self.basis)
        changed = copy.deepcopy(report)
        changed["summary"] = "A different report"
        task = {"execution": {"review": changed, "previousReview": self.previous, "reviewObligations": record}}
        view = obligations.view(task)
        self.assertTrue(view["legacy"])
        self.assertTrue(all(row["status"] == "unverified" for row in view["items"]))

    def test_schema_enables_coverage_only_for_a_new_findings_request(self):
        schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/review.schema.json").read_text())
        active = obligations.schema_for_review(schema, self.request)
        payload = self.report()
        self.assertEqual(parse_structured_output(json.dumps(payload), active)[0], payload)
        payload.pop("finding_resolutions")
        with self.assertRaises(ValueError):
            parse_structured_output(json.dumps(payload), active)
        inactive = obligations.schema_for_review(schema, obligations.request({}, self.basis))
        self.assertNotIn("finding_resolutions", inactive["properties"])
        legacy = {"verdict": "pass", "summary": "Initial review", "findings": [], "verification_gaps": []}
        self.assertEqual(parse_structured_output(json.dumps(legacy), inactive)[0], legacy)
        self.assertEqual(parse_structured_output(json.dumps(legacy), schema)[0], legacy)
        self.assertNotIn("finding_resolutions", schema["required"])


if __name__ == "__main__":
    unittest.main()
