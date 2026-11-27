import copy
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest import mock

import director_acceptance as acceptance
import director_execution
import server
import task_rules
import verification_results


class DirectorAcceptanceTests(unittest.TestCase):
    command = "python3 -B -m unittest discover -s tests -p test_feature.py"
    policy = {"directorUnitTests": True, "policy": "项目允许本地 Python 逻辑检查。"}

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="director-acceptance ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "tests").mkdir()
        self.code = self.root / "feature.py"
        self.code.write_text("default = False\n")
        (self.root / "tests/test_feature.py").write_text(
            "import unittest\nfrom feature import default\nclass Feature(unittest.TestCase):\n"
            "    def test_default(self):\n        self.assertIs(default, True)\n")
        for args in (["init", "-q"], ["add", "."],
                     ["-c", "user.email=fixture@localhost", "-c", "user.name=Fixture", "commit", "-qm", "baseline"]):
            subprocess.run(["git", *args], cwd=self.root, capture_output=True, check=True)
        self.code.write_text("default = True\n")
        criterion = "默认值应为真" + acceptance.MARKER + self.command + "]"
        self.check = {"check_id": "default.enabled", "scope": "初始设置", "rule_ids": ["R-1"],
                      "phase": "implementation", "required": True, "pass_criteria": criterion,
                      "input_dependencies": {"paths": ["feature.py", "tests/test_feature.py"], "complete": True}}
        task = self.task = {"id": "test-task", "directorRequirementId": "r-1", "stage": "verify",
                            "worktree": {"path": str(self.root)}, "source": {"type": "paste", "text": "默认值设为真"},
                            "plan": {"markdown": criterion, "approved": True, "result": {"acceptance": [criterion]}},
                            "verification": {"approved": False, "checks": []}}
        task_rules.update_from_discussion(task, {"rule_contract": {"rules": [
            {"id": "R-1", "statement": "默认值设为真", "expected_behavior": "新的默认值为真",
             "applies_to": [], "excludes": [], "source": "需求正文"}], "checks": [self.check]}}, "now")
        digest = task["plan"]["ruleContractDigest"] = task_rules.plan_binding(task)
        task_rules.confirm(task, "now")
        context = server.verification_evidence_context(task, self.root)
        self.context = context
        row = {"check_id": self.check["check_id"], "scope": self.check["scope"], "command": self.command,
               "evidence": "实施阶段测试输出", "status": "passed"}
        row["verification_context"] = {**verification_results.context_for_check(context, row, binding=self.check), "run_id": "implementation"}
        task["execution"] = {"status": "complete", "reviewStatus": "complete", "taskChangedFiles": ["feature.py"],
                             "taskChangedFileFingerprints": server.worktree_change_snapshot(self.root),
                             "review": {"verdict": "pass", "rule_contract_digest": digest, "findings": [], "verification_gaps": []},
                             "result": {"outcome": "completed", "manual_cases": [], "verification": [row], "rule_contract_digest": digest},
                             "lastCodexRun": {"sessionSlot": "review", "runId": "review", "threadId": "review-thread"}}
        task["knowledgeUsage"] = {"runs": [
            {"id": "implementation", "stage": "execution", "threadId": "impl-thread", "outputApplied": True, "status": "completed"},
            {"id": "review", "stage": "review", "cwd": str(self.root), "threadId": "review-thread", "turnId": "turn",
             "outputApplied": True, "status": "completed"}]}
        setting = mock.patch.object(server, "PROJECT_PROFILE", {"verification": self.policy})
        setting.start()
        self.addCleanup(setting.stop)

    def event(self):
        tested = subprocess.run(shlex.split(self.command), cwd=self.root, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        self.assertEqual(tested.returncode, 0, tested.stdout)
        return {"type": "item.completed", "item": {"id": "command-1", "type": "command_execution",
                "command": "/bin/zsh -lc " + shlex.quote(f"cd {shlex.quote(str(self.root))} && {self.command}"),
                "exit_code": tested.returncode, "aggregated_output": tested.stdout}}

    def apply(self, event):
        acceptance.observe(self.task, "review", event, policy=self.policy)
        acceptance.seal(self.task, self.context, server.commit_business_recheck.requirement_revision(server, self.task))
        return acceptance.assess(server, self.task)

    def test_current_observed_run_can_complete_without_human_approval_then_invalidates(self):
        self.assertEqual(acceptance.assess(server, self.task), "")
        self.assertIn("1 条测试", self.apply(self.event()))
        with mock.patch.dict(server.TASKS, {self.task["id"]: self.task}):
            dispatch = director_execution.advance(server, {"id": "r-1"}, self.task["id"], version="1.0")
        self.assertEqual(dispatch["status"], "completed")
        self.assertIn("1 条测试", dispatch["reason"])
        self.assertEqual(self.task["verification"], {"approved": False, "checks": []})
        self.code.write_text("default = False\n")
        self.assertEqual(acceptance.assess(server, self.task), "")

    def test_zero_skipped_failed_wrong_worktree_wrong_command_and_old_review_cannot_complete(self):
        base = self.event()
        for change in ({"aggregated_output": "Ran 0 tests in 0s\n\nOK"},
                       {"aggregated_output": "Ran 1 test in 0s\n\nOK (skipped=1)"},
                       {"exit_code": 1}, {"command": "echo 'Ran 1 test in 1s\nOK'"},
                       {"command": f"cd /tmp && {self.command}"}, {"command": self.command}):
            with self.subTest(change=change):
                self.task["knowledgeUsage"]["runs"][-1].pop("directorTests", None)
                self.assertEqual(self.apply({**base, "item": {**base["item"], **change}}), "")
        self.task["knowledgeUsage"]["runs"][-1]["threadId"] = "impl-thread"
        self.task["execution"]["lastCodexRun"]["threadId"] = "impl-thread"
        self.assertEqual(self.apply(base), "")

    def test_app_server_scopes_to_current_thread_and_turn_no_overriding_a_failed_test(self):
        real = self.event()["item"]
        item = {"id": "cmd", "type": "commandExecution", "command": self.command, "cwd": str(self.root),
                "exitCode": 0, "aggregatedOutput": real["aggregated_output"]}
        event = {"method": "item/completed", "params": {"threadId": "review-thread", "turnId": "wrong", "item": item}}
        self.assertEqual(self.apply(event), "")
        event["params"]["turnId"] = "turn"
        item["exitCode"] = 1
        self.assertEqual(self.apply(event), "")
        item.update(exitCode=0, id="retry")
        self.assertEqual(self.apply(event), "")
        self.task["knowledgeUsage"]["runs"][-1].pop("directorTests")
        self.assertIn("1 条测试", self.apply(event))

    def test_policy_manual_gaps_missing_evidence_and_rule_changes_keep_acceptance_open(self):
        self.assertTrue(acceptance.allows_empty_cases(self.task, self.policy))
        logic_only = {"policy": "默认 AI 只做逻辑验证；编译和 Unity 运行由用户执行。"}
        self.assertTrue(acceptance.allows_empty_cases(self.task, logic_only))
        self.assertIn("间接启动编译、Unity 或设备", acceptance.review_instruction(self.task, logic_only))
        self.assertFalse(acceptance.allows_empty_cases(self.task, {"policy": "所有用例由人工运行"}))
        self.assertFalse(acceptance.allows_empty_cases(self.task, {"directorUnitTests": "yes"}))
        self.assertIn("1 条测试", self.apply(self.event()))
        for target, field, value in [
            ("review", "verification_gaps", ["玩家体验需验证"]), ("result", "manual_cases", [{"required": True}]),
            ("result", "verification", []), ("result", "rule_contract_digest", "obsolete"),
            ("review", "findings", [{"title": "断言只检查结构"}]),
        ]:
            with self.subTest(field=field):
                altered = copy.deepcopy(self.task)
                altered["execution"][target][field] = value
                self.assertEqual(acceptance.assess(server, altered), "")
        self.task["plan"]["result"]["acceptance"].append("需实际观察动画")
        self.assertFalse(acceptance.allows_empty_cases(self.task, self.policy))
        self.assertEqual(acceptance.assess(server, self.task), "")
        case, plan_gap = acceptance.fallback_cases(self.task)
        self.assertEqual(case["rule_ids"], ["R-1"])
        self.assertIn(self.command, case["steps"][0])
        self.assertIn("动画", plan_gap["expected"])
