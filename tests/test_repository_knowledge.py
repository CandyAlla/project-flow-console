from __future__ import annotations

import copy
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import repository_knowledge as knowledge


@unittest.skipUnless(shutil.which("git"), "Git is required for temporary repository integration tests")
class RepositoryKnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="repository-knowledge-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.root = self.base / "project"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.root / "seed.txt").write_text("initial\n")
        self.git("add", "seed.txt")
        self.git("commit", "-qm", "initial")
        self.project_key = "example.com/team/project"

    def git(self, *args, root=None):
        result = subprocess.run(["git", "-c", "user.name=Knowledge Test", "-c", "user.email=knowledge@example.invalid",
                                 "-C", str(root or self.root), *args], text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def candidate(self, **changes):
        value = {"type": "pitfall", "scope": "project", "title": "读取存档前核对关卡配置", "content": "# 恢复存档\n\n先核对关卡配置，再恢复进度。",
                 "appliesTo": ["当前项目存档升级"], "nonScope": ["新建存档"],
                 "evidence": [{"source": "file", "reference": "src/save.py:42", "detail": "配置核对入口"}],
                 "suggestedTarget": "存档维护约定", "novelty": "防止恢复错误关卡", "status": "pending"}
        value.update(changes)
        return value

    def retain(self, candidate=None, source_entry_id="task:task-a:candidate-a", root=None):
        return knowledge.retain(root or self.root, candidate or self.candidate(), project_key=self.project_key,
                                source_entry_id=source_entry_id, source={"projectName": "临时测试项目", "taskId": "task-a", "taskTitle": "存档升级"})

    def path(self, item):
        return Path(item["repository"]["worktree"]) / item["repository"]["path"]

    def edit(self, item, *, content=None, metadata=None):
        path = self.path(item)
        header, body = path.read_text()[4:].split("\n---\n", 1)
        value = json.loads(header)
        value.update(metadata or {})
        if content is not None:
            body = "\n" + content + "\n"
        path.write_text("---\n" + json.dumps(value, ensure_ascii=False, indent=2) + "\n---\n" + body)

    def update(self, item, action, **kwargs):
        return knowledge.update(self.root, item["entryId"], action, expected_hash=item["repository"]["fileHash"],
                                project_key=self.project_key, **kwargs)

    def commit_library(self):
        self.git("add", "Doc/knowledge")
        self.git("commit", "-qm", "retain project experience")

    def test_missing_store_reads_are_empty_and_never_create_files(self):
        before = sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*"))
        self.assertFalse(knowledge.enabled(self.root))
        self.assertEqual(knowledge.scan(self.root), [])
        self.assertEqual(knowledge.search(self.root, "存档"), [])
        self.assertEqual(sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*")), before)

    def test_retention_writes_single_markdown_body_without_commit_or_publication(self):
        head = self.git("rev-parse", "HEAD")
        original_review = "2026-10-23T10:00:00+08:00"
        item = self.retain(self.candidate(reviewedAt=original_review))
        self.assertTrue(knowledge.enabled(self.root))
        manifest = json.loads((self.root / "Doc/knowledge/manifest.json").read_text())
        self.assertEqual(manifest, {"kind": "devconductor-project-knowledge", "schemaVersion": 1, "projectKey": self.project_key})
        self.assertEqual(item["entryId"], "repo:" + item["id"])
        self.assertEqual(item["origin"], "repository")
        self.assertEqual(item["status"], "approved")
        self.assertEqual(item["reviewedAt"], original_review)
        self.assertNotEqual(item["retainedAt"], original_review)
        self.assertEqual(item["repository"]["retention"], "retained")
        self.assertEqual(item["repository"]["publication"], "unpublished")
        self.assertEqual(item["repository"]["git"]["state"], "untracked")
        text = self.path(item).read_text()
        header, body = text[4:].split("\n---\n", 1)
        self.assertNotIn("content", json.loads(header))
        self.assertEqual(body.strip(), self.candidate()["content"])
        self.assertEqual(list((self.root / "Doc/knowledge/entries").glob("*.json")), [])
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(knowledge.search(self.root, "存档"), [])

    def test_retain_is_idempotent_and_different_content_does_not_overwrite(self):
        item = self.retain()
        path = self.path(item)
        before = (path.read_bytes(), path.stat().st_mtime_ns)
        again = self.retain()
        self.assertEqual(again["id"], item["id"])
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)
        with self.assertRaisesRegex(knowledge.RepositoryKnowledgeError, "不同内容"):
            self.retain(self.candidate(content="替换正文"))
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)

    def test_readable_names_and_manual_rename_preserve_identity_and_publication(self):
        item = self.update(self.retain(), "publish")
        self.assertEqual(self.path(item).name, "读取存档前核对关卡配置.md")
        original = self.path(item).read_bytes()
        renamed = self.path(item).with_name("存档恢复注意事项.md")
        self.path(item).rename(renamed)
        current = knowledge.read(self.root, item["entryId"], self.project_key)
        self.assertEqual(current["id"], item["id"])
        self.assertEqual(current["repository"]["publication"], "published")
        self.assertEqual(current["repository"]["fileHash"], item["repository"]["fileHash"])
        self.assertEqual(self.path(current), renamed)
        self.assertEqual(renamed.read_bytes(), original)
        self.assertEqual(knowledge.search(self.root, "存档")[0]["id"], item["entryId"])
        again = self.retain()
        self.assertEqual(self.path(again), renamed)
        self.assertEqual(len(list(renamed.parent.glob("*.md"))), 1)
        withdrawn = self.update(current, "unpublish")
        self.assertEqual(self.path(withdrawn), renamed)
        self.assertEqual(withdrawn["repository"]["publication"], "unpublished")
        self.assertEqual(knowledge.search(self.root, "存档"), [])

    def test_legacy_hash_filenames_remain_readable_writable_and_idempotent(self):
        item = self.retain()
        legacy = self.path(item).with_name(item["id"] + ".md")
        self.path(item).rename(legacy)
        old = knowledge.read(self.root, item["id"])
        self.assertEqual(self.path(self.retain()), legacy)
        self.assertEqual(self.path(self.update(old, "publish")), legacy)
        self.assertEqual(len(knowledge.scan(self.root)), 1)

    def test_duplicate_identity_under_two_names_blocks_reads_and_writes(self):
        item = self.retain()
        original = self.path(item).read_bytes()
        duplicate = self.path(item).with_name("重复副本.md")
        duplicate.write_bytes(original)
        for action in (lambda: knowledge.scan(self.root), lambda: knowledge.read(self.root, item["id"]),
                       lambda: self.update(item, "publish"), lambda: self.retain()):
            with self.assertRaisesRegex(knowledge.RepositoryKnowledgeError, "相同 ID"):
                action()
        self.assertEqual(self.path(item).read_bytes(), original)
        self.assertEqual(duplicate.read_bytes(), original)

    def test_same_title_sources_remain_distinct_without_overwriting(self):
        first = self.retain()
        original = self.path(first).read_bytes()
        second = self.retain(source_entry_id="task:other:rule")
        self.assertNotEqual(self.path(first), self.path(second))
        self.assertIn("读取存档前核对关卡配置", self.path(second).name)
        self.assertEqual(self.path(first).read_bytes(), original)
        self.assertEqual(knowledge.read(self.root, second["id"])["sourceEntryId"], "task:other:rule")

    def test_generated_names_are_portable_for_unsafe_long_and_reserved_titles(self):
        for index, title in enumerate(("../检查/广告\\超时:验收?*", "CON", "nul.txt", "状态" * 100, "...")):
            item = self.retain(self.candidate(title=title), source_entry_id=f"task:filename:{index}")
            path = self.path(item)
            self.assertEqual(path.parent, self.root.resolve() / "Doc/knowledge/entries")
            self.assertLessEqual(len(path.name.encode("utf-8")), 255)
            self.assertNotRegex(path.name, r'[<>:"/\\|?*]')
            self.assertNotIn(path.stem.casefold(), {"con", "nul.txt", "", ".."})
            self.assertEqual(knowledge.read(self.root, item["id"])["title"], title)

    def test_readable_filename_with_brackets_has_literal_git_status(self):
        item = self.retain(self.candidate(title="MAX[1.19.0]配置验收"))
        self.assertEqual(item["repository"]["git"]["state"], "untracked")
        self.commit_library()
        self.assertEqual(knowledge.read(self.root, item["id"])["repository"]["git"]["state"], "committed")

    def test_identity_survives_different_worktree_paths_and_source_ids_remain_distinct(self):
        first = self.retain()
        other_root = self.base / "another"
        other_root.mkdir()
        same = self.retain(root=other_root)
        other = self.retain(source_entry_id="task:task-b:candidate-b")
        self.assertEqual(first["id"], same["id"])
        self.assertNotEqual(first["id"], other["id"])
        self.assertRegex(first["id"], r"^[0-9a-f]{64}$")

    def test_local_commit_is_separate_from_publication_and_recall(self):
        item = self.retain()
        self.commit_library()
        committed = knowledge.read(self.root, item["id"])
        self.assertEqual(committed["repository"]["git"]["state"], "committed")
        self.assertEqual(committed["repository"]["publication"], "unpublished")
        self.assertEqual(knowledge.search(self.root, "存档"), [])
        published = self.update(committed, "publish")
        self.assertEqual(published["repository"]["publication"], "published")
        self.assertEqual(published["repository"]["git"]["state"], "modified")
        results = knowledge.search(self.root, "存档升级", project_key=self.project_key)
        self.assertEqual([row["id"] for row in results], [item["entryId"]])
        self.assertEqual(results[0]["status"], "active")
        self.assertEqual(results[0]["repository"]["fileHash"], published["repository"]["fileHash"])

    def test_body_and_applicability_edits_invalidate_publication_until_republished(self):
        for change in ("body", "conditions"):
            with self.subTest(change=change):
                item = self.update(self.retain(source_entry_id=f"task:task-a:{change}"), "publish")
                self.edit(item, content="# 恢复存档\n\n新版本只恢复已核对的存档。" if change == "body" else None,
                          metadata={"appliesTo": ["新增版本条件"]} if change == "conditions" else None)
                edited = knowledge.read(self.root, item["entryId"])
                self.assertEqual(edited["repository"]["publication"], "stale")
                self.assertEqual(knowledge.as_memory(edited)["status"], "deprecated")
                self.assertNotIn(item["entryId"], [row["id"] for row in knowledge.search(self.root, "存档")])
                self.assertNotEqual(edited["repository"]["contentHash"], item["repository"]["contentHash"])
                with self.assertRaisesRegex(knowledge.RepositoryKnowledgeError, "已变化"):
                    self.update(item, "publish")
                republished = self.update(edited, "publish")
                self.assertEqual(republished["repository"]["publication"], "published")
                self.assertIn(item["entryId"], [row["id"] for row in knowledge.search(self.root, "存档")])

    def test_published_entry_must_be_unpublished_before_ignore(self):
        published = self.update(self.retain(), "publish")
        with self.assertRaisesRegex(knowledge.RepositoryKnowledgeError, "先取消发布"):
            self.update(published, "review", decision="ignored")
        withdrawn = self.update(published, "unpublish")
        self.assertEqual(withdrawn["status"], "approved")
        self.assertEqual(withdrawn["repository"]["publication"], "unpublished")
        self.assertEqual(knowledge.search(self.root, "存档"), [])
        ignored = self.update(withdrawn, "review", decision="ignored")
        with self.assertRaisesRegex(knowledge.RepositoryKnowledgeError, "已保留"):
            self.update(ignored, "publish")
        restored = self.update(ignored, "review", decision="approved")
        self.assertEqual(restored["repository"]["publication"], "unpublished")

    def test_every_update_requires_current_file_hash(self):
        item = self.retain()
        before = self.path(item).read_bytes()
        for expected in ("", "not-a-hash", "0" * 64):
            for action in ("review", "publish", "unpublish"):
                with self.subTest(expected=expected, action=action), self.assertRaises(knowledge.RepositoryKnowledgeError):
                    knowledge.update(self.root, item["id"], action, decision="ignored", expected_hash=expected)
        self.assertEqual(self.path(item).read_bytes(), before)

    def test_invalid_action_and_review_decision_leave_file_unchanged(self):
        item = self.retain()
        before = self.path(item).read_bytes()
        for action, decision in (("delete", ""), ("scope", ""), ("review", "pending")):
            with self.assertRaises(knowledge.RepositoryKnowledgeError):
                self.update(item, action, decision=decision)
        self.assertEqual(self.path(item).read_bytes(), before)

    def test_shared_means_only_existing_remote_tracking_same_path_same_blob(self):
        item = self.retain()
        self.commit_library()
        remote = self.base / "remote.git"
        remote.mkdir()
        self.git("init", "--bare", "-q", root=remote)
        self.git("remote", "add", "origin", str(remote))
        self.git("push", "-q", "-u", "origin", "main")
        remote.rename(self.base / "offline-remote.git")
        shared = knowledge.read(self.root, item["id"])
        self.assertEqual(shared["repository"]["git"]["state"], "shared")
        self.assertIn("本地已知远端跟踪引用", shared["repository"]["git"]["detail"])
        self.assertIn("未联网核实", shared["repository"]["git"]["detail"])
        self.assertEqual(shared["repository"]["publication"], "unpublished")
        updated = self.update(shared, "publish")
        self.assertEqual(updated["repository"]["git"]["state"], "modified")
        self.commit_library()
        local_only = knowledge.read(self.root, item["id"])
        self.assertEqual(local_only["repository"]["git"]["state"], "committed")

    def test_checkout_and_branch_define_which_published_version_is_recalled(self):
        item = self.update(self.retain(), "publish")
        self.commit_library()
        worktree = self.base / "feature-worktree"
        self.git("worktree", "add", "-q", "-b", "feature", str(worktree), "HEAD")
        branch_item = knowledge.read(worktree, item["id"], self.project_key)
        self.assertEqual(branch_item["repository"]["branch"], "feature")
        self.assertEqual(branch_item["repository"]["worktree"], str(worktree.resolve()))
        self.edit(branch_item, content="feature 分支修改存档恢复条件")
        self.assertEqual(knowledge.search(worktree, "存档"), [])
        self.assertEqual([row["id"] for row in knowledge.search(self.root, "存档")], [item["entryId"]])

    def test_read_scan_and_search_do_not_change_files_index_or_refs(self):
        item = self.update(self.retain(), "publish")
        self.commit_library()
        tracked = [self.path(item), self.root / "Doc/knowledge/manifest.json", self.root / ".git/index"]
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in tracked}
        refs = self.git("show-ref")
        knowledge.read(self.root, item["id"])
        knowledge.scan(self.root)
        knowledge.search(self.root, "存档")
        self.assertEqual({path: (path.read_bytes(), path.stat().st_mtime_ns) for path in tracked}, before)
        self.assertEqual(self.git("show-ref"), refs)

    def test_scan_without_git_keeps_retention_and_publication_but_not_shared_claims(self):
        item = self.update(self.retain(), "publish")
        rows = knowledge.scan(self.root, include_git=False)
        self.assertEqual(rows[0]["repository"]["publication"], "published")
        self.assertEqual(rows[0]["repository"]["git"]["state"], "unknown")
        self.assertEqual(rows[0]["repository"]["head"], "")
        self.assertEqual(rows[0]["repository"]["fileHash"], item["repository"]["fileHash"])

    def test_cross_project_candidates_never_create_repository_store(self):
        for scope in ("cross-project", "team", "global-candidate", "", None):
            with self.subTest(scope=scope), self.assertRaises(knowledge.RepositoryKnowledgeError):
                self.retain(self.candidate(scope=scope))
        self.assertFalse((self.root / "Doc").exists())

    def test_manifest_project_identity_corruption_and_duplicate_fields_are_rejected(self):
        item = self.retain()
        manifest = self.root / "Doc/knowledge/manifest.json"
        original = manifest.read_text()
        with self.assertRaises(knowledge.RepositoryKnowledgeError):
            knowledge.read(self.root, item["id"], "another-project")
        for text in ("not json", '{"kind":"devconductor-project-knowledge","schemaVersion":99,"projectKey":"x"}',
                     '{"kind":"devconductor-project-knowledge","schemaVersion":1,"schemaVersion":1,"projectKey":"x"}'):
            with self.subTest(manifest=text):
                manifest.write_text(text)
                for action in (lambda: knowledge.scan(self.root), lambda: self.retain()):
                    with self.assertRaises(knowledge.RepositoryKnowledgeError):
                        action()
                self.assertEqual(manifest.read_text(), text)
        manifest.write_text(original)

    def test_invalid_entry_ids_never_escape_entries_directory(self):
        self.retain()
        for entry_id in ("../manifest", "/tmp/file", "repo:../../secret", "a.md", "", "A" * 64):
            with self.subTest(entry_id=entry_id), self.assertRaises(knowledge.RepositoryKnowledgeError):
                knowledge.read(self.root, entry_id)

    def test_symlink_directories_and_entry_files_are_rejected_without_touching_target(self):
        outside = self.base / "outside"
        outside.mkdir()
        (self.root / "Doc").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(knowledge.RepositoryKnowledgeError):
            self.retain()
        self.assertEqual(list(outside.iterdir()), [])
        (self.root / "Doc").unlink()
        item = self.retain()
        entry = self.path(item)
        target = outside / "original.md"
        target.write_bytes(entry.read_bytes())
        before = target.read_bytes()
        entry.unlink()
        entry.symlink_to(target)
        for action in (lambda: knowledge.read(self.root, item["id"]), lambda: knowledge.scan(self.root),
                       lambda: self.update(item, "publish"), lambda: self.retain()):
            with self.assertRaises(knowledge.RepositoryKnowledgeError):
                action()
        self.assertEqual(target.read_bytes(), before)

    def test_oversized_broken_and_duplicate_body_entries_are_rejected(self):
        item = self.retain()
        path = self.path(item)
        original = path.read_bytes()
        bad_values = [b"x" * (knowledge.MAX_ENTRY_BYTES + 1), b"\xff", b"# missing metadata\n"]
        for data in bad_values:
            with self.subTest(data_length=len(data)):
                path.write_bytes(data)
                with self.assertRaises(knowledge.RepositoryKnowledgeError):
                    knowledge.scan(self.root)
        path.write_bytes(original)
        self.edit(item, metadata={"content": "duplicate body"})
        with self.assertRaisesRegex(knowledge.RepositoryKnowledgeError, "重复保存"):
            knowledge.read(self.root, item["id"])

    def test_malformed_metadata_fields_raise_domain_errors_without_writes(self):
        item = self.retain()
        path = self.path(item)
        original = path.read_bytes()
        for metadata in ({"status": []}, {"evidence": [{"source": [], "reference": "x"}]}, {"publishedContentHash": {}}):
            with self.subTest(metadata=metadata):
                path.write_bytes(original)
                self.edit(item, metadata=metadata)
                malformed = path.read_bytes()
                with self.assertRaises(knowledge.RepositoryKnowledgeError):
                    knowledge.read(self.root, item["id"])
                self.assertEqual(path.read_bytes(), malformed)
        path.write_bytes(original)
        with self.assertRaises(knowledge.RepositoryKnowledgeError):
            self.retain(self.candidate(content="invalid\ud800text"), source_entry_id="invalid")

    def test_illegal_markdown_filename_and_wrong_source_identity_are_rejected(self):
        item = self.retain()
        invalid = self.path(item).parent / "unsafe.md"
        invalid.write_text("# not a valid entry")
        with self.assertRaises(knowledge.RepositoryKnowledgeError):
            knowledge.scan(self.root)
        invalid.unlink()
        self.edit(item, metadata={"sourceEntryId": "different-source"})
        with self.assertRaisesRegex(knowledge.RepositoryKnowledgeError, "来源不一致"):
            knowledge.read(self.root, item["id"])

    def test_search_is_bounded_and_only_returns_relevant_active_entries(self):
        first = self.update(self.retain(), "publish")
        second = self.update(self.retain(self.candidate(title="渲染卡顿", content="核对 shader 编译与渲染批次", appliesTo=["渲染性能"], nonScope=[]), "task:render:candidate"), "publish")
        self.assertEqual([row["id"] for row in knowledge.search(self.root, "存档恢复")], [first["entryId"]])
        self.assertEqual([row["id"] for row in knowledge.search(self.root, "shader")], [second["entryId"]])
        self.assertEqual(knowledge.search(self.root, "unrelated-query"), [])
        self.assertEqual(knowledge.search(self.root, "", max_chars=1), [])
        self.assertEqual(len(knowledge.search(self.root, "", limit=1)), 1)
        for kwargs in ({"limit": 0}, {"max_chars": 0}, {"limit": True}):
            with self.assertRaises(knowledge.RepositoryKnowledgeError):
                knowledge.search(self.root, "", **kwargs)

    def test_search_captures_head_and_branch_without_per_entry_git_or_remote_checks(self):
        item = self.update(self.retain(), "publish")
        with mock.patch.object(knowledge, "_git", wraps=knowledge._git) as commands:
            result = knowledge.search(self.root, "存档")
        self.assertEqual(result[0]["repository"]["head"], item["repository"]["head"])
        self.assertEqual(result[0]["repository"]["branch"], "main")
        self.assertEqual([call.args[1] for call in commands.call_args_list], ["rev-parse", "symbolic-ref"])
        self.assertEqual(result[0]["repository"]["git"]["state"], "unknown")

    def test_commit_recall_reads_pinned_publication_without_checkout_or_dirty_files(self):
        item = self.update(self.retain(), "publish")
        self.commit_library()
        pinned = self.git("rev-parse", "HEAD")
        expected = self.candidate()["content"]
        self.edit(item, content="New checkout content must not leak into pinned recall")
        self.git("add", "Doc/knowledge")
        self.git("commit", "-qm", "changed checkout knowledge")
        self.path(item).write_text("broken uncommitted content")
        before = (self.git("rev-parse", "HEAD"), self.git("status", "--porcelain=v1"), self.path(item).read_bytes())

        rows = knowledge.search_at_commit(self.root, pinned, "存档", project_key=self.project_key)
        self.assertEqual([row["id"] for row in rows], [item["entryId"]])
        self.assertEqual(rows[0]["content"], expected)
        self.assertEqual(rows[0]["repository"]["head"], pinned)
        self.assertEqual(rows[0]["repository"]["branch"], "")
        self.assertTrue(rows[0]["repository"]["readOnly"])
        self.assertEqual(knowledge.read_at_commit(self.root, pinned, item["entryId"])["content"], expected)
        self.assertEqual(before, (self.git("rev-parse", "HEAD"), self.git("status", "--porcelain=v1"), self.path(item).read_bytes()))

    def test_commit_recall_missing_store_does_not_fall_back_to_current_branch(self):
        empty = self.git("rev-parse", "HEAD")
        item = self.update(self.retain(), "publish")
        self.commit_library()
        self.assertEqual(knowledge.scan_at_commit(self.root, empty, self.project_key), [])
        self.assertEqual(knowledge.search_at_commit(self.root, empty, "存档"), [])
        with self.assertRaisesRegex(knowledge.RepositoryKnowledgeError, "未找到"):
            knowledge.read_at_commit(self.root, empty, item["entryId"])

    def test_commit_recall_rejects_invalid_commit_manifest_and_unsafe_tree(self):
        item = self.update(self.retain(), "publish")
        self.commit_library()
        pinned = self.git("rev-parse", "HEAD")
        for commit in ("HEAD", "--all", "0" * 40):
            with self.subTest(commit=commit), self.assertRaises(knowledge.RepositoryKnowledgeError):
                knowledge.search_at_commit(self.root, commit, "")
        with self.assertRaisesRegex(knowledge.RepositoryKnowledgeError, "身份不一致"):
            knowledge.search_at_commit(self.root, pinned, "", project_key="wrong/project")
        self.path(item).unlink()
        self.path(item).symlink_to(self.root / "seed.txt")
        self.commit_library()
        with self.assertRaisesRegex(knowledge.RepositoryKnowledgeError, "符号链接"):
            knowledge.search_at_commit(self.root, self.git("rev-parse", "HEAD"), "")

    def test_commit_recall_rejects_oversized_and_duplicate_entries(self):
        item = self.update(self.retain(), "publish")
        original = self.path(item).read_bytes()
        self.path(item).write_bytes(b"x" * (knowledge.MAX_ENTRY_BYTES + 1))
        self.commit_library()
        with self.assertRaisesRegex(knowledge.RepositoryKnowledgeError, "大小限制"):
            knowledge.scan_at_commit(self.root, self.git("rev-parse", "HEAD"))
        self.path(item).write_bytes(original)
        (self.path(item).parent / "duplicate.md").write_bytes(original)
        self.commit_library()
        with self.assertRaisesRegex(knowledge.RepositoryKnowledgeError, "相同 ID"):
            knowledge.scan_at_commit(self.root, self.git("rev-parse", "HEAD"))

    def test_memory_snapshot_is_independent_and_keeps_repository_evidence(self):
        item = self.update(self.retain(), "publish")
        original = copy.deepcopy(item)
        memory = knowledge.as_memory(item)
        self.assertEqual(memory["kind"], "pitfall")
        self.assertEqual(memory["scope"], "project")
        self.assertEqual(memory["repository"]["path"], item["repository"]["path"])
        self.assertEqual(memory["repository"]["head"], item["repository"]["head"])
        memory["repository"]["git"]["state"] = "modified"
        memory["evidence"][0]["detail"] = "changed"
        memory["appliesTo"].append("changed")
        self.assertEqual(item, original)


if __name__ == "__main__":
    unittest.main()
