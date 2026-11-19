from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock

import task_manager as catalog


MAPPING = {
    "title": "title", "version": "version", "priority": "priority",
    "owner": "owner", "description": "description", "prdUrl": "prd",
}


def result(rows, *, table="tbl-one", timestamp="2026-10-20T01:00:00Z"):
    return {
        "source": {
            "kind": "bitable", "url": f"https://example.feishu.cn/base/base?table={table}",
            "name": "版本需求", "baseToken": "base", "tableId": table, "viewId": "",
        },
        "fields": [{"key": key, "name": key} for key in MAPPING.values()],
        "rows": [
            {
                "key": row.get("key", ""),
                "values": {
                    "title": row.get("title", "需求 A"), "version": row.get("version", "1.17.0"),
                    "priority": row.get("priority", "P1"), "owner": row.get("owner", "我"),
                    "description": row.get("description", "说明"), "prd": row.get("prd", ""),
                },
                "url": row.get("url", "https://example.feishu.cn/base/base"),
            }
            for row in rows
        ],
        "complete": True, "fetchedAt": timestamp,
    }


class TaskManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="personal-task-manager-test-")
        self.runtime = Path(self.temp.name) / "runtime"
        self.root = catalog.manager_root(self.runtime)
        self.root.mkdir(parents=True)
        (self.root / "settings.json").write_text('{"enabled":true}', encoding="utf-8")
        self.manager = catalog.Manager(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def connect(self, rows, project="pawdoku", **kwargs):
        return self.manager.connect_source(project, result(rows, **kwargs), MAPPING, {})

    def refresh(self, rows, **kwargs):
        source_id = self.manager.state("pawdoku")["sources"][0]["id"]
        return self.manager.refresh_source(source_id, result(rows, **kwargs))

    def assert_manager_error(self, status, operation):
        with self.assertRaises(catalog.ManagerError) as caught:
            operation()
        self.assertEqual(caught.exception.status, status)

    def test_import_has_no_filesystem_or_process_side_effects(self):
        spec = importlib.util.spec_from_file_location("fresh_manager", catalog.__file__)
        module = importlib.util.module_from_spec(spec)
        with mock.patch("pathlib.Path.mkdir") as mkdir, mock.patch("sqlite3.connect") as connect, \
                mock.patch("subprocess.Popen") as process:
            spec.loader.exec_module(module)
        mkdir.assert_not_called()
        connect.assert_not_called()
        process.assert_not_called()

    def test_default_disabled_and_bad_settings_never_create_data(self):
        root = Path(self.temp.name) / "disabled"
        self.assertFalse(catalog.enabled(root))
        self.assert_manager_error(403, lambda: catalog.Manager(root))
        self.assertFalse(root.exists())
        root.mkdir()
        for content in ("{", "[]", '{"enabled":"true"}', '{"enabled":1}', '{"enabled":false}'):
            with self.subTest(content=content):
                (root / "settings.json").write_text(content, encoding="utf-8")
                self.assertFalse(catalog.enabled(root))
                self.assert_manager_error(403, lambda: catalog.Manager(root))
                self.assertEqual({item.name for item in root.iterdir()}, {"settings.json"})

    def test_runtime_root_and_empty_project_state(self):
        self.assertEqual(self.root, self.runtime.resolve() / "_personal" / "task-manager")
        self.assertEqual(self.manager.state("pawdoku"), {
            "ok": True, "projectId": "pawdoku", "revision": 0,
            "sources": [], "requirements": [], "pendingChanges": [], "versionPrefs": {},
        })
        self.assert_manager_error(400, lambda: self.manager.state("../outside"))

    def test_initial_import_and_binding_are_persistent_and_task_files_untouched(self):
        task_path = self.runtime / "pawdoku" / "tasks" / "existing" / "task.json"
        task_path.parent.mkdir(parents=True)
        task_path.write_bytes(b'{"stage":"execute","sentinel":"unchanged"}')
        profile = Path(self.temp.name) / "profile.json"
        profile.write_bytes(b'{"id":"pawdoku","schemaVersion":1}')
        before = {path: path.read_bytes() for path in (task_path, profile)}
        state = self.connect([{"key": "rec1"}, {"key": "rec2", "title": "需求 B"}])
        self.assertEqual(len(state["requirements"]), 2)
        self.assertEqual(state["pendingChanges"], [])
        requirement = state["requirements"][0]
        state = self.manager.bind(requirement["id"], "pawdoku", "task-one", state["revision"])
        reopened = catalog.Manager(self.root).state("pawdoku")
        self.assertEqual(reopened, state)
        self.assertEqual(state["requirements"][0]["binding"], {"projectId": "pawdoku", "taskId": "task-one"})
        self.assertEqual(before, {path: path.read_bytes() for path in before})

    def test_mapping_owner_filter_and_default_version_are_applied_locally(self):
        state = self.manager.connect_source(
            "pawdoku", result([
                {"key": "1", "version": "", "owner": "我 / 张三"},
                {"key": "2", "owner": "李四"},
                {"key": "3", "title": " "},
            ]), MAPPING, {"ownerFilter": "我", "defaultVersion": "1.18.0"},
        )
        self.assertEqual(len(state["requirements"]), 1)
        self.assertEqual(state["requirements"][0]["version"], "1.18.0")
        self.assertEqual(state["sources"][0]["options"]["ownerFilter"], "我")

    def test_prd_markdown_uses_safe_actual_url(self):
        state = self.connect([
            {"key": "1", "prd": "[需求原文](https://example.feishu.cn/docx/abc)"},
            {"key": "2", "prd": "[有害链接](javascript:alert(1))"},
            {"key": "3", "prd": "https://user:password@example.com/private"},
            {"key": "4", "prd": "https://example.feishu.cn/docx/raw"},
        ])
        self.assertEqual(
            [item["prdUrl"] for item in state["requirements"]],
            ["https://example.feishu.cn/docx/abc", "", "", "https://example.feishu.cn/docx/raw"],
        )
        self.assertEqual(
            [item["prdTitle"] for item in state["requirements"]],
            ["需求原文", "", "", ""],
        )

    def test_prd_link_metadata_preserves_supplied_labels_without_inventing_names(self):
        self.assertEqual(
            catalog.prd_link_metadata("[排行榜 PRD](https://example.feishu.cn/docx/rank)"),
            {"prdUrl": "https://example.feishu.cn/docx/rank", "prdTitle": "排行榜 PRD"},
        )
        self.assertEqual(
            catalog.prd_link_metadata("排行榜（第二版） (https://example.feishu.cn/docx/rank)"),
            {"prdUrl": "https://example.feishu.cn/docx/rank", "prdTitle": "排行榜（第二版）"},
        )
        self.assertEqual(
            catalog.prd_link_metadata(r"[排行 \[新版\]](https://example.feishu.cn/docx/rank)"),
            {"prdUrl": "https://example.feishu.cn/docx/rank", "prdTitle": "排行 [新版]"},
        )
        for value in (
            "[危险标签](javascript:alert(1))",
            "文档 (https://user:secret@example.com/doc)",
            "[危险标签](data:text/html,evil)",
        ):
            with self.subTest(value=value):
                self.assertEqual(catalog.prd_link_metadata(value), {"prdUrl": "", "prdTitle": ""})
        state = self.connect([{"key": "1", "title": "这不是文档名称", "prd": "https://example.com/doc"}])
        self.assertEqual(state["requirements"][0]["prdTitle"], "")

    def test_prd_label_refresh_is_metadata_only_and_preserves_legacy_identity_and_binding(self):
        for key in ("record-id", ""):
            with self.subTest(key=key):
                table = "native" if key else "no-id"
                state = self.connect([{"key": key, "prd": "[旧文档名](https://example.com/doc)"}], table=table)
                source_id = state["sources"][-1]["id"]
                requirement = next(item for item in state["requirements"] if item["sourceId"] == source_id)
                requirement_id = requirement["id"]
                self.manager.bind(requirement_id, "pawdoku", f"task-{table}")
                # Model a database written before prdTitle was introduced:
                # its existing fingerprint and UUID must remain valid.
                with sqlite3.connect(self.manager.database) as connection:
                    payload, fingerprint = connection.execute(
                        "SELECT data,fingerprint FROM requirements WHERE id=?", (requirement_id,)
                    ).fetchone()
                    data = json.loads(payload)
                    data.pop("prdTitle")
                    connection.execute(
                        "UPDATE requirements SET data=? WHERE id=?", (json.dumps(data), requirement_id)
                    )
                old = next(item for item in self.manager.state("pawdoku")["requirements"] if item["id"] == requirement_id)
                self.assertEqual(old["prdTitle"], "")
                state = self.manager.refresh_source(
                    source_id, result([{"key": key, "prd": "[真实新文档名](https://example.com/doc)"}], table=table)
                )
                refreshed = next(item for item in state["requirements"] if item["id"] == requirement_id)
                self.assertEqual(refreshed["prdTitle"], "真实新文档名")
                self.assertEqual(refreshed["binding"]["taskId"], f"task-{table}")
                self.assertEqual(refreshed["sourceState"], "current")
                self.assertEqual(state["pendingChanges"], [])
                with sqlite3.connect(self.manager.database) as connection:
                    self.assertEqual(connection.execute(
                        "SELECT fingerprint FROM requirements WHERE id=?", (requirement_id,)
                    ).fetchone()[0], fingerprint)

    def test_pending_change_keeps_latest_prd_label_without_changing_pending_identity(self):
        self.connect([{"key": "1", "prd": "[原文档](https://example.com/doc)"}])
        state = self.refresh([{"key": "1", "title": "需求改名", "prd": "[新文档](https://example.com/doc)"}])
        change_id = state["pendingChanges"][0]["id"]
        state = self.refresh([{"key": "1", "title": "需求改名", "prd": "[文档显示名更新](https://example.com/doc)"}])
        self.assertEqual(state["pendingChanges"][0]["id"], change_id)
        self.assertEqual(state["pendingChanges"][0]["incoming"]["prdTitle"], "文档显示名更新")
        state = self.manager.resolve_change(change_id, "update")
        self.assertEqual(state["requirements"][0]["prdTitle"], "文档显示名更新")

    def test_same_native_key_and_content_preserve_binding_after_sorting(self):
        state = self.connect([{"key": "1"}, {"key": "2", "title": "需求 B"}])
        original_id = state["requirements"][0]["id"]
        self.manager.bind(original_id, "pawdoku", "task-one")
        state = self.refresh([{"key": "2", "title": "需求 B"}, {"key": "1"}])
        self.assertEqual(len(state["requirements"]), 2)
        self.assertEqual(state["pendingChanges"], [])
        self.assertEqual(state["requirements"][0]["id"], original_id)
        self.assertEqual(state["requirements"][0]["binding"]["taskId"], "task-one")

    def test_native_key_changed_waits_for_confirmation_and_never_overwrites_binding(self):
        state = self.connect([{"key": "1"}])
        requirement_id = state["requirements"][0]["id"]
        self.manager.bind(requirement_id, "pawdoku", "task-one")
        state = self.refresh([{"key": "1", "title": "需求已改名", "version": "1.18.0"}])
        self.assertEqual(state["requirements"][0]["title"], "需求 A")
        self.assertEqual(state["requirements"][0]["sourceState"], "changed")
        change = state["pendingChanges"][0]
        self.assertEqual(change["kind"], "changed")
        self.assertEqual(change["requirementId"], requirement_id)
        state = self.manager.resolve_change(change["id"], "update", expected_revision=state["revision"])
        self.assertEqual(state["requirements"][0]["title"], "需求已改名")
        self.assertEqual(state["requirements"][0]["version"], "1.18.0")
        self.assertEqual(state["requirements"][0]["binding"]["taskId"], "task-one")
        self.assertEqual(state["pendingChanges"], [])
        self.assertEqual(self.refresh([{"key": "1", "title": "需求已改名", "version": "1.18.0"}])["pendingChanges"], [])

    def test_missing_source_preserves_requirement_and_binding(self):
        state = self.connect([{"key": "1"}])
        self.manager.bind(state["requirements"][0]["id"], "pawdoku", "task-one")
        state = self.refresh([])
        self.assertEqual(len(state["requirements"]), 1)
        self.assertEqual(state["requirements"][0]["sourceState"], "missing")
        self.assertEqual(state["requirements"][0]["binding"]["taskId"], "task-one")
        missing = state["pendingChanges"][0]
        self.assertEqual(missing["kind"], "missing")
        self.assertIsNone(missing["incoming"])
        self.assert_manager_error(400, lambda: self.manager.resolve_change(missing["id"], "update"))
        self.manager.resolve_change(missing["id"], "ignore")
        self.assertEqual(self.refresh([])["pendingChanges"], [])
        self.assertEqual(self.refresh([{"key": "1"}])["requirements"][0]["sourceState"], "current")

    def test_no_id_unique_exact_content_can_follow_sorting_but_not_renaming(self):
        state = self.connect([{"title": "A"}, {"title": "B"}])
        a_id = state["requirements"][0]["id"]
        self.manager.bind(a_id, "pawdoku", "task-one")
        state = self.refresh([{"title": "B"}, {"title": "A"}])
        self.assertEqual(state["pendingChanges"], [])
        state = self.refresh([{"title": "B"}, {"title": "A 已修改"}])
        incoming = next(change for change in state["pendingChanges"] if change["incoming"])
        self.assertEqual(incoming["kind"], "ambiguous")
        self.assertEqual(incoming["candidates"], [{"id": a_id, "title": "A"}])
        state = self.manager.resolve_change(incoming["id"], "update", a_id)
        self.assertEqual(len(state["requirements"]), 2)
        self.assertEqual(state["requirements"][0]["title"], "A 已修改")
        self.assertEqual(state["requirements"][0]["binding"]["taskId"], "task-one")
        self.assertEqual(state["pendingChanges"], [])
        self.assertEqual(self.refresh([{"title": "B"}, {"title": "A 已修改"}])["pendingChanges"], [])

    def test_duplicate_no_id_rows_require_explicit_matching_and_repeat_stably(self):
        state = self.connect([{"title": "A"}, {"title": "A"}])
        first, second = [item["id"] for item in state["requirements"]]
        state = self.refresh([{"title": "A"}, {"title": "A"}])
        changes = [item for item in state["pendingChanges"] if item["incoming"]]
        self.assertEqual(len(changes), 2)
        self.assertTrue(all(item["kind"] == "ambiguous" for item in changes))
        self.assertEqual(
            [item["id"] for item in self.refresh([{"title": "A"}, {"title": "A"}])["pendingChanges"]],
            [item["id"] for item in state["pendingChanges"]],
        )
        self.manager.resolve_change(changes[0]["id"], "update", first)
        self.assert_manager_error(400, lambda: self.manager.resolve_change(changes[1]["id"], "update", first))
        self.manager.resolve_change(changes[1]["id"], "update", second)
        self.assertEqual(self.refresh([{"title": "A"}, {"title": "A"}])["pendingChanges"], [])
        # A changed duplicate count invalidates the acknowledgment: no guessing
        # which of the formerly identical, possibly differently bound rows left.
        state = self.refresh([{"title": "A"}])
        self.assertTrue(any(change["kind"] == "ambiguous" for change in state["pendingChanges"]))

    def test_new_rows_are_candidates_until_explicit_import(self):
        self.connect([{"key": "1"}])
        state = self.refresh([{"key": "1"}, {"key": "2", "title": "B"}])
        self.assertEqual(len(state["requirements"]), 1)
        change = state["pendingChanges"][0]
        self.assertEqual(change["kind"], "new")
        state = self.manager.resolve_change(change["id"], "new")
        self.assertEqual(len(state["requirements"]), 2)
        self.assertIsNone(state["requirements"][1]["binding"])
        self.assertEqual(self.refresh([{"key": "1"}, {"key": "2", "title": "B"}])["pendingChanges"], [])

    def test_one_click_updates_release_preserving_history_bindings_and_version_preferences(self):
        state = self.connect([{"key": str(index), "title": f"旧需求 {index}"} for index in range(11)])
        originals = state["requirements"]
        source_id = state["sources"][0]["id"]
        for index, item in enumerate(originals):
            self.manager.bind(item["id"], "pawdoku", f"task-{index}")
        self.manager.set_version("pawdoku", "1.17.0", "current")
        other = self.connect([{"key": "0"}], project="arrows")
        material = result([
            {"key": "0", "title": "旧需求 0", "version": "1.18.0"},
            *[{"key": f"new-{index}", "title": f"新需求 {index}", "version": "1.18.0"} for index in range(14)],
        ], timestamp="2026-10-20T02:00:00Z")

        state = self.manager.refresh_source(source_id, material, apply_changes=True)

        self.assertEqual(state["updateSummary"], {
            "added": 14, "updated": 1, "retained": 10, "pending": 0, "versions": ["1.18.0"],
        })
        self.assertEqual(state["pendingChanges"], [])
        self.assertEqual(len(state["requirements"]), 25)
        self.assertEqual(sum(item["version"] == "1.18.0" for item in state["requirements"]), 15)
        by_id = {item["id"]: item for item in state["requirements"]}
        for index, original in enumerate(originals):
            retained = by_id[original["id"]]
            self.assertEqual(retained["binding"]["taskId"], f"task-{index}")
            self.assertEqual(retained["version"], "1.17.0" if index else "1.18.0")
        self.assertTrue(all(item["binding"] is None for item in state["requirements"][11:]))
        self.assertEqual(state["versionPrefs"], {"1.17.0": "current"})
        self.assertEqual(self.manager.state("arrows"), other)

        again = self.manager.refresh_source(source_id, material, apply_changes=True)
        self.assertEqual(again["updateSummary"], {
            "added": 0, "updated": 0, "retained": 0, "pending": 0, "versions": ["1.18.0"],
        })
        self.assertEqual(again["requirements"], state["requirements"])

    def test_one_click_leaves_ambiguous_identity_for_manual_matching(self):
        state = self.connect([{"title": "原需求"}])
        source_id = state["sources"][0]["id"]
        requirement_id = state["requirements"][0]["id"]
        self.manager.bind(requirement_id, "pawdoku", "original-task")
        state = self.manager.refresh_source(
            source_id, result([{"title": "改名需求", "version": "1.18.0"}]), apply_changes=True,
        )
        self.assertEqual(state["updateSummary"], {
            "added": 0, "updated": 0, "retained": 1, "pending": 1, "versions": ["1.18.0"],
        })
        self.assertEqual(state["requirements"][0]["title"], "原需求")
        self.assertEqual(state["requirements"][0]["binding"]["taskId"], "original-task")
        change = state["pendingChanges"][0]
        self.assertEqual(change["kind"], "ambiguous")
        self.assertEqual(change["candidates"], [{"id": requirement_id, "title": "原需求"}])
        resolved = self.manager.resolve_change(change["id"], "update", requirement_id)
        self.assertEqual(resolved["requirements"][0]["binding"]["taskId"], "original-task")
        self.assertEqual(resolved["requirements"][0]["version"], "1.18.0")
        self.assertEqual(resolved["pendingChanges"], [])

    def test_one_click_does_not_import_new_rows_without_stable_keys(self):
        state = self.connect([])
        state = self.manager.refresh_source(state["sources"][0]["id"], result([
            {"title": "无标识需求", "version": ""},
            {"key": "stable", "title": "稳定标识需求", "version": "1.18.0"},
        ]), apply_changes=True)
        self.assertEqual(state["updateSummary"], {
            "added": 1, "updated": 0, "retained": 0, "pending": 1, "versions": ["1.18.0"],
        })
        self.assertEqual([item["title"] for item in state["requirements"]], ["稳定标识需求"])
        self.assertEqual(state["pendingChanges"][0]["kind"], "new")

    def test_one_click_does_not_replay_ignored_changes(self):
        state = self.connect([{"key": "changed"}, {"key": "missing"}])
        source_id = state["sources"][0]["id"]
        incoming = [{"key": "changed", "version": "1.18.0"}, {"key": "new", "version": "1.18.0"}]
        state = self.manager.refresh_source(source_id, result(incoming))
        for change in state["pendingChanges"]:
            self.manager.resolve_change(change["id"], "ignore")
        before = self.manager.state("pawdoku")

        state = self.manager.refresh_source(source_id, result(incoming), apply_changes=True)

        self.assertEqual(state["updateSummary"], {
            "added": 0, "updated": 0, "retained": 0, "pending": 0, "versions": ["1.18.0"],
        })
        self.assertEqual(state["requirements"], before["requirements"])
        incoming[0]["description"] = "随后再次修改"
        changed = self.manager.refresh_source(source_id, result(incoming), apply_changes=True)
        self.assertEqual(changed["updateSummary"]["updated"], 1)
        self.assertEqual(changed["updateSummary"]["added"], 0)

    def test_one_click_never_matches_a_recreated_record_by_title(self):
        state = self.connect([{"key": "old", "title": "相同标题"}])
        source_id = state["sources"][0]["id"]
        old_id = state["requirements"][0]["id"]
        self.manager.bind(old_id, "pawdoku", "old-task")
        state = self.manager.refresh_source(
            source_id, result([{"key": "new", "title": "相同标题"}]), apply_changes=True,
        )
        self.assertEqual(state["updateSummary"]["added"], 1)
        self.assertEqual(state["updateSummary"]["retained"], 1)
        self.assertEqual(state["requirements"][0]["id"], old_id)
        self.assertEqual(state["requirements"][0]["binding"]["taskId"], "old-task")
        self.assertIsNone(state["requirements"][1]["binding"])

    def test_one_click_failure_rolls_back_snapshot_changes_bindings_and_revision(self):
        state = self.connect([{"key": "original"}])
        source_id = state["sources"][0]["id"]
        before = self.manager.bind(state["requirements"][0]["id"], "pawdoku", "task-one")
        with self.manager._connection() as connection:
            snapshot = connection.execute("SELECT snapshot FROM sources WHERE id=?", (source_id,)).fetchone()[0]
        real_resolve = self.manager._resolve_change
        applied = []

        def fail_after_write(*args):
            real_resolve(*args)
            applied.append(args[2])
            if len(applied) == 2:
                raise RuntimeError("synthetic failure after partial application")

        with mock.patch.object(self.manager, "_resolve_change", side_effect=fail_after_write):
            with self.assertRaises(RuntimeError):
                self.manager.refresh_source(source_id, result([
                    {"key": "original", "version": "1.18.0"}, {"key": "new", "version": "1.18.0"},
                ], timestamp="2026-10-20T02:00:00Z"), apply_changes=True)
        self.assertEqual(applied, ["update", "new"])
        self.assertEqual(self.manager.state("pawdoku"), before)
        with self.manager._connection() as connection:
            self.assertEqual(connection.execute(
                "SELECT snapshot FROM sources WHERE id=?", (source_id,)
            ).fetchone()[0], snapshot)

    def test_one_click_rejects_settings_changed_during_prepare(self):
        state = self.connect([{"key": "original"}])
        source_id = state["sources"][0]["id"]
        real_prepare = catalog._prepare
        concurrent = []

        def prepare_then_change(*args):
            prepared = real_prepare(*args)
            with mock.patch.object(catalog, "_prepare", real_prepare):
                concurrent.append(self.manager.connect_source(
                    "pawdoku", result([{"key": "original"}]), MAPPING, {"defaultVersion": "1.19.0"},
                ))
            return prepared

        with mock.patch.object(catalog, "_prepare", side_effect=prepare_then_change):
            self.assert_manager_error(409, lambda: self.manager.refresh_source(
                source_id, result([{"key": "original", "version": "1.18.0"}]), apply_changes=True,
            ))
        self.assertEqual(self.manager.state("pawdoku"), concurrent[0])

    def test_ignore_is_idempotent_and_a_new_content_change_prompts_again(self):
        self.connect([{"key": "1"}])
        state = self.refresh([{"key": "1", "title": "B"}])
        self.manager.resolve_change(state["pendingChanges"][0]["id"], "ignore")
        state = self.refresh([{"key": "1", "title": "B"}])
        self.assertEqual(state["pendingChanges"], [])
        self.assertEqual(state["requirements"][0]["title"], "需求 A")
        self.assertEqual(state["requirements"][0]["sourceState"], "ignored")
        self.assertEqual(len(self.refresh([{"key": "1", "title": "C"}])["pendingChanges"]), 1)

    def test_explicit_new_for_changed_record_preserves_old_binding_as_history(self):
        state = self.connect([{"key": "1"}])
        old_id = state["requirements"][0]["id"]
        self.manager.bind(old_id, "pawdoku", "old-task")
        state = self.refresh([{"key": "1", "title": "全新需求"}])
        state = self.manager.resolve_change(state["pendingChanges"][0]["id"], "new")
        self.assertEqual(len(state["requirements"]), 2)
        self.assertEqual(state["requirements"][0]["binding"]["taskId"], "old-task")
        self.assertIsNone(state["requirements"][1]["binding"])
        state = self.refresh([{"key": "1", "title": "全新需求"}])
        self.assertEqual(state["pendingChanges"], [])
        self.assertEqual(state["requirements"][0]["id"], old_id)

    def test_recreated_native_record_can_be_manually_attached_to_missing_need(self):
        state = self.connect([{"key": "old-key"}])
        requirement_id = state["requirements"][0]["id"]
        self.manager.bind(requirement_id, "pawdoku", "task-one")
        state = self.refresh([{"key": "new-key", "title": "重新建立的原需求"}])
        incoming = next(change for change in state["pendingChanges"] if change["incoming"])
        state = self.manager.resolve_change(incoming["id"], "update", requirement_id)
        self.assertEqual(state["pendingChanges"], [])
        self.assertEqual(state["requirements"][0]["binding"]["taskId"], "task-one")
        self.assertEqual(len(self.refresh([{"key": "new-key", "title": "重新建立的原需求"}])["requirements"]), 1)

    def test_duplicate_connect_is_refresh_and_native_keys_are_project_isolated(self):
        first = self.connect([{"key": "same-record"}])
        again = self.connect([{"key": "same-record"}])
        self.assertEqual(first["sources"][0]["id"], again["sources"][0]["id"])
        self.assertEqual(first["requirements"][0]["id"], again["requirements"][0]["id"])
        other = self.connect([{"key": "same-record"}], project="arrows")
        self.assertNotEqual(first["requirements"][0]["id"], other["requirements"][0]["id"])
        self.manager.bind(first["requirements"][0]["id"], "pawdoku", "same-task")
        self.manager.bind(other["requirements"][0]["id"], "arrows", "same-task")
        self.assert_manager_error(400, lambda: self.manager.bind(first["requirements"][0]["id"], "arrows", "other"))

    def test_revisions_reject_stale_edits_and_duplicate_task_binding(self):
        state = self.connect([{"key": "1"}, {"key": "2", "title": "B"}])
        first, second = [item["id"] for item in state["requirements"]]
        self.manager.bind(first, "pawdoku", "task-one", state["revision"])
        self.assert_manager_error(409, lambda: self.manager.bind(second, "pawdoku", "task-two", state["revision"]))
        self.assert_manager_error(409, lambda: self.manager.bind(second, "pawdoku", "task-one"))
        self.manager.bind(first, "pawdoku", "")
        state = self.manager.bind(second, "pawdoku", "task-one")
        self.assertIsNone(state["requirements"][0]["binding"])
        self.assertEqual(state["requirements"][1]["binding"]["taskId"], "task-one")
        self.assert_manager_error(400, lambda: self.manager.bind(first, "pawdoku", "other", True))

    def test_partial_or_invalid_read_preserves_entire_previous_state(self):
        state = self.connect([{"key": "1"}])
        source_id = state["sources"][0]["id"]
        bad_inputs = []
        partial = result([])
        partial["complete"] = False
        bad_inputs.append(partial)
        bad_inputs.append(result([{"key": "duplicate"}, {"key": "duplicate"}]))
        missing_field = result([{"key": "1"}])
        missing_field["fields"] = missing_field["fields"][1:]
        bad_inputs.append(missing_field)
        bad_inputs.append(result([{"key": "1"}], table="other-table"))
        wrong_value = result([{"key": "1"}])
        wrong_value["rows"][0]["values"]["title"] = {"unexpected": True}
        bad_inputs.append(wrong_value)
        for value in bad_inputs:
            for apply_changes in (False, True):
                with self.subTest(value=value, apply_changes=apply_changes):
                    self.assert_manager_error(400, lambda: self.manager.refresh_source(
                        source_id, value, apply_changes=apply_changes,
                    ))
                    self.assertEqual(self.manager.state("pawdoku"), state)

    def test_bind_during_refresh_keeps_binding_with_two_manager_instances(self):
        state = self.connect([{"key": "1"}])
        requirement_id = state["requirements"][0]["id"]
        source_id = state["sources"][0]["id"]
        second = catalog.Manager(self.root)
        barrier = threading.Barrier(2)

        def binding():
            barrier.wait(timeout=5)
            second.bind(requirement_id, "pawdoku", "task-one")

        def refresh():
            barrier.wait(timeout=5)
            self.manager.refresh_source(source_id, result([{"key": "1", "title": "已修改"}]))

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(binding), pool.submit(refresh)]
            for job in jobs:
                job.result(timeout=10)
        state = self.manager.state("pawdoku")
        self.assertEqual(state["requirements"][0]["binding"]["taskId"], "task-one")
        self.assertEqual(state["requirements"][0]["title"], "需求 A")
        self.assertEqual(state["pendingChanges"][0]["incoming"]["title"], "已修改")

    def test_older_read_cannot_overwrite_newer_source_snapshot(self):
        self.connect([{"key": "1"}])
        state = self.refresh([{"key": "1", "title": "新内容"}], timestamp="2026-10-20T01:01:00Z")
        self.assert_manager_error(
            409, lambda: self.refresh([{"key": "1", "title": "过时内容"}], timestamp="2026-10-20T01:00:30Z")
        )
        self.assertEqual(self.manager.state("pawdoku"), state)
        self.assert_manager_error(409, lambda: self.manager.refresh_source(
            state["sources"][0]["id"],
            result([{"key": "1", "title": "过时内容"}], timestamp="2026-10-20T01:00:30Z"),
            apply_changes=True,
        ))
        self.assertEqual(self.manager.state("pawdoku"), state)

    def test_revision_conflict_rolls_back_without_bumping_state(self):
        state = self.connect([{"key": "1"}])
        requirement_id = state["requirements"][0]["id"]
        self.assert_manager_error(409, lambda: self.manager.bind(requirement_id, "pawdoku", "task-one", 0))
        self.assertEqual(self.manager.state("pawdoku"), state)

    def test_version_preferences_are_local_and_only_one_current(self):
        self.connect([{"key": "1"}])
        self.manager.set_version("pawdoku", "1.17.0", "current")
        state = self.manager.set_version("pawdoku", "1.18.0", "current")
        self.assertEqual(state["versionPrefs"], {"1.17.0": "planned", "1.18.0": "current"})
        self.manager.set_version("pawdoku", "1.17.0", "archived")
        self.assertEqual(self.manager.state("arrows")["versionPrefs"], {})
        self.assertEqual(self.manager.state("pawdoku")["requirements"][0]["version"], "1.17.0")
        self.assert_manager_error(400, lambda: self.manager.set_version("pawdoku", "1.17.0", "published"))

    def test_failed_confirmation_is_atomic_and_does_not_change_other_source(self):
        first = self.connect([{"key": "1"}])
        second = self.connect([{"key": "2", "title": "other"}], table="tbl-two")
        other_id = second["requirements"][1]["id"]
        source_id = first["sources"][0]["id"]
        changed = self.manager.refresh_source(source_id, result([{"key": "1", "title": "changed"}]))
        change = changed["pendingChanges"][0]
        self.assert_manager_error(400, lambda: self.manager.resolve_change(change["id"], "update", other_id))
        self.assertEqual(self.manager.state("pawdoku"), changed)

    def test_no_remote_or_workflow_state_access_is_needed(self):
        with mock.patch("subprocess.Popen", side_effect=AssertionError("remote process forbidden")):
            state = self.connect([{"key": "1"}])
            self.manager.bind(state["requirements"][0]["id"], "pawdoku", "task-one")
            self.refresh([{"key": "1", "title": "changed"}])
        allowed = {"settings.json", "manager.sqlite3"}
        self.assertEqual({path.name for path in self.root.iterdir()}, allowed)

    def test_malformed_public_arguments_are_client_errors_without_mutation(self):
        state = self.connect([{"key": "1"}])
        for action in (
            lambda: self.manager.get_source([]),
            lambda: self.manager.bind([], "pawdoku", "task-one"),
            lambda: self.manager.resolve_change("change", [], ""),
            lambda: self.manager.resolve_change("change", "update", {}),
            lambda: self.manager.set_version("pawdoku", "1.17.0", []),
        ):
            self.assert_manager_error(400, action)
            self.assertEqual(self.manager.state("pawdoku"), state)


if __name__ == "__main__":
    unittest.main()
