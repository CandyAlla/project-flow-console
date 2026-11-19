from __future__ import annotations

import copy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import task_manager as catalog
import task_manager_http as adapter
import task_manager_lark as reader


URL = "https://example.feishu.cn/wiki/Wiki123?table=tbl123&view=vew123"
MAPPING = {"title": "fldTitle", "version": "fldVersion", "owner": "fldOwner", "prdUrl": "fldPrd"}


class VersionRunner:
    """A small independent remote fixture, including records outside the view.

    It evaluates the submitted query against actual fixture rows. Assertions use
    explicit expected record IDs, rather than reproducing the version-expansion
    algorithm under test.
    """

    def __init__(self):
        self.calls = []
        self.view_id = "vew123"
        self.scope_override = None
        self.has_more = False
        self.filter = {
            "logic": "and",
            "conditions": [
                ["对应同学", "intersects", [{"id": "ou_me", "name": "张岚"}]],
                ["所属版本", "intersects", ["1.18.0"]],
                ["状态", "disjoint", ["验收完毕", "暂不处理"]],
            ],
        }
        self.fields = [
            {"id": "fldTitle", "name": "文本", "type": "text"},
            {"id": "fldVersion", "name": "所属版本", "type": "select", "multiple": False,
             "options": [{"name": v} for v in [
                 "1.9.0", "1.18.0", "1.19.0", "1.20.0", "2.1.0", "待定", "",
             ]]},
            {"id": "fldOwner", "name": "对应同学", "type": "user"},
            {"id": "fldStatus", "name": "状态", "type": "select"},
            {"id": "fldPrd", "name": "PRD", "type": "text"},
        ]
        self.records = [
            self.record("recExisting", "1.18.0"),
            self.record("recNext", "1.19.0"),
            self.record("recFuture", "1.20.0"),
            self.record("recMajor", "2.1.0"),
            self.record("recOld", "1.9.0"),
            self.record("recNamed", "待定"),
            self.record("recOtherOwner", "1.20.0", owner="ou_other"),
            self.record("recClosed", "1.20.0", status="验收完毕"),
        ]

    @staticmethod
    def record(key, version, *, owner="ou_me", status="未开始"):
        return {"record_id": key, "文本": key + " requirement", "所属版本": [version],
                "对应同学": [{"id": owner, "name": "张岚" if owner == "ou_me" else "其他人"}],
                "状态": [status], "PRD": "https://example.feishu.cn/wiki/Prd123"}

    def matches(self, record, filter_value):
        id_to_name = {field["id"]: field["name"] for field in self.fields}
        results = []
        for field, operator, values in filter_value.get("conditions", []):
            field = id_to_name.get(field, field)
            actual = record[field]
            if field == "对应同学":
                actual = [value["id"] for value in actual]
                values = [value["id"] for value in values]
            overlap = bool(set(actual) & set(values))
            if operator not in {"intersects", "disjoint"}:
                raise AssertionError("Fixture received an unsupported query operator")
            results.append(overlap if operator == "intersects" else not overlap)
        return any(results) if filter_value.get("logic", "and") == "or" else all(results)

    def __call__(self, args, *, cwd):
        self.calls.append(copy.deepcopy(args))
        command = args[1]
        if command == "+url-resolve":
            result = {"resource_type": "bitable", "block_type": "table", "base_token": "Base123",
                      "table_id": "tbl123", "view_id": self.view_id, "title": "版本需求"}
        elif command == "+field-list":
            result = {"fields": self.fields, "total": len(self.fields)}
        elif command == "+view-get-filter":
            result = {"filter": self.filter}
        elif command == "+record-list":
            if "--filter-json" in args:
                filter_value = json.loads(args[args.index("--filter-json") + 1])
                scope = "filtered_records"
            else:
                filter_value = self.filter if "--view-id" in args else {"conditions": []}
                scope = "view_filtered_records" if "--view-id" in args else "all_table_records"
            rows = [record for record in self.records if self.matches(record, filter_value)]
            (Path(cwd) / "records.ndjson").write_text(
                "\n".join(json.dumps(record, ensure_ascii=False) for record in rows), encoding="utf-8")
            return {"base_token": "Base123", "table_id": "tbl123", "has_more": self.has_more,
                    "records_count": len(rows), "query_context": {"record_scope": self.scope_override or scope},
                    "columns": {"record_id": {"physical_type": "string"}, **{
                        field["name"]: {"field_id": field["id"]} for field in self.fields}}}
        else:
            raise AssertionError("Reader must only issue known read commands: " + command)
        return {"ok": True, "identity": "user", "data": copy.deepcopy(result)}

    def record_args(self):
        return next(args for args in reversed(self.calls) if args[1] == "+record-list")


class VersionSyncReaderTests(unittest.TestCase):
    def read(self, runner):
        return reader.read_source(URL, runner, version_field="fldVersion")

    def test_new_versions_keep_owner_status_source_identity_and_original_view(self):
        runner = VersionRunner()
        original_filter = copy.deepcopy(runner.filter)
        result = self.read(runner)
        self.assertEqual({row["key"] for row in result["rows"]},
                         {"recExisting", "recNext", "recFuture", "recMajor"})
        args = runner.record_args()
        self.assertEqual(args[args.index("--view-id") + 1], "vew123")
        query = json.loads(args[args.index("--filter-json") + 1])
        self.assertEqual(query["logic"], "and")
        self.assertEqual(query["conditions"][0], original_filter["conditions"][0])
        self.assertEqual(query["conditions"][2], original_filter["conditions"][2])
        self.assertEqual(query["conditions"][1][:2], original_filter["conditions"][1][:2])
        self.assertEqual(set(query["conditions"][1][2]), {"1.18.0", "1.19.0", "1.20.0", "2.1.0"})
        self.assertEqual(result["source"]["viewId"], "vew123")
        self.assertEqual(result["source"]["url"], URL)
        self.assertEqual(runner.filter, original_filter)
        self.assertTrue(all(call[1] in {"+url-resolve", "+field-list", "+view-get-filter", "+record-list"}
                            for call in runner.calls))
        self.assertEqual(result["versionSync"]["mode"], "newer_versions")
        self.assertEqual(set(result["versionSync"]["addedVersions"]), {"1.19.0", "1.20.0", "2.1.0"})

    def test_existing_gaps_and_trailing_zero_equivalents_are_not_new_versions(self):
        runner = VersionRunner()
        runner.filter["conditions"][1] = ["fldVersion", "intersects", ["1.18.0", "1.20"]]
        runner.fields[1]["options"].append({"name": "1.20"})
        runner.records.append(runner.record("recSelected", "1.20"))
        result = self.read(runner)
        self.assertEqual({row["key"] for row in result["rows"]}, {"recExisting", "recSelected", "recMajor"})
        self.assertEqual(result["versionSync"]["addedVersions"], ["2.1.0"])

    def test_preview_without_version_mapping_keeps_exact_view(self):
        runner = VersionRunner()
        result = reader.read_source(URL, runner)
        self.assertEqual([row["key"] for row in result["rows"]], ["recExisting"])
        self.assertNotIn("--filter-json", runner.record_args())
        self.assertFalse(any(call[1] == "+view-get-filter" for call in runner.calls))

    def test_no_version_condition_keeps_existing_scope(self):
        runner = VersionRunner()
        del runner.filter["conditions"][1]
        result = self.read(runner)
        self.assertEqual({row["key"] for row in result["rows"]},
                         {"recExisting", "recNext", "recFuture", "recMajor", "recOld", "recNamed"})
        self.assertNotIn("--filter-json", runner.record_args())

    def test_missing_conditions_is_an_unfiltered_view_per_cli_contract(self):
        runner = VersionRunner()
        runner.filter = {"logic": "and"}
        result = self.read(runner)
        self.assertEqual(len(result["rows"]), 8)
        self.assertNotIn("--filter-json", runner.record_args())

    def test_no_view_keeps_table_scope(self):
        runner = VersionRunner()
        runner.view_id = ""
        result = reader.read_source(URL.split("&view=")[0], runner, version_field="fldVersion")
        self.assertEqual(len(result["rows"]), 8)
        self.assertNotIn("--filter-json", runner.record_args())
        self.assertFalse(any(call[1] == "+view-get-filter" for call in runner.calls))

    def test_no_newer_options_does_not_override_view_scope(self):
        runner = VersionRunner()
        runner.filter["conditions"][1][2] = ["2.1.0"]
        result = self.read(runner)
        self.assertEqual([row["key"] for row in result["rows"]], ["recMajor"])
        self.assertNotIn("--filter-json", runner.record_args())

    def test_unsafe_filters_stop_before_export(self):
        base = VersionRunner().filter
        cases = {
            "negative version": {**copy.deepcopy(base), "conditions": [
                base["conditions"][0], ["所属版本", "disjoint", ["1.18.0"]], base["conditions"][2]]},
            "named version": {**copy.deepcopy(base), "conditions": [
                base["conditions"][0], ["所属版本", "intersects", ["待定"]], base["conditions"][2]]},
            "mixed selected versions": {**copy.deepcopy(base), "conditions": [
                base["conditions"][0], ["所属版本", "intersects", ["1.18.0", "待定"]], base["conditions"][2]]},
            "duplicate version conditions": {**copy.deepcopy(base), "conditions": [
                *base["conditions"], ["fldVersion", "intersects", ["1.19.0"]]]},
            "mixed or": {**copy.deepcopy(base), "logic": "or"},
            "nested": {"logic": "and", "conditions": [copy.deepcopy(base)]},
            "unknown logic": {**copy.deepcopy(base), "logic": "xor"},
            "invalid conditions": {"logic": "and", "conditions": None},
        }
        for label, filter_value in cases.items():
            with self.subTest(label=label):
                runner = VersionRunner()
                runner.filter = filter_value
                with self.assertRaises(reader.ReaderError):
                    self.read(runner)
                self.assertFalse(any(call[1] == "+record-list" for call in runner.calls))

    def test_missing_or_ambiguous_version_schema_never_exports(self):
        for change in ("missing", "duplicate name", "wrong type", "missing options"):
            with self.subTest(change=change):
                runner = VersionRunner()
                if change == "missing":
                    del runner.fields[1]
                elif change == "duplicate name":
                    runner.fields.append({"id": "fldOtherVersion", "name": "所属版本", "type": "select", "options": []})
                elif change == "wrong type":
                    runner.fields[1]["type"] = "text"
                else:
                    del runner.fields[1]["options"]
                with self.assertRaises(reader.ReaderError):
                    self.read(runner)
                self.assertFalse(any(call[1] == "+record-list" for call in runner.calls))

    def test_expanded_exports_require_filtered_scope_and_completeness(self):
        for scope, has_more in (("all_table_records", False), ("view_filtered_records", False), (None, True)):
            with self.subTest(scope=scope, has_more=has_more):
                runner = VersionRunner()
                runner.scope_override, runner.has_more = scope, has_more
                with self.assertRaises(reader.ReaderError):
                    self.read(runner)


class FakeHandler:
    def __init__(self, path, payload):
        self.path, self.payload = path, payload
        self.headers = {"Content-Type": "application/json"}
        self.status, self.result = None, None

    def token_allowed(self):
        return True

    def read_json(self):
        return self.payload

    def send_json(self, value, status=200):
        self.result, self.status = value, status

    def send_error_json(self, message, status=400):
        self.send_json({"ok": False, "error": message}, status)


class VersionSyncRouteTests(unittest.TestCase):
    def test_one_click_discovers_versions_preserves_binding_progress_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / "runtime"
            root = catalog.manager_root(runtime)
            root.mkdir(parents=True)
            (root / "settings.json").write_text('{"enabled": true}', encoding="utf-8")
            manager = catalog.Manager(root)
            runner = VersionRunner()
            initial = manager.connect_source("sample", reader.read_source(URL, runner), MAPPING, {})
            source_id = initial["sources"][0]["id"]
            requirement_id = initial["requirements"][0]["id"]
            bound = manager.bind(requirement_id, "sample", "b1d56789-1234-4123-8123-123456789abc")
            before = manager.set_progress(requirement_id, "sample", "implemented", note="等待真机",
                                          evidence="existing evidence", expected_revision=bound["revision"])
            original = before["requirements"][0]
            runner.records[0]["所属版本"] = ["1.19.0"]
            lookup = mock.Mock(side_effect=AssertionError("Sync must not read or edit execution tasks"))

            def update():
                handler = FakeHandler("/api/task-manager/source/update", {"projectId": "sample", "sourceId": source_id})
                with mock.patch.object(reader, "_run_cli", side_effect=runner):
                    adapter.handle(handler, runtime_base=runtime, method="POST", mode="hub", token="secret",
                                   projects=lambda: [{"id": "sample"}], task_lookup=lookup)
                self.assertEqual(handler.status, 200, handler.result)
                return handler.result

            after = update()
            self.assertEqual(after["updateSummary"]["added"], 3)
            self.assertEqual(after["updateSummary"]["updated"], 1)
            self.assertEqual({r["version"] for r in after["requirements"]}, {"1.19.0", "1.20.0", "2.1.0"})
            migrated = next(r for r in after["requirements"] if r["id"] == requirement_id)
            self.assertEqual(migrated["binding"], original["binding"])
            self.assertEqual(migrated["progress"], original["progress"])
            self.assertEqual(migrated["sourceId"], source_id)
            repeated = update()
            self.assertEqual(repeated["updateSummary"]["added"], 0)
            self.assertEqual(repeated["updateSummary"]["updated"], 0)
            self.assertEqual(len(repeated["requirements"]), 4)
            with sqlite3.connect(manager.database) as connection:
                keys = connection.execute("SELECT source_key FROM requirements").fetchall()
            self.assertEqual(set(keys), {("recExisting",), ("recNext",), ("recFuture",), ("recMajor",)})
            self.assertEqual(len(keys), len(set(keys)))
            lookup.assert_not_called()


class VersionSyncMultipleSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "manager"
        self.root.mkdir()
        (self.root / "settings.json").write_text('{"enabled": true}', encoding="utf-8")
        self.manager = catalog.Manager(self.root)

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def material(runner, *, auto=False):
        url = URL.replace("vew123", runner.view_id)
        return reader.read_source(url, runner, version_field="fldVersion" if auto else "")

    def setup_two_versions(self):
        first = VersionRunner()
        first_state = self.manager.connect_source("sample", self.material(first), MAPPING, {})
        first_id = first_state["sources"][0]["id"]
        requirement_id = first_state["requirements"][0]["id"]
        self.manager.bind(requirement_id, "sample", "b1d56789-1234-4123-8123-123456789abc")
        second = VersionRunner()
        second.view_id = "vew456"
        second.filter["conditions"][1][2] = ["1.19.0"]
        second_state = self.manager.connect_source("sample", self.material(second), MAPPING, {})
        second_id = next(source["id"] for source in second_state["sources"] if source["id"] != first_id)
        second_requirement = next(row for row in second_state["requirements"] if row["sourceId"] == second_id)
        before = self.manager.set_progress(second_requirement["id"], "sample", "partial", note="keep progress",
                                           expected_revision=second_state["revision"])
        return first, first_id, second, second_id, before

    def test_overlapping_auto_sources_fail_without_changing_data_or_bindings(self):
        first, first_id, second, second_id, before = self.setup_two_versions()
        with self.assertRaisesRegex(catalog.ManagerError, "重叠来源"):
            self.manager.refresh_source(first_id, self.material(first, auto=True), apply_changes=True)
        self.assertEqual(self.manager.state("sample"), before)

    def test_same_record_ids_in_another_project_or_physical_table_are_not_suppressed(self):
        runner = VersionRunner()
        original = self.material(runner)
        expanded = self.material(runner, auto=True)
        self.manager.connect_source("other", expanded, MAPPING, {})
        other_table = copy.deepcopy(expanded)
        other_table["source"]["tableId"] = "tblOther"
        other_table["source"]["url"] = other_table["source"]["url"].replace("tbl123", "tblOther")
        self.manager.connect_source("sample", other_table, MAPPING, {})
        connected = self.manager.connect_source("sample", original, MAPPING, {})
        source_id = next(source["id"] for source in connected["sources"] if source["tableId"] == "tbl123")
        after = self.manager.refresh_source(source_id, self.material(runner, auto=True), apply_changes=True)
        owned = [row for row in after["requirements"] if row["sourceId"] == source_id]
        self.assertEqual(len(owned), 4)
        self.assertEqual(len(after["requirements"]), 8)
        self.assertEqual(len(self.manager.state("other")["requirements"]), 4)


if __name__ == "__main__":
    unittest.main()
