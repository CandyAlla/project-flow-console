import copy
import unittest

import discussion_handoffs as timing


class DiscussionHandoffTests(unittest.TestCase):
    def setUp(self):
        self.context = {"head": "abc", "changesDigest": "candidate"}
        self.report = {
            "questions": [{"id": "q1", "question": "哪些关卡生效？"}],
            "technical_checks": [{"id": "save", "title": "保存入口", "status": "blocked"}],
        }
        self.task = {"id": "t", "discussion": {"result": self.report, "codeContext": self.context}}

    def conditional_question(self):
        return {"id": "material", "question": "本轮怎样开工？",
                "evidence_review": {"technical_check_ids": ["config"]},
                "options": [{"value": "partial", "label": "先做队列",
                             "conditional_delivery": {"scope": "仅队列", "final_check": "57档逐项核对"}}]}

    def test_conditional_answers_bind_the_published_option_and_both_terms(self):
        question = self.conditional_question()
        discussion = {"questionPublication": "current", "result": {"questions": [question]}}
        answer = {"material": "先做队列（先做范围：仅队列；最终复验：57档逐项核对）"}
        choice = {"material": "partial"}
        timing.validate_answers(discussion, answer, "current", choice)
        for token, options, value in [(None, choice, answer), ("old", choice, answer), ("current", None, answer),
                                      ("current", choice, {"material": "先做队列"}),
                                      ("current", {"material": "__custom__"}, {"material": "先做队列"})]:
            with self.subTest(token=token, options=options, value=value), self.assertRaises(ValueError):
                timing.validate_answers(discussion, value, token, options)
        question["options"][0]["conditional_delivery"]["scope"] = "仅查配置"
        with self.assertRaises(ValueError):
            timing.validate_answers(discussion, answer, "current", choice)
        question["options"].append(copy.deepcopy(question["options"][0]))
        with self.assertRaises(ValueError):
            timing.validate_answers(discussion, answer, "current", choice)

    def test_no_answer_followup_cannot_approve_partial_work_by_omitting_the_question(self):
        q = self.conditional_question()
        old_check = {"id": "config", "status": "blocked", "followup_owner": "external_input", "evidence": ["57档缺36个ID"]}
        discussion = {"questionPublication": "current", "result": {"questions": [q], "technical_checks": [old_check]}}
        proposed = {"questions": [], "technical_checks": [], "ready_for_plan": True}
        for answers in ([], [{"role": "user", "questionPublication": "old", "answers": {"material": "先做队列"}}]):
            discussion["messages"] = answers
            self.assertEqual(timing.preserve_conditional_choices(discussion, proposed)["questions"], [q])
        final = {**proposed, "technical_checks": [{**old_check, "status": "verified", "evidence": ["定稿逐行匹配全部57档"]}]}
        self.assertEqual(timing.preserve_conditional_choices(discussion, final)["questions"], [])
        discussion["messages"] = [{"role": "user", "questionPublication": "current", "answers": {"material": "先做队列，定稿后复验"}}]
        self.assertEqual(timing.preserve_conditional_choices(discussion, proposed)["questions"], [])
        discussion["messages"][0]["conditionalTerms"] = timing.conditional_terms(discussion)
        discussion["questionPublication"] = "next"
        self.assertEqual(timing.answered_ids(discussion, ["material"]), {"material"})
        self.assertEqual(timing.preserve_conditional_choices(discussion, proposed)["questions"], [])
        q["options"][0]["conditional_delivery"]["scope"] = "仅准备配置"
        self.assertFalse(timing.answered_ids(discussion, ["material"]))
        self.assertEqual(timing.preserve_conditional_choices(discussion, proposed)["questions"], [q])

    def test_duplicate_or_missing_check_id_cannot_hide_a_local_lookup_behind_external_material(self):
        local = {"id": "TC1", "status": "blocked", "followup_owner": "available_lookup",
                 "finding": "核对分组", "next_action": "检查选择分支", "evidence": ["尚未读到分支"]}
        external = {**local, "followup_owner": "external_input", "next_action": "等待正式素材"}
        for identity in ("TC1", ""):
            result = {"technical_checks": [{**local, "id": identity}, {**external, "id": identity}]}
            scope = timing.remaining_lookups(result, ["TC1：等待正式素材"])
            self.assertIn("检查选择分支", scope)

    def test_answer_arrival_is_independent_of_queue_and_unrelated_followup(self):
        timing.published(self.task, self.context, "detected")
        q, tech = self.task["execution"]["blockerHandoffs"]
        self.assertEqual((q["detectedAt"], q["dispatchedAt"], tech["dispatchedAt"]), ("detected", "detected", None))
        publication = self.task["discussion"]["questionPublication"]
        timing.answers_received(self.task, {"q1": "早先表单的答案"}, "stale", "old-publication", "old")
        timing.answers_received(self.task, {"q1": "  ", "q2": "另外一个问题"}, "blank", publication, "blank")
        self.assertIsNone(q["evidenceReadyAt"])
        timing.answers_received(self.task, {"q1": "第五关"}, "received", publication, "first")
        self.assertEqual(q["evidenceReadyAt"], "received")
        self.assertIsNone(q["resumedAt"])
        timing.continued(self.task, self.context, {}, "unrelated")
        self.assertIsNone(q["resumedAt"])
        timing.continued(self.task, {**self.context, "changesDigest": "new"}, {"q1": "第五关"}, "changed", "first")
        self.assertIsNone(q["resumedAt"])
        timing.answers_received(self.task, {"q1": "第六关"}, "replaced", publication, "second")
        timing.continued(self.task, self.context, {"q1": "第五关"}, "superseded", "first")
        self.assertIsNone(q["resumedAt"])
        timing.continued(self.task, self.context, {"q1": "第六关"}, "consumed", "second")
        self.assertEqual(q["evidenceReadyAt"], "replaced")
        self.assertEqual(q["resumedAt"], "consumed")

    def test_returned_technical_check_needs_matching_evidence_and_a_real_continuation(self):
        timing.published(self.task, self.context, "published")
        row = self.task["execution"]["blockerHandoffs"][1]
        run = timing.continued(self.task, self.context, {}, "assigned")
        self.report["technical_checks"][0].update(status="verified", evidence=[" "])
        timing.published(self.task, self.context, "no-evidence", run)
        self.assertIsNone(row["evidenceReadyAt"])
        self.report["technical_checks"][0]["evidence"] = ["A.cs:12"]
        timing.published(self.task, self.context, "returned", run)
        self.assertEqual(row["evidenceReadyAt"], "returned")
        self.assertIsNone(row["resumedAt"])
        timing.resumed(self.task, {"head": "other"}, "plan", "wrong")
        self.assertIsNone(row["resumedAt"])
        timing.resumed(self.task, self.context, "plan", "began")
        self.assertEqual((row["dispatchedAt"], row["resumedAt"], row["resumePhase"]), ("assigned", "began", "plan"))

    def test_free_text_uses_exact_content_and_plan_version(self):
        self.report["blocking_issues"] = ["save：确认保存入口", "遗漏的业务要求"]
        timing.published(self.task, self.context, "published")
        rows = self.task["execution"]["blockerHandoffs"]
        self.assertEqual([r["checkId"] for r in rows], ["q1", "save", "澄清阻塞"])
        run = timing.continued(self.task, self.context, {}, "assigned")
        self.report["blocking_issues"] = []
        timing.published(self.task, self.context, "rephrased", run)
        self.assertIsNone(rows[2]["evidenceReadyAt"])
        self.task["plan"] = {"markdown": "original"}
        timing.plan_gaps(self.task, self.context, ["缺少设备信息"], "detected")
        timing.plan_gaps(self.task, self.context, ["缺少设备信息"], "sent", "one")
        self.task["plan"]["markdown"] = "revision two"
        timing.plan_gaps(self.task, self.context, ["缺少设备信息"], "new")
        self.assertEqual([(r["detectedAt"], r["dispatchedAt"]) for r in rows[-2:]], [("detected", "sent"), ("new", None)])
