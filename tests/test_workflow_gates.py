from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_controller as helpers
import workflow_gates


server = helpers.server


class WorkflowGateTests(unittest.TestCase):
    def setUp(self):
        helpers.ControllerTests.setUp(self)
        patcher = mock.patch.object(server, "REPO_ROOT", self.repo)
        patcher.start()
        self.addCleanup(patcher.stop)
    tearDown = helpers.ControllerTests.tearDown
    seed_execution_task = helpers.ControllerTests.seed_execution_task

    def test_plan_and_direct_execution_require_resolved_discussion(self):
        ready = {"status": "ready", "result": {"ready_for_plan": True, "questions": []}}
        for update in (
            {"status": "running"},
            {"result": {"ready_for_plan": False, "questions": []}},
            {"result": {"ready_for_plan": True, "questions": [{"id": "D08"}]}},
            {"result": {"ready_for_plan": True, "questions": [], "blocking_issues": ["D08"]}},
        ):
            for action in ("plan", "plan/direct"):
                with self.subTest(update=update, action=action):
                    task = {"stage": "discuss", "discussion": {**ready, **update}}
                    with self.assertRaisesRegex(server.WorkflowError, "需求澄清尚未完成"):
                        server.ensure_flow_action_allowed(task, action)
        for action in ("plan", "plan/direct"):
            server.ensure_flow_action_allowed({"stage": "discuss", "discussion": ready}, action)

    def test_plan_worker_rechecks_discussion_before_any_transition_or_model_call(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task["stage"] = "discuss"
        task["discussion"]["result"] = {"ready_for_plan": False, "questions": [{"id": "D08"}]}
        before = copy.deepcopy(task)
        with mock.patch.object(server, "run_codex_structured") as run:
            with self.assertRaisesRegex(server.WorkflowError, "需求澄清尚未完成"):
                server.plan_job(task_id, {"D08": "selected"}, "已填写回答但尚未讨论")
        run.assert_not_called()
        self.assertEqual(task, before)

    def test_technical_blocker_overrides_ready_flag_but_runtime_acceptance_does_not(self):
        result = {"ready_for_plan": True, "questions": [], "blocking_issues": [], "technical_checks": [
            {"id": "B1", "status": "blocked", "finding": "尚未找到重试契约", "evidence": ["sdk.cs:12"], "next_action": "核对已安装原生 SDK 实现"},
        ]}
        normalized = workflow_gates.normalize_discussion_result(result)
        self.assertFalse(normalized["ready_for_plan"])
        self.assertIn("B1", normalized["blocking_issues"][0])
        for action in ("plan", "plan/direct"):
            with self.subTest(action=action), self.assertRaises(server.WorkflowError):
                server.ensure_flow_action_allowed({"stage": "discuss", "discussion": {"status": "ready", "result": result}}, action)
        result["technical_checks"][0].update(status="pending_verification", finding="接口契约已核实，实现后设备回归", next_action="实现后由用户执行真机验收")
        normalized = workflow_gates.normalize_discussion_result(result)
        self.assertTrue(workflow_gates.discussion_ready({"status": "ready", "result": normalized}))
        self.assertEqual(normalized["blocking_issues"], [])

    def test_presentation_text_cannot_override_questions_or_technical_status(self):
        question = {"id": "q1", "question": "计时应该怎样？", "reason": "确认操作时间",
                    "context": "目前表现不一致", "recommended_reason": "给玩家完整时间",
                    "default_if_unsure": "先重新计时", "options": [
                        {"value": "reset", "label": "重新计时", "outcome": "获得完整时间", "recommended": True},
                        {"value": "keep", "label": "继续计时", "outcome": "延续剩余时间", "recommended": False}]}
        for status in ("blocked", "verified", "pending_verification"):
            for questions in ([], [question]):
                for explicit in ([], ["既有未关闭阻塞"]):
                    with self.subTest(status=status, questions=bool(questions), explicit=bool(explicit)):
                        result = {"summary": "可以继续了", "ready_for_plan": True, "questions": questions,
                                  "blocking_issues": explicit, "technical_checks": [{
                                      "id": "B1", "status": status, "title": "已确认", "plain_finding": "全部完成",
                                      "finding": "原始技术结论", "evidence": ["Timer.cs:30"], "next_action": "补充证据"}]}
                        normalized = workflow_gates.normalize_discussion_result(result)
                        expected_ready = status != "blocked" and not questions and not explicit
                        self.assertEqual(workflow_gates.discussion_ready({"status": "ready", "result": normalized}), expected_ready)
                        self.assertEqual(normalized["technical_checks"], result["technical_checks"])
                        self.assertEqual(normalized["questions"], questions)
                        for action in ("plan", "plan/direct"):
                            task = {"stage": "discuss", "discussion": {"status": "ready", "result": normalized}}
                            if expected_ready:
                                server.ensure_flow_action_allowed(task, action)
                            else:
                                with self.assertRaises(server.WorkflowError):
                                    server.ensure_flow_action_allowed(task, action)

    def test_same_technical_id_coalesces_without_losing_evidence_or_opening_gate(self):
        representative = "downgrade_collision：基础 ID 与降档目标重合，仍需核实"
        result = {"ready_for_plan": True, "questions": [], "blocking_issues": [
            representative, "downgrade_collision: 尚缺下一档映射",
        ], "technical_checks": [{
            "id": "downgrade_collision", "status": "blocked", "finding": "须核对所选基线的真实降档开关",
            "evidence": ["AdConfig.json:3 配置映射", "Owner.cs:42 运行时开关"],
            "next_action": "核对目标分支与配置版本",
        }]}
        original = copy.deepcopy(result)
        normalized = workflow_gates.normalize_discussion_result(result)
        self.assertEqual(normalized["blocking_issues"], [representative])
        self.assertEqual(normalized["technical_checks"], original["technical_checks"])
        self.assertEqual(result, original)
        self.assertFalse(normalized["ready_for_plan"])
        discussion = {"status": "ready", "result": normalized}
        self.assertFalse(workflow_gates.discussion_ready(discussion))
        for action in ("plan", "plan/direct"):
            with self.subTest(action=action), self.assertRaises(server.WorkflowError):
                server.ensure_flow_action_allowed({"stage": "discuss", "discussion": discussion}, action)

    def test_different_ids_and_unmatched_findings_are_not_fuzzily_merged(self):
        explicit = ["B1：缺少配置", "B2: 缺少配置", "缺少配置", "缺少  配置",
                    "unmatched: 缺少配置", "unmatched: 缺少地区规则"]
        checks = [{"id": identity, "status": "blocked", "finding": "缺少配置",
                   "evidence": [identity + ".json:1"], "next_action": "核对配置"}
                  for identity in ("B1", "B2", "B3")]
        normalized = workflow_gates.normalize_discussion_result({
            "ready_for_plan": True, "questions": [], "blocking_issues": explicit + [explicit[0]],
            "technical_checks": checks,
        })
        self.assertEqual(normalized["blocking_issues"][:len(explicit)], explicit)
        self.assertEqual(normalized["blocking_issues"][len(explicit):], ["B3：缺少配置；下一步：核对配置"])
        self.assertEqual(normalized["technical_checks"], checks)
        self.assertFalse(normalized["ready_for_plan"])

    def test_repeated_normalization_is_idempotent_for_explicit_and_derived_blockers(self):
        for issues in ([], ["B1：已有阻塞", "B1: 补充原因"], ["B1"]):
            with self.subTest(issues=issues):
                result = {"ready_for_plan": True, "questions": [], "blocking_issues": issues,
                          "technical_checks": [{"id": "B1", "status": "blocked", "finding": "事实未核实",
                                                "evidence": ["Owner.cs:20"], "next_action": "读取目标配置"}]}
                first = workflow_gates.normalize_discussion_result(result)
                second = workflow_gates.normalize_discussion_result(first)
                self.assertEqual(second, first)
                self.assertEqual(workflow_gates.normalize_discussion_result(second), first)
                self.assertEqual(len(first["blocking_issues"]), 1)
                self.assertFalse(first["ready_for_plan"])

    def test_nonblocked_technical_status_cannot_erase_an_explicit_blocker(self):
        for status in ("verified", "pending_verification"):
            with self.subTest(status=status):
                result = {"ready_for_plan": True, "questions": [], "blocking_issues": ["B1：尚未关闭的缺口"],
                          "technical_checks": [{"id": "B1", "status": status, "finding": "新观察",
                                                "evidence": ["Config.json:1"], "next_action": ""}]}
                normalized = workflow_gates.normalize_discussion_result(result)
                self.assertEqual(normalized["blocking_issues"], result["blocking_issues"])
                self.assertEqual(normalized["technical_checks"], result["technical_checks"])
                self.assertFalse(normalized["ready_for_plan"])

    def test_legacy_ready_discussion_cannot_bypass_prior_blocked_plan(self):
        task = {"stage": "discuss", "plan": self.blocked_plan(),
                "discussion": {"status": "ready", "result": {"questions": [], "ready_for_plan": True}}}
        for action in ("plan", "plan/direct"):
            with self.subTest(action=action), self.assertRaises(server.WorkflowError):
                server.ensure_flow_action_allowed(task, action)
        task["discussion"]["result"].update(blocking_issues=[], technical_checks=[{
            "id": "D08", "status": "verified", "finding": "已根据源码关闭旧缺口", "evidence": ["owner.cs:8"], "next_action": "",
        }])
        server.ensure_flow_action_allowed(task, "plan")

    def test_followup_preserves_blocker_and_supplies_evidence_policy(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task.update(stage="discuss", plan=self.blocked_plan())
        task["discussion"].update(threadId="discussion-thread", result={"summary": "旧结论", "ready_for_plan": False})
        result = {"summary": "技术证据仍缺失", "questions": [], "ready_for_plan": True,
                  "worktree_slug": "verify-evidence-scope", "confirmed_facts": [], "assumptions": [],
                  "blocking_issues": [], "technical_checks": [{"id": "B1", "status": "blocked", "finding": "契约缺失",
                  "evidence": ["原生接口已检查"], "next_action": "取得厂商关于重试的明确说明"}]}
        with mock.patch.object(server, "shared_memory_context", return_value=""), \
                mock.patch.object(server, "VERIFICATION_POLICY", "真机验证由用户执行"), \
                mock.patch.object(server, "run_codex_structured", return_value=(result, "discussion-thread")) as run:
            server.continue_discussion_job(task_id, {}, "请先核实技术阻塞")
        current = server.get_task_copy(task_id)
        self.assertFalse(current["discussion"]["result"]["ready_for_plan"])
        self.assertEqual(current["discussion"]["result"]["technical_checks"], result["technical_checks"])
        prompt = run.call_args.args[2][-1]
        self.assertIn("真机验证由用户执行", prompt)
        self.assertIn("先实际完成本阶段工具可执行的只读核实", prompt)
        self.assertIn("pending_verification", prompt)
        self.assertIn("D08", prompt)
        self.assertEqual(prompt.count(server.discussion_audience_rules()), 1)
        self.assertEqual(current["events"][-1]["kind"], "warning")

    def test_direct_execution_keeps_technical_evidence_and_pending_acceptance(self):
        with mock.patch.object(server, "REPO_ROOT", self.repo), mock.patch.object(server, "launch_job"):
            task = server.create_task({"title": "初始化状态核实", "sourceType": "paste", "sourceText": "按核实后的成功字段判断。"})
        check = {"id": "V1", "status": "pending_verification", "finding": "真实成功字段已有源码依据",
                 "evidence": ["NativeBridge.cs:33"], "next_action": "双端真机断网返回后确认补载次数每类型不超过一次"}
        with server.mutate_task(task["id"]) as live:
            live["discussion"].update(status="ready", result={"summary": "状态契约已确定", "questions": [], "ready_for_plan": True,
                                                           "blocking_issues": [], "technical_checks": [check]})
        with mock.patch.object(server, "worktree_preview", return_value="safe dry-run"):
            direct = server.prepare_direct_execution(task["id"])
        self.assertIn(check["evidence"][0], direct["plan"]["markdown"])
        self.assertIn(check["next_action"], direct["plan"]["markdown"])
        self.assertIn("V1：" + check["next_action"], direct["plan"]["result"]["acceptance"])
        self.assertEqual(server.build_agent_memory(direct)["technicalChecks"], [check])

    def blocked_plan(self):
        # Minimal reproduction of the 2026-09-17 offline task: discussion was
        # ready, then Plan analysis discovered three new implementation blockers.
        return {
            "status": "ready", "approved": False,
            "markdown": "---\nstatus: proposed\nboundary_gate: BLOCKED\n---\n# 断网处理\n| Boundary Gate | BLOCKED |\n",
            "result": {"risks": ["BLOCKING：D08 计数重置未确认", "BLOCKING：D09 Check 完成时点未确认", "BLOCKING：D10 统计契约未确认"]},
        }

    def test_legacy_blocked_plan_cannot_approve_bind_or_execute(self):
        for stage, action in (("plan", "plan/approve"), ("worktree", "worktree"), ("worktree", "worktree/select-existing"), ("execute", "execute")):
            with self.subTest(action=action):
                plan = self.blocked_plan()
                plan["approved"] = stage != "plan"
                task = {"stage": stage, "plan": plan, "discussion": {"status": "ready", "result": {"ready_for_plan": True, "questions": []}}}
                with self.assertRaisesRegex(server.WorkflowError, "Plan 仍有实施阻塞"):
                    server.ensure_flow_action_allowed(task, action)

    def test_structured_blockers_cannot_be_overridden_by_pass_in_markdown(self):
        plan = {"result": {"blocking_issues": ["D08 尚未确认"]}, "markdown": "---\nboundary_gate: PASS\n---\n"}
        self.assertEqual(workflow_gates.plan_blocking_issues(plan), ["D08 尚未确认"])

    def test_returning_blocked_plan_invalidates_old_ready_discussion(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task.update({"stage": "plan", "plan": self.blocked_plan()})
        task["discussion"].update({"status": "ready", "threadId": "discussion-thread", "result": {"ready_for_plan": True, "questions": []}})
        returned = server.return_plan_to_discussion(task_id)
        self.assertFalse(returned["discussion"]["result"]["ready_for_plan"])
        self.assertTrue(returned["discussion"]["result"]["blocking_issues"])
        for action in ("plan", "plan/direct"):
            with self.subTest(action=action), self.assertRaisesRegex(server.WorkflowError, "需求澄清尚未完成"):
                server.ensure_flow_action_allowed(returned, action)

    def test_explicit_gate_text_and_decision_table_are_legacy_blockers(self):
        for markdown in ("Boundary Gate: BLOCKED", "| BD-04 | 实现边界 | BLOCKING |", "| D08 | 待产品确认 | **BLOCKING** |"):
            with self.subTest(markdown=markdown):
                self.assertTrue(workflow_gates.plan_blocking_issues({"markdown": markdown}))

    def test_current_explicitly_closed_contract_supersedes_old_blocked_snapshot(self):
        plan = self.blocked_plan()
        final_path = self.repo / "plan.md"
        plan.update({"approved": True, "finalPath": str(final_path)})
        final_path.write_text("---\nboundary_gate: PASS\n---\nD08-D10 已按用户结论关闭。\n")
        task = {"stage": "execute", "plan": plan}
        server.ensure_flow_action_allowed(task, "execute")
        final_path.write_text("# Implementation notes\n")
        with self.assertRaisesRegex(server.WorkflowError, "Plan 仍有实施阻塞"):
            server.ensure_flow_action_allowed(task, "execute")
        final_path.write_text("---\nboundary_gate: PASS\n---\n| D08 | 待确认 | BLOCKING |\n")
        with self.assertRaisesRegex(server.WorkflowError, "D08"):
            server.ensure_flow_action_allowed(task, "execute")

    def test_current_contract_new_blocker_cannot_use_old_cached_pass(self):
        final_path = self.repo / "plan.md"
        final_path.write_text("Boundary Gate: BLOCKED\n")
        task = {"stage": "execute", "plan": {"approved": True, "finalPath": str(final_path), "markdown": "Boundary Gate: PASS"}}
        with self.assertRaisesRegex(server.WorkflowError, "Plan 仍有实施阻塞"):
            server.ensure_flow_action_allowed(task, "execute")

    def test_historical_pass_cannot_supersede_cached_blocked_contract(self):
        plan = self.blocked_plan()
        final_path = self.repo / "plan.md"
        plan.update({"approved": True, "finalPath": str(final_path)})
        task = {"stage": "execute", "plan": plan}
        for markdown in (
            "# 当前方案\n\n```text\nBoundary Gate: PASS\n```\n",
            "# 当前方案\n\n## 历史记录\nBoundary Gate: PASS\n",
        ):
            with self.subTest(markdown=markdown):
                final_path.write_text(markdown)
                with self.assertRaisesRegex(server.WorkflowError, "Plan 仍有实施阻塞"):
                    server.ensure_flow_action_allowed(task, "execute")

    def test_current_pass_with_historical_blockers_can_supersede_old_snapshot(self):
        plan = self.blocked_plan()
        final_path = self.repo / "plan.md"
        plan.update({"approved": True, "finalPath": str(final_path)})
        final_path.write_text(
            "---\nboundary_gate: PASS\n---\n# 当前方案\nD08 已依据新证据关闭。\n"
            "## 历史记录\nBoundary Gate: BLOCKED\n| D08 | 旧缺口 | BLOCKING |\n"
        )
        server.ensure_flow_action_allowed({"stage": "execute", "plan": plan}, "execute")

    def test_pass_and_zero_blockers_do_not_match_historical_marker_examples(self):
        plan = {"result": {"blocking_issues": [], "risks": ["0 BLOCKING", "若验收失败则 BLOCKED", "原 BLOCKING：D08 已关闭"]}, "markdown": "---\nboundary_gate: PASS\n---\n| Boundary Gate | PASS |\n失败信号：BLOCKED\n"}
        self.assertEqual(workflow_gates.plan_blocking_issues(plan), [])

    def test_worker_entrypoints_reject_blocked_plan_without_writing(self):
        task_id = self.seed_execution_task()
        server.TASKS[task_id]["plan"] = self.blocked_plan()
        for job in (server._worktree_job, lambda task_id: server.execution_job(task_id, ""), lambda task_id: server.quick_execution_job(task_id, "")):
            before = copy.deepcopy(server.TASKS[task_id])
            with self.subTest(job=job), self.assertRaisesRegex(server.WorkflowError, "Plan 仍有实施阻塞"):
                job(task_id)
            self.assertEqual(server.TASKS[task_id], before)

    def test_response_exposes_legacy_blockers_without_rewriting_task(self):
        task_id = self.seed_execution_task()
        server.TASKS[task_id]["plan"] = self.blocked_plan()
        task = server.get_task_copy(task_id)
        self.assertIn("D08", task["plan"]["blockingIssues"][0])
        self.assertNotIn("blockingIssues", server.TASKS[task_id]["plan"])

    def test_quick_documentation_delivery_is_explicit_and_frozen(self):
        with mock.patch.object(server, "worktree_preview", return_value="ok"), mock.patch.object(server, "launch_job") as launch:
            task = server.create_task({"title": "更新 README", "workflowMode": "quick", "sourceType": "paste", "sourceText": "更新 README 安装说明。", "deliveryKind": "documentation"})
        self.assertEqual(launch.call_args.args[:2], (task["id"], "discussion"))
        # Quick tasks defer the direct-execution plan until clarification ends;
        # the explicit delivery kind is frozen in intake at creation.
        self.assertIsNone(task["plan"]["result"])
        self.assertEqual(task["intake"]["deliveryKind"], "documentation")

    def test_invalid_delivery_kind_is_rejected_before_task_creation(self):
        with self.assertRaisesRegex(server.WorkflowError, "交付目标"):
            server.create_task({"deliveryKind": "anything"})
        self.assertFalse(server.TASKS)


class PlanMarkerParsingTests(unittest.TestCase):
    def test_fenced_examples_do_not_supply_any_current_gate(self):
        for fence in ("```", "~~~~", "````"):
            for state in ("PASS", "BLOCKED", "FAIL", "FAILED"):
                markdown = f"# Example\n{fence}markdown\nBoundary Gate: {state}\n| D08 | sample | BLOCKING |\n{fence}\n"
                with self.subTest(fence=fence, state=state):
                    self.assertFalse(workflow_gates.explicit_plan_gate(markdown, state))
                    self.assertEqual(workflow_gates.plan_blocking_issues({"markdown": markdown}), [])

    def test_fence_closing_rules_do_not_hide_a_later_current_blocker(self):
        markdown = (
            "````markdown\n```\nBoundary Gate: BLOCKED\n~~~~\n`````\n"
            "## 当前决策表\n| D08 | 尚缺必要配置 | BLOCKING |\n"
        )
        self.assertEqual(workflow_gates.plan_blocking_issues({"markdown": markdown}),
                         ["| D08 | 尚缺必要配置 | BLOCKING |"])

    def test_comments_quotes_and_indented_examples_are_not_current_contract(self):
        markdown = (
            "---\nboundary_gate: PASS\n---\n"
            "<!-- previous output\nBoundary Gate: BLOCKED\n| BD-1 | old | BLOCKING |\n-->\n"
            "> Boundary Gate: BLOCKED\n> | D02 | old | BLOCKING |\n"
            "    Boundary Gate: BLOCKED\n\t| T03 | example | BLOCKING |\n"
        )
        self.assertTrue(workflow_gates.explicit_plan_gate(markdown, "PASS"))
        self.assertEqual(workflow_gates.plan_blocking_issues({"markdown": markdown}), [])

    def test_explicit_history_sections_and_nested_subsections_are_ignored(self):
        for title in ("历史", "历史记录", "2. 历史快照（2026-10-20）", "旧版方案", "修订记录",
                      "Historical", "Historical snapshots", "Previous plan", "Revision history"):
            markdown = (
                "---\nboundary_gate: PASS\n---\n# Plan\n"
                f"## {title}\nBoundary Gate: BLOCKED\n"
                "### Decision Register\n| BD-04 | old | BLOCKING |\n"
                "#### Details\n| D08 | old | BLOCKED |\n"
                "## Acceptance\n设备验证待运行。\n"
            )
            with self.subTest(title=title):
                self.assertEqual(workflow_gates.plan_blocking_issues({"markdown": markdown}), [])

    def test_setext_history_ends_at_the_next_peer_heading(self):
        markdown = (
            "Plan\n====\nHistorical snapshots\n----\nBoundary Gate: BLOCKED\n"
            "Current decisions\n----\n| T03 | current | BLOCKING |\n"
        )
        self.assertEqual(workflow_gates.plan_blocking_issues({"markdown": markdown}),
                         ["| T03 | current | BLOCKING |"])

    def test_current_subsection_inside_history_is_still_enforced(self):
        for title in ("当前未解决阻塞", "当前实施门禁", "当前决策表", "Current Boundary Gate"):
            markdown = (
                "---\nboundary_gate: PASS\n---\n## 历史记录\nBoundary Gate: BLOCKED\n"
                f"### {title}\n| D08 | 仍缺配置 | BLOCKING |\n"
                "### 原始截图\n| D09 | old | BLOCKING |\n"
            )
            with self.subTest(title=title):
                self.assertEqual(workflow_gates.plan_blocking_issues({"markdown": markdown}),
                                 ["| D08 | 仍缺配置 | BLOCKING |"])

    def test_history_word_in_current_topic_does_not_disable_hard_gates(self):
        for title in ("历史用户兼容", "历史数据迁移", "历史问题仍未解决", "Historical user migration", "History of current data"):
            markdown = f"---\nboundary_gate: PASS\n---\n## {title}\n| D08 | 尚未确认 | BLOCKING |\n"
            with self.subTest(title=title):
                self.assertEqual(workflow_gates.plan_blocking_issues({"markdown": markdown}),
                                 ["| D08 | 尚未确认 | BLOCKING |"])

    def test_pass_never_clears_current_gate_table_or_structured_blockers(self):
        for current in ("Boundary Gate: BLOCKED", "| Boundary Gate | FAILED |",
                        "| D08 | 当前未解决 | **BLOCKING** |"):
            with self.subTest(current=current):
                markdown = "---\nboundary_gate: PASS\n---\n## 当前门禁\n" + current
                self.assertTrue(workflow_gates.plan_blocking_issues({"markdown": markdown}))
        plan = {"markdown": "Boundary Gate: PASS\n## 历史记录\nBoundary Gate: BLOCKED\n",
                "result": {"blocking_issues": ["D08 当前仍缺配置"], "risks": ["BLOCKING：D09 需要决策"]}}
        self.assertEqual(workflow_gates.plan_blocking_issues(plan),
                         ["D08 当前仍缺配置", "BLOCKING：D09 需要决策"])

    def test_frontmatter_blocked_remains_current_even_with_history_or_body_pass(self):
        markdown = "---\nboundary_gate: BLOCKED\n---\nBoundary Gate: PASS\n## 历史记录\nBoundary Gate: PASS\n"
        self.assertEqual(workflow_gates.plan_blocking_issues({"markdown": markdown}),
                         ["Plan 的 boundary_gate 尚未通过。"])


if __name__ == "__main__":
    unittest.main()
