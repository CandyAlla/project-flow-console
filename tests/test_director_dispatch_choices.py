import unittest
from unittest import mock

import director_execution
import director_scheduler
import server
import task_manager_analysis as analysis
import test_director_execution as execution_fixture
import test_director_scheduler as queue_fixture
import test_task_manager_analysis as analysis_fixture


class DirectorDispatchChoiceTests(unittest.TestCase):
    wait_for_analysis = analysis_fixture.AnalysisLifecycleTests.wait

    def test_choices_before_enrollment_reach_only_the_affected_agents_after_reanalysis(self):
        flow = execution_fixture.DirectorExecutionTests()
        queue = queue_fixture.VersionDispatchTests()
        for fixture in (flow, queue):
            fixture.setUp()
            self.addCleanup(fixture.doCleanups)
        (flow.repo / "code.py").write_text("VALUE = 1\n")
        flow.git("add", "code.py")
        flow.git("commit", "-qm", "shared entry")
        flow.git("branch", "feature/" + queue.version)
        server.PROJECT_PROFILE["repoRoot"] = queue.profile["repoRoot"] = str(flow.repo)

        def report(requirements, documents, code, context):
            result = analysis_fixture.report(requirements)
            if code.get("dispatchCommit"):
                return result  # The dispatch scan omits the issue the user had answered.
            ids = [queue.a, queue.b]
            result["findings"] = [{"id": "F1", "kind": "code_overlap", "certainty": "confirmed",
                                   "title": "两项需求共用入口", "requirementIds": ids,
                                   "explanation": "两个模式在同一位置处理返回。", "impact": "两边都要核对返回行为。",
                                   "recommendation": "先对齐适用范围。", "evidence": [result["requirementReviews"][0]["evidence"][-1]]}]
            result["decisionBrief"] = {"lead": "确认返回行为。", "deliverySteps": [], "agenda": [{
                "id": "entry", "title": "返回时如何计时", "discussionStage": "first", "requirementIds": ids,
                "findingIds": ["F1"], "reason": "两项改动会碰到同一入口。", "scenario": "玩家重新进入。",
                "knownFacts": [], "deliverable": "记录返回时的计时规则。", "proposal": "建议清零。",
                "decisions": ["重新进入时保留时长吗？"],
                "decisionOptions": [{"decisionIndex": 0, "recommendedIndex": 0, "options": [
                    {"label": "清零计时", "consequence": "从零开始。"},
                    {"label": "保留累计时长", "consequence": "沿用上次计时值。"}]}]}]}
            return result

        service = analysis.AnalysisService(queue.store.manager.root, queue.base, model=report)
        self.addCleanup(service.shutdown)
        scope = {"projectId": queue.project, "version": queue.version}
        first = service.start(queue.profile, queue.state, queue.version)
        # Wait for real snapshot validation and disk persistence. Only the model is a fixture.
        self.service = service
        self.assertEqual(self.wait_for_analysis(first["runId"])["status"], "partial")
        with mock.patch.object(analysis, "get_service", return_value=service):
            page = queue.request(f"analysis?project={queue.project}&version={queue.version}&runId={first['runId']}")
            self.assertEqual(page.status, 200, page.result)
            schedule = queue.request("director/resolve", {**scope, "runId": first["runId"],
                                     "requirementIds": [queue.a, queue.b], "choice": "parallel"})
            self.assertEqual(schedule.status, 200, schedule.result)
            saved = queue.request("director/decisions", {**scope, "runId": first["runId"], "expectedRevision": "",
                                  "decisionDigest": page.result["analysis"]["decisionDigest"],
                                  "answers": {"entry:0": {"choice": "option-1", "note": ""}}})
            self.assertEqual(saved.status, 200, saved.result)
        queue.settings(enabled=True, autoEnroll=True, owner="我")

        def tick():
            director_scheduler.dispatch_version(server.DEVICE_CONTROLLER, queue.store, queue.manager,
                                                queue.project, queue.version, lambda: service, director_execution.advance)
            return {row["requirementId"]: row for row in queue.snapshot()["items"]}

        rows = tick()
        second_id = rows[queue.a]["analysisRunId"]
        self.assertNotEqual(second_id, first["runId"])
        self.assertEqual(self.wait_for_analysis(second_id)["status"], "partial")
        rows = tick()
        for key in (queue.a, queue.b, queue.c):
            self.assertTrue(rows[key]["started"], rows[key]["reason"])

        class CapturedPrompt(Exception):
            pass

        with mock.patch.object(server, "CODEX_BIN", "/test/codex"), \
                mock.patch.object(server, "skill_chain_text", return_value="fixture discussion skill"), \
                mock.patch.object(server, "shared_memory_context", return_value=""), \
                mock.patch.object(server.codex_connections, "background_execution_options",
                                  return_value={"structuredOutput": "schema", "multiAgent": True}), \
                mock.patch.object(server, "codex_process_spec", side_effect=CapturedPrompt) as capture:
            for key in (queue.a, queue.b, queue.c):
                task_id = rows[key]["taskId"]
                with self.assertRaises(CapturedPrompt):
                    server.initial_discussion_job(task_id)
                prompt = capture.call_args.args[0][-1]
                for value in ("保留累计时长", "沿用上次计时值。", "玩家重新进入。", "两个模式在同一位置处理返回。", first["runId"]):
                    self.assertEqual(value in prompt, key in (queue.a, queue.b), (key, value))
                self.assertNotIn("清零计时", prompt)
                if key in (queue.a, queue.b):
                    task = server.TASKS[task_id]
                    self.assertEqual(task["directorGuidance"]["scheduling"][0]["choice"], "parallel")
                    self.assertEqual(task["directorGuidance"]["sourcePriority"], "P1")
