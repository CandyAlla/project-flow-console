"""Exercise recovery at the analysis lifecycle and CLI event boundaries."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from unittest import mock

import task_manager_analysis as analysis
import test_task_manager_analysis as fixtures
from test_task_manager_analysis import FIRST, SECOND, material, report


class AnalysisModelRecoveryTests(unittest.TestCase):
    # Reuse setup helpers, without inheriting or duplicating the original test suite.
    setUp = fixtures.AnalysisLifecycleTests.setUp
    git = fixtures.AnalysisLifecycleTests.git
    make_service = fixtures.AnalysisLifecycleTests.make_service
    wait = fixtures.AnalysisLifecycleTests.wait
    latest = fixtures.AnalysisLifecycleTests.latest

    def fixed_start(self, commit=None):
        return self.service.start(self.config, self.state, "1.18.0",
                                  dispatch_commit=commit or self.git("rev-parse", "HEAD").decode().strip())

    @staticmethod
    def save_session(documents, context):
        context.model_metadata({"_modelThreadId": SECOND, "_modelConnectionFingerprint": "connection-a",
                                "_modelMaterialDigest": analysis.document_material_fingerprint(documents)})

    def fixed_failure(self):
        def failing(requirements, documents, code, context):
            self.save_session(documents, context)
            raise analysis.AnalysisError("temporary unclassified failure", 502)
        self.service.model = failing
        result = self.wait(self.fixed_start()["runId"])
        self.assertEqual(result["status"], "error")
        return result

    def test_fixed_commit_error_resumes_after_material_recheck_and_service_reload(self):
        previous = self.fixed_failure()
        old_bytes = (self.service.directory / (previous["runId"] + ".json")).read_bytes()
        self.service = self.make_service()
        observations = []
        self.service.reader = mock.Mock(side_effect=material)

        def resumed(requirements, documents, code, context):
            observations.append((context.resume_session_id, context.resume_source_run_id, code["commit"]))
            return report(requirements)

        self.service.model = resumed
        with mock.patch.object(analysis, "model_connection_fingerprint", return_value="connection-a"):
            result = self.wait(self.fixed_start()["runId"])
        self.assertEqual(observations, [(SECOND, previous["runId"], previous["codeContext"]["commit"])])
        self.assertEqual(self.service.reader.call_count, 1)
        self.assertEqual(result["status"], "completed", result["error"])
        self.assertEqual(result["codeContext"]["evidenceFileCount"], 1)
        self.assertEqual((self.service.directory / (previous["runId"] + ".json")).read_bytes(), old_bytes)

    def test_changed_fixed_commit_body_or_connection_does_not_resume(self):
        for change in ("commit", "body", "connection"):
            with self.subTest(change=change):
                self.service.reader = material
                previous = self.fixed_failure()
                if change == "commit":
                    (self.repo / "new.py").write_text("OTHER = 1\n")
                    self.git("add", "new.py")
                    self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit",
                             "-qm", "New fixed version", "--no-gpg-sign")
                elif change == "body":
                    self.service.reader = lambda url, context: material(url, body="A changed product rule.")
                observations = []
                self.service.model = lambda *args: (observations.append(args[-1].resume_session_id) or report(*args))
                connection = "connection-b" if change == "connection" else "connection-a"
                with mock.patch.object(analysis, "model_connection_fingerprint", return_value=connection):
                    result = self.wait(self.fixed_start()["runId"])
                self.assertNotEqual(result["runId"], previous["runId"])
                self.assertEqual(observations, [""])
                self.assertEqual(result["status"], "completed", result["error"])

    def test_overload_then_rate_limit_resume_same_run_without_rereading_documents(self):
        observations = []
        self.service.reader = mock.Mock(side_effect=material)

        def recovering(requirements, documents, code, context):
            observations.append((context.resume_session_id, context.resume_source_run_id))
            self.save_session(documents, context)
            if len(observations) <= 2:
                raise analysis.ModelServiceError(("server_overloaded", "rate_limit")[len(observations) - 1])
            return report(requirements)

        self.service.model = recovering
        with mock.patch.object(analysis, "MODEL_RETRY_DELAYS", (0, 0)), \
                mock.patch.object(analysis, "model_connection_fingerprint", return_value="connection-a"):
            result = self.wait(self.fixed_start()["runId"])
        self.assertEqual(observations, [("", ""), (SECOND, result["runId"]), (SECOND, result["runId"])])
        self.assertEqual(len(self.service.runs), 1)
        self.assertEqual(self.service.reader.call_count, 1)
        self.assertEqual(result["_modelRetryCount"], 2)
        self.assertEqual(result["status"], "completed", result["error"])
        self.assertEqual(result["codeContext"]["evidenceFileCount"], 1)

    def test_temporary_failures_stop_after_two_retries(self):
        self.service.reader = mock.Mock(side_effect=material)
        self.service.model = mock.Mock(side_effect=analysis.ModelServiceError("server_overloaded"))
        with mock.patch.object(analysis, "MODEL_RETRY_DELAYS", (0, 0)):
            result = self.wait(self.fixed_start()["runId"])
        self.assertEqual(self.service.model.call_count, 3)
        self.assertEqual(self.service.reader.call_count, 1)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["_modelFailureKind"], "server_overloaded")
        self.assertFalse(result["_modelReportRejected"])
        self.assertIsNone(result["report"])
        self.assertFalse(self.latest()["canRetryRejectedReport"])

    def test_authentication_and_unclassified_errors_do_not_retry(self):
        for error in (analysis.ModelServiceError("authentication"), analysis.AnalysisError("unknown failure", 502)):
            with self.subTest(error=str(error)), mock.patch.object(analysis, "MODEL_RETRY_DELAYS", (0, 0)):
                self.service.model = mock.Mock(side_effect=error)
                result = self.wait(self.fixed_start()["runId"])
                self.assertEqual(self.service.model.call_count, 1)
                self.assertEqual(result["status"], "error")
                self.assertIsNone(result["report"])
                self.assertNotIn("_modelRetryCount", result)

    def test_cancel_during_backoff_prevents_next_model_attempt(self):
        waiting = threading.Event()
        original_update = self.service._update

        def update(run_id, **values):
            original_update(run_id, **values)
            if values.get("phase") == "retry_wait":
                waiting.set()

        self.service.model = mock.Mock(side_effect=analysis.ModelServiceError("server_overloaded"))
        with mock.patch.object(self.service, "_update", side_effect=update), \
                mock.patch.object(analysis, "MODEL_RETRY_DELAYS", (30, 120)):
            started = self.fixed_start()
            self.assertTrue(waiting.wait(3), "retry backoff did not begin")
            self.service.cancel("sample", started["runId"])
            result = self.wait(started["runId"])
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(self.service.model.call_count, 1)
        self.assertIsNone(result["report"])

    def test_cancelling_runs_stay_cancelled_after_reload_and_are_not_resumed(self):
        for fixed in (False, True):
            with self.subTest(fixed=fixed):
                def interrupted(requirements, documents, code, context):
                    self.save_session(documents, context)
                    raise analysis.AnalysisError("interrupted before cancellation finished")

                self.service.model = interrupted
                start = (self.fixed_start if fixed else
                         lambda: self.service.start(self.config, self.state, "1.18.0"))
                previous = self.wait(start()["runId"])
                self.service._update(previous["runId"], status="analyzing", phase="cancelling")
                self.service = self.make_service()
                restored = self.service.runs[previous["runId"]]
                self.assertEqual(restored["status"], "cancelled")
                self.assertEqual(restored["phase"], "cancelled")
                observations = []
                self.service.model = lambda *args: (observations.append(args[-1].resume_session_id) or report(*args))
                with mock.patch.object(analysis, "model_connection_fingerprint", return_value="connection-a"):
                    result = self.wait(start()["runId"])
                self.assertEqual(observations, [""])
                self.assertEqual(result["status"], "completed", result["error"])

    def test_connection_switch_failure_before_thread_started_cannot_resume_old_thread(self):
        connection, commands, prior_metadata = ["connection-a"], [], []
        original_process = analysis._run_process
        new_thread = "c1d56789-1234-4123-8123-123456789abc"

        def process(command, **kwargs):
            if command[0] != "/test/codex":
                return original_process(command, **kwargs)
            if "mcp" in command:
                return 0, b"[]", b""
            commands.append(command)
            if len(commands) == 1:
                kwargs["on_event"]({"type": "thread.started", "thread_id": SECOND})
                connection[0] = "connection-b"
            if len(commands) <= 2:
                kwargs["on_event"]({"type": "turn.failed", "error": {"codex_error_info": "server_overloaded"}})
                return 1, b"", b""
            current = next(iter(self.service.runs.values()))
            prior_metadata.append((current.get("_modelThreadId"), current.get("_resumeFromRunId")))
            kwargs["on_event"]({"type": "thread.started", "thread_id": new_thread})
            kwargs["watched_output"].write_text(json.dumps(report(self.state["requirements"])))
            return 0, b"", b""

        self.service.model = analysis._run_model
        with mock.patch.object(analysis, "MODEL_RETRY_DELAYS", (0, 0)), \
                mock.patch.object(analysis, "model_connection_fingerprint", side_effect=lambda *args, **kw: connection[0]), \
                mock.patch.object(analysis, "_model_executable", return_value="/test/codex"), \
                mock.patch.object(analysis.codex_connections, "background_connection", return_value={"id": "default"}), \
                mock.patch.object(analysis.codex_connections, "background_execution_options", return_value={"structuredOutput": "prompt"}), \
                mock.patch.object(analysis.codex_connections, "resolve", side_effect=lambda command, **kw: (command, {})), \
                mock.patch.object(analysis, "_run_process", side_effect=process):
            result = self.wait(self.fixed_start()["runId"])
        self.assertEqual(result["status"], "completed", result["error"])
        self.assertEqual(len(commands), 3)
        self.assertTrue(all("resume" not in command for command in commands))
        self.assertEqual(prior_metadata, [("", "")])
        self.assertEqual(result["_modelThreadId"], new_thread)
        self.assertEqual(result["_modelConnectionFingerprint"], "connection-b")

    def test_resumed_report_still_rejects_bad_code_quote(self):
        previous = self.fixed_failure()
        observations = []

        def bad_report(*args):
            observations.append(args[-1].resume_session_id)
            value = report(*args)
            value["requirementReviews"][0]["evidence"][-1]["quote"] = "VALUE = 999"
            return value

        self.service.model = bad_report
        with mock.patch.object(analysis, "model_connection_fingerprint", return_value="connection-a"):
            result = self.wait(self.fixed_start()["runId"])
        self.assertEqual(observations, [SECOND])
        self.assertNotEqual(result["runId"], previous["runId"])
        self.assertEqual(result["status"], "error")
        self.assertIn("引文与实际代码不符", result["error"])
        self.assertTrue(result["_modelReportRejected"])
        self.assertIsNone(result["report"])
        self.assertIn("_unvalidatedReport", result)


class AnalysisModelEventRecoveryTests(unittest.TestCase):
    def run_model(self, process, context=None):
        context = context or analysis.RunContext()
        requirements = [{"id": FIRST, "title": "Test", "description": "Complete behavior", "priority": "P00"}]
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(analysis, "_model_executable", return_value="/test/codex"), \
                mock.patch.object(analysis.codex_connections, "background_connection", return_value={"id": "default"}), \
                mock.patch.object(analysis.codex_connections, "background_execution_options", return_value={"structuredOutput": "prompt"}), \
                mock.patch.object(analysis.codex_connections, "resolve", side_effect=lambda command, **kw: (command, {})), \
                mock.patch.object(analysis, "_run_process", side_effect=process):
            return analysis._run_model(requirements, [], {"repoRoot": directory}, context)

    def test_terminal_capacity_error_is_classified_without_exposing_provider_message(self):
        metadata = []
        context = analysis.RunContext()
        context.model_metadata = metadata.append

        def process(command, **kwargs):
            if "mcp" in command:
                return 0, b"[]", b""
            kwargs["on_event"]({"type": "turn.failed", "error": {
                "message": "Selected model is at capacity. PRIVATE_PROVIDER_TOKEN", "codex_error_info": "server_overloaded"}})
            return 1, b"PRIVATE_STDOUT", b"PRIVATE_STDERR"

        with self.assertRaises(analysis.ModelServiceError) as caught:
            self.run_model(process, context)
        self.assertEqual(caught.exception.kind, "server_overloaded")
        visible = json.dumps(metadata, ensure_ascii=False) + str(caught.exception)
        self.assertNotIn("PRIVATE", visible)
        self.assertIn("容量不足", str(caught.exception))

    def test_command_output_containing_capacity_text_does_not_trigger_classification(self):
        def process(command, **kwargs):
            if "mcp" in command:
                return 0, b"[]", b""
            kwargs["on_event"]({"type": "item.completed", "item": {"id": "cmd", "type": "command_execution",
                "aggregated_output": "Selected model is at capacity."}})
            return 1, b"", b""

        with self.assertRaises(analysis.AnalysisError) as caught:
            self.run_model(process)
        self.assertNotIsInstance(caught.exception, analysis.ModelServiceError)

    def test_schema_rejection_retains_report_and_exact_issue_path(self):
        metadata = []
        context = analysis.RunContext()
        context.model_metadata = metadata.append
        value = report([{"id": FIRST, "description": "Complete behavior"}])
        value["decisionBrief"] = {"lead": "材料缺口", "agenda": [{
            "id": "missing", "title": "缺少材料", "discussionStage": "needs_material",
            "requirementIds": [FIRST], "findingIds": [], "reason": "缺少正文", "scenario": "需要补材料",
            "knownFacts": [{"text": "没有提供正文", "evidence": []}], "decisions": ["何时补齐？"],
            "decisionOptions": [], "proposal": "补充正文", "deliverable": "正文材料",
        }], "deliverySteps": []}

        def process(command, **kwargs):
            if "mcp" in command:
                return 0, b"[]", b""
            kwargs["watched_output"].write_text(json.dumps(value))
            return 0, b"", b""

        with self.assertRaises(analysis.ModelReportError):
            self.run_model(process, context)
        captured = next(row for row in metadata if "_unvalidatedReport" in row)
        self.assertEqual(captured["_unvalidatedReport"], value)
        paths = [issue["path"] for issue in captured["_reportDiagnostics"]["issues"]]
        self.assertIn("$.decisionBrief.agenda[0].knownFacts[0].evidence", paths)


if __name__ == "__main__":
    unittest.main()
