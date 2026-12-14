from __future__ import annotations

import copy
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import baseline_c210_compound_checks as baseline
import check_dependencies
import check_results
import server
import test_blocker_recovery_ui as recovery_ui


class C210CompoundChecksTests(unittest.TestCase):
    """Exercise controller admission/freshness, separate from live evidence."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="pfc-c210-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.file = self.root / "Source.cs"
        self.file.write_text("class Source {}\n")
        self.task_log = self.root / "Doc/logs/current.md"
        self.task_log.parent.mkdir(parents=True)
        self.task_log.write_text("# Current task\n")
        (self.task_log.parent / "old.md").write_text("# Historical metadata error\n")
        for args in (("init", "-q"), ("config", "user.name", "Fixture"),
                     ("config", "user.email", "fixture@example.invalid"),
                     ("add", "."), ("commit", "-qm", "initial"), ("tag", "history")):
            self.git(*args)
        self.head = self.git("rev-parse", "HEAD").strip()
        self.rules = [{"check_id": name, "scope": name + " scope", "required": True,
                       "phase": "implementation"} for name in sorted(baseline.REQUIRED_CHECKS)]
        self.context = {"worktree": str(self.root), "head": baseline.START, "code_digest": "code",
                        "plan_digest": "plan", "attachment_digest": "attachments"}
        self.receipt_context = {"worktree": str(self.root), "source_revision": "source",
                                "plan_revision": "plan", "rule_contract_digest": "rules"}
        self.failed = {"check_id": baseline.CHECK_ID, "scope": baseline.SCOPE, "status": "failed",
                       "command": baseline.SCAN + "\n" + baseline.COMPANION,
                       "evidence": "original 117 historical errors"}
        # Stand in for the one independently reviewed historical ledger row.
        self.patch(baseline, "REVIEWED_ROW_SHA256", new=baseline.logs._signature(self.failed))
        self.result = {"verification": [self.failed] + [dict(check_id=r["check_id"], scope=r["scope"],
                       status="passed", command="fixed check", evidence="observed", verification_context={
                           **self.receipt_context, "run_id": "supporting-run"}) for r in self.rules]}
        self.task = {"id": baseline.TASK_ID, "plan": {"approved": True}, "paths": {},
                     "worktree": {"path": str(self.root)}, "execution": {"result": self.result},
                     "knowledgeUsage": {"runs": [{"id": "supporting-run", "status": "completed",
                         "outputApplied": True, "cwd": str(self.root)}]}}
        fingerprints = {
            path.relative_to(self.root).as_posix(): hashlib.sha256(
                str(path.stat().st_mode).encode("ascii") + path.read_bytes()).hexdigest()
            for path in (self.file, self.task_log)
        }
        self.task["execution"].update(taskChangedFiles=list(fingerprints),
                                      taskChangedFileFingerprints=fingerprints)
        self.observation = {"files": {str(self.file): [baseline._sha(self.file.read_bytes()), self.file.stat().st_mode]},
                            "refs": {"history": self.head}, "source_exclusions": [],
                            "log_inputs_revision": baseline._log_inputs_revision(self.root),
                            "source_revision": {"source_revision": baseline._fresh_source(self.root, [])},
                            "observed": {"companion_status": "passed", "log_status": "failed"}}
        self.log = {"task_id": baseline.TASK_ID, "basis": dict(self.context),
                    "task_code_paths": ["Source.cs"], "task_log_paths": ["Doc/logs/current.md"],
                    "affected_paths": ["Doc/logs/old.md"], "errors": ["old metadata error"]}
        self.patch(baseline.task_rules, "view", return_value={"checks": self.rules})
        self.patch(baseline.task_rules, "validate_binding", return_value=[])
        self.patch(baseline.task_rules, "current_digest", return_value="rules")
        self.patch(baseline.approved_plan, "context", return_value={"status": "approved_saved_body"})
        self.patch(baseline.logs, "scope_requires_global_logs", return_value=False)

    def patch(self, owner, name, **kwargs):
        patcher = mock.patch.object(owner, name, **kwargs)
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True, stderr=subprocess.DEVNULL)

    def classify(self, observer=None, log=None):
        with mock.patch.object(baseline, "_git", return_value=subprocess.CompletedProcess([], 0, baseline.START.encode(), b"")), \
             mock.patch.object(baseline.logs, "classify", return_value=self.log if log is None else log), \
             mock.patch.object(baseline, "_observer", side_effect=observer, return_value=self.observation), \
             mock.patch.object(baseline, "_inputs_match", return_value=True):
            return baseline.classify(self.task, self.result, self.context,
                                     evidence_context=lambda *_: self.receipt_context)

    def run_controller_check(self):
        # Only replace unavailable historical checker inputs. The controller
        # registry, matcher, evidence gate and row projection are the real ones.
        original_git = baseline._git

        def fixture_git(root, *args, **kwargs):
            if args == ("rev-parse", "HEAD"):
                return subprocess.CompletedProcess([], 0, baseline.START.encode())
            return original_git(root, *args, **kwargs)

        def log_scan(task, result, context, round_paths=()):
            rows = result["verification"]
            if len(rows) == 1 and rows[0]["command"] == baseline.SCAN:
                return self.log
            return None

        with mock.patch.object(server, "execution_recheck_context", return_value=self.context), \
             mock.patch.object(server, "verification_evidence_context", return_value=self.receipt_context), \
             mock.patch.object(baseline, "_git", side_effect=fixture_git), \
             mock.patch.object(baseline.logs, "classify", side_effect=log_scan), \
             mock.patch.object(baseline, "_observer", return_value=self.observation):
            return server.blocking_verification_checks(self.task, self.result)

    def test_controller_routes_only_reviewed_row_and_rechecks_business_evidence(self):
        ledger = copy.deepcopy(self.result)
        self.assertEqual(self.run_controller_check(), [])
        execution = self.task["execution"]
        self.assertTrue(execution["checkResults"]["can_continue"])
        self.assertEqual(self.result, ledger)
        later = {**self.failed, "evidence": "a later execution failed a companion assertion"}
        self.result["verification"].append(later)
        self.assertEqual(self.run_controller_check(), [later])
        projected = execution["checkResults"]
        self.assertFalse(projected["can_continue"])
        failed = [(row["status"], row["route"]) for row in projected["items"] if row["status"] == "failed"]
        self.assertEqual(failed, [("failed", "notice"), ("failed", "blocking")])
        self.result["verification"][1]["status"] = "failed"
        self.assertEqual(self.run_controller_check(), [self.failed, self.result["verification"][1], later])
        self.assertNotIn("baselineC210CompoundAssessment", execution)

    def test_saved_notice_expires_when_controller_evidence_changes(self):
        self.assertEqual(self.run_controller_check(), [])
        key = "baselineC210CompoundAssessment"
        def current():
            return server.current_baseline_assessment(self.task, key, baseline, "scope_requires_compound",
                                                      context_provider=lambda: self.context)
        with mock.patch.object(server, "verification_evidence_context", return_value=self.receipt_context):
            self.assertIsNotNone(current())
        with mock.patch.object(server, "verification_evidence_context",
                               return_value={**self.receipt_context, "approved_plan_revision": "changed"}):
            self.assertIsNone(current())
        saved = self.task["execution"][key]
        prompt = server.baseline_prompt_evidence(saved)
        self.assertEqual(prompt["checks"], saved["checks"])
        self.assertEqual(prompt["evidence"], saved["evidence"])
        self.assertNotIn(str(self.file), json.dumps(prompt))
        changed = {**saved, "observation": {**saved["observation"], "refs": {}}}
        self.assertNotEqual(prompt["observation_digest"], server.baseline_prompt_evidence(changed)["observation_digest"])

    def test_scoped_business_receipt_requires_the_current_approved_plan(self):
        rule = self.rules[0]
        paths = ["Source.cs"]
        rule["input_dependencies"] = {"complete": True, "paths": paths}
        declaration = check_dependencies.declaration_digest(paths)
        revision = check_dependencies.fingerprint(self.root, paths)
        approved = "approved-plan-v1:" + "1" * 64
        self.receipt_context.update(approved_plan_revision=approved, check_dependencies={
            check_dependencies.identity(rule["check_id"], rule["scope"]): {
                "rule_contract_digest": "rules", "input_paths_digest": declaration, "dependency_revision": revision,
            },
        })
        receipt = self.result["verification"][1]["verification_context"]
        receipt.update(dependency_mode="approved-inputs-v1", input_paths_digest=declaration, dependency_revision=revision)
        self.assertIsNone(self.classify())
        receipt["plan_revision"] = approved
        self.assertIsNotNone(self.classify())

    @unittest.skipUnless(recovery_ui.NODE_BIN, "Node.js required")
    def test_ui_displays_historical_notice_and_later_blocking_failure_together(self):
        self.result["verification"].append({**self.failed, "evidence": "new failure from another run"})
        self.run_controller_check()
        response = mock.Mock(wfile=io.BytesIO())
        server.WorkflowHandler.send_json(response, {"ok": True, "task": self.task})
        public_task = json.loads(response.wfile.getvalue())["task"]
        self.assertNotIn("baselineC210CompoundAssessment", public_task["execution"])
        self.assertIn("baselineC210CompoundAssessment", self.task["execution"])
        recovery_ui.BlockerRecoveryUiTests.setUpClass()
        ui = recovery_ui.BlockerRecoveryUiTests()
        display = ui.evaluate("""({
          groups: renderUnifiedCheckResults(),
          reasons: task.execution.result.verification.map((row, i) => verificationRouteExplanation(row, i))
        })""", public_task, "health.capabilities.unifiedCheckResults = true;")
        self.assertIn('data-check-route="notice"', display["groups"])
        self.assertIn('data-check-route="blocking"', display["groups"])
        self.assertIn("提示，不阻塞本任务；原失败记录保留", display["reasons"][0])
        self.assertIn("仍需处理；原失败记录保留", display["reasons"][-1])

    def test_positive_preserves_failed_and_only_routes_exact_row_to_notice(self):
        original = copy.deepcopy((self.task, self.result))
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertTrue(baseline.matches(self.failed, assessment, self.context))
        self.assertEqual((self.task, self.result), original)
        with mock.patch.object(check_results, "_rule_requirements", wraps=check_results._rule_requirements):
            projected = check_results.build({"id": baseline.TASK_ID}, {"verification": [self.failed]},
                                           self.context, assessments=[assessment])
        self.assertEqual(projected["items"][0]["route"], "notice")
        self.assertEqual(projected["items"][0]["status"], "failed")
        self.assertEqual(self.failed["status"], "failed")
        self.failed["evidence"] += "; new failure"
        self.assertFalse(baseline.matches(self.failed, assessment, self.context))

    def test_extra_command_redirection_spec_and_scope_are_rejected(self):
        original = copy.deepcopy(self.failed)
        variants = [{"command": original["command"] + "\npython3 extra.py"},
                    {"command": original["command"] + " > /tmp/result"},
                    {"command": baseline.SCAN}, {"spec": None},
                    {"spec": {"type": "maintenance_log_scan", "args": {}}},
                    {"scope": baseline.SCOPE + " broader"}, {"status": "passed"}]
        for change in variants:
            with self.subTest(change=change):
                self.failed.clear(); self.failed.update(original); self.failed.update(change)
                with mock.patch.object(baseline, "_observer") as observer:
                    self.assertIsNone(baseline.classify(self.task, self.result, self.context))
                    observer.assert_not_called()

    def test_wrong_task_unapproved_global_cleanup_or_required_diagnostic_block(self):
        for change in ({"id": "other"}, {"plan": {"approved": False}}):
            with self.subTest(change=change):
                task = {**self.task, **change}
                self.assertTrue(baseline.scope_requires_compound(task))
        with mock.patch.object(baseline.logs, "scope_requires_global_logs", return_value=True):
            self.assertIsNone(self.classify())
        self.rules.append({"check_id": baseline.CHECK_ID, "required": True})
        self.assertIsNone(self.classify())

    def test_any_missing_failed_or_stale_business_receipt_blocks(self):
        original = copy.deepcopy(self.result["verification"])
        for name in baseline.REQUIRED_CHECKS:
            for failure in ("missing", "failed", "stale", "no_run", "no_evidence"):
                with self.subTest(check=name, failure=failure):
                    rows = copy.deepcopy(original)
                    row = next(r for r in rows if r["check_id"] == name)
                    if failure == "missing": rows.remove(row)
                    elif failure == "failed": rows.append({**row, "status": "failed"})
                    elif failure == "stale": row["verification_context"]["source_revision"] = "old"
                    elif failure == "no_run": row["verification_context"].pop("run_id")
                    else: row["evidence"] = ""
                    self.result["verification"] = rows
                    self.assertIsNone(self.classify())

    def test_missing_required_rule_or_unapplied_controller_run_blocks(self):
        removed = self.rules.pop()
        self.assertIsNone(self.classify())
        self.rules.append(removed)
        run = self.task["knowledgeUsage"]["runs"][0]
        for change in ({"status": "failed"}, {"outputApplied": False}, {"cwd": "/elsewhere"}):
            before = copy.deepcopy(run)
            run.update(change)
            self.assertIsNone(self.classify())
            run.clear(); run.update(before)

    def test_failed_observer_or_log_attribution_never_gets_notice(self):
        self.assertIsNone(self.classify(observer=ValueError("companion assertion failed")))
        self.assertIsNone(self.classify(log={}))

    def test_normal_review_run_does_not_invalidate_supporting_receipts(self):
        assessment = self.classify()
        self.task["knowledgeUsage"]["runs"].append({"id": "new-review", "status": "completed", "outputApplied": True})
        self.assertTrue(baseline.current_task_matches(self.task, assessment))
        self.task["knowledgeUsage"]["runs"][0]["status"] = "failed"
        self.assertFalse(baseline.current_task_matches(self.task, assessment))

    def test_notice_expires_if_ownership_changes_or_historical_log_is_touched(self):
        assessment = self.classify()
        self.assertTrue(baseline.current_task_matches(self.task, assessment))
        for change in ({"taskMixedChangedFiles": ["Source.cs"]},
                       {"taskMixedChangedFiles": ["Doc/logs/current.md"]},
                       {"roundChangedFiles": ["Doc/logs/old.md"]}):
            with self.subTest(change=change):
                task = copy.deepcopy(self.task)
                task["execution"].update(change)
                self.assertFalse(baseline.logs.current_task_matches(task, assessment["log_assessment"]))
                self.assertFalse(baseline.current_task_matches(task, assessment))

    def test_new_failed_business_check_or_changed_user_scope_invalidates(self):
        assessment = self.classify()
        self.result["verification"].append({**self.result["verification"][1], "status": "failed"})
        self.assertFalse(baseline.current_task_matches(self.task, assessment))
        self.result["verification"].pop()
        self.task["sourceRead"] = {"revision": "changed"}
        self.assertFalse(baseline.current_task_matches(self.task, assessment))

    def test_full_observation_rejects_file_mode_and_symlink_drift(self):
        self.assertTrue(baseline._inputs_match(self.observation, self.root))
        mode = self.file.stat().st_mode
        self.file.chmod(mode ^ 0o100)
        self.assertFalse(baseline._inputs_match(self.observation, self.root))
        self.file.chmod(mode)
        self.file.write_text("changed source")
        self.assertFalse(baseline._inputs_match(self.observation, self.root))
        self.file.unlink()
        target = self.root / "elsewhere.txt"; target.write_text("class Source {}\n")
        self.file.symlink_to(target)
        self.assertFalse(baseline._inputs_match(self.observation, self.root))

    def test_unlisted_source_and_historical_ref_drift_are_rejected(self):
        added = self.root / "new-source.txt"; added.write_text("additional source")
        self.assertFalse(baseline._inputs_match(self.observation, self.root))
        added.unlink()
        self.git("commit", "--allow-empty", "-qm", "new history")
        self.git("tag", "-f", "history")
        self.assertFalse(baseline._inputs_match(self.observation, self.root))

    def test_pure_parser_never_evaluates_module_imports(self):
        parser = b"raise RuntimeError('module executed')\ndef method(source, name):\n    return source\ndef canonical(source):\n    return strip_csharp_comments(source)\n"
        comment = "def strip_csharp_comments(text):\n    return text.strip()"
        comments = ("raise RuntimeError('comments module executed')\n" + comment + "\n").encode()
        with mock.patch.dict(baseline.PINNED, {baseline.PARSER: baseline._sha(parser)}), \
             mock.patch.object(baseline, "COMMENT_FUNCTION_SHA", baseline._sha(comment.encode())):
            method, canonical = baseline._pure_parsers(parser, comments)
            self.assertEqual(method("x", "name"), "x")
            self.assertEqual(canonical(" x "), "x")
            for changed_parser, changed_comments in ((parser + b"\n# modified", comments),
                                                       (parser, comments.replace(b"text.strip()", b"text.upper()")),
                                                       (parser, comments.replace(b"def strip", b"@injected()\ndef strip"))):
                with self.assertRaises(ValueError):
                    baseline._pure_parsers(changed_parser, changed_comments)

    def test_changed_runner_basis_or_helper_bytes_cannot_reuse_assessment(self):
        assessment = self.classify()
        with mock.patch.object(baseline, "_runner_digest", return_value="different implementation"):
            self.assertFalse(baseline.matches(self.failed, assessment, self.context))
            self.assertIsNone(self.classify())
        with mock.patch.object(baseline, "_LOADED_RUNNER_SHA", "old worker implementation"):
            self.assertFalse(baseline.matches(self.failed, assessment, self.context))
            self.assertIsNone(self.classify())
        self.assertFalse(baseline.matches(self.failed, assessment, {**self.context, "plan_digest": "changed"}))
        # The first fixed observer read must pin the companion before any AST
        # parser or Git source operations can run.
        with mock.patch.object(baseline, "_safe", return_value=self.file), \
             mock.patch.object(baseline, "_pure_parsers") as parser:
            with self.assertRaisesRegex(ValueError, "Reviewed companion changed"):
                baseline._observer(self.task, self.result, self.root, self.context, self.log)
            parser.assert_not_called()


if __name__ == "__main__":
    unittest.main()
