from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from integrations.feishu_multica import clients


WORKSPACE = "701b54b3-6890-42f6-b684-e33fe76c7235"
RUNTIME = "00c3fbbe-0984-4d06-8297-2d44c9f7403e"
CONFLICT = "e796509f-aaf7-49c6-928d-3c63e098f1b5"
PRD = "3cc11ae7-581c-4227-b191-60b311a94d2a"
ISSUE = "01a25f43-655b-7b57-876a-651563b80419"
RUN = "01a25fc2-0db5-7485-b308-26647bd5b6b4"
ATTACHMENT = "01a25f46-ae7e-745d-b473-e60268f5398b"
EVENT_READY = {"ok": True, "data": {"decision": {"status": "ready"}}}


class ClientsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = {
            "lark_profile": "pawdoku-prd-bot", "expected_app_id": "cli_ab903fdfeaba9bb0",
            "server_url": "https://multica-dev.ddit.ai", "workspace_id": WORKSPACE,
            "agent_conflict_id": CONFLICT, "agent_prd_id": PRD, "runtime_id": RUNTIME,
            "lark_command": ["lark-cli"], "multica_command": ["multica"],
        }
        self.client = clients.CliClients(self.config, self.root)
        self.calls = []

    def runner(self, responses):
        """A real file-redirecting subprocess stub, without any real CLI calls."""
        responses = iter(responses)

        def run(argv, **kwargs):
            self.calls.append((argv, kwargs))
            response = next(responses)
            if isinstance(response, BaseException):
                raise response
            if callable(response):
                response = response(argv, kwargs)
            if isinstance(response, tuple):
                code, output, error = response
            else:
                code, output, error = 0, response, ""
            if not isinstance(output, (str, bytes)):
                output = json.dumps(output)
            if isinstance(output, str):
                output = output.encode()
            if isinstance(error, str):
                error = error.encode()
            kwargs["stdout"].write(output)
            kwargs["stderr"].write(error)
            return subprocess.CompletedProcess(argv, code)

        return mock.patch.object(clients.subprocess, "run", side_effect=run)

    def test_preflight_checks_exact_app_and_runtimes_without_returning_secrets(self):
        identity = {"appId": self.config["expected_app_id"], "identity": "bot", "available": True}
        responses = [identity, EVENT_READY, "Server: https://multica-dev.ddit.ai\nUser: owner\nToken: secret-prefix\n",
                     {"id": CONFLICT, "runtime_id": RUNTIME, "custom_env": {"TOKEN": "secret-value"}},
                     {"data": {"agent": {"id": PRD, "runtime_id": RUNTIME}}}]
        with self.runner(responses):
            result = self.client.preflight()
        self.assertTrue(result["ok"])
        self.assertNotIn("secret", json.dumps(result))
        self.assertEqual(len(self.calls), 5)
        for argv, kw in self.calls:
            self.assertFalse(kw["shell"])
            self.assertIs(kw["stdin"], subprocess.DEVNULL)
            if argv[0] == "multica":
                self.assertEqual(argv[1:5], ["--server-url", self.config["server_url"], "--workspace-id", WORKSPACE])
        self.assertEqual(self.calls[0][0][-2:], ["--as", "bot"])

    def test_preflight_stops_before_multica_when_bot_is_wrong(self):
        with self.runner([{"appId": "wrong", "identity": "bot", "available": True}]):
            with self.assertRaises(clients.CommandError):
                self.client.preflight()
        self.assertEqual(len(self.calls), 1)

    def test_preflight_rejects_wrong_runtime_or_archived_agent(self):
        for change in ({"runtime_id": ISSUE}, {"archived_at": "2026-01-01"}):
            identity = {"appId": self.config["expected_app_id"], "identity": "bot", "available": True}
            agent = {"id": CONFLICT, "runtime_id": RUNTIME, **change}
            with self.subTest(change=change), self.runner([identity, EVENT_READY, "User: owner", agent]):
                with self.assertRaises(clients.CommandError):
                    self.client.preflight()

    def test_create_preserves_body_as_file_and_literals_in_argv(self):
        body = "用户正文\n`touch unexpected` $(echo secret)\n"
        attachment = self.root / "bridge-conflict-result.json"
        attachment.write_text('{"result": "review"}')

        def verify(argv, kw):
            cwd = Path(kw["cwd"])
            self.assertEqual((cwd / "description.md").read_text(), body)
            self.assertEqual((cwd / attachment.name).read_text(), attachment.read_text())
            self.assertNotIn(body, argv)
            self.assertEqual(argv[argv.index("--attachment") + 1], attachment.name)
            return "Issue created successfully.\n" + json.dumps({"id": ISSUE, "identifier": "PUZZ-1573", "assignee_id": CONFLICT})

        with self.runner([verify]):
            receipt = self.client.create_issue(CONFLICT, "审核 `literal`", body, attachment)
        self.assertEqual(receipt, {"id": ISSUE, "identifier": "PUZZ-1573"})
        self.assertFalse(Path(self.calls[-1][1]["cwd"]).exists())

    def test_create_timeout_is_uncertain_and_never_retries(self):
        with self.runner([subprocess.TimeoutExpired(["multica"], 90)]):
            with self.assertRaises(clients.CommandError) as caught:
                self.client.create_issue(CONFLICT, "审核", "正文")
        self.assertTrue(caught.exception.uncertain)
        self.assertEqual(len(self.calls), 1)

    def test_process_start_failure_is_known_not_submitted(self):
        with self.runner([FileNotFoundError("secret-path")]):
            with self.assertRaises(clients.CommandError) as caught:
                self.client.create_issue(CONFLICT, "审核", "正文")
        self.assertFalse(caught.exception.uncertain)
        self.assertNotIn("secret-path", str(caught.exception))

    def test_create_rejects_missing_or_mismatched_receipt_as_uncertain(self):
        for response in ({"id": ISSUE}, {"id": ISSUE, "identifier": "PUZZ-1", "workspace_id": RUN},
                         {"id": ISSUE, "identifier": "PUZZ-1", "assignee_id": PRD}, "not JSON"):
            with self.subTest(response=response), self.runner([response]):
                with self.assertRaises(clients.CommandError) as caught:
                    self.client.create_issue(CONFLICT, "审核", "正文")
                self.assertTrue(caught.exception.uncertain)

    def test_error_envelope_at_exit_zero_is_failure_and_sanitized(self):
        error = {"ok": False, "error": {"type": "authorization", "code": 403, "message": "accessToken=secret"}}
        with self.runner([error]):
            with self.assertRaises(clients.CommandError) as caught:
                self.client.issue_runs(ISSUE)
        self.assertFalse(caught.exception.uncertain)
        self.assertNotIn("secret", str(caught.exception))
        self.assertIn("403", str(caught.exception))

    def test_json_error_stderr_overrides_success_stdout(self):
        with self.runner([(0, '[]', '{"error":{"message":"private"}}')]):
            with self.assertRaises(clients.CommandError):
                self.client.issue_runs(ISSUE)

    def test_read_list_shapes_and_fixed_ids(self):
        with self.runner([{"data": {"runs": [{"id": RUN}]}}, "Messages:\n[]"]):
            self.assertEqual(self.client.issue_runs(ISSUE), [{"id": RUN}])
            self.assertEqual(self.client.run_messages(RUN, ISSUE), [])
        self.assertIn("--issue", self.calls[-1][0])
        for value in ("--help", "../path", "not-id"):
            with self.assertRaises(ValueError):
                self.client.issue_runs(value)
        self.assertEqual(len(self.calls), 2)

    def download_response(self, value=None, *, filename="bridge-prd-result.json", symlink=False, oversized=False):
        def response(argv, kw):
            target = Path(kw["cwd"]) / argv[argv.index("--output-dir") + 1] / filename
            if symlink:
                target.symlink_to(self.root / "existing.json")
            elif oversized:
                with target.open("wb") as stream:
                    stream.truncate(clients.MAX_RESULT_BYTES + 1)
            else:
                target.write_text(json.dumps(value if value is not None else {"stage": "prd"}))
            return f"Downloaded {filename}"
        return response

    def test_download_reads_exact_new_attachment_and_keeps_distinct_directories(self):
        with self.runner([self.download_response(), self.download_response({"second": True})]):
            a = self.client.download_result(ATTACHMENT, "bridge-prd-result.json", self.root / "results")
            b = self.client.download_result(ATTACHMENT, "bridge-prd-result.json", self.root / "results")
        self.assertEqual(a, {"stage": "prd"})
        self.assertEqual(b, {"second": True})
        self.assertEqual(len(list((self.root / "results").iterdir())), 2)

    def test_download_rejects_wrong_name_symlink_oversize_and_nonobject(self):
        (self.root / "existing.json").write_text('{}')
        cases = [self.download_response(filename="different.json"), self.download_response(symlink=True),
                 self.download_response(oversized=True), self.download_response(["not an object"])]
        for response in cases:
            with self.subTest(response=response), self.runner([response]):
                with self.assertRaises(clients.CommandError):
                    self.client.download_result(ATTACHMENT, "bridge-prd-result.json", Path("results"))

    def test_download_rejects_traversal_and_outside_destination_before_running(self):
        with self.runner([]):
            for filename in ("../outside.json", "/tmp/result.json", "other.json"):
                with self.assertRaises(ValueError):
                    self.client.download_result(ATTACHMENT, filename, Path("results"))
            with self.assertRaises(ValueError):
                self.client.download_result(ATTACHMENT, "bridge-prd-result.json", self.root.parent)
        self.assertEqual(self.calls, [])

    def test_reply_has_explicit_bot_profile_idempotency_and_actual_receipt(self):
        text = '审核结果：`literal` $(literal)\n第二行'
        response = {"ok": True, "identity": "bot", "data": {"message_id": "om_returned", "chat_id": "oc_target"}}
        with self.runner([response]):
            receipt = self.client.reply("om_original", text, "review-123:accepted")
        argv = self.calls[0][0]
        self.assertEqual(argv[:3], ["lark-cli", "--profile", "pawdoku-prd-bot"])
        self.assertEqual(argv[argv.index("--text") + 1], text)
        self.assertEqual(argv[argv.index("--as") + 1], "bot")
        self.assertEqual(argv[argv.index("--idempotency-key") + 1], "review-123:accepted")
        self.assertEqual(receipt["message_id"], "om_returned")

    def test_reply_missing_receipt_or_wrong_identity_is_uncertain(self):
        for response in ({"ok": True, "identity": "bot", "data": {}},
                         {"ok": True, "identity": "user", "data": {"message_id": "om_returned"}}):
            with self.subTest(response=response), self.runner([response]):
                with self.assertRaises(clients.CommandError) as caught:
                    self.client.reply("om_original", "result", "key")
                self.assertTrue(caught.exception.uncertain)

    def test_reply_rejects_invalid_ids_and_oversized_text_before_sending(self):
        with self.runner([]):
            for message, text, key in [("bad", "hello", "key"), ("om_a", "hello", "x" * 51),
                                       ("om_a", "你" * 6000, "key")]:
                with self.assertRaises(ValueError):
                    self.client.reply(message, text, key)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
