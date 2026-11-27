import copy
import json
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

import director_execution
import server


class DirectorExecutionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="director-workflow-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@example.org")
        self.git("config", "user.name", "Director test")
        self.git("commit", "--allow-empty", "-qm", "base")
        self.git("branch", "feature/2.1.0")
        self.task_id = str(uuid.uuid4())
        self.req = {"id": "requirement-A", "title": "导出摘要", "description": "导出所选版本的摘要", "version": "2.1.0"}
        self.jobs = []
        self.real_launch = server.launch_job
        profile = copy.deepcopy(server.PROJECT_PROFILE)
        profile.setdefault("verification", {}).pop("directorAcceptanceMode", None)
        self.patch = mock.patch.multiple(server, TASKS={}, PROJECT_PROFILE=profile, REPO_ROOT=self.repo, TASK_ROOT=self.root / "tasks",
                                         WORKSPACE_ROOT=self.root, WORKTREES_ROOT=self.root / "worktrees",
                                         HTML_TASK_ROOT=self.root / "html", INITIALIZE_SUBMODULES=False,
                                         CHECKOUT_GIT_OPERATIONS=set(), CANCEL_REQUESTED=set(),
                                         GLOBAL_SLOT_DIR=self.root / "slots",
                                         get_task_copy=server.get_task_state_copy, launch_job=self.launch)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.save = mock.patch.object(server, "save_task_locked")
        self.save.start()
        self.addCleanup(self.save.stop)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, text=True, check=True, capture_output=True).stdout.strip()

    def launch(self, task_id, job, callback, *, plan_inputs=None):
        task = server.TASKS[task_id]
        self.assertFalse(task.get("activeJob"))
        task.update(activeJob=job, jobState="queued")
        if plan_inputs is not None:
            task["plan"]["requestInputs"] = copy.deepcopy(plan_inputs)
        self.jobs.append((job, callback))

    def advance(self, *, create=True, prerequisites=(), dispatch_commit=""):
        return director_execution.advance(server.DEVICE_CONTROLLER, self.req, self.task_id, create=create,
                                          version="2.1.0", prerequisites=prerequisites, dispatch_commit=dispatch_commit)

    def idle(self, stage):
        task = server.TASKS[self.task_id]
        task.update(stage=stage, activeJob=None, jobState="idle")
        return task

    def format_failure(self, stage, error=None):
        task = self.idle(stage)
        job = "discussion" if stage == "discuss" else stage
        error = error or "Codex 结构化结果校验失败；输出文件：结构化结果的文本长度不符合 Schema。"
        task[job].update(status="error", error=error)
        task.setdefault("knowledgeUsage", {}).setdefault("runs", []).append(
            {"id": str(uuid.uuid4()), "stage": job, "status": "failed", "error": error})
        return task

    def test_initial_format_failure_retries_once_per_material_even_if_the_next_error_differs(self):
        self.advance()
        task = self.format_failure("discuss")
        failed_run = task["knowledgeUsage"]["runs"][-1]["id"]
        self.assertEqual(self.advance()["status"], "preparing")
        self.assertEqual(task["discussion"]["directorFormatRetry"]["failedRunId"], failed_run)
        with mock.patch.object(server, "initial_discussion_job") as initial:
            self.jobs[-1][1]()
            initial.assert_called_once_with(self.task_id)
        self.advance()
        self.format_failure("discuss", "Codex 结构化结果校验失败；输出文件：结构化结果包含重复字段。")
        self.assertEqual(self.advance()["status"], "blocked")
        self.assertEqual(len(self.jobs), 2)
        task["source"]["text"] += "补充范围"
        self.assertEqual(self.advance()["status"], "preparing")
        self.assertEqual(len(self.jobs), 3)

    def test_followup_format_failure_retains_valid_result_and_does_not_supply_an_answer(self):
        self.advance()
        task = self.format_failure("discuss")
        result = {"questions": [{"id": "scope", "question": "覆盖哪些国家？"}], "ready_for_plan": False}
        task["discussion"].update(threadId="existing", result=copy.deepcopy(result))
        self.assertEqual(self.advance()["status"], "preparing")
        self.assertEqual(task["discussion"]["result"], result)
        self.assertEqual(task["discussion"]["threadId"], "existing")
        with mock.patch.object(server, "continue_discussion_job") as continuation:
            self.jobs[-1][1]()
        self.assertEqual(continuation.call_args.args[:2], (self.task_id, {}))
        self.assertEqual(continuation.call_args.kwargs, {"user_note": ""})

    def test_format_retry_uses_selected_branch_head_and_worktree_content(self):
        self.advance()
        task = self.format_failure("discuss")
        stored = server.planning_code_context(task)
        task["discussion"]["codeContext"] = stored
        self.assertEqual(self.advance()["status"], "preparing")
        self.format_failure("discuss")
        self.git("commit", "--allow-empty", "-qm", "unrelated main revision")
        self.assertEqual(self.advance()["status"], "blocked")
        self.git("branch", "-f", "feature/2.1.0", "HEAD")
        self.assertEqual(self.advance()["status"], "preparing")
        self.assertEqual(task["discussion"]["codeContext"], stored)

        self.format_failure("plan")
        task["plan"]["requestInputs"] = {"answers": {}, "note": ""}
        task["discussion"].update(status="ready", threadId="old-session", result={
            "ready_for_plan": True, "questions": [], "blocking_issues": [], "technical_checks": []})
        checkout = self.root / "existing"
        self.git("worktree", "add", "-qb", "bound", str(checkout))
        task["worktree"].update(imported=True, path=str(checkout), branch="bound")
        self.assertEqual(self.advance()["status"], "preparing")
        self.format_failure("plan")
        self.assertEqual(self.advance()["status"], "blocked")
        (checkout / "changed.cs").write_text("updated candidate")
        self.assertEqual(self.advance()["status"], "preparing")
        self.assertEqual(task["discussion"]["codeContext"], stored)

    def test_clarification_reads_current_selected_code_without_replaying_for_an_unrelated_checkout(self):
        self.advance()
        task = self.idle("discuss")
        task["discussion"].update(status="ready", threadId="accepted",
                                  codeContext=server.planning_code_context(task),
                                  result={"blocking_issues": ["需要核对实现"], "technical_checks": []})
        self.assertEqual(self.advance()["status"], "preparing")
        self.idle("discuss")
        self.git("commit", "--allow-empty", "-qm", "different head")
        self.assertEqual(self.advance()["status"], "blocked")
        self.git("branch", "-f", "feature/2.1.0", "HEAD")
        self.assertEqual(self.advance()["status"], "preparing")
        self.idle("discuss")
        self.assertEqual(self.advance()["status"], "blocked")

    def test_refused_enqueue_does_not_consume_the_format_retry(self):
        self.advance()
        task = self.format_failure("discuss")
        failure = task["discussion"]["error"]
        with mock.patch.object(server, "launch_job", side_effect=server.WorkflowError("服务正在停止")):
            self.assertEqual(self.advance()["status"], "blocked")
        self.assertNotIn("directorFormatRetry", task["discussion"])
        self.assertEqual(task["discussion"]["error"], failure)
        self.assertEqual(self.advance()["status"], "preparing")

    def test_stale_discussion_is_rejected_then_only_a_fresh_read_is_published(self):
        self.advance()
        task = self.idle("discuss")
        reads = []

        def read(_task, context, *_args, **_kwargs):
            reads.append(context["head"])
            if len(reads) == 1:
                self.git("commit", "--allow-empty", "-qm", "selected branch updated")
                self.git("branch", "-f", "feature/2.1.0", "HEAD")
            return {"summary": context["head"], "worktree_slug": "version-export-summary",
                    "questions": [], "ready_for_plan": True}, "read-session"

        with mock.patch.object(server, "run_planning_read", side_effect=read), \
                mock.patch.object(server, "shared_memory_context", return_value=""), \
                mock.patch.object(server, "skill_chain_text", return_value="fixture"):
            with self.assertRaisesRegex(server.WorkflowError, "讨论依据已更新") as old:
                server.initial_discussion_job(self.task_id)
            self.assertFalse(task["discussion"]["result"])
            task["discussion"].update(status="error", error=str(old.exception))
            self.assertEqual(self.advance()["status"], "preparing")
            self.jobs[-1][1]()
        self.assertEqual(len(set(reads)), 2)
        self.assertEqual(task["discussion"]["result"]["summary"], self.git("rev-parse", "feature/2.1.0"))

    def test_stale_followup_keeps_questions_and_retries_once_per_real_material_change(self):
        self.advance()
        task = self.idle("discuss")
        error = "讨论依据已更新，旧轮次结果已保留但不会覆盖新的材料或回答。"
        result = {"questions": [{"id": "scope", "question": "在哪些国家启用？"}]}
        task["discussion"].update(status="error", error=error, result=copy.deepcopy(result), threadId="accepted")
        self.assertEqual(self.advance()["status"], "preparing")
        self.assertEqual(task["discussion"]["result"], result)
        with mock.patch.object(server, "continue_discussion_job") as followup:
            self.jobs[-1][1]()
            self.assertEqual(followup.call_args.args[:2], (self.task_id, {}))
            self.assertEqual(followup.call_args.kwargs, {"user_note": "", "fresh_session": True})
        self.idle("discuss")
        task["discussion"].update(status="error", error=error, generation="another-generation")
        self.assertEqual(self.advance()["status"], "blocked")
        server.blocker_recovery.record_user_input(task, source="discussion", answers={"scope": "GB"})
        self.assertEqual(self.advance()["status"], "preparing")
        self.assertEqual(len(self.jobs), 3)

    def test_stale_report_does_not_replay_user_stop_or_revoked_claim(self):
        self.advance()
        task = self.idle("discuss")
        task["discussion"].update(status="error", error="本轮讨论已停止，迟到结果已保留但不会覆盖当前讨论。")
        self.assertEqual(self.advance()["status"], "blocked")
        task["discussion"]["error"] = "讨论依据已更新，旧轮次结果已保留但不会覆盖新的材料或回答。"
        server.CANCEL_REQUESTED.add(self.task_id)
        self.assertEqual(self.advance()["status"], "waiting")
        server.CANCEL_REQUESTED.clear()
        response = director_execution.advance(server.DEVICE_CONTROLLER, self.req, self.task_id, create=False,
                                              version="2.1.0", authorized=lambda: False)
        self.assertEqual(response["status"], "waiting")
        with mock.patch.object(server, "add_event", side_effect=lambda *_: server.CANCEL_REQUESTED.add(self.task_id)):
            self.assertEqual(self.advance()["status"], "waiting")
        self.assertNotIn("directorStaleRetry", task["discussion"])
        self.assertEqual(len(self.jobs), 1)

    def test_plan_with_a_changed_rule_contract_only_replays_its_saved_request(self):
        self.advance()
        task = self.idle("plan")
        error = "生成 Plan 期间讨论规则已更新，未采用旧规则方案，请重新生成。"
        task["discussion"].update(threadId="accepted", status="ready", result={"ready_for_plan": True})
        task["plan"].update(status="error", error=error)
        self.assertEqual(self.advance()["status"], "blocked")
        task["plan"]["requestInputs"] = {"answers": {"scope": "Android"}, "note": "原方案说明"}
        self.assertEqual(self.advance()["status"], "preparing")
        with mock.patch.object(server, "plan_job") as replay:
            self.jobs[-1][1]()
            replay.assert_called_once_with(self.task_id, {"scope": "Android"}, "原方案说明")
        self.idle("plan")
        task["plan"].update(status="error", error=error)
        self.assertEqual(self.advance()["status"], "blocked")
        self.assertFalse(task["plan"]["approved"])

    def test_plan_format_retry_replays_original_inputs_without_approving_the_plan(self):
        self.advance()
        task = self.format_failure("plan")
        task["discussion"].update(status="ready", threadId="discussion-session", result={
            "ready_for_plan": True, "questions": [], "blocking_issues": [], "technical_checks": []})
        self.assertEqual(self.advance()["status"], "blocked")  # An old request has no saved inputs.
        inputs = {"answers": {"scope": "Android"}, "note": "请保留对照样本"}
        error = task["plan"]["error"]
        with mock.patch.object(server, "shared_memory_context", return_value=""), \
                mock.patch.object(server, "skill_chain_text", return_value="fixture planning skill"), \
                mock.patch.object(server, "run_planning_read", side_effect=server.WorkflowError(error)), \
                self.assertRaisesRegex(server.WorkflowError, "结构化结果校验失败"):
            server.plan_job(self.task_id, inputs["answers"], inputs["note"])
        self.format_failure("plan", error)
        self.assertEqual(self.advance()["status"], "preparing")
        with mock.patch.object(server, "plan_job") as plan:
            self.jobs[-1][1]()
            plan.assert_called_once_with(self.task_id, inputs["answers"], inputs["note"])
        self.format_failure("plan")
        self.assertEqual(self.advance()["status"], "blocked")
        self.assertFalse(task["plan"]["approved"])
        self.assertEqual(task["plan"]["requestInputs"], inputs)

    def test_restarting_a_followup_retry_preserves_the_accepted_discussion(self):
        self.advance()
        task = self.format_failure("discuss")
        task["discussion"].update(threadId="old-session", result={"questions": [{"id": "scope"}]})
        self.assertEqual(self.advance()["status"], "preparing")
        self.idle("discuss")
        task["discussion"].update(status="interrupted", error="本地服务在操作期间重启，请点击对应按钮重试。")
        self.assertEqual(self.advance()["status"], "preparing")
        self.assertEqual(task["discussion"]["result"]["questions"], [{"id": "scope"}])
        with mock.patch.object(server, "continue_discussion_job") as continuation:
            self.jobs[-1][1]()
            continuation.assert_called_once()
            self.assertEqual(continuation.call_args.kwargs["user_note"], "")
        self.format_failure("discuss")
        self.assertEqual(self.advance()["status"], "blocked")

    def test_restarting_a_plan_replays_only_the_current_recorded_answers_and_note(self):
        self.advance()
        task = self.idle("plan")
        task["discussion"].update(status="ready", threadId="accepted", result={
            "ready_for_plan": True, "questions": [], "blocking_issues": [], "technical_checks": []})
        task["plan"].update(status="interrupted", error="本地服务在操作期间重启，请点击对应按钮重试。")
        for missing in (None, {"answers": {}}, {"answers": [], "note": ""}):
            with self.subTest(missing=missing):
                task["plan"]["requestInputs"] = missing
                self.assertEqual(self.advance()["status"], "blocked")
        self.assertEqual(len(self.jobs), 1)
        task["plan"]["requestInputs"] = {"answers": {"scope": "iOS"}, "note": "包含旧用户"}
        self.assertEqual(self.advance()["status"], "preparing")
        with mock.patch.object(server, "plan_job") as plan:
            self.jobs[-1][1]()
            plan.assert_called_once_with(self.task_id, {"scope": "iOS"}, "包含旧用户")

    def test_reload_before_plan_worker_starts_uses_the_queued_inputs(self):
        self.advance()
        task = self.idle("discuss")
        task["discussion"].update(status="ready", threadId="accepted", result={
            "ready_for_plan": True, "questions": [], "blocking_issues": [], "technical_checks": []})
        task["plan"]["requestInputs"] = {"answers": {"scope": "old"}, "note": "旧请求"}
        self.save.stop()  # Exercise the queue receipt through disk and the normal loader.
        inputs = {"answers": {"scope": "new"}, "note": "当前请求"}
        with mock.patch.object(server, "ACTIVE_THREADS", {}), mock.patch.object(server.threading.Thread, "start"):
            self.real_launch(self.task_id, "plan", mock.Mock(), plan_inputs=inputs)
        self.assertNotIn("requestInputs", task["plan"])
        server.TASKS.clear()
        server.load_tasks()
        restored = server.TASKS[self.task_id]
        self.assertEqual((restored["stage"], restored["plan"]["status"]), ("plan", "interrupted"))
        self.assertEqual(restored["plan"]["requestInputs"], inputs)
        self.assertEqual(json.loads(server.task_file(self.task_id).read_text())["plan"], restored["plan"])
        self.assertEqual(self.advance()["status"], "preparing")
        with mock.patch.object(server, "plan_job") as plan:
            self.jobs[-1][1]()
            plan.assert_called_once_with(self.task_id, inputs["answers"], inputs["note"])

    def test_legacy_queued_plan_cannot_borrow_an_earlier_request_after_restart(self):
        self.advance()
        task = self.idle("discuss")
        task.update(activeJob="plan", jobState="queued")
        task["discussion"].update(status="ready", threadId="accepted", result={
            "ready_for_plan": True, "questions": [], "blocking_issues": [], "technical_checks": []})
        task["plan"].update(status="queued", requestInputs={"answers": {}, "note": "上次计划的说明"})
        self.save.stop()
        server.save_task_locked(task)
        server.TASKS.clear()
        server.load_tasks()
        restored = server.TASKS[self.task_id]
        self.assertEqual((restored["stage"], restored["plan"]["status"]), ("plan", "interrupted"))
        self.assertNotIn("requestInputs", restored["plan"])
        self.assertIn("未保存完整的回答", self.advance()["reason"])
        self.assertEqual(len(self.jobs), 1)

    def test_format_recovery_requires_an_actual_failed_stage_run(self):
        self.advance()
        task = self.format_failure("discuss")
        run = task["knowledgeUsage"]["runs"][-1]
        for stage, status, error in (
                ("discussionRuleRepair", "failed", task["discussion"]["error"]),
                ("discussion", "completed", task["discussion"]["error"]),
                ("discussion", "failed", "上次调用的错误"),
                ("discussion", "failed", "规则调整仍缺少可核对的依据")):
            with self.subTest(stage=stage, status=status, error=error):
                run.update(stage=stage, status=status, error=error)
                if "规则调整" in error:
                    task["discussion"]["error"] = error
                self.assertEqual(self.advance()["status"], "blocked")
        self.assertEqual(len(self.jobs), 1)

    def test_creates_once_and_reuses_real_plan_worktree_and_standard_execution_entry(self):
        self.assertEqual(self.advance()["status"], "preparing")
        task = server.TASKS[self.task_id]
        self.assertEqual(task["id"], self.task_id)
        self.assertEqual(task["source"]["text"], self.req["description"])
        self.assertEqual(task["worktree"]["base"], "feature/2.1.0")
        self.assertEqual(self.advance()["status"], "preparing")
        self.assertEqual(len(self.jobs), 1)

        task = self.idle("discuss")
        task["discussion"].update(status="ready", threadId="fixture",
                                  result={"ready_for_plan": True, "questions": [], "blocking_issues": [], "technical_checks": []})
        self.assertEqual(self.advance(create=False)["status"], "preparing")
        self.assertEqual(self.jobs[-1][0], "plan")
        with mock.patch.object(server, "plan_job") as generate:
            self.jobs[-1][1]()
            generate.assert_called_once_with(self.task_id, {}, "")

        task = self.idle("plan")
        draft = self.root / "plan.md"
        draft.write_text("# 导出所选版本的摘要\n")
        task["plan"].update(status="ready", result={"blocking_issues": []}, markdown=draft.read_text(), draftPath=str(draft))
        self.assertEqual(self.advance()["status"], "preparing")
        self.assertTrue(task["plan"]["approved"])
        self.assertEqual(task["stage"], "worktree")
        self.assertEqual(self.advance()["status"], "preparing")
        self.assertEqual(self.jobs[-1][0], "worktree")
        self.jobs[-1][1]()
        self.assertEqual(task["stage"], "execute")
        self.assertTrue(Path(task["plan"]["finalPath"]).is_file())
        self.assertEqual(Path(task["worktree"]["path"]).parent, self.root / "worktrees")
        self.idle("execute")
        with mock.patch.object(server, "prepare_execution_request", wraps=server.prepare_execution_request) as prepare, \
                mock.patch.object(server, "execution_job") as execute:
            self.assertEqual(self.advance()["status"], "running")
            self.assertEqual(self.advance()["status"], "running")
            prepare.assert_called_once_with(self.task_id, False, flow_mode="standard")
            self.assertTrue(task["execution"]["automaticRecovery"]["enabled"])
            self.assertEqual(task["execution"]["automaticRecovery"]["policy"], "until_review_v1")
            self.jobs[-1][1]()
            execute.assert_called_once_with(self.task_id, "")
        task["execution"]["phase"] = "review"
        self.assertEqual(self.advance()["status"], "review")
        task["execution"]["automaticRecovery"] = {"status": "repairing", "enabled": True}
        self.assertEqual(self.advance()["status"], "repair")

    def test_dispatched_prds_select_official_cli_for_feishu_links(self):
        feishu = "https://team.feishu.cn/docx/abc"
        lark = "https://team.larksuite.com/wiki/xyz"
        public = "https://team.feishu.cn.example.org/docx/abc"
        cases = [
            ([feishu], "lark_cli", "sourceRead"),
            ([feishu, lark], "lark_cli", "sourceRead"),
            ([feishu, "https://team.feishu.cn/base/abc"], "manual_import", None),
            ([public], "codex_read_only", "discussion"),
            ([feishu, public], "manual_import", None),
        ]
        with mock.patch.object(server, "source_settings", return_value={"defaultReader": "auto", "attachmentPolicy": "optional"}):
            for urls, reader, first_job in cases:
                with self.subTest(urls=urls):
                    self.task_id = str(uuid.uuid4())
                    self.req["prdUrl"] = "\n".join(urls)
                    self.jobs.clear()
                    self.assertEqual(self.advance()["status"], "preparing")
                    task = server.TASKS[self.task_id]
                    self.assertEqual(task["source"]["type"], "link")
                    self.assertEqual(task["source"]["reader"], reader)
                    self.assertEqual(task["source"].get("urls", [task["source"]["url"]]), urls)
                    self.assertEqual(task["activeJob"], first_job)
                    if first_job == "sourceRead":
                        self.advance(create=False)
                        self.assertEqual(len(self.jobs), 1)

    def test_creation_requires_material_and_never_overwrites_another_task(self):
        self.req["description"] = ""
        self.assertEqual(self.advance()["exists"], False)
        self.assertNotIn(self.task_id, server.TASKS)
        self.req["description"] = "给定明确说明"
        self.advance()
        server.TASKS[self.task_id]["directorRequirementId"] = "other"
        self.assertEqual(self.advance()["taskId"], "")
        self.assertEqual(len(self.jobs), 1)

    def test_technical_recheck_once_and_product_decision_cannot_be_auto_answered(self):
        self.advance()
        task = self.idle("discuss")
        task["discussion"].update(status="ready", threadId="session", result={"blocking_issues": ["核实依赖"], "technical_checks": []})
        self.assertEqual(self.advance()["status"], "preparing")
        note_call = self.jobs[-1][1]
        with mock.patch.object(server, "continue_discussion_job") as clarify:
            note_call()
            self.assertEqual(clarify.call_args.args[1], {})
            self.assertEqual(clarify.call_args.kwargs["user_note"], "")
        self.idle("discuss")
        self.assertEqual(self.advance()["status"], "blocked")
        task["discussion"]["result"] = {"questions": [{"question": "可否覆盖已有成果？"}], "technical_checks": [], "blocking_issues": []}
        result = self.advance()
        self.assertIn("可否覆盖已有成果", result["reason"])
        self.assertEqual(len(self.jobs), 2)

    def test_director_checks_all_questions_once_without_selecting_product_answers(self):
        self.advance()
        task = self.idle("discuss")
        task["discussion"].update(status="ready", threadId="retained", result={
            "questions": [{"question": "哪些国家采用此配置？"}, {"question": "等待几秒？"}],
            "blocking_issues": [], "technical_checks": []})
        self.assertEqual(self.advance()["status"], "preparing")
        with mock.patch.object(server, "continue_discussion_job") as check:
            self.jobs[-1][1]()
        self.assertEqual(check.call_args.args[1], {})
        self.assertEqual(check.call_args.kwargs["user_note"], "")
        self.assertIn("哪些国家", check.call_args.args[2])
        self.assertIn("等待几秒", check.call_args.args[2])
        self.idle("discuss")
        pending = self.advance()
        self.assertEqual(pending["status"], "blocked")
        self.assertIn("哪些国家", pending["reason"])
        self.assertIn("等待几秒", pending["reason"])
        self.assertEqual(len(self.jobs), 2)
        task["userInputHistory"] = [{"note": "按已发布的各地区配置核对。"}]
        self.assertEqual(self.advance()["status"], "preparing")
        self.assertEqual(len(self.jobs), 3)

    def test_answered_questions_are_checked_but_not_returned_to_the_user(self):
        self.advance()
        task = self.idle("discuss")
        task["discussion"].update(status="ready", threadId="session", result={
            "questions": [{"id": "timing", "question": "提示等待几秒？"},
                          {"id": "scope", "question": "覆盖哪个入口？"}]})
        server.blocker_recovery.record_user_input(task, source="discussion", answers={"timing": "按需求表"})
        self.assertEqual(self.advance()["status"], "preparing")
        self.idle("discuss")
        reason = self.advance()["reason"]
        self.assertIn("覆盖哪个入口", reason)
        self.assertNotIn("提示等待几秒", reason)
        task["discussion"]["result"]["questions"].pop()
        reason = self.advance()["reason"]
        self.assertIn("已有用户回答", reason)
        self.assertNotIn("等待产品决定", reason)

    def test_completion_depends_on_approved_acceptance_and_current_review(self):
        self.advance()
        task = self.idle("verify")
        task["git"].update(committed=True, commitId=self.git("rev-parse", "HEAD"))
        task["execution"].update(status="complete", review={"verdict": "pass"})
        self.assertEqual(self.advance()["status"], "waiting")
        task["verification"]["approved"] = True
        self.assertEqual(self.advance()["status"], "completed")
        task["execution"]["review"] = {"verdict": "needs_fix"}
        self.assertNotEqual(self.advance()["status"], "completed")
        task["manualCompletion"] = {"at": "2025-01-01"}
        self.assertEqual(self.advance()["status"], "blocked")

    def test_pinned_base_survives_branch_movement_through_planning_preview_and_real_checkout(self):
        self.git("checkout", "-q", "feature/2.1.0")
        (self.repo / "version.txt").write_text("original rules")
        self.git("add", "version.txt")
        self.git("commit", "-qm", "original rules")
        pinned = self.git("rev-parse", "HEAD")
        (self.repo / "version.txt").write_text("new rules")
        self.git("commit", "-qam", "new version head")
        (self.repo / "version.txt").write_text("uncommitted rules")
        self.assertEqual(self.advance(dispatch_commit=pinned)["status"], "preparing")
        task = self.idle("worktree")
        self.assertEqual(task["worktree"]["base"], pinned)
        context = server.planning_code_context(task)
        self.assertEqual(context["head"], pinned)
        with mock.patch.object(server, "run_codex_structured", return_value=({}, None)) as model:
            server.run_planning_read(task, context, "discussion", "discussion.schema.json", self.root / "result", "prompt")
        view = model.call_args.args[3]
        self.assertEqual(str(view), context["cwd"])
        self.assertEqual({p.name for p in view.iterdir()}, {".git"})
        self.assertEqual(self.git("-C", str(view), "show", "HEAD:version.txt"), "original rules")
        self.assertEqual(self.git("-C", str(view), "for-each-ref"), "")
        (view / "version.txt").write_text("unexpected content")
        with self.assertRaisesRegex(server.WorkflowError, "只读代码目录已变化"):
            server.run_planning_read(task, context, "plan", "plan.schema.json", self.root / "result", "prompt")
        self.assertIn(pinned, server.worktree_preview(task))
        draft = self.root / "plan.md"
        draft.write_text("# 执行计划")
        task["plan"].update(approved=True, draftPath=str(draft), result={"blocking_issues": []})
        with self.assertRaisesRegex(server.WorkflowError, "固定版本"):
            server.update_worktree_base_branch(self.task_id, "main")
        self.assertEqual(self.advance()["status"], "preparing")
        self.jobs[-1][1]()
        self.assertEqual(self.git("-C", task["worktree"]["path"], "rev-parse", "HEAD"), pinned)
        unrelated = self.git("commit-tree", "-m", "unrelated history", "HEAD^{tree}")
        self.git("-C", task["worktree"]["path"], "update-ref", "HEAD", unrelated)
        with self.assertRaisesRegex(server.WorkflowError, "未包含"):
            server.execution_job(self.task_id, "")

    def test_pinned_dispatch_rejects_invalid_objects_and_an_incompatible_manual_checkout(self):
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], input="blob", text=True,
                              cwd=self.repo, capture_output=True, check=True).stdout.strip()
        for invalid in ("feature/2.1.0", "a" * 40, blob):
            with self.subTest(invalid=invalid):
                self.assertFalse(self.advance(dispatch_commit=invalid)["exists"])
        self.advance()
        task = self.idle("discuss")
        task.pop("directorRequirementId")
        checkout = self.root / "worktrees" / "manual"
        self.git("worktree", "add", "-qb", "manual", str(checkout))
        task["worktree"].update(path=str(checkout), branch="manual", base="existing", imported=True)
        self.git("commit", "--allow-empty", "-qm", "fixed version")
        pinned = self.git("rev-parse", "HEAD")
        before = copy.deepcopy(task)
        result = self.advance(create=False, dispatch_commit=pinned)
        self.assertTrue(result["exists"])
        self.assertFalse(result["admitted"])
        self.assertIn("未包含", result["reason"])
        self.assertEqual(task, before)
        self.assertNotEqual(self.git("-C", str(checkout), "rev-parse", "HEAD"), pinned)

    def test_active_binding_retains_its_unadmitted_status_until_the_git_base_can_be_checked(self):
        self.advance()
        pinned = self.git("rev-parse", "HEAD")
        running = self.advance(create=False, dispatch_commit=pinned)
        self.assertTrue(running["exists"])
        self.assertFalse(running["admitted"])
        self.assertEqual(server.TASKS[self.task_id]["worktree"]["base"], "feature/2.1.0")
        task = self.idle("discuss")
        self.advance(create=False, dispatch_commit=pinned)
        self.assertEqual(task["worktree"]["base"], pinned)
        self.assertEqual(task["worktree"]["dispatchCommit"], pinned)

    def test_sha256_repository_uses_the_full_object_id(self):
        repo = self.root / "sha256-repo"
        init = subprocess.run(["git", "init", "-q", "-b", "main", "--object-format=sha256", str(repo)],
                              capture_output=True)
        if init.returncode:
            self.skipTest("local Git does not support SHA-256 repositories")
        self.repo = repo
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "--allow-empty", "-qm", "base")
        pinned = self.git("rev-parse", "HEAD")
        self.assertEqual(len(pinned), 64)
        with mock.patch.object(server, "REPO_ROOT", repo):
            self.assertTrue(self.advance(dispatch_commit=pinned)["exists"])
            task = server.TASKS[self.task_id]
            context = server.planning_code_context(task)
            server.ensure_dispatch_planning_view(context)
            self.assertEqual(self.git("-C", context["cwd"], "rev-parse", "HEAD"), pinned)

    def test_prerequisite_revision_is_consumed_and_unavailable_or_diverged_code_blocks(self):
        self.advance()
        predecessor = self.idle("verify")
        self.git("checkout", "-qb", "isolated-A", "feature/2.1.0")
        self.git("commit", "--allow-empty", "-qm", "accepted A")
        receipt = self.git("rev-parse", "HEAD")
        predecessor.update(verification={"approved": True}, git={"committed": True, "commitId": receipt},
                           execution={"status": "complete", "review": {"verdict": "pass"}})
        older = self.task_id
        self.task_id = str(uuid.uuid4())
        self.req["id"] = "requirement-B"
        self.assertEqual(self.advance(prerequisites=[older])["status"], "preparing")
        self.assertEqual(server.TASKS[self.task_id]["worktree"]["base"], receipt)
        self.task_id = str(uuid.uuid4())
        self.git("checkout", "-q", "feature/2.1.0")
        self.git("commit", "--allow-empty", "-qm", "version diverged")
        self.assertFalse(self.advance(prerequisites=[older])["exists"])
        pinned = self.git("merge-base", receipt, "feature/2.1.0")
        self.assertFalse(self.advance(prerequisites=[older], dispatch_commit=self.git("rev-parse", "feature/2.1.0"))["exists"])
        self.assertTrue(self.advance(prerequisites=[older], dispatch_commit=pinned)["exists"])
        worktree = server.TASKS[self.task_id]["worktree"]
        self.assertEqual((worktree["dispatchCommit"], worktree["base"]), (pinned, receipt))
        self.task_id = str(uuid.uuid4())
        predecessor["git"]["committed"] = False
        predecessor.pop("directorRequirementId")
        with mock.patch.object(server, "require_commit_readiness"):
            self.assertIn("外部任务", self.advance(prerequisites=[older])["reason"])
        predecessor["verification"]["approved"] = False
        self.assertIn("完成独立审查和验收", self.advance(prerequisites=[older])["reason"])

    def test_uncommitted_handoff_clones_only_accepted_bytes_and_preserves_both_indexes(self):
        (self.repo / "feature.txt").write_text("baseline")
        self.git("add", "feature.txt")
        self.git("commit", "-qm", "tracked baseline")
        self.git("branch", "-f", "feature/2.1.0", "HEAD")
        self.advance()
        predecessor = self.idle("verify")
        src = self.root / "worktrees" / "owner"
        self.git("worktree", "add", "-qb", "task-owner", str(src), "feature/2.1.0")
        (src / "feature.txt").write_text("accepted implementation")
        (src / "new.bin").write_bytes(b"\x00\x81\xfe")
        original = server.worktree_change_snapshot(src)
        predecessor["worktree"].update(path=str(src), branch="task-owner", status="ready")
        predecessor["execution"].update(status="complete", review={"verdict": "pass"},
                                        taskChangedFiles=list(original), taskChangedFileFingerprints=original)
        predecessor["verification"]["approved"] = True
        self.task_id, predecessor_id = str(uuid.uuid4()), self.task_id
        self.req["id"] = "second"
        (src / "third-party.txt").write_text("not owned")
        with mock.patch.object(server, "require_commit_readiness"):
            self.assertFalse(self.advance(prerequisites=[predecessor_id])["exists"])
            (src / "third-party.txt").unlink()
            pinned = self.git("rev-parse", "feature/2.1.0")
            self.git("commit", "--allow-empty", "-qm", "version moved since analysis")
            self.git("branch", "-f", "feature/2.1.0", "HEAD")
            self.assertFalse(self.advance(prerequisites=[predecessor_id], dispatch_commit=self.git("rev-parse", "HEAD"))["exists"])
            create = server.create_task
            for changed in ("head", "bytes"):
                def changed_handoff(payload, **kwargs):
                    checkout = Path(payload["directorWorktree"]["path"])
                    if changed == "head":
                        self.git("-C", str(checkout), "commit", "--allow-empty", "-qm", "unrelated to handoff")
                    else:
                        (checkout / "feature.txt").write_text("changed after copying")
                    return create(payload, **kwargs)
                with self.subTest(changed=changed), mock.patch.object(server, "create_task", changed_handoff):
                    outcome = self.advance(prerequisites=[predecessor_id], dispatch_commit=pinned)
                    self.assertFalse(outcome["exists"])
                    self.assertIn("偏离验收", outcome["reason"])
                self.task_id = str(uuid.uuid4())
            handoff = self.advance(prerequisites=[predecessor_id], dispatch_commit=pinned)
            self.assertEqual(handoff["status"], "preparing", handoff)
            successor = self.idle("discuss")
            self.assertEqual(successor["worktree"]["dispatchCommit"], pinned)
            dest = Path(successor["worktree"]["path"])
            self.assertNotEqual(src, dest)
            self.assertEqual(server.worktree_change_snapshot(dest), original)
            self.assertEqual(self.git("-C", str(dest), "diff", "--cached", "--name-only"), "")
            self.assertEqual(self.git("-C", str(src), "diff", "--cached", "--name-only"), "")
            self.assertEqual(self.git("rev-parse", "task-owner"), self.git("rev-parse", successor["worktree"]["branch"]))
            successor["discussion"].update(status="ready", threadId="fixture",
                                           result={"ready_for_plan": True, "questions": [], "blocking_issues": [], "technical_checks": []})
            self.assertEqual(self.advance(prerequisites=[predecessor_id])["status"], "preparing")
            self.idle("discuss")
            self.git("-C", str(src), "add", "feature.txt", "new.bin")
            self.git("-C", str(src), "commit", "-qm", "commit previously accepted bytes")
            predecessor["git"] = {"committed": True, "commitId": self.git("-C", str(src), "rev-parse", "HEAD")}
            self.assertEqual(self.advance(prerequisites=[predecessor_id])["status"], "preparing")
            self.idle("discuss")
            (dest / "feature.txt").write_text("observed divergent edit")
            self.assertEqual(self.advance(prerequisites=[predecessor_id])["status"], "blocked")
            self.assertEqual((src / "feature.txt").read_text(), "accepted implementation")

    def test_missing_auto_receipt_rechecks_only_review_then_offers_unchecked_cases(self):
        self.advance()
        task = self.idle("verify")
        task["execution"].update(status="complete", result={"outcome": "completed", "manual_cases": []},
                                 review={"verdict": "pass"})
        cases = [{"title": "检查导出的列名", "required": True, "steps": ["打开导出文件"], "expected": "标题与需求一致"}]
        with mock.patch.object(director_execution.director_acceptance, "allows_empty_cases", return_value=True), \
                mock.patch.object(director_execution.director_acceptance, "assess", return_value=""), \
                mock.patch.object(director_execution.director_acceptance, "fallback_cases", return_value=cases), \
                mock.patch.object(server, "prepare_execution_request"), mock.patch.object(server, "execution_job") as execute:
            self.assertEqual(self.advance()["status"], "review")
            self.jobs[-1][1]()
            execute.assert_called_once_with(self.task_id, "", retry_review_only=True)
            self.idle("verify")
            task["execution"]["status"] = "complete"
            self.assertEqual(self.advance()["status"], "waiting")
            self.assertEqual(task["execution"]["result"]["manual_cases"], cases)
            self.assertEqual(task["verification"]["checks"], [False])
            self.assertFalse(task["verification"]["approved"])
            self.advance()
            self.assertEqual(len(self.jobs), 2)

    def test_repository_without_release_branches_uses_configured_base(self):
        self.git("branch", "-D", "feature/2.1.0")
        with mock.patch.object(server, "DEFAULT_BASE_BRANCH", "main"):
            self.assertTrue(self.advance()["exists"])
            self.assertEqual(server.TASKS[self.task_id]["worktree"]["base"], "main")
            self.task_id = str(uuid.uuid4())
            self.git("branch", "feature/1.9.0")
            self.assertFalse(self.advance()["exists"])

    def test_repeated_blocked_plan_waits_without_dispatching_another_clarification(self):
        self.advance()
        task = self.idle("plan")
        task["plan"].update(status="ready", result={"blocking_issues": ["缺少版本定义"]})
        self.assertEqual(self.advance()["status"], "preparing")
        self.idle("plan")
        self.assertEqual(self.advance()["status"], "blocked")

    def test_existing_task_interrupted_by_user_is_observed_without_relaunch(self):
        self.advance()
        task = self.idle("execute")
        task.pop("directorRequirementId")
        task["execution"] = {"status": "interrupted", "error": "用户暂停"}
        snapshot = copy.deepcopy(task)
        self.assertEqual(self.advance(create=False)["status"], "blocked")
        self.assertEqual(snapshot, task)
        self.assertEqual(len(self.jobs), 1)

    def test_paused_claim_after_base_lookup_never_creates_an_execution_task(self):
        running = [True]
        def version_branch(c, version):
            running[0] = False
            return "feature/2.1.0"
        with mock.patch.object(director_execution, "_version_branch", side_effect=version_branch):
            result = director_execution.advance(server.DEVICE_CONTROLLER, self.req, self.task_id, create=True,
                                                version="2.1.0", authorized=lambda: running[0])
        self.assertEqual(result["status"], "waiting")
        self.assertFalse(result["exists"])
        self.assertEqual(server.TASKS, {})

    def test_paused_claim_during_execution_preparation_can_resume_cleanly(self):
        self.advance()
        task = self.idle("execute")
        task["plan"]["approved"] = True
        task["worktree"]["status"] = "ready"
        original = copy.deepcopy(task)
        running = [True]
        def preparation(*args, **kwargs):
            task["execution"]["automaticRecovery"] = {"enabled": True, "status": "armed"}
            running[0] = False
        with mock.patch.object(server, "prepare_execution_request", side_effect=preparation):
            result = director_execution.advance(server.DEVICE_CONTROLLER, self.req, self.task_id, create=False,
                                                version="2.1.0", authorized=lambda: running[0])
        self.assertEqual(result["status"], "waiting")
        self.assertEqual(task, original)
        self.assertEqual(len(self.jobs), 1)
