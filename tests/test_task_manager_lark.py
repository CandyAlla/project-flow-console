from __future__ import annotations

from contextlib import nullcontext
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import task_manager_lark as reader


class FakeRunner:
    def __init__(self):
        self.calls = []
        self.directory = None
        self.resolved = {
            "resource_type": "bitable", "block_type": "table", "base_token": "Base123",
            "table_id": "tbl123", "view_id": "vew123", "title": "版本需求",
        }
        self.schema = {"fields": [
            {"id": "fldTitle", "name": "旧标题"},
            {"id": "fldOwner", "name": "负责人"},
            {"id": "fldPrd", "name": "PRD"},
            {"id": "fldEmpty", "name": "空列"},
        ], "total": 4}
        self.records = [{
            "record_id": "rec123", "需求标题": "示例需求",
            "负责人": [{"id": "ou_private", "name": "张三"}, {"id": "ou_two", "name": "李四"}],
            "PRD": "[需求说明](https://example.feishu.cn/docx/Doc123)", "空列": None,
        }]
        self.manifest = {
            "base_token": "Base123", "table_id": "tbl123", "has_more": False, "records_count": 1,
            "query_context": {"record_scope": "view_filtered_records"},
            "columns": {
                "record_id": {"physical_type": "string"},
                "需求标题": {"field_id": "fldTitle"},
                "负责人": {"field_id": "fldOwner"},
                "PRD": {"field_id": "fldPrd"},
                "空列": {"field_id": "fldEmpty"},
            },
        }

    def __call__(self, args, *, cwd):
        self.calls.append(args)
        self.directory = Path(cwd)
        if args[1] == "+url-resolve":
            data = self.resolved
        elif args[1] == "+field-list":
            data = self.schema
        else:
            (Path(cwd) / "records.ndjson").write_text(
                "\n".join(json.dumps(record, ensure_ascii=False) for record in self.records), encoding="utf-8",
            )
            return self.manifest
        return {"ok": True, "identity": "user", "data": data}


class TaskManagerLarkTests(unittest.TestCase):
    url = "https://example.feishu.cn/wiki/Wiki123?table=tbl123&view=vew123&from=share"

    def test_read_view_uses_stable_ids_preserves_links_and_names_and_cleans_temp(self):
        runner = FakeRunner()
        result = reader.read_source(self.url, runner)
        self.assertTrue(result["complete"])
        self.assertFalse(runner.directory.exists())
        self.assertEqual(result["fields"][0], {"key": "fldTitle", "name": "需求标题"})
        row = result["rows"][0]
        self.assertEqual(row["key"], "rec123")
        self.assertEqual(row["values"]["fldOwner"], "张三、李四")
        self.assertEqual(row["values"]["fldEmpty"], "")
        self.assertIn("https://example.feishu.cn/docx/Doc123", row["values"]["fldPrd"])
        self.assertEqual(row["url"], "https://example.feishu.cn/wiki/Wiki123?table=tbl123&view=vew123&record=rec123")
        record_args = runner.calls[-1]
        self.assertEqual(record_args[record_args.index("--view-id") + 1], "vew123")
        self.assertNotIn("--filter-json", record_args)
        self.assertEqual(record_args.count("--field-id"), 4)
        self.assertTrue(all(args[args.index("--as") + 1] == "user" for args in runner.calls))

    def test_invalid_urls_never_invoke_cli(self):
        for url in (
            "https://feishu.cn.evil.test/base/Base123", "https://example.feishu.cn:8080/base/Base123",
            "https://user:secret@example.feishu.cn/base/Base123", "http://example.feishu.cn/base/Base123",
            "https://example.feishu.cn/sheets/Sheet123", self.url + "\n",
            "https://example.feishu.cn/base/../Base123", self.url + "&view=vew456",
        ):
            with self.subTest(url=url):
                runner = mock.Mock()
                with self.assertRaises(reader.ReaderError):
                    reader.read_source(url, runner)
                runner.assert_not_called()

    def test_wrong_resource_or_changed_view_is_rejected(self):
        for changes in ({"resource_type": "sheet"}, {"view_id": ""}, {"view_id": "vewOther"}, {"table_id": "tblOther"}):
            runner = FakeRunner()
            runner.resolved.update(changes)
            with self.subTest(changes=changes), self.assertRaises(reader.ReaderError):
                reader.read_source(self.url, runner)
            self.assertEqual(len(runner.calls), 1)

    def test_partial_exports_and_scope_loss_never_return_rows(self):
        for changes in (
            {"has_more": True}, {"has_more": None}, {"truncated": True}, {"complete": False},
            {"records_count": 2}, {"ignored_fields": ["fldPrd"]}, {"record_not_found": ["recLost"]},
            {"query_context": {"record_scope": "all_table_records"}}, {"base_token": "WrongBase"},
        ):
            runner = FakeRunner()
            runner.manifest.update(changes)
            with self.subTest(changes=changes), self.assertRaises(reader.ReaderError):
                reader.read_source(self.url, runner)
            self.assertFalse(runner.directory.exists())

    def test_partial_schema_and_missing_manifest_columns_are_rejected(self):
        runner = FakeRunner()
        runner.schema["total"] = 201
        with self.assertRaises(reader.ReaderError):
            reader.read_source(self.url, runner)
        self.assertEqual(len(runner.calls), 2)
        runner = FakeRunner()
        del runner.manifest["columns"]["PRD"]
        with self.assertRaises(reader.ReaderError):
            reader.read_source(self.url, runner)

    def test_duplicates_and_oversized_files_are_rejected(self):
        runner = FakeRunner()
        runner.records *= 2
        runner.manifest["records_count"] = 2
        with self.assertRaises(reader.ReaderError):
            reader.read_source(self.url, runner)
        with mock.patch.object(reader, "MAX_RECORD_BYTES", 16), self.assertRaises(reader.ReaderError):
            reader.read_source(self.url, FakeRunner())

    def test_failed_or_wrong_identity_envelope_is_rejected(self):
        for response in (
            {"ok": False, "identity": "user"}, {"ok": True, "identity": "bot", "data": {}}, {},
        ):
            with self.subTest(response=response), self.assertRaises(reader.ReaderError):
                reader.read_source(self.url, mock.Mock(return_value=response))

    def test_rich_text_url_and_multiple_values_keep_human_content(self):
        self.assertEqual(reader._cell_text([
            {"type": "text", "text": "说明："},
            {"type": "url", "text": "原文", "link": "https://example.com/prd"},
        ]), "说明：原文 (https://example.com/prd)")
        self.assertEqual(reader._cell_text(["P0", "P1"]), "P0、P1")
        self.assertEqual(reader._cell_text({"file_token": "secret", "name": "图.png"}), "图.png")
        self.assertEqual(reader._cell_text({"id": "ou_private"}), "")
        self.assertEqual(reader._cell_text({"text": "标题", "url": "javascript:alert(1)"}), "标题")

    def test_runner_rejects_mutating_commands_and_wrong_identity_before_spawn(self):
        for args in (
            ["base", "+record-delete", "--as", "user"], ["base", "+field-list", "--as", "bot"],
        ):
            with mock.patch.object(reader.subprocess, "Popen") as spawn, self.assertRaises(reader.ReaderError):
                reader._run_cli(args, cwd=Path(tempfile.gettempdir()))
            spawn.assert_not_called()

    def _run_script(self, script, **patches):
        original = reader.subprocess.Popen
        with tempfile.TemporaryDirectory() as directory:
            def spawn(*args, **kwargs):
                return original([sys.executable, "-c", script], **kwargs)
            with mock.patch.object(reader.shutil, "which", return_value=sys.executable), \
                 mock.patch.object(reader.subprocess, "Popen", side_effect=spawn), \
                 (mock.patch.multiple(reader, **patches) if patches else nullcontext()):
                return reader._run_cli(["base", "+field-list", "--as", "user"], cwd=Path(directory))

    def test_runner_bounds_process_output_and_timeout(self):
        with self.assertRaisesRegex(reader.ReaderError, "大小上限"):
            self._run_script("print('x' * 4096)", MAX_OUTPUT_BYTES=128)
        with self.assertRaisesRegex(reader.ReaderError, "超时"):
            self._run_script("import time; time.sleep(5)", COMMAND_TIMEOUT=0.05)

    def test_runner_does_not_expose_upstream_secrets(self):
        with self.assertRaises(reader.ReaderError) as caught:
            self._run_script("import sys; sys.stderr.write('permission denied secret-token'); sys.exit(1)")
        self.assertNotIn("secret-token", str(caught.exception))

    def test_runner_parses_real_subprocess_json(self):
        self.assertEqual(self._run_script('print(\'{"ok": true}\')'), {"ok": True})


if __name__ == "__main__":
    unittest.main()
