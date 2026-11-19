from __future__ import annotations

import copy
import io
import json
import unittest
import warnings
import zipfile
from unittest import mock

import knowledge_portability as portability


class KnowledgePortabilityTests(unittest.TestCase):
    def item(self, **overrides: object) -> dict[str, object]:
        value = {
            "id": "knowledge-1", "type": "decision", "scope": "project",
            "title": "单一状态所有者", "content": "控制器负责工作流状态。",
            "appliesTo": ["同一任务工作流"], "nonScope": ["客户端页面临时状态"],
            "evidence": [{"source": "file", "reference": "server.py:1", "detail": "状态更新入口"}],
            "suggestedTarget": "工程约定", "novelty": "减少重复状态",
            "status": "approved", "reviewedAt": "2026-09-16T12:00:00+08:00",
            "source": {
                "projectKey": "github.com/example/project", "repositoryUrl": "https://github.com/example/project.git",
                "projectName": "示例项目", "taskId": "task-1", "taskTitle": "统一状态",
                "generatedAt": "2026-09-16T11:00:00+08:00", "commitId": "abc123",
            },
        }
        value.update(overrides)
        return value

    def package(self, *items: dict[str, object]) -> dict[str, object]:
        return portability.build_package(list(items or (self.item(),)), exported_at="2026-09-16T13:00:00+08:00")

    def archive(self, entries: list[tuple[str, bytes]]) -> bytes:
        output = io.BytesIO()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
                for name, data in entries:
                    archive.writestr(name, data)
        return output.getvalue()

    def test_round_trip_preserves_semantics_and_discards_runtime_and_publication_fields(self) -> None:
        item = self.item(publishedMemoryId="remote-secret", endpoint="https://private.example", activeJob="review", apiKey="secret")
        item["source"]["apiKey"] = "source-secret"
        item["evidence"][0]["endpoint"] = "hidden"
        package = self.package(item)
        parsed = portability.decode_upload("knowledge.zip", portability.encode_zip(package))
        self.assertEqual(parsed, package)
        record = parsed["items"][0]
        self.assertEqual(record["reviewStatus"], "approved")
        self.assertNotIn("status", record)
        for text in ("remote-secret", "private.example", "source-secret", '"apiKey"', '"endpoint"', '"activeJob"'):
            self.assertNotIn(text, json.dumps(parsed))
        self.assertEqual(record["nonScope"], item["nonScope"])
        self.assertEqual(record["source"]["commitId"], "abc123")

    def test_legacy_cross_project_scopes_normalize_without_changing_review(self) -> None:
        for scope in ("cross-project", "global-candidate", "team"):
            with self.subTest(scope=scope):
                item = self.package(self.item(scope=scope, status="pending"))["items"][0]
                self.assertEqual(item["scope"], "cross-project")
                self.assertEqual(item["reviewStatus"], "pending")
        for scope in ("global", "private", "task", "", None, [], {}):
            with self.subTest(scope=scope), self.assertRaises(portability.KnowledgePackageError):
                portability.normalize_scope(scope)

    def test_local_project_without_remote_is_exportable(self) -> None:
        item = self.package(self.item(source={"projectName": "本机项目"}))["items"][0]
        self.assertEqual(item["source"]["projectKey"], "")
        self.assertEqual(item["source"]["projectName"], "本机项目")

    def test_json_import_is_normalized_and_source_review_is_only_metadata(self) -> None:
        package = self.package()
        package["endpoint"] = "private"
        package["items"][0].update({"publishedMemoryId": "old-memory", "enabled": True, "status": "active"})
        parsed = portability.decode_upload("KNOWLEDGE.JSON", b"\xef\xbb\xbf" + json.dumps(package).encode())
        self.assertNotIn("endpoint", parsed)
        self.assertNotIn("publishedMemoryId", parsed["items"][0])
        self.assertNotIn("enabled", parsed["items"][0])
        self.assertNotIn("status", parsed["items"][0])

    def test_every_semantic_field_is_protected_by_hash(self) -> None:
        changes = {
            "type": "fact", "title": "替换标题", "content": "替换正文", "scope": "cross-project",
            "appliesTo": ["扩大范围"], "nonScope": [], "evidence": [],
            "suggestedTarget": "其他规则", "novelty": "其他经验",
        }
        for key, value in changes.items():
            with self.subTest(field=key):
                package = self.package()
                package["items"][0][key] = value
                with self.assertRaisesRegex(portability.KnowledgePackageError, "contentHash"):
                    portability.validate_package(package)
        package = self.package()
        del package["items"][0]["contentHash"]
        with self.assertRaisesRegex(portability.KnowledgePackageError, "contentHash"):
            portability.validate_package(package)

    def test_source_and_review_metadata_do_not_change_semantic_hash(self) -> None:
        first = self.package()["items"][0]
        second = self.package(self.item(source={"projectName": "另一项目"}, status="pending"))["items"][0]
        self.assertEqual(first["contentHash"], second["contentHash"])

    def test_duplicate_source_identity_rejected_but_same_id_across_tasks_allowed(self) -> None:
        first = self.item()
        with self.assertRaisesRegex(portability.KnowledgePackageError, "重复"):
            self.package(first, copy.deepcopy(first))
        other = copy.deepcopy(first)
        other["source"]["taskId"] = "task-2"
        self.assertEqual(len(self.package(first, other)["items"]), 2)
        revision = self.item(content="该控制器负责所有已提交的工作流状态。")
        self.assertEqual(len(self.package(first, revision)["items"]), 2)

    def test_unknown_format_version_and_invalid_required_fields_are_rejected(self) -> None:
        for field, bad in (("format", "other"), ("schemaVersion", 2), ("schemaVersion", True), ("exportedAt", "")):
            with self.subTest(field=field, value=bad):
                package = self.package()
                package[field] = bad
                with self.assertRaises(portability.KnowledgePackageError):
                    portability.validate_package(package)
        for field, bad in (("id", ""), ("title", ""), ("content", 12), ("type", "script"), ("scope", "all"), ("source", [])):
            with self.subTest(field=field):
                with self.assertRaises(portability.KnowledgePackageError):
                    self.package(self.item(**{field: bad}))

    def test_item_count_field_sizes_and_malformed_collections_are_rejected(self) -> None:
        for values in ([], [self.item()] * (portability.MAX_ITEMS + 1), {}):
            with self.subTest(values_type=type(values).__name__), self.assertRaises(portability.KnowledgePackageError):
                portability.build_package(values, exported_at="today")
        for field, bad in (("content", "x" * 6001), ("appliesTo", ["x"] * 13), ("nonScope", "all"), ("evidence", [{}] * 9), ("title", "bad\x00"), ("title", "\ud800")):
            with self.subTest(field=field), self.assertRaises(portability.KnowledgePackageError):
                self.package(self.item(**{field: bad}))

    def test_markdown_has_two_layers_and_explicit_review_and_environment_instructions(self) -> None:
        package = self.package(self.item(), self.item(id="knowledge-2", scope="cross-project", title="跨项目经验"))
        markdown = portability.render_markdown(package)
        for text in ("## 可跨项目使用", "## 当前项目使用", "导入后的知识一律待审核", "环境、代码及配置", "适用条件", "不适用范围", "server.py:1", "abc123"):
            self.assertIn(text, markdown)
        self.assertLess(markdown.index("跨项目经验"), markdown.index("### 单一状态所有者"))

    def test_zip_contains_only_portable_json_and_markdown(self) -> None:
        data = portability.encode_zip(self.package())
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.assertEqual(set(archive.namelist()), {"knowledge.json", "knowledge.md"})

    def test_zip_requires_unique_root_json_and_ignores_unrelated_file_contents(self) -> None:
        data = json.dumps(self.package()).encode()
        for entries in (("nested/knowledge.json",), ("../knowledge.json",), ("knowledge.json", "knowledge.json")):
            with self.subTest(entries=entries), self.assertRaises(portability.KnowledgePackageError):
                portability.decode_upload("package.zip", self.archive([(name, data) for name in entries]))
        uploaded = self.archive([("knowledge.json", data), ("knowledge.md", b"not the source of truth")])
        self.assertEqual(portability.decode_upload("package.zip", uploaded), self.package())

    def test_zip_member_count_and_uncompressed_size_are_bounded(self) -> None:
        data = json.dumps(self.package()).encode()
        crowded = self.archive([("knowledge.json", data)] + [(str(index), b"") for index in range(portability.MAX_ZIP_ENTRIES)])
        with self.assertRaisesRegex(portability.KnowledgePackageError, "数量"):
            portability.decode_upload("package.zip", crowded)
        bomb = self.archive([("knowledge.json", data), ("ignored.txt", b"0" * 3000)])
        with mock.patch.object(portability, "MAX_ZIP_UNCOMPRESSED_BYTES", len(data) + 100):
            with self.assertRaisesRegex(portability.KnowledgePackageError, "解压大小"):
                portability.decode_upload("package.zip", bomb)
        large_json = self.archive([("knowledge.json", data)])
        with mock.patch.object(portability, "MAX_PACKAGE_BYTES", 100):
            with self.assertRaises(portability.KnowledgePackageError):
                portability.decode_upload("package.zip", large_json)

    def test_upload_and_json_size_limits_are_enforced(self) -> None:
        data = json.dumps(self.package()).encode()
        with mock.patch.object(portability, "MAX_UPLOAD_BYTES", 100):
            with self.assertRaises(portability.KnowledgePackageError):
                portability.decode_upload("package.json", data)
        with mock.patch.object(portability, "MAX_PACKAGE_BYTES", 100):
            with self.assertRaises(portability.KnowledgePackageError):
                portability.decode_upload("package.json", data)
            with self.assertRaises(portability.KnowledgePackageError):
                self.package()

    def test_malformed_json_archive_and_unsupported_files_are_rejected(self) -> None:
        for filename, data in (("a.zip", b"garbage"), ("a.json", b"{broken"), ("a.json", b"\xff"), ("a.txt", b"{}"), ("a.json", b""), ("a.json", b'{"format":1,"format":2}')):
            with self.subTest(filename=filename, data=data), self.assertRaises(portability.KnowledgePackageError):
                portability.decode_upload(filename, data)

    def test_corrupt_compressed_json_is_reported_as_package_error(self) -> None:
        data = bytearray(self.archive([("knowledge.json", json.dumps(self.package()).encode())]))
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            info = archive.getinfo("knowledge.json")
            offset = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
        data[offset] = 0x07  # Reserved DEFLATE block type.
        with self.assertRaises(portability.KnowledgePackageError):
            portability.decode_upload("knowledge.zip", bytes(data))


if __name__ == "__main__":
    unittest.main()
