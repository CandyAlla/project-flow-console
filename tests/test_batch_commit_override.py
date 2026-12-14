from __future__ import annotations

import copy
import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path

import batch_commit_override as override


class Controller:
    WorkflowError = RuntimeError

    def __init__(self, root: Path):
        self.root = root
        self.events = []

    def now_iso(self):
        return "2026-12-11T00:00:00Z"

    def add_event(self, task, message, kind="info"):
        self.events.append((message, kind))
        task.setdefault("events", []).append({"message": message, "kind": kind})

    def git_status(self, path):
        head = self.git("rev-parse", "HEAD")
        return {"head": head, "digest": "status-digest", "entries": []}

    def unfinished_git_operation(self, path):
        return ""

    def worktree_change_snapshot(self, path):
        result = {}
        for relative in ("src/feature.cs",):
            candidate = path / relative
            if candidate.exists():
                result[relative] = hashlib.sha256(candidate.read_bytes()).hexdigest()
        return result

    def execution_delivery_paths(self, task, snapshot, round_paths):
        fingerprints = (task.get("execution") or {}).get("taskChangedFileFingerprints") or {}
        return sorted(path for path, digest in fingerprints.items() if snapshot.get(path) == digest)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True,
                              capture_output=True, text=True).stdout.strip()


class BatchCommitOverrideTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="batch-commit-override-")
        self.root = Path(self.temp.name)
        self.c = Controller(self.root)
        self.git("init", "-q")
        self.git("config", "user.name", "Flow Test")
        self.git("config", "user.email", "flow@example.test")
        (self.root / "src").mkdir()
        (self.root / "src/feature.cs").write_text("class Feature { }")
        self.git("add", ".")
        self.git("commit", "-qm", "baseline")
        (self.root / "src/feature.cs").write_text("class Feature { public bool Enabled => true; }")
        digest = hashlib.sha256((self.root / "src/feature.cs").read_bytes()).hexdigest()
        self.task = {
            "id": next(iter(override.ALLOWED_TASK_IDS)),
            "stage": "execute", "maxStageIndex": 4,
            "acceptanceMode": "device_after_commit",
            "plan": {"approved": True}, "worktree": {"path": str(self.root)},
            "execution": {
                "status": "complete", "phase": "complete", "reviewStatus": "complete",
                "result": {"outcome": "ready_for_verification", "changed_files": ["src/feature.cs"]},
                "review": {"verdict": "needs_fix", "findings": [{"title": "known issue"}]},
                "previousReview": {"verdict": "needs_fix"},
                "completionBlockers": ["known issue"],
                "taskChangedFiles": ["src/feature.cs"],
                "taskChangedFileFingerprints": {"src/feature.cs": digest},
            },
            "verification": {"approved": False},
            "git": {"committed": False},
            "userInputHistory": [],
        }

    def tearDown(self):
        self.temp.cleanup()

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True,
                              capture_output=True, text=True).stdout.strip()

    def test_apply_routes_once_and_preserves_failed_review(self):
        before = copy.deepcopy(self.task["execution"])
        receipt = override.apply(self.c, self.task)
        self.assertEqual(self.task["stage"], "commit")
        self.assertEqual(self.task["maxStageIndex"], override.COMMIT_STAGE_INDEX)
        self.assertEqual(self.task["execution"], before)
        self.assertTrue(override.valid(self.c, self.task))
        self.assertEqual(receipt["basis"]["taskId"], self.task["id"])
        self.assertEqual(self.c.events[-1][1], "warning")

    def test_create_does_not_mutate_failure_ledger(self):
        before = copy.deepcopy(self.task)
        receipt = override.create(self.c, self.task)
        self.assertEqual(self.task, before)
        self.assertEqual(receipt["status"], "active")

    def test_file_or_head_change_invalidates(self):
        override.apply(self.c, self.task)
        (self.root / "src/feature.cs").write_text("class Feature { changed }")
        self.assertFalse(override.valid(self.c, self.task))
        self.task["execution"]["taskChangedFileFingerprints"]["src/feature.cs"] = hashlib.sha256(
            (self.root / "src/feature.cs").read_bytes()).hexdigest()
        self.assertFalse(override.valid(self.c, self.task))
        self.git("add", ".")
        self.git("commit", "-qm", "changed")
        self.assertFalse(override.valid(self.c, self.task))

    def test_new_report_or_user_input_invalidates(self):
        override.apply(self.c, self.task)
        self.task["execution"]["review"] = {"verdict": "pass", "findings": []}
        self.assertFalse(override.valid(self.c, self.task))
        self.task["execution"]["review"] = {"verdict": "needs_fix", "findings": [{"title": "known issue"}]}
        self.task["userInputHistory"].append({"note": "new input"})
        self.assertFalse(override.valid(self.c, self.task))

    def test_wrong_task_and_running_state_are_rejected(self):
        wrong = copy.deepcopy(self.task)
        wrong["id"] = "00000000-0000-0000-0000-000000000000"
        with self.assertRaises(RuntimeError):
            override.create(self.c, wrong)
        running = copy.deepcopy(self.task)
        running["activeJob"] = "execution"
        with self.assertRaises(RuntimeError):
            override.create(self.c, running)
        override.apply(self.c, self.task)
        self.task["activeJob"] = "execution"
        self.assertFalse(override.valid(self.c, self.task))

    def test_staging_same_bytes_keeps_receipt_and_committing_consumes_it(self):
        override.apply(self.c, self.task)
        self.git("add", "src/feature.cs")
        self.assertTrue(override.valid(self.c, self.task), "staging must not alter source basis")
        self.git("commit", "-qm", "delivery")
        self.assertFalse(override.valid(self.c, self.task))

    def test_plan_rule_and_result_changes_invalidate(self):
        override.apply(self.c, self.task)
        original = copy.deepcopy(self.task)
        for key, change in (("plan", {"approved": True, "markdown": "changed plan"}),
                            ("ruleContract", {"digest": "changed-rules"})):
            with self.subTest(key=key):
                candidate = copy.deepcopy(original)
                candidate[key] = change
                self.assertFalse(override.valid(self.c, candidate))
        self.task["execution"]["result"]["outcome"] = "blocked"
        self.assertFalse(override.valid(self.c, self.task))

    def test_pending_or_partial_without_proven_artifacts_cannot_apply(self):
        candidates = [copy.deepcopy(self.task) for _ in range(4)]
        candidates[0]["execution"]["result"]["outcome"] = "blocked"
        candidates[1]["execution"]["taskChangedFiles"] = []
        candidates[2]["execution"]["taskChangedFileFingerprints"]["src/feature.cs"] = "stale"
        candidates[3]["plan"]["approved"] = False
        for candidate in candidates:
            with self.subTest(candidate=candidate):
                with self.assertRaises(RuntimeError):
                    override.create(self.c, candidate)

    def test_apply_stops_automatic_continuation_without_erasing_issues(self):
        automatic = {"enabled": True, "status": "waiting_for_change", "nextRetryAt": 1}
        self.task["execution"]["automaticRecovery"] = automatic
        override.apply(self.c, self.task)
        self.assertFalse(automatic["enabled"])
        self.assertEqual(automatic["status"], "paused")
        self.assertIsNone(automatic["nextRetryAt"])
        self.assertEqual(self.task["execution"]["completionBlockers"], ["known issue"])
        self.assertTrue(override.valid(self.c, self.task))
        self.assertFalse(self.task["verification"]["approved"])
        self.task["stage"] = "execute"
        with self.assertRaises(RuntimeError):
            override.create(self.c, self.task)


if __name__ == "__main__":
    unittest.main()
