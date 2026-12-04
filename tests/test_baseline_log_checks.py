from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import baseline_log_checks as baseline
import write_ownership


# A committed, independent scanner fixture reads actual source metadata and
# filters actual query text. Tests never execute a model-supplied command.
SCANNER = '''import argparse, json
from pathlib import Path
p=argparse.ArgumentParser()
p.add_argument('--repo-root'); p.add_argument('--format'); p.add_argument('--scope',default='all'); p.add_argument('--query',default='')
a=p.parse_args(); root=Path(a.repo_root); errors=[]; records=[]
for file in sorted((root/'Doc/logs').rglob('*.md')):
    raw=file.read_text(); relative=file.relative_to(root).as_posix()
    if 'invalid' in raw: errors.append(relative+': updated 不是带时区的 ISO 时间')
    if 'missing_keys' in raw: errors.append(relative+': 缺少字段 keys')
    if 'unknown_state' in raw: errors.append(relative+': state 无效，按未知处理')
    if 'missing_owner' in raw: errors.append(relative+': 缺少字段 owner')
    if 'missing_created' in raw: errors.append(relative+': 缺少字段 created')
    if 'missing_updated' in raw: errors.append(relative+': 缺少字段 updated')
    if 'missing_frontmatter' in raw: errors.append(relative+': 缺少 frontmatter；保留全文，字段按未知处理')
    if 'missing_unrecognized' in raw: errors.append(relative+': 缺少字段 unrecognized')
    if all(term in raw for term in a.query.split()): records.append({'source':'task','path':relative})
print(json.dumps({'repo_root':str(root),'complete':not errors,'errors':errors,'results':records}))
raise SystemExit(1 if errors else 0)
'''


class BaselineLogChecksTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="pfc-baseline-test-")
        self.root = Path(self.temporary.name).resolve()
        self.old = "Doc/logs/2026-10/old-task.md"
        self.own = "Doc/logs/2026-10/current-task.md"
        self.code = "Assets/feature.cs"
        self.write(baseline.SCANNER, SCANNER)
        self.write(self.old, "old task invalid")
        self.write(self.code, "class Old {}")
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("add", ".")
        self.git("commit", "-qm", "baseline")
        self.write(self.code, "class Feature {}")
        self.write(self.own, "current feature valid")
        self.check = {"check_id": "log-search", "scope": "Doc/logs 全库扫描", "check": "Task log search",
                      "command": "python3 -B Tools/Docs/search_maintenance_logs.py --query 'current feature'",
                      "status": "failed", "result": "whole scan failed", "evidence": "exit 1"}
        self.result = {"verification": [self.check], "changed_files": [self.code, self.own]}
        self.task = {"title": "Add ad feature", "plan": {"approved": True,
            "markdown": "# Approved Plan\n## Scope\nAdd the ad feature.\n## Acceptance\nCheck the feature.\n", "result": {
            "delivery_kind": "implementation", "scope": ["Add ad feature"], "acceptance": ["Check feature"]}},
            "worktree": {"path": str(self.root)}, "execution": {
                "taskChangedFiles": [self.code, self.own],
                "taskChangedFileFingerprints": {path: self.fingerprint(path) for path in (self.code, self.own)},
            }}
        self.context = {"worktree": str(self.root), "head": self.git("rev-parse", "HEAD").strip(),
                        "code_digest": "source-digest", "plan_digest": "approved-plan", "attachment_digest": "none"}

    def tearDown(self):
        self.temporary.cleanup()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True, stderr=subprocess.DEVNULL)

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def fingerprint(self, path):
        target = self.root / path
        return hashlib.sha256(str(target.lstat().st_mode).encode("ascii") + target.read_bytes()).hexdigest()

    def classify(self):
        return baseline.classify(self.task, self.result, self.context)

    def test_real_scan_and_query_prove_baseline_without_changing_failure(self):
        original = copy.deepcopy((self.task, self.result, self.context))
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(assessment["affected_paths"], [self.old])
        self.assertEqual(assessment["task_log_paths"], [self.own])
        self.assertEqual(assessment["check_ids"], ["log-search"])
        self.assertTrue(baseline.matches(self.check, assessment, self.context))
        self.assertEqual((self.task, self.result, self.context), original)
        self.assertEqual(self.check["status"], "failed")

    def test_original_query_must_find_all_task_logs(self):
        self.check["command"] = "python3 Tools/Docs/search_maintenance_logs.py --query absent"
        self.assertIsNone(self.classify())

    def test_narrow_receipt_tracks_ignored_inputs_scanner_and_only_relevant_index_entries(self):
        private = "Doc/logs/private/valid.md"
        archive = "Doc/log-archive-before-2020.md"
        (self.root / ".git/info/exclude").write_text("Doc/logs/private/\nDoc/log-archive-before-*\n")
        self.write(private, "ignored valid")
        self.write(archive, "historic archive")
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        inputs_match = lambda: baseline.current_inputs_match(assessment, self.root)
        # Repeated task views reuse content hashes and directory listings.
        with mock.patch.object(baseline, "_report", side_effect=AssertionError("GET ran scanner")), \
                mock.patch.object(baseline.check_dependencies, "_working_manifest",
                                  side_effect=AssertionError("Unchanged file reread")):
            self.assertTrue(inputs_match())
            self.result["verification"].append({"check_id": "review", "status": "passed"})
            self.write("Doc/unrelated-huge-snapshot.txt", "unrelated")
            self.git("add", "Doc/unrelated-huge-snapshot.txt")
            self.assertTrue(inputs_match())
        for name in (private, archive, baseline.SCANNER):
            original = (self.root / name).read_bytes()
            with self.subTest(changed=name):
                (self.root / name).write_bytes(original + b"\nchanged")
                self.assertFalse(inputs_match())
                (self.root / name).write_bytes(original)
                self.assertTrue(inputs_match())
        extra = "Doc/logs/private/extra.md"
        self.write(extra, "ignored addition")
        self.assertFalse(inputs_match())
        (self.root / extra).unlink()
        self.assertTrue(inputs_match())
        self.write(self.old, "staged alternative")
        self.git("add", self.old)
        self.write(self.old, "old task invalid")
        self.assertFalse(inputs_match())
        # Published receipts predating this binding keep the original GET behavior.
        legacy = {k: v for k, v in assessment.items() if k != "log_input_signature"}
        self.assertTrue(baseline.current_inputs_match(legacy, self.root))

    def test_ignored_log_added_between_scan_and_publication_refuses_assessment(self):
        (self.root / ".git/info/exclude").write_text("Doc/logs/private/\n")
        original = baseline._report
        def report(*args):
            result = original(*args)
            if args[-1] != ["--scope", "all"]:
                self.write("Doc/logs/private/late.md", "new ignored input")
            return result
        with mock.patch.object(baseline, "_report", side_effect=report):
            self.assertIsNone(self.classify())

    def test_environment_wrapped_history_keeps_distinct_failed_rows_and_fixed_runner(self):
        wrapped = {**copy.deepcopy(self.check),
                   "command": "env PATH=/Applications/Xcode.app/Contents/Developer/usr/bin:/usr/bin:/bin GIT_OPTIONAL_LOCKS=0 "
                              + self.check["command"],
                   "evidence": "Earlier independent failed scan"}
        self.result["verification"].append(wrapped)
        before = copy.deepcopy((self.task, self.result))
        with mock.patch.object(baseline, "_run", wraps=baseline._run) as runner:
            assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(len(assessment["checks"]), 2)
        self.assertTrue(baseline.matches(self.check, assessment, self.context))
        self.assertTrue(baseline.matches(wrapped, assessment, self.context))
        self.assertEqual((self.task, self.result), before)
        for call in runner.call_args_list:
            self.assertNotIn("env", call.args[0])
            self.assertFalse(any(arg.startswith("PATH=") for arg in call.args[0]))

    def test_typed_request_uses_actual_fixed_runner_without_a_command(self):
        self.check.update(command="", spec={"type": "maintenance_log_scan", "args": {"query": "current feature"}})
        original = copy.deepcopy(self.check)
        with mock.patch.object(baseline, "_report", wraps=baseline._report) as report:
            assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertGreaterEqual(report.call_count, 2)
        self.assertTrue(baseline.matches(self.check, assessment, self.context))
        self.assertEqual(assessment['checks'][0]['spec']['type'], 'maintenance_log_scan')
        self.assertEqual(self.check, original)

    def test_invalid_or_contradictory_spec_cannot_relabel_a_business_failure(self):
        original = self.check['command']
        invalid = [None, {"type": "unknown", "args": {}}, {"type": "skill_health", "args": {}},
                   {"type": "maintenance_log_scan", "args": {"query": "different"}},
                   {"type": "maintenance_log_scan", "args": {"output": "/tmp/out"}}]
        for spec in invalid:
            with self.subTest(spec=spec):
                self.check.update(command=original, spec=spec)
                with mock.patch.object(baseline, '_report') as report:
                    self.assertIsNone(self.classify())
                    report.assert_not_called()
        self.check.update(command='python3 Tools/verify_level_ending_review.py',
                          spec={"type": "maintenance_log_scan", "args": {}})
        with mock.patch.object(baseline, '_report') as report:
            self.assertIsNone(self.classify())
            report.assert_not_called()

    def test_typed_request_keeps_own_log_failure_blocking(self):
        self.check.update(command='', spec={"type": "maintenance_log_scan", "args": {}})
        self.write(self.own, 'current feature invalid')
        self.task['execution']['taskChangedFileFingerprints'][self.own] = self.fingerprint(self.own)
        self.assertIsNone(self.classify())

    def test_arbitrary_shell_commands_flags_roots_and_output_are_never_executed(self):
        prefix = "python3 -B Tools/Docs/search_maintenance_logs.py"
        commands = [
            prefix + "; touch /tmp/never", prefix + " && echo injected", prefix + " | cat",
            prefix + " --query `whoami`", prefix + " --query $(whoami)", prefix + "\necho injected",
            prefix + " --output /dev/null", prefix + " --format html", prefix + " --unknown anything",
            prefix + " --repo-root /elsewhere", prefix + " --format json --format text",
            "python3 evil.py", "env " + prefix, "python3 -c 'print(1)'", prefix + " --query",
        ]
        for command in commands:
            with self.subTest(command=command):
                self.check["command"] = command
                with mock.patch.object(baseline, "_report") as runner:
                    self.assertIsNone(self.classify())
                    runner.assert_not_called()

    def test_stdout_file_record_is_rechecked_without_touching_the_recorded_destination(self):
        for name, existing in (("saved scan.json", True), ("missing-parent/scan.json", False)):
            with self.subTest(name=name):
                target = self.root / name
                if existing:
                    target.write_bytes(b"existing output must remain untouched")
                command = "python3 -B Tools/Docs/search_maintenance_logs.py --query 'current feature' --format json"
                self.check["command"] = command + " > '" + str(target) + "'"
                original = copy.deepcopy((self.task, self.result, self.context))
                with mock.patch.object(baseline, "_run", wraps=baseline._run) as runner:
                    assessment = self.classify()
                self.assertIsNotNone(assessment)
                self.assertTrue(baseline.matches(self.check, assessment, self.context))
                self.assertEqual((self.task, self.result, self.context), original)
                self.assertEqual(self.check["status"], "failed")
                self.assertTrue(runner.called)
                for call in runner.call_args_list:
                    self.assertNotIn(str(target), call.args[0])
                    self.assertNotIn(">", call.args[0])
                if existing:
                    self.assertEqual(target.read_bytes(), b"existing output must remain untouched")
                else:
                    self.assertFalse(target.exists())
                    self.assertFalse(target.parent.exists())

    def test_redirect_and_plain_rows_with_same_id_keep_separate_signatures(self):
        redirected = {**self.check, "scope": "Doc/logs repository scan",
                      "command": self.check["command"] + " > /private/tmp/maintenance-scan.json"}
        other_failure = {**self.check, "scope": "feature runtime", "command": "dotnet build"}
        self.result["verification"] += [redirected, other_failure]
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(len(assessment["checks"]), 2)
        self.assertTrue(baseline.matches(self.check, assessment, self.context))
        self.assertTrue(baseline.matches(redirected, assessment, self.context))
        self.assertFalse(baseline.matches(other_failure, assessment, self.context))
        changed_target = {**redirected, "command": redirected["command"] + ".changed"}
        self.assertFalse(baseline.matches(changed_target, assessment, self.context))
        self.assertEqual([item["status"] for item in self.result["verification"]], ["failed"] * 3)

    def test_redirect_syntax_outside_literal_stdout_file_is_rejected_before_scanning(self):
        prefix = "python3 -B Tools/Docs/search_maintenance_logs.py --query 'current feature'"
        suffixes = [
            " >> out", " 1> out", " 2> out", " 2 > out", " &> out", " >& out", " > &1",
            " > out 2>&1", " > out | cat", " > out; true", " > out && true", " > out &",
            " < input > out", " > out > second", " > out --format json", " >", " > ''",
            " > /dev/null", " > /proc/self/fd/1", " > /sys/out", " > directory/", " > ..",
            " > $OUTPUT", " > ${OUTPUT}", " > $(touch nope)", " > `touch nope`",
            " > >(cat)", " > <(cat)", " > out*", " > ~/out", " > '../out'", " > 'out;true'",
            " > out\necho bad", " >out", " 2>out", " > out\x00",
        ]
        commands = [prefix + suffix for suffix in suffixes]
        # A numeric query adjacent to '>' is a stderr descriptor, not a query
        # followed by stdout redirection. Quoted operators are not redirections.
        commands += ["python3 " + baseline.SCANNER + " --query 2> out",
                     prefix + " '>' out", prefix + " > out 2> errors"]
        for command in commands:
            with self.subTest(command=command):
                self.check["command"] = command
                with mock.patch.object(baseline, "_report") as runner:
                    self.assertIsNone(self.classify())
                    runner.assert_not_called()

    def test_redirect_does_not_relax_query_head_or_task_error_gates(self):
        original_command = self.check["command"]
        self.check["command"] = original_command + " > /private/tmp/scan.json"
        self.write(self.old, "changed baseline invalid")
        self.assertIsNone(self.classify())
        self.write(self.old, "old task invalid")
        self.write(self.own, "current feature invalid")
        self.task["execution"]["taskChangedFileFingerprints"][self.own] = self.fingerprint(self.own)
        self.assertIsNone(self.classify())
        self.write(self.own, "current feature valid")
        self.task["execution"]["taskChangedFileFingerprints"][self.own] = self.fingerprint(self.own)
        self.check["command"] = "python3 " + baseline.SCANNER + " --query absent > /private/tmp/scan.json"
        self.assertIsNone(self.classify())

    def test_matching_repo_root_and_json_output_are_allowed(self):
        self.check["command"] += " --repo-root " + str(self.root) + " --format json"
        self.assertIsNotNone(self.classify())

    def test_unrelated_compile_failure_is_never_covered(self):
        compile_check = {**self.check, "check_id": "compile", "command": "dotnet build"}
        self.result["verification"].append(compile_check)
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertFalse(baseline.matches(compile_check, assessment, self.context))

    def test_changed_scanner_is_never_executed(self):
        self.write(baseline.SCANNER, SCANNER + "\n# new implementation")
        with mock.patch.object(baseline, "_report") as runner:
            self.assertIsNone(self.classify())
            runner.assert_not_called()

    def test_changed_baseline_log_cannot_be_excluded(self):
        self.write(self.old, "changed invalid")
        self.assertIsNone(self.classify())

    def test_keys_and_state_diagnostics_require_unchanged_historical_files(self):
        for marker, reason in (("missing_keys", "缺少字段 keys"), ("unknown_state", "state 无效，按未知处理"),
                               ("missing_owner", "缺少字段 owner"), ("missing_created", "缺少字段 created"),
                               ("missing_updated", "缺少字段 updated"),
                               ("missing_frontmatter", "缺少 frontmatter；保留全文，字段按未知处理")):
            with self.subTest(marker=marker):
                self.write(self.old, "historical task " + marker)
                self.git("add", self.old)
                self.git("commit", "-qm", "historical metadata fixture")
                self.context["head"] = self.git("rev-parse", "HEAD").strip()
                before = copy.deepcopy((self.task, self.result))
                assessment = self.classify()
                self.assertIsNotNone(assessment)
                self.assertEqual(assessment["errors"], [self.old + ": " + reason])
                self.assertTrue(baseline.matches(self.check, assessment, self.context))
                self.assertEqual((self.task, self.result), before)
                self.assertEqual(self.check["status"], "failed")
                self.write(self.old, "changed historical task " + marker)
                self.assertIsNone(self.classify())

    def test_keys_and_state_errors_in_current_task_remain_blocking(self):
        for marker in ("missing_keys", "unknown_state", "missing_owner", "missing_created",
                       "missing_updated", "missing_frontmatter"):
            with self.subTest(marker=marker):
                self.write(self.own, "current feature " + marker)
                self.task["execution"]["taskChangedFileFingerprints"][self.own] = self.fingerprint(self.own)
                self.assertIsNone(self.classify())

    def test_keys_and_state_do_not_override_ownership_or_global_scope(self):
        self.write(self.old, "historical task missing_keys unknown_state")
        self.git("add", self.old)
        self.git("commit", "-qm", "historical keys and state fixture")
        self.context["head"] = self.git("rev-parse", "HEAD").strip()
        for field in ("taskChangedFiles", "taskMixedChangedFiles", "roundChangedFiles"):
            with self.subTest(field=field):
                task = copy.deepcopy(self.task)
                task["execution"].setdefault(field, []).append(self.old)
                self.assertIsNone(baseline.classify(task, self.result, self.context))
        result = {**self.result, "changed_files": self.result["changed_files"] + [self.old]}
        self.assertIsNone(baseline.classify(self.task, result, self.context))
        self.assertIsNone(baseline.classify(self.task, self.result, self.context, [self.old]))
        self.task["plan"]["result"]["acceptance"] = ["全库日志扫描必须通过"]
        self.assertIsNone(self.classify())

    def test_newly_supported_metadata_errors_do_not_cover_other_missing_fields(self):
        self.write(self.old, "historical task missing_keys unknown_state missing_unrecognized")
        self.git("add", self.old)
        self.git("commit", "-qm", "unknown metadata error fixture")
        self.context["head"] = self.git("rev-parse", "HEAD").strip()
        self.assertIsNone(self.classify())
        for reason in ("缺少字段 unrecognized", "缺少字段 keys suffix", "prefix state 无效，按未知处理",
                       "state 无效", "缺少 frontmatter", "缺少 frontmatter；读取失败"):
            with self.subTest(reason=reason):
                self.assertIsNone(baseline._METADATA_ERROR.fullmatch(reason))

    def test_error_in_task_log_keeps_gate_closed(self):
        self.write(self.own, "current feature invalid")
        self.task["execution"]["taskChangedFileFingerprints"][self.own] = self.fingerprint(self.own)
        self.assertIsNone(self.classify())

    def test_owned_round_mixed_and_reported_files_are_not_unrelated(self):
        for key in ("taskChangedFiles", "taskMixedChangedFiles", "roundChangedFiles"):
            with self.subTest(key=key):
                task = copy.deepcopy(self.task)
                task["execution"].setdefault(key, []).append(self.old)
                self.assertIsNone(baseline.classify(task, self.result, self.context))
        result = {**self.result, "changed_files": self.result["changed_files"] + [self.old]}
        self.assertIsNone(baseline.classify(self.task, result, self.context))
        self.assertIsNone(baseline.classify(self.task, self.result, self.context, [self.old]))

    def test_unowned_or_stale_task_log_cannot_prove_scope(self):
        for change in ("missing_owner", "missing_fingerprint", "changed_content", "mixed"):
            with self.subTest(change=change):
                task = copy.deepcopy(self.task)
                if change == "missing_owner":
                    task["execution"]["taskChangedFiles"].remove(self.own)
                elif change == "missing_fingerprint":
                    task["execution"]["taskChangedFileFingerprints"].pop(self.own)
                elif change == "mixed":
                    task["execution"]["taskMixedChangedFiles"] = [self.own]
                else:
                    task["execution"]["taskChangedFileFingerprints"][self.own] = "stale"
                self.assertIsNone(baseline.classify(task, self.result, self.context))

    def test_known_log_valid_edit_can_be_observed_without_adopting_current_file_ownership(self):
        registered = self.task["execution"]["taskChangedFileFingerprints"][self.own]
        self.write(self.own, "current feature valid\nAdditional valid handoff notes")
        self.assertNotEqual(registered, self.fingerprint(self.own))
        original = copy.deepcopy((self.task, self.result, self.context))
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertTrue(baseline.matches(self.check, assessment, self.context))
        self.assertEqual((self.task, self.result, self.context), original)
        self.assertEqual(self.task["execution"]["taskChangedFileFingerprints"][self.own], registered)
        self.assertEqual(assessment["task_log_content_fingerprints"][self.own],
                         hashlib.sha256((self.root / self.own).read_bytes()).hexdigest())
        self.assertEqual(self.check["status"], "failed")
        self.assertIn("未更新文件归属指纹", " ".join(assessment["evidence"]))

    def mixed_log_receipt(self):
        self.task["id"] = "task-with-mixed-log"
        execution = self.task["execution"]
        execution["taskChangedFiles"].remove(self.own)
        execution["taskChangedFileFingerprints"].pop(self.own)
        execution["taskMixedChangedFiles"] = [self.own]
        execution["writeOwnership"] = {
            "version": 1, "attemptId": "attempt", "runId": "run", "worktree": str(self.root),
            "startedAt": "2026-11-19T10:00:00+00:00",
            "receipts": {self.own: {"fingerprint": self.fingerprint(self.own),
                                    "eventId": "write-log", "at": "2026-11-19T10:01:00+00:00"}},
            "events": [{"id": "write-log", "kind": "fileChange", "paths": [self.own],
                        "at": "2026-11-19T10:01:00+00:00"}],
        }
        self.task["knowledgeUsage"] = {"runs": [{"id": "run", "stage": "execution", "status": "completed",
            "cwd": str(self.root), "outputApplied": True, "createdAt": "2026-11-19T10:00:01+00:00",
            "updatedAt": "2026-11-19T10:02:00+00:00"}]}

    def test_mixed_log_exact_runner_receipt_observes_metadata_without_adopting_ownership(self):
        self.mixed_log_receipt()
        original = copy.deepcopy((self.task, self.result, self.context))
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertTrue(baseline.matches(self.check, assessment, self.context))
        self.assertEqual(assessment["task_log_paths"], [self.own])
        self.assertEqual(assessment["task_log_write_observations"][self.own]["run_id"], "run")
        self.assertEqual((self.task, self.result, self.context), original)
        self.assertEqual(self.check["status"], "failed")
        self.assertEqual(self.task["execution"]["taskMixedChangedFiles"], [self.own])
        self.assertNotIn(self.own, self.task["execution"]["taskChangedFileFingerprints"])
        self.assertTrue(baseline.current_task_matches(self.task, assessment))
        self.task["knowledgeUsage"]["runs"][0]["outputApplied"] = False
        self.assertFalse(baseline.current_task_matches(self.task, assessment))
        self.task["knowledgeUsage"]["runs"][0]["outputApplied"] = True
        self.write(self.own, "current feature externally edited valid")
        self.assertFalse(baseline.current_task_matches(self.task, assessment))

    def begin_next_receipt_round(self):
        write_ownership.begin(self.task["execution"], "next-attempt", self.root, "2026-11-19T11:00:00+00:00")
        write_ownership.start(self.task["execution"], "next-run", self.root, "2026-11-19T11:00:01+00:00")
        self.task["knowledgeUsage"]["runs"].append({"id": "next-run", "stage": "execution", "status": "started",
            "cwd": str(self.root), "outputApplied": False, "createdAt": "2026-11-19T11:00:01+00:00",
            "updatedAt": "2026-11-19T11:00:01+00:00"})

    def test_exact_historical_log_receipt_survives_new_empty_or_completed_read_only_round(self):
        self.mixed_log_receipt()
        assessment = self.classify()
        self.begin_next_receipt_round()
        for status, applied in (("started", False), ("completed", True)):
            with self.subTest(status=status):
                self.task["knowledgeUsage"]["runs"][-1].update(status=status, outputApplied=applied)
                original = copy.deepcopy((self.task, self.result, self.context))
                self.assertTrue(baseline.current_task_matches(self.task, assessment))
                current = self.classify()
                self.assertIsNotNone(current)
                self.assertEqual(current["task_log_write_observations"], assessment["task_log_write_observations"])
                self.assertEqual((self.task, self.result, self.context), original)
                self.assertEqual(self.check["status"], "failed")
                self.assertEqual(self.task["execution"]["taskMixedChangedFiles"], [self.own])
                self.assertNotIn(self.own, self.task["execution"]["taskChangedFileFingerprints"])

    def test_historical_log_observation_expires_when_receipt_or_completed_run_is_withdrawn(self):
        self.mixed_log_receipt()
        self.begin_next_receipt_round()
        assessment = self.classify()
        original = copy.deepcopy(self.task)
        for defect in ("history_removed", "receipt_removed", "run_removed", "run_unapplied", "run_reopened",
                       "duplicate_run", "wrong_cwd", "late_receipt"):
            with self.subTest(defect=defect):
                self.task = copy.deepcopy(original)
                state = self.task["execution"]["writeOwnershipHistory"][0]
                runs = self.task["knowledgeUsage"]["runs"]
                if defect == "history_removed": self.task["execution"]["writeOwnershipHistory"].clear()
                elif defect == "receipt_removed": state["receipts"].clear()
                elif defect == "run_removed": runs.pop(0)
                elif defect == "run_unapplied": runs[0]["outputApplied"] = False
                elif defect == "run_reopened": runs[0]["status"] = "started"
                elif defect == "duplicate_run": runs.append(copy.deepcopy(runs[0]))
                elif defect == "wrong_cwd": runs[0]["cwd"] += "-other"
                else: state["receipts"][self.own]["at"] = state["events"][0]["at"] = "2026-11-19T11:00:00+00:00"
                self.assertFalse(baseline.current_task_matches(self.task, assessment))
                with mock.patch.object(baseline, "_report") as runner:
                    self.assertIsNone(self.classify())
                    runner.assert_not_called()

    def test_historical_log_receipt_rejects_changed_bytes_or_mode(self):
        self.mixed_log_receipt()
        self.begin_next_receipt_round()
        assessment = self.classify()
        self.write(self.own, "current feature externally changed valid")
        self.assertFalse(baseline.current_task_matches(self.task, assessment))
        self.assertIsNone(self.classify())
        self.write(self.own, "current feature valid")
        source = self.root / self.own
        source.chmod(source.stat().st_mode ^ 0o100)
        self.assertFalse(baseline.current_task_matches(self.task, assessment))
        self.assertIsNone(self.classify())

    def test_historical_receipts_prefer_newest_exact_completed_write(self):
        self.mixed_log_receipt()
        self.begin_next_receipt_round()
        state = self.task["execution"]["writeOwnership"]
        state["receipts"] = {self.own: {"fingerprint": self.fingerprint(self.own),
            "eventId": "new-write", "at": "2026-11-19T11:01:00+00:00"}}
        state["events"] = [{"id": "new-write", "kind": "fileChange", "paths": [self.own],
            "at": "2026-11-19T11:01:00+00:00"}]
        self.task["knowledgeUsage"]["runs"][-1].update(status="completed", outputApplied=True,
            updatedAt="2026-11-19T11:02:00+00:00")
        self.assertEqual(self.classify()["task_log_write_observations"][self.own]["run_id"], "next-run")
        write_ownership.begin(self.task["execution"], "third-attempt", self.root, "2026-11-19T12:00:00+00:00")
        assessment = self.classify()
        self.assertEqual(assessment["task_log_write_observations"][self.own]["run_id"], "next-run")
        # An invalid newer record cannot make an older valid receipt newer or
        # mutate it; the observer can only use the remaining exact completed write.
        self.task["knowledgeUsage"]["runs"][-1]["outputApplied"] = False
        self.assertFalse(baseline.current_task_matches(self.task, assessment))
        self.assertEqual(self.classify()["task_log_write_observations"][self.own]["run_id"], "run")

    def test_mixed_log_observation_requires_bound_completed_runner_and_exact_write_event(self):
        self.mixed_log_receipt()
        original = copy.deepcopy(self.task)
        for defect in ("missing_task", "missing_attempt", "other_worktree", "missing_run", "duplicate_run",
                       "wrong_stage", "unapplied_output", "unfinished_run", "other_run_cwd", "missing_event",
                       "command_event", "wrong_event_path", "wrong_event_time", "late_receipt", "stale_bytes"):
            with self.subTest(defect=defect):
                self.task = copy.deepcopy(original)
                state = self.task["execution"]["writeOwnership"]
                runs = self.task["knowledgeUsage"]["runs"]
                if defect == "missing_task": self.task.pop("id")
                elif defect == "missing_attempt": state.pop("attemptId")
                elif defect == "other_worktree": state["worktree"] += "-other"
                elif defect == "missing_run": runs.clear()
                elif defect == "duplicate_run": runs.append(copy.deepcopy(runs[0]))
                elif defect == "wrong_stage": runs[0]["stage"] = "ask"
                elif defect == "unapplied_output": runs[0]["outputApplied"] = False
                elif defect == "unfinished_run": runs[0]["status"] = "running"
                elif defect == "other_run_cwd": runs[0]["cwd"] += "-other"
                elif defect == "missing_event": state["events"].clear()
                elif defect == "command_event": state["events"][0]["kind"] = "commandExecution"
                elif defect == "wrong_event_path": state["events"][0]["paths"] = [self.old]
                elif defect == "wrong_event_time": state["events"][0]["at"] = "2026-11-19T10:00:30+00:00"
                elif defect == "late_receipt":
                    state["receipts"][self.own]["at"] = state["events"][0]["at"] = "2026-11-19T11:00:00+00:00"
                else: state["receipts"][self.own]["fingerprint"] = "0" * 64
                with mock.patch.object(baseline, "_report") as runner:
                    self.assertIsNone(self.classify())
                    runner.assert_not_called()

    def test_mixed_log_receipt_cannot_hide_log_errors_query_miss_or_external_edits(self):
        for content in ("current feature invalid", "another feature valid", "current feature changed valid"):
            with self.subTest(content=content):
                self.set_mixed_log_fixture(content)
                self.assertIsNone(self.classify())

    def set_mixed_log_fixture(self, content):
        # Restore a fresh ownership fixture before recording each distinct write.
        self.task["execution"]["taskChangedFiles"] = [self.code, self.own]
        self.task["execution"]["taskChangedFileFingerprints"][self.own] = self.fingerprint(self.own)
        self.mixed_log_receipt()
        self.write(self.own, content)
        if content != "current feature changed valid":
            self.task["execution"]["writeOwnership"]["receipts"][self.own]["fingerprint"] = self.fingerprint(self.own)

    def test_mixed_log_receipt_does_not_relax_historical_errors_or_owned_code(self):
        self.mixed_log_receipt()
        self.write(self.old, "externally changed invalid")
        self.assertIsNone(self.classify())
        self.write(self.old, "old task invalid")
        self.write(self.code, "class ExternallyChanged {}")
        self.assertIsNone(self.classify())

    def test_known_log_edit_still_requires_current_valid_metadata_query_and_owned_code(self):
        self.write(self.own, "current feature invalid")
        self.assertIsNone(self.classify())
        self.write(self.own, "unrelated feature valid")
        self.assertIsNone(self.classify())
        self.write(self.own, "current feature valid\nnew notes")
        self.write(self.code, "class ExternallyChangedFeature {}")
        self.assertIsNone(self.classify())

    def test_committed_business_change_can_observe_logs_without_adopting_ownership(self):
        registered = self.task["execution"]["taskChangedFileFingerprints"][self.code]
        self.write(self.code, "class MergedFeature {}")
        self.git("add", self.code)
        self.git("commit", "-qm", "merged business change")
        self.context["head"] = self.git("rev-parse", "HEAD").strip()
        self.assertNotEqual(registered, self.fingerprint(self.code))
        for typed in (False, True):
            with self.subTest(typed=typed):
                if typed:
                    self.check.update(command="", spec={"type": "maintenance_log_scan", "args": {"query": "current feature"}})
                original = copy.deepcopy((self.task, self.result, self.context))
                assessment = self.classify()
                self.assertIsNotNone(assessment)
                self.assertEqual(assessment["committed_code_paths"], [self.code])
                self.assertTrue(baseline.matches(self.check, assessment, self.context))
                self.assertEqual((self.task, self.result, self.context), original)
                self.assertEqual(self.check["status"], "failed")
                self.assertEqual(self.task["execution"]["taskChangedFileFingerprints"][self.code], registered)

    def test_committed_business_change_does_not_cover_staged_or_unstaged_external_writes(self):
        self.write(self.code, "class MergedFeature {}")
        self.git("add", self.code)
        self.git("commit", "-qm", "merged business change")
        self.context["head"] = self.git("rev-parse", "HEAD").strip()
        self.write(self.code, "class ExternalFeature {}")
        with mock.patch.object(baseline, "_report") as runner:
            self.assertIsNone(self.classify())
            runner.assert_not_called()
        # A restored working file alone must not hide an outstanding index edit.
        self.git("add", self.code)
        self.write(self.code, "class MergedFeature {}")
        with mock.patch.object(baseline, "_report") as runner:
            self.assertIsNone(self.classify())
            runner.assert_not_called()

    def test_committed_business_change_does_not_cover_new_or_unknown_log_errors(self):
        self.write(self.code, "class MergedFeature {}")
        self.git("add", self.code)
        self.git("commit", "-qm", "merged business change")
        self.context["head"] = self.git("rev-parse", "HEAD").strip()
        for path, text in ((self.old, "changed old task invalid"),
                           (self.own, "current feature invalid"),
                           (self.old, "old task missing_unrecognized")):
            with self.subTest(path=path, text=text):
                self.write(self.old, "old task invalid")
                self.write(self.own, "current feature valid")
                self.write(path, text)
                if "missing_unrecognized" in text:
                    self.git("add", path)
                    self.git("commit", "-qm", "unknown historical diagnostic")
                    self.context["head"] = self.git("rev-parse", "HEAD").strip()
                self.assertIsNone(self.classify())

    def test_committed_business_change_requires_current_git_mode(self):
        self.write(self.code, "class MergedFeature {}")
        self.git("add", self.code)
        self.git("commit", "-qm", "merged business change")
        self.context["head"] = self.git("rev-parse", "HEAD").strip()
        self.git("config", "core.fileMode", "false")
        target = self.root / self.code
        target.chmod(target.stat().st_mode | 0o111)
        with mock.patch.object(baseline, "_report") as runner:
            self.assertIsNone(self.classify())
            runner.assert_not_called()

    def test_committed_code_index_change_during_scan_is_not_adopted(self):
        self.write(self.code, "class MergedFeature {}")
        self.git("add", self.code)
        self.git("commit", "-qm", "merged business change")
        self.context["head"] = self.git("rev-parse", "HEAD").strip()
        original = baseline._report
        calls = []

        def report(*args):
            result = original(*args)
            calls.append(1)
            if len(calls) == 2:
                self.write(self.code, "class ExternalFeature {}")
                self.git("add", self.code)
                self.write(self.code, "class MergedFeature {}")
            return result

        with mock.patch.object(baseline, "_report", side_effect=report):
            self.assertIsNone(self.classify())

    def test_known_log_valid_edit_during_scan_cannot_be_adopted(self):
        self.write(self.own, "current feature valid\nnew handoff")
        original = baseline._report
        calls = []

        def report(*args):
            result = original(*args)
            calls.append(1)
            if len(calls) == 2:
                self.write(self.own, "current feature valid\nchanged during scan")
            return result

        with mock.patch.object(baseline, "_report", side_effect=report):
            self.assertIsNone(self.classify())

    def test_documentation_only_and_global_log_requirements_are_not_exempt(self):
        variants = [
            {"delivery_kind": "documentation"}, {"scope": ["修复全库日志元数据"]},
            {"acceptance": ["所有日志扫描通过"]}, {"scope": ["repository-wide scan must pass"]},
        ]
        for variant in variants:
            with self.subTest(variant=variant):
                task = copy.deepcopy(self.task)
                task["plan"]["result"].update(variant)
                self.assertIsNone(baseline.classify(task, self.result, self.context))
        self.task["title"] = "全库日志维护"
        self.assertIsNone(self.classify())

    def test_risk_note_does_not_expand_approved_scope(self):
        self.task["plan"]["result"]["risks"] = ["全库日志扫描有既有错误"]
        self.task["plan"]["result"]["summary"] = "全库日志扫描失败，保留历史"
        self.assertIsNotNone(self.classify())

    def test_explicit_exclusions_in_saved_approval_do_not_require_global_log_work(self):
        approved = copy.deepcopy(self.task)
        exclusions = (
            "不包含全库日志清理", "不包括全仓日志元数据修复", "本任务无需修复全部历史日志",
            "不要求全库日志扫描完整通过", "全库日志清理不纳入本任务范围",
            "不包含全库日志清理，但本任务日志必须有效",
        )
        for exclusion in exclusions:
            for location in ("scope", "acceptance", "范围", "验收"):
                with self.subTest(exclusion=exclusion, location=location):
                    self.task = copy.deepcopy(approved)
                    if location in {"scope", "acceptance"}:
                        self.task["plan"]["result"][location].append(exclusion)
                    else:
                        self.task["plan"]["markdown"] += f"\n## {location}\n- {exclusion}。\n"
                    self.assertFalse(baseline.scope_requires_global_logs(self.task))
        # Exercise the actual baseline assessment as well: exclusions only
        # permit current scanning, never replace that scan or erase its failure.
        for location in ("scope", "acceptance", "markdown"):
            with self.subTest(assessment=location):
                self.task = copy.deepcopy(approved)
                if location == "markdown":
                    self.task["plan"]["markdown"] += "\n## 范围\n不包含全库日志清理。\n"
                else:
                    self.task["plan"]["result"][location].append("不包含全库日志清理")
                before = copy.deepcopy((self.task, self.result))
                self.assertIsNotNone(self.classify())
                self.assertEqual((self.task, self.result), before)
                self.assertEqual(self.check["status"], "failed")

    def test_exclusion_does_not_hide_positive_or_unknown_global_log_requirements(self):
        approved = copy.deepcopy(self.task)
        statements = (
            "必须完成全库日志清理",
            "范围覆盖全库，日志扫描必须通过",
            "不包含全库日志清理，但全库日志扫描必须通过",
            "不包含全库日志清理但全库日志扫描必须通过",
            "不包含全库日志清理但扫描必须完整通过",
            "不包含全库日志清理；仍必须完整通过",
            "全库日志扫描零错误；不包含全库日志清理",
            "不包含全库日志清理，同时要求全量日志扫描通过",
            "不包含全库日志清理并要求全库日志扫描通过",
            "可能不包含全库日志清理",
            "全库日志清理是否包含在范围内待确认",
            "不包含全库日志清理失败的情况",
        )
        for statement in statements:
            for location in ("scope", "acceptance", "markdown"):
                with self.subTest(statement=statement, location=location):
                    self.task = copy.deepcopy(approved)
                    if location == "markdown":
                        self.task["plan"]["markdown"] += f"\n## 范围\n{statement}。\n"
                    else:
                        self.task["plan"]["result"][location].append(statement)
                    self.assertTrue(baseline.scope_requires_global_logs(self.task))
                    with mock.patch.object(baseline, "_report") as report:
                        self.assertIsNone(self.classify())
                    report.assert_not_called()

    def test_approved_exclusion_cannot_override_other_approved_global_log_obligations(self):
        self.task["plan"]["result"]["scope"].append("不包含全库日志清理")
        self.task["plan"]["result"]["acceptance"].append("全库日志扫描必须通过")
        self.assertTrue(baseline.scope_requires_global_logs(self.task))
        self.task["plan"]["result"]["acceptance"] = ["Check feature"]
        self.task["plan"]["markdown"] += "\n## 验收\n全库日志扫描必须完整通过。\n"
        self.assertTrue(baseline.scope_requires_global_logs(self.task))

    def test_separate_guid_and_log_clauses_do_not_add_global_log_scope(self):
        for boundary in ("；", ";", "。"):
            for report in (
                "7个新增C#的.meta均存在且GUID在Assets全库唯一" + boundary + "新wiki/日志的本地链接目标存在。",
                "新wiki/日志的本地链接目标存在" + boundary + "7个新增C#的.meta均存在且GUID在Assets全库唯一。",
            ):
                with self.subTest(report=report):
                    self.task["plan"]["markdown"] = "# Plan\n## 验收\n" + report
                    self.assertFalse(baseline.scope_requires_global_logs(self.task))
                    self.assertIsNotNone(self.classify())

    def test_separate_clause_fix_keeps_explicit_global_log_requirements(self):
        for requirement in (
            "GUID在Assets全库唯一；全库日志扫描必须通过。",
            "日志本地链接有效。全仓扫描日志，全部错误清理。",
            "日志扫描覆盖全库；必须完整通过。",
            "Metadata GUIDs are unique; the repo-wide log scan must pass.",
            "GUID在Assets全库唯一；全部历史日志必须清理。",
        ):
            with self.subTest(requirement=requirement):
                self.task["plan"]["markdown"] = "# Plan\n## 验收\n" + requirement
                self.assertTrue(baseline.scope_requires_global_logs(self.task))
                self.assertIsNone(self.classify())

    def test_validation_handoff_disclaimer_is_not_a_new_full_scan_obligation(self):
        report = ("完整历史扫描仍exit2；维护扫描和历史AB拆分仍按原身份保留failed，"
                  "旧日志/工具与HEAD的对照不代表服务端全库扫描通过。未修范围外日志或AB工具。")
        self.task["plan"]["markdown"] = "# Plan\n## 验收\n### 本轮实际验证与交接\n- " + report
        self.assertFalse(baseline.scope_requires_global_logs(self.task))
        self.assertIsNotNone(self.classify())
        for requirement in ("但全库日志扫描必须完整通过。", "；请修复全部日志。", "；The repo-wide scan must pass.",
                            "；验收标准：全库日志扫描零错误。", "，验收标准：全库日志扫描零错误。"):
            with self.subTest(requirement=requirement):
                self.task["plan"]["markdown"] = "# Plan\n## 验收\n- " + report + requirement
                self.assertTrue(baseline.scope_requires_global_logs(self.task))
                self.assertIsNone(self.classify())

    def test_saved_approved_scope_and_acceptance_cannot_be_removed_from_worktree_plan(self):
        plan_path = self.root / "Plan.md"
        self.task["plan"]["finalPath"] = str(plan_path)
        plan_path.write_text("# Plan\n## Scope\nOnly the ad feature.\n")
        for heading in ("范围", "验收清单", "Requirements", "Acceptance criteria"):
            with self.subTest(heading=heading):
                self.task["plan"]["markdown"] = f"# Plan\n## {heading}\n全库日志扫描必须完整通过；修复全部日志。\n"
                self.assertTrue(baseline.scope_requires_global_logs(self.task))
                self.assertIsNone(self.classify())

    def test_later_worktree_appendices_cannot_expand_saved_approved_scope(self):
        plan_path = self.root / "Plan.md"
        self.task["plan"]["finalPath"] = str(plan_path)
        approved = self.task["plan"]["markdown"]
        for appendix in (
            "## 验收\n不包含全库历史格式清理；历史日志扫描失败继续保留。\n",
            "## Acceptance\nThe repo-wide log scan must pass.\n",
        ):
            with self.subTest(appendix=appendix):
                plan_path.write_text(approved + appendix)
                before = copy.deepcopy((self.task, self.result))
                self.assertFalse(baseline.scope_requires_global_logs(self.task))
                self.assertIsNotNone(self.classify())
                self.assertEqual((self.task, self.result), before)
                self.assertEqual(self.check["status"], "failed")

    def test_conflicting_or_invalid_approved_bodies_cannot_exempt_failed_scan(self):
        approved = self.task["plan"]["markdown"]
        for invalid in (
            {"markdown": approved, "result_markdown": approved + "\nDifferent approved words.\n"},
            {"markdown": [approved], "result_markdown": approved},
            {"markdown": approved, "result_markdown": {"text": approved}},
        ):
            with self.subTest(invalid=invalid):
                self.task["plan"]["markdown"] = invalid["markdown"]
                self.task["plan"]["result"]["markdown"] = invalid["result_markdown"]
                with mock.patch.object(baseline, "_report") as report:
                    self.assertTrue(baseline.scope_requires_global_logs(self.task))
                    self.assertIsNone(self.classify())
                    report.assert_not_called()
                self.assertEqual(self.check["status"], "failed")

    def test_result_saved_body_and_terminal_newline_compatibility_are_accepted(self):
        approved = self.task["plan"].pop("markdown")
        self.task["plan"]["result"]["markdown"] = approved
        self.assertFalse(baseline.scope_requires_global_logs(self.task))
        self.assertIsNotNone(self.classify())
        self.task["plan"]["markdown"] = approved.rstrip("\n")
        self.assertFalse(baseline.scope_requires_global_logs(self.task))
        self.assertIsNotNone(self.classify())

    def test_plan_background_quotes_and_fenced_examples_do_not_add_scope(self):
        self.task["plan"]["markdown"] = """# Plan
## 范围
实现广告规则。
## 验收
广告规则生效。
> 全库日志扫描必须完整通过。
```markdown
### 范围
修复全部日志。
```
    全库日志扫描必须完整通过。
### 历史记录
全库日志扫描必须完整通过。
## 风险
修复全部日志。
## 实施证据
全库日志扫描失败。
"""
        self.assertFalse(baseline.scope_requires_global_logs(self.task))
        self.assertIsNotNone(self.classify())

    def test_missing_worktree_plan_does_not_replace_saved_approval_authority(self):
        self.task["plan"]["finalPath"] = str(self.root / "missing.md")
        self.assertFalse(baseline.scope_requires_global_logs(self.task))
        self.assertIsNotNone(self.classify())

    def test_missing_saved_plan_fails_closed_even_when_worktree_body_exists(self):
        plan_path = self.root / "Plan.md"
        plan_path.write_text(self.task["plan"].pop("markdown"))
        self.task["plan"]["finalPath"] = str(plan_path)
        self.assertTrue(baseline.scope_requires_global_logs(self.task))
        self.assertIsNone(self.classify())

    def test_only_explicit_real_user_scope_directives_add_log_requirement(self):
        self.task["userInputHistory"] = [{"role": "user", "note": "请把全库日志修复纳入当前任务",
                                          "time": "2026-10-27T12:00:00+08:00"}]
        self.assertTrue(baseline.scope_requires_global_logs(self.task))
        self.assertIsNone(self.classify())
        self.task["userInputHistory"].append({"role": "user", "note": "全库日志另行维护，不纳入当前任务",
                                               "time": "2026-10-27T12:01:00+08:00"})
        self.assertFalse(baseline.scope_requires_global_logs(self.task))
        for role, note in (("assistant", "请修复全库日志"), ("user", "按照你的推荐修改"),
                           ("user", "全库日志扫描还在失败")):
            with self.subTest(role=role, note=note):
                self.task["userInputHistory"] = [{"role": role, "note": note}]
                self.assertFalse(baseline.scope_requires_global_logs(self.task))
                self.assertIsNotNone(self.classify())

    def test_unknown_global_error_and_metadata_error_fail_closed(self):
        for error in ("扫描入口失败", self.old + ": unexpected runtime failure"):
            with self.subTest(error=error), mock.patch.object(baseline, "_report", return_value={
                "errors": [error], "results": [{"source": "task", "path": self.own}]}):
                self.assertIsNone(self.classify())

    def test_do_not_edit_instruction_does_not_cancel_required_full_scan(self):
        self.task["userInputHistory"] = [{"role": "user", "note": "不要修复其他文件，但全库日志扫描必须完整通过"}]
        self.assertTrue(baseline.scope_requires_global_logs(self.task))
        self.assertIsNone(self.classify())

    def test_malformed_output_and_timeout_fail_closed(self):
        for error in (ValueError("invalid JSON"), subprocess.TimeoutExpired("scan", 30)):
            with self.subTest(error=error), mock.patch.object(baseline, "_report", side_effect=error):
                self.assertIsNone(self.classify())

    def test_symlink_to_even_identical_file_is_rejected(self):
        target = self.root / self.old
        content = target.read_bytes()
        elsewhere = self.root / "another.md"
        elsewhere.write_bytes(content)
        target.unlink()
        target.symlink_to(elsewhere)
        self.assertIsNone(self.classify())

    def test_context_and_check_change_invalidate_assessment(self):
        assessment = self.classify()
        for key in baseline.BASIS_KEYS:
            with self.subTest(context=key):
                context = {**self.context, key: "changed"}
                self.assertFalse(baseline.matches(self.check, assessment, context))
        for key in ("check_id", "scope", "command", "evidence", "status"):
            with self.subTest(check=key):
                self.assertFalse(baseline.matches({**self.check, key: "changed"}, assessment, self.context))
        self.context["head"] = "0" * 40
        self.assertIsNone(self.classify())

    def test_changes_during_scan_are_rejected(self):
        original = baseline._report
        calls = 0

        def report(*args):
            nonlocal calls
            result = original(*args)
            calls += 1
            if calls == 2:
                self.write(self.old, "edited during scan invalid")
            return result

        with mock.patch.object(baseline, "_report", side_effect=report):
            self.assertIsNone(self.classify())


if __name__ == "__main__":
    unittest.main()
