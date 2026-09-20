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
        for name in ("renderPlan", "submitDiscussion", "directExecuteAfterDiscussion"):
            extra.append(re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", source, re.MULTILINE | re.DOTALL).group())
        cls.functions = helpers.SourceReadUiTests.functions + "\n" + "\n".join(extra)

    def task(self, ready=True, questions=None):
        return {
            "id": "workflow-task", "stage": "discuss", "source": {"type": "paste"},
            "plan": {"status": "idle"},
            "discussion": {"status": "ready", "result": {"ready_for_plan": ready, "questions": questions or []}},
        }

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

    def test_unblocked_plan_can_be_approved(self):
        task = self.task()
        task["plan"] = {"status": "ready", "approved": False, "blockingIssues": [], "result": {"summary": "可实施", "delivery_kind": "documentation"}}
        html = self.evaluate("renderPlan()", task)
        self.assertIn("交付目标：仅文档", html)
        self.assertNotRegex(html, r'<button[^>]*id="approvePlan"[^>]*disabled')


if __name__ == "__main__":
    unittest.main()
