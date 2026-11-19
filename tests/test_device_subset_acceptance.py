from __future__ import annotations

import copy
import unittest
from unittest import mock

import device_acceptance
import device_automation
import device_logviewer
import device_model
import test_post_commit_acceptance as fixture


server = fixture.server


class DeviceSubsetAcceptanceTests(unittest.TestCase):
    setUp = fixture.PostCommitAcceptanceTests.setUp
    git = fixture.PostCommitAcceptanceTests.git
    seed = fixture.PostCommitAcceptanceTests.seed
    seed_committed = fixture.PostCommitAcceptanceTests.seed_committed
    add_run = fixture.PostCommitAcceptanceTests.add_run
    start_payload = fixture.PostCommitAcceptanceTests.start_payload

    def ready(self, count=3):
        task = self.seed_committed()
        task["acceptancePlatforms"] = ["ios"]
        case = task["execution"]["result"]["manual_cases"][0]
        task["execution"]["result"]["manual_cases"] = [
            {**copy.deepcopy(case), "title": f"原始用例 {i + 1}"} for i in range(count)
        ]
        return task

    def launch(self, payload):
        with mock.patch.object(server, "launch_job") as launch:
            result = server.start_device_acceptance(self.task_id, {**self.start_payload("ios"), **payload})
        return result, launch.call_args.args[2]

    def suite(self, config, cases, directory, decide, emit, cancelled, **kwargs):
        rows = []
        for index, case in enumerate(cases):
            screenshot = directory / f"case-{index + 1}.png"
            screenshot.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
            row = {"index": index, "title": case["title"], "required": True, "status": "passed",
                   "reason": "画面证据通过", "steps": [],
                   "evidence": [{"type": "screenshot", "path": str(screenshot)}]}
            emit({"case": row})
            rows.append(row)
        return {"status": "passed", "cases": rows, "cleanup_error": "", "fatal_error": False}

    def execute(self, callback, suite=None):
        with mock.patch.object(device_model, "Decider", return_value=mock.Mock()), \
                mock.patch.object(device_automation, "run_suite", side_effect=suite or self.suite) as run:
            callback()
        return run

    def test_default_still_runs_every_case_and_can_complete_the_target_platform(self):
        self.ready()
        queued, callback = self.launch({})
        self.assertEqual(queued["deviceAcceptance"]["runs"][0]["selectedCaseIndexes"], [0, 1, 2])
        run = self.execute(callback)
        self.assertEqual(len(run.call_args.args[1]), 3)
        task = server.TASKS[self.task_id]
        self.assertTrue(task["verification"]["approved"])
        self.assertEqual(task["deviceAcceptance"]["runs"][0]["caseScope"], "all")

    def test_subset_preserves_global_indexes_digest_and_all_unselected_rows(self):
        task = self.ready()
        digest = device_acceptance.case_digest(task)
        queued, callback = self.launch({"caseIndexes": [2]})
        self.assertEqual([row["status"] for row in queued["deviceAcceptance"]["runs"][0]["cases"]], ["not_run", "not_run", "pending"])
        call = self.execute(callback)
        self.assertEqual([case["title"] for case in call.call_args.args[1]], ["原始用例 3"])
        current = server.TASKS[self.task_id]
        run = current["deviceAcceptance"]["runs"][0]
        self.assertEqual(run["caseDigest"], digest)
        self.assertEqual(run["selectedCaseIndexes"], [2])
        self.assertEqual([row["index"] for row in run["cases"]], [0, 1, 2])
        self.assertEqual([row["status"] for row in run["cases"]], ["not_run", "not_run", "passed"])
        self.assertEqual(run["cases"][2]["suiteIndex"], 0)
        self.assertEqual(run["status"], "partial")
        self.assertFalse(current["verification"]["approved"])
        self.assertEqual(current["stage"], "verify")

    def test_selecting_all_required_but_not_optional_cases_is_still_partial(self):
        task = self.ready(2)
        task["execution"]["result"]["manual_cases"][1]["required"] = False
        _, callback = self.launch({"caseIndexes": [0]})
        self.execute(callback)
        run = task["deviceAcceptance"]["runs"][0]
        self.assertEqual(run["status"], "partial")
        run["status"] = "passed"
        device_acceptance.recompute(server, task)
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(device_acceptance.run_passes(run, [0]))

    def test_explicit_selection_cannot_silently_upgrade_to_whole_suite_acceptance(self):
        task = self.ready(2)
        _, callback = self.launch({"caseIndexes": [1, 0]})
        self.execute(callback)
        run = task["deviceAcceptance"]["runs"][0]
        self.assertEqual(run["selectedCaseIndexes"], [0, 1])
        self.assertEqual(run["caseScope"], "subset")
        self.assertEqual(run["status"], "partial")
        self.assertFalse(task["verification"]["approved"])

    def test_both_platform_partial_passes_cannot_complete_acceptance(self):
        task = self.ready(2)
        task["acceptancePlatforms"] = ["android", "ios"]
        for platform in ("android", "ios"):
            run = self.add_run(task, platform)
            run.update({"caseScope": "subset", "selectedCaseIndexes": [0]})
        device_acceptance.recompute(server, task)
        self.assertFalse(task["verification"]["approved"])

    def test_invalid_selection_never_creates_a_run(self):
        task = self.ready()
        for selected in ([], [True], [0, 0], [-1], [3], [0.0], "0", None):
            with self.subTest(selected=selected), mock.patch.object(server, "launch_job") as launch:
                with self.assertRaises(server.WorkflowError):
                    server.start_device_acceptance(self.task_id, {**self.start_payload("ios"), "caseIndexes": selected})
                launch.assert_not_called()
        self.assertEqual(task["deviceAcceptance"]["runs"], [])

    def test_subset_review_uses_original_index_and_cannot_approve_whole_task(self):
        task = self.ready(2)
        task["execution"]["result"]["manual_cases"][1]["required"] = False
        _, callback = self.launch({"caseIndexes": [0]})

        def uncertain(*args, **kwargs):
            result = self.suite(*args, **kwargs)
            result["status"] = "needs_review"
            result["cases"][0]["status"] = "needs_review"
            return result

        self.execute(callback, uncertain)
        run = task["deviceAcceptance"]["runs"][0]
        result = server.review_device_acceptance(self.task_id, {
            "runId": run["id"], "caseIndex": 0, "decision": "passed", "note": "复核本条截图符合预期。"})
        self.assertEqual(result["deviceAcceptance"]["runs"][0]["status"], "partial")
        self.assertFalse(result["verification"]["approved"])
        with self.assertRaisesRegex(server.WorkflowError, "未选择"):
            server.review_device_acceptance(self.task_id, {
                "runId": run["id"], "caseIndex": 1, "decision": "passed", "note": "没有执行。"})

    def test_logviewer_url_validation_is_local_and_happens_before_queueing(self):
        task = self.ready()
        for url in ("", None, "https://127.0.0.1:8775", "http://remote.test:8775", "http://user:pass@127.0.0.1:8775", "http://127.0.0.1:8775/?q=1"):
            with self.subTest(url=url), mock.patch.object(server, "launch_job") as launch:
                with self.assertRaises(server.WorkflowError):
                    server.start_device_acceptance(self.task_id, {**self.start_payload("ios"), "logSource": "logviewer", "logviewerUrl": url})
                launch.assert_not_called()
        self.assertEqual(task["deviceAcceptance"]["runs"], [])

    def test_logviewer_prepare_inject_and_owned_close_wrap_the_suite(self):
        task = self.ready(2)
        queued, callback = self.launch({"caseIndexes": [0], "logSource": "logviewer", "logviewerUrl": "http://127.0.0.1:8775/"})
        source = mock.Mock()
        source.prepare.return_value = {"captureId": "owned", "startedAt": "now", "restartedApp": True}
        order = []
        source.prepare.side_effect = lambda: order.append("prepare") or source.prepare.return_value
        source.close.side_effect = lambda: order.append("close")

        def suite(*args, **kwargs):
            order.append("suite")
            self.assertIs(kwargs["log_source"], source)
            return self.suite(*args, **kwargs)

        with mock.patch.object(device_logviewer, "LogViewerSource", return_value=source) as factory:
            self.execute(callback, suite)
        factory.assert_called_once_with("http://127.0.0.1:8775", "ios", "test-device-001", "com.example.fixture")
        self.assertEqual(order, ["prepare", "suite", "close"])
        self.assertEqual(task["deviceAcceptance"]["runs"][0]["logCapture"]["captureId"], "owned")
        self.assertEqual(queued["deviceAcceptance"]["runs"][0]["logSource"], "logviewer")

    def test_logviewer_prepare_or_cleanup_failure_cannot_be_reviewed_to_pass(self):
        for failure in ("prepare", "close"):
            with self.subTest(failure=failure):
                task = self.ready(1)
                _, callback = self.launch({"logSource": "logviewer", "logviewerUrl": "http://127.0.0.1:8775"})
                source = mock.Mock()
                source.prepare.return_value = {"captureId": "owned"}
                getattr(source, failure).side_effect = RuntimeError(f"{failure} failed")
                with mock.patch.object(device_logviewer, "LogViewerSource", return_value=source):
                    suite = self.execute(callback)
                source.close.assert_called_once()
                if failure == "prepare":
                    suite.assert_not_called()
                run = task["deviceAcceptance"]["runs"][0]
                self.assertEqual(run["status"], "blocked")
                self.assertFalse(task["verification"]["approved"])
                with self.assertRaises(server.WorkflowError):
                    server.review_device_acceptance(self.task_id, {
                        "runId": run["id"], "caseIndex": 0, "decision": "passed", "note": "不能跳过环境错误。"})

    def test_cancelled_before_preparation_does_not_start_capture_or_device_model(self):
        task = self.ready()
        _, callback = self.launch({"caseIndexes": [0], "logSource": "logviewer", "logviewerUrl": "http://127.0.0.1:8775"})
        server.CANCEL_REQUESTED.add(self.task_id)
        with mock.patch.object(device_logviewer, "LogViewerSource") as factory, \
                mock.patch.object(device_model, "Decider") as decide, \
                mock.patch.object(device_automation, "run_suite") as suite:
            callback()
        factory.assert_not_called()
        decide.assert_not_called()
        suite.assert_not_called()
        run = task["deviceAcceptance"]["runs"][0]
        self.assertEqual(run["status"], "cancelled")
        self.assertEqual([row["status"] for row in run["cases"]], ["blocked", "not_run", "not_run"])
        self.assertFalse(task["verification"]["approved"])


if __name__ == "__main__":
    unittest.main()
