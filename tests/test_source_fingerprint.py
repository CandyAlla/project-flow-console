from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import verification_results


class SourceFingerprintTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name).resolve()
        self.git("init", "-q")
        self.git("config", "user.name", "Evidence Test")
        self.git("config", "user.email", "evidence@example.invalid")
        self.git("config", "core.autocrlf", "false")
        self.git("config", "core.fileMode", "true")
        (self.repo / "main.py").write_text("print(1)\n")
        self.commit()

    def git(self, *args, data=None):
        result = subprocess.run(["git", *args], cwd=self.repo, input=data, capture_output=True, check=True)
        return result.stdout

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "fixture")

    def fingerprint(self, excludes=()):
        return verification_results.source_fingerprint(self.repo, excludes)

    def test_dirty_content_changes_at_same_head_and_is_stable_through_stage_commit(self):
        first = self.fingerprint()
        head = self.git("rev-parse", "HEAD")
        (self.repo / "main.py").write_text("print(2)\n")
        changed = self.fingerprint()
        self.assertNotEqual(first, changed)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.git("add", "main.py")
        self.assertEqual(self.fingerprint(), changed)
        self.git("commit", "-qm", "same content")
        self.assertEqual(self.fingerprint(), changed)

    def test_untracked_paths_and_binary_bytes_survive_stage_commit(self):
        before = self.fingerprint()
        (self.repo / "new\nasset.bin").write_bytes(b"\x00\xffpayload")
        changed = self.fingerprint()
        self.assertNotEqual(before, changed)
        self.commit()
        self.assertEqual(self.fingerprint(), changed)

    def test_index_skip_flags_cannot_hide_changed_working_content(self):
        for flag in ("assume-unchanged", "skip-worktree"):
            with self.subTest(flag=flag):
                before = self.fingerprint()
                head = self.git("rev-parse", "HEAD")
                self.git("update-index", "--" + flag, "main.py")
                (self.repo / "main.py").write_text("print(7)\n")
                self.assertNotEqual(self.fingerprint(), before)
                self.assertEqual(self.git("rev-parse", "HEAD"), head)
                self.git("update-index", "--no-" + flag, "main.py")
                (self.repo / "main.py").write_text("print(1)\n")

    def test_absent_sparse_file_is_unknown_not_unchecked_index_proof(self):
        self.git("update-index", "--skip-worktree", "main.py")
        (self.repo / "main.py").unlink()
        with self.assertRaisesRegex(ValueError, "跳过检出的源码文件不存在"):
            self.fingerprint()

    def test_local_git_ignore_mode_setting_does_not_hide_executable_change(self):
        before = self.fingerprint()
        self.git("config", "core.fileMode", "false")
        (self.repo / "main.py").chmod(0o755)
        self.assertNotEqual(self.fingerprint(), before)
        self.assertEqual(self.git("config", "core.fileMode").strip(), b"false")

    def test_deletion_symlink_and_executable_mode_are_content(self):
        before = self.fingerprint()
        (self.repo / "main.py").chmod(0o755)
        executable = self.fingerprint()
        self.assertNotEqual(before, executable)
        self.commit()
        self.assertEqual(self.fingerprint(), executable)
        (self.repo / "pointer").symlink_to("main.py")
        linked = self.fingerprint()
        self.commit()
        self.assertEqual(self.fingerprint(), linked)
        (self.repo / "pointer").unlink()
        (self.repo / "pointer").symlink_to("other.py")
        self.assertNotEqual(self.fingerprint(), linked)
        (self.repo / "main.py").unlink()
        removed = self.fingerprint()
        self.commit()
        self.assertEqual(self.fingerprint(), removed)

    def test_only_exact_controller_artifact_is_excluded(self):
        docs = self.repo / "Docs"
        docs.mkdir()
        generated = docs / "task.html"
        generated.write_text("rendered task 1")
        (docs / "requirements.md").write_text("real requirement 1")
        self.commit()
        before = self.fingerprint([generated])
        generated.write_text("rendered task 2")
        self.assertEqual(self.fingerprint(["Docs/task.html"]), before)
        (docs / "requirements.md").write_text("real requirement 2")
        self.assertNotEqual(self.fingerprint([generated]), before)

    def test_does_not_write_objects_or_execute_clean_filter(self):
        (self.repo / ".gitattributes").write_text("*.filtered filter=must-not-run\n")
        (self.repo / "tracked.filtered").write_text("same length 1")
        self.commit()
        self.git("config", "filter.must-not-run.clean", "touch FILTER_RAN; cat")
        (self.repo / "new.filtered").write_text("must stay local")
        (self.repo / "tracked.filtered").write_text("same length 2")
        count_before = self.git("count-objects", "-v")
        self.fingerprint()
        self.assertEqual(self.git("count-objects", "-v"), count_before)
        self.assertFalse((self.repo / "FILTER_RAN").exists())

    def test_filtered_eol_normalization_is_conservative_not_executed(self):
        (self.repo / ".gitattributes").write_text("*.txt text eol=lf\n")
        self.commit()
        (self.repo / "normalized.txt").write_bytes(b"line\r\n")
        raw = self.fingerprint()
        self.git("add", "normalized.txt")
        indexed = self.fingerprint()
        self.assertNotEqual(raw, indexed)
        self.assertEqual(self.fingerprint(), indexed)

    def test_changed_file_during_capture_fails_closed(self):
        (self.repo / "main.py").write_text("print(2)\n")
        run = subprocess.run

        def changing(command, *args, **kwargs):
            result = run(command, *args, **kwargs)
            if "hash-object" in command:
                (self.repo / "main.py").write_text("print(3)\n")
            return result

        with mock.patch.object(verification_results.subprocess, "run", side_effect=changing):
            with self.assertRaisesRegex(ValueError, "核对期间文件发生变化"):
                self.fingerprint()

    def create_nested(self):
        nested = self.repo / "nested"
        nested.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=nested, check=True)
        subprocess.run(["git", "config", "user.name", "Nested Test"], cwd=nested, check=True)
        subprocess.run(["git", "config", "user.email", "nested@example.invalid"], cwd=nested, check=True)
        (nested / "lib.py").write_text("value = 1\n")
        subprocess.run(["git", "add", "lib.py"], cwd=nested, check=True)
        subprocess.run(["git", "commit", "-qm", "nested"], cwd=nested, check=True)
        self.commit()
        return nested

    def test_initialized_dirty_and_uninitialized_submodule_are_distinct(self):
        nested = self.create_nested()
        initialized = self.fingerprint()
        (nested / "lib.py").write_text("value = 2\n")
        self.assertNotEqual(self.fingerprint(), initialized)
        (nested / "lib.py").write_text("value = 1\n")
        self.assertEqual(self.fingerprint(), initialized)
        parked = tempfile.TemporaryDirectory()
        self.addCleanup(parked.cleanup)
        shutil.move(str(nested / ".git"), str(Path(parked.name) / "git-hidden"))
        (nested / "lib.py").unlink()
        self.assertNotEqual(self.fingerprint(), initialized)

    def test_staging_updated_gitlink_does_not_change_actual_initialized_source(self):
        nested = self.create_nested()
        (nested / "lib.py").write_text("value = 2\n")
        subprocess.run(["git", "commit", "-qam", "new nested source"], cwd=nested, check=True)
        before = self.fingerprint()
        self.git("add", "nested")
        self.assertEqual(self.fingerprint(), before)
        self.git("commit", "-qm", "record nested source")
        self.assertEqual(self.fingerprint(), before)

    def test_nonempty_gitlink_without_git_metadata_fails_closed(self):
        head = self.git("rev-parse", "HEAD").decode().strip()
        self.git("update-index", "--add", "--cacheinfo", "160000," + head + ",nested")
        nested = self.repo / "nested"
        nested.mkdir()
        (nested / "lib.py").write_text("actual runtime content")
        with self.assertRaisesRegex(ValueError, "有实际内容但缺少有效 Git 工作区"):
            self.fingerprint()

    def test_dangling_symlink_replacing_gitlink_is_hashed_without_following_target(self):
        head = self.git("rev-parse", "HEAD").decode().strip()
        self.git("update-index", "--add", "--cacheinfo", "160000," + head + ",nested")
        link = self.repo / "nested"
        link.symlink_to("../missing-outside-one")
        first = self.fingerprint()
        link.unlink()
        link.symlink_to("../missing-outside-two")
        self.assertNotEqual(self.fingerprint(), first)


if __name__ == "__main__":
    unittest.main()
