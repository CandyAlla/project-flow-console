import copy
import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import reviewed_external_diagnostics as diagnostics
from test_save_upgrade_checks import SCANNER_FIXTURE


class ReviewedDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.key = "TEST_Preexisting"
        self.error = diagnostics.OVERLAP + self.key + "(iOS)"
        pinned = "# audited inventory checker fixture"
        self.write(diagnostics.INVENTORY, pinned)
        self.write("ProjectSettings/ProjectSettings.asset", "symbols")
        self.owner = diagnostics.AB_DIR + "/ABTestMgr.Pawdoku.Ios.cs"
        self.write(self.owner, 'public const string TEST_Preexisting = "TEST_Preexisting";\n'
                   'AssignBinaryIosCommercializationExperiment(TEST_Preexisting, old, newValue);\n'
                   'private void AssignBinaryIosCommercializationExperiment(string testKey)\n'
                   '{\n    if (Random.value < 0.5) SetAbTestGroup(testKey, A);\n}')
        self.write(diagnostics.AB_DIR + "/ABTestMgr.Pawdoku.Finalized.cs",
                   'new(TEST_Preexisting, FinalizedExperimentStatus.FullRollout, ABGroup.B, '
                   'FinalizedExperimentAudience.AllUsers, FinalizedExperimentPlatform.Ios)')
        self.write(diagnostics.save_upgrade_checks.SCANNER, SCANNER_FIXTURE)
        self.write("Assets/State.cs", "class State {}")
        self.write("fixture.json", "{}")
        self.base = self.commit()
        self.write("Assets/State.cs", "class State { void Save() { PlayerPrefs.SetInt(); } }")
        self.head = self.commit()
        with_hash = mock.patch.object(diagnostics, "INVENTORY_SHA256", hashlib.sha256(pinned.encode()).hexdigest())
        with_hash.start()
        self.addCleanup(with_hash.stop)
        trust = mock.patch.object(diagnostics.save_upgrade_checks, "TRUSTED_SCANNER_SHA256",
                                  {hashlib.sha256(SCANNER_FIXTURE.encode()).hexdigest()})
        trust.start()
        self.addCleanup(trust.stop)
        basis = {"worktree": str(self.root), "head": self.head, "code_digest": "git", "plan_digest": "plan"}
        run = {"sessionSlot": "blockerRecheck", "runId": "run", "threadId": "thread", "finishedAt": "now",
               "toolCompletions": 3, "commandExecutions": []}
        recheck = {"run": run, "baseline": basis, "result": {"checks": []}}
        self.case = {"title": "升级验收", "required": True, "precondition": "准备真实旧包。",
                     "steps": ["保留数据执行跳版本及连续覆盖升级；不能卸载重装代替。"],
                     "expected": "原有进度保持。", "failure_signals": ["丢失进度。"]}
        self.task = {"worktree": {"path": str(self.root)},
                     "knowledgeUsage": {"runs": [{"stage": "blocker-recheck", "status": "completed",
                                                  "id": "run", "threadId": "thread", "outputApplied": True}]},
                     "execution": {"result": {"manual_cases": [self.case]}, "blockerRecheck": recheck}}
        self.rows = []
        inventory = "python3 -B " + diagnostics.INVENTORY
        for check_id, code, command in (
                ("inventory", 1, inventory + " --source working-tree --print-source-inventory"),
                ("baseline", 1, inventory + f" --source revision --revision {self.base} --print-source-inventory"),
                ("upgrade", 2, f"python3 -B {diagnostics.save_upgrade_checks.SCANNER} --base {self.base} --json")):
            evidence = self.error if code == 1 else "MANUAL_UPGRADE_REQUIRED、RED"
            recheck["result"]["checks"].append({"id": check_id, "status": "open", "evidence": [evidence]})
            run["commandExecutions"].append({"command": "/bin/zsh -lc '" + command + "'", "exitCode": code})
            self.rows.append({"route": "blocking", "recovery_issue_id": check_id, "command": command,
                              "evidence": [evidence + "。"], "freshness": {"status": "current"},
                              "context": {"current": basis.copy()}})

    def write(self, relative, content):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def commit(self):
        self.git("add", "--all")
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def test_two_matching_observed_failures_and_verified_upgrade_scan(self):
        self.assertTrue(diagnostics.qualifies(self.task, self.rows))
        self.assertTrue(diagnostics.qualifies(self.task, self.rows[:2]))
        self.assertTrue(diagnostics.qualifies(self.task, self.rows[2:]))

    def test_unrelated_new_failure_cannot_be_forwarded_with_a_historical_failure(self):
        for key, value in (("command", "python3 Tools/test_rewards.py"), ("command", self.rows[0]["command"] + " && true"),
                           ("evidence", [self.error + "。", "[ERROR] duplicate reward"]), ("evidence", ["新出现重复发奖"]),
                           ("evidence", [self.error.replace(self.key, "TEST_NewIssue")])):
            rows = copy.deepcopy(self.rows)
            rows[0][key] = value
            with self.subTest(value=value):
                self.assertFalse(diagnostics.qualifies(self.task, rows))
        self.assertFalse(diagnostics.qualifies(self.task, [self.rows[0]]))
        self.assertFalse(diagnostics.qualifies(self.task, [self.rows[1]]))
        self.assertFalse(diagnostics.qualifies(self.task, [*self.rows, self.rows[0]]))

    def test_failed_command_requires_current_completed_run_and_concrete_error(self):
        recheck = self.task["execution"]["blockerRecheck"]
        for mutate in (
                lambda t: t["knowledgeUsage"]["runs"][0].update(outputApplied=False),
                lambda t: t["execution"]["blockerRecheck"]["run"]["commandExecutions"][0].update(exitCode=2),
                lambda t: t["execution"]["blockerRecheck"]["result"]["checks"][1].update(evidence=["历史错误"]),
                lambda t: t["execution"]["blockerRecheck"]["baseline"].update(head=self.base)):
            other = copy.deepcopy(self.task)
            mutate(other)
            self.assertFalse(diagnostics.qualifies(other, self.rows))
        recheck["result"]["checks"][1]["evidence"] = [self.error.replace(self.key, "TEST_Another")]
        self.assertFalse(diagnostics.qualifies(self.task, self.rows))

    def test_owner_changed_key_or_modified_scanner_prevents_historical_proof(self):
        self.assertTrue(diagnostics._historical_overlap(self.root, self.base, self.head, self.key))
        self.write("Assets/New.cs", "Call(TEST_Preexisting);")
        latest = self.commit()
        self.assertFalse(diagnostics._historical_overlap(self.root, self.base, latest, self.key))
        self.assertFalse(diagnostics._historical_overlap(self.root, self.base, self.head, "TEST_Missing"))
        self.write(self.owner, "different uncommitted owner")
        with self.assertRaises(ValueError):
            diagnostics._historical_overlap(self.root, self.base, self.head, self.key)

    def test_required_in_place_upgrade_and_exact_machine_report(self):
        self.case["steps"] = ["不能保留数据执行跳版本及连续覆盖升级。"]
        self.assertFalse(diagnostics.qualifies(self.task, self.rows[2:]))
        self.case["steps"] = ["保留数据执行跳版本及连续覆盖升级。"]
        self.case["required"] = False
        self.assertFalse(diagnostics.qualifies(self.task, self.rows[2:]))
        self.case["required"] = True
        self.write("fixture.json", '{"exit":1}')
        self.assertFalse(diagnostics.qualifies(self.task, self.rows[2:]))
        self.write("fixture.json", '{"exit":2,"report":{"findings":[]}}')
        self.assertFalse(diagnostics.qualifies(self.task, self.rows[2:]))
        self.write(diagnostics.save_upgrade_checks.SCANNER, "raise AssertionError('untrusted checkout')")
        with mock.patch.object(diagnostics.save_upgrade_checks, "_report") as report:
            self.assertFalse(diagnostics.qualifies(self.task, self.rows[2:]))
            report.assert_not_called()
