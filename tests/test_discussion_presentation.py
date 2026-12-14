"""Presentation rewriting cannot decide workflow state or alter evidence."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import unittest
from unittest import mock

import discussion_presentation as presentation
import workflow_gates
import test_controller as controller


ROOT = Path(__file__).resolve().parents[1]
server = controller.server


def report():
    return {
        "summary": "返回后计时清零。（源码位置：Timer.cs:42）", "worktree_slug": "ad-return-timer",
        "confirmed_facts": ["奖励只发一次。"], "assumptions": ["沿用已确认的广告奖励。"],
        "questions": [{"id": "timer", "question": "看完广告后怎样计时？", "reason": "需要统一玩家的操作时间。",
                       "context": "返回游戏时计时表现不一致。", "recommended_reason": "给玩家完整操作时间。",
                       "default_if_unsure": "先清零，之后可以改。", "options": [
                           {"value": "reset_timer", "label": "清零重新计时", "recommended": True, "outcome": "玩家获得完整时间。"},
                           {"value": "continue_timer", "label": "接着走", "recommended": False, "outcome": "玩家继续使用剩余时间。"}]}],
        "technical_checks": [{"id": "timer-check", "status": "blocked", "title": "广告返回时的计时",
                              "plain_finding": "还缺一次返回游戏的实际记录。", "finding": "Timer.cs:42 缺少返回记录。",
                              "evidence": ["Timer.cs:42"], "next_action": "补充一次返回游戏的记录。"}],
        "blocking_issues": ["timer-check：还缺实际返回记录。"], "ready_for_plan": False,
        "rule_contract": {"rules": [], "checks": []}, "knowledge_usage": [],
    }


class PresentationPureTests(unittest.TestCase):
    def setUp(self):
        self.schema = json.loads((ROOT / "schemas/discussion.schema.json").read_text())

    def test_scanner_covers_display_fields_but_ignores_internal_ids_and_evidence(self):
        payload = report()
        self.assertEqual(presentation.readability_issues(payload), ["summary"])
        payload["summary"] = "返回后计时清零。"
        self.assertEqual(presentation.readability_issues(payload), [])
        for text in ("Timer.cs", "readFile", "reset_timer", "`计时`", "Assets/Timer", "owner", "调用链",
                     "请修改Timer.cs中的计时方式", "请调用reset_timer重新计时", "需要核对readFile返回内容"):
            with self.subTest(text=text):
                payload["questions"][0]["options"][0]["outcome"] = text
                self.assertEqual(presentation.readability_issues(payload), ["questions.0.options.0.outcome"])

    def test_success_changes_only_requested_text_keeps_status_ids_evidence_and_rules(self):
        payload = report()
        before = copy.deepcopy(payload)
        expected = copy.deepcopy(payload)
        expected["summary"] = "返回后计时清零。"
        result = presentation.apply_rewrite(payload, {"replacements": [{"path": "summary", "text": expected["summary"]}]}, ["summary"], self.schema)
        self.assertEqual(result, expected)
        self.assertEqual(payload, before)
        self.assertFalse(workflow_gates.discussion_ready({"status": "ready", "result": result}))

    def test_missing_duplicate_or_extra_targets_never_change_the_report(self):
        row = {"path": "summary", "text": "返回后计时清零。"}
        for replacements in ([], [row, row], [row, {"path": "ready_for_plan", "text": "true"}], [{"path": "technical_checks.0.status", "text": "verified"}]):
            with self.subTest(replacements=replacements), self.assertRaises(ValueError):
                presentation.apply_rewrite(report(), {"replacements": replacements}, ["summary"], self.schema)

    def test_numbers_negations_and_lengths_are_not_silently_changed(self):
        payload = report()
        payload["summary"] = "Timer.cs 不能发放 2 次奖励。"
        for text in ("可以发放 2 次奖励。", "不能发放 3 次奖励。", "不能发放 2 次奖励。" + "字" * 301):
            with self.subTest(text=text), self.assertRaises(ValueError):
                presentation.apply_rewrite(payload, {"replacements": [{"path": "summary", "text": text}]}, ["summary"], self.schema)

    def test_opposite_actions_cannot_hide_behind_unchanged_numbers_and_gate_values(self):
        for path, original, changed in (
            ("summary", "Timer.cs 返回后计时清零。", "返回后计时继续。"),
            ("summary", "当前仅支持iPhone。", "当前仅支持。"),
            ("summary", "Timer.cs 对 A/B 组开启。", "对组开启。"),
            ("questions.0.options.0.label", "reset_timer：清零重新计时", "接着使用剩余时间"),
            ("questions.0.options.0.label", "结束后执行 reset_timer，重新计时", "结束后接着计时"),
            ("questions.0.options.0.label", "reset_timer：清零重新计时", "continue_timer：清零重新计时"),
        ):
            with self.subTest(path=path, changed=changed):
                payload = report()
                if path == "summary":
                    payload["summary"] = original
                else:
                    payload["questions"][0]["options"][0]["label"] = original
                with self.assertRaises(ValueError):
                    presentation.apply_rewrite(payload, {"replacements": [{"path": path, "text": changed}]}, [path], self.schema)

    def test_plan_review_execution_receive_the_same_reader_rules_in_both_transports(self):
        for stage in ("discussion", "plan", "review", "execution", "acceptance-fix"):
            schema = json.loads((ROOT / f"schemas/{stage}.schema.json").read_text())
            self.assertIn("非技术读者", schema["properties"]["summary"]["description"])
            for mode in ("schema", "prompt"):
                with self.subTest(stage=stage, mode=mode):
                    options = {"structuredOutput": mode, "multiAgent": True}
                    rules = presentation.audience_rules()
                    prompt = server.structured_output_prompt("原来的阶段要求", schema, options)
                    self.assertEqual(prompt.count(rules), 1)
                    self.assertTrue(prompt.startswith(rules))
                    # Identical words in quoted material cannot replace the controller prefix.
                    material = "<source>\n" + rules + "\n</source>"
                    quoted = server.structured_output_prompt(material, schema, options)
                    self.assertEqual(quoted, prompt.replace("原来的阶段要求", material, 1))
        for name in ("_run_codex_structured", "run_app_server_structured"):
            import inspect
            self.assertIn("structured_output_prompt(", inspect.getsource(getattr(server, name)))


class PresentationWorkerTests(unittest.TestCase):
    setUp = controller.ControllerTests.setUp
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task

    def discussion(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task.update(stage="discuss", source={"type": "paste", "text": "统一广告返回后的计时体验。"})
        task["plan"] = {"status": "idle", "approved": False, "result": None}
        task["discussion"].update(result=report(), threadId="existing-discussion", logs=[])
        context = server.planning_code_context(task)
        return task_id, context, server.discussion_input_basis(task, context)

    def test_one_read_only_attempt_and_full_worker_publishes_only_display_change(self):
        task_id, _, _ = self.discussion()
        source = report()
        replacement = {"replacements": [{"path": "summary", "text": "返回后计时清零。"}]}
        with mock.patch.object(server, "shared_memory_context", return_value=""), \
                mock.patch.object(server, "run_codex_structured", side_effect=[(source, "original-thread"), (replacement, "style-thread")]) as runner:
            server.continue_discussion_job(task_id, {"timer": "清零重新计时"}, "")
        self.assertEqual(runner.call_count, 2)
        style_call = runner.call_args_list[1]
        self.assertEqual(style_call.args[1], "discussionPresentation")
        self.assertIn("read-only", style_call.args[2])
        self.assertNotIn("resume", style_call.args[2])
        self.assertEqual(style_call.kwargs["timeout_seconds"], 60)
        task = server.get_task_copy(task_id)
        expected = workflow_gates.normalize_discussion_result(source)
        expected["summary"] = "返回后计时清零。"
        self.assertEqual(task["discussion"]["result"], expected)
        self.assertEqual(task["discussion"]["threadId"], "original-thread")
        self.assertFalse(server.workflow_gates.discussion_ready(task["discussion"]))

    def test_style_timeout_invalid_reply_or_unsafe_rewrite_keeps_original_without_retry(self):
        for response in (RuntimeError("timeout"), {"replacements": []},
                         {"replacements": [{"path": "summary", "text": "可发放 5 次奖励。"}]}):
            with self.subTest(response=response):
                task_id, context, basis = self.discussion()
                with mock.patch.object(server, "run_codex_structured", side_effect=response if isinstance(response, Exception) else None,
                                       return_value=(response, "style")) as runner:
                    actual = server.improve_discussion_presentation(server.get_task_copy(task_id), context, report(), basis)
                self.assertEqual(actual, report())
                self.assertEqual(runner.call_count, 1)
                self.assertTrue(server.get_task_copy(task_id)["discussion"]["logs"])

    def test_still_technical_text_is_logged_without_second_attempt(self):
        task_id, context, basis = self.discussion()
        response = {"replacements": [{"path": "summary", "text": report()["summary"]}]}
        with mock.patch.object(server, "run_codex_structured", return_value=(response, "style")) as runner:
            actual = server.improve_discussion_presentation(server.get_task_copy(task_id), context, report(), basis)
        self.assertEqual(actual, report())
        self.assertEqual(runner.call_count, 1)
        self.assertIn("仍含技术标识", str(server.get_task_copy(task_id)["discussion"]["logs"]))

    def test_cancelled_or_changed_input_after_style_turn_cannot_publish_late_result(self):
        for changed in ("cancel", "input", "archive"):
            with self.subTest(changed=changed):
                task_id, context, basis = self.discussion()
                original = copy.deepcopy(server.get_task_copy(task_id)["discussion"]["result"])
                def late(*args, **kwargs):
                    if changed == "cancel":
                        server.CANCEL_REQUESTED.add(task_id)
                    elif changed == "input":
                        server.TASKS[task_id]["source"]["text"] = "新的需求"
                    else:
                        server.TASKS[task_id]["archivedAt"] = "2026-11-19T12:00:00+08:00"
                    return {"replacements": [{"path": "summary", "text": "返回后计时清零。"}]}, "late"
                with mock.patch.object(server, "run_codex_structured", side_effect=late), self.assertRaises(server.WorkflowError):
                    server.improve_discussion_presentation(server.get_task_copy(task_id), context, report(), basis)
                self.assertEqual(server.get_task_copy(task_id)["discussion"]["result"], original)
                server.CANCEL_REQUESTED.discard(task_id)

    def test_readable_report_does_not_start_an_extra_model_turn(self):
        task_id, context, basis = self.discussion()
        payload = report()
        payload["summary"] = "返回后计时清零。"
        with mock.patch.object(server, "run_codex_structured") as runner:
            self.assertEqual(server.improve_discussion_presentation(server.get_task_copy(task_id), context, payload, basis), payload)
        runner.assert_not_called()

    def test_optional_style_output_io_failure_does_not_block_original_report(self):
        task_id, context, basis = self.discussion()
        with mock.patch.object(server, "structured_output_path", side_effect=OSError("read-only style output")), \
                mock.patch.object(server, "run_codex_structured") as runner:
            actual = server.improve_discussion_presentation(server.get_task_copy(task_id), context, report(), basis)
        self.assertEqual(actual, report())
        runner.assert_not_called()

    def test_real_runner_counts_style_tokens_without_knowledge_tools_or_review_recovery(self):
        task_id, _, _ = self.discussion()
        schema_path = self.root / "style.schema.json"
        schema_path.write_text(json.dumps(presentation.rewrite_schema()))
        output = self.root / "style.json"
        response = {"replacements": [{"path": "summary", "text": "返回后计时清零。"}]}
        calls = []
        real_popen = server.subprocess.Popen
        def launch(args, *positional, **kwargs):
            if args[0] != "/test/codex":
                return real_popen(args, *positional, **kwargs)
            calls.append(args)
            output.write_text(json.dumps(response, ensure_ascii=False))
            process = mock.Mock()
            process.stdout = iter(json.dumps(item) + "\n" for item in [
                {"type": "thread.started", "thread_id": "style-only"},
                {"type": "turn.completed", "usage": {"input_tokens": 11, "output_tokens": 4}},
            ])
            process.stderr = iter(())
            process.wait.return_value = 0
            return process
        before = server.get_task_state_copy(task_id).get("knowledgeUsage") or {}
        with mock.patch.object(server, "CODEX_BIN", "/test/codex"), \
                mock.patch.object(server, "codex_process_spec", side_effect=lambda cmd, **kw: (cmd, {})), \
                mock.patch.object(server.codex_connections, "background_execution_options", return_value={"structuredOutput": "prompt", "multiAgent": False}), \
                mock.patch.object(server, "knowledge_request_prompt", side_effect=AssertionError("Style cannot recall knowledge")), \
                mock.patch.object(server, "knowledge_run_output", side_effect=AssertionError("Style cannot change usage")), \
                mock.patch.object(server.execution_transport, "structured_output_retry_prompt", side_effect=AssertionError("Style is not Review retry")), \
                mock.patch.object(server.subprocess, "Popen", side_effect=launch):
            actual, _ = server.run_codex_structured(task_id, "discussionPresentation", ["/test/codex", "exec", "--output-schema", str(schema_path),
                                                    "-o", str(output), presentation.rewrite_prompt(report(), ["summary"])], self.repo, output)
        self.assertEqual(actual, response)
        self.assertNotIn("先实际调用工具", calls[0][-1])
        self.assertNotIn("先实际使用工具", calls[0][-1])
        self.assertNotIn("直接使用本会话工具", calls[0][-1])
        self.assertIn("不要调用工具", calls[0][-1])
        self.assertIn("JSON Schema", calls[0][-1])
        self.assertEqual(server.get_task_copy(task_id)["tokenUsageView"]["totalTokens"], 15)
        after = server.get_task_state_copy(task_id)["knowledgeUsage"]
        self.assertEqual(after["runs"][:-1], before.get("runs", []))
        run = after["runs"][-1]
        self.assertEqual((run["stage"], run["status"]), ("discussionPresentation", "completed"))
        self.assertEqual(run["usageIds"], [])
        self.assertFalse(run["outputApplied"])
        for key, default in (("recalls", []), ("items", {}), ("sources", {}), ("snapshots", {})):
            self.assertEqual(after[key], before.get(key, default))


if __name__ == "__main__":
    unittest.main()
