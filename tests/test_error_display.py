from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


APP_PATH = Path(__file__).resolve().parents[1] / "app.js"
NODE_BIN = shutil.which("node")


@unittest.skipUnless(NODE_BIN, "Node.js is required to execute frontend regression tests")
class ErrorDisplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        source = APP_PATH.read_text(encoding="utf-8")
        names = (
            "escapeHTML", "formatTime", "currentStageId", "callout", "sectionError",
            "eventLogDetails", "handoffTimingDetails", "hasSourceReadStep", "sourceReadyForDiscussion",
            "renderDiscuss", "renderDiscussionContent", "discussionBlockingIssues", "discussionHasBlockers", "discussionReadyForPlan", "renderTechnicalChecks", "estimateProgress", "renderProgress",
            "renderTaskRuleContract", "textItems", "visibleDiscussionQuestions",
            "renderSourceConfiguration", "sourceConfigurationLocked", "parseSourceUrls", "sourceUrls", "isLarkLink",
        )
        functions = []
        for name in names:
            match = re.search(rf"^  function {name}\([^\n]*\) \{{.*?^  \}}", source, re.MULTILINE | re.DOTALL)
            if match is None:
                raise AssertionError(f"Missing app function: {name}")
            functions.append(match.group())
        cls.functions = "\n".join(functions)

    def render(self, expression: str, task: dict, module: str = "flow", stage: str = "discuss") -> str:
        script = """
const input = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const task = input.task;
const ui = input.ui;
const busy = false;
const stages = ["input", "discuss", "plan", "worktree", "execute", "verify", "commit", "bugfix", "knowledge"].map(id => ({ id }));
""" + self.functions + f"\nprocess.stdout.write(JSON.stringify({expression}));\n"
        result = subprocess.run(
            [NODE_BIN, "-e", script],
            input=json.dumps({"task": {"maxStageIndex": 8, **task}, "ui": {"module": module, "viewStage": stage}}),
            text=True, capture_output=True, check=True,
        )
        return json.loads(result.stdout)

    def test_failed_discussion_keeps_logs_after_active_job_clears_and_sorts_by_time(self) -> None:
        task = {
            "activeJob": None,
            "events": [{"time": "2026-09-08T11:13:02+08:00", "message": "Failure recorded"}],
            "discussion": {"logs": [
                {"time": "2026-09-08T11:13:00+08:00", "message": "First event"},
                {"time": "2026-09-08T03:13:01Z", "message": "Missing environment variable"},
            ]},
        }
        html = self.render("eventLogDetails()", task)
        self.assertLess(html.index("Failure recorded"), html.index("Missing environment variable"))
        self.assertLess(html.index("Missing environment variable"), html.index("First event"))

    def test_logs_follow_viewed_stage_and_module_while_other_job_runs(self) -> None:
        task = {"activeJob": "ask"}
        for name in ("discussion", "plan", "worktree", "execution", "ask", "knowledge"):
            task[name] = {"logs": [{"message": f"{name} detail"}]}
        for module, stage, selected in (
            ("flow", "discuss", "discussion"), ("flow", "plan", "plan"),
            ("flow", "worktree", "worktree"), ("flow", "execute", "execution"),
            ("flow", "verify", "execution"), ("flow", "bugfix", "execution"),
            ("flow", "knowledge", "knowledge"), ("ask", "execute", "ask"),
            ("knowledge-center", "execute", "knowledge"),
        ):
            with self.subTest(module=module, stage=stage):
                html = self.render("eventLogDetails()", task, module, stage)
                self.assertIn(f"{selected} detail", html)
                for name in task.keys() - {"activeJob", selected}:
                    self.assertNotIn(f"{name} detail", html)

    def test_latest_error_is_kept_when_more_than_thirty_logs_share_a_timestamp(self) -> None:
        timestamp = "2026-09-08T11:13:01+08:00"
        logs = [{"time": timestamp, "message": f"Older progress {index:02d}"} for index in range(35)]
        logs.append({"time": timestamp, "kind": "error", "message": "Latest concrete failure"})
        task = {"activeJob": None, "discussion": {"logs": logs}}

        html = self.render("eventLogDetails()", task)

        self.assertEqual(html.count('class="event-row"'), 30)
        self.assertIn("Latest concrete failure", html)
        self.assertLess(html.index("Latest concrete failure"), html.index("Older progress 34"))
        self.assertNotIn("Older progress 00", html)

    def test_timing_distinguishes_live_queue_completed_calls_and_manual_wait(self) -> None:
        task = {"activeJob": "execution", "knowledgeUsage": {"runs": [
            {"id": "dev", "stage": "execution", "timing": {"segments": {"active_call_ms": 10000}}},
            {"id": "review", "stage": "review", "timing": {"segments": {"active_call_ms": 65000}}},
        ]}, "runtimeObservability": {
            "active": {"job": "execution", "state": "queued", "queuedAt": "2026-11-27T10:00:00+08:00"},
            "history": [{"job": "execution", "finishedAt": "2026-11-27T09:30:00+08:00",
                         "runIds": ["dev", "review"],
                         "segments": {"queue_wait_ms": 3000, "active_call_ms": 75000,
                                      "controller_handling_ms": 8000}, "unattributedMs": 5000}],
            "waitHistory": [{"reason": "plan_approval", "durationMs": 120000,
                             "endedAt": "2026-11-27T09:32:00+08:00"}],
        }}
        html = self.render("eventLogDetails()", task)
        for label in ("查看耗时分布", "实施和审查 · 排队中", "Codex 调用 1 分 15 秒",
                      "实施与定向返修 · 1 轮 · 0 分 10 秒", "独立 Review · 1 轮 · 1 分 5 秒",
                      "未归因 0 分 5 秒", "等待批准方案 · 2 分 0 秒"):
            self.assertIn(label, html)
        self.assertNotIn("查看耗时分布", self.render("eventLogDetails()", {}))

    def test_timing_displays_net_call_and_combined_exclusions(self) -> None:
        task = {"knowledgeUsage": {"runs": [{"id": "dev", "stage": "execution", "timing": {
            "segments": {"active_call_ms": 20000}, "netSegments": {"active_call_ms": 10000},
        }}, {"id": "failed", "timing": {"disconnectDetectedAt": "2026-11-27T09:30:00+08:00"}}]}, "runtimeObservability": {"history": [{
            "job": "execution", "runIds": ["dev", "failed"], "excludedMs": 10000,
            "segments": {"active_call_ms": 20000}, "netSegments": {"active_call_ms": 10000},
            "observedExclusions": {"host_sleep_ms": 7000, "disconnect_ms": 7000},
        }], "waitHistory": [{"reason": "disconnect_retry_scheduled", "durationMs": 2000,
                             "endedAt": "2026-11-27T09:32:00+08:00"}]}}
        html = self.render("eventLogDetails()", task)
        self.assertIn("Codex 调用 0 分 10 秒", html)
        self.assertIn("已扣除 0 分 10 秒（主机睡眠 0 分 7 秒 · 观察到的重连等待 0 分 7 秒）", html)
        self.assertIn("断线后等待重试 · 0 分 2 秒", html)
        self.assertIn("有 1 轮调用检测到断线，时长未知", html)
        self.assertNotIn("Codex 调用 0 分 20 秒", html)

    def test_handoff_timing_keeps_rounds_and_unknown_sleep_distinct(self) -> None:
        item = {"checkId": "CK-REVIEW", "scope": "入口 <核查>", "producer": "independent_review",
                "source": "recorded", "codeVersion": "new-candidate",
                "detectedAt": "2026-12-01T21:25:07+08:00", "dispatchedAt": "2026-12-01T21:25:37+08:00",
                "evidenceReadyAt": "2026-12-01T21:37:35+08:00", "resumedAt": "2026-12-01T21:37:55+08:00",
                "segments": {"dispatch": {"wallMs": 30000, "awakeMs": 30000, "sleepMs": 0},
                             "collection": {"wallMs": 718000, "awakeMs": 718000, "sleepMs": 0},
                             "resume": {"wallMs": 20000, "awakeMs": 20000, "sleepMs": 0}}}
        old = {**item, "source": "historical", "codeVersion": "old-candidate", "resumedAt": None,
               "segments": {"dispatch": {"wallMs": 30000, "awakeMs": 0, "sleepMs": 30000},
                            "collection": {"wallMs": 718000, "awakeMs": None, "sleepMs": None}}}
        html = self.render("eventLogDetails()", {"id": "task-key", "handoffTimingView": {"items": [item, old]}})
        self.assertIn("阻塞交接计时 · 2 条记录", html)
        self.assertIn("task-key", html)
        _, first, second = html.split('<article class="handoff-round">')
        for text in ("CK-REVIEW", "入口 &lt;核查&gt;", "独立审查", "new-candidate", "30 秒", "11 分 58 秒", "20 秒",
                     item["detectedAt"], item["dispatchedAt"], item["evidenceReadyAt"], item["resumedAt"]):
            self.assertIn(text, first)
        for text in ("历史记录还原", "old-candidate", "<dd>0 秒</dd>", "已扣休眠 30 秒", "休眠记录不足",
                     "墙钟经过 11 分 58 秒", "缺少时间点", "<dt>恢复执行</dt><dd>未记录</dd>"):
            self.assertIn(text, second)
        self.assertNotIn("<核查>", html)
        self.assertNotIn("阻塞交接计时", self.render("eventLogDetails()", {"id": "empty", "handoffTimingView": {"items": []}}))

    def test_running_plan_shown_on_discussion_page_keeps_plan_logs(self) -> None:
        task = {
            "activeJob": "plan",
            "plan": {"status": "running", "logs": [{"message": "Plan detail"}]},
            "discussion": {"status": "ready", "logs": [{"message": "Old discussion detail"}]},
        }
        html = self.render("renderDiscuss()", task)
        details = html.split("<details>", 1)[1]
        self.assertIn("Plan detail", details)
        self.assertNotIn("Old discussion detail", details)

    def test_legacy_exit_code_uses_latest_actionable_error_and_escapes_html(self) -> None:
        task = {"activeJob": None, "discussion": {
            "status": "error", "error": "codex exec 退出码 1",
            "logs": [
                {"kind": "error", "message": "Earlier error"},
                {"kind": "error", "message": "Missing environment variable: <CODEX_NEWAPI_KEY>."},
                {"kind": "error", "message": "Codex 返回失败事件。"},
                {"kind": "info", "message": "Unrelated progress"},
            ],
        }}
        html = self.render("renderDiscuss()", task).split("</section>", 1)[0]
        self.assertIn("Missing environment variable: &lt;CODEX_NEWAPI_KEY&gt;.", html)
        self.assertNotIn("<CODEX_NEWAPI_KEY>", html)
        self.assertNotIn("Earlier error", html)
        self.assertNotIn("codex exec 退出码", html)

    def test_concrete_error_is_preserved_and_placeholder_logs_do_not_replace_exit_code(self) -> None:
        for error, logs in (
            ("Current specific failure", [{"kind": "error", "message": "Earlier specific failure"}]),
            ("codex exec 退出码 2", [{"kind": "error", "message": "Codex 返回失败事件。"}]),
            ("codex exec 退出码 1", [{"kind": "info", "message": "Reading facts"}]),
        ):
            with self.subTest(error=error, logs=logs):
                task = {"discussion": {"error": error, "logs": logs}}
                self.assertEqual(self.render("sectionError(task.discussion)", task), error)


if __name__ == "__main__":
    unittest.main()
