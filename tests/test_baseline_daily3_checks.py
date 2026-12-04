import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import baseline_daily3_checks as daily
import check_results


def observed_results():
    # Expected output from the actual two suites. The old registration failures
    # disappear in the candidate; both snapshots reproduce the same missed mutant.
    mutant = ["test_daily_three_level_protection.DailyThreeTests.test_mutation_controls "
              "(mutation='if (!Daily3LevelEasyPolicy.Allows(original.Trace?.Daily3LevelEasy, entry)) continue;')",
              "AssertionError: (<class 'AssertionError'>, <class 'ValueError'>, <class 'TypeError'>) not raised",
              "mutation_control"]
    startup = [["test_daily_three_level_protection.DailyThreeTests.test_startup_random_" + suffix,
                "AssertionError: ('GroupNewUserABTest', [])", "registration_equality"]
               for suffix in ("isolation", "mutations")]
    return {"task_start": {"ran": 10, "failures": [mutant, *startup], "cohort": False},
            "current": {"ran": 10, "failures": [mutant], "cohort": True}}


class Daily3HistoricalFailureTests(unittest.TestCase):
    def test_trace_requires_the_reviewed_assertion_in_the_original_method(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            module = root / daily.TEST
            module.parent.mkdir(parents=True)
            setup = [
                "import unittest, types",
                "v=types.SimpleNamespace(contracts=lambda _: None)",
                "class DailyThreeTests(unittest.TestCase):",
                "    def test_mutation_controls(self):",
                "        path,original,before,after='file','code','code','new'",
                "        with self.subTest(mutation='if (!Daily3LevelEasyPolicy.Allows(original.Trace?.Daily3LevelEasy, entry)) continue;'):",
            ]
            assertion = "            with self.assertRaises((AssertionError,ValueError,TypeError)):"
            body = "                v.contracts({path:original.replace(before,after)})"
            for lines, expected in (
                    ([assertion, body], "mutation_control"),
                    (["", assertion, body], ""),
                    ([assertion.replace("AssertionError,ValueError", "ValueError,AssertionError"), "                pass"], "")):
                with self.subTest(lines=lines):
                    source = setup + [""] * (105 - len(setup)) + lines
                    module.write_text("\n".join(source) + "\n")
                    output = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", daily._RUN, str(root)],
                                            input='{"current": false}', text=True, capture_output=True, check=True)
                    observed = json.loads(output.stdout)
                    self.assertEqual(observed["ran"], 1)
                    self.assertEqual(observed["failures"][0][0], daily.FAILURE)
                    self.assertEqual(observed["failures"][0][2], expected)

    def test_invalid_observer_timeout_is_rejected_before_any_snapshot(self):
        for timeout in (-1, 0, 151, True, None):
            with self.subTest(timeout=timeout), self.assertRaisesRegex(ValueError, "timeout"):
                daily.reviewed.observe_snapshots(None, [], "", start="", capture=None, manifest="", added_paths=set(),
                                                 program="", inputs={}, timeout=timeout)

    def test_only_reviewed_failure_identity_and_current_cohort_apply(self):
        self.assertTrue(daily._expected(observed_results()))
        for phase, field, value in (("current", "cohort", False), ("current", "ran", 9),
                                   ("current", "failures", []), ("task_start", "failures", [])):
            with self.subTest(phase=phase, changed=field):
                report = observed_results()
                report[phase][field] = value
                self.assertFalse(daily._expected(report))
        report = observed_results()
        report["current"]["failures"].extend(report["task_start"]["failures"][1:])
        self.assertFalse(daily._expected(report))
        report = observed_results()
        report["task_start"]["failures"][0][2] = "other assertion"
        self.assertFalse(daily._expected(report))

    def test_projection_preserves_failure_and_distinct_scopes(self):
        context = {"head": "head", "worktree": "/test", "plan_digest": "plan", "code_digest": "code", "attachment_digest": "inputs"}
        row = {"status": "failed", "command": daily.COMMAND, "check_id": daily.CHECK_ID, "scope": daily.SCOPE, "evidence": "exit 1"}
        other = dict(row, scope="今日任务要求修复选择器")
        result = {"verification": [row, other]}
        original = copy.deepcopy(result)
        assessment = {"kind": daily.KIND, "basis": context, "task_id": "task", "observations": observed_results(),
                      "input_digest": daily.MANIFEST,
                      "checks": [{"scope": daily.SCOPE, "check_id": daily.CHECK_ID, "signature": daily.logs._signature(row)}]}
        items = check_results.build({"id": "task"}, result, context, assessments=[assessment])["items"]
        self.assertEqual([(r["status"], r["route"]) for r in items], [("failed", "notice"), ("failed", "blocking")])
        self.assertEqual(result, original)
        self.assertFalse(daily.matches(row, assessment, dict(context, head="another")))
        self.assertFalse(daily.matches(dict(row, command="echo done"), assessment, context))
        self.assertFalse(daily.matches(row, dict(assessment, input_digest="other"), context))

    def test_approved_answer_and_recovery_preserve_scope_new_decision_invalidates_it(self):
        self.assertTrue(daily._within_approved_scope({"source": "discussion", "answers": {"QA-BD-02": "允许完整文本"}}))
        repair = {"source": "execution", "note": "", "answers": {"recovery_choice": "按建议修复并继续"}}
        self.assertTrue(daily._within_approved_scope(repair))
        self.assertTrue(daily._within_approved_scope(dict(repair, note="按批准范围继续。")))
        self.assertFalse(daily._within_approved_scope(dict(repair, note="Daily3 校验必须修复")))
        self.assertFalse(daily._within_approved_scope(dict(repair, answers={"new decision": "yes"})))

    def test_changed_sources_and_extra_or_ignored_dynamic_inputs_invalidate_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(["git", "-C", str(root), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                            "commit", "--allow-empty", "-qm", "baseline"], check=True)
            head = daily.reviewed.git_bytes(root, "rev-parse", "HEAD").decode().strip()
            checker = root / "tools.py"
            checker.write_text("# approved")
            bank = root / daily._CONFIG / "Levels" / "bankData7x7_1.json"
            bank.parent.mkdir(parents=True)
            bank.write_text("[]")
            with mock.patch.object(daily, "_PATHS", {"tools.py"}), mock.patch.object(daily, "START", head):
                initial = daily._snapshot(root, head=head)[0]
                checker.write_text("# changed")
                self.assertNotEqual(initial, daily._snapshot(root, head=head)[0])
                checker.write_text("# approved")
                (root / ".gitignore").write_text("*.json\n")
                bank.with_name("bankData7x7_2.json").write_text("[]")
                self.assertNotEqual(initial, daily._snapshot(root, head=head)[0])
