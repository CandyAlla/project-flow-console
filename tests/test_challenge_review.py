"""Evidence-category and fail-closed checks for the optional Review method."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import unittest

import challenge_review
from codex_output import parse_structured_output


class ChallengeReviewTests(unittest.TestCase):
    def report(self):
        return {
            "verdict": "needs_fix", "summary": "Daily still increments the experiment counter.",
            "findings": [{
                "severity": "P1", "title": "Exclude Daily from the experiment counter",
                "file": "counter.py", "line": 12,
                "detail": "Daily reaches the unguarded increment before the mode check.",
                "evidence_kind": "source_confirmed",
                "requirement": "requirements.md:4 — Daily spends stock but never increments the experiment.",
                "trigger": "Use one item in Daily mode.",
                "impact": "The experiment cohort can be changed by an excluded game mode.",
                "evidence_refs": ["counter.py:12-16; requirements.md:4"],
            }],
            "verification_gaps": [],
            "challenge": {
                "scope": "Changed counter.py branch and direct caller; no device acceptance.",
                "checks": [{
                    "requirement": "requirements.md:4",
                    "expected": "Daily decrements stock once and leaves the experiment count unchanged.",
                    "counterexample": "Use one item in Daily with an experiment count of 4.",
                    "observation": "Source increments the experiment counter before checking Daily.",
                    "evidence_kind": "source_confirmed", "evidence_refs": ["counter.py:12-16"],
                }],
                "limitations": [],
            },
        }

    def test_confirmed_source_defect_retains_original_report(self):
        report = self.report()
        before = copy.deepcopy(report)
        self.assertEqual(challenge_review.validate(report), [])
        self.assertEqual(report, before)

    def test_actual_runtime_report_requires_observation_and_evidence(self):
        report = self.report()
        check = report["challenge"]["checks"][0]
        check.update(evidence_kind="runtime_reproduced", observation="Daily counter was 4 before use and 5 afterward.",
                     evidence_refs=["python3 isolated_counter.py; run.log:2-3"])
        report["findings"][0]["evidence_kind"] = "runtime_reproduced"
        report["findings"][0]["evidence_refs"] = ["run.log:2-3"]
        self.assertEqual(challenge_review.validate(report), [])
        check["evidence_refs"] = []
        self.assertTrue(challenge_review.validate(report))

    def test_unverified_risk_remains_visible_without_claiming_a_defect(self):
        report = self.report()
        report.update(verdict="pass", findings=[], verification_gaps=["No authorized device test for the callback order."])
        report["challenge"]["checks"][0].update(
            evidence_kind="unverified", observation="Native callback order cannot be established from these sources.",
            evidence_refs=[])
        report["challenge"]["limitations"] = ["Static Review only; device run still required."]
        self.assertEqual(challenge_review.validate(report), [])
        for field in ("verification_gaps", "limitations"):
            broken = copy.deepcopy(report)
            target = broken if field == "verification_gaps" else broken["challenge"]
            target[field] = []
            self.assertTrue(challenge_review.validate(broken))

    def test_unverified_finding_cannot_masquerade_as_confirmed_defect(self):
        report = self.report()
        report["findings"][0]["evidence_kind"] = "unverified"
        self.assertTrue(challenge_review.validate(report))

    def test_missing_requirement_counterexample_or_location_is_rejected(self):
        for field in ("requirement", "expected", "counterexample", "observation"):
            report = self.report()
            report["challenge"]["checks"][0][field] = "  "
            with self.subTest(field=field):
                self.assertTrue(challenge_review.validate(report))
        for field in ("requirement", "trigger", "impact", "file"):
            report = self.report()
            report["findings"][0][field] = "  "
            with self.subTest(field=field):
                self.assertTrue(challenge_review.validate(report))
        for line in (0, -1, True):
            report = self.report()
            report["findings"][0]["line"] = line
            with self.subTest(line=line):
                self.assertTrue(challenge_review.validate(report))

    def test_pass_cannot_suppress_confirmed_findings_or_invent_needs_fix(self):
        report = self.report()
        report["verdict"] = "pass"
        self.assertTrue(challenge_review.validate(report))
        report = self.report()
        report["findings"] = []
        self.assertTrue(challenge_review.validate(report))

    def test_missing_empty_or_unknown_challenge_record_fails_closed(self):
        for value in (None, [], False, {}, "claim", {"vote": "pass"}):
            report = self.report()
            report["challenge"] = value
            with self.subTest(value=value):
                self.assertTrue(challenge_review.validate(report))
        for mutate in (
            lambda report: report.pop("challenge"),
            lambda report: report["challenge"].update(checks=[]),
            lambda report: report["challenge"].update(votes=3),
            lambda report: report.update(approved=True),
            lambda report: report["findings"][0].pop("evidence_refs"),
        ):
            report = self.report()
            mutate(report)
            before = copy.deepcopy(report)
            self.assertTrue(challenge_review.validate(report))
            self.assertEqual(report, before)
        for payload in (None, [], "pass", True):
            self.assertTrue(challenge_review.validate(payload))

    def test_blank_evidence_and_placeholder_gaps_are_rejected(self):
        for target in ("check", "finding", "gap", "limitation", "summary", "scope"):
            report = self.report()
            if target == "check":
                report["challenge"]["checks"][0]["evidence_refs"] = [" "]
            elif target == "finding":
                report["findings"][0]["evidence_refs"] = [" "]
            elif target == "gap":
                report["verification_gaps"] = [" "]
            elif target == "limitation":
                report["challenge"]["limitations"] = [" "]
            elif target == "summary":
                report["summary"] = " "
            else:
                report["challenge"]["scope"] = " "
            with self.subTest(target=target):
                self.assertTrue(challenge_review.validate(report))

    def test_stored_schema_accepts_legacy_without_optional_fields(self):
        schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/review.schema.json").read_text())
        legacy = {"verdict": "pass", "summary": "legacy", "findings": [], "verification_gaps": []}
        self.assertEqual(parse_structured_output(json.dumps(legacy), schema)[0], legacy)
        self.assertTrue(challenge_review.validate(legacy))

    def test_request_schema_adds_or_removes_only_optional_challenge_fields(self):
        schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/review.schema.json").read_text())
        before = copy.deepcopy(schema)
        enabled = challenge_review.schema_for_review(schema, True)
        disabled = challenge_review.schema_for_review(schema, False)
        self.assertEqual(schema, before)
        self.assertIn("challenge", enabled["required"])
        self.assertNotIn("challenge", disabled["properties"])
        fields = {"evidence_kind", "requirement", "trigger", "impact", "evidence_refs"}
        enhanced_finding = enabled["properties"]["findings"]["items"]
        legacy_finding = disabled["properties"]["findings"]["items"]
        self.assertTrue(fields <= set(enhanced_finding["required"]))
        self.assertFalse(fields & set(legacy_finding["properties"]))
        self.assertEqual(enabled["properties"]["knowledge_review"], before["properties"]["knowledge_review"])
        self.assertEqual(disabled["properties"]["rule_contract_digest"], before["properties"]["rule_contract_digest"])


if __name__ == "__main__":
    unittest.main()
