from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import hub
import server
import task_queue


class TaskQueueTests(unittest.TestCase):
    def task(self, **changes) -> dict:
        task = {
            "id": "queue-fixture", "stage": "verify", "jobState": "idle",
            "acceptanceMode": "device_after_commit", "git": {"committed": True},
            "verification": {"approved": False},
            "execution": {"status": "complete", "phase": "complete",
                          "completionBlockers": [], "review": {"verdict": "pass"},
                          "checkResults": {"counts": {"blocking": 0}, "items": []}},
        }
        task.update(changes)
        return task

    def assert_bucket(self, task: dict, expected: str) -> None:
        before = copy.deepcopy(task)
        summary = server.task_summary(task)
        self.assertEqual(summary["queueState"], expected)
        self.assertEqual(task_queue.queue_state(task, hub.task_state(task)), expected)
        self.assertEqual(summary["state"], server.task_state(task))
        self.assertEqual(task, before, "Classification must not change workflow or evidence")

    def test_manual_and_device_handoffs_share_pending_testing(self) -> None:
        self.assert_bucket(self.task(), "pendingTesting")
        self.assert_bucket(self.task(acceptanceMode="manual_before_commit",
                                     git={"committed": False}), "pendingTesting")
        self.assert_bucket(self.task(acceptanceMode="manual_before_commit", stage="bugfix",
                                     bugfix={"status": "verify"}, git={"committed": False}), "pendingTesting")
        self.assert_bucket(self.task(stage="bugfix", bugfix={"status": "idle"},
                                     acceptanceMode="manual_before_commit"), "pendingTesting")

    def test_device_handoff_requires_commit_and_approved_manual_work_still_waits_for_commit(self) -> None:
        self.assert_bucket(self.task(git={"committed": False}), "attention")
        self.assert_bucket(self.task(stage="commit", git={"committed": False},
                                     verification={"approved": True}), "attention")
        self.assert_bucket(self.task(verification={"approved": True}), "done")

    def test_current_blockers_and_failed_repairs_stay_visible_even_after_commit(self) -> None:
        changes = [
            {"status": status} for status in ("needs_attention", "partial", "error", "interrupted", "blocked")
        ] + [
            {"completionBlockers": ["Review check was not registered"]},
            {"review": {"verdict": "needs_fix"}},
            {"checkResults": {"counts": {"blocking": 1}}},
            {"checkResults": {"items": [{"route": "blocking"}]}},
        ]
        for stage in ("execute", "bugfix", "verify"):
            for committed in (False, True):
                for change in changes:
                    with self.subTest(stage=stage, committed=committed, change=change):
                        task = self.task(stage=stage, git={"committed": committed})
                        task["execution"].update(change)
                        self.assert_bucket(task, "attention")
        task = self.task(stage="execute", git={"committed": False})
        self.assert_bucket(task, "attention")

    def test_old_implementation_report_does_not_override_current_handoff(self) -> None:
        task = self.task()
        task["execution"]["result"] = {
            "outcome": "partial", "blockers": ["Old missing Review"],
            "issues": [{"status": "actionable", "finding": "Old check issue"}],
        }
        self.assert_bucket(task, "pendingTesting")

    def test_manual_commit_handoff_ignores_preserved_old_check_rows(self) -> None:
        task = self.task(stage="commit", acceptanceMode="manual_before_commit",
                         git={"committed": True, "commitSource": "manual"})
        task["execution"]["checkResults"] = {
            "counts": {"blocking": 1},
            "items": [{"route": "blocking", "status": "passed", "reason": "源码版本已变化"}],
        }
        self.assert_bucket(task, "pendingTesting")
        task["stage"] = "verify"
        self.assert_bucket(task, "pendingTesting")
        task["stage"] = "bugfix"
        task["bugfix"] = {"status": "commit"}
        self.assert_bucket(task, "pendingTesting")
        task["bugfix"]["status"] = "verify"
        self.assert_bucket(task, "pendingTesting")

        # The same preserved row is still current evidence during execution.
        task["stage"] = "execute"
        task["bugfix"] = {"status": "idle"}
        self.assert_bucket(task, "attention")
        task["stage"] = "bugfix"
        task["bugfix"]["status"] = "review"
        self.assert_bucket(task, "attention")
        for stage, bugfix_status in (("verify", "idle"), ("commit", "idle"), ("bugfix", "verify")):
            for current_blocker in (
                {"status": "needs_attention"}, {"completionBlockers": ["Incomplete current repair"]},
                {"review": {"verdict": "needs_fix"}},
            ):
                with self.subTest(stage=stage, current_blocker=current_blocker):
                    task = self.task(stage=stage, bugfix={"status": bugfix_status},
                                     git={"committed": True, "commitSource": "manual"})
                    task["execution"].update(current_blocker)
                    self.assert_bucket(task, "attention")

    def test_snapshot_keeps_bucket_when_check_details_are_omitted(self) -> None:
        task = self.task(stage="execute")
        task["execution"]["checkResults"] = {"counts": {"blocking": 1}, "items": [{"route": "blocking"}]}
        before = copy.deepcopy(task)
        with mock.patch.dict(server.TASKS, {task["id"]: task}, clear=True):
            snapshot = server.get_task_snapshot(task["id"])
        self.assertNotIn("checkResults", snapshot["execution"])
        self.assertEqual(snapshot["queueState"], "attention")
        self.assertIs(snapshot["hasExecutionBlockers"], True)
        self.assertEqual(snapshot["detailState"]["status"], "pending")
        self.assertEqual(task, before, "Reading the lightweight snapshot must not modify task state")

    def test_queue_projection_is_not_saved_into_task_records(self) -> None:
        task = self.task(queueState="done", hasExecutionBlockers=False)
        with tempfile.TemporaryDirectory(prefix="task-queue-save-") as directory:
            path = Path(directory) / "task.json"
            with mock.patch.object(server, "task_file", return_value=path), \
                    mock.patch.object(server, "persist_agent_memory"):
                with server.LOCK:
                    server.save_task_locked(task)
            saved = json.loads(path.read_text(encoding="utf-8"))
        for value in (task, saved):
            self.assertNotIn("queueState", value)
            self.assertNotIn("hasExecutionBlockers", value)

    def test_active_archived_and_explicitly_completed_tasks_keep_priority(self) -> None:
        task = self.task()
        task["execution"]["completionBlockers"] = ["retained issue"]
        for change, expected in (
            ({"activeJob": "execution"}, "running"),
            ({"jobState": "queued"}, "queued"),
            ({"deviceAcceptance": {"status": "running"}}, "running"),
            ({"manualCompletion": {"at": "2026-11-30T10:00:00+08:00"}}, "done"),
            ({"manualCompletion": {"at": "  "}}, "attention"),
            ({"archivedAt": "2026-11-30", "activeJob": "execution"}, "archived"),
        ):
            with self.subTest(change=change):
                self.assert_bucket({**task, **change}, expected)
        # A live worker can be active through an App turn or a Git operation
        # even when the persisted task has no activeJob marker.
        with mock.patch.object(server, "task_has_active_work", return_value=True):
            self.assertEqual(server.task_summary(self.task())["queueState"], "running")

    def test_hub_counts_partition_the_same_summary_buckets(self) -> None:
        fixtures = [self.task(id=f"waiting-{index}") for index in range(12)]
        blocked = self.task(id="blocked-review", stage="execute", git={"committed": False})
        blocked["execution"].update(status="needs_attention", completionBlockers=["Missing review receipt"])
        fixtures.extend([
            blocked,
            self.task(id="error", stage="execute", execution={"status": "error"}, git={"committed": False}),
            self.task(id="running", activeJob="execution"),
            self.task(id="queued", jobState="queued"),
            self.task(id="done", verification={"approved": True}),
            self.task(id="archived", archivedAt="2026-11-30"),
        ])
        with tempfile.TemporaryDirectory(prefix="task-queue-counts-") as directory:
            root = Path(directory)
            for task in fixtures:
                path = root / "sample" / "tasks" / task["id"] / "task.json"
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps(task), encoding="utf-8")
            counts = hub.runtime_summary("sample", root)
        self.assertEqual({key: counts[key] for key in (
            "total", "active", "attention", "pendingTesting", "running", "queued", "done", "archived")}, {
            "total": 18, "active": 17, "attention": 2, "pendingTesting": 12,
            "running": 1, "queued": 1, "done": 1, "archived": 1,
        })
        self.assertEqual(counts["active"], sum(counts[key] for key in (
            "attention", "pendingTesting", "running", "queued", "done")))


if __name__ == "__main__":
    unittest.main()
