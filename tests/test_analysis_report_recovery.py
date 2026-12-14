from __future__ import annotations

import copy
import json
import unittest

import codex_output
from analysis_report_recovery import MAX_ISSUES, parse_unvalidated_report, report_diagnostics


EVIDENCE = {"type": "object", "properties": {
    "kind": {"type": "string"}, "sourceId": {"type": "string"}, "quote": {"type": "string"}},
    "required": ["kind", "sourceId", "quote"], "additionalProperties": False}
SCHEMA = {"type": "object", "properties": {
    "knownFacts": {"type": "array", "items": {"type": "object", "properties": {
        "text": {"type": "string"}, "evidence": {"type": "array", "minItems": 1, "items": EVIDENCE}},
        "required": ["text", "evidence"], "additionalProperties": False}}},
    "required": ["knownFacts"], "additionalProperties": False}


def quote(text):
    return {"kind": "document", "sourceId": "D001", "quote": text}


class ReportRecoveryDiagnosticsTests(unittest.TestCase):
    def diagnose(self, value, documents=()):
        return report_diagnostics(json.dumps(value, ensure_ascii=False), SCHEMA, [], list(documents))

    def test_empty_evidence_and_bad_quote_are_both_precisely_located_without_modifying_report(self):
        value = {"knownFacts": [
            {"text": "正文缺失", "evidence": []},
            {"text": "cap rule", "evidence": [quote("cap超过8分钟")]},
        ]}
        before = copy.deepcopy(value)
        result = self.diagnose(value, [{"id": "D001", "body": "cap超过<span>8分钟</span>"}])
        self.assertEqual(value, before)
        self.assertTrue(result["jsonComplete"])
        self.assertEqual([row["path"] for row in result["issues"]],
                         ["$.knownFacts[0].evidence", "$.knownFacts[1].evidence[0].quote"])
        self.assertIn("至少需要 1", result["issues"][0]["error"])
        self.assertIn("limitations", result["issues"][0]["error"])
        with self.assertRaises(codex_output.StructuredOutputError):
            codex_output.parse_structured_output(json.dumps(value), SCHEMA)

    def test_html_excerpt_remains_raw_and_does_not_accept_visible_text_as_a_quote(self):
        raw = "最近3天实际开始<span>至少10局</span>PVP且至少分布在两天"
        result = self.diagnose({"knownFacts": [{"text": "rule", "evidence": [
            quote("最近3天实际开始至少10局PVP且至少分布在两天")]}]}, [{"id": "D001", "body": raw}])
        issue = result["issues"][0]
        self.assertEqual(issue["code"], "document_quote")
        self.assertEqual(issue["sourceExcerpt"], raw)
        self.assertEqual(issue["sourceField"], "body")

    def test_material_gap_is_not_misrepresented_as_document_body(self):
        text = "引用文档《配置表》：未读取。"
        result = self.diagnose({"knownFacts": [{"text": text, "evidence": [quote(text)]}]},
                               [{"id": "D001", "body": "产品正文", "missingAttachments": [text]}])
        issue = result["issues"][0]
        self.assertEqual(issue["code"], "material_gap_as_quote")
        self.assertEqual(issue["sourceField"], "missingAttachments")
        self.assertIn("limitations", issue["error"])

    def test_valid_literal_entity_and_line_endings_have_no_diagnostic(self):
        value = {"knownFacts": [{"text": "rule", "evidence": [quote("A & B\nC")]}]}
        result = self.diagnose(value, [{"id": "D001", "body": "A &amp; B\r\nC"}])
        self.assertEqual(result, {"jsonComplete": True, "issues": [], "truncated": False})

    def test_malformed_truncated_or_duplicate_json_is_not_salvaged_or_echoed(self):
        for content in ('{"knownFacts":[ SECRET_DO_NOT_ECHO', '{"knownFacts":[],"knownFacts":[]}',
                        '{"knownFacts":[]} trailing', '{"knownFacts":NaN}'):
            with self.subTest(content=content):
                self.assertIsNone(parse_unvalidated_report(content))
                result = report_diagnostics(content, SCHEMA, [], [])
                self.assertFalse(result["jsonComplete"])
                self.assertEqual(result["issues"][0]["code"], "invalid_json")
                self.assertNotIn("SECRET_DO_NOT_ECHO", json.dumps(result))

    def test_unknown_fields_are_only_data_and_diagnostics_are_bounded(self):
        value = {"knownFacts": [], "__import__('os').system('do not execute')": "untrusted command"}
        result = self.diagnose(value)
        self.assertEqual(result["issues"][0]["code"], "additional_property")
        self.assertIn("__import__", result["issues"][0]["path"])
        large = {"knownFacts": [{"text": "unknown", "evidence": []} for _ in range(100)]}
        result = self.diagnose(large)
        self.assertEqual(len(result["issues"]), MAX_ISSUES)
        self.assertTrue(result["truncated"])

    def test_saved_unvalidated_payload_is_separate_from_bounded_diagnostics(self):
        content = '```json\n{"knownFacts": [{"text":"missing", "evidence":[]}]}\n```'
        value = parse_unvalidated_report(content)
        self.assertEqual(value["knownFacts"][0]["evidence"], [])
        result = report_diagnostics(content, SCHEMA, [], [])
        self.assertNotIn("payload", result)
        self.assertTrue(result["issues"])


if __name__ == "__main__":
    unittest.main()
