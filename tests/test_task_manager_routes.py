from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import hub
import server
import task_manager
import task_manager_http as adapter


TASK_ID = "b1d56789-1234-4123-8123-123456789abc"
SOURCE = {
    "source": {"kind": "bitable", "url": "https://example.feishu.cn/base/base1?table=tbl1",
               "name": "Requirements", "baseToken": "base1", "tableId": "tbl1"},
    "fields": [{"key": "title", "name": "需求"}, {"key": "version", "name": "版本"}],
    "rows": [{"key": "rec1", "values": {"title": "A requirement", "version": "1.0"}}],
    "complete": True,
}


class FakeHandler:
    def __init__(self, path, payload=None, authorized=True):
        self.path = path
        self.headers = {"Content-Type": "application/json", "Host": "127.0.0.1:8765"}
        self.server = SimpleNamespace(server_port=8765)
        self.payload = payload
        self.authorized = authorized
        self.status = None
        self.result = None
        self.reads = 0

    def token_allowed(self):
        return self.authorized

    def read_json(self):
        self.reads += 1
        return self.payload

    def send_json(self, value, status=200):
        self.result, self.status = value, status

    def send_error_json(self, message, status=400):
        self.send_json({"ok": False, "error": message}, status)

    def serve_file(self, path, csp):
        self.result, self.status = {"path": path, "csp": csp}, 200


class ManagerRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name) / "runtime"
        self.root = task_manager.manager_root(self.base)
        self.projects = mock.Mock(return_value=[{"id": "sample", "name": "Sample"}])
        self.lookup = mock.Mock(return_value={"id": TASK_ID})
        adapter._PREVIEWS.clear()
        adapter._REFRESHING.clear()

    def tearDown(self):
        self.temp.cleanup()

    def enable(self):
        self.root.mkdir(parents=True)
        (self.root / "settings.json").write_text('{"enabled": true}')

    def call(self, path, payload=None, authorized=True):
        handler = FakeHandler(path, payload, authorized)
        adapter.handle(handler, runtime_base=self.base, method="GET" if payload is None else "POST",
                       mode="hub", token="secret", projects=self.projects, task_lookup=self.lookup)
        return handler

    def connect(self):
        return task_manager.Manager(self.root).connect_source(
            "sample", SOURCE, {"title": "title", "version": "version"}, {})

    def test_disabled_routes_do_not_create_storage_discover_projects_or_read_source(self):
        with mock.patch("task_manager_lark.read_source") as reader:
            for path, body in [
                ("/manager", None), ("/task-manager.js", None),
                ("/api/task-manager/context", None),
                ("/api/task-manager/state?project=sample", None),
                ("/api/task-manager/source/preview", {"projectId": "sample", "url": "anything"}),
                ("/api/task-manager/source/update", {"projectId": "sample", "sourceId": "anything"}),
            ]:
                response = self.call(path, body)
                self.assertEqual(response.status, 404)
                self.assertEqual(response.reads, 0)
            reader.assert_not_called()
        self.projects.assert_not_called()
        self.lookup.assert_not_called()
        self.assertFalse(self.base.exists())

    def test_context_and_static_files_are_available_but_private_data_requires_token(self):
        self.enable()
        self.assertEqual(self.call("/api/task-manager/context", authorized=False).status, 200)
        asset = self.call("/manager", authorized=False)
        self.assertEqual(asset.status, 200)
        self.assertNotIn("unsafe-inline", asset.result["csp"])
        self.assertEqual(self.call("/api/task-manager/state?project=sample", authorized=False).status, 403)
        self.assertEqual(self.call("/api/task-manager/source/preview", {}, authorized=False).status, 403)
        self.assertEqual(self.call("/api/task-manager/source/update", {}, authorized=False).status, 403)
        self.assertEqual(list(self.root.iterdir()), [self.root / "settings.json"])

    def test_native_browser_focus_requires_enable_opt_in_and_token(self):
        body = {"projectId": "sample", "href": (
            f"http://127.0.0.1:8765/?project=sample&task={TASK_ID}#dc-focus={TASK_ID}")}
        with mock.patch("task_manager_browser.focus_chrome_tab") as focus:
            self.assertEqual(self.call("/api/task-manager/browser/focus", body).status, 404)
            self.enable()
            self.assertFalse(self.call("/api/task-manager/context").result["nativeBrowserFocus"])
            self.assertEqual(self.call("/api/task-manager/browser/focus", body).status, 403)
            (self.root / "settings.json").write_text('{"enabled":true,"nativeBrowserFocus":true}')
            self.assertTrue(self.call("/api/task-manager/context").result["nativeBrowserFocus"])
            denied = self.call("/api/task-manager/browser/focus", body, authorized=False)
            self.assertEqual(denied.status, 403)
            self.assertEqual(denied.reads, 0)
            focus.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [self.root / "settings.json"])

    def test_native_browser_focus_validates_before_native_control_and_creates_no_database(self):
        self.enable()
        (self.root / "settings.json").write_text('{"enabled":true,"nativeBrowserFocus":true}')
        href = f"http://127.0.0.1:8765/?project=sample&newRequirement={TASK_ID}#dc-focus={TASK_ID}"
        with mock.patch("task_manager_browser.focus_chrome_tab", return_value={"ok": True, "focused": True}) as focus:
            for body in [
                {"projectId": "missing", "href": href},
                {"projectId": "sample", "href": href.replace("127.0.0.1", "example.com")},
                {"projectId": "sample", "href": href.replace(":8765", ":9999")},
                {"projectId": "sample", "href": href.split("#")[0]},
                {"projectId": "sample", "href": href.replace("#", "&extra=1#")},
            ]:
                self.assertGreaterEqual(self.call("/api/task-manager/browser/focus", body).status, 400)
            focus.assert_not_called()
            response = self.call("/api/task-manager/browser/focus", {"projectId": "sample", "href": href})
            self.assertEqual(response.status, 200, response.result)
            self.assertEqual(response.result, {"ok": True, "focused": True})
            focus.assert_called_once_with(href)
        self.lookup.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [self.root / "settings.json"])

    def test_native_browser_focus_rejects_forged_host_port_and_preserves_native_errors(self):
        self.enable()
        (self.root / "settings.json").write_text('{"enabled":true,"nativeBrowserFocus":true}')
        href = f"http://127.0.0.1:9999/?project=sample&task={TASK_ID}#dc-focus={TASK_ID}"
        handler = FakeHandler("/api/task-manager/browser/focus", {"projectId": "sample", "href": href})
        handler.headers["Host"] = "127.0.0.1:9999"
        with mock.patch("task_manager_browser.focus_chrome_tab") as focus:
            adapter.handle(handler, runtime_base=self.base, method="POST", mode="hub", token="secret",
                           projects=self.projects, task_lookup=self.lookup)
            self.assertEqual(handler.status, 400)
            focus.assert_not_called()
        for status in [403, 404, 409, 504]:
            with mock.patch("task_manager_browser.focus_chrome_tab", side_effect=task_manager.ManagerError("native failure", status)):
                response = self.call("/api/task-manager/browser/focus", {
                    "projectId": "sample", "href": href.replace(":9999", ":8765")})
            self.assertEqual(response.status, status)
            self.assertEqual(response.result["error"], "native failure")

    def test_preview_is_readonly_and_connect_uses_server_cached_material(self):
        self.enable()
        with mock.patch("task_manager_lark.read_source", return_value=SOURCE) as reader:
            preview = self.call("/api/task-manager/source/preview", {"projectId": "sample", "url": "source"})
        self.assertEqual(preview.status, 200)
        reader.assert_called_once_with("source")
        self.assertEqual(list(self.root.iterdir()), [self.root / "settings.json"])
        response = self.call("/api/task-manager/source/connect", {
            "projectId": "sample", "previewId": preview.result["previewId"],
            "mapping": {"title": "title", "version": "version"},
            "rows": [{"title": "client must not replace source"}],
        })
        self.assertEqual(response.status, 200, response.result)
        self.assertEqual(response.result["requirements"][0]["title"], "A requirement")
        self.lookup.assert_not_called()

    def test_preview_cannot_be_reused_for_another_project(self):
        self.enable()
        self.projects.return_value.append({"id": "other", "name": "Other"})
        with mock.patch("task_manager_lark.read_source", return_value=SOURCE):
            preview = self.call("/api/task-manager/source/preview", {"projectId": "sample", "url": "source"})
        response = self.call("/api/task-manager/source/connect", {
            "projectId": "other", "previewId": preview.result["previewId"], "mapping": {"title": "title"},
        })
        self.assertEqual(response.status, 409)
        self.assertEqual(task_manager.Manager(self.root).state("other")["requirements"], [])

    def test_binding_validates_target_without_mutating_task_and_rejects_conflict(self):
        self.enable()
        state = self.connect()
        requirement = state["requirements"][0]
        response = self.call("/api/task-manager/bind", {
            "projectId": "sample", "requirementId": requirement["id"],
            "taskId": TASK_ID, "revision": state["revision"],
        })
        self.assertEqual(response.status, 200, response.result)
        self.lookup.assert_called_once_with("sample", TASK_ID)
        stale = self.call("/api/task-manager/bind", {
            "projectId": "sample", "requirementId": requirement["id"],
            "taskId": "", "revision": state["revision"],
        })
        self.assertEqual(stale.status, 409)
        self.assertEqual(task_manager.Manager(self.root).state("sample")["requirements"][0]["binding"]["taskId"], TASK_ID)

    def test_invalid_target_project_and_task_are_rejected_before_lookup(self):
        self.enable()
        for body in [
            {"projectId": "../sample", "taskId": TASK_ID},
            {"projectId": "missing", "taskId": TASK_ID},
            {"projectId": "sample", "taskId": "../tasks"},
        ]:
            self.assertGreaterEqual(self.call("/api/task-manager/bind", body).status, 400)
        self.lookup.assert_not_called()

    def test_failed_or_incomplete_refresh_preserves_saved_source_and_binding(self):
        self.enable()
        state = self.connect()
        manager = task_manager.Manager(self.root)
        before = manager.bind(state["requirements"][0]["id"], "sample", TASK_ID)
        for operation in ("refresh", "update"):
            with self.subTest(operation=operation):
                with mock.patch("task_manager_lark.read_source", return_value={**SOURCE, "complete": False}):
                    response = self.call(f"/api/task-manager/source/{operation}", {
                        "projectId": "sample", "sourceId": state["sources"][0]["id"]})
                self.assertGreaterEqual(response.status, 400)
                self.assertEqual(manager.state("sample"), before)
                self.assertFalse(adapter._REFRESHING)

    def test_one_click_route_applies_source_changes_while_refresh_remains_preview_only(self):
        self.enable()
        state = self.connect()
        manager = task_manager.Manager(self.root)
        requirement_id = state["requirements"][0]["id"]
        source_id = state["sources"][0]["id"]
        manager.bind(requirement_id, "sample", TASK_ID)
        changed = {**SOURCE, "rows": [
            {"key": "rec1", "values": {"title": "A requirement", "version": "1.18.0"}},
            {"key": "rec2", "values": {"title": "New requirement", "version": "1.18.0"}},
        ]}
        body = {"projectId": "sample", "sourceId": source_id}
        with mock.patch("task_manager_lark.read_source", return_value=changed):
            preview = self.call("/api/task-manager/source/refresh", body)
            self.assertEqual(preview.status, 200, preview.result)
            self.assertNotIn("updateSummary", preview.result)
            self.assertEqual(preview.result["requirements"][0]["version"], "1.0")
            self.assertEqual(len(preview.result["requirements"]), 1)
            updated = self.call("/api/task-manager/source/update", body)
            repeated = self.call("/api/task-manager/source/update", body)
        self.assertEqual(updated.status, 200, updated.result)
        self.assertEqual(updated.result["updateSummary"], {
            "added": 1, "updated": 1, "retained": 0, "pending": 0, "versions": ["1.18.0"],
        })
        self.assertEqual(updated.result["requirements"][0]["id"], requirement_id)
        self.assertEqual(updated.result["requirements"][0]["binding"]["taskId"], TASK_ID)
        self.assertEqual(updated.result["requirements"][0]["version"], "1.18.0")
        self.assertEqual(repeated.status, 200, repeated.result)
        self.assertEqual(repeated.result["updateSummary"]["added"], 0)
        self.assertEqual(repeated.result["updateSummary"]["updated"], 0)
        self.lookup.assert_not_called()
        self.assertFalse(adapter._REFRESHING)

    def test_one_click_reader_failure_keeps_storage_and_releases_refresh_lock(self):
        from task_manager_lark import ReaderError

        self.enable()
        state = self.connect()
        manager = task_manager.Manager(self.root)
        before = manager.bind(state["requirements"][0]["id"], "sample", TASK_ID)
        body = {"projectId": "sample", "sourceId": state["sources"][0]["id"]}
        with mock.patch("task_manager_lark.read_source", side_effect=ReaderError("来源暂不可读")):
            response = self.call("/api/task-manager/source/update", body)
        self.assertEqual(response.status, 502)
        self.assertEqual(manager.state("sample"), before)
        self.assertFalse(adapter._REFRESHING)
        with mock.patch("task_manager_lark.read_source", return_value=SOURCE):
            self.assertEqual(self.call("/api/task-manager/source/update", body).status, 200)

    def test_refresh_and_one_click_share_the_same_source_lock(self):
        self.enable()
        state = self.connect()
        source_id = state["sources"][0]["id"]
        adapter._REFRESHING.add((str(self.root.resolve()), source_id))
        with mock.patch("task_manager_lark.read_source") as reader:
            for operation in ("refresh", "update"):
                response = self.call(f"/api/task-manager/source/{operation}", {
                    "projectId": "sample", "sourceId": source_id,
                })
                self.assertEqual(response.status, 409)
            reader.assert_not_called()
        self.assertEqual(task_manager.Manager(self.root).state("sample"), state)

    def test_refresh_and_resolution_reject_another_projects_objects(self):
        self.enable()
        self.projects.return_value.append({"id": "other", "name": "Other"})
        state = self.connect()
        source_id = state["sources"][0]["id"]
        manager = task_manager.Manager(self.root)
        changed = {**SOURCE, "rows": [{"key": "rec1", "values": {"title": "Changed", "version": "1.0"}}]}
        before = manager.refresh_source(source_id, changed)
        with mock.patch("task_manager_lark.read_source") as reader:
            for operation in ("refresh", "update"):
                response = self.call(f"/api/task-manager/source/{operation}", {
                    "projectId": "other", "sourceId": source_id,
                })
                self.assertEqual(response.status, 404)
            reader.assert_not_called()
        response = self.call("/api/task-manager/change/resolve", {
            "projectId": "other", "changeId": before["pendingChanges"][0]["id"], "action": "update",
        })
        self.assertEqual(response.status, 404)
        self.assertEqual(manager.state("sample"), before)

    def test_hub_uses_registry_runtime_and_does_not_start_workers_for_context(self):
        self.enable()
        registry = SimpleNamespace(runtime_base=self.base, discover=mock.Mock(return_value=(self.projects(), [])))
        handler = FakeHandler("/api/task-manager/context")
        workers = SimpleNamespace(runtime_root=self.base / "hub", global_concurrency=16)
        with mock.patch.object(hub, "REGISTRY", registry, create=True), \
             mock.patch.object(hub, "WORKERS", workers, create=True), mock.patch.object(hub, "worker_json") as worker:
            hub.HubHandler.handle_task_manager(handler, "GET")
        self.assertEqual(handler.status, 200)
        worker.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [self.root / "settings.json"])

    def test_single_project_uses_existing_runtime_and_only_its_project(self):
        self.enable()
        handler = FakeHandler("/api/task-manager/state?project=other")
        with mock.patch.object(server, "RUNTIME_BASE", self.base), \
             mock.patch.object(server, "PROJECT_ID", "sample"), \
             mock.patch.object(server, "PROJECT_NAME", "Sample"), \
             mock.patch.object(server, "get_task_copy") as task:
            server.WorkflowHandler.handle_task_manager(handler, "GET")
        self.assertEqual(handler.status, 404)
        task.assert_not_called()

    def test_ordinary_routes_never_load_manager_adapter(self):
        for cls, path in [(hub.HubHandler, "/"), (server.WorkflowHandler, "/")]:
            handler = FakeHandler(path)
            handler.host_allowed = lambda: True
            handler.handle_task_manager = mock.Mock()
            cls.do_GET(handler)
            self.assertEqual(handler.status, 200)
            self.assertEqual(handler.result["path"].name, "index.html")
            handler.handle_task_manager.assert_not_called()
        self.assertFalse(self.base.exists())


if __name__ == "__main__":
    unittest.main()
