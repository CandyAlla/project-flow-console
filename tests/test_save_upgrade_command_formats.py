"""Optional presentation flags cannot waive or block real upgrade obligations.

The fixture scanner executes in a real isolated Python child process against a
temporary Git repository. Only that fixture's exact reviewed hash is trusted.
No production repository, task, service, model, or Unity process is touched.
"""
from __future__ import annotations

import copy
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

import check_results
import save_upgrade_checks as upgrade
import test_save_upgrade_checks as fixtures


class SaveUpgradeCommandFormatsTests(unittest.TestCase):
    for _name in ("setUp", "tearDown", "git", "write", "settings", "classify", "multi_base", "multi_head"):
        locals()[_name] = getattr(fixtures.SaveUpgradeChecksTests, _name)

    def test_optional_json_flag_does_not_change_routing_or_approve_upgrade(self):
        commands = (
            f"python3 -B {upgrade.SCANNER} --base {self.head}",
            f"python3 -B {upgrade.SCANNER} --base {self.head} --json",
            f"python3 {upgrade.SCANNER} --json --base {self.head}",
        )
        for command in commands:
            with self.subTest(command=command):
                self.check["command"] = command
                before = copy.deepcopy((self.task, self.result, self.context))
                with mock.patch.object(upgrade, "_report", wraps=upgrade._report) as observed:
                    assessment = self.classify()
                self.assertIsNotNone(assessment)
                observed.assert_called_once()
                self.assertEqual(observed.call_args.args[1:], (self.root, self.head, None))
                self.assertEqual(assessment["report_exit_codes"], {self.head: 2})
                self.assertEqual(assessment["reports"][self.head]["status"], "MANUAL_UPGRADE_REQUIRED")
                self.assertEqual(assessment["checks"][0]["command"], command)
                self.assertTrue(upgrade.current_inputs_match(assessment, self.root))
                self.assertEqual(upgrade.route(self.check, assessment), "verification")
                projected = check_results.build(self.task, self.result, self.context, assessments=[assessment])
                self.assertEqual((projected["items"][0]["status"], projected["items"][0]["route"]),
                                 ("failed", "verification"))
                self.assertEqual((self.task, self.result, self.context), before)
                self.assertFalse(self.task["verification"]["approved"])
                self.assertEqual(self.task["verification"]["checks"], [False])

    def test_missing_json_in_reported_command_still_runs_fixed_isolated_json_command(self):
        self.check["command"] = f"GIT_OPTIONAL_LOCKS=0 python3 -B {upgrade.SCANNER} --base HEAD"
        actual_report = upgrade._report
        actual_run = subprocess.run
        commands = []

        def observe(script, root, base, head):
            with mock.patch.object(upgrade.subprocess, "run", wraps=actual_run) as process:
                answer = actual_report(script, root, base, head)
            commands.extend(call.args[0] for call in process.call_args_list)
            return answer

        with mock.patch.object(upgrade, "_report", side_effect=observe):
            assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(len(commands), 1)
        command = commands[0]
        self.assertEqual(command[:3], [sys.executable, "-I", "-B"])
        self.assertTrue(Path(command[3]).is_absolute())
        self.assertEqual(Path(command[3]).name, "check_save_upgrade_risks.py")
        self.assertNotEqual(Path(command[3]), self.root / upgrade.SCANNER)
        self.assertEqual(command[4:], ["--repo-root", str(self.root), "--base", self.head, "--json"])
        self.assertNotIn("GIT_OPTIONAL_LOCKS=0", command)
        self.assertEqual(assessment["report_exit_codes"][self.head], 2)
        self.assertEqual(self.check["status"], "failed")
        self.assertFalse(self.task["verification"]["approved"])

    def test_mixed_historical_and_current_scans_accept_optional_json_per_line(self):
        historical = self.multi_head()
        lines = self.check["command"].splitlines()
        self.check["command"] = "\n".join(line.replace(" --json", "") if index != 0 else line
                                           for index, line in enumerate(lines))
        before = copy.deepcopy((self.task, self.result))
        with mock.patch.object(upgrade, "_report", wraps=upgrade._report) as observed:
            assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(observed.call_count, 3)
        self.assertEqual(assessment["report_exit_codes"],
                         {historical: 2, historical + ".." + self.head: 2, self.head: 0})
        self.assertTrue(upgrade.current_inputs_match(assessment, self.root))
        self.assertEqual(upgrade.route(self.check, assessment), "verification")
        self.assertEqual((self.task, self.result), before)

    def test_optional_json_does_not_admit_shell_operations_or_unknown_arguments(self):
        prefix = f"python3 -B {upgrade.SCANNER}"
        fixed = prefix + " --base HEAD"
        commands = (
            fixed + "; touch PWNED",
            fixed + " && true",
            fixed + " | cat",
            fixed + " > risk.json",
            fixed + " 2>risk.err",
            fixed + "\ntrue",
            fixed + " --json=true",
            fixed + " --json --json",
            fixed + " --base HEAD",
            fixed + " --head HEAD --head HEAD",
            fixed + " --repo-root /tmp",
            fixed + " --unknown",
            prefix + " --base",
            prefix + " --base --json",
            prefix + " --base HEAD~1",
            prefix + " --base HEAD..main",
            prefix + " --base $(touch_PWNED)",
            prefix + " --base `touch_PWNED`",
            "python3 -B Tools/other.py --base HEAD",
            "PYTHONPATH=/tmp " + fixed,
        )
        for command in commands:
            with self.subTest(command=command), mock.patch.object(upgrade, "_report") as observed:
                self.check["command"] = command
                self.assertIsNone(self.classify())
                observed.assert_not_called()
        self.assertFalse((self.root / "PWNED").exists())

    def test_commits_only_command_without_json_cannot_replace_current_worktree_scan(self):
        self.check["command"] = f"python3 -B {upgrade.SCANNER} --base {self.head} --head HEAD"
        with mock.patch.object(upgrade, "_report") as observed:
            self.assertIsNone(self.classify())
        observed.assert_not_called()
        self.assertEqual(self.check["status"], "failed")

    def test_claimed_risk_json_cannot_override_an_actual_clean_scan(self):
        self.write("Assets/State.cs", "class State {}")
        self.check["command"] = f"python3 -B {upgrade.SCANNER} --base HEAD"
        self.check["evidence"] = '{"status":"MANUAL_UPGRADE_REQUIRED","severity":"RED","exit_code":2}'
        before = copy.deepcopy((self.task, self.result))
        with mock.patch.object(upgrade, "_report", wraps=upgrade._report) as observed:
            self.assertIsNone(self.classify())
        observed.assert_called_once()
        self.assertEqual((self.task, self.result), before)
        self.assertEqual(self.check["status"], "failed")
        self.assertFalse(self.task["verification"]["approved"])

    def test_incomplete_or_forged_actual_reports_remain_blocking_without_json_flag(self):
        self.check["command"] = f"python3 -B {upgrade.SCANNER} --base HEAD"
        variants = (
            {"exit": 1},
            {"exit": 0},
            {"raw": '{"status":"MANUAL_UPGRADE_REQUIRED","severity":"RED"}'},
            {"raw": "not JSON"},
            {"report": {"base": "invented-base"}},
            {"report": {"repo": "/different-repository"}},
            {"report": {"scope": "commits_only"}},
            {"report": {"findings": []}},
            {"report": {"required_artifacts": {}}},
        )
        for settings in variants:
            with self.subTest(settings=settings):
                self.settings(settings)
                before = copy.deepcopy((self.task, self.result))
                with mock.patch.object(upgrade, "_report", wraps=upgrade._report) as observed:
                    self.assertIsNone(self.classify())
                observed.assert_called_once()
                self.assertEqual((self.task, self.result), before)
                self.assertFalse(self.task["verification"]["approved"])

    def test_optional_json_does_not_bypass_case_or_scanner_trust_gates(self):
        self.check["command"] = f"python3 -B {upgrade.SCANNER} --base HEAD"
        with mock.patch.object(upgrade, "TRUSTED_SCANNER_SHA256", set()), \
                mock.patch.object(upgrade, "_report") as observed:
            self.assertIsNone(self.classify())
            observed.assert_not_called()
        self.case["required"] = False
        with mock.patch.object(upgrade, "_report") as observed:
            self.assertIsNone(self.classify())
            observed.assert_not_called()
        self.assertFalse(self.task["verification"]["approved"])


if __name__ == "__main__":
    unittest.main()
