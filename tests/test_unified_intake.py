"""Isolated entry-to-worker tests. No real model, device or service is used."""
import copy
import json
import shutil
import unittest
from pathlib import Path
from unittest import mock

import director_execution
import director_plan
import manual_continuation
import test_direct_execution_mode as fixtures
import test_direct_mode_ui as ui
import workflow_decision


c = fixtures.c


class UnifiedIntakeTests(unittest.TestCase):
    setUp = fixtures.DirectExecutionModeTests.setUp
    tearDown = fixtures.DirectExecutionModeTests.tearDown
    drain = fixtures.DirectExecutionModeTests.drain
    discussion_stub = fixtures.DirectExecutionModeTests.discussion_stub

    def create(self, kind, result, **options):
        payload = fixtures.DirectExecutionModeTests.payload(workflowMode=kind, **options)
        with self.discussion_stub(result), mock.patch.object(c, "shared_memory_context", return_value=""):
            task = c.create_task(payload)
            return self.drain(task["id"])

    def local(self):
        return fixtures.DirectExecutionModeTests.result(
            plan_routing={"scope": "local", "scope_check_id": "where", "device_cases": []},
            technical_checks=[{"id": "where", "status": "verified", "finding": "只改计时器默认值，已核对调用方。",
                               "evidence": ["timer.py:4 唯一调用者"], "next_action": ""}],
            rule_contract={"rules": [{"id": "hint", "statement": "保留一秒", "source": "本次需求",
                                      "applies_to": [], "excludes": [], "expected_behavior": "一秒后消失"}],
                           "checks": [{"check_id": "duration", "rule_ids": ["hint"], "required": True,
                                       "scope": "设置页", "phase": "implementation", "pass_criteria": "持续一秒"}]})

    def test_analysis_never_advances_after_discussion_or_director_admission(self):
        task = self.create("analysis", self.local())
        identity = task["id"]
        with self.discussion_stub(self.local()), mock.patch.object(c, "shared_memory_context", return_value=""):
            c.launch_job(identity, "discussion", lambda: c.continue_discussion_job(identity, {}, "仅补充风险说明"))
            current = self.drain(identity)
        manual_continuation.poll(c)
        self.assertEqual(current["stage"], "discuss")
        self.assertEqual(c.get_task_copy(identity)["nextActionView"]["action"], "analysis")
        self.assertEqual(director_execution.advance(c, {"id": "r"}, identity, version="1")["status"], "blocked")
        for action in ("plan", "plan/direct", "plan/approve", "worktree", "execute", "commit"):
            with self.assertRaises(c.WorkflowError):
                c.ensure_flow_action_allowed(task, action, acceptance_fix=True)
        with self.assertRaises(c.WorkflowError):
            c.launch_job(identity, "execution", self.execute)
        with self.assertRaises(c.WorkflowError):
            manual_continuation.arm_direct(c, task)
        self.execute.assert_not_called()
        self.assertFalse(Path(task["worktree"]["path"]).exists())

    def test_local_uses_approved_criteria_and_one_ordinary_worker(self):
        with mock.patch.object(c, "plan_job") as full:
            task = self.create("adaptive", self.local())
            manual_continuation.poll(c)
        full.assert_not_called()
        self.assertEqual(task["stage"], "execute", task.get("manualContinuation"))
        self.assertEqual(task["plan"]["selectedBy"], "adaptive")
        self.assertEqual(task["plan"]["result"]["acceptance"], ["持续一秒"])
        self.assertNotIn("directorRequirementId", task)
        self.assertFalse(task["git"]["committed"])
        self.assertFalse(task["verification"]["approved"])
        self.assertEqual(task["execution"]["dispatchHistory"][0]["status"], "completed")
        self.execute.assert_called_once()

    def test_actual_discussion_request_includes_routing_only_when_it_can_be_used(self):
        for intent in ("adaptive", "analysis", "direct"):
            payload = fixtures.DirectExecutionModeTests.payload(workflowMode=intent)
            with mock.patch.object(c, "launch_job"), mock.patch.object(c, "start_source_read"):
                identity = c.create_task(payload)["id"]
            for mode in ("prompt", "schema"):
                output = self.root / (intent + "-" + mode + ".json")
                command = ["/test/codex", "exec", "--output-schema", str(c.SCHEMA_ROOT / "discussion.schema.json"),
                           "-o", str(output), "核对现有调用方"]
                with self.subTest(intent=intent, mode=mode), \
                        mock.patch.object(c, "knowledge_request_prompt", side_effect=lambda *args: args[-1]), \
                        mock.patch.object(c.codex_connections, "background_execution_options",
                                          return_value={"structuredOutput":mode, "multiAgent":False}), \
                        mock.patch.object(c.execution_checkpoint, "prepare", side_effect=InterruptedError), \
                        self.assertRaises(InterruptedError):
                    c._run_codex_structured(identity, "discussion", command, self.repo, output)
                schema = json.loads(output.with_suffix(".schema.json").read_text())
                for key in ("properties", "required"):
                    self.assertEqual("plan_routing" in schema[key], intent == "adaptive")

    def test_interrupted_receipt_is_closed_durably_without_replaying_a_paused_task(self):
        task = self.create("adaptive", self.local())
        identity = task["id"]
        with c.mutate_task(identity) as live:
            execution = live["execution"]
            execution["dispatchHistory"][0].update(status="running", finishedAt="")
            execution["automaticRecovery"].update(enabled=False, status="paused")
            execution.update(status="interrupted", phase="implementation")
            live.pop("runtimeObservability", None)
        c.TASKS.clear()
        with mock.patch.object(c, "launch_job") as launch:
            c.load_tasks()
            c.poll_automatic_execution_recovery()
            manual_continuation.poll(c)
        launch.assert_not_called()
        persisted = json.loads(c.task_file(identity).read_text())
        receipt = persisted["execution"]["dispatchHistory"][0]
        self.assertEqual(receipt["status"], "interrupted")
        self.assertTrue(receipt["finishedAt"])
        self.assertFalse(persisted["execution"]["automaticRecovery"]["enabled"])
        self.execute.assert_called_once()

    def test_approval_incomplete_or_unsafe_evidence_requires_full_plan_without_writing(self):
        for kwargs in ({"requirePlanApproval": True}, {"sourceText": "迁移存档并支持覆盖升级"},
                       {"acceptanceMode": "device_after_commit"}, {"title": "调整广告回调归属"},
                       {"sourceText": "先给我看完整方案，等我批准后再做。"},
                       {"sourceText": "兼容老版本存档，改存档读取逻辑。"}):
            with self.subTest(kwargs=kwargs), mock.patch.object(c, "plan_job") as full:
                task = self.create("adaptive", self.local(), **kwargs)
                full.assert_called_once()
                self.assertFalse(director_plan.manual_sheet(task))
                with self.assertRaises(c.WorkflowError):
                    c.prepare_direct_execution(task["id"])
                self.assertFalse(Path(task["worktree"]["path"]).exists())
        self.execute.assert_not_called()

    def test_text_signoff_overrides_a_local_report_and_director_auto_approval(self):
        report = self.local()
        task = {"id": "r", "intake": {"workflowMode": "adaptive"}, "plan": {"status": "idle"},
                "discussion": {"result": report}}
        c.task_rules.update_from_discussion(task, report, "now")
        self.assertTrue(director_plan.manual_sheet(task))
        for phrase in ("先出方案，等我确认后再动代码", "手动审批后再写代码", "先给我看完整方案",
                       "方案需要我审批", "等我确认后再做", "Show me the plan first.",
                       "Wait for my sign-off before implementation.", "Do not code until I approve."):
            with self.subTest(phrase=phrase):
                task["source"] = {"type": "paste", "text": phrase}
                self.assertTrue(director_plan.manual_approval_requested(task))
                self.assertIsNone(director_plan.manual_sheet(task))
                managed = dict(task, directorRequirementId="r", intake={})
                self.assertTrue(director_plan.manual_approval_requested(managed))
                self.assertIsNone(director_plan.sheet(managed))
        task["source"] = {"type": "paste", "text": "修改一个提示文案。"}
        task["discussion"]["messages"] = [{"role": "user", "note": "等我批准再实施。"}]
        self.assertIsNone(director_plan.manual_sheet(task))

    def test_file_or_version_risk_requires_full_plan_without_reading_untrusted_paths(self):
        report = self.local()
        task = {"id": "r", "intake": {"workflowMode": "adaptive"}, "plan": {"status": "idle"},
                "discussion": {"result": report}, "source": {"type": "file", "filePath": "/untrusted/notes.md"}}
        c.task_rules.update_from_discussion(task, report, "now")
        with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("No file reads")), \
                mock.patch.object(Path, "read_text", side_effect=AssertionError("No file reads")):
            self.assertIsNone(director_plan.manual_sheet(task))
        task["source"] = {"type": "link"}
        task["sourceRead"] = {"status": "ready", "snapshot": {"body": "修改一处设置页提示。"}}
        self.assertTrue(director_plan.manual_sheet(task))
        for text in ("兼容老玩家的存档", "调整存档序列化格式", "双端逻辑不同", "需要完整方案",
                     "等我批准后再改", "Migrate legacy save files", "save data compatibility",
                     "Change callback ownership", "cross-platform differences"):
            with self.subTest(text=text):
                task["sourceRead"]["snapshot"]["body"] = text
                self.assertIsNone(director_plan.manual_sheet(task))

    def test_unanswered_question_keeps_grant_without_creating_worktree(self):
        result = self.local()
        result.update(questions=[{"id": "scope", "question": "是否影响所有人？"}], ready_for_plan=False)
        task = self.create("adaptive", result)
        self.assertEqual(task["stage"], "discuss")
        self.assertEqual(task["manualContinuation"]["direct"]["status"], "armed")
        self.assertEqual(c.task_summary(task)["nextActionView"]["action"], "clarify")
        self.execute.assert_not_called()

    def test_expanded_scope_pauses_and_keeps_current_work(self):
        task = {"id": "test", "stage": "execute", "plan": {"mode": "direct"},
                "events": [], "execution": {"automaticRecovery": {"enabled": True},
                                           "checkResults": {"items": []}, "taskChangedFiles": ["hint.py"]}}
        report = {"issues": [{"id": "scope-change", "status": "open", "finding": "需跨模块变更"}]}
        with mock.patch.object(c, "execution_completion_blockers", return_value=["扩大范围"]):
            self.assertTrue(c.hold_incomplete_execution(task, report, {}, [], False))
        self.assertEqual(task["execution"]["taskChangedFiles"], ["hint.py"])
        self.assertFalse(task["execution"]["automaticRecovery"]["enabled"])
        self.assertEqual(workflow_decision.decide(task)["action"], "stop")


class SharedDecisionTests(unittest.TestCase):
    def test_desktop_thread_preserves_analysis_read_only_scope(self):
        for mode, expected in (("analysis", "read-only"), ("adaptive", "workspace-write")):
            client = mock.Mock()
            client.request.return_value = {"thread": {"id": "isolated-test"}}
            with mock.patch.object(c, "AppServerClient", return_value=client), mock.patch.object(c, "CODEX_BIN", "mock"):
                c.create_isolated_codex_app_chat({"intake": {"workflowMode": mode}}, Path.cwd(), force_new=True)
            method, options = client.request.call_args_list[0].args
            self.assertEqual(method, "thread/start")
            self.assertEqual(options["sandbox"], expected)
            self.assertNotIn("turn/start", [item.args[0] for item in client.request.call_args_list])

    def test_rechecks_authority_candidate_and_material_before_a_queued_job_starts(self):
        task = {"id": "task", "stage": "execute", "git": {"digest": "v1"},
                "execution": {"automaticRecovery": {"enabled": True, "generation": "grant", "policy": "until_review_v1"}}}
        claim = workflow_decision.reserve("project", task, "run", "earlier")
        for field, value in (("enabled", False), ("status", "paused"), ("generation", "new")):
            changed = copy.deepcopy(task)
            changed["execution"]["automaticRecovery"][field] = value
            with self.assertRaises(ValueError):
                workflow_decision.start(changed, claim)
        for field, value in (("git", {"digest": "v2"}), ("source", {"text": "改变预期"})):
            with self.assertRaises(ValueError):
                workflow_decision.start({**task, field: value}, claim)
        task["userInputHistory"] = [{"role": "user", "note": "继续执行", "time": "later"}]
        with self.assertRaises(ValueError):
            workflow_decision.reserve("project", task, "duplicate", "later")
        workflow_decision.start(task, claim)
        with self.assertRaises(ValueError):
            workflow_decision.start(task, claim)
        self.assertEqual(claim["status"], "running")
        self.assertTrue(workflow_decision.recover(task, "restart"))
        self.assertFalse(workflow_decision.recover(task, "another-restart"))
        self.assertEqual(claim["finishedAt"], "restart")

    def test_dispatch_identity_persists_and_can_only_retry_after_a_change(self):
        task = {"id": "task", "stage": "execute", "git": {"digest": "v1"},
                "execution": {"automaticRecovery": {"generation": "grant", "policy": "until_review_v1"},
                              "checkResults": {"items": [{"check_id": "a", "scope": "ios", "route": "blocking",
                                                          "reason": "old", "next_step": "independent_review"}]}}}
        first = workflow_decision.reserve("project", task, "dispatch1", "now")
        self.assertEqual(first["action"], "review")
        self.assertEqual(first["checkIds"], ["a"])
        restarted = copy.deepcopy(task)
        workflow_decision.finish(restarted, "dispatch1", "interrupted", "later")
        restarted["execution"]["checkResults"]["items"][0]["reason"] = "new words"
        with self.assertRaises(ValueError):
            workflow_decision.reserve("project", restarted, "replay", "later")
        restarted["git"]["digest"] = "v2"
        retry = workflow_decision.reserve("project", restarted, "dispatch2", "later")
        self.assertEqual(retry["attempt"], 2)
        self.assertFalse(workflow_decision.owns(restarted, first))
        self.assertTrue(workflow_decision.owns(restarted, retry))
        workflow_decision.finish(restarted, "dispatch1", "completed", "much later")
        self.assertEqual(restarted["execution"]["dispatchHistory"][0]["status"], "interrupted")
        self.assertEqual(retry["status"], "queued")
        self.assertNotEqual(workflow_decision.reserve("other", restarted, "another", "later")["key"], retry["key"])


@unittest.skipUnless(shutil.which("node"), "Node.js is required")
class UnifiedUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ui.DirectModeUiTests.setUpClass()
        cls.functions = ui.DirectModeUiTests.functions
        source = (Path(__file__).resolve().parents[1] / "app.js").read_text(encoding="utf-8")
        cls.functions += "\n" + source[source.index("  function renderOutcomeSummary("):source.index("  function renderSteps(")]

    evaluate = ui.DirectModeUiTests.evaluate

    def test_detail_keeps_stale_checks_visible_without_counting_them_as_passed(self):
        setup = """
const canPauseAutomaticRecovery=()=>false;
task.execution={review:{verdict:"pass"},reviewBindingErrors:["旧版本"],checkResults:{items:[
  {route:"passed",check_id:"one",freshness:{status:"current"}},
  {route:"passed",check_id:"two",freshness:{status:"stale"}}]}};
task.nextActionView={owner:"验收人",reason:"请核对",changedInputs:["code_digest","attachments"],
  invalidated:[{id:"two",scope:"iOS",reason:"<检查依据变化>"}]};
"""
        html = self.evaluate("renderOutcomeSummary(task)", setup)
        self.assertIn("审查记录待复核", html)
        self.assertNotIn("审查已通过", html)
        self.assertIn("1 项检查通过", html)
        self.assertIn("two · iOS · &lt;检查依据变化&gt;", html)
        self.assertIn("代码、附件", html)
        self.assertIn("/delivery?project=project&amp;task=task", html)

    def test_sends_intent_instead_of_inheriting_hidden_controls(self):
        setup = "health.features.unifiedIntake=true;ui.workflowMode='analysis';ui.acceptanceMode='device_after_commit';"
        html = self.evaluate("renderInput()", setup)
        self.assertIn("只分析", html)
        self.assertIn("交给 AI 开发", html)
        self.assertIn("/delivery?project=project&amp;intake=1", html)
        self.assertNotIn('id="acceptanceMode"', html)
        self.assertNotIn('id="autoDraftAtIntake"', html)
        body = self.evaluate("(async()=>{await startDiscussion();return posts[0].payload})()", setup)
        self.assertEqual(body["workflowMode"], "analysis")
        self.assertFalse({"autoDraft", "planReviewAt", "acceptanceMode", "requirePlanApproval"} & body.keys())
        body = self.evaluate("(async()=>{await startDiscussion();return posts[0].payload})()",
                             "health.features.unifiedIntake=true;ui.workflowMode='adaptive';ui.requirePlanApproval=true;")
        self.assertTrue(body["requirePlanApproval"])
        self.assertNotIn("autoDraft", body)
        self.assertFalse(self.evaluate("(async()=>{await startDiscussion();return posts})()", "ui.workflowMode='adaptive';"))
