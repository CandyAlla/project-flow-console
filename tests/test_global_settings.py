from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

import codex_connections as connections
import global_settings as settings


class GlobalSettingsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="workbench-settings-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.api = self.root / "api"
        self.api.mkdir()
        self.connection_path = self.root / "codex-connections.json"
        self.settings_path = self.root / "global-settings.json"
        for patch in (
            mock.patch.object(connections, "SETTINGS_PATH", self.connection_path),
            mock.patch.object(settings, "SETTINGS_PATH", self.settings_path),
            mock.patch.dict(os.environ, {"CODEX_HOME": str(self.home)}),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.base = {"version": 2, "backgroundConnection": "api", "connections": {
            "api": {"label": "API 登录版", "home": str(self.api), "config": {
                "model": "gpt-6.2-astra", "model_provider": "newapi", "model_reasoning_effort": "ultra",
                "model_providers.newapi.base_url": "https://not-exposed.invalid/v1",
                "model_providers.newapi.http_headers.Authorization": "not-exposed-secret",
            }}}}
        self.write_base()

    def write_base(self):
        self.connection_path.write_text(json.dumps(self.base), encoding="utf-8")

    def payload(self):
        view = settings.snapshot()
        return {"revision": view["revision"], "defaults": view["defaults"], "connections": [
            {key: row[key] for key in ("id", "model", "reasoningEffort")} for row in view["connections"]]}

    def row(self, payload, mode="api"):
        return next(row for row in payload["connections"] if row["id"] == mode)

    def test_snapshot_shows_inheritance_without_credentials_or_mutations(self):
        original = self.connection_path.read_bytes()
        with mock.patch.object(connections, "_credential", side_effect=AssertionError("credentials accessed")):
            snapshot = settings.snapshot()
        row = self.row(snapshot)
        self.assertEqual(row["model"], "")
        self.assertEqual(row["effectiveModel"], "gpt-6.2-astra")
        self.assertEqual(row["inheritedReasoningEffort"], "ultra")
        self.assertEqual(snapshot["backgroundConnection"], "api")
        serialized = json.dumps(snapshot)
        for value in ("not-exposed", str(self.root), "credentialFile", "base_url", "Authorization"):
            self.assertNotIn(value, serialized)
        self.assertEqual(self.connection_path.read_bytes(), original)
        self.assertFalse(self.settings_path.exists())

    def test_save_persists_defaults_and_resolves_cli_and_rpc(self):
        original = self.connection_path.read_bytes()
        payload = self.payload()
        payload["defaults"] = {"workflowMode": "direct", "executionMode": "standard"}
        self.row(payload).update(model="gpt-6.2-sol", reasoningEffort="high")
        saved = settings.save(payload)
        self.assertNotEqual(saved["revision"], payload["revision"])
        self.assertEqual(settings.task_defaults(), payload["defaults"])
        command, _, rpc = connections.app_server_spec(["codex", "app-server"])
        self.assertIn('model="gpt-6.2-sol"', command)
        self.assertIn('model_reasoning_effort="high"', command)
        self.assertIn('model_provider="newapi"', command)
        self.assertEqual(rpc["thread/resume"], {"model": "gpt-6.2-sol", "modelProvider": "newapi"})
        self.assertEqual(rpc["turn/start"], {"model": "gpt-6.2-sol", "effort": "high"})
        self.assertEqual(self.connection_path.read_bytes(), original)
        self.assertNotIn("not-exposed", self.settings_path.read_text())
        detached = settings.task_defaults()
        detached["workflowMode"] = "quick"
        self.assertEqual(settings.task_defaults()["workflowMode"], "direct")

    def test_clear_override_restores_base_and_fresh_calls_reload(self):
        payload = self.payload()
        self.row(payload).update(model="next-model", reasoningEffort="low")
        settings.save(payload)
        _, _, previous = connections.app_server_spec(["codex", "app-server"])
        payload = self.payload()
        self.row(payload).update(model="", reasoningEffort="")
        settings.save(payload)
        self.assertEqual(connections.rpc_overrides("turn/start"), {"model": "gpt-6.2-astra", "effort": "ultra"})
        self.assertEqual(previous["turn/start"], {"model": "next-model", "effort": "low"})

    def test_default_environment_without_connection_file(self):
        self.connection_path.unlink()
        (self.home / "config.toml").write_text('model="inherited-model"\nmodel_reasoning_effort="medium"\n')
        snapshot = settings.snapshot()
        self.assertEqual(snapshot["backgroundConnection"], "default")
        self.assertEqual(self.row(snapshot, "default")["effectiveModel"], "inherited-model")
        payload = self.payload()
        self.row(payload, "default").update(model="chosen-model", reasoningEffort="high")
        settings.save(payload)
        command, _, rpc = connections.app_server_spec(["codex", "app-server"])
        self.assertIn('model="chosen-model"', command)
        self.assertEqual(rpc["thread/start"], {"model": "chosen-model"})
        self.assertEqual(rpc["turn/start"], {"model": "chosen-model", "effort": "high"})
        self.assertFalse(self.connection_path.exists())

    def test_home_profile_values_and_explicit_connection_precedence(self):
        (self.api / "config.toml").write_text('model="home-model"\nprofile="work"\n[profiles.work]\nmodel="profile-model"\nmodel_reasoning_effort="high"\n')
        self.base["connections"]["api"]["config"] = {"model_provider": "newapi"}
        self.write_base()
        row = self.row(settings.snapshot())
        self.assertEqual(row["effectiveModel"], "profile-model")
        self.assertEqual(row["effectiveReasoningEffort"], "high")

    def test_missing_toml_reader_reports_error_instead_of_empty_inheritance(self):
        (self.home / "config.toml").write_text('model="inherited-model"')
        with mock.patch.object(settings, "tomllib", None):
            with self.assertRaisesRegex(settings.SettingsError, "TOML"):
                settings.snapshot()

    def test_legacy_config_keeps_api_selection_and_connection_settings(self):
        state = self.root / "switcher.json"
        state.write_text(json.dumps({"homes_ready": True, "active": "chatgpt"}))
        account = self.root / "account"
        account.mkdir()
        credential = self.root / "auth.json"
        credential.write_text(json.dumps({"OPENAI_API_KEY": "secret-never-displayed"}))
        self.base = {"baseHome": str(self.home), "switcherStatePath": str(state),
                     "desktopApp": str(self.root / "Codex.app"), "connections": {
            "api": {"home": str(self.api), "launcher": str(self.root / "api-launcher"),
                    "credentialFile": str(credential), "envKey": "SETTINGS_TEST_KEY", "config": {
                "model": "old-model", "model_provider": "newapi", "forced_login_method": "api",
                "model_providers.newapi.env_key": "SETTINGS_TEST_KEY",
                "model_providers.newapi.requires_openai_auth": False}},
            "account": {"home": str(account), "launcher": str(self.root / "account-launcher"), "config": {
                "model": "old-account", "model_provider": "openai", "forced_login_method": "chatgpt"}},
        }}
        self.write_base()
        payload = self.payload()
        for row in payload["connections"]:
            if row["id"] != "default":
                row.update(model="gpt-6.2-astra", reasoningEffort="ultra")
        saved = settings.save(payload)
        self.assertEqual(saved["backgroundConnection"], "api")
        self.assertEqual(connections.rpc_overrides("turn/start", mode="account"), {"model": "gpt-6.2-astra", "effort": "ultra"})
        command, environment = connections.resolve(["codex", "exec"])
        self.assertIn('model="gpt-6.2-astra"', command)
        self.assertEqual(environment["SETTINGS_TEST_KEY"], "secret-never-displayed")

    def test_stale_form_rejected_after_settings_or_base_or_home_changes(self):
        payload = self.payload()
        settings.save(payload)
        with self.assertRaises(settings.SettingsError) as caught:
            settings.save(payload)
        self.assertEqual(caught.exception.status, 409)
        payload = self.payload()
        self.base["connections"]["api"]["config"]["model"] = "external-change"
        self.write_base()
        with self.assertRaises(settings.SettingsError) as caught:
            settings.save(payload)
        self.assertEqual(caught.exception.status, 409)
        payload = self.payload()
        (self.api / "config.toml").write_text('model="home-change"')
        with self.assertRaises(settings.SettingsError) as caught:
            settings.save(payload)
        self.assertEqual(caught.exception.status, 409)

    def test_rejects_bad_or_unknown_fields_without_changing_saved_file(self):
        settings.save(self.payload())
        original = self.settings_path.read_bytes()
        bad = []
        for model in (None, [], "model --config=bad", "model\nsecret", "x" * 129):
            payload = self.payload()
            self.row(payload)["model"] = model
            bad.append(payload)
        for effort in (None, True, "extreme", "HIGH"):
            payload = self.payload()
            self.row(payload)["reasoningEffort"] = effort
            bad.append(payload)
        payload = self.payload()
        payload["defaults"]["autoCommit"] = True
        bad.append(payload)
        payload = self.payload()
        payload["defaults"]["workflowMode"] = "automatic"
        bad.append(payload)
        payload = self.payload()
        self.row(payload)["credentialFile"] = "bad"
        bad.append(payload)
        payload = self.payload()
        payload["connections"].append(copy.deepcopy(payload["connections"][0]))
        bad.append(payload)
        payload = self.payload()
        payload["connections"].pop()
        bad.append(payload)
        for payload in bad:
            with self.subTest(payload=payload), self.assertRaises(settings.SettingsError):
                settings.save(payload)
            self.assertEqual(self.settings_path.read_bytes(), original)

    def test_atomic_replace_failure_keeps_saved_file_and_cleans_temporary(self):
        settings.save(self.payload())
        original = self.settings_path.read_bytes()
        payload = self.payload()
        payload["defaults"]["workflowMode"] = "quick"
        with mock.patch.object(settings.os, "replace", side_effect=OSError("private-details")):
            with self.assertRaisesRegex(settings.SettingsError, "无法保存") as caught:
                settings.save(payload)
        self.assertNotIn("private-details", str(caught.exception))
        self.assertEqual(self.settings_path.read_bytes(), original)
        self.assertEqual(list(self.root.glob(".global-settings-*.tmp")), [])

    def test_invalid_persisted_file_fails_instead_of_ignoring_settings(self):
        self.settings_path.write_text('{"version":1,"defaults":null}')
        with self.assertRaises(settings.SettingsError):
            settings.snapshot()
        with self.assertRaises(connections.ConnectionError):
            connections.resolve(["codex", "exec"])
        self.settings_path.write_text("")
        with self.assertRaises(settings.SettingsError):
            settings.task_defaults()

    def test_concurrent_pages_cannot_overwrite_each_other(self):
        first = self.payload()
        second = copy.deepcopy(first)
        first["defaults"]["workflowMode"] = "quick"
        second["defaults"]["workflowMode"] = "direct"
        barrier = threading.Barrier(2)
        results = []

        def submit(payload):
            barrier.wait(timeout=5)
            try:
                settings.save(payload)
                results.append(("saved", payload["defaults"]["workflowMode"]))
            except settings.SettingsError as error:
                results.append(("conflict", error.status))

        threads = [threading.Thread(target=submit, args=(payload,)) for payload in (first, second)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(sum(result[0] == "saved" for result in results), 1)
        self.assertIn(("conflict", 409), results)
        winner = next(result[1] for result in results if result[0] == "saved")
        self.assertEqual(settings.task_defaults()["workflowMode"], winner)

    def test_default_environment_unmodified_when_no_override(self):
        self.connection_path.unlink()
        original = ["codex", "exec", "--model", "explicit-model"]
        self.assertEqual(connections.resolve(original)[0], original)
        self.assertEqual(connections.rpc_overrides("turn/start"), {})

    def test_pinned_default_rejects_conflicting_command_flags(self):
        self.connection_path.unlink()
        payload = self.payload()
        self.row(payload, "default")["model"] = "pinned-model"
        settings.save(payload)
        with self.assertRaises(connections.ConnectionError):
            connections.resolve(["codex", "exec", "--model", "other"])


if __name__ == "__main__":
    unittest.main()
