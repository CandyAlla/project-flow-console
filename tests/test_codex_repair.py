from __future__ import annotations

import http.client
import json
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import server


class CodexRepairTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="codex-repair-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name, value in {
            "TASKS": {}, "ACTIVE_THREADS": {}, "ACTIVE_PROCESSES": {},
            "ACTIVE_APP_TURNS": {}, "ACTIVE_APP_CLIENTS": {},
            "APP_SERVER_CLIENT": None, "CODEX_BIN": "/previous/codex",
            "CODEX_REPAIR_LOCK": threading.Lock(), "WORKSPACE_ROOT": self.root,
        }.items():
            patcher = mock.patch.object(server, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.good = self.executable("good-codex", "printf 'codex-cli 9.9-test\\n'")
        patcher = mock.patch.object(server.codex_cli, "discover_candidates", return_value=[self.good])
        self.candidates = patcher.start()
        self.addCleanup(patcher.stop)

    def executable(self, name: str, body: str) -> Path:
        path = self.root / name
        path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        path.chmod(0o755)
        return path

    def test_repairs_cached_missing_path_by_running_version_only(self) -> None:
        result = server.repair_codex_connection()
        self.assertEqual(result["path"], str(self.good))
        self.assertEqual(result["version"], "codex-cli 9.9-test")
        self.assertTrue(result["ok"] and result["ready"])
        self.assertEqual(server.CODEX_BIN, str(self.good))
        self.assertEqual(list(self.root.iterdir()), [self.good])

    def test_broken_override_and_non_codex_executable_do_not_block_fallback(self) -> None:
        broken = self.executable("broken-override", "exit 2")
        unrelated = self.executable("unrelated-codex", "printf 'other-tool 1.0\\n'")
        self.candidates.return_value = [broken, unrelated, self.good]
        self.assertEqual(server.repair_codex_connection()["path"], str(self.good))

    def test_launch_errors_and_timeout_do_not_block_fallback(self) -> None:
        candidates = [self.executable(f"candidate-{index}", "exit 0") for index in range(4)]
        self.candidates.return_value = candidates
        with mock.patch.object(server, "run_command", side_effect=[
            FileNotFoundError("disappeared"), PermissionError("permission changed"),
            subprocess.TimeoutExpired("codex", 3),
            subprocess.CompletedProcess([], 0, "codex-cli 2.0\n", ""),
        ]) as run_command:
            result = server.repair_codex_connection()
        self.assertEqual(result["path"], str(candidates[-1]))
        self.assertEqual(run_command.call_count, 4)
        self.assertTrue(all(call.kwargs["timeout"] <= 3 for call in run_command.call_args_list))

    def test_unavailable_candidates_preserve_previous_configuration(self) -> None:
        self.candidates.return_value = [self.root / "missing"]
        result = server.repair_codex_connection()
        self.assertTrue(result["ok"])
        self.assertFalse(result["ready"])
        self.assertEqual(result["path"], "")
        self.assertIn("安装", result["message"])
        self.assertEqual(server.CODEX_BIN, "/previous/codex")

    def test_total_probe_time_is_bounded(self) -> None:
        self.candidates.return_value = [self.good, self.good]
        with mock.patch.object(server.time, "monotonic", side_effect=[0, 0, 15]), \
                mock.patch.object(server, "run_command", side_effect=subprocess.TimeoutExpired("codex", 3)) as run_command:
            result = server.repair_codex_connection()
        self.assertFalse(result["ready"])
        run_command.assert_called_once()
        self.assertEqual(server.CODEX_BIN, "/previous/codex")

    def test_queued_and_running_tasks_reject_repair_without_probing(self) -> None:
        for state in ("queued", "running"):
            with self.subTest(state=state), mock.patch.object(server, "run_command") as run_command:
                server.TASKS["task"] = {"activeJob": "discussion", "jobState": state}
                with self.assertRaisesRegex(server.WorkflowError, "运行或排队"):
                    server.repair_codex_connection()
                run_command.assert_not_called()

    def test_registered_processes_threads_and_app_turns_reject_repair(self) -> None:
        for name, active in (
            ("ACTIVE_THREADS", mock.Mock(is_alive=lambda: True)),
            ("ACTIVE_PROCESSES", mock.Mock(poll=lambda: None)),
            ("ACTIVE_APP_TURNS", ("thread", "turn")),
            ("ACTIVE_APP_CLIENTS", mock.Mock(running=False)),
        ):
            with self.subTest(name=name), mock.patch.object(server, name, {"task": active}):
                with self.assertRaisesRegex(server.WorkflowError, "运行或排队"):
                    server.repair_codex_connection()
        self.candidates.assert_not_called()

    def test_idle_persistent_app_server_is_preserved(self) -> None:
        client = mock.Mock(running=True, codex_bin="/previous/codex")
        with mock.patch.object(server, "APP_SERVER_CLIENT", client):
            self.assertTrue(server.repair_codex_connection()["ready"])
        client.close.assert_not_called()

    def test_new_job_during_probe_prevents_binary_switch(self) -> None:
        def probe(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
            with server.LOCK:
                server.TASKS["new"] = {"activeJob": "discussion", "jobState": "queued"}
            return subprocess.CompletedProcess([], 0, "codex-cli 2.0\n", "")

        with mock.patch.object(server, "run_command", side_effect=probe):
            with self.assertRaisesRegex(server.WorkflowError, "运行或排队"):
                server.repair_codex_connection()
        self.assertEqual(server.CODEX_BIN, "/previous/codex")
        self.assertFalse(server.CODEX_REPAIR_LOCK.locked())

    def test_concurrent_repair_is_rejected(self) -> None:
        with server.CODEX_REPAIR_LOCK:
            with self.assertRaisesRegex(server.WorkflowError, "正在修复"):
                server.repair_codex_connection()
        self.candidates.assert_not_called()

    def test_health_exposes_repair_capability_even_when_cli_is_missing(self) -> None:
        with mock.patch.object(server, "CODEX_BIN", ""), \
                mock.patch.object(server, "lark_cli_status", return_value={"ready": False}), \
                mock.patch.object(server.codex_connections, "background_connection", return_value={}), \
                mock.patch.object(server.codex_connections, "desktop_options", return_value=[]), \
                mock.patch.object(server.codex_connections, "desktop_mode", return_value="chatgpt"):
            health = server.health_payload()
        self.assertTrue(health["codex"]["repairSupported"])
        self.assertFalse(health["codex"]["ready"])
        self.assertEqual(health["codex"]["path"], "")

    def test_repair_http_route_requires_local_host_token_and_empty_object(self) -> None:
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.WorkflowHandler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        expected = {"ok": True, "ready": True, "message": "ready", "path": str(self.good), "version": "codex-cli 2.0"}
        try:
            with mock.patch.object(server, "repair_codex_connection", return_value=expected) as repair:
                for host, token, body, status in (
                    ("127.0.0.1", "invalid", {}, 403),
                    ("example.test", server.SESSION_TOKEN, {}, 403),
                    ("127.0.0.1", server.SESSION_TOKEN, {"path": "/arbitrary/program"}, 400),
                    ("127.0.0.1", server.SESSION_TOKEN, {}, 200),
                ):
                    with self.subTest(host=host, status=status):
                        connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=2)
                        try:
                            connection.request("POST", "/api/codex/repair", body=json.dumps(body), headers={
                                "Host": host, "X-Requirement-Flow-Token": token,
                                "Content-Type": "application/json",
                            })
                            response = connection.getresponse()
                            payload = json.loads(response.read())
                            self.assertEqual(response.status, status)
                            if status == 200:
                                self.assertEqual(payload, expected)
                            else:
                                repair.assert_not_called()
                        finally:
                            connection.close()
                repair.assert_called_once_with()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
