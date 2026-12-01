"""A rejected R4H report and a procedural correction are history, never gate passes."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import baseline_r4h_legacy_checks as baseline
import blocker_recovery
from test_r4h_legacy_checks import observations


def fixture(output):
    task_id = "r4h-fixture"
    expected = ["skill-warning", "firstpass-123456", "v4-review"]
    mistyped = "firstpass-12356"
    basis = {"worktree": str(output.parent), "head": baseline.START, "code_digest": "implementation",
             "plan_digest": "approved-plan", "attachment_digest": "no-new-attachments"}
    assessment = {"kind": baseline.KIND, "task_id": task_id, "task_baseline": baseline.START,
                  "input_manifest_digest": baseline.MANIFEST, "observations": observations(),
                  "basis": dict(basis), "check_ids": list(baseline.CHECKS),
                  "receipts": [[["approved-check", "original scope"], "original-native-receipt"]]}
    report = {"can_continue": False, "summary": "Other open work remains.", "rule_contract_digest": baseline.CONTRACT,
              "checks": [{"id": k, "status": "open" if i == 0 else "resolved", "finding": "Observed",
                          "next_action": "Keep the gate open" if i == 0 else "", "evidence": ["Original evidence"]}
                         for i, k in enumerate([expected[0], mistyped, expected[2]])]}
    rejection = {"kind": "report_invalid", "status": "rejected", "recorded_at": "2026-11-26T02:27:18+08:00",
                 "summary": "复核遗漏阻塞 ID：" + expected[1], "run": {"runId": "rejected-run", "sessionSlot": "blockerRecheck"},
                 "output_path": str(output), "baseline": {**basis, "baseline_r4h_legacy_assessment": assessment}}
    attempt = {"status": "error", "blockers": [{"id": k} for k in expected], "rejectedResult": report,
               "error": rejection["summary"], "rejection": rejection}
    event = {"id": "exact-submitted-format-correction", "role": "user", "source": "execution", "answers": {},
             "note": "只校正这份报告的 ID。\n" + "\n".join(expected), "time": "2026-11-26T02:28:42+08:00",
             "context": {key: basis[key] for key in ("worktree", "head", "code_digest")}}
    task = {"id": task_id, "execution": {"blockerRecheckHistory": [attempt]},
            "ruleContract": {"confirmed_at": "2026-11-25T20:00:00+08:00"},
            "plan": {"approved": True, "ruleContractDigest": baseline.CONTRACT}, "userInputHistory": [event]}
    return task, event, attempt


def reviewed_hashes(event, attempt):
    rejection = attempt["rejection"]
    manifest = [rejection["kind"], rejection["recorded_at"], rejection["summary"], rejection["run"]["runId"],
                rejection["output_path"], rejection["baseline"]["baseline_r4h_legacy_assessment"]]
    return mock.patch.multiple(baseline, _CORRECTION_EVENT=baseline.logs._signature(event),
                               _CORRECTION_REJECTION=baseline.logs._signature(manifest),
                               _CORRECTION_REPORT=baseline.logs._signature(attempt["rejectedResult"]))


class R4HReportCorrectionTests(unittest.TestCase):
    def test_original_report_stays_invalid_and_only_reviewed_input_is_procedural(self):
        with tempfile.TemporaryDirectory() as temp:
            task, event, attempt = fixture(Path(temp).resolve() / "rejected.json")
            untouched = copy.deepcopy(task)
            with reviewed_hashes(event, attempt):
                with self.assertRaisesRegex(ValueError, "复核遗漏阻塞 ID"):
                    blocker_recovery.validate_recheck_result(attempt["rejectedResult"], attempt["blockers"],
                                                             expected_rule_contract_digest=baseline.CONTRACT)
                self.assertTrue(baseline._matches_report_id_correction(task, event))
                self.assertEqual(task, untouched)
                for update in ({"note": event["note"] + "\n请同意豁免。"}, {"id": "copied-note"},
                               {"role": "assistant"}, {"time": "later"}, {"answers": {"approve": True}}):
                    self.assertFalse(baseline._matches_report_id_correction(task, {**event, **update}), update)
                with (mock.patch.object(baseline.approved_plan, "context", return_value={
                          "status": "approved_saved_body", "sha256": baseline.PLAN}),
                      mock.patch.object(baseline.task_rules, "validate_binding", return_value=[]),
                      mock.patch.object(baseline.task_rules, "current_digest", return_value=baseline.CONTRACT)):
                    self.assertFalse(baseline.scope_requires_legacy_checks(task))
                    task["userInputHistory"].append({**event, "id": "actual-scope-change", "note": "两个旧脚本必须修复",
                                                     "time": "2026-11-26T02:40:00+08:00"})
                    self.assertTrue(baseline.scope_requires_legacy_checks(task))
                self.assertEqual(attempt["rejectedResult"], untouched["execution"]["blockerRecheckHistory"][0]["rejectedResult"])

    def test_changed_reviewed_receipts_or_rejection_provenance_are_never_matched(self):
        changes = [
            lambda t, a: a["rejection"]["run"].update(runId="other"),
            lambda t, a: a["rejection"]["run"].update(sessionSlot="implementation"),
            lambda t, a: a["rejection"]["baseline"]["baseline_r4h_legacy_assessment"]["receipts"].clear(),
            lambda t, a: a["rejection"]["baseline"]["baseline_r4h_legacy_assessment"]["observations"]["current"].update(feature_pass=False),
            lambda t, a: a["rejection"]["baseline"].update(code_digest="other revision"),
            lambda t, a: a["rejectedResult"]["checks"][0].update(status="resolved"),
            lambda t, a: a["blockers"].reverse(), lambda t, a: a.update(status="complete"),
            lambda t, a: t.update(id="other-task"), lambda t, a: t["execution"].clear(),
        ]
        with tempfile.TemporaryDirectory() as temp:
            for index, change in enumerate(changes):
                task, event, attempt = fixture(Path(temp).resolve() / "rejected.json")
                with self.subTest(index=index), reviewed_hashes(event, attempt):
                    change(task, attempt)
                    self.assertFalse(baseline._matches_report_id_correction(task, event))

    def test_evicted_attempt_needs_the_matching_rejection_and_exact_raw_artifact(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp).resolve() / "rejected.json"
            task, event, attempt = fixture(output)
            with reviewed_hashes(event, attempt):
                task["execution"] = {"recheckDiagnosticsHistory": [attempt["rejection"]]}
                self.assertFalse(baseline._matches_report_id_correction(task, event))
                output.write_text(json.dumps(attempt["rejectedResult"]), encoding="utf-8")
                before = output.read_bytes()
                self.assertTrue(baseline._matches_report_id_correction(task, event))
                self.assertEqual(output.read_bytes(), before)
                task["execution"]["blockerRecheckHistory"] = [{"run": {"runId": "rejected-run"}, "status": "complete"}]
                self.assertFalse(baseline._matches_report_id_correction(task, event))
                task["execution"].pop("blockerRecheckHistory")
                output.write_text(json.dumps({**attempt["rejectedResult"], "can_continue": True}), encoding="utf-8")
                self.assertFalse(baseline._matches_report_id_correction(task, event))
                other = output.with_name("other.json")
                other.write_bytes(before)
                output.unlink()
                output.symlink_to(other)
                self.assertFalse(baseline._matches_report_id_correction(task, event))

    def test_even_a_bound_fixture_with_another_report_error_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            for change in (lambda r: r.update(can_continue=True),
                           lambda r: r["checks"][0].update(id="second-wrong-id"),
                           lambda r: r["checks"][1].update(evidence=[]),
                           lambda r: r.update(rule_contract_digest="prior rules")):
                task, event, attempt = fixture(Path(temp).resolve() / "rejected.json")
                change(attempt["rejectedResult"])
                with reviewed_hashes(event, attempt):
                    self.assertFalse(baseline._matches_report_id_correction(task, event))
