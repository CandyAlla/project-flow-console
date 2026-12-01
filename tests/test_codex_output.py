from __future__ import annotations

import json
from pathlib import Path
import unittest

from codex_output import StructuredOutputError, parse_structured_output


class CodexOutputTests(unittest.TestCase):
    def test_plain_object_and_allowed_wrappers(self) -> None:
        for content, note_count in (
            ('  {"answer":"完成"}\n', 0),
            (' \ufeff {"answer":"完成"}', 1),
            ('```json\n{"answer":"完成"}\n```', 1),
            ('<think>PRIVATE_REASONING</think>\n{"answer":"完成"}', 1),
            ('\ufeff<think>PRIVATE_REASONING</think>\n```json\n{"answer":"完成"}\n```', 3),
        ):
            with self.subTest(content=content):
                payload, notes = parse_structured_output(content)
                self.assertEqual(payload, {"answer": "完成"})
                self.assertEqual(len(notes), note_count)
                self.assertNotIn("PRIVATE_REASONING", str(notes))

    def test_rejects_ambiguous_truncated_and_non_json_results(self) -> None:
        for content in (
            '{} {}',
            '<think>PRIVATE_REASONING</think>{"summary":"first"}<think>more</think>{"summary":"second"}',
            '正文 {"answer":"完成"}',
            '{"answer":"完成"} 其他文字',
            '{"answer":',
            '<think>PRIVATE_REASONING {"answer":"完成"}',
            '<think>outer<think>inner</think></think>{}',
            '```json\n{}',
            '```json\n{}\n```\n```json\n{}\n```',
            '```python\n{}\n```',
            '', '[]', 'null', 'true', '"text"',
            '{"answer":1,"answer":2}',
            '{"nested":{"answer":1,"answer":2}}',
            '{"value":NaN}', '{"value":Infinity}', '{"value":-Infinity}',
            '{"value":1e999}',
        ):
            with self.subTest(content=content):
                with self.assertRaises(StructuredOutputError) as caught:
                    parse_structured_output(content)
                self.assertNotIn("PRIVATE_REASONING", str(caught.exception))

    def test_does_not_strip_tags_from_json_strings(self) -> None:
        payload = {"answer": "<think>literal</think>", "example": "```json\n{}\n```"}
        self.assertEqual(parse_structured_output(json.dumps(payload)), (payload, []))

    def test_schema_required_types_enum_and_additional_fields(self) -> None:
        schema = {
            "type": "object", "required": ["answer", "count"],
            "properties": {"answer": {"type": "string", "enum": ["done"]}, "count": {"type": "integer"}},
            "additionalProperties": False,
        }
        self.assertEqual(parse_structured_output('{"answer":"done","count":1}', schema)[0]["count"], 1)
        for payload in (
            {"answer": "done"}, {"answer": 2, "count": 1},
            {"answer": "other", "count": 1}, {"answer": "done", "count": True},
            {"answer": "done", "count": 1, "unexpected": "PRIVATE_OUTPUT"},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(StructuredOutputError) as caught:
                    parse_structured_output(json.dumps(payload), schema)
                self.assertNotIn("PRIVATE_OUTPUT", str(caught.exception))

    def test_nested_arrays_strings_numbers_and_any_of(self) -> None:
        schema = {
            "type": "object", "required": ["items"],
            "properties": {"items": {
                "type": "array", "minItems": 1, "maxItems": 2,
                "items": {"anyOf": [
                    {"type": "null"},
                    {"type": "object", "required": ["name", "count"], "properties": {
                        "name": {"type": "string", "minLength": 2, "maxLength": 4, "pattern": "^[a-z]+$"},
                        "count": {"type": "integer", "minimum": 1, "maximum": 3},
                    }, "additionalProperties": False},
                ]},
            }},
        }
        parse_structured_output('{"items":[null,{"name":"abc","count":2}]}', schema)
        for items in ([], [None] * 3, [True], [{"name": "a", "count": 2}],
                      [{"name": "abcde", "count": 2}], [{"name": "a1", "count": 2}],
                      [{"name": "ab", "count": 0}], [{"name": "ab", "count": 4}],
                      [{"name": "ab", "count": 1.5}]):
            with self.subTest(items=items), self.assertRaises(StructuredOutputError):
                parse_structured_output(json.dumps({"items": items}), schema)

    def test_enum_distinguishes_boolean_and_number(self) -> None:
        schema = {"properties": {"value": {"enum": [1]}}}
        with self.assertRaises(StructuredOutputError):
            parse_structured_output('{"value":true}', schema)
        parse_structured_output('{"value":1.0}', schema)

    def test_unknown_schema_rules_fail_even_in_unused_branches(self) -> None:
        for schema in (
            {"format": "unknown"},
            {"properties": {"absent": {"unknownRule": True}}},
            {"anyOf": [{"type": "object"}, {"type": "string", "format": "uri"}]},
            {"properties": {"unused": {"type": "nonsense"}}},
        ):
            with self.subTest(schema=schema), self.assertRaises(StructuredOutputError):
                parse_structured_output('{}', schema)

    def test_repository_schemas_accept_representative_complete_results(self) -> None:
        def example(schema: dict) -> object:
            if "enum" in schema:
                return schema["enum"][0]
            if "anyOf" in schema:
                return example(schema["anyOf"][0])
            kind = schema.get("type")
            if kind == "object":
                return {key: example(child) for key, child in schema.get("properties", {}).items()}
            if kind == "array":
                return [example(schema["items"]) for _ in range(max(1, schema.get("minItems", 0)))]
            if kind == "string":
                patterns = {
                    "^[a-f0-9]{64}$": "a" * 64,
                    "^review-finding-[a-f0-9]{20}$": "review-finding-" + "a" * 20,
                    "^review-source-[a-f0-9]{20}$": "review-source-" + "a" * 20,
                }
                if "pattern" in schema:
                    return patterns.get(schema["pattern"], "sample-task-result")
                return "x" * max(1, schema.get("minLength", 0))
            if kind in ("integer", "number"):
                return schema.get("minimum", 1)
            if kind == "boolean":
                return False
            if kind == "null":
                return None
            self.fail("Unexpected repository schema type")

        paths = sorted((Path(__file__).resolve().parents[1] / "schemas").glob("*.schema.json"))
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(schema=path.name):
                schema = json.loads(path.read_text(encoding="utf-8"))
                payload = example(schema)
                self.assertEqual(parse_structured_output(json.dumps(payload), schema), (payload, []))


if __name__ == "__main__":
    unittest.main()
