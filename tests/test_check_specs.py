from pathlib import Path
import unittest

import check_specs as specs


class CheckSpecsTests(unittest.TestCase):
    def test_defaults_and_args_are_canonical(self):
        self.assertEqual(specs.normalize({"type": specs.LOG_TYPE, "args": {}}),
                         {"type": specs.LOG_TYPE, "args": {"scope": "all"}})
        self.assertEqual(specs.normalize({"type": specs.SKILL_TYPE, "args": {}}),
                         {"type": specs.SKILL_TYPE, "args": {"strict": True}})
        self.assertEqual(specs.log_filters({"type": specs.LOG_TYPE, "args": {
            "query": "Current Feature", "scope": "task", "include_unknown": True}}),
            ["--scope", "task", "--query", "Current Feature", "--include-unknown"])

    def test_unknown_fields_types_and_execution_controls_are_rejected(self):
        invalid = [None, [], {}, {"type": specs.LOG_TYPE}, {"type": "shell", "args": {}},
                   {"type": specs.LOG_TYPE, "args": {}, "command": "touch out"}]
        for args in ({"scope": "anything"}, {"query": []}, {"include_unknown": 1},
                     {"format": "json"}, {"repo_root": "/elsewhere"}, {"output": "/tmp/out"},
                     {"command": "dotnet build"}, {"query": "\0"}, {"query": "x" * 4001}):
            invalid.append({"type": specs.LOG_TYPE, "args": args})
        for args in ({"strict": False}, {"strict": 1}, {"strict": "true"}, {"project_root": "."}):
            invalid.append({"type": specs.SKILL_TYPE, "args": args})
        for value in invalid:
            with self.subTest(value=value):
                self.assertIsNone(specs.normalize(value))

    def test_structured_request_can_omit_command_and_never_interprets_shell_text(self):
        value = {"type": specs.LOG_TYPE, "args": {"query": "$(touch /tmp/not-executed); | literal"}}
        self.assertEqual(specs.request({"spec": value})["args"]["query"], value["args"]["query"])
        self.assertEqual(specs.log_filters(value)[-1], value["args"]["query"])

    def test_compatible_legacy_command_and_spec_must_agree(self):
        command = "python3 -B " + specs.LOG_SCANNER + " --query 'current feature' --format json > /private/tmp/scan.json"
        expected = {"type": specs.LOG_TYPE, "args": {"scope": "all", "query": "current feature"}}
        self.assertEqual(specs.legacy(command), expected)
        self.assertEqual(specs.request({"command": command, "spec": expected}), expected)
        for spec in (None, {"type": "unknown", "args": {}},
                     {"type": specs.LOG_TYPE, "args": {"query": "different"}},
                     {"type": specs.SKILL_TYPE, "args": {}}):
            with self.subTest(spec=spec):
                self.assertIsNone(specs.request({"command": command, "spec": spec}))

    def test_business_command_cannot_be_relabelled_as_maintenance(self):
        for command in ("dotnet build", "python3 Tools/verify_level_ending_review.py", "echo done", None):
            with self.subTest(command=command):
                self.assertIsNone(specs.request({"command": command, "spec": {"type": specs.LOG_TYPE, "args": {}}}))

    def test_known_environment_prefixes_only_extract_fixed_scanner_arguments(self):
        command = "python3 -B " + specs.LOG_SCANNER + " --scope task --query TEST_RV_Dymatic_FIX --format json"
        expected = specs.legacy(command)
        for prefix in (
            "PATH=/Library/Developer/CommandLineTools/usr/bin:$PATH GIT_OPTIONAL_LOCKS=0 ",
            "env PATH=/Applications/Xcode.app/Contents/Developer/usr/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin GIT_OPTIONAL_LOCKS=0 ",
        ):
            with self.subTest(prefix=prefix):
                self.assertEqual(specs.legacy(prefix + command), expected)
        for prefix in (
            "env ", "env -i PATH=/usr/bin ", "env -S ", "env PYTHONPATH=/tmp ",
            "env GIT_OPTIONAL_LOCKS=1 ", "env PATH=relative:/usr/bin ",
            "env PATH=/usr/bin: ", "env PATH=:/usr/bin ", "env PATH=/usr/bin::/bin ",
            "env PATH=/usr/bin/../bin ", "env PATH=/usr/bin:$OTHER ",
            "env PATH=/usr/bin PATH=/bin ", "env PATH=$(whoami) ",
            "env PATH=/usr/bin; ", "env PATH=/usr/bin env ",
        ):
            with self.subTest(prefix=prefix):
                self.assertIsNone(specs.legacy(prefix + command))

    def test_absolute_interpreter_path_keeps_the_same_fixed_runner_identity(self):
        # Earlier reports sometimes named the interpreter by absolute path.
        # That still denotes one exact fixed runner, so it must normalize the
        # same way instead of becoming a row nothing can re-observe.
        command = "python3 -B " + specs.LOG_SCANNER + " --scope task --query '棋盘颜色替换' --format json"
        expected = specs.legacy(command)
        self.assertEqual(expected["args"]["query"], "棋盘颜色替换")
        for interpreter in ("/opt/homebrew/bin/python3", "/usr/bin/python3", "/usr/local/bin/python3.9"):
            with self.subTest(interpreter=interpreter):
                self.assertEqual(specs.legacy(command.replace("python3 -B", interpreter + " -B", 1)), expected)
                wrapped = "env PATH=/Library/Developer/CommandLineTools/usr/bin:$PATH GIT_OPTIONAL_LOCKS=0 "
                self.assertEqual(specs.legacy(wrapped + command.replace("python3 -B", interpreter + " -B", 1)), expected)
        for interpreter in ("/opt/homebrew/bin/python", "/opt/homebrew/bin/python3-other",
                            "/tmp/python3", "../python3", "~/python3", "/opt/homebrew/bin/python3.9x"):
            with self.subTest(interpreter=interpreter):
                self.assertIsNone(specs.legacy(command.replace("python3 -B", interpreter + " -B", 1)))

    def test_legacy_roots_and_skill_flags_remain_constrained(self):
        root = Path('/private/tmp/project')
        self.assertEqual(specs.legacy("python3 " + specs.LOG_SCANNER + " --repo-root .", root)["type"], specs.LOG_TYPE)
        self.assertIsNone(specs.legacy("python3 " + specs.LOG_SCANNER + " --repo-root /other", root))
        self.assertEqual(specs.legacy("python3 -B " + specs.SKILL_SCANNER + " --project-root . --strict", root)["type"], specs.SKILL_TYPE)
        for suffix in (" --project-root .", " --project-root /other --strict", " --project-root . --strict > /tmp/out"):
            self.assertIsNone(specs.legacy("python3 " + specs.SKILL_SCANNER + suffix, root))


if __name__ == '__main__':
    unittest.main()
