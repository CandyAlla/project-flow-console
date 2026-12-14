"""Exercise settings through both HTTP hosts and real task creation/dispatch."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import codex_connections
import global_settings
import hub
import test_controller as fixtures


controller = fixtures.server


class SettingsHttpTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="settings-http-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.connection_path = self.root / "connections.json"
        self.settings_path = self.root / "global-settings.json"
        self.connection_path.write_text(json.dumps({"version": 2, "backgroundConnection": "api", "connections": {
            "api": {"label": "测试 API", "home": str(self.home), "config": {
                "model": "gpt-6-astra", "model_provider": "test-provider",
                "model_providers.test-provider.http_headers.Authorization": "test-secret-never-expose",
            }},
        }}))
        for patch in (
            mock.patch.object(codex_connections, "SETTINGS_PATH", self.connection_path),
            mock.patch.object(global_settings, "SETTINGS_PATH", self.settings_path),
            mock.patch.dict(os.environ, {"CODEX_HOME": str(self.home)}),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def start_host(self, handler):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return "http://127.0.0.1:" + str(httpd.server_port)

    @staticmethod
    def request(base, path, *, token="", payload=None, host=None):
        headers = {"X-Requirement-Flow-Token": token}
        data = None
        if host is not None:
            headers["Host"] = host
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode()
        request = Request(base + path, headers=headers, data=data)
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            body = response.read().decode()
            content = json.loads(body) if "application/json" in response.headers.get("Content-Type", "") else body
            return response.status, content

    @staticmethod
    def payload(snapshot):
        return {"revision": snapshot["revision"], "defaults": copy.deepcopy(snapshot["defaults"]),
                "connections": [{key: row[key] for key in ("id", "model", "reasoningEffort")}
                                for row in snapshot["connections"]]}

    def test_both_hosts_require_token_and_local_host_for_settings(self):
        for handler, token in ((controller.WorkflowHandler, controller.SESSION_TOKEN), (hub.HubHandler, hub.HUB_TOKEN)):
            with self.subTest(handler=handler.__name__):
                base = self.start_host(handler)
                status, _ = self.request(base, "/api/settings")
                self.assertEqual(status, 403)
                status, _ = self.request(base, "/api/settings", payload={})
                self.assertEqual(status, 403)
                status, _ = self.request(base, "/api/settings", token=token, host="external.invalid")
                self.assertEqual(status, 403)
                status, value = self.request(base, "/api/settings", token=token)
                self.assertEqual(status, 200, value)
                self.assertNotIn("test-secret-never-expose", json.dumps(value))
                self.assertFalse(self.settings_path.exists())

    def test_hub_save_is_visible_to_worker_and_stale_worker_save_is_rejected(self):
        hub_base = self.start_host(hub.HubHandler)
        worker_base = self.start_host(controller.WorkflowHandler)
        original = self.connection_path.read_bytes()
        status, initial = self.request(worker_base, "/api/settings", token=controller.SESSION_TOKEN)
        self.assertEqual(status, 200, initial)
        update = self.payload(initial)
        update["defaults"] = {"workflowMode": "direct", "executionMode": "standard"}
        next(row for row in update["connections"] if row["id"] == "api").update(
            model="gpt-6.2-astra", reasoningEffort="high")
        status, saved = self.request(hub_base, "/api/settings", token=hub.HUB_TOKEN, payload=update)
        self.assertEqual(status, 200, saved)
        status, current = self.request(worker_base, "/api/settings", token=controller.SESSION_TOKEN)
        self.assertEqual(status, 200, current)
        self.assertEqual(current["revision"], saved["revision"])
        self.assertEqual(current["defaults"], update["defaults"])
        self.assertEqual(next(row for row in current["connections"] if row["id"] == "api")["effectiveModel"], "gpt-6.2-astra")
        persisted = self.settings_path.read_bytes()
        status, error = self.request(worker_base, "/api/settings", token=controller.SESSION_TOKEN, payload=update)
        self.assertEqual(status, 409, error)
        self.assertFalse(error["ok"])
        self.assertEqual(self.settings_path.read_bytes(), persisted)
        invalid = self.payload(current)
        invalid["defaults"]["executionMode"] = "unchecked"
        status, error = self.request(hub_base, "/api/settings", token=hub.HUB_TOKEN, payload=invalid)
        self.assertEqual(status, 400, error)
        self.assertEqual(self.settings_path.read_bytes(), persisted)
        self.assertEqual(self.connection_path.read_bytes(), original)

    def test_settings_page_and_assets_are_available_without_a_project(self):
        for handler in (controller.WorkflowHandler, hub.HubHandler):
            base = self.start_host(handler)
            for path, expected in (("/settings", "全局设置"), ("/settings/", "全局设置"),
                                   ("/global-settings.js", "/api/settings"), ("/global-settings.css", "{")):
                with self.subTest(handler=handler.__name__, path=path):
                    status, content = self.request(base, path)
                    self.assertEqual(status, 200)
                    self.assertIn(expected, content)


class TaskSettingsIntegrationTests(unittest.TestCase):
    def setUp(self):
        fixtures.ControllerTests.setUp(self)
        self.settings_path = self.root / "global-settings.json"
        self.home = self.root / "isolated-codex"
        self.home.mkdir()
        for patch in (
            mock.patch.object(global_settings, "SETTINGS_PATH", self.settings_path),
            mock.patch.dict(os.environ, {"CODEX_HOME": str(self.home)}),
            mock.patch.object(controller, "WORKSPACE_ROOT", self.root),
            mock.patch.object(controller, "DOCS_ROOT", self.root / "docs"),
            mock.patch.object(controller, "WORKTREES_ROOT", self.root / "worktrees"),
            mock.patch.object(controller, "HTML_TASK_ROOT", self.root / "html"),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    tearDown = fixtures.ControllerTests.tearDown

    def defaults(self, workflow="standard", execution="fast"):
        self.settings_path.write_text(json.dumps({"version": 1, "defaults": {
            "workflowMode": workflow, "executionMode": execution}, "connections": {}}))

    def create(self, **overrides):
        payload = {"title": "默认操作验证", "sourceType": "paste", "sourceText": "将提示停留时间改为一秒。",
                   "baseBranch": "main", **overrides}
        with mock.patch.object(controller, "launch_job"):
            return controller.create_task(payload)

    def test_new_task_snapshots_defaults_and_settings_changes_leave_existing_task_unchanged(self):
        self.defaults(workflow="quick", execution="standard")
        first = self.create()
        self.assertEqual(first["intake"]["workflowMode"], "quick")
        self.assertEqual(first["execution"]["defaultMode"], "standard")
        first_file = controller.task_file(first["id"]).read_bytes()
        self.defaults(workflow="standard", execution="fast")
        second = self.create()
        self.assertEqual(second["intake"]["workflowMode"], "standard")
        self.assertEqual(second["execution"]["defaultMode"], "fast")
        self.assertEqual(controller.TASKS[first["id"]]["execution"]["defaultMode"], "standard")
        self.assertEqual(controller.task_file(first["id"]).read_bytes(), first_file)

    def test_explicit_task_choices_override_global_defaults(self):
        self.defaults(workflow="direct", execution="standard")
        created = self.create(workflowMode="standard", executionMode="fast")
        self.assertEqual(created["intake"]["workflowMode"], "standard")
        self.assertEqual(created["execution"]["defaultMode"], "fast")
        self.assertFalse((created.get("manualContinuation") or {}).get("direct", {}).get("enabled"))
        with self.assertRaises(controller.WorkflowError):
            self.create(executionMode="unrecognized")

    def test_imported_plan_copies_execution_default_without_changing_import_flow(self):
        self.defaults(workflow="direct", execution="standard")
        worktree = fixtures.ControllerTests.create_linked_worktree(self)
        plan = worktree / "existing-plan.md"
        plan.write_text("# Approved plan\n\nAdjust the existing hint duration.\n")
        payload = {"title": "已有方案默认操作", "intakeMode": "existing_plan", "documentPath": str(plan),
                   "worktreePath": str(worktree)}
        with mock.patch.object(controller, "launch_job") as launch:
            created = controller.create_imported_task(payload)
        launch.assert_not_called()
        self.assertEqual(created["intake"]["mode"], "existing_plan")
        self.assertEqual(created["execution"]["defaultMode"], "standard")
        self.assertEqual(created["stage"], "execute")
        self.assertTrue(created["plan"]["approved"])

    def test_manual_execution_uses_task_snapshot_and_explicit_choice_wins(self):
        self.defaults(execution="standard")
        task_id = fixtures.ControllerTests.seed_execution_task(self)
        controller.TASKS[task_id]["execution"]["defaultMode"] = "fast"
        with mock.patch.object(controller, "launch_job") as launch, \
                mock.patch.object(controller, "quick_execution_job") as quick, \
                mock.patch.object(controller, "execution_job") as standard:
            controller.start_ordinary_execution(task_id, {})
            launch.call_args.args[2]()
            quick.assert_called_once()
            standard.assert_not_called()
            self.assertEqual(controller.TASKS[task_id]["execution"]["flowMode"], "fast")
            controller.start_ordinary_execution(task_id, {"mode": "standard"})
            launch.call_args.args[2]()
            standard.assert_called_once()
            self.assertEqual(controller.TASKS[task_id]["execution"]["flowMode"], "standard")

    def test_legacy_task_without_snapshot_keeps_standard_server_default(self):
        self.defaults(execution="fast")
        task_id = fixtures.ControllerTests.seed_execution_task(self)
        with mock.patch.object(controller, "launch_job") as launch, \
                mock.patch.object(controller, "quick_execution_job") as quick, \
                mock.patch.object(controller, "execution_job") as standard:
            controller.start_ordinary_execution(task_id, {})
            launch.call_args.args[2]()
            standard.assert_called_once()
            quick.assert_not_called()
        self.assertNotIn("defaultMode", controller.TASKS[task_id]["execution"])


if __name__ == "__main__":
    unittest.main()
