from __future__ import annotations

import os
import subprocess
import threading
import time
import unittest
from unittest import mock

from mac_sleep import SleepGuard


class SleepGuardTests(unittest.TestCase):
    def guard(self, **kwargs):
        with mock.patch("mac_sleep.sys.platform", "darwin"):
            guard = SleepGuard(**kwargs)
        self.addCleanup(guard.close)
        return guard

    @staticmethod
    def process():
        process = mock.Mock()
        process.poll.return_value = None
        process.wait.return_value = 0
        return process

    def wait_until(self, predicate):
        deadline = time.monotonic() + 2
        while not predicate() and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertTrue(predicate())

    def test_idle_does_not_create_assertion_and_multiple_demands_share_one(self):
        guard = self.guard()
        process = self.process()
        with mock.patch("mac_sleep.subprocess.Popen", return_value=process) as launch:
            guard.update(False)
            launch.assert_not_called()
            guard.update(True)
            guard.update(True)
            launch.assert_called_once_with(
                ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, close_fds=True,
            )
            self.assertTrue(guard.status()["active"])
            guard.update(False)
            process.terminate.assert_called_once()
            process.wait.assert_called_once_with(timeout=1)
            self.assertFalse(guard.status()["active"])

    def test_crashed_assertion_is_visible_and_recreated_while_demand_remains(self):
        guard = self.guard()
        first, second = self.process(), self.process()
        with mock.patch("mac_sleep.subprocess.Popen", side_effect=[first, second]) as launch:
            guard.update(True)
            first.poll.return_value = 1
            self.assertFalse(guard.status()["active"])
            self.assertIn("exited", guard.status()["error"])
            guard.update(True)
            self.assertEqual(launch.call_count, 2)
            self.assertTrue(guard.status()["active"])
            self.assertEqual(guard.status()["error"], "")

    def test_launch_failure_is_reported_without_exception_contents_and_retried(self):
        guard = self.guard()
        process = self.process()
        with mock.patch("mac_sleep.subprocess.Popen", side_effect=[OSError("secret"), process]):
            with self.assertLogs("mac_sleep", level="WARNING"):
                guard.update(True)
            self.assertTrue(guard.status()["required"])
            self.assertFalse(guard.status()["active"])
            self.assertTrue(guard.status()["error"])
            self.assertNotIn("secret", guard.status()["error"])
            guard.update(True)
            self.assertTrue(guard.status()["active"])
            self.assertEqual(guard.status()["error"], "")

    def test_close_kills_unresponsive_child_and_is_idempotent(self):
        guard = self.guard()
        process = self.process()
        process.wait.side_effect = [subprocess.TimeoutExpired("caffeinate", 1), 0]
        with mock.patch("mac_sleep.subprocess.Popen", return_value=process) as launch:
            guard.update(True)
            guard.close()
            guard.close()
            guard.update(True)
            guard.start(lambda: True)
            self.assertEqual(launch.call_count, 1)
        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        self.assertEqual(process.wait.call_count, 2)
        self.assertFalse(guard.status()["active"])
        self.assertFalse(guard.status()["required"])
        self.assertTrue(guard.status()["closed"])

    def test_failed_cleanup_can_be_retried(self):
        guard = self.guard()
        process = self.process()
        process.terminate.side_effect = [OSError("denied"), None]
        with mock.patch("mac_sleep.subprocess.Popen", return_value=process):
            guard.update(True)
            with self.assertLogs("mac_sleep", level="WARNING"):
                guard.close()
            self.assertTrue(guard.status()["active"])
            self.assertTrue(guard.status()["error"])
            guard.close()
            self.assertFalse(guard.status()["active"])
            self.assertEqual(guard.status()["error"], "")

    def test_non_macos_never_spawns_process_or_observer(self):
        with mock.patch("mac_sleep.sys.platform", "linux"):
            guard = SleepGuard()
        callback = mock.Mock(return_value=True)
        with mock.patch("mac_sleep.subprocess.Popen") as launch:
            guard.start(callback)
            guard.update(True)
            guard.close()
            launch.assert_not_called()
        callback.assert_not_called()
        self.assertFalse(guard.status()["supported"])
        self.assertFalse(guard.status()["active"])

    def test_observer_runs_immediately_and_releases_after_last_task(self):
        guard = self.guard(interval=0.01)
        process = self.process()
        demand = threading.Event()
        demand.set()
        with mock.patch("mac_sleep.subprocess.Popen", return_value=process) as launch:
            guard.start(demand.is_set)
            self.wait_until(lambda: guard.status()["active"])
            guard.start(lambda: False)
            demand.clear()
            self.wait_until(lambda: not guard.status()["active"])
            guard.close()
            launch.assert_called_once()
        process.terminate.assert_called_once()

    def test_observation_failure_preserves_protection_and_observer_recovers(self):
        guard = self.guard(interval=0.01)
        process = self.process()
        fail = threading.Event()
        finished = threading.Event()

        def callback():
            if fail.is_set():
                raise RuntimeError("sensitive task data")
            return not finished.is_set()

        with mock.patch("mac_sleep.subprocess.Popen", return_value=process):
            guard.start(callback)
            self.wait_until(lambda: guard.status()["active"])
            with self.assertLogs("mac_sleep", level="WARNING"):
                fail.set()
                self.wait_until(lambda: bool(guard.status()["error"]))
            self.assertTrue(guard.status()["active"])
            self.assertNotIn("sensitive", guard.status()["error"])
            finished.set()
            fail.clear()
            self.wait_until(lambda: not guard.status()["active"])
            self.assertEqual(guard.status()["error"], "")
            guard.close()

    def test_close_while_callback_finishes_cannot_reacquire_assertion(self):
        guard = self.guard(interval=0.01)
        entered, release = threading.Event(), threading.Event()

        def callback():
            entered.set()
            release.wait(timeout=2)
            return True

        with mock.patch("mac_sleep.subprocess.Popen") as launch:
            guard.start(callback)
            self.assertTrue(entered.wait(timeout=1))
            closer = threading.Thread(target=guard.close)
            closer.start()
            self.wait_until(lambda: guard.status()["closed"])
            release.set()
            closer.join(timeout=2)
            self.assertFalse(closer.is_alive())
            launch.assert_not_called()
            self.assertFalse(guard.status()["required"])


if __name__ == "__main__":
    unittest.main()
