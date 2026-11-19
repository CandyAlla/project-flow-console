from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock

import task_manager as catalog
import task_manager_http as adapter


def source(title="需求 A", timestamp="2026-10-28T01:00:00Z"):
    return {
        "source": {
            "kind": "bitable", "url": "https://example.feishu.cn/base/base?table=tbl1",
            "name": "版本需求", "baseToken": "base", "tableId": "tbl1", "viewId": "",
        },
        "fields": [{"key": "title", "name": "需求"}],
        "rows": [{"key": "rec1", "values": {"title": title}}],
        "complete": True, "fetchedAt": timestamp,
    }


class FakeHandler:
    def __init__(self, path, payload, authorized=True):
        self.path, self.payload, self.authorized = path, payload, authorized
        self.headers = {"Content-Type": "application/json"}
        self.reads = 0
        self.status = None
        self.result = None

    def token_allowed(self):
        return self.authorized

    def read_json(self):
        self.reads += 1
        return self.payload

    def send_json(self, value, status=200):
        self.result, self.status = value, status

    def send_error_json(self, message, status=400):
        self.send_json({"ok": False, "error": message}, status)


class TaskManagerProgressTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="task-manager-progress-test-")
        self.runtime = Path(self.temp.name) / "runtime"
        self.root = catalog.manager_root(self.runtime)
        self.root.mkdir(parents=True)
        (self.root / "settings.json").write_text('{"enabled":true}', encoding="utf-8")
        self.manager = catalog.Manager(self.root)
        self.initial = self.manager.connect_source("sample", source(), {"title": "title"}, {})
        self.requirement_id = self.initial["requirements"][0]["id"]
        self.lookup = mock.Mock(side_effect=AssertionError("Progress must not read or change execution tasks"))

    def tearDown(self):
        self.temp.cleanup()

    def state(self):
        return self.manager.state("sample")

    def set_progress(self, status="partial", **kwargs):
        kwargs.setdefault("expected_revision", self.state()["revision"])
        return self.manager.set_progress(self.requirement_id, "sample", status, **kwargs)

    def call(self, payload=None, *, authorized=True, path="/api/task-manager/progress"):
        handler = FakeHandler(path, payload, authorized)
        adapter.handle(
            handler, runtime_base=self.runtime, method="GET" if payload is None else "POST",
            mode="hub", token="secret", projects=lambda: [{"id": "sample"}, {"id": "other"}],
            task_lookup=self.lookup,
        )
        return handler

    def test_progress_roundtrip_preserves_source_and_task_files(self):
        task_path = self.runtime / "sample/tasks/task-one/task.json"
        task_path.parent.mkdir(parents=True)
        task_path.write_bytes(b'{"stage":"execute","sentinel":"unchanged"}')
        with sqlite3.connect(self.manager.database) as connection:
            before = connection.execute("SELECT data,fingerprint,updated_at FROM requirements").fetchall()
        self.assertIsNone(self.initial["requirements"][0]["progress"])
        state = self.set_progress("implemented", note=" 已实现，待设备验证 ", evidence="feature/1.18.0: example.cs:42")
        progress = state["requirements"][0]["progress"]
        self.assertEqual(progress["status"], "implemented")
        self.assertEqual(progress["note"], "已实现，待设备验证")
        self.assertEqual(progress["evidence"], "feature/1.18.0: example.cs:42")
        self.assertTrue(progress["updatedAt"].endswith("Z"))
        self.assertEqual(state["revision"], self.initial["revision"] + 1)
        self.assertEqual(catalog.Manager(self.root).state("sample"), state)
        with sqlite3.connect(self.manager.database) as connection:
            self.assertEqual(connection.execute("SELECT data,fingerprint,updated_at FROM requirements").fetchall(), before)
        self.assertEqual(task_path.read_bytes(), b'{"stage":"execute","sentinel":"unchanged"}')
        self.assertIsNone(state["requirements"][0]["binding"])

    def test_all_supported_statuses_and_note_evidence_limits(self):
        expected = {
            "not_started", "needs_confirmation", "in_progress", "partial", "implemented",
            "pending_merge", "merged", "merged_inactive", "partially_merged", "not_found",
            "verifying", "verification_failed", "completed",
            "blocked", "deferred", "cancelled", "needs_check",
        }
        self.assertEqual(catalog.PROGRESS_STATUSES, expected)
        for status in expected:
            with self.subTest(status=status):
                state = self.set_progress(status, note="字" * 4000, evidence="据" * 8000)
                self.assertEqual(state["requirements"][0]["progress"]["status"], status)

    def test_refresh_rebinding_and_clearing_preserve_independent_state(self):
        state = self.set_progress("pending_merge", note="等待合并", evidence="branch-a")
        progress = state["requirements"][0]["progress"]
        for task_id in ("task-one", "task-two", ""):
            state = self.manager.bind(self.requirement_id, "sample", task_id, state["revision"])
            self.assertEqual(state["requirements"][0]["progress"], progress)
        state = self.manager.refresh_source(
            state["sources"][0]["id"], source("需求 A 更新", "2026-10-28T02:00:00Z"),
            apply_changes=True,
        )
        self.assertEqual(state["requirements"][0]["title"], "需求 A 更新")
        self.assertEqual(state["requirements"][0]["progress"], progress)
        state = self.manager.bind(self.requirement_id, "sample", "task-two", state["revision"])
        state = self.set_progress("", expected_revision=state["revision"])
        self.assertIsNone(state["requirements"][0]["progress"])
        self.assertEqual(state["requirements"][0]["binding"]["taskId"], "task-two")
        with sqlite3.connect(self.manager.database) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM requirement_progress").fetchone()[0], 0)

    def test_legacy_database_gains_table_without_losing_requirements_or_binding(self):
        state = self.manager.bind(self.requirement_id, "sample", "existing", self.initial["revision"])
        with sqlite3.connect(self.manager.database) as connection:
            connection.execute("DROP TABLE requirement_progress")
        self.manager = catalog.Manager(self.root)
        self.assertEqual(self.state(), state)
        self.assertEqual(self.set_progress("needs_check")["requirements"][0]["progress"]["status"], "needs_check")

    def test_invalid_arguments_and_revision_never_mutate(self):
        baseline = self.set_progress()
        invalid = [
            {"status": "done"}, {"status": None}, {"status": []},
            {"note": "字" * 4001}, {"note": False}, {"note": "bad\x00note"},
            {"evidence": "据" * 8001}, {"evidence": []}, {"evidence": "\ud800"},
            {"expected_revision": None}, {"expected_revision": True},
            {"expected_revision": -1}, {"expected_revision": "2"},
        ]
        for arguments in invalid:
            with self.subTest(arguments={key: type(value).__name__ for key, value in arguments.items()}):
                with self.assertRaises(catalog.ManagerError) as caught:
                    self.set_progress(**arguments)
                self.assertEqual(caught.exception.status, 400)
                self.assertEqual(self.state(), baseline)

    def test_missing_foreign_requirement_and_stale_revision_are_rejected(self):
        baseline = self.set_progress()
        for requirement_id, project_id, revision, status in [
            ("missing", "sample", baseline["revision"], 404),
            (self.requirement_id, "other", 0, 404),
            (self.requirement_id, "sample", self.initial["revision"], 409),
        ]:
            with self.subTest(project=project_id, requirement=requirement_id):
                with self.assertRaises(catalog.ManagerError) as caught:
                    self.manager.set_progress(requirement_id, project_id, "completed", expected_revision=revision)
                self.assertEqual(caught.exception.status, status)
                self.assertEqual(self.state(), baseline)
                self.assertEqual(self.manager.state("other")["revision"], 0)

    def test_concurrent_writers_with_same_revision_have_one_winner(self):
        managers = [catalog.Manager(self.root), catalog.Manager(self.root)]
        barrier = threading.Barrier(2)

        def write(index):
            barrier.wait(timeout=5)
            try:
                managers[index].set_progress(
                    self.requirement_id, "sample", ["implemented", "blocked"][index],
                    expected_revision=self.initial["revision"],
                )
                return 200
            except catalog.ManagerError as error:
                return error.status

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(write, range(2))), [200, 409])
        self.assertEqual(self.state()["revision"], self.initial["revision"] + 1)

    def test_route_requires_token_valid_project_and_revision(self):
        body = {"projectId": "sample", "requirementId": self.requirement_id, "status": "merged", "revision": self.initial["revision"]}
        unauthorized = self.call(body, authorized=False)
        self.assertEqual(unauthorized.status, 403)
        self.assertEqual(unauthorized.reads, 0)
        for changed, expected_status in [
            ({"projectId": "unknown"}, 404), ({"projectId": "other", "revision": 0}, 404),
            ({"status": "bad"}, 400), ({"revision": None}, 400), ({"note": []}, 400),
        ]:
            with self.subTest(changed=changed):
                self.assertEqual(self.call({**body, **changed}).status, expected_status)
                self.assertEqual(self.state(), self.initial)
        for missing in ("revision", "status", "requirementId"):
            self.assertEqual(self.call({key: value for key, value in body.items() if key != missing}).status, 400)
        self.assertEqual(self.state(), self.initial)
        self.lookup.assert_not_called()

    def test_route_roundtrip_conflict_clear_and_capability(self):
        context = self.call(path="/api/task-manager/context", authorized=False)
        self.assertTrue(context.result["requirementProgress"])
        body = {"projectId": "sample", "requirementId": self.requirement_id, "status": "merged", "revision": self.initial["revision"], "note": "仅静态核实", "evidence": "abc123"}
        saved = self.call(body)
        self.assertEqual(saved.status, 200)
        self.assertEqual(saved.result["requirements"][0]["progress"]["status"], "merged")
        self.assertEqual(self.call(body).status, 409)
        cleared = self.call({**body, "status": "", "revision": saved.result["revision"]})
        self.assertEqual(cleared.status, 200)
        self.assertIsNone(cleared.result["requirements"][0]["progress"])
        self.lookup.assert_not_called()


if __name__ == "__main__":
    unittest.main()
