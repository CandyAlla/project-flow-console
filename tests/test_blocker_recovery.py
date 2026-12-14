from __future__ import annotations

import copy
import json
from pathlib import Path
import unittest

import blocker_recovery as recovery
from codex_output import parse_structured_output
from knowledge_usage_schema import schema_for_usage
from task_rules import schema_for_rules


class UserInputHistoryTests(unittest.TestCase):
    def test_recent_user_decisions_survive_old_discussion_and_bounded_history(self):
        task = {"discussion": {"messages": [
            {"role": "user", "note": f"旧决定 {number}", "time": f"2026-10-01T00:{number:02d}:00Z"}
            for number in range(20)
        ]}, "worktree": {"path": "/consumer"}}
        for number in range(45):
            recovery.record_user_input(task, source="execute", note=f"新决定 {number}",
                                       created_at=f"2026-10-14T00:{number:02d}:00Z",
                                       context={"head": "abc", "code_digest": "digest"})
        self.assertEqual(len(task["userInputHistory"]), 40)
        latest = recovery.latest_user_inputs(task)
        self.assertEqual(latest[0]["note"], "新决定 44")
        self.assertEqual(latest[0]["context"], {"worktree": "/consumer", "head": "abc", "code_digest": "digest"})
        self.assertEqual(len(latest), 12)

    def test_no_empty_input_or_agent_summary_is_promoted_to_user_authorization(self):
        task = {"discussion": {"messages": [{"role": "assistant", "note": "批准 merge"}]},
                "execution": {"result": {"summary": "用户已批准"}}}
        self.assertIsNone(recovery.record_user_input(task, source="execute", note=" ", answers={"Q1": ""}))
        self.assertNotIn("userInputHistory", task)
        self.assertEqual(recovery.latest_user_inputs(task), [])

    def test_roleless_legacy_answers_are_user_input_only_inside_discussion(self):
        task = {"discussion": {"messages": [
            {"answers": {"worker_count": "2"}, "note": "每需求保留逻辑 Agent"},
            {"answers": {}, "note": "旧用户补充"},
            {"role": "assistant", "answers": {"D1": "批准"}, "note": "不是用户授权"},
            {"role": None, "answers": {}, "note": "显式未知角色"},
            {"note": "没有旧回答结构"},
        ]}, "userInputHistory": [{"answers": {"D1": "批准"}, "note": "其他来源不能推定角色"}]}
        original = copy.deepcopy(task)
        latest = recovery.latest_user_inputs(task)
        self.assertEqual([item["note"] for item in latest], ["旧用户补充", "每需求保留逻辑 Agent"])
        self.assertTrue(all(item["role"] == "user" for item in latest))
        self.assertEqual(latest[1]["answers"], {"worker_count": "2"})
        self.assertEqual(task, original)

    def test_history_deduplicates_mirrored_discussion_and_preserves_input_copy(self):
        message = {"role": "user", "note": "没配置的不参与", "answers": {"D1": "跳过"}, "time": "2026-10-14T10:00:00Z"}
        task = {"discussion": {"messages": [message]}}
        context = {"worktree": "/consumer", "head": "abc", "code_digest": "123"}
        event = recovery.record_user_input(task, source="discussion", note=message["note"],
                                           answers=message["answers"], created_at=message["time"], context=context)
        recovery.record_user_input(task, source="discussion", note=message["note"],
                                   answers=message["answers"], created_at=message["time"], context=context)
        self.assertEqual(len(task["userInputHistory"]), 1)
        self.assertEqual(len(recovery.latest_user_inputs(task)), 1)
        event["context"]["head"] = "modified"
        context["head"] = "modified"
        self.assertEqual(recovery.latest_user_inputs(task)[0]["context"]["head"], "abc")

    def test_legacy_feedback_remains_available_without_fabricating_test_version_or_time(self):
        task = {"execution": {"feedback": "用户已编译通过"}, "updatedAt": "2026-10-14T11:00:00Z",
                "worktree": {"path": "/new-consumer"}, "discussion": {"messages": [
                    {"role": "user", "note": f"决定 {number}", "time": f"2026-10-14T00:{number:02d}:00Z"}
                    for number in range(20)
                ]}}
        latest = recovery.latest_user_inputs(task, 3)
        self.assertEqual(latest[0]["note"], "决定 19")
        self.assertEqual(latest[-1]["note"], "用户已编译通过")
        self.assertEqual(latest[-1]["time"], "")
        self.assertEqual(latest[-1]["context"], {})
        recovery.record_user_input(task, source="execute", note="用户已编译通过", created_at="2026-10-14T10:00:00Z")
        latest = recovery.latest_user_inputs(task, 3)
        self.assertEqual(sum(item["note"] == "用户已编译通过" for item in latest), 1)
        self.assertEqual(latest[0]["time"], "2026-10-14T10:00:00Z")


class BlockerNormalizationTests(unittest.TestCase):
    def test_prefixes_and_same_technical_id_produce_one_blocker(self):
        issues = ["BLOCKING：floor_amount_source：仍缺 16 个报价", "floor_amount_source: 需要补配置"]
        technical = [{"id": "floor_amount_source", "status": "blocked", "finding": "缺值适用范围尚未明确",
                      "evidence": ["plan.md:54"], "next_action": "核对新规则"}]
        normalized = recovery.normalize_blockers(issues, technical)
        self.assertEqual(normalized, [{"id": "floor_amount_source", "finding": "缺值适用范围尚未明确",
                                       "evidence": ["plan.md:54"], "next_action": "核对新规则"}])

    def test_legacy_hash_is_stable_across_presentation_but_does_not_fuzzily_merge(self):
        first = recovery.normalize_blockers(["- BLOCKING: 缺少  编译证据"])
        second = recovery.normalize_blockers(["缺少 编译证据"])
        self.assertEqual(first[0]["id"], second[0]["id"])
        self.assertTrue(first[0]["id"].startswith("legacy-"))
        self.assertEqual(len(recovery.normalize_blockers(["缺少编译证据", "缺少设备证据"])), 2)

    def test_generic_wrapper_is_removed_only_when_factual_blocker_remains(self):
        wrapper = "Agent 明确报告实施被阻塞。"
        normalized = recovery.normalize_blockers([wrapper, "EC-18：消费侧还没有接入动态队列"])
        self.assertEqual([item["id"] for item in normalized], ["EC-18"])
        self.assertEqual(recovery.normalize_blockers([wrapper])[0]["finding"], wrapper)

    def test_verified_technical_check_cannot_silently_clear_legacy_blocker(self):
        normalized = recovery.normalize_blockers(["B1: 缺少证据"], [
            {"id": "B1", "status": "verified", "finding": "已完成", "evidence": ["SDK.cs:1"]},
        ])
        self.assertEqual(normalized[0]["id"], "B1")
        self.assertEqual(normalized[0]["finding"], "缺少证据")

    def test_id_only_legacy_issue_coalesces_with_technical_detail(self):
        normalized = recovery.normalize_blockers(["D08"], [
            {"id": "D08", "status": "blocked", "finding": "缺少必要规则", "evidence": [], "next_action": "确认规则"},
        ])
        self.assertEqual(len(normalized), 1)
        self.assertEqual(normalized[0]["finding"], "缺少必要规则")

    def test_normalization_does_not_mutate_input(self):
        technical = [{"id": "sdk_contract", "status": "blocked", "finding": "缺少契约",
                      "evidence": ["sdk.cs:1"], "next_action": "只读核实"}]
        original = copy.deepcopy(technical)
        result = recovery.normalize_blockers([], technical)
        result[0]["evidence"].append("new")
        self.assertEqual(technical, original)

    def test_reworded_keyed_finding_and_exact_plain_wrapper_keep_original_id(self):
        original = recovery.normalize_blockers(["外部数据尚未提供"])[0]
        updated = {**original, "finding": "当前仍缺 16 个实际报价", "status": "open",
                   "evidence": ["原缺口保留"], "next_action": "提供实际报价"}
        supplied = [updated["finding"], updated]
        before = copy.deepcopy(supplied)
        result = recovery.normalize_blockers(supplied)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["id"], original["id"])
        self.assertEqual(result[0]["evidence"], updated["evidence"])
        self.assertEqual(supplied, before)

    def test_identical_description_with_two_ids_stays_ambiguous(self):
        first = {"id": "BUG-1", "finding": "原操作仍失败", "status": "actionable"}
        second = {**first, "id": "BUG-2"}
        result = recovery.normalize_blockers([first, second, first["finding"]])
        self.assertEqual(len(result), 3)
        self.assertEqual({item["id"] for item in result if not item["id"].startswith("legacy-")},
                         {"BUG-1", "BUG-2"})

    def test_closed_row_cannot_own_a_new_plain_text_blocker(self):
        for status in ("resolved", "pending_verification", "verified", None):
            with self.subTest(status=status):
                issue = {"id": "BUG-1", "finding": "原操作仍失败", "status": status}
                result = recovery.normalize_blockers([issue, issue["finding"]])
                self.assertEqual(len(result), 2)
                self.assertTrue(any(item["id"].startswith("legacy-") for item in result))

    def test_similar_prose_and_explicit_other_id_are_never_merged(self):
        issue = {"id": "BUG-1", "finding": "原操作仍失败", "status": "actionable"}
        result = recovery.normalize_blockers([issue, "原操作仍然失败", "BUG-2: 原操作仍失败"])
        self.assertEqual(len(result), 3)
        self.assertTrue(any(item["id"] == "BUG-2" for item in result))

    def test_active_recheck_queue_uses_updated_key_and_preserves_new_unkeyed_negative(self):
        context = {"worktree": "/repo", "head": "head", "code_digest": "source",
                   "plan_digest": "plan", "attachment_digest": "materials"}
        original = recovery.normalize_blockers(["原外部数据缺失"])[0]
        updated = {**original, "finding": "最新范围内仍缺三项输入", "status": "open",
                   "next_action": "补充三项输入"}
        execution = {"blockerRecheck": {"status": "complete", "baseline": context,
                         "blockers": [original], "result": {"checks": [updated]}},
                     "completionBlockers": [updated["finding"]], "result": {"issues": [updated]}}
        queued = recovery.current_recheck_blockers(execution, context)
        self.assertEqual([item["id"] for item in queued], [original["id"]])
        # Once the old keyed finding closes, an unbound repeat cannot borrow
        # that status through a statusless historical blocker entry.
        execution["blockerRecheck"]["result"]["checks"][0] = {**updated, "status": "resolved"}
        execution["result"]["issues"] = []
        execution["completionBlockers"] = [original["finding"]]
        execution["blockerRecheck"]["blockers"][0]["id"] = "OLD-1"
        execution["blockerRecheck"]["result"]["checks"][0]["id"] = "OLD-1"
        queued = recovery.current_recheck_blockers(execution, context)
        self.assertEqual(len(queued), 1)
        self.assertTrue(queued[0]["id"].startswith("legacy-"))


class RecheckContractTests(unittest.TestCase):
    def setUp(self):
        self.blockers = recovery.normalize_blockers(["EC-18：动态队列尚未集成"])

    def result(self, status="resolved", can_continue=True):
        return {"can_continue": can_continue, "summary": "按新证据完成复核", "checks": [
            {"id": "EC-18", "status": status, "finding": "当前事实",
             "evidence": ["/consumer/Adapter.cs:18，HEAD abc，代码摘要 123"], "next_action": "进入原工作流核实"},
        ]}

    def test_actionable_and_pending_are_continuation_not_completion(self):
        for status in ("resolved", "actionable", "pending_verification"):
            with self.subTest(status=status):
                payload = self.result(status)
                validated = recovery.validate_recheck_result(payload, self.blockers)
                self.assertEqual(validated, payload)
                validated["checks"][0]["evidence"].append("local mutation")
                self.assertEqual(len(payload["checks"][0]["evidence"]), 1)
                self.assertNotIn("outcome", validated)

    def test_plain_display_text_is_required_for_new_requests_but_optional_in_stored_reports(self):
        stored = json.loads((Path(__file__).resolve().parents[1] / "schemas/blocker-recheck-v2.schema.json").read_text())
        before = json.loads(json.dumps(stored))
        request = recovery.schema_for_recheck(stored, native=True)["properties"]["checks"]["items"]
        prompt = recovery.schema_for_recheck(stored, native=False)["properties"]["checks"]["items"]
        self.assertEqual(stored, before)
        self.assertEqual(set(request["required"]), set(request["properties"]))
        self.assertNotIn("plain_finding", prompt["required"])
        self.assertNotIn("title", stored["properties"]["checks"]["items"]["required"])
        payload = self.result("open", can_continue=False)
        payload["checks"][0].update(title="还缺广告配置", plain_finding="广告位没给，暂时没法继续。")
        validated = recovery.validate_recheck_result(payload, self.blockers)
        self.assertEqual(validated, payload)
        issue = recovery.normalize_blockers(validated["checks"])[0]
        self.assertEqual((issue["title"], issue["plain_finding"]), ("还缺广告配置", "广告位没给，暂时没法继续。"))
        payload["checks"][0]["title"] = 1
        with self.assertRaises(ValueError):
            recovery.validate_recheck_result(payload, self.blockers)
        self.assertIn("plain_finding", recovery.audience_prompt())

    def test_dynamic_request_schemas_and_business_validation_agree_on_metadata(self):
        schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/blocker-recheck-v2.schema.json").read_text())
        usage = {"usage_id": "supplied-usage-1", "decision": "action", "reason": "已批准的消费侧接入",
                 "action": "接入动态队列", "required": True, "plan_ref": "EC-18",
                 "code_refs": ["Adapter.cs:18"], "check_ids": [], "manual_case_ids": []}
        for rules_enabled in (False, True):
            for usage_enabled in (False, True):
                with self.subTest(rules=rules_enabled, usage=usage_enabled):
                    effective = schema_for_rules(schema_for_usage(schema, usage_enabled), enabled=rules_enabled)
                    payload = self.result("actionable")
                    if rules_enabled:
                        payload["rule_contract_digest"] = "a" * 64
                    if usage_enabled:
                        payload["knowledge_usage"] = [copy.deepcopy(usage)]
                    payload["verification"] = None
                    parsed, _ = parse_structured_output(json.dumps(payload), effective)
                    validated = recovery.validate_recheck_result(
                        parsed, self.blockers, expected_rule_contract_digest="a" * 64 if rules_enabled else "")
                    self.assertEqual(validated, payload)
                    self.assertEqual(validated["checks"][0]["status"], "actionable")
                    if usage_enabled:
                        validated["knowledge_usage"][0]["code_refs"].append("local mutation")
                        self.assertEqual(parsed["knowledge_usage"][0]["code_refs"], ["Adapter.cs:18"])

    def test_metadata_cannot_replace_core_fields_or_bypass_evidence_rules(self):
        mutations = [
            lambda result: result.pop("summary"),
            lambda result: result.update(approved=True),
            lambda result: result.update(rule_contract_digest="invalid"),
            lambda result: result.update(knowledge_usage={}),
            lambda result: result.update(knowledge_usage=[{"usage_id": "incomplete"}]),
            lambda result: result["checks"][0].update(status="open"),
            lambda result: result["checks"][0].update(evidence=[]),
            lambda result: result["checks"][0].update(id="different-blocker"),
            lambda result: result["checks"].append(copy.deepcopy(result["checks"][0])),
        ]
        for mutate in mutations:
            payload = {**self.result(), "rule_contract_digest": "a" * 64, "knowledge_usage": []}
            mutate(payload)
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                recovery.validate_recheck_result(payload, self.blockers)

    def test_current_rule_digest_is_required_and_must_match(self):
        for actual in (None, "b" * 64):
            payload = self.result()
            if actual:
                payload["rule_contract_digest"] = actual
            with self.subTest(actual=actual), self.assertRaisesRegex(ValueError, "当前需求规则摘要"):
                recovery.validate_recheck_result(payload, self.blockers, expected_rule_contract_digest="a" * 64)

    def test_open_cannot_continue_even_with_other_resolved_checks(self):
        payload = self.result("open")
        with self.assertRaisesRegex(ValueError, "open"):
            recovery.validate_recheck_result(payload, self.blockers)
        payload["can_continue"] = False
        self.assertFalse(recovery.validate_recheck_result(payload, self.blockers)["can_continue"])

    def test_stop_without_an_open_reason_is_rejected(self):
        for status in ("resolved", "actionable", "pending_verification"):
            with self.subTest(status=status), self.assertRaisesRegex(ValueError, "必须明确列出 open"):
                recovery.validate_recheck_result(self.result(status, can_continue=False), self.blockers)

    def test_missing_blocker_or_duplicate_id_is_rejected(self):
        payload = self.result()
        payload["checks"] = []
        with self.assertRaisesRegex(ValueError, "遗漏.*EC-18"):
            recovery.validate_recheck_result(payload, self.blockers)
        payload = self.result()
        payload["checks"].append(copy.deepcopy(payload["checks"][0]))
        with self.assertRaisesRegex(ValueError, "重复"):
            recovery.validate_recheck_result(payload, self.blockers)

    def test_resolved_without_evidence_is_rejected(self):
        for evidence in ([], [" "], "日志通过", [None]):
            payload = self.result()
            payload["checks"][0]["evidence"] = evidence
            with self.subTest(evidence=evidence), self.assertRaises(ValueError):
                recovery.validate_recheck_result(payload, self.blockers)

    def test_malformed_results_and_silent_next_actions_are_rejected(self):
        mutations = [
            lambda result: result.update(can_continue="true"),
            lambda result: result.update(can_continue=1),
            lambda result: result.update(summary=""),
            lambda result: result.update(outcome="completed"),
            lambda result: result["checks"][0].update(status="passed"),
            lambda result: result["checks"][0].pop("finding"),
            lambda result: result["checks"][0].update(status="actionable", next_action=""),
        ]
        for mutate in mutations:
            payload = self.result()
            mutate(payload)
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                recovery.validate_recheck_result(payload, self.blockers)

    def test_newly_discovered_open_check_prevents_continuation(self):
        payload = self.result()
        payload["checks"].append({"id": "new_contract", "status": "open", "finding": "缺少真正必需的接口契约",
                                  "evidence": [], "next_action": "取得必要契约"})
        with self.assertRaisesRegex(ValueError, "open"):
            recovery.validate_recheck_result(payload, self.blockers)

    def test_prompt_prioritizes_new_rules_and_preserves_authorization_and_evidence_boundary(self):
        task = {"id": "consumer", "title": "插页替代激励", "stage": "execute",
                "plan": {"approved": True, "finalPath": "/consumer/plan.md"}}
        recovery.record_user_input(task, source="execute", note="仅集成到消费侧，源 worktree 只读", created_at="2026-10-14T10:00:00Z")
        original = copy.deepcopy(task)
        prompt = recovery.build_blocker_recheck_prompt(
            task, blockers=self.blockers, code_context={"worktree": "/consumer", "head": "abc", "code_digest": "123"},
            user_feedback="没有配置底价的，就不走了", policy="Unity 运行由用户执行",
        )
        self.assertLess(prompt.index("没有配置底价的，就不走了"), prompt.index("动态队列尚未集成"))
        for expected in ("仅集成到消费侧", "/consumer/plan.md", '"code_digest": "123"', "Unity 运行由用户执行",
                         "不能把提交反馈时的上下文当作测试本身的版本证明", "上游代码存在不等于当前消费侧完成",
                         "未完成的实现不能写 resolved", "pending_verification", "原实施/Review 门禁"):
            self.assertIn(expected, prompt)
        self.assertEqual(task, original)

    def test_prompt_uses_bounded_plan_summary_instead_of_large_generated_artifacts(self):
        task = {"plan": {"approved": True, "finalPath": "/consumer/approved-plan.md", "result": {
            "summary": "摘要" * 1000, "delivery_kind": "implementation",
            "scope": [f"范围{index}" + "详细" * 1000 for index in range(100)],
            "non_scope": ["禁止修改上游"], "acceptance": ["EC-18 消费侧真实接入"],
            "markdown": "ENTIRE_MARKDOWN" * 100000, "html": "ENTIRE_HTML" * 100000,
        }}}
        prompt = recovery.build_blocker_recheck_prompt(task, blockers=self.blockers, code_context={})
        self.assertLess(len(prompt), 7000)
        self.assertNotIn("ENTIRE_MARKDOWN", prompt)
        self.assertNotIn("ENTIRE_HTML", prompt)
        self.assertNotIn("范围6", prompt)
        for expected in ("/consumer/approved-plan.md", "范围0", "禁止修改上游", "EC-18 消费侧真实接入", "有限摘要", "按需只读定位"):
            self.assertIn(expected, prompt)

    def test_compound_observation_changes_recheck_identity_even_when_the_ledger_is_unchanged(self):
        task = {"execution": {"result": {"verification": [
            {"check_id": "C210-MAINTENANCE-LOG", "status": "failed"},
        ]}}}
        basis = {"worktree": "/reviewed", "head": "head", "code_digest": "code", "plan_digest": "plan"}
        key = "baseline_c210_compound_assessment"
        observation = {"evidence": ["historical log errors"], "observation_digest": "first"}
        observed = {**basis, key: observation}
        changed = {**basis, key: {**observation, "observation_digest": "second"}}
        fingerprints = {recovery.recheck_fingerprint(task, context) for context in (basis, observed, changed)}
        self.assertEqual(len(fingerprints), 3)
        self.assertEqual(recovery.recheck_fingerprint(task, observed),
                         recovery.recheck_fingerprint(task, copy.deepcopy(observed)))

    def test_compound_notice_guidance_only_applies_to_the_observed_failed_row(self):
        observation = {"baseline_c210_compound_assessment": {"evidence": ["复合核对回执 A"]}}
        prompt = recovery.build_blocker_recheck_prompt({}, blockers=[], code_context=observation)
        for expected in ("复合核对回执 A", "C210-MAINTENANCE-LOG", "保留原 failed 和历史日志错误",
                         "其他业务检查、独立 Review 和人工验收仍须各自取得证据"):
            self.assertIn(expected, prompt)
        missing = recovery.build_blocker_recheck_prompt({}, blockers=[], code_context={})
        self.assertNotIn("C210-MAINTENANCE-LOG", missing)


if __name__ == "__main__":
    unittest.main()
