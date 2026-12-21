"""Exercise the three read models without workers, user inputs, or live task data."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import delivery_console
import manager_delivery
import server
import task_usage


class OfficeSummaryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "sample/tasks/task/task.json"
        self.path.parent.mkdir(parents=True)

    def rows(self, task):
        original = copy.deepcopy(task)
        self.path.write_text(json.dumps(task))
        with patch.multiple(server, RUNTIME_BASE=self.root, REPO_ROOT="", PROJECT_ID="sample",
                            TASKS={"task": task}), patch("subprocess.run", side_effect=AssertionError("unexpected I/O")):
            project, = server.list_task_summaries()
            hub, = delivery_console.inbox(self.root, [{"id": "sample", "name": "Sample"}])["tasks"]
            manager, = manager_delivery.task_states(self.root, "sample")["tasks"]
        self.assertEqual(task, original)
        self.assertEqual(json.loads(self.path.read_text()), original)
        return project, hub, manager

    def test_lists_share_only_observed_facts_and_update_after_new_receipts(self):
        task = {"id": "task", "stage": "execute", "activeJob": "execution", "jobState": "running",
                "directorRequirementId": "private-link", "intake": {"workflowMode": "standard"},
                "execution": {"phase": "review", "automaticRecovery": {"status": "repairing"},
                              "review": {"verdict": "needs_fix", "report": "private-report"}},
                "deviceAcceptance": {"status": "idle"}, "sourceText": "private-input",
                "knowledgeUsage": {"runs": [
                    {"id": "one", "threadId": "private-session", "prompt": "private-prompt",
                     "reportedTokens": {"input_tokens": 100, "output_tokens": 20, "cached_input_tokens": 70},
                     "timing": {"netSegments": {"active_call_ms": 1250, "wait_ms": 345}}},
                    {"id": "one", "reportedTokens": {"input_tokens": 100, "output_tokens": 20}},
                    {"id": "two", "reportedTokens": {"output_tokens": 7}},
                    {"id": "three", "timing": {"netSegments": {"active_call_ms": 50}}}]}}
        for row in self.rows(task):
            self.assertNotIn("private-", json.dumps(row))
            self.assertEqual(row["queueState"], "running")
            self.assertEqual(row["executionPhase"], "review")
            self.assertEqual(row["automaticRecoveryStatus"], "repairing")
            self.assertEqual(row["reviewVerdict"], "needs_fix")
            self.assertEqual(row["deviceAcceptanceStatus"], "idle")
            self.assertEqual(row["workflowMode"], "standard")
            self.assertIs(row["verificationApproved"], False)
            self.assertEqual(row["manualCompletion"], {})
            self.assertEqual(row["office"], {"reportedTokens": 127, "coverage": "partial",
                                             "activeMs": 1300, "missingTiming": 1,
                                             "finished": False, "reviewed": False, "verified": False, "directed": True})
        task["knowledgeUsage"]["runs"].append({"id": "four", "reportedTokens": {"output_tokens": 14}})
        for row in self.rows(task):
            self.assertEqual(row["office"]["reportedTokens"], 141)
            self.assertEqual(row["office"]["missingTiming"], 2)

    def test_missing_receipts_and_measured_zero_are_different(self):
        for runs, tokens, coverage, ms, missing in [
            ([], None, "missing", None, 0),
            ([{"id": "old"}], None, "missing", None, 1),
            ([{"id": "bad", "reportedTokens": {"input_tokens": True, "output_tokens": -1},
               "timing": {"netSegments": {"active_call_ms": False}}}], None, "missing", None, 1),
            ([{"id": "a", "reportedTokens": {"input_tokens": 0, "output_tokens": 0},
               "timing": {"netSegments": {"active_call_ms": 0}}}], 0, "complete", 0, 0),
            ([{"id": "a", "reportedTokens": {"input_tokens": 20, "output_tokens": 3},
               "tokenUsageReceipt": {"partial": True}}], 23, "partial", None, 1),
        ]:
            with self.subTest(runs=runs):
                value = task_usage.observed_totals({"knowledgeUsage": {"runs": runs}})
                self.assertEqual(value, {"reportedTokens": tokens, "coverage": coverage,
                                         "activeMs": ms, "missingTiming": missing})

    def test_archiving_preserves_completion_without_implicitly_passing_review_or_acceptance(self):
        base = {"id": "task", "stage": "verify", "archivedAt": "2026-12-16",
                "git": {"committed": True}, "acceptanceMode": "device_after_commit",
                "execution": {"status": "complete", "review": {"verdict": "pass"}}}
        for changes, finished, reviewed, verified in [
            ({}, False, True, False),
            ({"verification": {"approved": True}}, True, True, True),
            ({"execution": {"review": {"verdict": "skipped"}},
              "manualCompletion": {"at": "2026-12-15", "reason": "manual note"}}, True, False, False),
            ({"execution": {"previousReview": {"verdict": "pass"}}}, False, False, False),
            ({"execution": {"review": {"verdict": "pass"}, "reviewBindingErrors": ["outdated"]}},
             False, False, False),
            ({"execution": {"status": "blocked"}, "verification": {"approved": True}}, False, False, True),
        ]:
            with self.subTest(changes=changes):
                for index, row in enumerate(self.rows({**base, **changes})):
                    self.assertEqual(row["queueState"], "archived")
                    facts = row["office"]
                    self.assertIs(facts["finished"], finished)
                    self.assertIs(facts["reviewed"], reviewed)
                    self.assertIs(facts["verified"], verified)
                    self.assertIs(facts["directed"], False)
                    if index and "manualCompletion" in changes:
                        self.assertEqual(row["manualCompletion"], {"at": "2026-12-15"})


if __name__ == "__main__":
    unittest.main()
