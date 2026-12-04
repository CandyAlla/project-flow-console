from __future__ import annotations

import re
import unittest

import test_source_read_ui as helpers


@unittest.skipUnless(helpers.NODE_BIN, "Node.js required")
class WorkflowGateUiTests(unittest.TestCase):
    evaluate = helpers.SourceReadUiTests.evaluate

    @classmethod
    def setUpClass(cls):
        helpers.SourceReadUiTests.setUpClass()
        source = helpers.APP_PATH.read_text(encoding="utf-8")
        extra = []
        for name in ("renderPlan", "submitDiscussion", "directExecuteAfterDiscussion", "collectAnswers", "clearSubmittedTaskDraft", "verifyBlockers", "bindDiscussionInputs"):
            extra.append(re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", source, re.MULTILINE | re.DOTALL).group())
        cls.functions = helpers.SourceReadUiTests.functions + "\n" + "\n".join(extra) + """
let currentProjectId = "workflow-test-project";
const defaultUi = { discussionNote: "", answers: {}, customAnswers: {} };
const saveUi = () => {};
const uiStorageKey = projectId => `workflow-test:${projectId}`;
"""

    def task(self, ready=True, questions=None):
        return {
            "id": "workflow-task", "stage": "discuss", "source": {"type": "paste"},
            "plan": {"status": "idle"},
            "discussion": {"status": "ready", "result": {"ready_for_plan": ready, "questions": questions or []}},
        }

    def test_restored_discussion_only_renders_and_collects_still_unanswered_questions(self):
        options = [{"label": "按现有方式", "value": "keep"}]
        questions = [{"id": "scope", "question": "旧问题已答", "options": options},
                     {"id": "time", "question": "仍待答的问题", "options": options}]
        task = self.task(False, questions)
        task["discussion"]["generation"] = "same"
        task["directorDiscussionRecovery"] = {"restoredGeneration": "same", "pendingQuestionIds": ["time"]}
        rendered = self.evaluate("({html:renderDiscussionContent(), answers:collectAnswers(), ready:discussionReadyForPlan()})",
                                 task, "ui.answers.time='keep';")
        self.assertIn("仍待答的问题", rendered["html"])
        self.assertNotIn("旧问题已答", rendered["html"])
        self.assertEqual(rendered["answers"], {"time": "按现有方式"})
        self.assertFalse(rendered["ready"])
        task["discussion"]["generation"] = "next"
        self.assertIn("旧问题已答", self.evaluate("renderDiscussionContent()", task))

    def test_both_forward_actions_are_disabled_until_discussion_is_resolved(self):
        for task in (self.task(False), self.task(True, [{"id": "D08", "question": "待确认", "options": []}])):
            html = self.evaluate("renderDiscussionContent()", task)
            for button in ("generatePlan", "directExecute"):
                self.assertRegex(html, rf'<button[^>]*id="{button}"[^>]*disabled')
        html = self.evaluate("renderDiscussionContent()", self.task())
        self.assertNotRegex(html, r'<button[^>]*id="(?:generatePlan|directExecute)"[^>]*disabled')

    def test_stale_click_does_not_submit_a_plan_with_unresolved_questions(self):
        result = self.evaluate("(async () => { await submitDiscussion(true); return {requests, toasts}; })()", self.task(False))
        self.assertFalse(result["requests"])
        self.assertIn("先提交回答并继续讨论", result["toasts"][0][0])

    def test_blocked_plan_displays_reasons_disables_approval_and_keeps_return(self):
        task = self.task()
        task["stage"] = "plan"
        task["plan"] = {"status": "ready", "approved": False, "blockingIssues": ["D08 <未确认>"], "result": {"summary": "新发现阻塞", "blocking_issues": [], "acceptance": []}}
        html = self.evaluate("renderPlan()", task)
        self.assertIn("D08 &lt;未确认&gt;", html)
        self.assertRegex(html, r'<button[^>]*id="approvePlan"[^>]*disabled')
        self.assertNotRegex(html, r'<button[^>]*id="returnToDiscuss"[^>]*disabled')
        self.assertIn('id="verifyBlockers"', html)
        self.assertIn("继续查证", html)

    def test_unblocked_plan_can_be_approved(self):
        task = self.task()
        task["plan"] = {"status": "ready", "approved": False, "blockingIssues": [], "result": {"summary": "可实施", "delivery_kind": "documentation"}}
        html = self.evaluate("renderPlan()", task)
        self.assertIn("交付目标：仅文档", html)
        self.assertNotRegex(html, r'<button[^>]*id="approvePlan"[^>]*disabled')

    def test_technical_blockers_override_ready_flag_and_block_both_submit_paths(self):
        task = self.task()
        task["discussion"]["result"]["technical_checks"] = [{
            "id": "sdk-check", "status": "blocked", "finding": "SDK <接口> 尚未核实",
            "evidence": ["Assets/Ads.cs:12 <调用>"], "next_action": "读取 SDK 文档 <只读>",
        }]
        html = self.evaluate("renderDiscussionContent()", task)
        self.assertIn("否，仍有信息需要查清", html)
        self.assertNotIn("<strong>是，可以开始写方案</strong>", html)
        self.assertIn("SDK &lt;接口&gt; 尚未核实", html)
        self.assertIn("Assets/Ads.cs:12 &lt;调用&gt;", html)
        self.assertIn("读取 SDK 文档 &lt;只读&gt;", html)
        self.assertIn('id="verifyBlockers"', html)
        for button in ("generatePlan", "directExecute"):
            self.assertRegex(html, rf'<button[^>]*id="{button}"[^>]*disabled')
        result = self.evaluate("(async () => { await submitDiscussion(true); await directExecuteAfterDiscussion(); return {requests, toasts}; })()", task)
        self.assertFalse(result["requests"])
        self.assertEqual(len(result["toasts"]), 2)

    def test_verified_and_pending_verification_checks_do_not_block_planning(self):
        task = self.task()
        task["discussion"]["result"]["technical_checks"] = [
            {"id": "sdk", "status": "verified", "finding": "现有接口已确认", "evidence": ["SDK 源码"], "next_action": "实现调用"},
            {"id": "device", "status": "pending_verification", "finding": "实现后验证后台切回", "evidence": [], "next_action": "真机验收"},
        ]
        html = self.evaluate("renderDiscussionContent()", task)
        self.assertIn("<strong>是，可以开始写方案</strong>", html)
        self.assertIn("✓ 已确认", html)
        self.assertIn("⏳ 做完后再验", html)
        self.assertIn("真机验收", html)
        self.assertNotIn('id="verifyBlockers"', html)
        self.assertNotRegex(html, r'<button[^>]*id="(?:generatePlan|directExecute)"[^>]*disabled')

    def test_explicit_discussion_blockers_render_with_verification_action(self):
        task = self.task()
        task["discussion"]["result"]["blocking_issues"] = ["缺少 <回调> 证据"]
        html = self.evaluate("renderDiscussionContent()", task)
        self.assertIn("缺少 &lt;回调&gt; 证据", html)
        self.assertIn('id="verifyBlockers"', html)
        self.assertNotIn("<strong>是，可以开始写方案</strong>", html)

    def test_empty_discussion_messages_do_not_invent_a_user_answer(self):
        for messages in ([], [{}, {"note": "", "answers": {}}, {"note": "  ", "answers": {"q1": " "}}, None]):
            with self.subTest(messages=messages):
                task = self.task()
                task["discussion"]["messages"] = messages
                html = self.evaluate("renderDiscussionContent()", task)
                self.assertNotIn("已提交回答", html)
                self.assertNotIn('class="message user"', html)
                self.assertIn("可在下方补充说明", html)
                self.assertNotIn("等待你的回答", html)

    def test_discussion_shows_both_note_and_answers_and_preserves_legacy_messages(self):
        task = self.task()
        task["discussion"]["messages"] = [
            {"role": "user", "note": "最新 <补充>", "answers": {"q1": "跳过 <未配置>", "q2": "保留已配置"}},
            {"note": "历史补充"},
            {"answers": {"old": "历史答案"}},
            {"note": "", "answers": {}},
        ]
        result = self.evaluate("(() => { const before = JSON.stringify(task); const html = renderDiscussionContent(); return {html, unchanged: before === JSON.stringify(task)}; })()", task)
        html = result["html"]
        for text in ("最新 &lt;补充&gt;", "跳过 &lt;未配置&gt;", "保留已配置", "历史补充", "历史答案"):
            self.assertIn(text, html)
        self.assertEqual(html.count('class="message user"'), 3)
        self.assertNotIn("已提交回答", html)
        self.assertTrue(result["unchanged"])
        history = self.evaluate("previousDiscussionDetails()", task)
        self.assertIn("最新 &lt;补充&gt;", history)
        self.assertIn("跳过 &lt;未配置&gt;", history)
        self.assertIn("历史答案", history)

    def test_same_current_technical_id_has_one_compact_red_item_and_full_evidence(self):
        task = self.task()
        detail = "当前工作区缺少已批准范围内的必要接口。" * 24
        task["discussion"]["result"].update({
            "blocking_issues": ["floor_amount_source: 旧一轮长结论", "BLOCKED：floor_amount_source：另一次重复长结论", "floor_amount_source"],
            "technical_checks": [{"id": "floor_amount_source", "status": "blocked", "finding": detail,
                                  "evidence": ["Assets/Ads.cs:22 <实际来源>"], "next_action": "核对当前分支 <只读>"}],
        })
        result = self.evaluate("(() => { const before = JSON.stringify(task); const html = renderDiscussionContent(); return {html, unchanged: before === JSON.stringify(task), ready: discussionReadyForPlan()}; })()", task)
        html = result["html"]
        red = re.search(r'<div class="callout danger"><p>(.*?)</p></div>', html, re.DOTALL).group(1)
        self.assertEqual(red.count("<li>"), 1)
        self.assertNotIn("floor_amount_source", red)
        self.assertIn("当前工作区缺少已批准范围内的必要接口", red)
        self.assertIn("核对当前分支 &lt;只读&gt;", red)
        self.assertNotIn("重复长结论", red)
        self.assertNotIn(detail, red)
        self.assertEqual(html.count(detail), 1)
        self.assertIn("Assets/Ads.cs:22 &lt;实际来源&gt;", html)
        self.assertIn("核对当前分支 &lt;只读&gt;", html)
        self.assertTrue(result["unchanged"])
        self.assertFalse(result["ready"])
        for button in ("generatePlan", "directExecute"):
            self.assertRegex(html, rf'<button[^>]*id="{button}"[^>]*disabled')

    def test_compact_display_never_merges_unknown_similar_or_verified_ids(self):
        task = self.task()
        task["discussion"]["result"].update({
            "blocking_issues": ["sdk: SDK 尚缺调用", "sdk_extra: 另一个真实阻塞", "未带 ID 的同类问题", "device: 原设备失败仍待核实"],
            "technical_checks": [
                {"id": "sdk", "status": "blocked", "finding": "SDK 尚缺调用", "evidence": ["代码位置"]},
                {"id": "device", "status": "verified", "finding": "历史设备已验证", "evidence": ["旧设备结果"]},
            ],
        })
        html = self.evaluate("renderDiscussionContent()", task)
        red = re.search(r'<div class="callout danger"><p>(.*?)</p></div>', html, re.DOTALL).group(1)
        self.assertEqual(red.count("<li>"), 4)
        for text in ("sdk_extra: 另一个真实阻塞", "未带 ID 的同类问题", "device: 原设备失败仍待核实"):
            self.assertIn(text, red)
        self.assertFalse(self.evaluate("discussionReadyForPlan()", task))

    def test_technical_only_blockers_use_preimplementation_heading_without_product_questions(self):
        task = self.task()
        task["discussion"]["result"].update({
            "blocking_issues": [],
            "technical_checks": [{"id": "down_config", "status": "blocked", "finding": "当前分支接口待核对"}],
        })
        html = self.evaluate("renderDiscussionContent()", task)
        self.assertIn("<h3>还需要查清的事</h3>", html)
        self.assertNotIn("Ask-first", html)
        self.assertNotIn("高返工问题", html)
        self.assertNotIn("等待你的回答", html)
        self.assertNotIn("down_config", html)
        self.assertIn("当前分支接口待核对", html)
        self.assertIn('id="verifyBlockers"', html)
        self.assertFalse(self.evaluate("discussionReadyForPlan()", task))

    def test_actual_product_questions_use_plain_heading(self):
        task = self.task(False, [{"id": "q1", "question": "是否包含旧用户", "reason": "确认覆盖范围", "options": []}])
        html = self.evaluate("renderDiscussionContent()", task)
        self.assertIn("<h3>需要你确认 1 件事</h3>", html)
        self.assertIn("是否包含旧用户", html)
        self.assertIn("等待你的回答", html)
        self.assertNotIn("已提交回答", html)

    def test_plan_verification_returns_to_discussion_before_read_only_request(self):
        task = self.task()
        task["stage"] = "plan"
        task["plan"] = {"status": "ready", "approved": False, "blockingIssues": ["SDK 回调待核实"]}
        setup = """
post = async (url, payload) => {
  requests.push({url, payload, currentStage: task.stage});
  if (url.endsWith("/plan/return-discussion")) return {task: {...task, stage: "discuss"}};
  return {task: {...task, activeJob: "discussion"}};
};
"""
        result = self.evaluate("verifyBlockers().then(() => ({requests, task, toasts}))", task, setup)
        self.assertEqual([item["url"] for item in result["requests"]], [
            "/api/tasks/workflow-task/plan/return-discussion", "/api/tasks/workflow-task/discussion",
        ])
        self.assertEqual(result["requests"][1]["currentStage"], "discuss")
        payload = result["requests"][1]["payload"]
        self.assertEqual(payload["answers"], {})
        self.assertEqual(payload["userNote"], "")
        self.assertTrue(payload["recheckBlockers"])
        for phrase in ("先完成", "只读证据核实", "SDK 回调待核实", "实现后", "真机验收", "明确缺少什么", "不要反复生成", "不要改产品范围", "自动批准 Plan"):
            self.assertIn(phrase, payload["note"])
        self.assertEqual(result["task"]["activeJob"], "discussion")

    def product_question(self):
        return {
            "id": "timer", "question": "看完广告回来，计时应该怎样？", "reason": "原有问题原因",
            "context": "玩家回来后，计时有时继续、有时清零 <背景>",
            "recommended_reason": "与其他奖励一致 <推荐原因>",
            "default_if_unsure": "拿不准先清零，之后可以改。",
            "options": [
                {"value": "reset", "label": "清零重新计时", "recommended": True, "outcome": "玩家多出一次完整操作时间 <结果>"},
                {"value": "continue", "label": "接着走", "recommended": False, "outcome": "玩家回来时时间可能所剩无几"},
            ],
        }

    def test_new_fields_order_status_and_collapsed_evidence(self):
        task = self.task(False, [self.product_question()])
        task["discussion"]["result"].update({
            "summary": "希望统一广告返回后的计时体验。还需确定计时方式。请选一种。",
            "confirmed_facts": ["玩家看完广告可以继续游戏"],
            "blocking_issues": ["timer-check: 旧缺口", "BLOCKED：timer-check：重复缺口"],
            "technical_checks": [{"id": "timer-check", "status": "blocked", "title": "广告返回后的计时",
                                  "plain_finding": "还不知道游戏何时回到前台 <结论>",
                                  "finding": "TimerOwner.cs:42 尚无恢复记录", "evidence": ["<源码位置>"],
                                  "next_action": "补充一次返回游戏的记录"}],
        })
        rendered = self.evaluate("(() => { const before = JSON.stringify(task); const html = renderDiscussionContent(); return {html, unchanged: before === JSON.stringify(task)}; })()", task)
        html = rendered["html"]
        positions = [html.index(text) for text in ("discussion-status", "discussion-questions", "discussion-blockers", "继续补充和讨论", "discussion-actions", "discussion-facts", "discussion-technical")]
        self.assertEqual(positions, sorted(positions))
        for text in ("第 1 / 共 1 题", "玩家回来后，计时有时继续、有时清零 &lt;背景&gt;",
                     "玩家多出一次完整操作时间 &lt;结果&gt;", "与其他奖励一致 &lt;推荐原因&gt;",
                     "拿不准先清零，之后可以改。", "不确定，按推荐走", "需要你回答 1 个问题", "我还要再查 1 项",
                     "广告返回后的计时", "⚠ 需先查清", "查看依据", "&lt;源码位置&gt;"):
            self.assertIn(text, html)
        self.assertLess(html.index("&lt;背景&gt;"), html.index("看完广告回来"))
        self.assertNotIn("原有问题原因", html)
        self.assertNotIn("<背景>", html)
        self.assertNotIn("<details open", html)
        self.assertRegex(html, r'<details><summary>查看依据</summary><p>TimerOwner.cs:42')
        red = re.search(r'<div class="callout danger"><p>(.*?)</p></div>', html, re.DOTALL).group(1)
        self.assertIn("还不知道游戏何时回到前台 &lt;结论&gt;；下一步：补充一次返回游戏的记录", red)
        self.assertNotIn("timer-check", red)
        self.assertTrue(rendered["unchanged"])

    def test_old_questions_and_empty_display_fields_keep_legacy_content(self):
        for empty_fields in (False, True):
            question = self.product_question()
            for field in ("context", "recommended_reason", "default_if_unsure"):
                if empty_fields:
                    question[field] = ""
                else:
                    del question[field]
            for option in question["options"]:
                option.pop("outcome")
                if empty_fields:
                    option["outcome"] = ""
            task = self.task(False, [question])
            task["discussion"]["result"]["technical_checks"] = [{
                "id": "internal_identifier", "status": "verified", "finding": "已确认返回游戏后可以重新计时。完整历史细节。",
                "evidence": ["历史依据"], "title": "", "plain_finding": "",
            }]
            with self.subTest(empty_fields=empty_fields):
                html = self.evaluate("renderDiscussionContent()", task)
                for text in ("原有问题原因", "清零重新计时", "接着走", "完整历史细节", "历史依据"):
                    self.assertIn(text, html)
                self.assertIn("<h4>已确认返回游戏后可以重新计时 · ✓ 已确认</h4>", html)
                self.assertNotIn("internal_identifier", html)
                self.assertNotIn("undefined", html)

    def test_no_recommendation_has_no_shortcut_and_never_preselects(self):
        question = self.product_question()
        html = self.evaluate("renderDiscussionContent()", self.task(False, [question]))
        self.assertNotRegex(html, r'<input[^>]* checked')
        for option in question["options"]:
            option["recommended"] = False
        html = self.evaluate("renderDiscussionContent()", self.task(False, [question]))
        self.assertNotIn("data-use-recommended", html)

    def test_question_reason_is_never_presented_as_recommendation_reason(self):
        for reason in (None, "", "  "):
            question = self.product_question()
            question.pop("context")
            if reason is None:
                question.pop("recommended_reason")
            else:
                question["recommended_reason"] = reason
            with self.subTest(recommended_reason=reason):
                html = self.evaluate("renderDiscussionContent()", self.task(False, [question]))
                self.assertIn('<p class="question-help">原有问题原因</p>', html)
                self.assertEqual(re.findall(r'<span class="recommended">(.*?)</span>', html), ["推荐"])
        question = self.product_question()
        html = self.evaluate("renderDiscussionContent()", self.task(False, [question]))
        self.assertEqual(re.findall(r'<span class="recommended">(.*?)</span>', html), ["推荐：与其他奖励一致 &lt;推荐原因&gt;"])

    def test_assumptions_are_visible_without_becoming_confirmed_facts_or_gate_decisions(self):
        task = self.task()
        task["discussion"]["result"].update({
            "assumptions": ["先按新用户显示提示 <可否决>", "不改变老用户当前体验"],
            "confirmed_facts": ["当前已有提示界面"],
        })
        rendered = self.evaluate("(() => { const before = JSON.stringify(task); const html = renderDiscussionContent(); return {html, unchanged: before === JSON.stringify(task), ready: discussionReadyForPlan()}; })()", task)
        html = rendered["html"]
        panel = re.search(r'<section class="section discussion-assumptions">(.*?)</section>', html, re.S).group(1)
        self.assertIn("我先按这些假设往下走", panel)
        self.assertIn("先按新用户显示提示 &lt;可否决&gt;", panel)
        self.assertIn("不改变老用户当前体验", panel)
        self.assertIn("这些还不是已确认的事实", panel)
        self.assertNotIn("<details", panel)
        self.assertLess(html.index("discussion-assumptions"), html.index("discussion-facts"))
        self.assertTrue(rendered["unchanged"])
        self.assertTrue(rendered["ready"])
        self.assertNotRegex(html, r'<button[^>]*id="(?:generatePlan|directExecute)"[^>]*disabled')
        for assumptions in (None, []):
            if assumptions is None:
                task["discussion"]["result"].pop("assumptions", None)
            else:
                task["discussion"]["result"]["assumptions"] = assumptions
            self.assertNotIn("discussion-assumptions", self.evaluate("renderDiscussionContent()", task))

    def test_user_questions_and_assistant_checks_have_separate_counts(self):
        task = self.task()
        task["discussion"]["result"].update({
            "blocking_issues": ["callback: 旧缺口", "callback：重复缺口", "缺少一个未编号材料"],
            "technical_checks": [{"id": "callback", "status": "blocked", "plain_finding": "还需要确认广告返回时机", "finding": "待查"}],
        })
        html = self.evaluate("renderDiscussionContent()", task)
        self.assertIn("需要你回答 0 个问题", html)
        self.assertIn("我还要再查 2 项", html)
        self.assertNotIn("需要你做几件事", html)
        self.assertIn("继续查证", html)
        self.assertFalse(self.evaluate("discussionReadyForPlan()", task))

    def test_answer_submission_and_history_use_label_not_option_identifier(self):
        question = self.product_question()
        question["options"][0]["value"] = "reset_timer"
        task = self.task(False, [question])
        setup = '''
ui.answers.timer = "reset_timer";
post = async (url, payload) => {
  requests.push({url, payload});
  task.discussion.messages = [{role: "user", answers: payload.answers, note: payload.note}];
  task.discussion.result.questions = [];
  return {task};
};
'''
        result = self.evaluate("submitDiscussion(false).then(() => ({requests, html: renderDiscussionContent(), history: previousDiscussionDetails()}))", task, setup)
        self.assertEqual(result["requests"][0]["url"], "/api/tasks/workflow-task/discussion")
        self.assertEqual(result["requests"][0]["payload"]["answers"], {"timer": "清零重新计时"})
        for html in (result["html"], result["history"]):
            self.assertIn("清零重新计时", html)
            self.assertNotIn("reset_timer", html)

    def test_stale_or_unreadable_option_never_submits_a_raw_identifier(self):
        for selected, label in (("old_timer_value", "清零重新计时"), ("reset", ""), ("reset", "  "), ("reset", None)):
            question = self.product_question()
            question["options"][0]["label"] = label
            task = self.task(False, [question])
            with self.subTest(selected=selected, label=label):
                result = self.evaluate("submitDiscussion(false).catch(error => error.message).then(error => ({error, requests}))", task, f'ui.answers.timer = "{selected}";')
                self.assertEqual(result["requests"], [])
                self.assertIn("重新选择或写下你的想法", result["error"])

    def test_recommended_button_uses_normal_selection_without_submission_or_draft_loss(self):
        task = self.task(False, [self.product_question()])
        setup = r'''
const handlers = new Map();
const wrap = {hidden: false};
const makeInput = value => ({value, checked: false, dataset: {questionId: "timer"},
  addEventListener: (name, handler) => handlers.set(value + name, handler),
  click() { inputs.forEach(input => {input.checked = input === this;}); handlers.get(value + "change")(); }
});
const inputs = [makeInput("reset"), makeInput("continue"), makeInput("__custom__")];
const button = {dataset: {useRecommended: "timer"}, addEventListener: (name, handler) => handlers.set("shortcut", handler)};
document.querySelectorAll = selector => selector === "[data-question-id]" ? inputs : selector === "[data-use-recommended]" ? [button] : [];
document.querySelector = () => wrap;
const CSS = {escape: value => value};
ui.answers = {timer: "__custom__", other: "keep"};
ui.customAnswers = {timer: "先保留我的补充"};
ui.discussionNote = "不要丢失补充说明";
bindDiscussionInputs();
'''
        result = self.evaluate('''(() => {
handlers.get("shortcut")();
const recommendedAnswers = collectAnswers();
const selected = inputs.find(input => input.checked).value;
const hiddenAfterShortcut = wrap.hidden;
inputs[1].click();
const changedAnswers = collectAnswers();
inputs[2].click();
return {recommendedAnswers, selected, hiddenAfterShortcut, changedAnswers, customAnswers: collectAnswers(), ui, requests, ready: discussionReadyForPlan(), visibleCustom: !wrap.hidden};
})()''', task, setup)
        self.assertEqual(result["recommendedAnswers"], {"timer": "清零重新计时"})
        self.assertEqual(result["selected"], "reset")
        self.assertTrue(result["hiddenAfterShortcut"])
        self.assertEqual(result["changedAnswers"], {"timer": "接着走"})
        self.assertEqual(result["customAnswers"], {"timer": "先保留我的补充"})
        self.assertEqual(result["ui"]["discussionNote"], "不要丢失补充说明")
        self.assertEqual(result["ui"]["answers"]["other"], "keep")
        self.assertTrue(result["visibleCustom"])
        self.assertEqual(result["requests"], [])
        self.assertFalse(result["ready"])
        source = helpers.APP_PATH.read_text(encoding="utf-8")
        attach = re.search(r"^  function attachHandlers\([^\n]*\) \{.*?^  \}", source, re.M | re.S).group()
        self.assertIn("bindDiscussionInputs();", attach)
        for locked in ("busy = true;", 'task.activeJob = "discussion";'):
            with self.subTest(locked=locked):
                result = self.evaluate('(() => { handlers.get("shortcut")(); return {answer: ui.answers.timer, html: renderDiscussionContent()}; })()', task, setup + locked)
                self.assertEqual(result["answer"], "__custom__")
                self.assertRegex(result["html"], r'<button[^>]*data-use-recommended="timer"[^>]*disabled')

    def test_three_statuses_use_same_existing_gate_decision(self):
        for task, expected in ((self.task(), "是，可以开始写方案"), (self.task(False), "还需确认")):
            self.assertIn(expected, self.evaluate("renderDiscussionContent()", task))
        task = self.task(True)
        task["discussion"]["result"]["blocking_issues"] = ["缺少必要材料"]
        self.assertIn("否，仍有信息需要查清", self.evaluate("renderDiscussionContent()", task))

    def test_discussion_progress_explains_the_work_in_plain_language(self):
        task = self.task()
        task["discussion"]["status"] = "running"
        html = self.evaluate("renderDiscussionContent()", task)
        self.assertIn("正在阅读需求和项目，整理要向你确认的问题", html)
        self.assertNotIn("discussion-only / ask-first", html)

    def test_discussion_verification_does_not_return_or_generate_plan(self):
        task = self.task()
        task["discussion"]["result"]["technical_checks"] = [{"id": "sdk", "status": "blocked", "finding": "接口待确认"}]
        result = self.evaluate("verifyBlockers().then(() => requests)", task)
        self.assertEqual([request["url"] for request in result], ["/api/tasks/workflow-task/discussion"])
        self.assertIn("接口待确认", result[0]["payload"]["note"])

    def test_conditional_scope_and_final_configuration_require_a_submitted_choice(self):
        condition = {"scope": "只开发队列，缺少的档位不发请求。", "final_check": "补齐36个真实ID后逐档核验57档。"}
        option = {"label": "先做队列", "value": "partial", "recommended": True, "conditional_delivery": condition}
        task = self.task(False, [{"id": "delivery", "question": "等待配置还是先开发队列？", "options": [option]}])
        task["discussion"]["result"]["technical_checks"] = [{"id": "sdk", "status": "blocked", "finding": "核实队列上限"}]
        html = self.evaluate("renderDiscussionContent()", task)
        self.assertIn(condition["scope"], html)
        self.assertIn(condition["final_check"], html)
        self.assertNotRegex(html, r'<input[^>]*type="radio"[^>]*checked')
        pending = self.evaluate("verifyBlockers().then(() => requests[0].payload.answers)", task)
        self.assertEqual(pending, {})
        submitted = self.evaluate("collectAnswers()", task, "ui.answers.delivery='partial';")
        self.assertIn(condition["scope"], submitted["delivery"])
        self.assertIn(condition["final_check"], submitted["delivery"])
        task["discussion"]["questionPublication"] = "updated-terms"
        previous = self.evaluate("({visible: renderDiscussionContent(), answers: collectAnswers({partial: true})})",
                                 task, "ui.answers.delivery='partial'; ui.answerPublication='original-terms';")
        self.assertNotRegex(previous["visible"], r'<input[^>]*type="radio"[^>]*checked')
        self.assertEqual(previous["answers"], {})

    def test_verification_stops_if_returned_task_is_busy(self):
        task = self.task()
        task["stage"] = "plan"
        task["plan"] = {"status": "ready", "approved": False, "blockingIssues": ["待核实"]}
        setup = """
post = async (url, payload) => {
  requests.push({url, payload});
  return {task: {...task, stage: "discuss", activeJob: "discussion"}};
};
"""
        result = self.evaluate("verifyBlockers().catch(error => error.message).then(error => ({requests, error}))", task, setup)
        self.assertEqual(len(result["requests"]), 1)
        self.assertIn("任务状态已变化", result["error"])

    def test_verification_and_plan_actions_ignore_busy_or_active_tasks(self):
        for setup in ("busy = true;", 'task.activeJob = "ask";'):
            with self.subTest(setup=setup):
                task = self.task()
                task["discussion"]["result"]["blocking_issues"] = ["待核实"]
                result = self.evaluate("(async () => { await verifyBlockers(); await submitDiscussion(true); await directExecuteAfterDiscussion(); return {requests, html: renderDiscussionContent()}; })()", task, setup)
                self.assertEqual(result["requests"], [])
                self.assertRegex(result["html"], r'<button[^>]*id="verifyBlockers"[^>]*disabled')

    def test_legacy_discussion_inherits_plan_blockers_until_new_schema_closes_them(self):
        for missing in ("blocking_issues", "technical_checks"):
            with self.subTest(missing=missing):
                task = self.task()
                task["plan"] = {"status": "ready", "blockingIssues": ["B1 SDK 必须先核实"], "result": {"blocking_issues": []}}
                task["discussion"]["result"].update(blocking_issues=[], technical_checks=[])
                del task["discussion"]["result"][missing]
                result = self.evaluate("(async () => { await submitDiscussion(true); await directExecuteAfterDiscussion(); return {requests, html: renderDiscussionContent()}; })()", task)
                self.assertEqual(result["requests"], [])
                self.assertIn("B1 SDK 必须先核实", result["html"])
                self.assertIn('id="verifyBlockers"', result["html"])
                self.assertNotIn("<strong>是，可以开始写方案</strong>", result["html"])
                verified = self.evaluate("verifyBlockers().then(() => requests)", task)
                self.assertIn("B1 SDK 必须先核实", verified[0]["payload"]["note"])
                task["discussion"]["result"].update(blocking_issues=[], technical_checks=[])
                html = self.evaluate("renderDiscussionContent()", task)
                self.assertIn("<strong>是，可以开始写方案</strong>", html)
                self.assertNotIn("B1 SDK 必须先核实", html)
                self.assertNotIn('id="verifyBlockers"', html)


if __name__ == "__main__":
    unittest.main()
