"""Exercise release backups against disposable local data only."""
from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts import delivery_snapshot as snapshot
from task_manager import Manager, manager_root
from test_task_manager import MAPPING, result


class SnapshotRehearsal(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base = Path(td.name).resolve()
        self.live, self.config, self.app, self.saved, self.restored = [
            self.base / part for part in ("sample", "profiles", "prior-application", "saved", "restored")]
        for root in [self.live, self.config, self.app]:
            root.mkdir()
        (self.config / "profile.json").write_text('{"id":"one","dummy":"do-not-print-me"}')
        entry = self.app / "start.command"
        entry.write_text("# This must never be launched")
        entry.chmod(0o700)
        definitions = {
            "running": {"stage":"execute","activeJob":"execution","commitOperation":{"state":"unknown"},
                        "execution":{"status":"running","receipt":"created"}},
            "pending": {"stage":"plan","plan":{"approved":False},"commitAuthorization":{"granted":False}},
            "failed": {"stage":"verify","verification":{"approved":False},"acceptancePlatforms":["ios","android"],
                       "deviceAcceptance":{"status":"failed","runs":[{"platform":"ios","status":"failed"}]}},
            "approved": {"stage":"commit","verification":{"approved":True,"checks":[True]},
                         "git":{"committed":True,"commitId":"c"*40},"commitAuthorization":{"granted":True}}}
        for key, record in definitions.items():
            path = self.live / "one" / "tasks" / key / "task.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"id":key, **record}))
        root = manager_root(self.live)
        root.mkdir(parents=True)
        (root / "settings.json").write_text('{"enabled":true}')
        manager = Manager(root)
        req = manager.connect_source("one", result([{"key":"A"}]), MAPPING, {})["requirements"][0]["id"]
        manager.bind(req,"one","approved")
        with closing(sqlite3.connect(manager.database)) as db, db:
            db.execute("DROP TABLE shared_deliveries")  # Pre-upgrade catalog
        with closing(sqlite3.connect(self.live / "one/release-evidence.sqlite3")) as db, db:
            db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY, task TEXT, event TEXT)")
            db.execute("INSERT INTO events VALUES (1,'approved','dummy')")
        (self.live / "empty-attachment").mkdir()

    def backup(self):
        return snapshot.backup(self.live, self.config, self.saved, application=self.app)

    def test_offline_round_trip_state_and_idempotent_upgrade(self):
        with patch("subprocess.Popen", side_effect=AssertionError("no process")):
            report = self.backup()
            self.assertEqual([report[k] for k in ("tasks","active","approvalPending","approved","failure",
                                                 "pendingAcceptance","committed")], [4,1,1,1,1,1,1])
            self.assertEqual(report["databases"]["runtime/_personal/task-manager/manager.sqlite3"]["bindings"],1)
            self.assertEqual(report["databases"]["runtime/one/release-evidence.sqlite3"]["events"],1)
            copied = snapshot.restore(self.saved,self.restored,expected=report["sha256"])
            self.assertEqual(copied,report)
            restored = self.restored / "runtime"
            self.assertEqual((self.restored/"application/start.command").stat().st_mode & 0o777,0o700)
            self.assertTrue((restored/"empty-attachment").is_dir())
            delta = snapshot.compare(self.saved,restored,self.restored/"config",application=self.restored/"application")
            self.assertTrue(delta["identical"])
            initial = Manager(manager_root(restored)).state("one")
            self.assertEqual(Manager(manager_root(restored)).state("one"),initial)
            self.assertEqual(initial["requirements"][0]["binding"]["taskId"],"approved")
            delta = snapshot.compare(self.saved,restored,self.restored/"config",application=self.restored/"application")
            self.assertEqual(delta["changed"],["runtime/_personal/task-manager/manager.sqlite3"])
            self.assertEqual(delta["taskChanges"],{})
            self.assertFalse(delta["identical"])
            self.assertEqual(snapshot.verify(self.saved)["schema"],snapshot.SCHEMA)

    def test_diff_records_new_and_missing_work_permissions_devices_and_receipts(self):
        self.backup()
        tasks = self.live / "one/tasks"
        (tasks/"approved/task.json").unlink()
        (tasks/"pending/task.json").write_text('{"id":"pending","stage":"plan","plan":{"approved":true}}')
        (tasks/"failed/task.json").write_text('{"id":"failed","stage":"verify","verification":{"approved":true}}')
        (self.live/"one/added.json").write_text("{}")
        with closing(sqlite3.connect(self.live/"one/release-evidence.sqlite3")) as db, db:
            db.execute("INSERT INTO events VALUES(2,'new','dummy')")
        delta = snapshot.compare(self.saved,self.live,self.config,application=self.app)
        self.assertEqual(delta["missing"],["runtime/one/tasks/approved/task.json"])
        self.assertEqual(delta["added"],["runtime/one/added.json"])
        self.assertIn("permissions",delta["taskChanges"]["runtime/one/tasks/pending/task.json"])
        self.assertIn("failure",delta["taskChanges"]["runtime/one/tasks/failed/task.json"])
        self.assertEqual(delta["after"]["databases"]["runtime/one/release-evidence.sqlite3"]["events"],2)
        self.assertNotIn("do-not-print-me",json.dumps(delta))
        self.assertNotIn("do-not-print-me",(self.saved/"manifest.json").read_text())

    def test_refuses_damaged_or_expanded_backup_and_existing_destinations(self):
        self.backup()
        with self.assertRaises(snapshot.SnapshotError):
            snapshot.restore(self.saved,self.live)
        with self.assertRaises(snapshot.SnapshotError):
            snapshot.restore(self.saved,self.saved/"subdir")
        with self.assertRaises(snapshot.SnapshotError):
            snapshot.restore(self.saved,self.restored,expected="0"*64)
        rogue = self.saved / "payload/rogue"
        rogue.mkdir()
        with self.assertRaises(snapshot.SnapshotError):
            snapshot.restore(self.saved,self.restored)
        rogue.rmdir()
        (self.saved/"payload/runtime/one/tasks/running/task.json").write_text('{"id":"running"}')
        with self.assertRaises(snapshot.SnapshotError):
            snapshot.restore(self.saved,self.restored)
        self.assertFalse(self.restored.exists())

    def test_failed_files_linked_paths_and_active_sqlite_fail_closed(self):
        for target in (self.live/"inside",self.config):
            with self.assertRaises(snapshot.SnapshotError):
                snapshot.backup(self.live,self.config,target)
        path = self.live/"link"
        path.symlink_to(self.app/"start.command")
        with self.assertRaises(snapshot.SnapshotError):
            self.backup()
        path.unlink()
        (self.live/"one/release-evidence.sqlite3-wal").write_bytes(b"active")
        with self.assertRaises(snapshot.SnapshotError):
            self.backup()
        self.assertFalse(self.saved.exists())

    def test_source_mutation_interrupts_copy_and_cli_reports_integrity_errors(self):
        original = snapshot.inventory
        def inventory(roots, **options):
            data = original(roots,**options)
            if options.get("destination"):
                (self.live/"added").write_text("new")
            return data
        with patch.object(snapshot,"inventory",side_effect=inventory), self.assertRaises(snapshot.SnapshotError):
            self.backup()
        self.assertFalse(self.saved.exists())
        self.backup()
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(snapshot.main(["verify","--snapshot",str(self.saved)]),0)
            self.assertEqual(snapshot.main(["compare","--snapshot",str(self.saved),"--runtime",str(self.live),
                                            "--config",str(self.config),"--stopped"]),1)
            (self.saved/"manifest.json").write_text("{}")
            self.assertEqual(snapshot.main(["verify","--snapshot",str(self.saved)]),2)
        self.assertNotIn("do-not-print-me",output.getvalue())
