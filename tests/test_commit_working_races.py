"""Concurrent changes after Git succeeds must not confirm an obsolete delivery."""
from __future__ import annotations

import contextlib
import copy
import json
import unittest
from unittest import mock

import test_commit_working_recheck as working
import test_controller as controller


server = working.server


class WorkingCommitRaceTests(unittest.TestCase):
    @contextlib.contextmanager
    def reviewed_repair(self):
        # Compose the working fixture; do not inherit and rerun its test suite.
        fixture = working.WorkingRecheckTests(methodName="runTest")
        fixture.setUp()
        try:
            def drain(state):
                index = 0
                while index < len(state["threads"]):
                    state["threads"][index].join(timeout=60)
                    self.assertFalse(state["threads"][index].is_alive(), "Repair fixture worker did not finish")
                    index += 1
            # Fixed observers make many real Git reads; concurrent project jobs
            # must not turn the shared fixture's 20-second budget into a failure.
            with mock.patch.object(fixture.fixture, "drain", side_effect=drain):
                task_id = fixture.dirty()
                task, _ = fixture.working(task_id)
                self.assertEqual(task["execution"]["commitBusinessRecheck"]["status"], "complete")
                yield fixture, task_id, task
        finally:
            fixture.doCleanups()

    def commit_after_observation_race(self, fixture, task_id, task, race):
        real_observe = server.commit_business_recheck._observe_maintenance
        injected = []

        def observe(c, candidate, **kwargs):
            result = real_observe(c, candidate, **kwargs)
            if kwargs.get("working") is False:
                # This is after the command created its commit and after the
                # controller observed the exact submitted bytes.
                self.assertNotEqual(server.git_status(fixture.repo)["head"], task["git"]["head"])
                race()
                injected.append(True)
            return result

        with mock.patch.object(server.commit_business_recheck, "_observe_maintenance", side_effect=observe):
            with self.assertRaisesRegex(server.WorkflowError, "未确认任务提交"):
                server.commit_task(task_id, "fix: reviewed explicit repair", task["git"]["digest"],
                                   [fixture.fixture.code_path])
        self.assertEqual(injected, [True])
        live = copy.deepcopy(server.TASKS[task_id])
        stored = json.loads(server.task_file(task_id).read_text())
        for result in (live, stored):
            self.assertFalse(result["git"]["committed"])
            self.assertTrue(result["git"]["createdCommitId"])
            self.assertEqual(result["stage"], "commit")
            self.assertFalse(result["verification"]["approved"])
            self.assertIn("commitBusinessRecheck", result["execution"])
            self.assertNotIn("commitProof", result["execution"]["commitBusinessRecheck"])
        return live, stored

    def test_archive_during_final_observation_is_preserved_without_confirmation(self):
        with self.reviewed_repair() as (fixture, task_id, task):
            live, stored = self.commit_after_observation_race(
                fixture, task_id, task, lambda: server.archive_task(task_id))
            self.assertTrue(live.get("archivedAt"))
            self.assertEqual(stored["archivedAt"], live["archivedAt"])
            self.assertEqual(live["git"]["createdCommitId"], server.git_status(fixture.repo)["head"])

    def test_new_failure_or_git_change_after_observation_is_not_overwritten(self):
        for change in ("business_failure", "new_head", "working_bytes"):
            with self.subTest(change=change), self.reviewed_repair() as (fixture, task_id, task):
                def mutate():
                    if change == "business_failure":
                        with server.mutate_task(task_id) as live:
                            live["execution"]["result"]["verification"][0].update(
                                status="failed", result="concurrent real business regression")
                            live["execution"]["commitBusinessRecheck"].update(
                                status="needs_attention", error="new independent failure")
                    elif change == "new_head":
                        controller.run(["git", "commit", "--allow-empty", "-m", "concurrent external commit"], fixture.repo)
                    else:
                        path = fixture.repo / fixture.fixture.code_path
                        path.write_text(path.read_text() + "\n// concurrent unreviewed content\n")

                live, stored = self.commit_after_observation_race(fixture, task_id, task, mutate)
                if change == "business_failure":
                    for result in (live, stored):
                        self.assertEqual(result["execution"]["result"]["verification"][0]["status"], "failed")
                        self.assertEqual(result["execution"]["commitBusinessRecheck"]["error"], "new independent failure")
                elif change == "new_head":
                    self.assertNotEqual(live["git"]["createdCommitId"], server.git_status(fixture.repo)["head"])
                else:
                    self.assertTrue(server.git_status(fixture.repo)["entries"])


if __name__ == "__main__":
    unittest.main()
