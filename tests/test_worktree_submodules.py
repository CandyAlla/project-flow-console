import copy
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import server
from scripts import worktree_submodules as modules


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, text=True, check=True, capture_output=True).stdout.strip()


class WorktreeSubmoduleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        env = mock.patch.dict(os.environ, HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                              GIT_ALLOW_PROTOCOL="file", GIT_AUTHOR_NAME="test", GIT_AUTHOR_EMAIL="test@example.org",
                              GIT_COMMITTER_NAME="test", GIT_COMMITTER_EMAIL="test@example.org")
        env.start()
        self.addCleanup(env.stop)
        self.origin = self.make_repo("origin")
        self.repo = self.make_repo("host")
        self.target = self.root / "linked"
        self.path = "Assets/SDK test"
        self.source = self.repo / self.path
        self.destination = self.target / self.path

    def make_repo(self, name):
        repo = self.root / name
        repo.mkdir()
        git(repo, "init", "-b", "main")
        (repo / "tracked").write_text(name)
        git(repo, "add", "tracked")
        git(repo, "commit", "-m", "seed")
        return repo

    def add(self, nested=False, linked=True):
        if nested:
            self.leaf = self.make_repo("nested")
            git(self.origin, "submodule", "add", str(self.leaf), "Inner")
            git(self.origin, "commit", "-am", "add nested")
        git(self.repo, "submodule", "add", "--name", "kit", str(self.origin), self.path)
        if nested:
            git(self.source, "submodule", "update", "--init", "--recursive")
        git(self.repo, "commit", "-am", "lock SDK")
        if linked:
            git(self.repo, "worktree", "add", "-b", "worktree/linked", str(self.target))
        self.oid = git(self.repo, "rev-parse", "HEAD:" + self.path)

    def test_local_exact_revision_no_dirty_files_nested_no_remote_mutation(self):
        self.add(nested=True)
        (self.source / "tracked").write_text("new head")
        git(self.source, "commit", "-am", "ahead of gitlink")
        (self.source / "tracked").write_text("primary dirty")
        (self.source / "Inner/tracked").write_text("nested dirty")
        self.leaf.rename(self.root / "offline-leaf")
        self.origin.rename(self.root / "offline-sdk")
        before = (self.repo / ".git/config").read_bytes()
        with mock.patch.dict(os.environ, GIT_ALLOW_PROTOCOL=""):
            log = modules.initialize(self.repo, self.target)
        self.assertNotIn("非交互拉取", log)
        self.assertIn("Inner", log)
        self.assertEqual(self.oid, git(self.destination, "rev-parse", "HEAD"))
        self.assertEqual((self.destination / "tracked").read_text(), "origin")
        self.assertEqual((self.destination / "Inner/tracked").read_text(), "nested")
        self.assertEqual((self.source / "tracked").read_text(), "primary dirty")
        self.assertEqual((self.source / "Inner/tracked").read_text(), "nested dirty")
        self.assertEqual(git(self.destination, "config", "--get", "remote.origin.url"), str(self.origin))
        self.assertEqual(git(self.destination / "Inner", "config", "--get", "remote.origin.url"), str(self.leaf))
        self.assertEqual((self.repo / ".git/config").read_bytes(), before)
        self.assertEqual(git(self.target, "status", "--porcelain"), "")

    def test_cache_miss_falls_back_to_locked_commit_then_preserves_changes(self):
        self.add()
        (self.origin / "tracked").write_text("only available from origin")
        git(self.origin, "commit", "-am", "new")
        expected = git(self.origin, "rev-parse", "HEAD")
        git(self.target, "update-index", "--cacheinfo", f"160000,{expected},{self.path}")
        git(self.target, "commit", "-m", "pin another revision")
        output = modules.initialize(self.repo, self.target)
        self.assertIn("非交互拉取", output)
        self.assertEqual(git(self.destination, "rev-parse", "HEAD"), expected)
        (self.destination / "tracked").write_text("keep")
        with self.assertRaisesRegex(modules.PreparationError, "未提交"):
            modules.initialize(self.repo, self.target)
        self.assertEqual((self.destination / "tracked").read_text(), "keep")

    def test_offline_https_origin_is_not_replaced_and_partial_checkout_retries(self):
        self.add()
        origin = "https://example.invalid/test.git"
        git(self.repo, "config", "submodule.kit.url", origin)
        before = (self.repo / ".git/config").read_bytes()
        with mock.patch.dict(os.environ, GIT_ALLOW_PROTOCOL=""):
            modules.initialize(self.repo, self.target)
            self.assertEqual(git(self.destination, "remote", "get-url", "origin"), origin)
            (self.source / "tracked").write_text("second revision")
            git(self.source, "commit", "-am", "new cache revision")
            picked = git(self.source, "rev-parse", "HEAD")
            git(self.target, "update-index", "--cacheinfo", f"160000,{picked},{self.path}")
            with self.assertRaisesRegex(modules.PreparationError, "暂存版本"):
                modules.initialize(self.repo, self.target)
            self.assertEqual(git(self.destination, "rev-parse", "HEAD"), self.oid)
            git(self.target, "commit", "-m", "new pin")
            report = modules.initialize(self.repo, self.target)
            self.assertNotIn("非交互拉取", report)
            self.assertEqual(git(self.destination, "rev-parse", "HEAD"), picked)
            self.assertEqual(git(self.destination, "remote", "get-url", "origin"), origin)
        self.assertEqual((self.repo / ".git/config").read_bytes(), before)

    def test_interrupted_fetch_is_visible_sanitized_and_retryable(self):
        self.add()
        private = "https://example.invalid/PRIVATE-LOCATION.git"
        git(self.repo, "config", "submodule.kit.url", private)
        # Move the isolated cache out of reach, then put it back for the retry.
        cache = self.repo / ".git/modules/kit"
        offline = self.root / "offline"
        cache.rename(offline)
        observed = []
        with mock.patch.dict(os.environ, GIT_ALLOW_PROTOCOL=""):
            with self.assertRaisesRegex(modules.PreparationError, "SDK test.*重试") as caught:
                modules.initialize(self.repo, self.target, notify=observed.append)
            self.assertIn("非交互拉取", str(observed))
            self.assertNotIn("PRIVATE-LOCATION", str(caught.exception) + str(observed))
            self.assertEqual(git(self.target, "rev-parse", "HEAD"), git(self.repo, "rev-parse", "HEAD"))
            offline.rename(cache)
            self.assertIn("已核对", modules.initialize(self.repo, self.target))
            self.assertEqual(git(self.destination, "rev-parse", "HEAD"), self.oid)

    def test_deinitialized_primary_cache_needs_no_checkout(self):
        self.add()
        git(self.repo, "submodule", "deinit", "--", self.path)
        self.origin.rename(self.root / "offline")
        with mock.patch.dict(os.environ, GIT_ALLOW_PROTOCOL=""):
            self.assertIn("已核对", modules.initialize(self.repo, self.target))
        self.assertEqual(git(self.destination, "rev-parse", "HEAD"), self.oid)
        self.assertFalse((self.source / ".git").exists())

    def test_noninteractive_timeout_kills_child_and_leaves_parent_environment(self):
        flag = self.root / "on-disk"
        child = f"import time,pathlib;time.sleep(1.8);pathlib.Path({str(flag)!r}).touch()"
        script = (
            f"import os,subprocess,sys,time; assert not sys.stdin.read();"
            "assert os.environ['GIT_TERMINAL_PROMPT']=='0' and os.environ['GIT_ASKPASS']=='false';"
            f"subprocess.Popen([sys.executable,'-c',{child!r}]);time.sleep(12)"
        )
        with mock.patch.dict(os.environ, GIT_TERMINAL_PROMPT="1"):
            with self.assertRaisesRegex(modules.PreparationError, "超时"):
                modules.run([sys.executable, "-c", script], self.root, timeout=.8)
            self.assertEqual(os.environ["GIT_TERMINAL_PROMPT"], "1")
        time.sleep(1)
        self.assertFalse(flag.exists())

    def test_normal_controller_create_and_retry_with_offline_remote(self):
        self.add(linked=False)
        self.origin.rename(self.root / "offline")
        profile = copy.deepcopy(server.PROJECT_PROFILE)
        task_id = "f416dc2b-7e95-456f-85ea-1bf3ef6f00c3"
        base = git(self.repo, "rev-parse", "HEAD")
        task = {"id": task_id, "title": "test", "stage": "worktree", "maxStageIndex": 3, "events": [],
                "worktree": {"path": str(self.target), "name": "linked", "branch": "worktree/linked",
                             "base": base, "dispatchCommit": base}, "execution": {},
                "plan": {"approved": True}, "paths": {"planRelative": "plan.md"}}
        with mock.patch.multiple(server, PROJECT_PROFILE=profile, REPO_ROOT=self.repo, WORKTREES_ROOT=self.root,
                                 INITIALIZE_SUBMODULES=True, TASKS={task_id:task}, TASK_ROOT=self.root / "tasks",
                                 save_task_locked=mock.DEFAULT, get_task_copy=server.get_task_state_copy,
                                 require_plan_unblocked=mock.DEFAULT, bind_plan_to_worktree=mock.DEFAULT):
            preview = server.worktree_preview(task)
            self.assertIn("优先", preview)
            self.assertNotIn("submodule initialization disabled", preview)
            self.assertNotIn("Note: no fetch", preview)
            self.assertFalse(self.target.exists())
            server._worktree_job(task_id)
            live = server.TASKS[task_id]
            self.assertEqual(live["worktree"]["status"], "ready")
            self.assertEqual(live["stage"], "execute")
            self.assertIn("复用本地提交", live["worktree"]["output"])
            self.assertEqual(git(self.destination, "rev-parse", "HEAD"), self.oid)
            self.assertIn("已核对", server.finish_existing_worktree(live, self.target))
