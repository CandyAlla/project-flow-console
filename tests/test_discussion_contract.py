from __future__ import annotations

import json
import copy
from pathlib import Path
import unittest

from codex_output import StructuredOutputError, parse_structured_output
import task_rules
import workflow_gates


class DiscussionContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        schema_path = Path(__file__).resolve().parents[1] / "schemas" / "discussion.schema.json"
        cls.schema = json.loads(schema_path.read_text(encoding="utf-8"))

    def payload(self) -> dict:
        return {
            "summary": "产品口径已确认，初始化契约仍缺证据。",
            "worktree_slug": "ad-background-return-recovery",
            "confirmed_facts": ["返回后检查的产品口径已确认。"],
            "questions": [],
            "assumptions": [],
            "blocking_issues": ["B1：尚未核实当前 SDK 的合法初始化重试方式。"],
            "technical_checks": [{
                "id": "B1",
                "status": "blocked",
                "finding": "本地包装代码不能证明原生 SDK 支持重复初始化。",
                "evidence": ["SdkInitializer.cs:42 只记录本地完成状态；可用资料未说明原生重试契约。"],
                "next_action": "补充目标 SDK 版本的重试契约资料。",
            }],
            "ready_for_plan": False,
        }

    def parse(self, payload: dict) -> dict:
        return parse_structured_output(json.dumps(payload, ensure_ascii=False), self.schema)[0]

    def test_returned_plan_blocker_survives_schema_round_trip(self) -> None:
        payload = self.payload()
        parsed = self.parse(payload)
        self.assertEqual(parsed["blocking_issues"], payload["blocking_issues"])
        self.assertEqual(parsed["technical_checks"], payload["technical_checks"])
        self.assertFalse(parsed["ready_for_plan"])

    def test_new_outputs_must_explicitly_report_blockers_and_technical_checks(self) -> None:
        for missing in ("blocking_issues", "technical_checks"):
            payload = self.payload()
            del payload[missing]
            with self.subTest(missing=missing), self.assertRaises(StructuredOutputError):
                self.parse(payload)

    def test_verified_fact_and_pending_runtime_acceptance_remain_distinct(self) -> None:
        payload = self.payload()
        payload.update({"summary": "实施依据已核实；设备验收待实现后进行。", "blocking_issues": [], "ready_for_plan": True})
        payload["technical_checks"] = [{
            "id": "T1",
            "status": "verified",
            "finding": "现有回调支持由完成状态查询是否允许补载。",
            "evidence": ["SdkInitializer.cs:60 明确区分 in-flight 和 initialized。"],
            "next_action": "",
        }, {
            "id": "V1",
            "status": "pending_verification",
            "finding": "实现后需要真机覆盖迟到回调；当前尚无本次改动的运行结果。",
            "evidence": ["初始化回调入口及完成状态查询已从 SdkInitializer.cs:60 核实。"],
            "next_action": "实现后在设备注入迟到回调，确认同次初始化仅触发一次补载。",
        }]
        parsed = self.parse(payload)
        self.assertEqual([item["status"] for item in parsed["technical_checks"]], ["verified", "pending_verification"])
        self.assertEqual(parsed["blocking_issues"], [])

    def test_technical_checks_require_evidence_and_reject_ambiguous_states(self) -> None:
        for change in (
            {"status": "research_later"},
            {"evidence": []},
            {"evidence": [""]},
            {"evidence": "SdkInitializer.cs:42"},
            {"finding": ""},
            {"id": ""},
            {"assumed_pass": True},
        ):
            payload = self.payload()
            payload["technical_checks"][0].update(change)
            with self.subTest(change=change), self.assertRaises(StructuredOutputError):
                self.parse(payload)
        for missing in ("id", "status", "finding", "evidence", "next_action"):
            payload = self.payload()
            del payload["technical_checks"][0][missing]
            with self.subTest(missing=missing), self.assertRaises(StructuredOutputError):
                self.parse(payload)

    def test_simple_discussion_can_report_no_technical_checks(self) -> None:
        payload = self.payload()
        payload.update({"blocking_issues": [], "technical_checks": [], "ready_for_plan": True})
        self.assertEqual(self.parse(payload), payload)

    def presentation_payload(self) -> dict:
        payload = self.payload()
        payload["questions"] = [{
            "id": "timer", "question": "看完广告回来，计时应该怎样？",
            "reason": "这会影响玩家回到游戏后的操作时间。",
            "context": "目前玩家回来后，有时继续计时，有时重新计时。",
            "recommended_reason": "与其他奖励的体验一致。",
            "default_if_unsure": "先按清零做，之后可以改。",
            "options": [
                {"value": "reset", "label": "清零重新计时", "recommended": True,
                 "outcome": "玩家获得一次完整操作时间。"},
                {"value": "continue", "label": "接着走", "recommended": False,
                 "outcome": "玩家回来时可能所剩时间不多。"},
            ],
        }]
        payload["technical_checks"][0].update(title="广告异常后能否重试", plain_finding="还不能确定广告失败后能否重新尝试。")
        return payload

    def test_presentation_fields_are_optional_and_survive_schema_and_normalization(self) -> None:
        legacy = self.presentation_payload()
        for field in ("context", "recommended_reason", "default_if_unsure"):
            del legacy["questions"][0][field]
        for option in legacy["questions"][0]["options"]:
            del option["outcome"]
        for field in ("title", "plain_finding"):
            del legacy["technical_checks"][0][field]
        self.assertEqual(self.parse(legacy), legacy)
        enhanced = self.presentation_payload()
        before = copy.deepcopy(enhanced)
        normalized = workflow_gates.normalize_discussion_result(self.parse(enhanced))
        self.assertEqual(normalized, enhanced)
        self.assertEqual(enhanced, before)
        self.assertFalse(workflow_gates.discussion_ready({"status": "ready", "result": normalized}))

    def test_display_length_limits_accept_boundary_and_reject_overflow(self) -> None:
        fields = (
            ((), "summary", 300), (("questions", 0), "reason", 150),
            (("questions", 0), "context", 180),
            (("questions", 0), "recommended_reason", 150),
            (("questions", 0), "default_if_unsure", 120),
            (("questions", 0, "options", 0), "label", 60),
            (("questions", 0, "options", 0), "outcome", 150),
            (("technical_checks", 0), "title", 60),
            (("technical_checks", 0), "plain_finding", 150),
        )
        for path, field, limit in fields:
            with self.subTest(field=field):
                payload = self.presentation_payload()
                row = payload
                for component in path:
                    row = row[component]
                row[field] = "字" * limit
                self.assertEqual(self.parse(payload), payload)
                row[field] += "字"
                with self.assertRaises(StructuredOutputError):
                    self.parse(payload)
                row[field] = None
                with self.assertRaises(StructuredOutputError):
                    self.parse(payload)

    def test_display_fields_do_not_change_rule_proposals_or_knowledge_records(self) -> None:
        payload = self.presentation_payload()
        payload["rule_contract"] = {"rules": [{
            "id": "timer-reset", "statement": "看完广告后重新计时", "applies_to": ["广告奖励成功"],
            "excludes": ["广告未完成"], "expected_behavior": "玩家获得完整操作时间", "source": "用户确认",
        }], "checks": []}
        payload["knowledge_usage"] = [{
            "usage_id": "provided-fact", "decision": "reference", "reason": "参考历史计时体验",
            "action": "", "required": False, "plan_ref": "", "code_refs": [],
            "check_ids": [], "manual_case_ids": [],
        }]
        parsed = workflow_gates.normalize_discussion_result(self.parse(payload))
        self.assertEqual(parsed["knowledge_usage"], payload["knowledge_usage"])
        self.assertEqual(parsed["rule_contract"], payload["rule_contract"])
        task, comparison = {}, {}
        task_rules.update_from_discussion(task, parsed, "2026-11-19T10:00:00+08:00")
        task_rules.update_from_discussion(comparison, {"rule_contract": payload["rule_contract"]}, "2026-11-19T10:00:00+08:00")
        self.assertEqual(task, comparison)
        self.assertEqual(task["ruleContract"]["status"], "draft")


if __name__ == "__main__":
    unittest.main()
