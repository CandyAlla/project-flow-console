import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase, mock

import task_manager_analysis as analysis
import task_manager_http
from director_store import DirectorStore
from task_manager import Manager, manager_root
from test_task_manager import MAPPING, result
from test_task_manager_analysis import material
from test_task_manager_routes import FakeHandler


FIRST = "b1d56789-1234-4123-8123-123456789abc"
SECOND = "a1d56789-1234-4123-8123-123456789abc"


class DirectorAnalysisProgressTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = manager_root(self.base)
        self.root.mkdir(parents=True)
        (self.root / "settings.json").write_text('{"enabled":true}')
        self.service = analysis.AnalysisService(self.root, self.base)
        self.addCleanup(self.service.shutdown)
        self.scope = {"projectId": "sample", "version": "2.0"}
        self.record = {
            **self.scope, "runId": FIRST, "status": "reading", "phase": "reading",
            "createdAt": "2026-01-01T00:00:00Z", "updatedAt": "2026-01-01T00:02:00Z",
            "progress": {"completed": 3, "total": 5},
            "coverage": {"totalRequirements": 9, "readDocuments": 2, "failedDocumentIds": ["D001"]},
            "report": {"privateBody": "secret text" * 5000}, "_modelThreadId": "private",
        }

    def progress(self, *ids, **scope):
        rows = [{"selected": True, "status": "waiting", "analysisRunId": run_id} for run_id in ids]
        return analysis.director_progress(self.root, {**self.scope, "enabled": True, "items": rows, **scope})

    def test_poll_reads_only_a_bounded_header_of_the_linked_run_and_refreshes_on_replace(self):
        self.service._persist(self.record)
        self.service._persist({**self.record, "runId": SECOND, "createdAt": "2026-02-01"})
        first_path = self.service.directory / (FIRST + ".json")
        sizes = []

        class TracedReader(io.BufferedReader):
            def readline(self, size=-1):
                sizes.append(size)
                return super().readline(size)

        def open_record(path, mode):
            self.assertEqual(path, first_path)
            return TracedReader(io.FileIO(path, mode))

        with mock.patch.object(Path, "open", open_record), mock.patch.object(
                analysis, "_code_context", side_effect=AssertionError("director polled Git")):
            for _ in range(2):
                progress = self.progress(FIRST)
                self.assertEqual([progress[k] for k in ("completed", "total", "readDocuments", "failedDocuments")],
                                 [3, 5, 2, 1])
                self.assertEqual(progress["requirementCount"], 9)
                self.assertNotIn("privateBody", str(progress))
                self.assertNotIn("private", str(progress))
        self.assertEqual(len(sizes), 1)
        self.assertTrue(0 < sizes[0] < first_path.stat().st_size)
        self.assertEqual(json.loads(first_path.read_bytes()), self.record)

        self.service._persist({**self.record, "status": "analyzing", "phase": "analyzing",
                               "modelProgress": {"phase": "reading_code", "startedAt": "start", "lastActivityAt": "now",
                                                 "commandCount": 8, "completedCommandCount": 7, "argv": "private"}})
        self.assertEqual(self.progress(FIRST)["modelActivity"], {
            "phase": "reading_code", "startedAt": "start", "lastActivityAt": "now",
            "commandCount": 8, "completedCommandCount": 7})
        self.assertEqual(self.progress(SECOND, FIRST)["runId"], SECOND)
        self.assertIsNone(self.progress(FIRST, projectId="other"))
        self.assertIsNone(self.progress(FIRST, version="3.0"))
        self.assertIsNone(self.progress("../../outside"))
        self.assertIsNone(self.progress(FIRST, enabled=False))

    def test_oversized_first_line_and_an_older_writer_rewriting_it_keep_actual_progress(self):
        self.record.update(status="error", phase="error", error="需核对的材料错误" * 8000)
        self.service._persist(self.record)
        original = self.progress(FIRST)
        self.assertEqual(original["status"], "error")
        self.assertEqual(original["error"], self.record["error"][:1000])
        path = self.service.directory / (FIRST + ".json")
        run = json.loads(path.read_bytes())
        run.update(error="服务中断", phase="interrupted")
        replacement = path.with_suffix(".tmp")
        replacement.write_text(json.dumps(run))
        replacement.replace(path)
        self.assertEqual(self.progress(FIRST)["phase"], "interrupted")
        self.assertEqual(self.progress(FIRST)["error"], "服务中断")

    def test_legacy_record_follows_its_actual_writer_across_replacements_and_restart(self):
        directory = self.service.directory
        directory.mkdir()
        target = directory / (FIRST + ".json")

        def legacy_publish(status, phase):
            temp = directory / "legacy.tmp"
            temp.write_text(json.dumps({**self.record, "status": status, "phase": phase}))
            temp.replace(target)

        with self.service._process_lock(), mock.patch.object(analysis.json, "load", wraps=json.load) as full_read:
            legacy_publish("reading", "reading")
            self.assertEqual(self.progress(FIRST)["status"], "reading")
            self.assertEqual(self.progress(FIRST)["status"], "reading")
            self.assertEqual(full_read.call_count, 1)
            legacy_publish("analyzing", "analyzing")
            self.assertEqual(self.progress(FIRST)["status"], "analyzing")
            self.assertEqual(full_read.call_count, 2)
        restored = analysis.AnalysisService(self.root, self.base)
        self.addCleanup(restored.shutdown)
        current = self.progress(FIRST)
        self.assertEqual((current["status"], current["phase"]), ("error", "interrupted"))
        self.assertTrue(current["error"])

    def test_active_analysis_publishes_real_processed_documents_and_terminal_cancellation(self):
        model_entered, release = Event(), Event()
        self.addCleanup(release.set)

        def model(requirements, documents, code, context):
            context.model_progress({"phase": "thinking", "commandCount": 3, "completedCommandCount": 3,
                                    "startedAt": "start", "lastActivityAt": "now"})
            model_entered.set()
            release.wait(5)
            context.check()

        self.service.model = model
        url = "https://example.feishu.cn/docx/test"
        self.service.reader = mock.Mock(side_effect=[material(url), analysis.AnalysisError("unavailable")])
        state = {"projectId": "sample", "requirements": [{"id": "req", "version": "2.0", "prdUrl": url},
                 {"id": "second", "version": "2.0", "prdUrl": url + "2"}]}
        code = {"fingerprint": "unchanged", "repoRoot": str(self.base)}
        with mock.patch.object(analysis, "_code_context", return_value=code):
            run_id = self.service.start({"id": "sample", "repoRoot": str(self.base)}, state, "2.0")["runId"]
            self.assertTrue(model_entered.wait(5))
            progress = self.progress(run_id)
            self.assertEqual((progress["status"], progress["completed"], progress["total"],
                              progress["readDocuments"], progress["failedDocuments"]), ("analyzing", 2, 2, 1, 1))
            self.assertEqual(progress["modelActivity"]["commandCount"], 3)
            thread = self.service.contexts[run_id].thread
            self.service.cancel("sample", run_id)
            self.assertEqual(self.progress(run_id)["phase"], "cancelling")
            release.set()
            thread.join(5)
            self.assertFalse(thread.is_alive())
        cancelled = self.progress(run_id)
        self.assertEqual((cancelled["status"], cancelled["phase"]), ("cancelled", "cancelled"))

    def test_stages_match_the_work_being_performed_and_a_partial_report_is_terminal(self):
        stages = []

        def stage():
            current = self.progress(*self.service.runs)
            stages.append((current["status"], current["phase"], current["completed"]))

        def code_context(repo, context):
            stage()
            return {"fingerprint": "f", "repoRoot": str(repo)}

        def read_document(url, context):
            stage()
            return material(url)

        def validate(report, *args):
            stage()
            return {"limitations": [], "requirementReviews": []}

        def model(*args):
            stage()
            return {}

        self.service.reader, self.service.model, self.service.validator = read_document, model, validate
        state = {"projectId": "sample", "requirements": [
            {"id": "req", "version": "2.0", "prdUrl": "https://example.feishu.cn/docx/test"}]}
        with mock.patch.object(analysis, "_code_context", code_context):
            # Keep the worker from finishing before its thread is captured.
            with self.service.lock:
                run_id = self.service.start({"id": "sample", "repoRoot": str(self.base)}, state, "2.0")["runId"]
                thread = self.service.contexts[run_id].thread
                self.assertEqual(self.progress(run_id)["phase"], "queued")
            thread.join(5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(stages, [("reading", "checking_code", 0), ("reading", "reading", 0),
                                  ("analyzing", "analyzing", 1), ("analyzing", "validating", 1),
                                  ("analyzing", "validating", 1)])
        current = self.progress(run_id)
        self.assertEqual((current["status"], current["phase"]), ("partial", "done"))

    def request(self, path, body=None, *, mode="hub", authorized=True):
        payload = {**self.scope, **body} if body is not None else None
        handler = FakeHandler("/api/task-manager/" + path, payload, authorized)
        task_manager_http.handle(handler, runtime_base=self.base, mode=mode, token="test",
                                 method="POST" if payload is not None else "GET",
                                 projects=lambda: [{"id": "sample"}], task_lookup=mock.Mock(),
                                 single_project="sample" if mode == "single" else "")
        return handler

    def test_hub_and_worker_return_the_same_snapshot_on_read_select_configure_and_pause(self):
        catalog = Manager(self.root).connect_source("sample", result([
            {"key": "A", "title": "需求", "version": "2.0", "owner": "我"}]), MAPPING, {})
        requirement_id = catalog["requirements"][0]["id"]
        select = {"selected": True, "requirementId": requirement_id}
        self.assertIsNone(self.request("director/settings", {"enabled": True}).result["analysisProgress"])
        self.assertIsNone(self.request("director/select", select).result["analysisProgress"])
        store = DirectorStore(self.root)
        claim = store.claim("sample", "2.0", requirement_id)
        self.assertTrue(store.finish("sample", "2.0", requirement_id, claim["token"], "waiting",
                                     "正在核对依赖", analysis_run_id=FIRST))
        self.service._persist({**self.record, "status": "error", "phase": "error", "error": "分析未完成"})
        query = "director?projectId=sample&version=2.0"
        for mode in ("hub", "single"):
            self.assertTrue(self.request("context", mode=mode).result["directorAnalysisProgress"])
            for path, body in ((query, None), ("director/select", select), ("director/settings", {"owner": "我"})):
                with self.subTest(mode=mode, path=path):
                    response = self.request(path, body, mode=mode)
                    self.assertEqual(response.status, 200)
                    active = response.result["analysisProgress"]
                    self.assertEqual((active["status"], active["error"], active["runId"]), ("error", "分析未完成", FIRST))
                    self.assertEqual(self.request(path, body, mode=mode, authorized=False).status, 403)
        self.assertIsNone(self.request("director/settings", {"enabled": False}).result["analysisProgress"])
        self.assertIsNone(self.request(query).result["analysisProgress"])
        self.request("director/settings", {"enabled": True})
        self.assertIsNone(self.request("director/select", {**select, "selected": False}).result["analysisProgress"])
