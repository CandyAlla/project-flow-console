from __future__ import annotations

import copy
import json
from pathlib import Path
import unittest

import collaboration_report
from codex_output import StructuredOutputError, parse_structured_output
from knowledge_usage_schema import schema_for_usage
from task_rules import schema_for_rules


def unit(identity: str, *, path: str = "") -> dict:
    return {
        "id": identity, "owner": f"agent-{identity}", "scope": "Assigned requirement branch", "inputs": ["requirement.md#inventory"],
        "allowed_files": [path] if path else [], "deliverable": "Findings with exact references",
        "verification": "Check the original invariant against the actual branch",
        "stop_condition": "Stop at unowned writes or missing runtime authorization",
        "status": "completed", "evidence_refs": [f"report-{identity}.md:12"],
        "conclusion": "The main agent checked the cited branch", "retry_count": 0,
    }


def report(mode: str = "partitioned") -> dict:
    return {
        "mode": mode, "reason": "Two independent requirement branches need coverage",
        "shared_constraints": ["Preserve historical user data"],
        "acceptance_criteria": ["Inventory decreases once and enrollment remains unchanged"],
        "expected_units": ["inventory", "enrollment"], "max_concurrency": 2, "rounds": 1,
        "units": [unit("inventory"), unit("enrollment")],
        "decision": "Main agent checked both references and retained both requirements",
        "uncovered_scope": [], "resolved_gaps": [],
    }


class CollaborationReportTests(unittest.TestCase):
    def test_legacy_absence_is_compatible_but_explicit_empty_report_is_not(self):
        self.assertEqual(collaboration_report.validate(None), [])
        for malformed in ({}, [], "completed"):
            with self.subTest(value=malformed):
                self.assertTrue(collaboration_report.validate(malformed))

    def test_two_disjoint_writers_and_read_only_comparison_are_valid_declarations(self):
        partition = report()
        partition["units"][0]["allowed_files"] = ["src/inventory.py"]
        partition["units"][1]["allowed_files"] = ["src/enrollment.py"]
        self.assertEqual(collaboration_report.validate(partition), [])
        self.assertEqual(collaboration_report.validate(report("comparison")), [])

    def test_missing_or_replaced_unit_cannot_pass_as_complete_coverage(self):
        missing = report()
        missing["units"].pop()
        self.assertIn("遗漏 enrollment", " ".join(collaboration_report.validate(missing)))
        replaced = report()
        replaced["units"][1]["id"] = "unrequested"
        errors = " ".join(collaboration_report.validate(replaced))
        self.assertIn("遗漏 enrollment", errors)
        self.assertIn("未预定 unrequested", errors)

    def test_duplicate_ids_do_not_count_as_two_covered_units(self):
        value = report()
        value["units"][1]["id"] = "inventory"
        self.assertIn("ID 重复", " ".join(collaboration_report.validate(value)))
        value = report()
        value["expected_units"] = ["inventory", "inventory"]
        self.assertIn("ID 不能重复", " ".join(collaboration_report.validate(value)))

    def test_completed_requires_evidence_and_conclusion_but_does_not_certify_evidence(self):
        for field in ("evidence_refs", "conclusion"):
            value = report()
            value["units"][0][field] = [] if field == "evidence_refs" else " "
            self.assertTrue(collaboration_report.validate(value))
        value = report()
        value["units"][0]["evidence_refs"] = ["This path is only a declaration"]
        # Syntax validation must not pretend to inspect files or run acceptance.
        self.assertEqual(collaboration_report.validate(value), [])

    def test_every_unit_has_an_explicit_nonempty_owner(self):
        for owner in (None, "", " "):
            value = report()
            value["units"][1]["owner"] = owner
            self.assertIn("负责人", " ".join(collaboration_report.validate(value)))
        value = report()
        del value["units"][1]["owner"]
        self.assertTrue(collaboration_report.validate(value))

    def test_failed_or_dropped_unit_stays_blocking_without_fabricated_evidence(self):
        for status, expected in (("failed", "失败"), ("missing", "缺失或掉线")):
            value = report()
            value["units"][1].update(status=status, evidence_refs=[], conclusion="")
            errors = " ".join(collaboration_report.validate(value))
            self.assertIn(expected, errors)
            self.assertNotIn("缺少有效证据", errors)

    def test_limits_reject_more_units_rounds_concurrency_or_retries(self):
        for key, val in (("rounds", 2), ("max_concurrency", 3), ("max_concurrency", 0),
                         ("rounds", True), ("max_concurrency", True)):
            value = report()
            value[key] = val
            with self.subTest(key=key, value=val):
                self.assertTrue(collaboration_report.validate(value))
        for retry in (2, -1, True):
            value = report()
            value["units"][0]["retry_count"] = retry
            self.assertTrue(collaboration_report.validate(value))
        value = report()
        value["expected_units"].append("third")
        value["units"].append(unit("third"))
        self.assertTrue(collaboration_report.validate(value))

    def test_overlap_including_parent_paths_and_case_aliases_requires_one_writer(self):
        for left, right in (("src/shared.py", "src/shared.py"), ("src", "src/shared.py"),
                            ("src/Shared.py", "src/shared.py"), ("src\\shared.py", "src/shared.py")):
            value = report()
            value["units"][0]["allowed_files"] = [left]
            value["units"][1]["allowed_files"] = [right]
            with self.subTest(left=left, right=right):
                self.assertIn("争用写入范围", " ".join(collaboration_report.validate(value)))

    def test_unsafe_or_broad_write_paths_do_not_expand_authorization(self):
        for path in ("/tmp/source.py", "../source.py", "src/../source.py", "src/**", "src/?", ".",
                     "C:\\source.py", "~/source.py", "src/", "source.py\nother.py"):
            value = report()
            value["units"][0]["allowed_files"] = [path]
            with self.subTest(path=path):
                self.assertIn("路径无效", " ".join(collaboration_report.validate(value)))

    def test_comparison_requires_two_candidates_and_no_writes(self):
        value = report("comparison")
        value["units"][0]["allowed_files"] = ["src/proposal.py"]
        self.assertIn("必须只读", " ".join(collaboration_report.validate(value)))
        value = report("comparison")
        value["expected_units"].pop()
        value["units"].pop()
        self.assertIn("两个候选", " ".join(collaboration_report.validate(value)))

    def test_shared_standards_decision_and_uncovered_scope_are_not_optional(self):
        for field, empty in (("shared_constraints", []), ("acceptance_criteria", []), ("decision", "")):
            value = report()
            value[field] = empty
            self.assertTrue(collaboration_report.validate(value))
        value = report()
        value["uncovered_scope"] = ["Daily fallback was not inspected"]
        self.assertIn("Daily fallback was not inspected", " ".join(collaboration_report.validate(value)))

    def test_unknown_data_and_boolean_counts_fail_without_crashing_or_mutating(self):
        cases = []
        for key, malformed in (("mode", []), ("units", [None]), ("expected_units", [None]),
                               ("uncovered_scope", {}), ("rounds", "1")):
            value = report()
            value[key] = malformed
            cases.append(value)
        value = report()
        value["units"][0]["status"] = {}
        cases.append(value)
        value = report()
        value["units"][0]["independent_approval"] = True
        cases.append(value)
        for value in cases:
            before = copy.deepcopy(value)
            self.assertTrue(collaboration_report.validate(value))
            self.assertEqual(value, before)

    def test_schema_is_optional_and_has_bounded_identical_contracts(self):
        root = Path(__file__).resolve().parents[1]
        contracts = []
        for name in ("plan", "execution"):
            schema = json.loads((root / "schemas" / f"{name}.schema.json").read_text())
            self.assertNotIn("collaboration", schema["required"])
            contract = schema["properties"]["collaboration"]
            self.assertEqual(set(contract["required"]), collaboration_report.REPORT_FIELDS)
            self.assertEqual(contract["properties"]["units"]["maxItems"], 2)
            self.assertEqual(contract["properties"]["max_concurrency"]["maximum"], 2)
            self.assertEqual(contract["properties"]["rounds"]["enum"], [1])
            member = contract["properties"]["units"]["items"]
            self.assertEqual(set(member["required"]), collaboration_report.UNIT_FIELDS)
            self.assertEqual(member["properties"]["retry_count"]["maximum"], 1)
            contracts.append(contract)
        self.assertEqual(*contracts)

    def test_prompt_keeps_optional_host_bounded_and_reported_evidence_boundaries(self):
        text = collaboration_report.prompt("plan")
        self.assertIn("方案阶段", text)
        self.assertIn("普通单人修改省略", text)
        self.assertIn("同题比较", text)
        self.assertIn("不提供 token 或费用硬上限", text)
        self.assertIn("不代表服务端观测", text)
        self.assertIn("人工验收门禁", text)

    def test_request_schema_accepts_null_and_report_without_mutating_storage_schema(self):
        root = Path(__file__).resolve().parents[1]
        def assert_strict(schema):
            if schema.get("type") == "object":
                self.assertEqual(set(schema.get("properties", {})), set(schema.get("required", [])))
                self.assertIs(schema.get("additionalProperties"), False)
            for child in schema.get("properties", {}).values():
                assert_strict(child)
            if "items" in schema:
                assert_strict(schema["items"])
            for child in schema.get("anyOf", []):
                assert_strict(child)
        for stage in ("plan", "execution"):
            stored = json.loads((root / "schemas" / f"{stage}.schema.json").read_text())
            before = copy.deepcopy(stored)
            for usage in (False, True):
                for rules in (False, True):
                    native = collaboration_report.schema_for_report(schema_for_rules(
                        schema_for_usage(stored, usage), enabled=rules))
                    assert_strict(native)
                    self.assertEqual(native, collaboration_report.schema_for_report(native))
                    field = native["properties"]["collaboration"]
                    wrapper = {"type": "object", "properties": {"collaboration": field},
                               "required": ["collaboration"], "additionalProperties": False}
                    for value in (None, report()):
                        self.assertEqual(parse_structured_output(json.dumps({"collaboration": value}), wrapper)[0],
                                         {"collaboration": value})
                    with self.assertRaises(StructuredOutputError):
                        parse_structured_output("{}", wrapper)
            self.assertEqual(stored, before)

    def test_null_continuation_keeps_original_failure_and_evidence(self):
        before = report()
        before["units"][1].update(status="failed", conclusion="Missing branch", evidence_refs=[])
        before["uncovered_scope"] = ["Daily fallback"]
        merged = collaboration_report.merge(before, None)
        self.assertEqual(merged, before)
        self.assertIsNot(merged, before)
        self.assertTrue(collaboration_report.validate(merged))

    def test_continuation_cannot_erase_failed_id_scope_constraints_or_retry_budget(self):
        before = report()
        before["units"][1].update(status="failed", retry_count=1)
        mutations = []
        after = report()
        after["units"].pop()
        after["expected_units"].pop()
        mutations.append(after)
        after = report()
        after["units"][1]["scope"] = "Narrower happy path"
        mutations.append(after)
        after = report()
        after["units"][1].update(id=" enrollment ", scope="Narrower happy path")
        mutations.append(after)
        after = report()
        after["shared_constraints"] = ["A different constraint"]
        mutations.append(after)
        after = report()
        after["acceptance_criteria"] = ["Only the happy path"]
        mutations.append(after)
        mutations.append(report())  # Resets the previously used retry to zero.
        for after in mutations:
            with self.assertRaises(ValueError):
                collaboration_report.merge(before, after)

    def test_repaired_failed_unit_and_explicit_old_gap_resolution_can_continue(self):
        before = report()
        before["units"][1].update(status="failed", evidence_refs=[], conclusion="Missing branch")
        before["uncovered_scope"] = ["Daily fallback"]
        after = report()
        after["units"][1]["retry_count"] = 1
        with self.assertRaises(ValueError):
            collaboration_report.merge(before, after)
        after["resolved_gaps"] = [{"gap": "Daily fallback", "evidence_refs": ["fallback-observation.log:7"]}]
        merged = collaboration_report.merge(before, after)
        self.assertEqual(collaboration_report.validate(merged), [])
        self.assertEqual(before["units"][1]["status"], "failed")
        later = copy.deepcopy(merged)
        later["resolved_gaps"] = []
        self.assertEqual(collaboration_report.merge(merged, later)["resolved_gaps"], after["resolved_gaps"])

    def test_gap_resolution_cannot_invent_prior_gap_or_omit_evidence(self):
        before = report()
        before["uncovered_scope"] = ["Daily fallback"]
        after = report()
        after["resolved_gaps"] = [{"gap": "An invented gap", "evidence_refs": ["result.log:1"]}]
        with self.assertRaises(ValueError):
            collaboration_report.merge(before, after)
        with self.assertRaises(ValueError):
            collaboration_report.merge(None, after)
        after["resolved_gaps"] = [{"gap": "Daily fallback", "evidence_refs": []}]
        self.assertTrue(collaboration_report.validate(after))
        with self.assertRaises(ValueError):
            collaboration_report.merge(before, after)


if __name__ == "__main__":
    unittest.main()
