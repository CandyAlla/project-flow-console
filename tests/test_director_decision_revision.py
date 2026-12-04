import copy
import json
from pathlib import Path
import subprocess
import unittest
from unittest import mock

import commit_handoff
import device_acceptance
import director_decision_revision as revision
import director_execution
import server
import task_rules
import test_director_execution as execution_fixture
import test_director_scheduler as scheduler_fixture
import verification_results


class DecisionRevisionTests(unittest.TestCase):
    def setUp(self):
        self.flow = execution_fixture.DirectorExecutionTests()
        self.flow.setUp()
        self.addCleanup(self.flow.doCleanups)

    def change(self, answer):
        self.flow.req["directorGuidance"] = {"decisions": [
            {"question": "首次提示如何记录？", "answer": answer, "choice": "custom"}]}

    def delivered(self, *, committed=True):
        f = self.flow
        self.change("以截图核对首次计时")
        task, criterion = f.local_change_discussion(device_check=True)
        f.advance()
        f.advance()
        f.jobs[-1][1]()
        task = f.idle("verify")
        root = Path(task["worktree"]["path"])
        (root / "timer.py").write_text("FIRST_DISPLAY_DURATION = 1\n")
        (root / "tests").mkdir()
        (root / "tests/test_timer.py").write_text("import unittest\nfrom timer import FIRST_DISPLAY_DURATION\n"
            "class TimerTest(unittest.TestCase):\n    def test_duration(self):\n        self.assertEqual(FIRST_DISPLAY_DURATION, 1)\n")
        if committed:
            f.git("-C", str(root), "add", "timer.py", "tests/test_timer.py")
            f.git("-C", str(root), "commit", "-qm", "timer")
        head = f.git("-C", str(root), "rev-parse", "HEAD")
        task["git"].update(committed=committed, commitId=head if committed else "")
        cases = [{"case_id": f"case-{i}", "rule_ids": ["timer"], "required": True,
                  "steps": ["打开计时器"], "title": f"计时验证{i}", "expected": "一秒后消失"} for i in range(2)]
        verdict = {"verdict": "pass", "findings": [], "verification_gaps": [], "rule_contract_digest": task_rules.current_digest(task)}
        command = "python3 -B -m unittest discover -s tests -p test_timer.py"
        evidence = subprocess.run(command.split(), cwd=root, capture_output=True, text=True, check=True)
        row = {"check_id": "duration", "scope": "新建计时器", "command": command,
               "evidence": evidence.stderr, "status": "passed"}
        context = server.verification_evidence_context(task, root)
        binding = task_rules.check_binding(task, "duration", "新建计时器")
        row["verification_context"] = {**verification_results.context_for_check(context, row, binding=binding), "run_id": "impl"}
        task["execution"].update(status="complete", phase="complete", reviewStatus="complete", review=verdict,
            taskChangedFiles=["timer.py"], result={"outcome": "completed", "manual_cases": cases,
                "verification": [row], "rule_contract_digest": task_rules.current_digest(task)})
        if not committed:
            status = server.git_status(root)
            task["git"].update(status)
            task["execution"].update(
                taskChangedFiles=["timer.py", "tests/test_timer.py"], reviewInputDigest=status["digest"],
                taskChangedFileFingerprints=server.worktree_change_snapshot(root),
                lastCodexRun={"runId": "prior-review", "finishedAt": server.now_iso(), "sessionSlot": "review"})
            task["reviewedCommitCandidate"] = commit_handoff.capture(
                task, status, server.worktree_change_snapshot(root))
            self.assertIsNotNone(task["reviewedCommitCandidate"])
        task["verification"].update(approved=True, checks=[True, True])
        self.change("使用屏幕录像核对首次计时")
        return task, criterion, head

    def test_old_acceptance_and_stale_candidate_cannot_close_new_decision(self):
        task, _, head = self.delivered()
        f = self.flow
        f.advance()
        self.assertEqual(f.jobs[-1][0], revision.JOB)
        self.assertFalse(director_execution._acceptance(server.DEVICE_CONTROLLER, task))
        with self.assertRaisesRegex(server.WorkflowError, "业务决定"):
            server.require_commit_readiness(task)
        with mock.patch.object(server, "run_review", return_value={"verdict": "needs_fix", "findings": [{"title": "须改变显示条件"}]}):
            f.jobs[-1][1]()
        f.idle("verify")
        self.assertEqual(f.advance()["status"], "preparing")
        self.assertEqual(f.jobs[-1][0], "discussion")
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["plan"]["approved"])
        self.assertNotIn("directorDecisionPending", task)
        self.assertEqual(task["worktree"]["base"], head)
        self.assertTrue(task["worktree"]["imported"])
        archive = json.loads(Path(task["directorDecisionHistory"][0]["path"]).read_text())
        self.assertEqual(archive["git"]["commitId"], head)
        self.assertEqual(archive["execution"]["review"]["verdict"], "pass")
        self.assertTrue(archive["verification"]["approved"])
        self.assertIn("已有 Worktree", server.worktree_preview(task))
        f.idle("discuss")
        task["discussion"].update(status="ready", threadId="reopened", result={
            "ready_for_plan": True, "questions": [], "blocking_issues": [], "technical_checks": []})
        self.assertEqual(f.advance()["status"], "preparing")
        self.assertEqual(f.jobs[-1][0], "plan")

    def test_impact_review_preserves_plan_and_reopens_only_affected_checks(self):
        task, criterion, head = self.delivered()
        old_plan = copy.deepcopy(task["plan"])
        f = self.flow
        task.update(acceptanceMode="device_after_commit", acceptancePlatforms=["android", "ios"])
        runs = [{"id": platform, "platform": platform, "status": "passed", "finishedAt": server.now_iso(),
                 "commitId": head, "caseDigest": device_acceptance.case_digest(task),
                 "cases": [{"index": index, "status": "passed", "evidence": [{"type": "screenshot"}]}
                           for index in range(2)]} for platform in task["acceptancePlatforms"]]
        task["deviceAcceptance"] = {"status": "passed", "runs": copy.deepcopy(runs)}
        self.assertTrue(device_acceptance.platform_runs_pass(task, device_acceptance.latest_runs(task), [0, 1]))
        self.assertEqual(f.advance()["status"], "review")
        row = {"change": 0, "case_index": 0, "rule_id": "timer", "plan_quote": criterion,
               "file": "timer.py", "line": 1, "source_quote": "FIRST_DISPLAY_DURATION = 1",
               "acceptance_step": "录像保存首次提示消失前后的画面。"}
        raw = {**task["execution"]["review"], "summary": "显示规则保持一秒，按新要求取证。",
               "decision_impacts": [row, {**row, "change": 1}]}
        for field, value in (("source_quote", "        "), ("line", 2), ("case_index", -1), ("file", "../other")):
            invalid = copy.deepcopy(raw)
            invalid["decision_impacts"][0][field] = value
            self.assertFalse(revision._covered(server.DEVICE_CONTROLLER, task, invalid))
        self.run_impact_review(raw)
        self.assertEqual(task["plan"], old_plan)
        self.assertEqual(task["git"]["commitId"], head)
        self.assertNotIn("directorDecisionPending", task)
        self.assertEqual(task["verification"]["checks"], [False, True])
        self.assertFalse(task["verification"]["approved"])
        self.assertEqual(task["stage"], "verify")
        self.assertEqual(task["deviceAcceptance"]["runs"], runs)
        self.assertEqual(device_acceptance.latest_runs(task), {})
        self.assertFalse(device_acceptance.platform_runs_pass(task, device_acceptance.latest_runs(task), [0, 1]))
        self.assertEqual(task["execution"]["result"]["manual_cases"][0]["steps"][-1], row["acceptance_step"])
        self.assertEqual(task["execution"]["result"]["manual_cases"][1]["steps"], ["打开计时器"])

    def run_impact_review(self, raw):
        real_popen = server.subprocess.Popen
        received = []
        def subprocess_for_review(args, *pos, **kwargs):
            if args[0] != "/test/codex":
                return real_popen(args, *pos, **kwargs)
            schema = json.loads(Path(args[args.index("--output-schema") + 1]).read_text())
            received.append(schema)
            output = Path(args[args.index("-o") + 1])
            result = dict(raw)
            for key in schema["required"]:
                if key not in result and schema["properties"][key].get("type") == "array":
                    result[key] = []
            content = json.dumps(result)
            output.write_text(content)
            events = [{"type": "thread.started", "thread_id": "impact-read-only"},
                      {"type": "item.completed", "item": {"id": "look", "type": "command_execution",
                       "command": "cat timer.py", "exit_code": 0, "aggregated_output": raw["decision_impacts"][0]["source_quote"]}},
                      {"type": "item.completed", "item": {"type": "agent_message", "text": content}},
                      {"type": "turn.completed", "usage": {"input_tokens": 15, "output_tokens": 5}}]
            process = mock.Mock()
            process.stdout = iter(json.dumps(e) + "\n" for e in events)
            process.stderr = iter(())
            process.wait.return_value = 0
            return process
        with mock.patch.object(server, "CODEX_BIN", "/test/codex"), \
                mock.patch.object(server, "codex_process_spec", side_effect=lambda cmd, **kw: (cmd, {})), \
                mock.patch.object(server, "skill_chain_text", return_value="review fixture"), \
                mock.patch.object(server, "shared_memory_context", return_value=""), \
                mock.patch.object(server.codex_connections, "background_execution_options",
                                  return_value={"structuredOutput": "schema", "multiAgent": True}), \
                mock.patch.object(server.subprocess, "Popen", side_effect=subprocess_for_review):
            self.flow.jobs[-1][1]()
        self.assertIn("decision_impacts", received[0]["required"])
        logs = server.TASKS[self.flow.task_id][revision.JOB]["logs"]
        self.assertTrue(any("检查结束" in log["message"] for log in logs), logs)

    def test_uncommitted_amendment_binds_fresh_grant_to_final_review_and_commits(self):
        f = self.flow
        task, criterion, original_head = self.delivered(committed=False)
        task["acceptanceMode"] = "device_after_commit"
        old_review = task["reviewedCommitCandidate"]["review"]
        self.assertEqual(f.advance()["status"], "review")
        row = {"case_index": 0, "rule_id": "timer", "plan_quote": criterion, "file": "timer.py",
               "line": 1, "source_quote": "FIRST_DISPLAY_DURATION = 1", "acceptance_step": "录像保存首次提示消失前后的画面。"}
        self.run_impact_review({**task["execution"]["review"], "summary": "原实现覆盖新决定，需补录像。",
                                "decision_impacts": [{**row, "change": n} for n in range(2)]})
        proof = task["reviewedCommitCandidate"]
        self.assertIsNotNone(proof)
        self.assertNotEqual(proof["review"], old_review)
        self.assertEqual(proof, commit_handoff._proof(task))
        self.assertEqual(task["stage"], "commit")
        f.idle("commit")
        commit_handoff.set_authorization(server.DEVICE_CONTROLLER, task["id"], {
            "enabled": True, "scope": commit_handoff.scope(task), "message": "test: ship new decision"})
        outcome = commit_handoff.advance(server.DEVICE_CONTROLLER, task)
        self.assertEqual(outcome[0], "running", outcome)
        f.jobs[-1][1]()
        self.assertTrue(task["git"]["committed"], task.get("commitOperation"))
        self.assertNotEqual(task["git"]["commitId"], original_head)
        self.assertFalse(task["verification"]["approved"])

    def test_pending_publication_blocks_manual_and_device_acceptance_before_dispatch(self):
        task, _, _ = self.delivered()
        task["verification"]["approved"] = False
        answers = self.flow.req["directorGuidance"]["decisions"]
        c = server.DEVICE_CONTROLLER
        with mock.patch.object(server.director_store, "published_task_decisions", return_value=answers):
            with self.assertRaisesRegex(server.WorkflowError, "业务决定"):
                server.approve_manual_verification(task["id"], [True, True], "已验证")
            with self.assertRaisesRegex(server.WorkflowError, "业务决定"):
                device_acceptance.require_startable(c, task, {})
            with self.assertRaisesRegex(server.WorkflowError, "业务决定"):
                device_acceptance.review(c, task["id"], {"decision": "passed", "note": "旧设备证据"})
            with mock.patch.object(device_acceptance, "platform_runs_pass", return_value=True):
                device_acceptance.recompute(c, task)
        self.assertFalse(task["verification"]["approved"])
        self.assertEqual(task["deviceAcceptance"]["status"], "waiting_decision")

    def test_completed_queue_revisits_only_requirement_with_substantive_answer_change(self):
        q = scheduler_fixture.VersionDispatchTests()
        q.setUp()
        self.addCleanup(q.doCleanups)
        q.settings(enabled=True)
        q.select(q.a, True)
        q.select(q.c, True)
        q.outcomes.update({q.a: "completed", q.c: "completed"})
        q.tick()
        previous = {"question": "覆盖谁？", "answer": "新用户", "choice": "option-1", "consequence": "新装后生效", "requirementIds": [q.a]}
        q.controller.TASKS[q.ids[q.a]] = {"directorGuidance": {"decisions": [previous]}}
        def publish(row):
            q.store.publish_decisions(q.project, q.version, "report", {"q": row},
                expected_revision=q.store.publication(q.project, q.version)["revision"],
                catalog_revision=q.manager.state(q.project)["revision"])
        publish({**previous, "title": "新标题", "choice": "option-0"})
        q.calls.clear()
        q.tick()
        self.assertEqual(q.calls, [])
        publish({**previous, "consequence": "升级玩家也生效"})
        q.tick()
        self.assertEqual([call[0] for call in q.calls], ["A"])

    def test_stopped_review_survives_restart_and_requires_explicit_retry(self):
        f = self.flow
        task, _, _ = self.delivered()
        task["commitAuthorization"] = {"enabled": True, "id": "prior"}
        task["manualContinuation"] = {"execute": {"status": "armed", "id": "old"}}
        self.assertEqual(f.advance()["status"], "review")
        record = task[revision.JOB]
        old_id = record["id"]
        self.assertNotIn("commitAuthorization", task)
        self.assertEqual(task["manualContinuation"]["execute"]["status"], "revoked")
        archive = json.loads(Path(task["directorDecisionHistory"][0]["path"]).read_text())
        self.assertEqual(archive["commitAuthorization"]["id"], "prior")
        revision.control(server.DEVICE_CONTROLLER, f.task_id, "stop", old_id)
        self.assertTrue(record["userPaused"])
        server.task_file(f.task_id).parent.mkdir(parents=True, exist_ok=True)
        server.task_file(f.task_id).write_text(json.dumps(task))
        server.CANCEL_REQUESTED.discard(f.task_id)
        server.load_tasks()
        restarted = server.TASKS[f.task_id]
        self.assertEqual(restarted[revision.JOB]["status"], "interrupted")
        jobs = len(f.jobs)
        self.assertEqual(f.advance()["status"], "blocked")
        self.assertEqual(len(f.jobs), jobs)
        with self.assertRaises(server.WorkflowError):
            revision.control(server.DEVICE_CONTROLLER, f.task_id, "retry", "stale")
        revision.control(server.DEVICE_CONTROLLER, f.task_id, "retry", old_id)
        self.assertEqual(f.advance()["status"], "review")
        self.assertNotEqual(server.TASKS[f.task_id][revision.JOB]["id"], old_id)

    def test_full_amendment_reaches_execution_on_original_commit_and_keeps_both_bound_plans(self):
        f = self.flow
        task, _ = f.local_change_discussion(scope="full")
        server.task_dir(task["id"]).mkdir(parents=True, exist_ok=True)
        discussion = copy.deepcopy(task["discussion"]["result"])
        def full_plan(body):
            self.assertEqual(f.advance()["status"], "preparing")
            self.assertEqual(f.jobs[-1][0], "plan")
            packet = {"markdown": body, "html": "<html><body>流程</body></html>", "blocking_issues": []}
            with mock.patch.object(server, "skill_chain_text", return_value="test"), \
                    mock.patch.object(server, "shared_memory_context", return_value=""), \
                    mock.patch.dict(server.PROJECT_PROFILE, {"structuredPlan": False}), \
                    mock.patch.object(server, "run_planning_read", return_value=(packet, "read-only")):
                f.jobs[-1][1]()
            f.idle("plan")
            self.assertEqual(f.advance()["status"], "preparing")
            self.assertTrue(task["plan"]["approved"])
            self.assertEqual(f.advance()["status"], "preparing")
            f.jobs[-1][1]()
            f.idle("execute")
            self.assertEqual(f.advance()["status"], "running")
            return Path(task["plan"]["finalPath"]), Path(task["plan"]["draftPath"])
        original, draft = full_plan("# 原批准范围\n首次提示保持一秒")
        original_bytes, draft_bytes = original.read_bytes(), draft.read_bytes()
        root = task["worktree"]["path"]
        f.git("-C", root, "add", str(original))
        f.git("-C", root, "commit", "-qm", "original delivery")
        head = f.git("-C", root, "rev-parse", "HEAD")
        f.idle("verify")
        task["git"].update(committed=True, commitId=head)
        task["execution"].update(status="complete", review={"verdict": "pass"})
        task["verification"].update(approved=True)
        self.change("变更首次提示范围")
        self.assertEqual(f.advance()["status"], "preparing")
        self.assertEqual(f.jobs[-1][0], "discussion")
        with mock.patch.object(server, "skill_chain_text", return_value="test"), \
                mock.patch.object(server, "shared_memory_context", return_value=""), \
                mock.patch.object(server, "run_planning_read", return_value=(discussion, "revised")):
            f.jobs[-1][1]()
        f.idle("discuss")
        current, new_draft = full_plan("# 按新决定修订的范围\n核对变更后的首次提示")
        self.assertNotEqual(current, original)
        self.assertNotEqual(new_draft, draft)
        self.assertEqual((original.read_bytes(), draft.read_bytes()), (original_bytes, draft_bytes))
        self.assertEqual(f.git("-C", root, "rev-parse", "HEAD"), head)
        self.assertIn("按新决定", current.read_text())
