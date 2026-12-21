from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from director_store import DirectorStore, LEASE_SECONDS, active_versions
from task_manager import Manager, ManagerError
from test_task_manager import MAPPING, result


class DirectorStoreTests(unittest.TestCase):
    project = "pawdoku"
    version = "1.17.0"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "settings.json").write_text('{"enabled":true}', encoding="utf-8")
        self.manager = Manager(self.root)
        self.rows = [
            {"key": "a", "title": "合作需求", "owner": "王五、@李四"},
            {"key": "b", "title": "近似姓名", "owner": "李四海"},
            {"key": "c", "title": "未知负责人", "owner": ""},
            {"key": "d", "title": "另一版本", "owner": "李四", "version": "2.0"},
        ]
        self.catalog = self.manager.connect_source(self.project, result(self.rows), MAPPING, {})
        self.store = DirectorStore(self.root)
        self.a, self.b, self.c, self.d = [item["id"] for item in self.catalog["requirements"]]

    def settings(self, **kwargs):
        return self.store.configure(self.project, self.version, **kwargs)

    def select(self, req, selected):
        return self.store.select(self.project, self.version, req, selected)

    def item(self, req):
        return next(i for i in self.store.state(self.project, self.version)["items"] if i["requirementId"] == req)

    def claim(self, req):
        return self.store.claim(self.project, self.version, req)

    def finish(self, token, status, task_id=""):
        return self.store.finish(self.project, self.version, self.a, token, status, task_id=task_id)

    def enable(self):
        self.settings(enabled=True, auto_enroll=True, owner="李四")

    def test_wait_clock_changes_for_distinct_peer_with_same_title_and_clears_on_deselect(self):
        self.enable()
        self.select(self.a, True)
        for minute, peer in enumerate((self.b, self.c), start=1):
            token = self.claim(self.a)["token"]
            stamp = f"2026-12-21T00:0{minute}:00.000Z"
            with patch("director_store._now", return_value=stamp):
                self.assertTrue(self.store.finish(self.project, self.version, self.a, token, "waiting",
                                                  "等待同名需求", wait_for_id=peer))
            row = self.item(self.a)
            self.assertEqual((row["waitForRequirementId"], row["waitSince"]), (peer, stamp))
        self.select(self.a, False)
        self.select(self.a, True)
        row = self.item(self.a)
        self.assertEqual((row["waitForRequirementId"], row["waitSince"]), ("", ""))

    def test_old_queue_database_keeps_original_wait_when_upgraded(self):
        self.enable()
        self.assertTrue(self.finish(self.claim(self.a)["token"], "waiting"))
        since = self.item(self.a)["updatedAt"]
        with self.manager._connection() as db:
            db.execute("ALTER TABLE director_entries DROP COLUMN wait_for_id")
            db.execute("ALTER TABLE director_entries DROP COLUMN wait_since")
            self.assertTrue(DirectorStore._rows(db, self.project, self.version).fetchone())
        self.store = DirectorStore(self.root)
        self.assertEqual(self.item(self.a)["waitSince"], since)
        self.assertEqual(self.item(self.a)["waitForRequirementId"], "")

    def test_auto_enrollment_exact_match_manual_veto_and_new_source_rows(self):
        self.enable()
        self.assertEqual([(i["selected"], i["origin"]) for i in self.store.state(self.project, self.version)["items"]],
                         [(True, "auto"), (False, ""), (False, "")])
        self.select(self.a, False)
        self.select(self.b, True)
        self.settings(enabled=False)
        self.assertEqual(self.store.enabled_versions(), [])
        self.assertIsNone(self.claim(self.b))
        state = self.manager.refresh_source(self.catalog["sources"][0]["id"],
            result([*self.rows, {"key": "e", "title": "新增", "owner": "李四 / 王五"}]), apply_changes=True)
        new_id = next(r["id"] for r in state["requirements"] if r["title"] == "新增")
        self.store = DirectorStore(self.root)
        self.settings(enabled=True)
        self.assertFalse(self.item(self.a)["selected"])
        self.assertEqual(self.item(self.b)["origin"], "manual")
        self.assertTrue(self.item(new_id)["selected"])
        self.assertEqual(active_versions(self.root, self.project), [(self.project, self.version)])
        self.assertEqual(active_versions(self.root, "another-project"), [])

    def test_unassigned_invalid_input_and_wrong_scope_cannot_dispatch(self):
        self.enable()
        with self.assertRaises(ManagerError):
            self.settings(owner="李四、王五")
        with self.assertRaises(ManagerError):
            self.settings(owner="")
        with self.assertRaises(ManagerError):
            self.settings(enabled=1)
        with self.assertRaises(ManagerError):
            self.store.configure(self.project, "__unassigned__", enabled=True)
        with self.assertRaises(ManagerError):
            self.select(self.d, True)
        with self.assertRaises(ManagerError):
            self.store.select("another-project", self.version, self.a, True)
        self.assertIsNone(self.claim(self.d))
        self.assertIsNone(self.claim(self.b))
        self.assertTrue(self.item(self.a)["selected"])

    def test_existing_queue_is_preserved_when_hub_and_worker_upgrade_concurrently(self):
        self.enable()
        self.select(self.a, True)
        with self.manager._connection() as db:
            db.execute("ALTER TABLE director_entries DROP COLUMN analysis_run_id")
            db.execute("ALTER TABLE director_entries DROP COLUMN prerequisites")
        with ThreadPoolExecutor(max_workers=2) as pool:
            states = list(pool.map(lambda _: DirectorStore(self.root).state(self.project, self.version, include_prerequisites=True), range(2)))
        for state in states:
            item = next(row for row in state["items"] if row["requirementId"] == self.a)
            self.assertTrue(state["enabled"] and item["selected"])
            self.assertEqual(item["analysisRunId"], "")
            self.assertIsNone(item["prerequisites"])

    def test_saved_user_hold_revokes_previously_prepared_action(self):
        self.enable()
        revision = self.manager.state(self.project)["revision"]
        work = self.store.claim(self.project, self.version, self.a, expected_revision=revision)
        self.assertTrue(self.store.still_authorized(self.project, self.version, self.a, work["token"], expected_revision=revision))
        self.store.resolve(self.project, self.version, [self.a, self.b], "hold")
        self.assertFalse(self.store.still_authorized(self.project, self.version, self.a, work["token"], expected_revision=revision))

    def test_queue_edits_are_atomic_and_leave_unedited_claims_and_choices_intact(self):
        self.enable()
        self.select(self.b, True)
        claim = self.claim(self.a)
        add_c = {"requirementId": self.c, "selected": True}
        remove_b = {"requirementId": self.b, "selected": False}
        invalid = [
            ({"requirementId": self.d, "selected": True}, 404),
            ({"requirementId": self.a, "selected": False}, 409),
            ({"requirementId": self.b, "selected": 1}, 400),
            (add_c, 400),
        ]
        for change, status in invalid:
            with self.subTest(change=change):
                with self.assertRaises(ManagerError) as error:
                    self.store.update_queue(self.project, self.version, [add_c, change])
                self.assertEqual(error.exception.status, status)
                self.assertFalse(self.item(self.c)["selected"])

        before = self.item(self.a)
        after = self.store.update_queue(self.project, self.version, [add_c, remove_b])
        self.assertEqual(self.store.update_queue(self.project, self.version, [add_c, remove_b]), after)
        self.assertEqual(self.store.update_queue(self.project, self.version, []), after)
        self.assertEqual(DirectorStore(self.root).state(self.project, self.version), after)
        self.assertEqual(self.item(self.a), before)
        self.assertTrue(self.store.still_authorized(self.project, self.version, self.a, claim["token"]))
        self.assertFalse(self.item(self.b)["selected"])
        self.assertTrue(self.item(self.c)["selected"])

    def test_unconfirmed_source_changes_and_completed_work_are_not_auto_dispatched(self):
        self.enable()
        self.manager.set_progress(self.a, self.project, "completed", expected_revision=self.catalog["revision"])
        self.assertFalse(self.item(self.a)["selected"])
        self.manager.refresh_source(self.catalog["sources"][0]["id"], result(self.rows[1:]))
        self.select(self.a, True)
        self.assertEqual(self.item(self.a)["status"], "blocked")
        self.assertIsNone(self.claim(self.a))

    def test_concurrent_workers_claim_once_and_restart_reuses_id_after_expiry(self):
        self.enable()
        with patch("director_store.time.time", return_value=1000):
            with ThreadPoolExecutor(max_workers=4) as pool:
                claims = [c for c in pool.map(self.claim, [self.a] * 8) if c]
            self.assertEqual(len(claims), 1)
            old = claims[0]
            with self.assertRaises(ManagerError):
                self.select(self.a, False)
            self.assertFalse(self.item(self.a)["canDeselect"])
            self.assertFalse(old["bound"])
            self.assertEqual(self.item(self.a)["taskId"], "")
        self.store = DirectorStore(self.root)
        with patch("director_store.time.time", return_value=1001 + LEASE_SECONDS):
            new = self.claim(self.a)
            self.assertEqual(new["taskId"], old["taskId"])
            self.assertNotEqual(new["token"], old["token"])
            self.assertFalse(self.finish(old["token"], "completed", old["taskId"]))
            self.assertTrue(self.finish(new["token"], "waiting"))
            self.assertTrue(self.item(self.a)["canDeselect"])
            self.select(self.a, False)
            self.assertIsNone(self.claim(self.a))

    def test_existing_binding_reused_and_completion_survives_service_restart(self):
        self.enable()
        self.manager.bind(self.a, self.project, "task-already-in-progress")
        work = self.claim(self.a)
        self.assertEqual((work["taskId"], work["bound"], work["started"]), ("task-already-in-progress", True, False))
        self.finish(work["token"], "running", work["taskId"])
        self.assertFalse(self.item(self.a)["canDeselect"])
        self.store = DirectorStore(self.root)
        work = self.claim(self.a)
        self.assertTrue(work["started"])
        self.finish(work["token"], "completed", work["taskId"])
        self.assertEqual(self.item(self.a)["status"], "completed")
        self.assertIsNone(self.claim(self.a))
        reopened = self.store.claim(self.project, self.version, self.a, revisit_completed=True)
        self.assertEqual(reopened["taskId"], work["taskId"])

    def test_slow_preparation_holds_lease_but_pause_owner_change_and_deselection_revoke_dispatch(self):
        self.enable()
        with patch("director_store.LEASE_SECONDS", 0.6):
            work = self.claim(self.a)
            args = (self.project, self.version, self.a, work["token"])
            with self.store.keep_claim(*args):
                time.sleep(0.85)
                self.assertIsNone(self.claim(self.a))
                self.assertTrue(self.store.still_authorized(*args))
                self.settings(owner="王六")
                self.assertFalse(self.store.still_authorized(*args))
                self.settings(enabled=False)
                self.assertFalse(self.store.still_authorized(*args))
                with self.assertRaises(ManagerError):
                    self.select(self.a, False)
            self.assertTrue(self.finish(work["token"], "waiting"))
            self.select(self.a, False)
            self.settings(owner="李四", enabled=True)
            self.assertIsNone(self.claim(self.a))
            self.assertFalse(self.finish(work["token"], "running", work["taskId"]))

    def test_first_dispatch_registers_a_single_catalog_binding_and_revision(self):
        self.enable()
        work = self.claim(self.a)
        self.finish(work["token"], "preparing", work["taskId"])
        catalog = self.manager.state(self.project)
        self.assertEqual(catalog["revision"], self.catalog["revision"] + 1)
        self.assertEqual(catalog["requirements"][0]["binding"]["taskId"], work["taskId"])
        self.assertTrue(self.item(self.a)["started"])
        review = self.claim(self.a)
        self.finish(review["token"], "review", work["taskId"])
        self.assertEqual(self.manager.state(self.project)["revision"], catalog["revision"])

    def test_manual_rebinding_or_unbinding_during_claim_is_retained(self):
        self.enable()
        self.manager.bind(self.a, self.project, "original")
        claim = self.claim(self.a)
        self.manager.bind(self.a, self.project, "")
        self.finish(claim["token"], "running", "original")
        self.assertIsNone(self.manager.state(self.project)["requirements"][0]["binding"])
        self.assertEqual(self.item(self.a)["status"], "blocked")
        self.assertIsNone(self.claim(self.a))
        self.manager.bind(self.a, self.project, "someone-elses-work")
        self.assertIsNone(self.claim(self.a))
        self.manager.bind(self.a, self.project, "original")
        self.assertEqual(self.claim(self.a)["taskId"], "original")

    def test_idle_probe_does_not_initialize_old_catalog_or_disabled_manager(self):
        legacy = self.root / "legacy"
        self.assertEqual(active_versions(legacy), [])
        self.assertFalse(legacy.exists())
        legacy.mkdir()
        (legacy / "settings.json").write_text('{"enabled":true}', encoding="utf-8")
        self.assertEqual(active_versions(legacy), [])
        self.assertFalse((legacy / "manager.sqlite3").exists())
        manager = Manager(legacy)
        self.assertEqual(active_versions(legacy), [])
        with manager._connection() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='director_settings'").fetchone())
