"""Completed commit evidence must not lock a later delivery cycle."""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import test_post_commit_acceptance as fixtures


server = fixtures.server


class CommitBusinessRecheckLifecycleTests(unittest.TestCase):
    for _name in ("setUp", "git", "seed", "add_change"):
        locals()[_name] = getattr(fixtures.PostCommitAcceptanceTests, _name)

    def receipt(self, task, status="complete"):
        record = {"status": status, "runId": "previous-business-recheck",
                  "head": self.base_head, "review": {"verdict": "pass" if status == "complete" else "needs_fix"},
                  "checksReport": {"verification": [{"check_id": "static", "status": "passed" if status == "complete" else "failed"}]}}
        task["execution"]["commitBusinessRecheck"] = copy.deepcopy(record)
        task["execution"]["commitBusinessRecheckHistory"] = [{"runId": "earlier"}]
        return record

    def test_new_bugfix_archives_old_receipt_and_allows_new_normal_stage(self):
        task = self.seed()
        record = self.receipt(task)
        task["git"].update({"committed": True, "commitId": self.base_head, "commitSource": "manual"})
        before_result = copy.deepcopy(task["execution"]["result"])
        with mock.patch.object(server, "bugfix_execution_prompt", return_value="new bugfix"):
            server.prepare_bugfix_request(self.task_id, "修复首页显示", task["git"]["digest"])
        task = server.get_task_copy(self.task_id)
        self.assertNotIn("commitBusinessRecheck", task["execution"])
        self.assertEqual(task["execution"]["commitBusinessRecheckHistory"], [{"runId": "earlier"}, record])
        self.assertEqual(task["execution"]["result"], before_result)
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])
        status = self.add_change()
        # Represent a completed subsequent implementation and independent Review.
        with server.mutate_task(self.task_id) as live:
            live["bugfix"]["status"] = "commit"
            live["execution"].update({"status": "complete", "phase": "complete",
                                      "taskChangedFiles": ["feature.txt"],
                                      "taskChangedFileFingerprints": server.worktree_change_snapshot(self.repo)})
        result = server.stage_task(self.task_id, status["digest"], ["feature.txt"])
        self.assertFalse(result["git"]["committed"])
        self.assertEqual(self.git("diff", "--cached", "--name-only").strip(), "feature.txt")
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.base_head)

    def test_explicit_new_execution_archives_completed_receipt_once(self):
        task = self.seed()
        task["stage"] = "execute"
        record = self.receipt(task)
        server.prepare_execution_request(self.task_id, False)
        server.prepare_execution_request(self.task_id, False)
        task = server.get_task_copy(self.task_id)
        self.assertNotIn("commitBusinessRecheck", task["execution"])
        self.assertEqual(task["execution"]["commitBusinessRecheckHistory"], [{"runId": "earlier"}, record])
        self.assertFalse(task["verification"]["approved"])

    def test_unresolved_business_report_is_not_discarded_by_new_execution(self):
        task = self.seed()
        task["stage"] = "execute"
        record = self.receipt(task, "needs_attention")
        server.prepare_execution_request(self.task_id, False)
        current = server.get_task_copy(self.task_id)
        self.assertEqual(current["execution"]["commitBusinessRecheck"], {**record, "current": False})
        self.assertEqual(server.TASKS[self.task_id]["execution"]["commitBusinessRecheck"], record)
        with self.assertRaises(server.WorkflowError):
            server.require_commit_readiness(current)

    def test_rejected_bugfix_with_old_digest_keeps_receipt(self):
        task = self.seed()
        record = self.receipt(task)
        task["git"].update({"committed": True, "commitId": self.base_head})
        with self.assertRaises(server.WorkflowError):
            server.prepare_bugfix_request(self.task_id, "修复首页", "outdated")
        current = server.get_task_copy(self.task_id)
        self.assertEqual(current["execution"]["commitBusinessRecheck"], {**record, "current": False})
        self.assertEqual(server.TASKS[self.task_id]["execution"]["commitBusinessRecheck"], record)
        self.assertEqual(current["execution"]["commitBusinessRecheckHistory"], [{"runId": "earlier"}])


if __name__ == "__main__":
    unittest.main()
