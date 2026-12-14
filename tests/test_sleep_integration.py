from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import hub
import server
import task_manager_analysis


class SleepIntegrationTests(unittest.TestCase):
    def test_controller_runtime_thread_holds_after_persisted_task_completion(self):
        activity = mock.Mock()
        activity.required.return_value = False
        task = {"id": "sleep-test", "stage": "commit", "git": {"committed": True},
                "verification": {"approved": True}}
        thread = mock.Mock()
        thread.is_alive.return_value = True
        with mock.patch.dict(server.TASKS, {task["id"]: task}, clear=True), \
                mock.patch.dict(server.ACTIVE_THREADS, {task["id"]: thread}, clear=True), \
                mock.patch.object(task_manager_analysis, "active_counts", return_value={}):
            self.assertTrue(server.sleep_prevention_required(activity))
            activity.required.assert_not_called()
            thread.is_alive.return_value = False
            self.assertFalse(server.sleep_prevention_required(activity))

    def test_analysis_and_director_waits_are_observed_in_both_services(self):
        activity = mock.Mock()
        activity.required.return_value = False
        with mock.patch.dict(server.TASKS, {}, clear=True), \
                mock.patch.object(task_manager_analysis, "active_counts") as counts:
            for callback in (server.sleep_prevention_required, hub.sleep_prevention_required):
                for running, queued in ((1, 0), (0, 1), (0, 0)):
                    counts.return_value = {"runningJobs": running, "queuedJobs": queued}
                    self.assertEqual(callback(activity), bool(running or queued))
                activity.required.return_value = True
                self.assertTrue(callback(activity))
                activity.required.return_value = False

    def test_hub_main_starts_guard_and_closes_on_http_shutdown(self):
        # Exercise the real entry point, with a mocked listener and no
        # scheduler or model dispatch. Lifecycle cannot be proven by imports.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            root.joinpath("profiles").mkdir()
            guard = mock.Mock()
            callbacks = []
            guard.start.side_effect = callbacks.append
            httpd = mock.Mock()
            with mock.patch("sys.argv", ["hub.py", "--profiles-dir", str(root / "profiles"),
                                          "--registry", str(root / "registry.json"),
                                          "--runtime-root", str(root / "runtime" / "hub")]), \
                    mock.patch.object(hub, "REGISTRY"), mock.patch.object(hub, "WORKERS"), \
                    mock.patch.object(hub, "SLEEP_GUARD", guard), \
                    mock.patch.object(hub, "ThreadingHTTPServer", return_value=httpd), \
                    mock.patch("director_scheduler.wake_project_workers"), \
                    mock.patch.object(hub.signal, "signal"), \
                    mock.patch.object(task_manager_analysis, "shutdown_all"), \
                    mock.patch.object(task_manager_analysis, "active_counts", return_value={}):
                httpd.serve_forever.side_effect = lambda **_: self.assertFalse(callbacks[0]())
                self.assertEqual(hub.main(), 0)
            guard.start.assert_called_once()
            guard.close.assert_called_once()
            httpd.server_close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
