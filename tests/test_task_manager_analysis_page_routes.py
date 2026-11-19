from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import hub
import server
import task_manager
import task_manager_analysis as analysis
import task_manager_http as adapter
from tests.test_task_manager_routes import FakeHandler


FIRST = "b1d56789-1234-4123-8123-123456789abc"
SECOND = "a1d56789-1234-4123-8123-123456789abc"
MISSING = "c1d56789-1234-4123-8123-123456789abc"
ASSETS = {
    "/manager/analysis": "task-manager-analysis.html",
    "/manager/analysis/": "task-manager-analysis.html",
    "/task-manager-analysis.js": "task-manager-analysis.js",
    "/task-manager-analysis.css": "task-manager-analysis.css",
}


class AnalysisPageRouteTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name) / "runtime"
        self.root = task_manager.manager_root(self.base)
        self.project = {"id": "sample", "name": "Sample", "repoRoot": "/registered/repository"}
        self.projects = mock.Mock(return_value=[self.project])
        self.lookup = mock.Mock()

    def enable(self):
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "settings.json").write_text('{"enabled":true}')

    def call(self, path, authorized=True):
        handler = FakeHandler(path, authorized=authorized)
        adapter.handle(handler, runtime_base=self.base, method="GET", mode="hub", token="private-token",
                       projects=self.projects, task_lookup=self.lookup)
        return handler

    def test_page_assets_remain_opt_in_without_creating_storage(self):
        for path in ASSETS:
            with self.subTest(path=path):
                self.assertTrue(adapter.handles(path))
                response = self.call(path, authorized=False)
                self.assertEqual(response.status, 404)
                self.assertEqual(response.reads, 0)
        self.projects.assert_not_called()
        self.lookup.assert_not_called()
        self.assertFalse(self.base.exists())

    def test_enabled_page_assets_use_fixed_paths_and_original_csp_without_private_reads(self):
        self.enable()
        with mock.patch("task_manager_analysis.get_service") as factory:
            for path, filename in ASSETS.items():
                with self.subTest(path=path):
                    response = self.call(path, authorized=False)
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.result["path"], Path(adapter.__file__).parent / filename)
                    self.assertIn("script-src 'self'", response.result["csp"])
                    self.assertIn("frame-ancestors 'none'", response.result["csp"])
                    self.assertNotIn("unsafe-inline", response.result["csp"])
                    self.assertEqual(response.reads, 0)
            factory.assert_not_called()
        self.projects.assert_not_called()
        self.lookup.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [self.root / "settings.json"])

    def test_both_servers_dispatch_every_new_page_asset_to_manager(self):
        for handler_class in (hub.HubHandler, server.WorkflowHandler):
            for path in ASSETS:
                with self.subTest(server=handler_class.__name__, path=path):
                    handler = FakeHandler(path + "?project=sample&version=1.18.0")
                    handler.host_allowed = lambda: True
                    handler.handle_task_manager = mock.Mock()
                    handler_class.do_GET(handler)
                    handler.handle_task_manager.assert_called_once_with("GET")

    def test_context_advertises_loaded_html_backend_without_records(self):
        self.enable()
        reply = self.call("/api/task-manager/context", authorized=False)
        self.assertEqual(reply.status, 200)
        self.assertIs(reply.result["htmlAnalysisReports"], True)
        self.assertEqual(reply.result["token"], "private-token")
        self.assertNotIn("analysis", reply.result)
        self.assertEqual(list(self.root.iterdir()), [self.root / "settings.json"])

    def test_run_id_query_is_forwarded_only_after_opt_in_and_token(self):
        url = f"/api/task-manager/analysis?project=sample&version=1.18.0&runId={FIRST}"
        with mock.patch("task_manager_analysis.get_service") as factory:
            self.assertEqual(self.call(url).status, 404)
            self.enable()
            self.assertEqual(self.call(url, authorized=False).status, 403)
            factory.assert_not_called()
            factory.return_value.get.return_value = {"runId": FIRST}
            reply = self.call(url)
            self.assertEqual(reply.status, 200)
            args, kwargs = factory.return_value.get.call_args
            self.assertEqual(args[:2], ("sample", "1.18.0"))
            self.assertEqual(args[2]["projectId"], "sample")
            self.assertEqual(args[3], self.project)
            self.assertEqual(kwargs, {"run_id": FIRST})
            factory.return_value.start.assert_not_called()
            factory.return_value.cancel.assert_not_called()
        self.lookup.assert_not_called()

    def test_malformed_or_duplicate_run_id_is_rejected_before_service_or_snapshot_access(self):
        self.enable()
        invalid = ("", "../secret", "%2Ftmp%2Fprivate.json", FIRST.upper(), FIRST + "%0A",
                   FIRST + "&runId=" + FIRST, FIRST + "&runId=")
        with mock.patch("task_manager_analysis.get_service") as factory, \
             mock.patch("task_manager.Manager.state") as state:
            for value in invalid:
                with self.subTest(run_id=value):
                    reply = self.call("/api/task-manager/analysis?project=sample&version=1.18.0&runId=" + value)
                    self.assertEqual(reply.status, 400)
            factory.assert_not_called()
            state.assert_not_called()

    def test_service_scope_error_is_preserved_without_starting_model(self):
        self.enable()
        with mock.patch("task_manager_analysis.get_service") as factory:
            factory.return_value.get.side_effect = analysis.AnalysisError("未找到当前项目版本的分析运行。", 404)
            reply = self.call(f"/api/task-manager/analysis?project=sample&version=1.18.0&runId={FIRST}")
            self.assertEqual(reply.status, 404)
            factory.return_value.start.assert_not_called()


class AnalysisSnapshotQueryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.root = self.base / "runtime" / "_personal" / "task-manager"
        self.state = {"projectId": "sample", "revision": 1, "sources": [], "pendingChanges": [],
                      "requirements": [{"id": "requirement", "projectId": "sample", "version": "1.18.0",
                                        "title": "Requirement", "description": "Original rule", "priority": "P1.5"}]}
        self.config = {"id": "sample", "repoRoot": str(self.repo)}
        self.service = analysis.AnalysisService(self.root, self.base / "runtime",
                                                reader=mock.Mock(), model=mock.Mock())
        self.addCleanup(self.service.shutdown)

    def snapshot(self, run_id=FIRST, **changes):
        requirements, scope = analysis._material(self.state, "1.18.0")
        value = {"runId": run_id, "projectId": "sample", "version": "1.18.0", "status": "completed",
                 "createdAt": "2026-10-26T10:00:00Z", "scope": scope, "requirements": requirements,
                 "documents": [{"id": "D001", "body": "PRIVATE ORIGINAL PRD", "title": "PRD"}],
                 "codeContext": {"repoRoot": str(self.repo)}, "staleReasons": [],
                 "report": {"summary": "Original summary"}, "_modelThreadId": SECOND,
                 "_unvalidatedReport": {"private": "model text"}}
        value.update(changes)
        self.service._persist(value)
        return value

    def get(self, run_id=None, version="1.18.0", state=None, config=None):
        return self.service.get("sample", version, state or self.state, config or self.config, run_id=run_id)

    def test_specific_snapshot_does_not_follow_latest_and_still_hides_private_material(self):
        original = self.snapshot()
        self.snapshot(SECOND, createdAt="2026-10-26T11:00:00Z", report={"summary": "Newer run"})
        self.assertEqual(self.get()["runId"], SECOND)
        result = self.get(FIRST)
        self.assertEqual(result["report"]["summary"], "Original summary")
        self.assertEqual(result["runId"], FIRST)
        self.assertFalse(result["stale"])
        self.assertFalse(any(key.startswith("_") for key in result))
        self.assertNotIn("body", result["documents"][0])
        self.assertEqual(original["documents"][0]["body"], "PRIVATE ORIGINAL PRD")
        self.service.reader.assert_not_called()
        self.service.model.assert_not_called()

    def test_unknown_or_other_scope_run_returns_404_and_missing_latest_remains_null(self):
        self.assertIsNone(self.get())
        self.snapshot()
        for run_id, version in ((MISSING, "1.18.0"), (FIRST, "1.17.0")):
            with self.subTest(run_id=run_id, version=version), self.assertRaises(analysis.AnalysisError) as raised:
                self.get(run_id, version)
            self.assertEqual(raised.exception.status, 404)
        self.snapshot(SECOND, projectId="other")
        with self.assertRaises(analysis.AnalysisError) as raised:
            self.get(SECOND)
        self.assertEqual(raised.exception.status, 404)

    def test_invalid_service_run_id_never_loads_files(self):
        with mock.patch.object(self.service, "_load") as load:
            for value in ("", "../secret", FIRST + ".json", FIRST.upper(), FIRST + "\n", 1, []):
                with self.subTest(value=value), self.assertRaises(analysis.AnalysisError) as raised:
                    self.get(value)
                self.assertEqual(raised.exception.status, 400)
            load.assert_not_called()

    def test_requested_snapshot_staleness_checks_requirements_and_code(self):
        self.snapshot(_codeFingerprint="original-code")
        state = copy.deepcopy(self.state)
        state["requirements"][0]["description"] = "Changed rule"
        with mock.patch("task_manager_analysis._code_context", return_value={"fingerprint": "changed-code"}) as code:
            result = self.get(FIRST, state=state)
        self.assertTrue(result["stale"])
        self.assertIn("版本需求、PRD 链接或来源范围已变化。", result["staleReasons"])
        self.assertIn("代码工作区的提交或未提交内容已变化。", result["staleReasons"])
        code.assert_called_once_with(self.repo)

    def test_completed_disk_update_is_visible_with_or_without_another_live_context(self):
        old = self.snapshot()
        self.assertEqual(self.get(FIRST)["report"]["summary"], "Original summary")
        updated = {**old, "report": {"summary": "Offline edited summary"}}
        self.service._persist(updated)
        self.assertEqual(self.get(FIRST)["report"]["summary"], "Offline edited summary")

        active = self.snapshot(SECOND, status="analyzing", createdAt="2026-10-26T11:00:00Z", report=None)
        context = analysis.RunContext()
        context.file_lock = self.service._process_lock()
        self.addCleanup(context.file_lock.close)
        self.service.runs[SECOND] = active
        self.service.contexts[SECOND] = context
        self.service._persist({**updated, "report": {"summary": "Further completed update"}})
        self.service._persist({**active, "status": "completed", "report": {"summary": "Must not replace active"}})
        self.assertEqual(self.get(FIRST)["report"]["summary"], "Further completed update")
        result = self.get(SECOND)
        self.assertEqual(result["status"], "analyzing")
        self.assertIsNone(result["report"])
        self.assertIs(self.service.runs[SECOND], active)
        self.assertIs(self.service.contexts[SECOND], context)
        self.assertEqual(self.get()["runId"], SECOND)
        self.service.reader.assert_not_called()
        self.service.model.assert_not_called()


if __name__ == "__main__":
    unittest.main()
