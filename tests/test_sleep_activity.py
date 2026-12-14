from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from director_store import DirectorStore
from sleep_activity import RuntimeActivity, director_requires_awake, task_requires_awake
from task_manager import Manager, manager_root
from test_task_manager import MAPPING, result


class SleepTaskActivityTests(unittest.TestCase):
    def test_execution_queue_and_all_workflow_waits_hold_awake(self):
        for state in ("running", "queued"):
            self.assertTrue(task_requires_awake({}, state))
        for stage in ("discuss", "plan", "worktree", "execute", "verify", "commit", "bugfix"):
            with self.subTest(stage=stage):
                self.assertTrue(task_requires_awake({"stage": stage, "jobState": "idle"}))
        for section in ("sourceRead", "discussion", "plan", "worktree", "execution"):
            self.assertTrue(task_requires_awake({section: {"status": "error"}}))
        self.assertTrue(task_requires_awake({"execution": {"completionBlockers": ["missing input"]}}))

    def test_completed_and_archived_tasks_release_despite_historical_blockers(self):
        for close in ({"archivedAt": "2026-12-10"}, {"manualCompletion": {"at": "2026-12-10"}}):
            self.assertFalse(task_requires_awake({"stage": "execute", "execution": {"status": "blocked"}, **close}))
        self.assertFalse(task_requires_awake({"stage": "knowledge", "git": {"committed": True},
                                             "verification": {"approved": True}}))
        self.assertTrue(task_requires_awake({"stage": "verify", "git": {"committed": True},
                                            "verification": {"approved": False}}))

    def test_empty_drafts_do_not_keep_awake(self):
        for task in ({}, {"stage": "input"}, {"stage": "", "execution": {"status": "idle"}}):
            self.assertFalse(task_requires_awake(task))
        self.assertTrue(task_requires_awake({"stage": "input", "activeJob": "discussion"}))


class RuntimeSleepActivityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.runtime = Path(temporary.name) / "runtime"
        self.probe = RuntimeActivity(self.runtime)

    def write(self, relative, value):
        path = self.runtime / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def analysis(self, name, *, status, created="2026-12-10T01:00:00Z", project="pawdoku", version="2.4.0"):
        return self.write(f"_personal/task-manager/analysis/{name}.json", {
            "projectId": project, "version": version, "status": status, "createdAt": created})

    def test_empty_runtime_is_read_only_and_does_not_create_directories(self):
        self.assertFalse(self.probe.required())
        self.assertFalse(self.runtime.exists())

    def test_all_tasks_must_finish_and_project_scope_is_respected(self):
        self.write("a/tasks/one/task.json", {"stage": "execute", "execution": {"status": "blocked"}})
        self.write("b/tasks/two/task.json", {"stage": "execute", "activeJob": "execution"})
        self.assertTrue(self.probe.required())
        self.write("a/tasks/one/task.json", {"archivedAt": "2026-12-10", "stage": "execute"})
        self.assertFalse(RuntimeActivity(self.runtime, "a").required())
        self.assertTrue(self.probe.required())
        self.write("b/tasks/two/task.json", {"manualCompletion": {"at": "2026-12-10"}})
        self.assertFalse(self.probe.required())

    def test_cache_avoids_reparsing_and_refreshes_replaced_or_deleted_tasks(self):
        path = self.write("a/tasks/one/task.json", {"stage": "execute"})
        self.assertTrue(self.probe.required())
        with mock.patch("sleep_activity.json.load", side_effect=AssertionError("cache missed")):
            self.assertTrue(self.probe.required())
        replacement = path.with_suffix(".tmp")
        replacement.write_text('{"stage":"input"}', encoding="utf-8")
        replacement.replace(path)
        self.assertFalse(self.probe.required())
        path.unlink()
        self.assertFalse(self.probe.required())
        self.assertEqual(self.probe._cache, {})

    def test_bad_task_data_does_not_masquerade_as_idle(self):
        path = self.write("a/tasks/one/task.json", {"stage": "execute"})
        self.assertTrue(self.probe.required())
        path.write_text("{", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.probe.required()

    def test_latest_analysis_replaces_historical_failure_but_not_other_versions(self):
        self.analysis("old", status="error")
        self.assertFalse(self.probe.required())
        self.analysis("new", status="completed", created="2026-12-10T02:00:00Z")
        self.assertFalse(self.probe.required())
        waiting = self.analysis("other", status="waiting_materials", version="2.5.0")
        self.assertTrue(self.probe.required())
        waiting.unlink()
        self.assertFalse(self.probe.required())
        self.assertFalse(RuntimeActivity(self.runtime, "other-project").required())

    def test_all_active_or_blocked_analysis_states_and_cancellation(self):
        for status in ("queued", "reading", "analyzing", "waiting_materials"):
            self.analysis("run", status=status)
            self.assertTrue(self.probe.required(), status)
        for status in ("cancelled", "partial", "completed", "error"):
            # Partial is a finished report with limitations, not a waiting job.
            self.analysis("run", status=status)
            self.assertFalse(self.probe.required(), status)

    def test_corrupt_history_cannot_mask_known_running_or_blocked_work(self):
        bad = self.write("a/tasks/bad/task.json", {})
        bad.write_text("{", encoding="utf-8")
        self.analysis("bad", status="error").write_text("{", encoding="utf-8")
        running = self.write("b/tasks/live/task.json", {"activeJob": "execution"})
        self.assertTrue(self.probe.required())
        running.unlink()
        with self.assertRaises(ValueError):
            self.probe.required()
        root, manager, store, requirement = self.setup_director()
        store.select("pawdoku", "1.17.0", requirement, True)
        self.assertTrue(self.probe.required())

    def test_analysis_uses_progress_header_without_loading_report_body(self):
        path = self.analysis("run", status="analyzing")
        header = {"runId": "run", "projectId": "pawdoku", "version": "2.4.0",
                  "status": "analyzing", "createdAt": "2026-12-10T01:00:00Z"}
        path.write_text(json.dumps(header)[:-1] + '\n, "report": "large report"}', encoding="utf-8")
        with mock.patch("task_manager_analysis.json.load", side_effect=AssertionError("full report parsed")):
            self.assertTrue(self.probe.required())

    def setup_director(self):
        root = manager_root(self.runtime)
        root.mkdir(parents=True, exist_ok=True)
        (root / "settings.json").write_text('{"enabled":true}', encoding="utf-8")
        manager = Manager(root)
        catalog = manager.connect_source("pawdoku", result([{"key": "one", "title": "Required change"}]), MAPPING, {})
        store = DirectorStore(root)
        requirement = catalog["requirements"][0]["id"]
        store.configure("pawdoku", "1.17.0", enabled=True)
        return root, manager, store, requirement

    def test_director_unbound_blocker_holds_only_when_enabled_and_selected(self):
        root, manager, store, requirement = self.setup_director()
        self.assertFalse(self.probe.required())
        store.select("pawdoku", "1.17.0", requirement, True)
        lease = store.claim("pawdoku", "1.17.0", requirement)
        store.finish("pawdoku", "1.17.0", requirement, lease["token"], "blocked", "missing PRD")
        self.assertTrue(self.probe.required())
        self.assertFalse(RuntimeActivity(self.runtime, "another-project").required())
        database = root / "manager.sqlite3"
        before = database.read_bytes()
        with mock.patch("sleep_activity.director_store.DirectorStore.__init__", side_effect=AssertionError("mutating store")):
            self.assertTrue(director_requires_awake(root))
        self.assertEqual(database.read_bytes(), before)
        store.configure("pawdoku", "1.17.0", enabled=False)
        self.assertFalse(self.probe.required())
        store.configure("pawdoku", "1.17.0", enabled=True)
        store.select("pawdoku", "1.17.0", requirement, False)
        self.assertFalse(self.probe.required())

    def test_director_completed_or_archived_entries_release(self):
        root, manager, store, requirement = self.setup_director()
        store.select("pawdoku", "1.17.0", requirement, True)
        for status in ("completed", "archived_unverified"):
            with manager._connection() as db:
                db.execute("UPDATE director_entries SET status=? WHERE requirement_id=?", (status, requirement))
            self.assertFalse(self.probe.required(), status)


if __name__ == "__main__":
    unittest.main()
