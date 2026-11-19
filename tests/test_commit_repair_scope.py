"""Explicit repair scopes bind real bytes while retaining protected ownership."""
from __future__ import annotations

import copy
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import commit_repair_scope as scope


class RepairScopeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        for name in ("owned.py", "plan.md", "foreign.cs", "protected.txt", "protected-mixed.txt"):
            (self.root / name).write_text("original " + name + "\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.task = {"id": "repair-task", "worktree": {"path": str(self.root)}, "execution": {
            "taskChangedFiles": ["owned.py", "protected.txt"],
            "taskMixedChangedFiles": ["plan.md", "protected-mixed.txt"],
            "taskChangedFileFingerprints": {"owned.py": "a" * 64, "protected.txt": "b" * 64},
            "result": {"verification": [{"status": "failed"}]}, "review": {"verdict": "needs_fix"}}}
        self.paths = ["foreign.cs", "owned.py", "plan.md"]
        for name in self.paths:
            (self.root / name).write_text("authorized repair " + name + "\n")
        self.c = scope._ReadOnlyGitContext

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, stderr=subprocess.PIPE).decode().strip()

    def capture(self):
        return scope.capture(self.c, self.task, self.paths)

    def test_capture_preserves_original_ownership_and_git(self):
        task_before = copy.deepcopy(self.task)
        status_before = self.git("status", "--porcelain=v1")
        observed = self.capture()
        self.assertEqual(observed["paths"], self.paths)
        self.assertEqual(observed["ownershipBefore"]["plan.md"], {"owned": False, "mixed": True, "fingerprint": None})
        self.assertEqual(observed["ownershipBefore"]["foreign.cs"], {"owned": False, "mixed": False, "fingerprint": None})
        self.assertTrue(observed["fullSourceRevision"].startswith("content-v1:"))
        self.assertEqual(self.task, task_before)
        self.assertEqual(self.git("status", "--porcelain=v1"), status_before)
        scope.validate_files(self.task, observed)

    def test_stage_and_unstage_do_not_expire_content_review(self):
        observed = self.capture()
        self.git("add", "--", *self.paths)
        after = scope.validate(self.c, self.task, observed)
        self.assertNotEqual(after["gitDigest"], observed["gitDigest"])
        self.assertEqual(scope.stable_basis(after), scope.stable_basis(observed))
        self.git("reset", "-q", "HEAD", "--", *self.paths)
        scope.validate_files(self.task, observed)

    def test_partial_staging_also_preserves_identical_working_bytes(self):
        observed = self.capture()
        self.git("add", "--", "owned.py")
        scope.validate_files(self.task, observed)

    def test_content_head_and_branch_changes_invalidate_review(self):
        observed = self.capture()
        (self.root / "owned.py").write_text("different repair\n")
        with self.assertRaises(ValueError):
            scope.validate_files(self.task, observed)
        (self.root / "owned.py").write_text("authorized repair owned.py\n")
        self.git("commit", "--allow-empty", "-qm", "new head with same working bytes")
        with self.assertRaisesRegex(ValueError, "HEAD"):
            scope.validate_files(self.task, observed)
        current = self.capture()
        self.git("checkout", "-qb", "new-branch")
        with self.assertRaisesRegex(ValueError, "分支"):
            scope.validate_files(self.task, current)

    def test_missing_selection_and_new_unselected_edit_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "精确覆盖"):
            scope.capture(self.c, self.task, ["owned.py"])
        observed = self.capture()
        (self.root / "protected.txt").write_text("another writer\n")
        with self.assertRaisesRegex(ValueError, "精确覆盖"):
            scope.validate_files(self.task, observed)

    def test_untracked_file_is_not_silently_adopted(self):
        (self.root / "new.py").write_text("new file")
        with self.assertRaisesRegex(ValueError, "未跟踪"):
            scope.capture(self.c, self.task, self.paths + ["new.py"])

    def test_delete_rename_and_symlink_are_rejected(self):
        (self.root / "foreign.cs").unlink()
        with self.assertRaises(ValueError):
            self.capture()
        (self.root / "foreign.cs").write_text("authorized repair foreign.cs\n")
        self.git("mv", "foreign.cs", "renamed.cs")
        with self.assertRaises(ValueError):
            scope.capture(self.c, self.task, ["renamed.cs", "owned.py", "plan.md"])
        self.git("reset", "-q", "HEAD", "--", "foreign.cs", "renamed.cs")
        (self.root / "renamed.cs").unlink()
        (self.root / "foreign.cs").symlink_to(self.root / "owned.py")
        with self.assertRaises(ValueError):
            self.capture()

    def test_unfinished_git_and_hidden_index_flags_are_rejected(self):
        merge_head = self.root / self.git("rev-parse", "--git-path", "MERGE_HEAD")
        merge_head.write_text(self.git("rev-parse", "HEAD") + "\n")
        with self.assertRaisesRegex(ValueError, "未完成"):
            self.capture()
        merge_head.unlink()
        self.git("update-index", "--assume-unchanged", "protected.txt")
        (self.root / "protected.txt").write_text("hidden unselected change")
        with self.assertRaisesRegex(ValueError, "隐藏"):
            self.capture()

    def test_only_selected_ownership_changes_after_explicit_adoption(self):
        observed = self.capture()
        before = copy.deepcopy(self.task)
        with self.assertRaisesRegex(ValueError, "未包含"):
            scope.require_adopted(self.task, observed)
        scope.adopt(self.task, observed, "review-finished")
        execution = self.task["execution"]
        self.assertEqual(execution["taskChangedFiles"], sorted(self.paths + ["protected.txt"]))
        self.assertEqual(execution["taskMixedChangedFiles"], ["protected-mixed.txt"])
        self.assertEqual(execution["taskChangedFileFingerprints"]["protected.txt"], "b" * 64)
        self.assertEqual(execution["result"], before["execution"]["result"])
        self.assertEqual(execution["review"], before["execution"]["review"])
        history = execution[scope.HISTORY]
        self.assertEqual(history[0]["before"], observed["ownershipBefore"])
        self.assertEqual(history[0]["basis"], scope.stable_basis(observed))
        with self.assertRaisesRegex(ValueError, "归属已变化"):
            scope.validate_files(self.task, observed)
        scope.validate_files(self.task, observed, allow_adopted=True)
        scope.require_adopted(self.task, observed)
        scope.adopt(self.task, observed, "retry-save")
        self.assertEqual(len(execution[scope.HISTORY]), 1)

    def test_manual_fingerprint_rewrite_cannot_impersonate_adoption(self):
        observed = self.capture()
        e = self.task["execution"]
        e["taskChangedFiles"] = sorted(set(e["taskChangedFiles"]) | set(self.paths))
        e["taskMixedChangedFiles"] = ["protected-mixed.txt"]
        e["taskChangedFileFingerprints"].update(observed["fingerprints"])
        with self.assertRaisesRegex(ValueError, "归属已变化"):
            scope.validate_files(self.task, observed, allow_adopted=True)

    def test_changed_ownership_during_review_is_not_overwritten(self):
        observed = self.capture()
        self.task["execution"]["taskChangedFileFingerprints"]["owned.py"] = "c" * 64
        before = copy.deepcopy(self.task)
        with self.assertRaisesRegex(ValueError, "归属已变化"):
            scope.adopt(self.task, observed, "review-finished")
        self.assertEqual(self.task, before)

    def test_invalid_paths_and_foreign_task_cannot_reuse_scope(self):
        for paths in ([], ["../outside"], ["owned.py", "owned.py"], [str(self.root / "owned.py")], ["./owned.py"]):
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                scope.capture(self.c, self.task, paths)
        observed = self.capture()
        other = copy.deepcopy(self.task)
        other["id"] = "different-task"
        with self.assertRaisesRegex(ValueError, "其他任务"):
            scope.validate_files(other, observed)
        with self.assertRaisesRegex(ValueError, "其他任务"):
            scope.adopt(other, observed, "review-finished")

    def test_prompt_requires_task_necessity_for_mixed_and_foreign_paths(self):
        text = scope.prompt(self.capture())
        for item in ("工作区实际字节", "混合或不属于本任务", "必要性", "不能因为用户选中了文件就报告通过", "不 Stage、Commit"):
            self.assertIn(item, text)


if __name__ == "__main__":
    unittest.main()
