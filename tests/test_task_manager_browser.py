from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from task_manager import ManagerError
import task_manager_browser as browser


TASK_ID = "b1d56789-1234-4123-8123-123456789abc"
FOCUS_ID = "a1d56789-1234-4123-8123-123456789abc"
HOST = "127.0.0.1:8765"
HREF = f"http://{HOST}/?project=sample&task={TASK_ID}#dc-focus={FOCUS_ID}"


class BrowserFocusValidationTests(unittest.TestCase):
    def test_only_explicit_boolean_opt_in_enables_native_control(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertFalse(browser.native_focus_enabled(root))
            for value in [None, [], {}, {"enabled": True},
                          {"enabled": False, "nativeBrowserFocus": True},
                          {"enabled": True, "nativeBrowserFocus": 1},
                          {"enabled": True, "nativeBrowserFocus": "true"}]:
                (root / "settings.json").write_text(json.dumps(value))
                self.assertFalse(browser.native_focus_enabled(root), value)
            (root / "settings.json").write_text('{"enabled":true,"nativeBrowserFocus":true}')
            self.assertTrue(browser.native_focus_enabled(root))
            for content in ["{broken", " " * (64 * 1024 + 1)]:
                (root / "settings.json").write_text(content)
                self.assertFalse(browser.native_focus_enabled(root))

    def test_task_and_new_requirement_urls_on_same_loopback_origin(self):
        for host in [HOST, "localhost:8765", "[::1]:8765"]:
            for key in ["task", "newRequirement"]:
                for query in [f"project=sample&{key}={TASK_ID}", f"{key}={TASK_ID}&project=sample"]:
                    href = f"http://{host}/?{query}#dc-focus={FOCUS_ID}"
                    self.assertEqual(browser.validate_focus_url(href, host, "sample", 8765), href)

    def test_rejects_foreign_origins_credentials_paths_parameters_and_script_text(self):
        invalid = [None, [], "", "javascript:alert(1)", "file:///tmp/task",
                   HREF.replace("http:", "https:"), HREF.replace(HOST, "example.com:8765"),
                   HREF.replace(HOST, "localhost:8765"), HREF.replace(HOST, "127.0.0.1:9876"),
                   HREF.replace(HOST, "user:pass@" + HOST), HREF.replace("/?", "/manager?"),
                   HREF.replace("/?", "/./?"), HREF.replace("/?", "//?"),
                   HREF.replace("sample", "other"), HREF.replace("sample", "../sample"),
                   HREF.replace("sample", "%73ample"), HREF.replace(TASK_ID, "invalid"),
                   HREF.replace(TASK_ID, TASK_ID.upper()), HREF.replace("task=", "task[]="),
                   HREF.replace("#", "&project=sample#"), HREF.replace("#", f"&task={TASK_ID}#"),
                   HREF.replace("#", f"&newRequirement={TASK_ID}#"), HREF.replace("#", "&other=x#"),
                   HREF.replace("#", "&other=#"), HREF.replace("#", "&#"),
                   HREF.split("#")[0], HREF.replace("dc-focus=", "focus="),
                   HREF.replace(FOCUS_ID, "not-a-uuid"), HREF + "&extra=true",
                   HREF + "\n", HREF.replace("http://", "http:\\\\"),
                   HREF + '" & do shell script "touch /tmp/unwanted"', " " + HREF]
        for href in invalid:
            with self.subTest(href=href), self.assertRaises(ManagerError):
                browser.validate_focus_url(href, HOST, "sample", 8765)

    def test_host_cannot_override_actual_listening_port_or_use_non_loopback_host(self):
        for host, port in [(HOST, 9876), (HOST, None), (HOST, True), ("example.com:8765", 8765),
                           ("127.0.0.1:65536", 65536), ("127.0.0.1:0", 8765),
                           ("user@127.0.0.1:8765", 8765), (HOST + "/", 8765), (HOST + "\n", 8765)]:
            with self.subTest(host=host, port=port), self.assertRaises(ManagerError):
                browser.validate_focus_url(HREF.replace(HOST, host), host, "sample", port)


class ChromeFocusTests(unittest.TestCase):
    def setUp(self):
        self.platform = mock.patch.object(browser.sys, "platform", "darwin")
        self.platform.start()
        self.addCleanup(self.platform.stop)
        # Every test mocks subprocess; no AppleEvents or real browser controls.
        self.runner = mock.patch.object(browser.subprocess, "run")
        self.run = self.runner.start()
        self.addCleanup(self.runner.stop)

    def result(self, stdout="focused\n", returncode=0, stderr=""):
        self.run.return_value = subprocess.CompletedProcess([], returncode, stdout, stderr)

    def test_success_passes_url_as_separate_argument_and_uses_fixed_program(self):
        self.result()
        self.assertEqual(browser.focus_chrome_tab(HREF),
                         {"ok": True, "focused": True, "browser": "Google Chrome"})
        args, options = self.run.call_args
        self.assertEqual(args[0], ["/usr/bin/osascript", "-", HREF])
        self.assertEqual(options["input"], browser._SCRIPT)
        self.assertNotIn(HREF, options["input"])
        self.assertFalse(options.get("shell", False))
        self.assertGreater(options["timeout"], 0)
        self.assertLessEqual(options["timeout"], 15)
        # Side-effect boundary of this fixed native program.
        for prohibited in ["execute javascript", "do shell script", "open location", "make new", "set url"]:
            self.assertNotIn(prohibited, options["input"].lower())

    def test_missing_ambiguous_and_unconfirmed_tabs_are_errors(self):
        for output, status, expected in [
            ("not_running", 404, "尚未运行"), ("not_found", 404, "未找到"),
            ("ambiguous", 409, "多个"), ("not_focused", 409, "未将其切到前台"),
            ("unexpected", 502, "未收到"),
        ]:
            with self.subTest(output=output):
                self.result(output)
                with self.assertRaises(ManagerError) as caught:
                    browser.focus_chrome_tab(HREF)
                self.assertEqual(caught.exception.status, status)
                self.assertIn(expected, str(caught.exception))

    def test_native_permission_timeout_and_other_errors_are_distinct_and_sanitized(self):
        for stderr, status, expected in [
            ("private browser contents (-1743)", 403, "自动化"),
            ("private browser contents (-1712)", 504, "响应超时"),
            ("private browser contents (-1728)", 502, "未完成"),
        ]:
            with self.subTest(stderr=stderr):
                self.result(returncode=1, stderr=stderr)
                with self.assertRaises(ManagerError) as caught:
                    browser.focus_chrome_tab(HREF)
                self.assertEqual(caught.exception.status, status)
                self.assertIn(expected, str(caught.exception))
                self.assertNotIn("private", str(caught.exception))
        for failure, status in [(subprocess.TimeoutExpired("osascript", 10), 504), (OSError("private"), 503)]:
            self.run.side_effect = failure
            with self.assertRaises(ManagerError) as caught:
                browser.focus_chrome_tab(HREF)
            self.assertEqual(caught.exception.status, status)
        self.run.side_effect = None
        self.result()
        self.assertTrue(browser.focus_chrome_tab(HREF)["focused"], "failure must release native lock")

    def test_unsupported_platform_does_not_start_subprocess(self):
        browser.sys.platform = "linux"
        with self.assertRaises(ManagerError) as caught:
            browser.focus_chrome_tab(HREF)
        self.assertEqual(caught.exception.status, 501)
        self.run.assert_not_called()

    def test_concurrent_focus_is_rejected_without_queueing_or_second_native_call(self):
        entered, release = threading.Event(), threading.Event()
        errors = []

        def wait_for_release(*args, **kwargs):
            entered.set()
            if not release.wait(2):
                raise AssertionError("test did not release first operation")
            return subprocess.CompletedProcess([], 0, "focused", "")

        def first():
            try:
                browser.focus_chrome_tab(HREF)
            except BaseException as exc:
                errors.append(exc)

        self.run.side_effect = wait_for_release
        thread = threading.Thread(target=first)
        thread.start()
        try:
            self.assertTrue(entered.wait(1))
            with self.assertRaises(ManagerError) as caught:
                browser.focus_chrome_tab(HREF)
            self.assertEqual(caught.exception.status, 409)
            self.assertEqual(self.run.call_count, 1)
        finally:
            release.set()
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
