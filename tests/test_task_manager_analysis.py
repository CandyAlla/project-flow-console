from __future__ import annotations

import copy
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import task_manager_analysis as analysis
from task_manager_analysis_contract import AnalysisContractError


URL = "https://example.feishu.cn/docx/document1"
FIRST = "b1d56789-1234-4123-8123-123456789abc"
SECOND = "a1d56789-1234-4123-8123-123456789abc"


def material(url, context=None, **extra):
    return {"url": url, "title": "Document", "body": "<title>Document</title><p>A complete product rule.</p>",
            "sections": [], "coverage": "complete", "missingSections": [], "missingAttachments": [], **extra}


def report(requirements, documents=None, code_context=None, context=None):
    result = {"summary": "分析结果", "requirementReviews": [
        {"requirementId": row["id"], "summary": "需核对实现", "conditions": "未明确人群",
         "materialSufficiency": "sufficient", "evidence": [{"kind": "requirement", "sourceId": row["id"],
             "quote": row["description"], "lineStart": 0, "lineEnd": 0}]} for row in requirements],
        "findings": [], "dependencies": [], "priorities": [
            {"requirementId": row["id"], "urgency": "undetermined", "reason": "业务影响尚不明确"} for row in requirements],
        "questions": [], "limitations": ["本报告只提供建议"]}
    result["requirementReviews"][0]["evidence"].append({"kind": "code", "sourceId": "code.py", "quote": "VALUE = 1",
                                                       "lineStart": 1, "lineEnd": 1})
    return result


class AnalysisLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.repo / "code.py").write_bytes(b"VALUE = 1\r\n")
        self.git("add", "code.py")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "Initial", "--no-gpg-sign")
        self.config = {"id": "sample", "repoRoot": str(self.repo)}
        self.root = self.base / "runtime" / "_personal" / "task-manager"
        self.state = {"projectId": "sample", "revision": 7, "sources": [
            {"id": "source", "name": "Source", "url": "https://example.feishu.cn/base/base?view=vew1",
             "viewId": "vew1", "mapping": {"title": "fldTitle"}, "options": {"ownerFilter": "", "defaultVersion": ""}, "refreshedAt": "old"}],
            "requirements": [{"id": FIRST, "sourceId": "source", "projectId": "sample", "version": "1.18.0",
                              "title": "First", "description": "Complete behavior", "priority": "P00", "prdUrl": URL, "binding": None}],
            "pendingChanges": [], "versionPrefs": {}}
        self.service = self.make_service()

    def git(self, *args):
        return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-C", str(self.repo), *args],
                              check=True, capture_output=True).stdout

    def make_service(self, **kwargs):
        instance = analysis.AnalysisService(self.root, self.base / "runtime", reader=kwargs.pop("reader", material),
                                            model=kwargs.pop("model", report), **kwargs)
        self.addCleanup(instance.shutdown)
        return instance

    def wait(self, run_id):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with self.service.lock:
                if run_id not in self.service.contexts:
                    return copy.deepcopy(self.service.runs[run_id])
            time.sleep(0.01)
        self.fail("analysis did not finish")

    def start(self, version="1.18.0"):
        return self.service.start(self.config, self.state, version)

    def latest(self, version="1.18.0"):
        return self.service.get("sample", version, self.state, self.config)

    def test_complete_snapshot_persists_without_catalog_or_task_writes_and_hides_body(self):
        before = copy.deepcopy(self.state)
        started = self.start()
        run = self.wait(started["runId"])
        self.assertEqual(run["status"], "completed", run["error"])
        self.assertEqual(self.state, before)
        self.assertEqual(run["scope"]["catalogRevision"], 7)
        self.assertEqual(run["scope"]["requirementIds"], [FIRST])
        self.assertEqual(run["report"]["priorities"][0]["sourcePriority"], "P00")
        self.assertEqual(run["coverage"]["readDocuments"], 1)
        self.assertTrue(run["documents"][0]["body"])
        self.assertTrue(run["documents"][0]["digest"])
        public = self.latest()
        self.assertNotIn("body", public["documents"][0])
        self.assertFalse(public["stale"])
        self.assertFalse(any(key.startswith("_") for key in public))
        path = self.service.directory / (started["runId"] + ".json")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(path.read_text())["documents"][0]["body"], material(URL)["body"])
        self.assertFalse(list(self.root.glob("*.sqlite*")))
        self.assertFalse((self.base / "runtime" / "sample" / "tasks").exists())
        restored = self.make_service()
        self.assertEqual(restored.get("sample", "1.18.0", self.state, self.config)["runId"], started["runId"])

    def test_whole_version_deduplicates_prd_and_keeps_requirements_without_prd(self):
        self.state["requirements"].extend([
            {**self.state["requirements"][0], "id": SECOND},
            {**self.state["requirements"][0], "id": "missing", "prdUrl": ""},
            {**self.state["requirements"][0], "id": "other-version", "version": "1.17.0"},
        ])
        calls = []
        self.service.reader = lambda url, context: (calls.append(url) or material(url))
        run = self.wait(self.start()["runId"])
        self.assertEqual(calls, [URL])
        self.assertEqual(run["scope"]["requirementIds"], [FIRST, SECOND, "missing"])
        self.assertEqual(run["documents"][0]["requirementIds"], [FIRST, SECOND])
        self.assertEqual(run["coverage"]["missingPrdRequirementIds"], ["missing"])
        self.assertEqual(run["coverage"]["requirementsWithReadPrd"], 2)
        self.assertEqual(run["status"], "partial")

    def test_empty_version_means_unassigned_not_all_requirements(self):
        self.state["requirements"].append({**self.state["requirements"][0], "id": SECOND, "version": ""})
        run = self.wait(self.start("")["runId"])
        self.assertEqual(run["scope"]["requirementIds"], [SECOND])
        self.assertEqual(run["version"], "")
        self.assertEqual(self.latest("")["runId"], run["runId"])

    def test_document_failure_and_unread_attachments_are_explicit_partial_coverage(self):
        self.state["requirements"].append({**self.state["requirements"][0], "id": SECOND, "prdUrl": URL + "2"})
        def reader(url, context):
            if url.endswith("2"):
                raise analysis.source_reading.SourceReadError("keychain secret-token-123")
            return material(url, missingAttachments=["图片未读取"])
        self.service.reader = reader
        run = self.wait(self.start()["runId"])
        self.assertEqual(run["status"], "partial")
        self.assertEqual(run["coverage"]["partialDocumentIds"], ["D001"])
        self.assertEqual(run["coverage"]["failedDocumentIds"], ["D002"])
        self.assertNotIn("secret-token", json.dumps(run))
        self.assertEqual(run["documents"][1]["body"], "")

    def test_same_version_double_click_reuses_run_other_version_rejected(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        self.service.model = lambda *args: (entered.set(), release.wait(2), report(*args))[-1]
        first = self.start()
        self.assertTrue(entered.wait(2))
        self.assertEqual(self.start()["runId"], first["runId"])
        self.state["requirements"].append({**self.state["requirements"][0], "id": SECOND, "version": "other"})
        with self.assertRaises(analysis.AnalysisError) as caught:
            self.start("other")
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(self.service.counts(), {"runningJobs": 1, "queuedJobs": 0})
        self.assertEqual(self.service.counts("other"), {"runningJobs": 0, "queuedJobs": 0})
        release.set()
        self.wait(first["runId"])

    def test_cancel_during_read_keeps_material_and_never_calls_model(self):
        entered = threading.Event()
        def reader(url, context):
            entered.set()
            context.cancelled.wait(2)
            context.check()
        self.service.reader = reader
        self.service.model = mock.Mock()
        started = self.start()
        self.assertTrue(entered.wait(2))
        self.service.cancel("sample", started["runId"])
        run = self.wait(started["runId"])
        self.assertEqual(run["status"], "cancelled")
        self.service.model.assert_not_called()
        self.assertEqual(self.service.counts(), {"runningJobs": 0, "queuedJobs": 0})
        with self.assertRaises(analysis.AnalysisError):
            self.service.cancel("other", started["runId"])

    def test_shared_slots_queue_and_cancel_before_any_reader_or_model_starts(self):
        slots = self.base / "slots"
        slots.mkdir()
        with (slots / "slot-1.lock").open("a+") as held:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.service.slot_dir, self.service.max_jobs = slots, 1
            self.service.reader, self.service.model = mock.Mock(), mock.Mock()
            started = self.start()
            self.assertEqual(self.service.counts(), {"runningJobs": 0, "queuedJobs": 1})
            self.service.cancel("sample", started["runId"])
            self.assertEqual(self.wait(started["runId"])["status"], "cancelled")
        self.service.reader.assert_not_called()
        self.service.model.assert_not_called()

    def test_orphaned_active_run_is_error_after_service_restart(self):
        run = self.wait(self.start()["runId"])
        run.update(status="analyzing", phase="analyzing", report=None)
        self.service._persist(run)
        restored = self.make_service()
        current = restored.get("sample", "1.18.0", self.state, self.config)
        self.assertEqual(current["status"], "error")
        self.assertIn("重启", current["error"])
        self.assertTrue(json.loads((self.service.directory / (run["runId"] + ".json")).read_text())["documents"][0]["body"])

    def test_evidence_validation_failure_keeps_unvalidated_report_private(self):
        self.service.model = lambda *args: {**report(*args), "priorities": []}
        run = self.wait(self.start()["runId"])
        self.assertEqual(run["status"], "error")
        self.assertIsNone(run["report"])
        self.assertIn("逐项覆盖", run["error"])
        self.assertIn("_unvalidatedReport", run)
        self.assertNotIn("_unvalidatedReport", self.latest())

    def test_binding_revision_and_version_group_changes_do_not_make_content_stale(self):
        self.wait(self.start()["runId"])
        self.state["revision"] += 1
        self.state["versionPrefs"]["1.18.0"] = "history"
        self.state["requirements"][0]["binding"] = {"projectId": "sample", "taskId": SECOND}
        self.state["requirements"][0]["updatedAt"] = "new"
        self.state["sources"][0]["refreshedAt"] = "new"
        self.assertFalse(self.latest()["stale"])
        self.state["requirements"][0]["description"] += "changed rule"
        self.assertTrue(self.latest()["stale"])

    def test_source_scope_change_and_new_pending_requirement_make_result_stale(self):
        self.wait(self.start()["runId"])
        before = copy.deepcopy(self.state)
        self.state["sources"][0]["options"]["ownerFilter"] = "new owner"
        self.assertTrue(self.latest()["stale"])
        self.state = before
        self.state["pendingChanges"].append({"id": "change", "kind": "new", "sourceId": "source", "incoming": {"version": "1.18.0", "title": "New"}})
        self.assertTrue(self.latest()["stale"])

    def test_untracked_source_content_change_detected_even_when_status_names_do_not_change(self):
        extra = self.repo / "extra.py"
        extra.write_text("UNTRACKED = 1\n")
        self.wait(self.start()["runId"])
        self.assertFalse(self.latest()["stale"])
        extra.write_text("UNTRACKED = 2\n")
        self.assertTrue(self.latest()["stale"])

    def test_large_working_and_staged_diffs_are_hashed_without_truncating_the_tail(self):
        large = self.repo / "large.txt"
        large.write_text("initial\n")
        self.git("add", "large.txt")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", "Track fixture", "--no-gpg-sign")
        # Exceeds the old 8 MiB process limit while remaining under the Git cap.
        large.write_bytes(b"a" * (9 * 1024 * 1024) + b"first tail\n")
        first = analysis._code_context(self.repo.resolve())
        with large.open("ab") as handle:
            handle.write(b"changed beyond the former limit\n")
        changed = analysis._code_context(self.repo.resolve())
        self.assertNotEqual(first["fingerprint"], changed["fingerprint"])
        self.git("add", "large.txt")
        staged = analysis._code_context(self.repo.resolve())
        self.assertTrue(staged["dirty"])
        self.assertNotEqual(changed["fingerprint"], staged["fingerprint"])

    def test_git_diff_remains_bounded_and_rejects_oversized_output(self):
        (self.repo / "code.py").write_text("VALUE = 1\n" + "# changed\n" * 200)
        with mock.patch.object(analysis, "MAX_GIT_DIFF_BYTES", 1024):
            with self.assertRaisesRegex(analysis.AnalysisError, "输出超过安全上限"):
                analysis._code_context(self.repo.resolve())

    def test_working_tree_change_during_model_marks_result_partial_and_stale(self):
        def changing_model(*args):
            (self.repo / "code.py").write_text("VALUE = 2\n")
            result = report(*args)
            result["requirementReviews"][0]["evidence"][-1]["quote"] = "VALUE = 2"
            return result
        self.service.model = changing_model
        run = self.wait(self.start()["runId"])
        self.assertEqual(run["status"], "partial")
        self.assertTrue(run["codeContext"]["changedDuringAnalysis"])
        self.assertTrue(run["stale"])

    def test_code_evidence_hash_checks_ignored_files_and_preserves_crlf(self):
        (self.repo / ".gitignore").write_text("ignored.py\n")
        (self.repo / "ignored.py").write_bytes(b"IGNORED = 1\r\n")
        def code_model(*args):
            result = report(*args)
            result["requirementReviews"][0]["evidence"].append({"kind": "code", "sourceId": "ignored.py", "quote": "IGNORED = 1",
                                                               "lineStart": 1, "lineEnd": 1})
            return result
        self.service.model = code_model
        run = self.wait(self.start()["runId"])
        self.assertEqual(run["status"], "completed", run["error"])
        self.assertIn("ignored.py", run["_codeEvidenceFiles"])
        (self.repo / "ignored.py").write_bytes(b"IGNORED = 2\r\n")
        self.assertTrue(self.latest()["stale"])
        hashes = {}
        self.assertEqual(analysis._code_reader(self.repo, hashes)("code.py"), "VALUE = 1\r\n")

    def test_code_evidence_rejects_traversal_and_symlink_escape(self):
        outside = self.base / "outside.py"
        outside.write_text("secret")
        (self.repo / "escape.py").symlink_to(outside)
        reader = analysis._code_reader(self.repo, {})
        for path in ["../outside.py", str(outside), "./code.py", "folder//code.py", ".git/config", "escape.py"]:
            with self.subTest(path=path), self.assertRaises((analysis.AnalysisError, OSError)):
                reader(path)

    def test_total_material_limit_fails_without_model_or_truncating_saved_body(self):
        self.service.model = mock.Mock()
        with mock.patch.object(analysis, "MAX_TOTAL_BODY", 10):
            run = self.wait(self.start()["runId"])
        self.assertEqual(run["status"], "error")
        self.assertEqual(run["documents"][0]["body"], material(URL)["body"])
        self.service.model.assert_not_called()

    def test_missing_code_evidence_is_partial_with_explicit_limitation(self):
        def no_code(*args):
            result = report(*args)
            result["requirementReviews"][0]["evidence"].pop()
            return result
        self.service.model = no_code
        run = self.wait(self.start()["runId"])
        self.assertEqual(run["status"], "partial")
        self.assertEqual(run["codeContext"]["evidenceFileCount"], 0)
        self.assertIn("本次未取得可核验的代码引用", " ".join(run["report"]["limitations"]))

    def test_incomplete_requirement_review_remains_partial_with_code_and_prd(self):
        def incomplete(*args):
            result = report(*args)
            result["requirementReviews"][0]["materialSufficiency"] = "partial"
            return result
        self.service.model = incomplete
        run = self.wait(self.start()["runId"])
        self.assertEqual(run["status"], "partial")
        self.assertEqual(run["codeContext"]["evidenceFileCount"], 1)
        self.assertEqual(run["coverage"]["readDocuments"], 1)

    def test_shutdown_rejects_new_work_and_stops_queued_work(self):
        self.service.shutdown()
        with self.assertRaises(analysis.AnalysisError) as caught:
            self.start()
        self.assertEqual(caught.exception.status, 503)

    def seed_resumable_error(self):
        run = self.wait(self.start()["runId"])
        self.service._update(run["runId"], status="error", phase="error", error="model timeout",
                             _modelThreadId=SECOND, _modelConnectionFingerprint="connection-a",
                             _modelMaterialDigest=analysis.document_material_fingerprint(run["documents"]))
        return run

    def test_same_material_error_resumes_only_after_reread_and_still_validates_report(self):
        previous = self.seed_resumable_error()
        observed, reads = [], []
        self.service.reader = lambda url, context: (reads.append(url) or material(url))
        def resume_model(requirements, documents, code, context):
            observed.append((context.resume_session_id, context.resume_source_run_id))
            return report(requirements)
        self.service.model = resume_model
        with mock.patch.object(analysis, "model_connection_fingerprint", return_value="connection-a"):
            run = self.wait(self.start()["runId"])
        self.assertEqual(reads, [URL])
        self.assertEqual(observed, [(SECOND, previous["runId"])])
        self.assertEqual(run["status"], "completed", run["error"])
        self.assertEqual(run["codeContext"]["evidenceFileCount"], 1)
        self.assertNotIn("_modelThreadId", self.latest())

    def test_changed_resume_evidence_connection_or_scope_starts_fresh(self):
        original_state = copy.deepcopy(self.state)
        for change in ("requirement", "body", "coverage", "attachment", "code", "connection", "thread"):
            with self.subTest(change=change), mock.patch.object(analysis, "model_connection_fingerprint", return_value="connection-a") as connection:
                self.state = copy.deepcopy(original_state)
                self.service.reader, self.service.model = material, report
                (self.repo / "code.py").write_bytes(b"VALUE = 1\r\n")
                previous = self.seed_resumable_error()
                if change == "requirement":
                    self.state["requirements"][0]["description"] = "A changed rule"
                elif change == "body":
                    self.service.reader = lambda url, context: material(url, body="Changed PRD body")
                elif change == "coverage":
                    self.service.reader = lambda url, context: material(url, coverage="partial", missingSections=["Unknown rule"])
                elif change == "attachment":
                    self.service.reader = lambda url, context: material(url, missingAttachments=["Unread diagram"])
                elif change == "code":
                    (self.repo / "code.py").write_text("VALUE = 1\nOTHER = 2\n")
                elif change == "connection":
                    connection.return_value = "connection-b"
                elif change == "thread":
                    self.service._update(previous["runId"], _modelThreadId="--last")
                observed = []
                self.service.model = lambda *args: (observed.append(args[3].resume_session_id) or report(*args))
                run = self.wait(self.start()["runId"])
                self.assertEqual(observed, [""])
                self.assertIn(run["status"], {"completed", "partial"}, run["error"])

    def test_newer_terminal_run_prevents_reusing_older_error_session(self):
        with mock.patch.object(analysis, "model_connection_fingerprint", return_value="connection-a"):
            for status in ("completed", "partial", "cancelled"):
                with self.subTest(status=status):
                    self.service.model = report
                    self.seed_resumable_error()
                    newer = self.wait(self.start()["runId"])
                    self.service._update(newer["runId"], status=status)
                    observed = []
                    self.service.model = lambda *args: (observed.append(args[3].resume_session_id) or report(*args))
                    self.wait(self.start()["runId"])
                    self.assertEqual(observed, [""])


class AnalysisProcessTests(unittest.TestCase):
    def test_analysis_effort_override_is_local_and_never_raises_existing_effort(self):
        for value in ("ultra", "xhigh", "max", "high", "medium", "low", "minimal"):
            command = ["codex", "-c", f'model_reasoning_effort="{value}"', "exec"]
            original = list(command)
            lowered = analysis._analysis_reasoning_command(command)
            expected = "high" if value in {"ultra", "xhigh", "max"} else value
            self.assertEqual(lowered[2], f'model_reasoning_effort="{expected}"')
            self.assertEqual(command, original)
        self.assertEqual(analysis._analysis_reasoning_command(["codex", "exec"]), ["codex", "exec"])
        with self.assertRaises(analysis.AnalysisError):
            analysis._analysis_reasoning_command(["codex", "-c", 'model_reasoning_effort="ultra"',
                                                 "-c", 'model_reasoning_effort="low"', "exec"])

    def test_connection_fingerprint_excludes_credentials_but_tracks_mode_argv_and_home(self):
        environment = {"CODEX_HOME": "/profile", "SECRET_TOKEN": "first"}
        command = ["/codex", "-c", 'model="same"', "exec"]
        with mock.patch.object(analysis.codex_connections, "resolve", side_effect=lambda *args, **kwargs: (list(command), dict(environment))):
            before = analysis.model_connection_fingerprint("/codex", mode="api")
            environment["SECRET_TOKEN"] = "second"
            self.assertEqual(before, analysis.model_connection_fingerprint("/codex", mode="api"))
            self.assertNotEqual(before, analysis.model_connection_fingerprint("/codex", mode="other"))
            environment["CODEX_HOME"] = "/other-profile"
            self.assertNotEqual(before, analysis.model_connection_fingerprint("/codex", mode="api"))
            environment["CODEX_HOME"] = "/profile"
            command[2] = 'model="changed"'
            self.assertNotEqual(before, analysis.model_connection_fingerprint("/codex", mode="api"))

    def test_resume_uses_exact_session_and_reapplies_isolation_with_fresh_fallback_on_connection_change(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / "codex"
            executable.write_text("fixture")
            executable.chmod(0o700)
            requirements = [{"id": FIRST, "title": "Test", "description": "UNIQUE_FULL_MATERIAL", "priority": "P00"}]
            result, captured, metadata = report(requirements), [], []
            context = analysis.RunContext()
            context.resume_session_id = SECOND
            context.resume_source_run_id = FIRST
            context.model_metadata = metadata.append
            def resolve(command, **kwargs):
                return [command[0], "-c", 'model_reasoning_effort="ultra"', *command[1:]], {"CODEX_HOME": "/same-profile", "SECRET": "never-log"}
            def process(command, **kwargs):
                if "mcp" in command:
                    return 0, b'[{"name":"writer"}]', b""
                captured.append((command, kwargs["stdin_text"]))
                kwargs["on_event"]({"type": "thread.started", "thread_id": "--last"})
                kwargs["on_event"]({"type": "thread.started", "thread_id": SECOND})
                kwargs["watched_output"].write_text(json.dumps(result))
                return 0, b"", b""
            with mock.patch.object(analysis.codex_cli, "discover_candidates", return_value=[executable]), \
                 mock.patch.object(analysis.codex_connections, "background_connection", return_value={"id": "api"}), \
                 mock.patch.object(analysis.codex_connections, "background_execution_options", return_value={"structuredOutput": "prompt"}), \
                 mock.patch.object(analysis.codex_connections, "resolve", side_effect=resolve), \
                 mock.patch.object(analysis, "_run_process", side_effect=process):
                context.resume_connection_fingerprint = analysis.model_connection_fingerprint(str(executable), mode="api")
                self.assertEqual(analysis._run_model(requirements, [], {"repoRoot": str(root)}, context), result)
                context.resume_connection_fingerprint = "connection-changed-after-material-check"
                analysis._run_model(requirements, [], {"repoRoot": str(root)}, context)
            command, prompt = captured[0]
            self.assertIn("resume", command)
            self.assertEqual(command[-2:], [SECOND, "-"])
            self.assertNotIn("--last", command)
            self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
            self.assertLess(command.index("--sandbox"), command.index("resume"))
            self.assertEqual(command[command.index("-a") + 1], "never")
            self.assertIn("mcp_servers.writer.enabled=false", command)
            for feature in ("shell_tool", "unified_exec", "apps", "plugins", "hooks", "browser_use", "computer_use", "multi_agent"):
                self.assertIn(feature, command)
            self.assertIn('model_reasoning_effort="high"', command)
            self.assertNotIn("--output-schema", command)
            self.assertIn(FIRST, prompt)
            self.assertIn("禁止再次检索", prompt)
            self.assertNotIn("UNIQUE_FULL_MATERIAL", prompt)
            self.assertNotIn("resume", captured[1][0])
            self.assertIn("UNIQUE_FULL_MATERIAL", captured[1][1])
            self.assertEqual([value["_modelThreadId"] for value in metadata if "_modelThreadId" in value], [SECOND, SECOND])
            self.assertNotIn("never-log", json.dumps(metadata))

    def test_event_callback_cannot_turn_an_expired_process_into_success(self):
        with tempfile.TemporaryDirectory() as directory:
            context, diagnostics = analysis.RunContext(), []
            def slow_callback(event):
                time.sleep(.1)
            command = [sys.executable, "-c", "print('{\"type\":\"turn.started\"}\\n'*50, end='')"]
            started = time.monotonic()
            with self.assertRaises(analysis.AnalysisError) as caught:
                analysis._run_process(command, cwd=Path(directory), context=context, timeout=.3,
                                      on_event=slow_callback, on_diagnostic=diagnostics.append)
            self.assertEqual(caught.exception.status, 504)
            self.assertLess(time.monotonic() - started, 2)
            self.assertEqual(diagnostics[0]["outcome"], "timeout")
            self.assertIsNone(context.process)

    def test_process_streams_split_json_events_and_retains_safe_timeout_diagnostics(self):
        with tempfile.TemporaryDirectory() as directory:
            events, diagnostics = [], []
            script = ("import sys,time; "
                      "sys.stdout.write('{\"type\":\"turn.'); sys.stdout.flush(); time.sleep(.15); "
                      "print('started\"}'); sys.stdout.flush(); time.sleep(30)")
            with self.assertRaises(analysis.AnalysisError):
                analysis._run_process([sys.executable, "-c", script], cwd=Path(directory),
                                      context=analysis.RunContext(), timeout=.5,
                                      on_event=events.append, on_diagnostic=diagnostics.append)
            self.assertEqual(events, [{"type": "turn.started"}])
            self.assertEqual(diagnostics[0]["outcome"], "timeout")
            self.assertGreater(diagnostics[0]["stdoutBytes"], 0)
            self.assertEqual(set(diagnostics[0]), {"outcome", "returnCode", "stdoutBytes", "stderrBytes"})

    def test_process_output_is_bounded_and_timeout_is_enforced(self):
        with tempfile.TemporaryDirectory() as directory:
            for command, timeout, limit in [
                ([sys.executable, "-c", "print('x'*10000)"], 3, 100),
                ([sys.executable, "-c", "import time; time.sleep(30)"], 0.1, 100),
            ]:
                with self.subTest(command=command), self.assertRaises(analysis.AnalysisError):
                    context = analysis.RunContext()
                    analysis._run_process(command, cwd=Path(directory), context=context, timeout=timeout, limit=limit)
                self.assertIsNone(context.process)

    def test_cancel_kills_registered_process_and_prevents_following_launch(self):
        with tempfile.TemporaryDirectory() as directory:
            context, errors = analysis.RunContext(), []
            def invoke():
                try:
                    analysis._run_process([sys.executable, "-c", "import time; time.sleep(30)"],
                                          cwd=Path(directory), context=context, timeout=10)
                except Exception as exc:
                    errors.append(exc)
            thread = threading.Thread(target=invoke)
            thread.start()
            deadline = time.monotonic() + 2
            while context.process is None and time.monotonic() < deadline:
                time.sleep(0.01)
            process = context.process
            self.assertIsNotNone(process)
            context.cancel()
            thread.join(3)
            self.assertFalse(thread.is_alive())
            self.assertIsNotNone(process.poll())
            self.assertIsInstance(errors[0], analysis.AnalysisCancelled)
            with mock.patch.object(analysis.subprocess, "Popen") as start, self.assertRaises(analysis.AnalysisCancelled):
                analysis._run_process([sys.executable, "-c", "pass"], cwd=Path(directory), context=context, timeout=1)
            start.assert_not_called()

    def test_inventory_failures_are_classified_without_starting_model_or_exposing_secrets(self):
        isolation_error = "无法确认模型的只读工具隔离，未启动分析模型。"
        cases = [
            ("auth_conflict", 1, b"", b"Error: failed to load bootstrap configuration\n\nCaused by:\n"
             b"    model_providers.private_provider: provider auth cannot be combined with env_key\n"
             b"    in `model_providers`\nSTDERR_SECRET",
             "Codex 连接认证配置冲突：同一提供方同时配置了 auth 和 env_key，未启动分析模型。请统一该连接的认证方式后重试。"),
            ("bootstrap_config", 1, b"", b"Error: failed to load bootstrap configuration\nSTDERR_SECRET",
             "Codex 连接配置加载失败，未启动分析模型。请检查当前连接配置后重试。"),
            ("other_cli_failure", 2, b'[{"name":"safe","env":{"API_KEY":"INVENTORY_SECRET"}}]', b"STDERR_SECRET",
             "Codex CLI 工具清单读取失败（退出码 2），未启动分析模型。请检查本机连接后重试。"),
            ("invalid_json", 0, b"INVENTORY_SECRET", b"STDERR_SECRET", isolation_error),
            ("invalid_shape", 0, b'{"name":"INVENTORY_SECRET"}', b"STDERR_SECRET", isolation_error),
            ("missing_name", 0, b'[{"env":{"API_KEY":"INVENTORY_SECRET"}}]', b"STDERR_SECRET", isolation_error),
            ("invalid_name", 0, b'[{"name":"INVENTORY_SECRET/invalid"}]', b"STDERR_SECRET", isolation_error),
        ]
        for label, code, output, error, expected in cases:
            with self.subTest(case=label):
                context = analysis.RunContext()
                metadata, progress, diagnostics = [], [], []
                context.model_metadata = metadata.append
                context.model_progress = progress.append
                context.model_diagnostics = diagnostics.append
                with mock.patch.object(analysis, "_model_executable", return_value="/test/codex"), \
                        mock.patch.object(analysis.codex_connections, "background_connection", return_value={"id": "default"}), \
                        mock.patch.object(analysis.codex_connections, "background_execution_options", return_value={"structuredOutput": "prompt"}), \
                        mock.patch.object(analysis.codex_connections, "resolve", side_effect=lambda command, **kwargs: (command, {"API_KEY": "CONNECTION_SECRET"})), \
                        mock.patch.object(analysis, "_run_process", return_value=(code, output, error)) as run:
                    with self.assertRaises(analysis.AnalysisError) as raised:
                        analysis._run_model([], [], {"repoRoot": "/test/repo"}, context)
                self.assertEqual(str(raised.exception), expected)
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0], ["/test/codex", "mcp", "list", "--json"])
                observable = json.dumps([str(raised.exception), metadata, progress, diagnostics])
                for private in ("STDERR_SECRET", "INVENTORY_SECRET", "CONNECTION_SECRET", "private_provider"):
                    self.assertNotIn(private, observable)

    def test_model_runs_in_readonly_sandbox_with_mcp_and_plugins_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / "codex"
            executable.write_text("test fixture")
            executable.chmod(0o700)
            requirements = [{"id": FIRST, "title": "Test", "description": "body", "priority": "P00"}]
            result = report(requirements)
            calls, progress, diagnostics = [], [], []
            context = analysis.RunContext()
            context.model_progress = progress.append
            context.model_diagnostics = diagnostics.append
            def run(command, **kwargs):
                calls.append((command, kwargs))
                if "mcp" in command:
                    return 0, b'[{"name":"computer-use"}]', b""
                for event in [
                    {"type": "item.started", "item": {"id": "cmd-1", "type": "command_execution", "command": "private command"}},
                    {"type": "item.updated", "item": {"id": "cmd-1", "type": "command_execution", "aggregated_output": "private output"}},
                    {"type": "item.completed", "item": {"id": "cmd-1", "type": "command_execution"}},
                    {"type": "item.completed", "item": {"id": "msg-1", "type": "agent_message", "text": "private body"}},
                ]:
                    kwargs["on_event"](event)
                    if event.get("item", {}).get("id") == "cmd-1" and event["type"] == "item.completed":
                        self.assertEqual(progress[-1]["completedCommandCount"], 1)
                        self.assertEqual(progress[-1]["phase"], "thinking")
                kwargs["on_diagnostic"]({"outcome": "completed", "returnCode": 0, "stdoutBytes": 100, "stderrBytes": 0})
                kwargs["watched_output"].write_text(json.dumps(result))
                return 0, b"", b""
            with mock.patch.object(analysis.codex_cli, "discover_candidates", return_value=[executable]), \
                 mock.patch.object(analysis.codex_connections, "background_connection", return_value={"id": "default"}), \
                 mock.patch.object(analysis.codex_connections, "background_execution_options", return_value={"structuredOutput": "prompt", "multiAgent": True}), \
                 mock.patch.object(analysis.codex_connections, "resolve", side_effect=lambda command, **kwargs: (command, {"private": "secret"})), \
                 mock.patch.object(analysis, "_run_process", side_effect=run):
                self.assertEqual(analysis._run_model(requirements, [], {"repoRoot": str(root)}, context), result)
            command, options = calls[1]
            self.assertIn("mcp_servers.computer-use.enabled=false", command)
            self.assertIn('web_search="disabled"', command)
            self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
            self.assertEqual(command[command.index("-a") + 1], "never")
            self.assertEqual(command[-1], "-")
            self.assertNotIn(options["stdin_text"], command)
            for feature in ("apps", "plugins", "hooks", "browser_use", "computer_use", "multi_agent"):
                self.assertIn(feature, command)
            self.assertNotIn("secret", options["stdin_text"])
            self.assertEqual(progress[-1]["commandCount"], 1)
            self.assertEqual(progress[-1]["completedCommandCount"], 1)
            self.assertEqual(progress[-1]["phase"], "generating")
            self.assertTrue(progress[-1]["lastActivityAt"])
            self.assertNotIn("private", json.dumps(progress))
            self.assertEqual(diagnostics[0]["outcome"], "completed")


if __name__ == "__main__":
    unittest.main()
