from __future__ import annotations

import copy
import errno
import hashlib
import json
from pathlib import Path
import unittest
from unittest import mock

import test_lark_source_process as process_fixtures
import test_source_read_flow as flow_fixtures


server = flow_fixtures.server
real_fetch_document = server.lark_source.fetch_document
SECRET = "fake-access-token-must-never-be-persisted-72942"


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


class LargeSourceReadingTests(unittest.TestCase):
    """Real temporary task persistence/parser; only external readers are mocked."""

    seed_execution_task = flow_fixtures.SourceReadFlowTests.seed_execution_task
    document = flow_fixtures.SourceReadFlowTests.document
    tearDown = flow_fixtures.SourceReadFlowTests.tearDown

    def setUp(self) -> None:
        flow_fixtures.SourceReadFlowTests.setUp(self)
        # The common fixture supplies a small fake document. These tests exercise
        # the real parser and mock only its external fixed-command transport.
        patcher = mock.patch.object(server.lark_source, "fetch_document", real_fetch_document)
        patcher.start()
        self.addCleanup(patcher.stop)

    def seed_source_task(self, reader: str = "lark_cli") -> str:
        task_id = flow_fixtures.SourceReadFlowTests.seed_source_task(self, reader)
        with server.mutate_task(task_id) as task:
            task["source"]["url"] = "https://example.feishu.cn/docx/ActualDocument"
        return task_id

    @staticmethod
    def body(label: str = "primary", size: int = 335_731) -> str:
        start = f"<title>完整需求 {label}</title><h1>首段 {label}</h1><p>HEAD-{label}"
        end = f"TAIL-{label}-必须覆盖最终验收要求</p>"
        middle = "中🙂文 abc\n"
        count = size - len(start) - len(end)
        return start + (middle * (count // len(middle) + 1))[:count] + end

    @staticmethod
    def response(body: str) -> dict:
        return {"ok": True, "identity": "user", "data": {
            "document": {"content": body, "revision_id": 72942},
        }}

    def read(self, task_id: str, responses: dict[str, dict]) -> dict:
        def call(_task_id, arguments, _deadline):
            self.assertEqual(_task_id, task_id)
            self.assertEqual(arguments[:2], ["docs", "+fetch"])
            return copy.deepcopy(responses[arguments[arguments.index("--doc") + 1]])

        with mock.patch.object(server, "run_lark_source_command", side_effect=call) as transport:
            server.source_read_job(task_id)
        self.assertEqual(transport.call_count, len(responses))
        return server.get_task_copy(task_id)

    def assert_complete_material(self, task: dict, expected: str) -> tuple[Path, dict]:
        state = task["sourceRead"]
        self.assertEqual(state["status"], "ready", state.get("error"))
        snapshot = state["snapshot"]
        encoded = expected.encode("utf-8")
        self.assertEqual(snapshot["body"], expected)
        self.assertEqual(snapshot["digest"], digest(encoded))
        self.assertEqual(snapshot["coverage"], "complete")
        path = server.source_snapshot_path(task)
        self.assertEqual(path.read_bytes(), encoded)
        persisted = json.loads(server.task_file(task["id"]).read_text(encoding="utf-8"))
        self.assertEqual(persisted["sourceRead"]["snapshot"], snapshot)
        manifest_path = path.with_suffix(".parts") / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["totalBytes"], len(encoded))
        self.assertEqual(manifest["totalChars"], len(expected))
        self.assertEqual(manifest["digest"], digest(encoded))
        self.assertGreater(len(manifest["parts"]), 1)
        byte_offset = char_offset = 0
        recovered = []
        for index, item in enumerate(manifest["parts"], 1):
            self.assertEqual(item["file"], f"part-{index:04d}.txt")
            part = (manifest_path.parent / item["file"]).read_bytes()
            text = part.decode("utf-8", errors="strict")
            self.assertGreater(len(part), 0)
            self.assertLessEqual(len(part), 8000)
            self.assertEqual(item["startByte"], byte_offset)
            self.assertEqual(item["startChar"], char_offset)
            byte_offset += len(part)
            char_offset += len(text)
            self.assertEqual(item["endByte"], byte_offset)
            self.assertEqual(item["endChar"], char_offset)
            self.assertEqual(item["digest"], digest(part))
            recovered.append(part)
        self.assertEqual(b"".join(recovered), encoded)
        self.assertEqual(byte_offset, len(encoded))
        self.assertEqual(char_offset, len(expected))
        server.require_source_ready(task)
        return manifest_path, manifest

    def assert_blocked_safely(self, task_id: str, code: str, *details: str) -> dict:
        task = server.get_task_copy(task_id)
        self.assertEqual(task["sourceRead"]["status"], "blocked")
        self.assertEqual(task["sourceRead"]["errorCode"], code)
        for detail in details:
            self.assertIn(detail, task["sourceRead"]["error"])
        self.assertNotIn(SECRET, json.dumps(task, ensure_ascii=False))
        self.assertNotIn(SECRET, server.task_file(task_id).read_text(encoding="utf-8"))
        with mock.patch.object(server, "launch_job") as launch, self.assertRaises(server.WorkflowError):
            server.continue_from_source(task_id)
        launch.assert_not_called()
        return task

    def test_335k_document_persists_full_original_and_reaches_discussion_through_all_parts(self) -> None:
        task_id = self.seed_source_task("lark_cli")
        expected = self.body()
        self.assertGreater(len(expected), 335_000)
        url = server.get_task_copy(task_id)["source"]["url"]
        response = self.response(expected)
        task = self.read(task_id, {url: response})
        manifest_path, manifest = self.assert_complete_material(task, expected)
        material_path, = (server.task_dir(task_id) / "source").glob("lark-read-*.json")
        material = json.loads(material_path.read_text(encoding="utf-8"))
        self.assertEqual(material["rawResults"]["document"], response)
        self.assertEqual(material["body"], expected)
        self.assertEqual(material_path.stat().st_mode & 0o777, 0o600)

        # Execute the actual discussion continuation, substituting only its
        # model response. Its input must retain a route to every original byte.
        result = {"summary": "已核对正文及最后验收要求", "worktree_slug": "large-source-verification",
                  "questions": [], "ready_for_plan": True}
        with mock.patch.object(server, "launch_job", side_effect=lambda _id, _name, target: target()), \
                mock.patch.object(server, "run_codex_structured", return_value=(result, "discussion-test")) as model:
            server.continue_from_source(task_id)
        prompt = model.call_args.args[2][-1]
        self.assertIn(str(manifest_path), prompt)
        self.assertIn(str(len(manifest["parts"])), prompt)
        self.assertIn("完整", prompt)
        self.assertIn("逐", prompt)
        self.assertNotIn("[truncated]", prompt)
        task = server.get_task_copy(task_id)
        self.assertEqual(task["discussion"]["status"], "ready")
        self.assertEqual(task["discussion"]["sourceRevision"], task["sourceRead"]["revision"])
        self.assertEqual(task["stage"], "discuss")

    def test_tampered_main_body_part_or_manifest_cannot_feed_discussion(self) -> None:
        for changed in ("body", "part", "manifest"):
            with self.subTest(changed=changed):
                task_id = self.seed_source_task("lark_cli")
                url = server.get_task_copy(task_id)["source"]["url"]
                body = self.body()
                task = self.read(task_id, {url: self.response(body)})
                manifest_path, manifest = self.assert_complete_material(task, body)
                if changed == "body":
                    server.source_snapshot_path(task).write_text(body[:-1] + "x", encoding="utf-8")
                elif changed == "part":
                    part_path = manifest_path.parent / manifest["parts"][-1]["file"]
                    part_path.write_bytes(part_path.read_bytes()[:-1] + b"x")
                else:
                    manifest["parts"] = manifest["parts"][:-1]
                    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
                with self.assertRaises(server.WorkflowError):
                    server.source_prompt(task)

    def test_length_failure_keeps_numeric_reason_and_never_marks_truncated_material_ready(self) -> None:
        task_id = self.seed_source_task("lark_cli")
        url = server.get_task_copy(task_id)["source"]["url"]
        limit = 2_000_000
        self.assertEqual(server.source_reading.MAX_BODY_LENGTH, limit)
        body = self.body(size=limit + 1)
        self.read(task_id, {url: self.response(body)})
        task = self.assert_blocked_safely(task_id, "document_too_large", str(limit + 1), str(limit))
        self.assertIsNone(task["sourceRead"]["snapshot"])
        self.assertFalse(list((server.task_dir(task_id) / "source").glob("document-*.md")))

    def test_invalid_response_and_xml_have_distinct_safe_failure_causes(self) -> None:
        cases = (
            ({"ok": True, "identity": "app", "data": {"access_token": SECRET}}, "reader_response_invalid"),
            (self.response("<title>" + SECRET + "</title><p>unclosed"), "document_xml_invalid"),
            (self.response('<!DOCTYPE doc [<!ENTITY key "' + SECRET + '">]><title>doc</title>'), "document_xml_unsupported"),
        )
        for response, code in cases:
            with self.subTest(code=code):
                task_id = self.seed_source_task("lark_cli")
                url = server.get_task_copy(task_id)["source"]["url"]
                self.read(task_id, {url: response})
                self.assert_blocked_safely(task_id, code)

    def test_json_escaped_surrogate_is_rejected_before_persistence_or_manual_import(self) -> None:
        body = "<title>非法字符需求</title><p>" + SECRET + "\ud800</p>"
        wire = json.dumps(self.response(body), ensure_ascii=True).encode("utf-8")
        # The transport is valid UTF-8 and valid JSON. Only the decoded body
        # contains an isolated surrogate that cannot be saved as UTF-8.
        self.assertIn(b"\\ud800", wire)
        self.assertEqual(json.loads(wire.decode("utf-8"))["data"]["document"]["content"], body)
        with self.subTest(reader="lark_cli"):
            task_id = self.seed_source_task("lark_cli")
            process = mock.Mock(returncode=0)
            process.poll.return_value = 0

            def start(_command, **kwargs):
                kwargs["stdout"].write(wire)
                kwargs["stdout"].flush()
                return process

            with mock.patch.object(server, "resolve_lark_cli_bin", return_value="/test/bin/lark-cli"), \
                    mock.patch.object(server.subprocess, "Popen", side_effect=start), \
                    mock.patch.object(server.time, "monotonic", return_value=0):
                server.source_read_job(task_id)
            task = self.assert_blocked_safely(task_id, "reader_response_invalid")
            self.assertIsNone(task["sourceRead"]["snapshot"])
            self.assertNotIn(task_id, server.ACTIVE_PROCESSES)
        with self.subTest(reader="manual_import"):
            task_id = self.seed_source_task("manual_import")
            source = server.get_task_copy(task_id)["source"]
            with self.assertRaises(server.source_reading.SourceReadError) as caught:
                server.source_reading.validate_snapshot(
                    source, self.document(task_id, body=body), read_at=server.now_iso(), method="manual_import",
                )
            code, message = server.source_reading.classify_error(caught.exception)
            self.assertEqual(code, "reader_response_invalid")
            self.assertNotIn(SECRET, message)

    def test_material_and_snapshot_storage_failures_keep_safe_local_cause(self) -> None:
        original_open = Path.open
        for failed_file in ("original", "snapshot"):
            with self.subTest(failed_file=failed_file):
                task_id = self.seed_source_task("lark_cli")
                source_dir = server.task_dir(task_id) / "source"

                def fail_write(path, mode="r", *args, **kwargs):
                    if path.parent == source_dir and (
                        (failed_file == "original" and path.name.startswith("lark-read-"))
                        or (failed_file == "snapshot" and path.name.startswith("document-") and "w" in mode)
                    ):
                        raise OSError(errno.ENOSPC, "No space left on device " + SECRET)
                    return original_open(path, mode, *args, **kwargs)

                url = server.get_task_copy(task_id)["source"]["url"]
                with mock.patch.object(Path, "open", autospec=True, side_effect=fail_write):
                    self.read(task_id, {url: self.response(self.body())})
                self.assert_blocked_safely(task_id, "local_storage_error")

    def test_cli_failures_reach_persisted_task_with_concrete_safe_reason(self) -> None:
        cases = (
            ("read_timeout", None, b"", b"", [0, 0, 181], ("180",)),
            ("reader_response_invalid", 0, ("not JSON " + SECRET).encode(), b"", None, ()),
            ("reader_command_failed", 17, b"", json.dumps({
                "ok": False, "error": {"code": 99991, "message": SECRET},
            }).encode(), None, ("17", "99991")),
        )
        for code, exit_code, output, error, clock, facts in cases:
            with self.subTest(code=code):
                task_id = self.seed_source_task("lark_cli")
                process = mock.Mock(returncode=exit_code)
                process.poll.side_effect = lambda: process.returncode

                def start(_command, **kwargs):
                    for name, data in (("stdout", output), ("stderr", error)):
                        kwargs[name].write(data)
                        kwargs[name].flush()
                    return process

                def stop(target, _force=False):
                    target.returncode = -9

                with mock.patch.object(server, "resolve_lark_cli_bin", return_value="/test/bin/lark-cli"), \
                        mock.patch.object(server.subprocess, "Popen", side_effect=start), \
                        mock.patch.object(server, "stop_codex_process", side_effect=stop), \
                        mock.patch.object(server.time, "monotonic", return_value=0, side_effect=clock):
                    server.source_read_job(task_id)
                self.assert_blocked_safely(task_id, code, *facts)
                self.assertNotIn(task_id, server.ACTIVE_PROCESSES)

    def test_structured_failure_only_exposes_allowlisted_numeric_context(self) -> None:
        cases = (
            ("document_too_large", {"actual": 2_000_001, "limit": 2_000_000}),
            ("reader_output_too_large", {"actual": 33_554_433, "limit": 33_554_432}),
            ("read_timeout", {"seconds": 180}),
            ("document_xml_invalid", {"line": 123, "column": 45}),
            ("local_storage_error", {"errno": errno.ENOSPC}),
            ("reader_command_failed", {"exit_code": 17, "service_code": 99991}),
        )
        for code, details in cases:
            with self.subTest(code=code):
                error = server.source_reading.failure(code, **details)
                actual_code, message = server.source_reading.classify_error(error, reader="lark_cli")
                self.assertEqual(actual_code, code)
                for value in details.values():
                    self.assertIn(str(value), message)
                self.assertNotIn(SECRET, message)
                # A raw CLI message may imitate a category but never becomes a
                # trusted custom message just by including its textual name.
                _, untrusted = server.source_reading.classify_error(code + ": " + SECRET, reader="lark_cli")
                self.assertNotIn(SECRET, untrusted)


class LargeSourceProcessTests(unittest.TestCase):
    """Run the real bounded transport with fake Popen and real temporary files."""

    setUp = process_fixtures.LarkSourceProcessTests.setUp
    run_command = process_fixtures.LarkSourceProcessTests.run_command

    def test_successful_response_larger_than_old_four_mib_limit_is_not_truncated(self) -> None:
        response = LargeSourceReadingTests.response("<title>原始文档</title><p>" + "中" * 710_000 + "最后一句</p>")
        wire = json.dumps(response, ensure_ascii=True).encode("utf-8")
        self.assertGreater(len(wire), 4 * 1024 * 1024)
        self.assertEqual(self.run_command(output=wire), response)
        self.assertNotIn(self.task_id, server.ACTIVE_PROCESSES)

    def test_cli_timeout_and_malformed_json_keep_specific_safe_causes(self) -> None:
        cases = (
            ({"returncode": None, "clock_values": [1, 101]}, "read_timeout"),
            ({"output": ("not json token=" + SECRET).encode()}, "reader_response_invalid"),
            ({"output": b'{"ok":true,"identity":"user","data":{"document":{"content":"<title>x</title><p>\xff</p>"}}}'},
             "reader_response_invalid"),
            ({"returncode": 17, "error": ("command failed token=" + SECRET).encode()}, "reader_command_failed"),
        )
        for arguments, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(server.source_reading.SourceReadError) as caught:
                    self.run_command(**arguments)
                actual_code, message = server.source_reading.classify_error(caught.exception, reader="lark_cli")
                self.assertEqual(actual_code, code)
                self.assertNotIn(SECRET, message)
                self.assertNotIn(SECRET, str(caught.exception))
                self.assertNotIn(self.task_id, server.ACTIVE_PROCESSES)

    def test_32_mib_output_guard_keeps_exact_limit_and_stops_process(self) -> None:
        oversized = b"x" * (32 * 1024 * 1024 + 1)
        for stream in ("output", "error"):
            with self.subTest(stream=stream):
                with self.assertRaises(server.source_reading.SourceReadError) as caught:
                    self.run_command(returncode=None, **{stream: oversized})
                code, message = server.source_reading.classify_error(caught.exception, reader="lark_cli")
                self.assertEqual(code, "reader_output_too_large")
                self.assertIn(str(len(oversized)), message)
                self.assertIn(str(len(oversized) - 1), message)
                self.stop_process.assert_called_once_with(self.process, True)
                self.assertNotIn(self.task_id, server.ACTIVE_PROCESSES)


if __name__ == "__main__":
    unittest.main()
