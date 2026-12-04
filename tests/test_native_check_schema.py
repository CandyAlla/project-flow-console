from __future__ import annotations

import copy
import json
from pathlib import Path
import unittest

import check_specs
import challenge_review
import collaboration_report
import discussion_presentation
import review_obligations
import workflow_review_gate
from codex_output import StructuredOutputError, parse_structured_output
from knowledge_usage_schema import schema_for_usage
from task_rules import schema_for_rules


ROOT = Path(__file__).resolve().parents[1]
STAGES = ("execution", "acceptance-fix")


class NativeCheckSchemaTests(unittest.TestCase):
    def schema(self, stage):
        return json.loads((ROOT / "schemas" / f"{stage}.schema.json").read_text())

    def row(self, command=""):
        return {"check": "Recorded check", "check_id": "maintenance.log", "scope": "task",
                "command": command, "evidence": "exit 1; original failure", "supersedes": [],
                "result": "Original finding remains", "status": "failed"}

    def request_schema(self, stage, usage=False, rules=False, challenge=False, review_checks=False):
        # The same order used by both actual CLI and app-server boundaries.
        schema = schema_for_rules(schema_for_usage(self.schema(stage), usage, review=stage == "review"),
                                  enabled=rules, discussion=stage == "discussion")
        schema = collaboration_report.schema_for_report(schema)
        if stage == "discussion":
            schema = discussion_presentation.schema_for_discussion(schema, native=True)
        if stage == "review":
            schema = challenge_review.schema_for_review(schema, challenge)
            schema = review_obligations.schema_for_review(schema, None)
            schema = workflow_review_gate.schema_for_review(schema, checks_pending=review_checks)
        return schema

    def test_required_review_checks_use_a_strict_schema_only_for_the_handoff(self):
        schema = self.request_schema("review", rules=True, review_checks=True)
        self.assert_strict(schema)
        self.assertIn("check_reviews", schema["required"])
        self.assertNotIn("check_reviews", self.request_schema("review")["properties"])

    def parse(self, row, item_schema):
        return parse_structured_output(json.dumps(row), item_schema)[0]

    def parse_field(self, value, field_schema):
        wrapper = {"type": "object", "properties": {"value": field_schema},
                   "required": ["value"], "additionalProperties": False}
        return self.parse({"value": value}, wrapper)["value"]

    def assert_strict(self, schema):
        if schema.get("type") == "object":
            self.assertEqual(set(schema.get("properties", {})), set(schema.get("required", [])))
            self.assertIs(schema.get("additionalProperties"), False)
        for child in schema.get("properties", {}).values():
            self.assert_strict(child)
        if "items" in schema:
            self.assert_strict(schema["items"])
        for branch in schema.get("anyOf", []):
            self.assert_strict(branch)

    def test_request_schema_is_strict_without_changing_stored_optional_specs(self):
        for stage in STAGES:
            original = self.schema(stage)
            before = copy.deepcopy(original)
            for enabled in (False, True):
                with self.subTest(stage=stage, usage=enabled):
                    effective = self.request_schema(stage, usage=enabled)
                    self.assert_strict(effective)
                    check = effective["properties"]["verification"]["items"]
                    self.assertNotIn("spec", check["properties"])
                    self.assertIn("command", check["required"])
                    self.assertIn("evidence", check["required"])
                    self.assertIn("actually executed", check["description"])
            self.assertEqual(original, before)
            stored = original["properties"]["verification"]["items"]
            self.assertIn("spec", stored["properties"])
            self.assertNotIn("spec", stored["required"])

    def test_actual_recorded_commands_still_resolve_to_the_same_fixed_request(self):
        commands = (
            ("python3 -B Tools/Docs/search_maintenance_logs.py --scope task --query 'CurrentFeature' --format json",
             {"type": "maintenance_log_scan", "args": {"scope": "task", "query": "CurrentFeature"}}),
            ("python3 Doc/Skills/skill-health-check/scripts/check_skill_health.py --project-root . --strict",
             {"type": "skill_health", "args": {"strict": True}}),
        )
        for stage in STAGES:
            item_schema = self.request_schema(stage, usage=True)["properties"]["verification"]["items"]
            for command, expected in commands:
                with self.subTest(stage=stage, command=command):
                    row = self.row(command)
                    parsed = self.parse(row, item_schema)
                    self.assertEqual(parsed, row)
                    self.assertEqual(check_specs.request(parsed), expected)
                    self.assertEqual(parsed["status"], "failed")

    def test_explicit_null_spec_is_rejected_and_never_enables_legacy_fallback(self):
        row = {**self.row("python3 Tools/Docs/search_maintenance_logs.py"), "spec": None}
        self.assertIsNone(check_specs.request(row))
        for stage in STAGES:
            for schema in (self.schema(stage), self.request_schema(stage)):
                with self.subTest(stage=stage, native="spec" not in schema["properties"]["verification"]["items"]["properties"]):
                    with self.assertRaises(StructuredOutputError):
                        self.parse(row, schema["properties"]["verification"]["items"])

    def test_historical_typed_specs_keep_optional_arguments_and_defaults(self):
        specs = (
            ({"type": "maintenance_log_scan", "args": {}}, {"type": "maintenance_log_scan", "args": {"scope": "all"}}),
            ({"type": "maintenance_log_scan", "args": {"scope": "task", "query": "CurrentFeature"}},
             {"type": "maintenance_log_scan", "args": {"scope": "task", "query": "CurrentFeature"}}),
            ({"type": "skill_health", "args": {}}, {"type": "skill_health", "args": {"strict": True}}),
        )
        for stage in STAGES:
            stored_schema = self.schema(stage)["properties"]["verification"]["items"]
            native_schema = self.request_schema(stage)["properties"]["verification"]["items"]
            for spec, expected in specs:
                with self.subTest(stage=stage, spec=spec):
                    row = {**self.row(), "spec": spec}
                    parsed = self.parse(row, stored_schema)
                    self.assertEqual(parsed, row)
                    self.assertEqual(check_specs.request(parsed), expected)
                    with self.assertRaises(StructuredOutputError):
                        self.parse(row, native_schema)

    def test_business_checks_and_unexecuted_checks_gain_no_maintenance_authority(self):
        for stage in STAGES:
            item_schema = self.request_schema(stage)["properties"]["verification"]["items"]
            for row in (self.row("dotnet build"), {**self.row(), "status": "skipped", "evidence": ""}):
                with self.subTest(stage=stage, row=row):
                    parsed = self.parse(row, item_schema)
                    self.assertEqual(parsed, row)
                    self.assertIsNone(check_specs.request(parsed))

    def test_new_discussion_always_requests_draft_contract_even_without_existing_rules(self):
        for usage in (False, True):
            schema = self.request_schema("discussion", usage=usage)
            self.assert_strict(schema)
            self.assertIn("rule_contract", schema["required"])
            contract = schema["properties"]["rule_contract"]
            self.assertIn("supersedes", contract["properties"]["rules"]["items"]["required"])
            self.assertEqual(self.parse({"rules": [], "checks": []}, contract), {"rules": [], "checks": []})
            self.assertNotIn("status", contract["properties"])
            self.assertNotIn("digest", contract["properties"])

    def test_director_discussion_requests_locality_evidence_without_migrating_old_reports(self):
        stored = self.schema("discussion")
        self.assertNotIn("plan_routing", stored["required"])
        self.assertNotIn("plan_routing", self.request_schema("discussion")["properties"])
        base = collaboration_report.schema_for_report(schema_for_rules(
            schema_for_usage(stored, False), enabled=False, discussion=True))
        for native in (False, True):
            routed = discussion_presentation.schema_for_discussion(base, native=native, director=True)
            self.assertIn("plan_routing", routed["required"])
            if native:
                self.assert_strict(routed)
            route = {"scope": "full", "scope_check_id": "", "device_cases": []}
            self.assertEqual(self.parse_field(route, routed["properties"]["plan_routing"]), route)

    def test_new_discussion_display_fields_are_required_without_requiring_stored_fields(self):
        stored = self.schema("discussion")
        before = copy.deepcopy(stored)
        native = self.request_schema("discussion")
        prompt = discussion_presentation.schema_for_discussion(stored, native=False)
        self.assertEqual(stored, before)
        for source, fields in (
            (("questions", "items"), ("context", "recommended_reason", "default_if_unsure")),
            (("questions", "items", "properties", "options", "items"), ("outcome",)),
            (("technical_checks", "items"), ("title", "plain_finding")),
        ):
            legacy_node, native_node, prompt_node = stored["properties"], native["properties"], prompt["properties"]
            for key in source:
                legacy_node, native_node, prompt_node = legacy_node[key], native_node[key], prompt_node[key]
            for field in fields:
                with self.subTest(field=field):
                    self.assertNotIn(field, legacy_node["required"])
                    self.assertIn(field, native_node["required"])
                    optional_text = field in {"recommended_reason", "default_if_unsure"}
                    self.assertEqual(field in prompt_node["required"], not optional_text)
                    self.assertEqual(self.parse_field("", legacy_node["properties"][field]), "")
                    for node in (native_node, prompt_node):
                        self.assertEqual(self.parse_field("可读内容", node["properties"][field]), "可读内容")
                        for empty in ("", " ", "\n"):
                            if optional_text:
                                self.assertEqual(self.parse_field(empty, node["properties"][field]), empty)
                            else:
                                with self.assertRaises(StructuredOutputError):
                                    self.parse_field(empty, node["properties"][field])
                    with self.assertRaises(StructuredOutputError):
                        self.parse_field(None, native_node["properties"][field])

    def test_legacy_execution_requests_omit_new_fields_without_changing_stored_schema(self):
        for stage in STAGES:
            stored = self.schema(stage)
            self.assertNotIn("rule_contract_digest", stored["required"])
            self.assertNotIn("rule_ids", stored["properties"]["manual_cases"]["items"]["required"])
            for usage in (False, True):
                schema = self.request_schema(stage, usage=usage)
                self.assert_strict(schema)
                self.assertNotIn("rule_contract_digest", schema["properties"])
                self.assertNotIn("rule_ids", schema["properties"]["manual_cases"]["items"]["properties"])

    def test_rule_aware_execution_and_repair_require_digest_and_case_refs(self):
        for stage in STAGES:
            for usage in (False, True):
                schema = self.request_schema(stage, usage=usage, rules=True)
                self.assert_strict(schema)
                self.assertIn("rule_contract_digest", schema["required"])
                cases = schema["properties"]["manual_cases"]["items"]
                self.assertIn("rule_ids", cases["required"])
                self.assertEqual(self.parse_field([], cases["properties"]["rule_ids"]), [])
                self.assertEqual(self.parse_field(["R-real"], cases["properties"]["rule_ids"]), ["R-real"])
                self.assertEqual(cases["properties"]["required"], {"type": "boolean"})
                self.assertNotIn("spec", schema["properties"]["verification"]["items"]["properties"])
                with self.assertRaises(StructuredOutputError):
                    self.parse_field("", schema["properties"]["rule_contract_digest"])

    def test_rule_aware_review_can_report_current_digest_and_legacy_review_stays_compatible(self):
        stored = self.schema("review")
        self.assertIn("rule_contract_digest", stored["properties"])
        self.assertNotIn("rule_contract_digest", stored["required"])
        report = {"verdict": "pass", "summary": "Reviewed current approved behavior",
                  "findings": [], "verification_gaps": []}
        self.assertEqual(self.parse(report, stored), report)
        for usage in (False, True):
            for enabled in (False, True):
                with self.subTest(usage=usage, rules=enabled):
                    schema = self.request_schema("review", usage=usage, rules=enabled)
                    self.assert_strict(schema)
                    payload = {**report, **({"knowledge_review": []} if usage else {})}
                    if enabled:
                        self.assertIn("rule_contract_digest", schema["required"])
                        with self.assertRaises(StructuredOutputError):
                            self.parse(payload, schema)
                        payload["rule_contract_digest"] = "a" * 64
                    else:
                        self.assertNotIn("rule_contract_digest", schema["properties"])
                    self.assertEqual(self.parse(payload, schema), payload)

    def test_current_digest_is_an_exact_request_constraint_without_rewriting_reports(self):
        digest = "6ac3c7d195857c81ef217cdebac8e4790170b63f0d6f7447fdc0a14d59735e16"
        for stage in (*STAGES, "review", "plan", "blocker-recheck-v2"):
            with self.subTest(stage=stage):
                stored = self.schema(stage)
                before = copy.deepcopy(stored)
                schema = schema_for_rules(stored, enabled=True, digest=digest)
                field = schema["properties"]["rule_contract_digest"]
                self.assertEqual(self.parse_field(digest, field), digest)
                for invalid in (digest[:-3], "a" * 64, digest.upper(), ""):
                    with self.assertRaises(StructuredOutputError):
                        self.parse_field(invalid, field)
                self.assertEqual(stored, before)
                self.assertNotIn("enum", stored["properties"]["rule_contract_digest"])

    def test_digest_constraint_does_not_create_a_contract_for_legacy_or_discussion(self):
        for enabled, discussion in ((False, False), (True, True)):
            stage = "discussion" if discussion else "execution"
            schema = schema_for_rules(self.schema(stage), enabled=enabled,
                                      discussion=discussion, digest="a" * 64)
            self.assertNotIn("rule_contract_digest", schema["properties"])
        with self.assertRaises(ValueError):
            schema_for_rules(self.schema("execution"), enabled=True, digest="invalid-server-value")


if __name__ == "__main__":
    unittest.main()
