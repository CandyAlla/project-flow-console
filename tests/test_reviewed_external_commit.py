"""An external commit must contain the same complete candidate the reviewer saw."""
import copy
import unittest

import reviewed_external_commit as external
import test_controller as controller
import test_required_review_handoff as fixtures

server = controller.server


class ReviewedExternalCommitTests(unittest.TestCase):
    seed_gap = fixtures.RequiredReviewHandoffTests.seed_gap
    seed_execution_task = controller.ControllerTests.seed_execution_task
    quick_result = controller.ControllerTests.quick_result
    tearDown = controller.ControllerTests.tearDown

    def setUp(self):
        controller.ControllerTests.setUp(self)
        task_id, digest, scope = self.seed_gap()
        self.task = server.TASKS[task_id]
        self.plan = self.repo / "plan.md"
        self.plan.write_text("# Plan\nImplementation and outstanding device tests\n")
        candidate = server.required_check_review_binding(self.task, server.git_status(self.repo), ["feature.cs"])
        for key in ("completion_blockers", "result_fingerprint"):
            candidate.pop(key)
        check = {"check_id": "source-review", "scope": scope}
        report = {"verdict": "pass", "findings": [], "rule_contract_digest": digest,
                  "check_reviews": [{**check, "status": "passed", "result": "Checked current source",
                                     "evidence_refs": ["feature.cs:1"]}]}
        self.record = {"id": "record", "taskId": task_id, "status": "complete", "candidate": candidate,
                       "observed": [check], "checks": [check], "finishedAt": "2026-12-03T11:00:05+08:00",
                       "report": report, "receipt": {"sessionSlot": "review", "runId": "run", "threadId": "thread",
                                                     "finishedAt": "2026-12-03T11:00:02+08:00", "toolCompletions": 2}}
        self.task["execution"]["evidenceReviewRuns"] = [self.record]
        self.task["knowledgeUsage"] = {"runs": [{"id": "run", "threadId": "thread", "stage": "review",
                                                 "status": "completed", "outputApplied": True}]}

    def commit(self):
        controller.run(["git", "add", "--all"], self.repo)
        controller.run(["git", "commit", "-m", "feat: record candidate"], self.repo)

    def find(self):
        return external.find_review(server, self.task, server.git_status(self.repo))

    def test_original_files_and_later_bound_scope_decision(self):
        self.commit()
        self.assertIs(self.find(), self.record)
        at, label, note = "2026-12-03T11:06:00+08:00", "核对适用范围", "Retain the later device acceptance."
        self.task["execution"]["lastRecoveryChoice"] = {"id": "scope_check", "time": at, "context": "implementation",
                                                         "revision": "recovery-v1-123", "note": note, "label": label}
        basis = self.record["candidate"]["context"]
        event = {"role": "user", "source": "execution", "time": at, "note": note,
                 "context": {k: basis[k] for k in ("worktree", "head", "code_digest")},
                 "answers": {"recovery_choice": label}}
        self.task["userInputHistory"] = [event]
        self.assertIs(self.find(), self.record)
        event["note"] = "New work needs another review."
        self.assertIsNone(self.find())

    def test_rejects_added_path_in_commit(self):
        (self.repo / "foreign.txt").write_text("other work\n")
        self.commit()
        self.assertIsNone(self.find())

    def test_rejects_changed_source_before_commit(self):
        (self.repo / "feature.cs").write_text("class Replacement {}\n")
        self.commit()
        self.assertIsNone(self.find())

    def test_rejects_changed_plan_outside_review_scope(self):
        self.plan.write_text("Changed after review")
        self.commit()
        self.assertIsNone(self.find())

    def test_rejects_stale_rule_receipt_dirty_checkout_and_later_findings(self):
        self.commit()
        candidate = self.record["candidate"]
        old = candidate["requirement_revision"]
        candidate["requirement_revision"] = "a" * 64
        self.assertIsNone(self.find())
        candidate["requirement_revision"] = old
        (self.repo / "foreign.txt").write_text("pending work\n")
        self.assertIsNone(self.find())
        (self.repo / "foreign.txt").unlink()
        self.task["execution"]["review"] = {"verdict": "needs_fix", "findings": [{"title": "regression"}]}
        self.assertIsNone(self.find())
        self.task["execution"].pop("review")
        changed = copy.deepcopy(self.record)
        changed["report"]["verdict"] = "needs_fix"
        self.task["execution"]["evidenceReviewRuns"].append(changed)
        self.assertIsNone(self.find())

    def test_rejects_a_second_commit_even_if_tree_is_identical(self):
        self.commit()
        controller.run(["git", "commit", "--allow-empty", "-m", "later"], self.repo)
        self.assertIsNone(self.find())

    def test_rejects_hidden_checkout_drift_and_wrong_branch(self):
        self.commit()
        controller.run(["git", "update-index", "--assume-unchanged", "README.md"], self.repo)
        (self.repo / "README.md").write_text("content hidden from the ordinary status")
        self.assertEqual(server.git_status(self.repo)["entries"], [])
        self.assertIsNone(self.find())
        controller.run(["git", "update-index", "--no-assume-unchanged", "README.md"], self.repo)
        controller.run(["git", "restore", "README.md"], self.repo)
        controller.run(["git", "checkout", "-b", "other-task"], self.repo)
        self.assertIsNone(self.find())
