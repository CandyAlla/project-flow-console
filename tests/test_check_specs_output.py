"""Historical --output is discarded, never executed or used as a write path."""
from __future__ import annotations

import copy
from pathlib import Path
import shlex
import tempfile
import unittest
from unittest import mock

import check_specs as specs
import test_baseline_log_checks as fixtures


class CheckSpecsOutputTests(unittest.TestCase):
    prefix = "python3 -B " + specs.LOG_SCANNER

    def test_literal_output_spellings_keep_only_the_actual_check_filters(self):
        expected = {"type": specs.LOG_TYPE, "args": {"scope": "all", "query": "current feature"}}
        for target in ("/tmp/prefill_stage_followup_11ba4db3_final.json", "report.json",
                       "reports/current scan.json", "报告/维护扫描.json"):
            for command in (
                self.prefix + " --scope all --format json --query 'current feature' --output " + shlex.quote(target),
                self.prefix + " --output " + shlex.quote(target) + " --query 'current feature' --scope all",
            ):
                with self.subTest(command=command):
                    actual = specs.legacy(command)
                    self.assertEqual(actual, expected)
                    self.assertEqual(specs.log_filters(actual), ["--scope", "all", "--query", "current feature"])

    def test_parser_never_accesses_resolves_creates_or_overwrites_output_destinations(self):
        with tempfile.TemporaryDirectory(prefix="pfc-output-spec-") as directory:
            root = Path(directory)
            existing = root / "existing.json"
            existing.write_text("must remain unchanged", encoding="utf-8")
            missing = root / "not-created" / "report.json"
            for target in (existing, missing):
                with self.subTest(target=target), \
                        mock.patch.object(Path, "resolve", side_effect=AssertionError("Do not resolve output")), \
                        mock.patch.object(Path, "open", side_effect=AssertionError("Do not access output")), \
                        mock.patch("subprocess.run", side_effect=AssertionError("Do not run legacy commands")):
                    actual = specs.legacy(self.prefix + " --scope all --output " + shlex.quote(str(target)))
                    self.assertEqual(actual, {"type": specs.LOG_TYPE, "args": {"scope": "all"}})
            self.assertEqual(existing.read_text(encoding="utf-8"), "must remain unchanged")
            self.assertFalse(missing.parent.exists())

    def test_historical_failed_record_and_typed_spec_agree_without_changing_the_record(self):
        expected = {"type": specs.LOG_TYPE, "args": {"scope": "all"}}
        record = {"check_id": "maintenance_global_scan", "scope": "全部维护记录", "status": "failed",
                  "command": self.prefix + " --scope all --format json --output /tmp/report.json",
                  "evidence": "exit 1, eight historical metadata errors", "spec": copy.deepcopy(expected)}
        before = copy.deepcopy(record)
        self.assertEqual(specs.request(record), expected)
        self.assertEqual(record, before)
        record["spec"] = {"type": specs.LOG_TYPE, "args": {"scope": "task"}}
        self.assertIsNone(specs.request(record))
        self.assertIsNone(specs.normalize({"type": specs.LOG_TYPE, "args": {"output": "/tmp/report.json"}}))

    def test_missing_duplicate_unknown_and_nonliteral_output_flags_are_rejected(self):
        suffixes = [
            " --output", " --output ''", " --output -", " --output -x", " --output --format json",
            " --output out --output second", " --output=out", " --out out", " --output out --unknown value",
            " --output /dev/null", " --output /proc/self/fd/1", " --output /sys/report", " --output /",
            " --output .", " --output ..", " --output ../out", " --output sub/../out", " --output dir/",
            " --output ~/out", " --output out*", " --output file:///tmp/out", " --output $OUTPUT",
            " --output ${OUTPUT}", " --output $(touch nope)", " --output `touch nope`",
            " --output >(cat)", " --output <(cat)", " --output out; true", " --output out && true",
            " --output out | cat", " --output out &", " --output 'out;true'", " --output 'out|cat'",
            " --output out\necho bad", " --output out\r", " --output out\x00",
        ]
        for suffix in suffixes:
            with self.subTest(suffix=suffix):
                self.assertIsNone(specs.legacy(self.prefix + suffix))

    def test_output_flag_does_not_expand_supported_runners_or_repo_scope(self):
        for command in (
            "python3 Tools/verify_level_ending_review.py --output /tmp/out",
            "python3 -B " + specs.SKILL_SCANNER + " --project-root . --strict --output /tmp/out",
            "python3 -c 'print(1)' --output /tmp/out",
            "echo done --output /tmp/out",
            self.prefix + " --scope invalid --output /tmp/out",
            self.prefix + " --repo-root /other --output /tmp/out",
        ):
            with self.subTest(command=command):
                self.assertIsNone(specs.request({"command": command}, Path("/private/tmp/project")))
                self.assertIsNone(specs.request({"command": command,
                                               "spec": {"type": specs.LOG_TYPE, "args": {}}}))

    def test_existing_stdout_redirection_constraints_stay_intact(self):
        self.assertEqual(specs.legacy(self.prefix + " --output /tmp/report.json > /tmp/captured.txt"),
                         {"type": specs.LOG_TYPE, "args": {"scope": "all"}})
        for suffix in (" >> /tmp/out", " 2> /tmp/out", " > /dev/null", " > /tmp/out; true",
                       " > $OUTPUT", " > ../out", " > /tmp/out 2>&1"):
            with self.subTest(suffix=suffix):
                self.assertIsNone(specs.legacy(self.prefix + " --output /tmp/report.json" + suffix))


class OutputFlagFixedRunnerTests(unittest.TestCase):
    for _name in ("setUp", "tearDown", "write", "git", "fingerprint", "classify"):
        locals()[_name] = getattr(fixtures.BaselineLogChecksTests, _name)

    def test_actual_fixed_scanner_never_receives_or_writes_the_recorded_destination(self):
        for relative, existing in (("saved scan.json", True), ("not-created/report.json", False)):
            with self.subTest(relative=relative):
                target = self.root / relative
                if existing:
                    target.write_bytes(b"preserve user output")
                self.check["command"] = ("python3 -B " + specs.LOG_SCANNER
                                         + " --query 'current feature' --format json --output " + shlex.quote(str(target)))
                before = copy.deepcopy((self.task, self.result, self.context))
                with mock.patch.object(fixtures.baseline, "_run", wraps=fixtures.baseline._run) as runner:
                    observed = self.classify()
                self.assertIsNotNone(observed)
                self.assertTrue(fixtures.baseline.matches(self.check, observed, self.context))
                self.assertEqual((self.task, self.result, self.context), before)
                self.assertEqual(self.check["status"], "failed")
                self.assertTrue(runner.called)
                for call in runner.call_args_list:
                    self.assertNotIn("--output", call.args[0])
                    self.assertNotIn(str(target), call.args[0])
                if existing:
                    self.assertEqual(target.read_bytes(), b"preserve user output")
                else:
                    self.assertFalse(target.parent.exists())

    def test_output_and_plain_rows_are_individually_observed_without_covering_same_id_business_failure(self):
        output = {**self.check, "command": self.check["command"] + " --output /tmp/unused-report.json"}
        business = {**self.check, "scope": "current runtime", "command": "python3 Tools/verify_level_ending_review.py"}
        self.result["verification"].extend([output, business])
        before = copy.deepcopy(self.result)
        observed = self.classify()
        self.assertIsNotNone(observed)
        self.assertEqual(len(observed["checks"]), 2)
        self.assertTrue(fixtures.baseline.matches(self.check, observed, self.context))
        self.assertTrue(fixtures.baseline.matches(output, observed, self.context))
        self.assertFalse(fixtures.baseline.matches(business, observed, self.context))
        self.assertFalse(fixtures.baseline.matches(
            {**output, "command": output["command"] + ".changed"}, observed, self.context))
        self.assertEqual(self.result, before)


if __name__ == "__main__":
    unittest.main()
