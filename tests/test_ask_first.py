"""Exercise JamBus discussion workers with an isolated checkout and scripted model I/O."""
import copy
import hashlib
import json
from pathlib import Path
import unittest
from unittest import mock

import ask_first
import director_analysis_evidence as evidence
import director_scheduler
import task_manager
import test_discussion_report_recovery_flow as flow
import test_task_manager as catalog_fixtures

server = flow.server


def question(key="platform", text="哪些平台参加实验？"):
    return {
        "id": key, "question": text, "context": "需要确认实验适用范围。",
        "reason": "选择会改变参加的人群。",
        "evidence_review": {"requirement": "正文未写实验平台。", "prior_answers": "尚未确认。",
                            "technical_check_ids": [], "no_technical_dependency": "业务范围。",
                            "remaining_lookup": ""},
        "options": [
            {"value": "both", "label": "双端", "recommended": True, "outcome": "两个平台的新玩家都可参与。",
             "conditional_delivery": None},
            {"value": "single", "label": "仅安卓", "recommended": False, "outcome": "只有安卓新玩家参与。",
             "conditional_delivery": None},
        ],
    }


class JamBusWorkerTests(unittest.TestCase):
    def setUp(self):
        flow.DiscussionReportRecoveryFlowTests.setUp(self)
        runtime = mock.patch.object(server, "RUNTIME_BASE", self.root)
        runtime.start()
        self.addCleanup(runtime.stop)

    tearDown = flow.DiscussionReportRecoveryFlowTests.tearDown
    seed_execution_task = flow.DiscussionReportRecoveryFlowTests.seed_execution_task
    original_rule = staticmethod(flow.DiscussionReportRecoveryFlowTests.original_rule)
    report = flow.DiscussionReportRecoveryFlowTests.report
    seed_discussion = flow.DiscussionReportRecoveryFlowTests.seed_discussion
    complete_report = flow.DiscussionReportRecoveryFlowTests.complete_report
    cli = flow.DiscussionReportRecoveryFlowTests.cli

    def draft(self):
        return {**self.complete_report(), "questions": [question()], "ready_for_plan": False}

    def test_first_round_checks_scope_before_publication_and_keeps_assigned_version(self):
        tid = self.seed_discussion()
        task = server.TASKS[tid]
        task["discussion"].update(result=None, threadId=None, status="idle")
        task.pop("ruleContract", None)
        task.update(directorRequirementId="R", directorGuidance={"requirementId": "R", "version": "1.0.4"})
        draft, fixed = self.draft(), self.complete_report()
        for item in (draft, fixed):
            item["plan_routing"] = {"scope": "uncertain", "scope_check_id": "", "device_cases": []}
        fixed["confirmed_facts"].append("用户已确认实验未限定平台时默认双端。")
        with mock.patch.object(server, "PROJECT_ID", "jambus"), self.cli([draft, fixed]) as calls, \
                mock.patch.object(server, "apply_semantic_worktree_slug"), \
                mock.patch.object(server, "apply_semantic_document_paths"):
            server.initial_discussion_job(tid)
        self.assertEqual(len(calls), 2)
        for command in calls:
            self.assertIn("未特别标注时默认 Android 和 iOS 双端", command[-1])
            self.assertIn("评论原帖和回复", command[-1])
            self.assertIn("不询问是否先分段开工", command[-1])
            self.assertIn('"version":"1.0.4"', command[-1])
        self.assertIn("resume", calls[1])
        self.assertIn("model-session-0", calls[1])
        self.assertIn("定向复核一次", calls[1][-1])
        self.assertEqual(task["discussion"]["result"]["questions"], [])
        self.assertNotIn("questionPublication", task["discussion"])

    def test_direct_followup_real_conflict_stays_open_and_does_not_auto_start(self):
        tid = self.seed_discussion()
        draft = self.draft()
        draft["questions"][0]["evidence_review"]["requirement"] = "标题写仅安卓，正文写仅 iOS。"
        with mock.patch.object(server, "PROJECT_ID", "jambus"), self.cli([draft, draft]) as calls, \
                mock.patch.object(server, "prepare_direct_execution") as start:
            server.direct_execution_with_clarification(tid, "核对标题与表格的冲突。")
        start.assert_not_called()
        self.assertEqual(len(calls), 2)
        self.assertIn("仅当明确标注相互冲突", calls[0][-1])
        self.assertEqual(server.TASKS[tid]["discussion"]["result"]["questions"][0]["id"], "platform")

    def test_format_repair_does_not_answer_questions_or_run_the_product_review(self):
        tid = self.seed_discussion()
        draft, fixed = self.draft(), self.complete_report()
        broken = json.dumps(draft, ensure_ascii=False) + "}"
        with mock.patch.object(server, "PROJECT_ID", "jambus"), self.cli([broken, draft, fixed]) as calls:
            server.continue_discussion_job(tid, {}, "")
        self.assertEqual(len(calls), 3)
        self.assertIn("禁止重新全面调查", calls[1][-1])
        self.assertNotIn("定向复核一次", calls[1][-1])
        self.assertIn("model-session-0", calls[2])
        self.assertIn("定向复核一次", calls[2][-1])
        self.assertFalse(server.TASKS[tid]["discussion"]["result"]["questions"])

    def test_other_projects_preserve_existing_choices_without_an_extra_model_call(self):
        tid = self.seed_discussion()
        with mock.patch.object(server, "PROJECT_ID", "other"), self.cli([self.draft()]) as calls:
            server.continue_discussion_job(tid, {}, "")
        self.assertEqual(len(calls), 1)
        self.assertNotIn("未特别标注时默认", calls[0][-1])
        self.assertIn("首轮并列", calls[0][-1])
        self.assertTrue(server.TASKS[tid]["discussion"]["result"]["questions"])

    def test_manual_binding_includes_only_current_project_and_invalidates_changed_task_input(self):
        tid = self.seed_discussion()
        task = server.TASKS[tid]
        root = task_manager.manager_root(self.root)
        root.mkdir(parents=True)
        (root / "settings.json").write_text('{"enabled":true}', encoding="utf-8")
        manager = task_manager.Manager(root)
        rows = catalog_fixtures.result([{"key": "A", "version": "1.0.4"}, {"key": "B", "version": "1.0.5"}])
        state = manager.connect_source("jambus", rows, catalog_fixtures.MAPPING, {})
        rid = next(row["id"] for row in state["requirements"] if row["version"] == "1.0.4")
        manager.bind(rid, "jambus", tid)
        with mock.patch.object(server, "PROJECT_ID", "jambus"):
            self.assertFalse(server.bound_discussion_version({**task, "directorRequirementId": "other"}))
            self.assertFalse(server.bound_discussion_version({**task, "id": "other"}))
            before = server.discussion_input_basis(task, server.planning_code_context(task))
            with self.cli([self.complete_report()]) as calls:
                server.continue_discussion_job(tid, {}, "")
            self.assertIn('"version": "1.0.4"', calls[0][-1])
            self.assertNotIn("1.0.5", calls[0][-1])
            manager.bind(rid, "jambus", "")
            self.assertFalse(server.bound_discussion_version(task))
            self.assertNotEqual(before, server.discussion_input_basis(task, server.planning_code_context(task)))


class DecisionTests(unittest.TestCase):
    def test_human_choices_are_not_filtered_by_topic(self):
        questions = [{"id": str(index), "question": text} for index, text in enumerate((
            "替代广告是否受第七关和首小时展示限制？",
            "60 秒保护生效一次还是覆盖全部机会？",
            "杀进程后是否继续使用剩余时间？",
            "次日首次胜利没库存时，下次从哪里恢复？",
        ))]
        self.assertEqual(ask_first.review_candidates({}, {"questions": questions}), {})
        questions.append(question())
        draft = {"questions": questions}
        self.assertFalse(ask_first.keeps_open_issues(draft, {"questions": []}, {"platform": "核查"}))
        self.assertTrue(ask_first.keeps_open_issues(draft, {"questions": questions[:-1]}, {"platform": "核查"}))

    def test_duplicate_answer_lookup_and_external_input_are_distinct(self):
        answer = {"id": "rule", "question": "保护是否生效一次？"}
        prior = {"messages": [{"role": "user", "answers": {"rule": "一次"}}], "result": {"questions": [answer]}}
        lookup = {"id": "lookup", "question": "何时扣减？", "evidence_review": {"remaining_lookup": "核对指定参考实现"}}
        missing = {"id": "file", "question": "等生成器还是先做？",
                   "evidence_review": {"technical_check_ids": ["generator"]},
                   "options": [{"conditional_delivery": {"scope": "先做界面"}}]}
        draft = {"questions": [answer, lookup, missing], "technical_checks": [
            {"id": "generator", "status": "blocked", "followup_owner": "external_input", "evidence": ["缺文件"],
             "next_action": "提供可读取的生成器文件。"}]}
        candidates = ask_first.review_candidates({"discussion": prior}, draft)
        self.assertEqual(set(candidates), {"rule", "lookup", "file"})
        self.assertFalse(ask_first.keeps_open_issues(draft, {}, candidates))
        self.assertTrue(ask_first.keeps_open_issues(draft, {"technical_checks": draft["technical_checks"]}, candidates))
        for ref in ("   ", " 缺文件  ", "缺  文件"):
            check = {"id": "generator", "status": "verified", "evidence": [ref]}
            self.assertFalse(ask_first.keeps_open_issues(draft, {"technical_checks": [check]}, candidates))
        draft["blocking_issues"] = ["缺少可读的生成器文件。"]
        self.assertFalse(ask_first.keeps_open_issues(draft, {"technical_checks": draft["technical_checks"]}, candidates))

    def test_material_choice_without_a_prior_blocker_cannot_disappear_without_linked_evidence(self):
        question = {"id": "source", "question": "先做界面还是等生成器？",
                    "options": [{"conditional_delivery": {"scope": "先做界面"}}]}
        draft = {"questions": [question], "ready_for_plan": False}
        hints = ask_first.review_candidates({}, draft)
        empty = {"questions": [], "ready_for_plan": True}
        self.assertFalse(ask_first.keeps_open_issues(draft, empty, hints))
        self.assertTrue(ask_first.keeps_open_issues(draft, draft, hints))
        check = {"id": "unrelated", "status": "verified", "evidence": ["引用了文件第 4 行。"]}
        self.assertFalse(ask_first.keeps_open_issues(draft, {**empty, "technical_checks": [check]}, hints))
        check["id"] = "source"
        self.assertTrue(ask_first.keeps_open_issues(draft, {**empty, "technical_checks": [check]}, hints))
        check.update(status="blocked", evidence=["下载的生成器没有读取权限。"])
        blocked = {"questions": [], "ready_for_plan": False, "technical_checks": [check]}
        self.assertFalse(ask_first.keeps_open_issues(draft, blocked, hints))
        check.update(next_action="请提供可读版本。", followup_owner="external_input")
        self.assertTrue(ask_first.keeps_open_issues(draft, blocked, hints))

    def test_version_is_scoped_by_assignment_even_without_a_conflict_decision(self):
        row = {"id": "R", "projectId": "jambus", "version": "1.0.4"}
        def guidance(**changes):
            return director_scheduler._task_guidance("R", {"R": {**row, **changes}}, {}, {"answers": {}})
        self.assertEqual(guidance(), {"requirementId": "R", "version": "1.0.4"})
        self.assertFalse(guidance(id="other"))
        self.assertFalse(guidance(version="__unassigned__"))
        self.assertFalse(guidance(projectId="other"))
        with mock.patch.object(server, "PROJECT_ID", "jambus"):
            task = {"directorRequirementId": "other", "directorGuidance": guidance()}
            self.assertFalse(server.director_guidance_prompt(task, "discussion"))

    def test_version_evidence_needs_matching_source_commit_requirement_and_release(self):
        body, commit, url = "按当前项目计时规则。", "a" * 40, "https://example.test/docx/1"
        digest = hashlib.sha256(body.encode()).hexdigest()
        row = {"id": "R", "projectId": "jambus", "version": "1.0.4", "title": "实验", "prdUrl": url}
        analysis = {"projectId": "jambus", "runId": "run", "version": "1.0.4", "status": "completed",
                    "requirements": [row], "codeContext": {"dispatchCommit": commit, "commit": commit},
                    "documents": [{"id": "D", "url": url, "requirementIds": ["R"], "digest": digest}],
                    "report": {"requirementReviews": [{"requirementId": "R", "evidence": [
                        {"kind": "document", "sourceId": "D", "quote": body, "lineStart": 0, "lineEnd": 0}]}]}}
        task = {"directorRequirementId": "R", "directorAnalysisEvidence": evidence.requirement_handoffs(analysis)["R"],
                "title": row["title"], "source": {"type": "link", "url": url}, "worktree": {"dispatchCommit": commit},
                "sourceRead": {"status": "ready", "snapshot": {"url": url, "body": body, "digest": digest}}}
        context = {"mode": "dispatch_commit", "head": commit}
        def prompt(**changes):
            return evidence.discussion_prompt({**task, **changes}, context, "jambus", Path("."))
        self.assertIn('"version": "1.0.4"', prompt())
        self.assertFalse(prompt(worktree={"dispatchCommit": "b" * 40}))
        self.assertFalse(prompt(directorRequirementId="unknown"))
        self.assertNotIn("1.0.4", prompt(directorGuidance={"requirementId": "R", "version": "1.0.5"}))
        stale = copy.deepcopy(task["sourceRead"])
        stale["snapshot"]["body"] += "修改"
        self.assertFalse(prompt(sourceRead=stale))
        analysis["version"] = "1.0.5"
        self.assertNotIn("version", evidence.requirement_handoffs(analysis)["R"])
