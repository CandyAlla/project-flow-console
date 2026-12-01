import copy
import json
from pathlib import Path
import unittest
from unittest import mock

from codex_output import parse_structured_output
import plan_blueprint
import test_controller as fixtures


def report():
    return {
        "summary": "从原入口检查回调", "delivery_kind": "implementation", "blocking_issues": [],
        "scope": ["只处理迟到回调"], "non_scope": ["旧实验"], "acceptance": ["重复回调不重复发奖"],
        "risks": ["跨日恢复"], "sections": [{"title": "实现", "markdown": "读取 `Ads.cs`。"}],
        "flows": [{"title": "奖励回调", "entry": "callback", "nodes": [
            {"id": "callback", "title": "收到回调", "detail": "检查当前请求", "kind": "decision"},
            {"id": "grant", "title": "发放奖励", "detail": "当前请求尚未发放", "kind": "result"},
            {"id": "skip", "title": "忽略回调", "detail": "保留原状态", "kind": "result"}], "edges": [
            {"source": "callback", "target": "grant", "condition": "当前请求"},
            {"source": "callback", "target": "skip", "condition": "过期请求"}]}],
    }


class PlanBlueprintTests(unittest.TestCase):
    def test_one_response_renders_both_artifacts_and_preserves_graph_semantics(self):
        base = json.loads((Path(__file__).resolve().parents[1] / "schemas" / "plan.schema.json").read_text())
        payload, _ = parse_structured_output(json.dumps(report()), plan_blueprint.schema(base))
        source = copy.deepcopy(payload)
        markdown, html = plan_blueprint.render(payload, "<script>alert(1)</script> {{content}}", "plan.html")
        for text in ("当前请求", "过期请求", "重复回调不重复发奖", "只处理迟到回调"):
            self.assertIn(text, markdown)
            self.assertIn(text, html)
        self.assertIn('href="#flow-1-skip"', html)
        self.assertIn('id="flow-1-skip"', html)
        self.assertIn("{{content}}", html)
        self.assertNotIn("<script>", html)
        self.assertEqual(payload, source)

    def test_unreachable_or_incomplete_branch_cannot_be_published(self):
        payload = report()
        payload["flows"][0]["edges"].pop()
        with self.assertRaisesRegex(ValueError, "分支不完整"):
            plan_blueprint.render(payload, "奖励", "plan.html")

    def test_a_closed_loop_cannot_replace_a_branch_result(self):
        payload = report()
        flow = payload["flows"][0]
        flow["nodes"][2]["kind"] = "step"
        flow["edges"].append({"source": "skip", "target": "skip", "condition": "继续忽略"})
        with self.assertRaisesRegex(ValueError, "无法到达结果"):
            plan_blueprint.render(payload, "奖励", "plan.html")

    def test_companion_includes_the_same_bound_rule_and_review_responsibility(self):
        rules = {"status": "confirmed", "revision": 2, "digest": "a" * 64,
                 "rules": [{"id": "R-1", "statement": "迟到回调不发奖", "applies_to": ["当前任务"],
                            "excludes": ["旧实验"], "expected_behavior": "保留原状态"}],
                 "checks": [{"check_id": "CK-1", "scope": "回调范围", "phase": "implementation",
                             "executor": "independent_review", "required": True, "pass_criteria": "无重复发奖"}]}
        _, html = plan_blueprint.render(report(), "奖励", "plan.html", rules=rules)
        for value in ("迟到回调不发奖", "CK-1", "回调范围", "无重复发奖", "独立 Review", rules["digest"]):
            self.assertIn(value, html)


class PlanBlueprintWorkerTests(unittest.TestCase):
    setUp = fixtures.ControllerTests.setUp
    tearDown = fixtures.ControllerTests.tearDown
    seed_execution_task = fixtures.ControllerTests.seed_execution_task

    def generate(self, model=None):
        server = fixtures.server
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task["plan"]["approved"] = False
        task["plan"]["finalPath"] = ""
        task["discussion"].update(status="ready", threadId="discussion-thread",
                                  result={"ready_for_plan": True, "questions": []})
        task["paths"].update(planRelative="Doc/Plan.md", htmlAbsolute=str(self.root / "plan.html"),
                             htmlRelative=str(self.root / "plan.html"), htmlUrl="/plan.html")
        with mock.patch.dict(server.PROJECT_PROFILE, {"structuredPlan": True}), \
                mock.patch.object(server, "planning_code_context", return_value={}), \
                mock.patch.object(server, "planning_code_context_prompt", return_value=""), \
                mock.patch.object(server, "shared_memory_context", return_value=""), \
                mock.patch.object(server, "HTML_TASK_ROOT", self.root), \
                mock.patch.object(server, "run_planning_read", return_value=(report(), "plan-thread"),
                                  side_effect=model) as run:
            server.plan_job(task_id, {}, "")
        return task_id, task, run

    def test_plan_job_uses_the_pilot_and_publishes_both_local_artifacts(self):
        task_id, task, run = self.generate()
        self.assertIn("不要在 sections 重复", run.call_args.args[-1])
        self.assertNotIn("默认视觉采用", run.call_args.args[-1])
        self.assertEqual(task["plan"]["status"], "ready")
        self.assertIn("重复回调不重复发奖", Path(task["plan"]["draftPath"]).read_text())
        self.assertIn("重复回调不重复发奖", (self.root / "plan.html").read_text())
        with mock.patch.object(fixtures.server, "worktree_preview", return_value="已有工作树"):
            fixtures.server.approve_plan(task_id)
        path = fixtures.server.bind_plan_to_worktree(task, self.repo)
        self.assertIn("重复回调不重复发奖", path.read_text())

    def test_editing_one_artifact_requires_regenerating_the_pair(self):
        task_id, task, _ = self.generate()
        (self.root / "plan.html").write_text("<html>另一个版本</html>")
        with mock.patch.object(fixtures.server, "worktree_preview", return_value="已有工作树"), \
                self.assertRaisesRegex(fixtures.server.WorkflowError, "发布版本已变化"):
            fixtures.server.approve_plan(task_id)
        self.assertFalse(task["plan"]["approved"])

    def test_late_plan_cannot_publish_over_new_user_input(self):
        def revise(task, *args):
            with fixtures.server.mutate_task(task["id"]) as live:
                live["discussion"]["messages"].append({"role": "user", "text": "改变旧用户处理"})
            return report(), "plan-thread"

        with self.assertRaisesRegex(fixtures.server.WorkflowError, "依据已更新"):
            self.generate(revise)
        self.assertFalse((self.root / "plan.html").exists())
