from __future__ import annotations

import copy
import json
from pathlib import Path
import unittest

import challenge_review
import collaboration_report
import discussion_presentation
import review_obligations
import workflow_review_gate
from codex_output import StructuredOutputError, parse_structured_output
from knowledge_usage_schema import schema_for_usage
from task_rules import schema_for_rules


ROOT = Path(__file__).resolve().parents[1]
USAGE_STAGES = ("ask", "discussion", "plan", "execution", "acceptance-fix", "knowledge", "blocker-recheck")


def load_schema(stage: str) -> dict:
    return json.loads((ROOT / "schemas" / f"{stage}.schema.json").read_text(encoding="utf-8"))


class KnowledgeUsageContractTests(unittest.TestCase):
    def usage(self) -> dict:
        return {
            "usage_id": "usage-adapter-verification",
            "decision": "action",
            "reason": "This task integrates a new ad network.",
            "action": "Inspect the network adapter separately from the main SDK.",
            "required": True,
            "plan_ref": "A03",
            "code_refs": ["Assets/Plugins/Android/Dependencies.xml:12"],
            "check_ids": ["android-adapter-dependency"],
            "manual_case_ids": ["android-adapter-device-detection"],
        }

    def review(self) -> dict:
        return {
            "usage_id": "usage-adapter-verification",
            "verdict": "pending_verification",
            "detail": "Dependency present; adapter detection on a device remains unverified.",
            "evidence_refs": ["Assets/Plugins/Android/Dependencies.xml:12", "android-adapter-dependency"],
        }

    def parse_field(self, stage: str, field: str, values: list) -> dict:
        base = load_schema(stage)
        schema = {
            "type": "object", "properties": {field: base["properties"][field]},
            "required": [field], "additionalProperties": False,
        }
        return parse_structured_output(json.dumps({field: values}), schema)[0]

    def assert_native_strict(self, schema: dict) -> None:
        if schema.get("type") == "object":
            self.assertEqual(set(schema.get("properties", {})), set(schema.get("required", [])))
            self.assertFalse(schema.get("additionalProperties", True))
        for child in schema.get("properties", {}).values():
            self.assert_native_strict(child)
        if "items" in schema:
            self.assert_native_strict(schema["items"])
        for branch in schema.get("anyOf", []):
            self.assert_native_strict(branch)

    def test_every_supported_stage_has_a_closed_typed_output_contract(self) -> None:
        for stage in USAGE_STAGES:
            with self.subTest(stage=stage):
                self.assertEqual(self.parse_field(stage, "knowledge_usage", [self.usage()])["knowledge_usage"], [self.usage()])
                self.assertNotIn("knowledge_usage", load_schema(stage)["required"])
        self.assertEqual(self.parse_field("review", "knowledge_review", [self.review()])["knowledge_review"], [self.review()])
        self.assertNotIn("knowledge_review", load_schema("review")["required"])

    def test_schema_cannot_accept_self_certified_completion_or_unknown_decision(self) -> None:
        for change in (
            {"decision": "implemented"}, {"decision": "passed"}, {"usage_id": ""},
            {"reason": ""}, {"required": "true"}, {"code_refs": "file.py:1"},
            {"check_ids": [""]}, {"manual_case_ids": [42]},
            {"status": "passed"}, {"verified": True}, {"source_id": "invented-source"},
        ):
            item = self.usage()
            item.update(change)
            with self.subTest(change=change), self.assertRaises(StructuredOutputError):
                self.parse_field("execution", "knowledge_usage", [item])
        for field in self.usage():
            item = self.usage()
            del item[field]
            with self.subTest(missing=field), self.assertRaises(StructuredOutputError):
                self.parse_field("plan", "knowledge_usage", [item])

    def test_background_reference_can_leave_actions_and_verification_empty(self) -> None:
        item = self.usage()
        item.update({
            "decision": "reference", "reason": "Background architecture context only.",
            "action": "", "required": False, "plan_ref": "", "code_refs": [],
            "check_ids": [], "manual_case_ids": [],
        })
        parsed = self.parse_field("discussion", "knowledge_usage", [item])
        self.assertEqual(parsed["knowledge_usage"][0], item)

    def test_review_cannot_report_runtime_success_or_arbitrary_fields(self) -> None:
        for change in (
            {"verdict": "passed"}, {"verdict": "completed"}, {"usage_id": ""},
            {"detail": ""}, {"evidence_refs": [""]}, {"manual_approved": True},
        ):
            item = self.review()
            item.update(change)
            with self.subTest(change=change), self.assertRaises(StructuredOutputError):
                self.parse_field("review", "knowledge_review", [item])

    def test_native_requests_are_strict_with_or_without_usage_context(self) -> None:
        for stage in (*USAGE_STAGES, "review", "source-read"):
            original = load_schema(stage)
            snapshot = copy.deepcopy(original)
            for enabled in (False, True):
                with self.subTest(stage=stage, enabled=enabled):
                    effective = schema_for_usage(original, enabled, review=stage == "review")
                    effective = schema_for_rules(effective, enabled=False, discussion=stage == "discussion")
                    effective = collaboration_report.schema_for_report(effective)
                    if stage == "discussion":
                        effective = discussion_presentation.schema_for_discussion(effective, native=True)
                    if stage == "review":
                        effective = challenge_review.schema_for_review(effective, False)
                        effective = review_obligations.schema_for_review(effective, None)
                        effective = workflow_review_gate.schema_for_review(effective, checks_pending=False)
                    self.assert_native_strict(effective)
                    if stage != "source-read":
                        field = "knowledge_review" if stage == "review" else "knowledge_usage"
                        self.assertEqual(field in effective["properties"], enabled)
                        self.assertEqual(field in effective["required"], enabled)
                    if stage in ("execution", "acceptance-fix"):
                        case = effective["properties"]["manual_cases"]["items"]
                        self.assertEqual("case_id" in case["properties"], enabled)
                        self.assertEqual("case_id" in case["required"], enabled)
            self.assertEqual(original, snapshot)

    def test_legacy_payloads_still_parse_but_new_context_requires_decisions(self) -> None:
        payload = {"answer": "No shared context was provided.", "evidence": [], "uncertainties": []}
        base = load_schema("ask")
        self.assertEqual(parse_structured_output(json.dumps(payload), base)[0], payload)
        disabled = schema_for_usage(base, False)
        self.assertEqual(parse_structured_output(json.dumps(payload), disabled)[0], payload)
        enabled = schema_for_usage(base, True)
        with self.assertRaises(StructuredOutputError):
            parse_structured_output(json.dumps(payload), enabled)
        payload["knowledge_usage"] = [self.usage()]
        self.assertEqual(parse_structured_output(json.dumps(payload), enabled)[0], payload)
        with self.assertRaises(StructuredOutputError):
            parse_structured_output(json.dumps(payload), disabled)

    def test_manual_case_identity_is_optional_only_for_legacy_payloads(self) -> None:
        old_case = {
            "title": "Detect adapter on device", "priority": "P0", "required": True,
            "precondition": "Install current build", "steps": ["Open mediation debugger"],
            "expected": "Expected adapter is detected", "log_filters": [],
            "expected_logs": [], "failure_signals": ["Missing adapter"],
        }
        for stage in ("execution", "acceptance-fix"):
            with self.subTest(stage=stage):
                base = load_schema(stage)
                legacy_case_schema = base["properties"]["manual_cases"]["items"]
                self.assertEqual(parse_structured_output(json.dumps(old_case), legacy_case_schema)[0], old_case)
                new_case_schema = schema_for_usage(base, True)["properties"]["manual_cases"]["items"]
                with self.assertRaises(StructuredOutputError):
                    parse_structured_output(json.dumps(old_case), new_case_schema)
                with self.assertRaises(StructuredOutputError):
                    parse_structured_output(json.dumps({**old_case, "platforms": ["android"]}), new_case_schema)
                new_case = {**old_case, "case_id": "android-adapter-device-detection", "platforms": ["android"]}
                self.assertEqual(parse_structured_output(json.dumps(new_case), new_case_schema)[0], new_case)

    def test_runtime_contract_names_actual_evidence_and_authorization_boundaries(self) -> None:
        contract = (ROOT / "skills/project-flow-setup/references/task-runtime-contract.md").read_text(encoding="utf-8")
        for term in (
            "knowledge_usage", "knowledge_review", "usage_id", "case_id",
            "not completion evidence", "carried-forward", "independent Review",
        ):
            with self.subTest(term=term):
                self.assertIn(term, contract)


if __name__ == "__main__":
    unittest.main()
