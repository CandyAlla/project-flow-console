from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import task_manager
import task_manager_http as adapter
import hub
import server
from tests.test_task_manager_routes import FakeHandler, SOURCE


class AnalysisRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name) / "runtime"
        self.root = task_manager.manager_root(self.base)
        self.root.mkdir(parents=True)
        (self.root / "settings.json").write_text('{"enabled":true}')
        self.manager = task_manager.Manager(self.root)
        self.manager.connect_source("sample", SOURCE, {"title": "title", "version": "version"}, {})
        self.project = {"id": "sample", "name": "Sample", "repoRoot": "/registered/repository"}
        self.service = mock.Mock()
        self.service.start.return_value = {"runId": "run1", "status": "queued"}
        self.service.get.return_value = {"runId": "run1", "status": "completed"}
        self.service.cancel.return_value = {"runId": "run1", "status": "cancelled"}
        self.lookup = mock.Mock()

    def tearDown(self):
        self.temp.cleanup()

    def call(self, path, payload=None, authorized=True):
        handler = FakeHandler(path, payload, authorized)
        adapter.handle(handler, runtime_base=self.base, method="GET" if payload is None else "POST",
                       mode="hub", token="secret", projects=lambda: [self.project], task_lookup=self.lookup,
                       analysis_slot_dir=self.base / "hub" / "job-slots", analysis_max_jobs=3)
        return handler

    def test_material_recovery_only_accepts_explicit_named_run_and_server_scope(self):
        with mock.patch("task_manager_analysis.get_service", return_value=self.service):
            url = "/api/task-manager/analysis/materials"
            data = {"projectId": "sample", "version": "1.0", "runId": "run1"}
            self.assertEqual(self.call(url, data).status, 400)
            self.assertEqual(self.call(url, {**data, "runId": "", "choice": "table_code"}).status, 400)
            self.assertEqual(self.call(url, {**data, "choice": "reread", "requirements": []}).status, 200)
            self.service.start.assert_called_once_with(self.project, self.manager.state("sample"), "1.0",
                                                      material_run_id="run1", material_action="reread")

    def test_start_uses_full_server_snapshot_and_registered_repo_ignores_client_rows(self):
        before = self.manager.state("sample")
        with mock.patch("task_manager_analysis.get_service", return_value=self.service) as factory:
            reply = self.call("/api/task-manager/analysis/start", {
                "projectId": "sample", "version": "1.0", "requirements": [], "repoRoot": "/wrong",
            })
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.result["analysis"]["runId"], "run1")
        self.service.start.assert_called_once_with(self.project, before, "1.0")
        factory.assert_called_once_with(self.root, self.base, slot_dir=self.base / "hub" / "job-slots", max_jobs=3)
        self.assertEqual(self.manager.state("sample"), before)
        self.lookup.assert_not_called()

    def test_private_routes_require_enabled_and_token_before_service(self):
        with mock.patch("task_manager_analysis.get_service", return_value=self.service) as factory:
            for path, payload in [
                ("/api/task-manager/analysis?project=sample&version=1.0", None),
                ("/api/task-manager/analysis/start", {"projectId": "sample", "version": "1.0"}),
                ("/api/task-manager/analysis/cancel", {"projectId": "sample", "runId": "run1"}),
            ]:
                self.assertEqual(self.call(path, payload, authorized=False).status, 403)
                (self.root / "settings.json").write_text('{"enabled":false}')
                self.assertEqual(self.call(path, payload).status, 404)
                (self.root / "settings.json").write_text('{"enabled":true}')
            factory.assert_not_called()

    def test_managed_version_refresh_pins_server_selected_commit(self):
        from director_store import DirectorStore
        DirectorStore(self.root).configure("sample", "1.0", enabled=True)
        catalog = self.manager.state("sample")
        catalog["requirements"].append({**catalog["requirements"][0], "id": "r2"})
        selected = {**self.project, "dispatchBranch": "feature/1.0"}
        with mock.patch("task_manager_analysis.get_service", return_value=self.service), \
                mock.patch.object(task_manager.Manager, "state", return_value=catalog), \
                mock.patch("director_scheduler.dispatch_baseline", return_value=(selected, "a" * 40)):
            reply = self.call("/api/task-manager/analysis/start", {
                "projectId": "sample", "version": "1.0", "dispatch_commit": "b" * 40})
        self.assertEqual(reply.status, 200)
        self.service.start.assert_called_once_with(selected, catalog, "1.0", dispatch_commit="a" * 40)

    def test_get_and_cancel_are_scoped_and_empty_version_is_valid(self):
        with mock.patch("task_manager_analysis.get_service", return_value=self.service):
            result = self.call("/api/task-manager/analysis?project=sample&version=")
            self.assertEqual(result.status, 200)
            self.service.get.assert_called_once_with("sample", "", self.manager.state("sample"), self.project)
            self.assertEqual(self.call("/api/task-manager/analysis/cancel", {"projectId": "sample", "runId": "run1"}).status, 200)
            self.service.cancel.assert_called_once_with("sample", "run1")
            self.assertEqual(self.call("/api/task-manager/analysis?project=other&version=1.0").status, 404)
            self.assertEqual(self.call("/api/task-manager/analysis?project=sample&version=1&version=2").status, 400)
            self.assertEqual(self.call("/api/task-manager/analysis/start", {"projectId": "other", "version": "1"}).status, 404)
            self.assertEqual(self.call("/api/task-manager/analysis/start", {"projectId": "sample"}).status, 400)

    def test_analysis_work_is_visible_to_hub_and_single_service_health(self):
        with mock.patch("task_manager_analysis.active_counts", return_value={"runningJobs": 1, "queuedJobs": 2}) as counts:
            summary = hub.runtime_summary("sample", self.base)
            self.assertEqual((summary["running"], summary["queued"], summary["total"]), (1, 2, 0))
            counts.assert_called_with(self.base, "sample")
            with mock.patch.object(server, "TASKS", {}), mock.patch.object(server, "RUNTIME_BASE", self.base), \
                 mock.patch.object(server, "PROJECT_ID", "sample"):
                health = server.scheduler_payload()
            self.assertEqual((health["runningJobs"], health["queuedJobs"]), (1, 2))
            counts.assert_called_with(self.base, "sample")


if __name__ == "__main__":
    unittest.main()
