from __future__ import annotations

import base64
import contextlib
import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock
from urllib.parse import quote

import knowledge_portability
from memory_hub import MemoryStore
import repository_knowledge
import server


class RepositoryKnowledgeFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="repository-knowledge-flow-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-b", "main")
        self.git("config", "user.name", "Knowledge Test")
        self.git("config", "user.email", "knowledge@example.test")
        (self.repo / "README.md").write_text("isolated test repository\n")
        self.git("add", "README.md")
        self.git("commit", "-m", "baseline")
        self.other = self.root / "other-branch"
        self.git("worktree", "add", "-b", "old-release", str(self.other))
        patcher = mock.patch.multiple(server, REPO_ROOT=self.repo, DOCS_ROOT=self.root, WORKSPACE_ROOT=self.root,
            RUNTIME_BASE=self.root / "runtime", TASK_ROOT=self.root / "runtime" / "tasks",
            PROJECT_ID="fixture", PROJECT_NAME="Fixture",
            PROJECT_KEY="github.com/test/fixture", REPOSITORY_URL="https://github.com/test/fixture.git",
            PROJECT_PROFILE={"knowledgeRepository": {"enabled": True, "worktree": str(self.repo)}},
            MEMORY_SETTINGS={"enabled": False}, SKILL_CHAINS={}, TASKS={}, ACTIVE_THREADS={},
            ACTIVE_PROCESSES={}, ACTIVE_APP_TURNS={}, CHECKOUT_GIT_OPERATIONS=set())
        patcher.start()
        self.addCleanup(patcher.stop)
        saver = mock.patch.object(server, "save_task_locked")
        saver.start()
        self.addCleanup(saver.stop)

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(["git", "-C", str(cwd or self.repo), *args], check=True,
                              text=True, capture_output=True).stdout.strip()

    def candidate(self, **overrides) -> dict:
        return {"id": "candidate-one", "type": "runbook", "title": "Adapter evidence",
                "content": "Check adapter configuration before changing dependencies.", "scope": "project",
                "appliesTo": ["Adapter changes"], "nonScope": ["Device acceptance remains separate"],
                "evidence": [{"source": "file", "reference": "README.md:1", "detail": "Source inspected"}],
                "suggestedTarget": "Project handbook", "novelty": "Explicit adapter evidence",
                "status": "pending", "reviewedAt": "", "publishedMemoryId": "", "publishedAt": "", **overrides}

    def task(self, *, task_id="00000000-0000-0000-0000-000000000001", worktree=None, **candidate_overrides) -> dict:
        task = {"id": task_id, "title": "Fixture delivery", "events": [], "stage": "discuss",
                "activeJob": None, "jobState": "idle", "worktree": {"path": str(worktree or self.repo)},
                "git": {"committed": False, "commitId": ""}, "verification": {"approved": False},
                "knowledge": {"generatedAt": "2026-11-02", "candidates": [self.candidate(**candidate_overrides)]}}
        server.TASKS[task_id] = task
        return task

    def keep(self, task: dict) -> dict:
        return server.manage_knowledge_entry(f"task:{task['id']}:candidate-one", "review", {"decision": "approved"})["candidate"]

    def update(self, item: dict, action: str, **payload) -> dict:
        return server.manage_knowledge_entry(item["entryId"], action,
            {"repositoryWorktree": item["repository"]["worktree"], "expectedHash": item["repository"]["fileHash"], **payload})["candidate"]

    def test_task_retain_writes_markdown_preserves_snapshot_and_deduplicates_views(self):
        task = self.task()
        original = copy.deepcopy(task["knowledge"]["candidates"][0])
        pending = server.get_task_copy(task["id"])["knowledge"]["candidates"][0]
        self.assertTrue(pending["repositoryEnabled"])
        item = self.keep(task)
        self.assertEqual(item["origin"], "repository")
        self.assertEqual(item["repository"]["publication"], "unpublished")
        self.assertTrue((self.repo / item["repository"]["path"]).is_file())
        stored = task["knowledge"]["candidates"][0]
        self.assertEqual({k: stored[k] for k in ("content", "evidence", "scope")}, {k: original[k] for k in ("content", "evidence", "scope")})
        self.assertEqual(server.get_task_copy(task["id"])["knowledge"]["candidates"][0]["entryId"], item["entryId"])
        self.assertEqual(len(server.list_knowledge_candidates()), 1)
        self.assertEqual(len(self.git("log", "--oneline").splitlines()), 1)

    def test_legacy_review_route_uses_repository_retention(self):
        task = self.task()
        result = server.review_knowledge_candidate(task["id"], "candidate-one", "approved")
        self.assertEqual(result["knowledge"]["candidates"][0]["origin"], "repository")
        self.assertEqual(len(repository_knowledge.scan(self.repo)), 1)

    def test_retain_uses_current_review_timestamp_and_failed_retain_keeps_local_review(self):
        task = self.task(status="ignored", reviewedAt="2026-01-01")
        with mock.patch.object(server, "now_iso", return_value="2026-11-02T16:00:00+08:00"):
            item = self.keep(task)
        self.assertEqual(item["reviewedAt"], "2026-11-02T16:00:00+08:00")
        task = self.task(task_id="00000000-0000-0000-0000-000000000002", worktree=self.root / "missing", status="ignored", reviewedAt="2026-01-01")
        before = copy.deepcopy(task["knowledge"]["candidates"][0])
        with self.assertRaises(server.WorkflowError):
            self.keep(task)
        self.assertEqual(task["knowledge"]["candidates"][0], before)

    def test_library_keeps_and_exports_distinct_worktree_versions_of_one_source(self):
        item = self.keep(self.task(worktree=self.other))
        self.git("add", "Doc/knowledge", cwd=self.other)
        self.git("commit", "-m", "branch knowledge", cwd=self.other)
        self.git("merge", "old-release")
        path = self.repo / item["repository"]["path"]
        path.write_text(path.read_text().replace("Check adapter configuration", "Different main configuration"))
        rows = server.list_knowledge_candidates()
        self.assertEqual(len(rows), 2)
        self.assertEqual({row["entryId"] for row in rows}, {item["entryId"]})
        self.assertEqual({row["repository"]["worktree"] for row in rows}, {str(self.repo), str(self.other)})
        exported = server.export_knowledge_items([{"entryId": row["entryId"], "repositoryWorktree": row["repository"]["worktree"]} for row in rows])
        self.assertEqual({row["content"] for row in exported}, {row["content"] for row in rows})
        self.assertEqual(len({row["content"] for row in exported}), 2)

    def test_imported_project_retention_and_repository_export_preserve_provenance(self):
        source = {"projectKey": "github.com/test/sender", "taskId": "sender-task", "projectName": "Sender"}
        package = knowledge_portability.build_package([{**self.candidate(), "source": source}], exported_at="2026-11-02")
        imported = server.import_knowledge_package({"filename": "knowledge.json", "base64": base64.b64encode(json.dumps(package).encode()).decode()})["candidates"][0]
        item = server.manage_knowledge_entry(imported["entryId"], "review", {"decision": "approved"})["candidate"]
        self.assertEqual(item["source"]["projectName"], "Sender")
        self.assertEqual(server.read_imported_knowledge()[0]["repositoryKnowledge"]["entryId"], item["entryId"])
        exported = server.export_knowledge_items([{"entryId": item["entryId"], "repositoryWorktree": str(self.repo)}])
        self.assertEqual(exported[0]["content"], item["content"])
        self.assertEqual(exported[0]["source"]["taskId"], "sender-task")
        self.assertNotIn("repository", exported[0])

    def test_cross_project_retention_and_publication_still_use_memory_hub(self):
        task = self.task(scope="cross-project")
        item = self.keep(task)
        self.assertEqual(item["origin"], "task")
        self.assertFalse((self.repo / "Doc/knowledge").exists())
        client = mock.Mock()
        client.create.return_value = {"id": "team-memory"}
        with mock.patch.object(server, "MemoryClient", return_value=client), mock.patch.object(server, "MEMORY_SETTINGS", {"enabled": True, "teamId": "team"}):
            server.publish_knowledge_candidate(task["id"], "candidate-one")
        self.assertEqual(client.create.call_args.args[0]["scope"], "team")

    def test_migration_selects_approved_projects_is_idempotent_and_reports_active_source(self):
        first = self.task(status="approved", worktree=self.root / "deleted-worktree")
        second = self.task(task_id="00000000-0000-0000-0000-000000000002", status="approved")
        second["activeJob"] = "execution"
        second["worktree"]["path"] = str(self.other)
        first["knowledge"]["candidates"].extend([self.candidate(id="pending"), self.candidate(id="ignored", status="ignored"),
                                                  self.candidate(id="team", status="approved", scope="cross-project")])
        before = copy.deepcopy(first)
        response = server.migrate_project_knowledge()
        self.assertEqual((response["ok"], response["migrated"], response["failed"]), (False, 1, 1))
        self.assertIn(second["id"], response["errors"][0]["entryId"])
        self.assertEqual(len(repository_knowledge.scan(self.repo)), 1)
        self.assertEqual(first["knowledge"]["candidates"][0]["content"], before["knowledge"]["candidates"][0]["content"])
        self.assertEqual(first["git"], before["git"])
        linked = server.get_task_copy(first["id"])["knowledge"]["candidates"][0]
        self.assertEqual(linked["repository"]["worktree"], str(self.repo))
        second["activeJob"] = None
        repeated = server.migrate_project_knowledge()
        self.assertEqual((repeated["migrated"], repeated["failed"]), (1, 0))
        self.assertEqual(server.migrate_project_knowledge()["migrated"], 0)
        self.assertTrue(all(item["repository"]["publication"] == "unpublished" for item in repository_knowledge.scan(self.repo)))

    def test_files_obtained_from_git_are_discovered_without_local_candidates(self):
        item = self.keep(self.task())
        self.git("add", "Doc/knowledge")
        self.git("commit", "-m", "knowledge")
        self.git("merge", "main", cwd=self.other)
        server.TASKS.clear()
        with mock.patch.object(server, "PROJECT_PROFILE", {"knowledgeRepository": {"enabled": True, "worktree": str(self.other)}}):
            discovered = server.list_knowledge_candidates()
        self.assertEqual([row["entryId"] for row in discovered], [item["entryId"]])
        self.assertEqual(discovered[0]["repository"]["worktree"], str(self.other))
        self.assertEqual(discovered[0]["taskId"], "")

    def test_git_received_source_cannot_bypass_repository_guards_through_legacy_entry(self):
        task = self.task()
        item = self.keep(task)
        del task["knowledge"]["candidates"][0]["repositoryKnowledge"]
        source = f"task:{task['id']}:candidate-one"
        for action, payload in (("scope", {"scope": "cross-project"}), ("review", {"decision": "ignored"}), ("publish", {})):
            with self.subTest(action=action), self.assertRaises(server.WorkflowError):
                server.manage_knowledge_entry(source, action, payload)
        self.assertEqual(task["knowledge"]["candidates"][0]["scope"], "project")
        self.assertEqual(repository_knowledge.read(self.repo, item["entryId"])["status"], "approved")

    def test_missing_checkout_allows_only_unlinked_local_dismissal_or_scope_change(self):
        task = self.task(worktree=self.root / "missing")
        source = f"task:{task['id']}:candidate-one"
        ignored = server.manage_knowledge_entry(source, "review", {"decision": "ignored"})
        self.assertEqual(ignored["candidate"]["status"], "ignored")
        changed = server.manage_knowledge_entry(source, "scope", {"scope": "cross-project"})
        self.assertEqual(changed["candidate"]["scope"], "cross-project")
        task["worktree"]["path"] = str(self.repo)
        task["knowledge"]["candidates"][0]["scope"] = "project"
        item = self.keep(task)
        (self.repo / item["repository"]["path"]).unlink()
        with self.assertRaises(repository_knowledge.RepositoryKnowledgeError):
            server.manage_knowledge_entry(source, "scope", {"scope": "cross-project"})

    def test_migration_conflict_fails_first_link_but_preserves_later_repository_edits(self):
        task = self.task(status="approved")
        source = f"task:{task['id']}:candidate-one"
        existing = repository_knowledge.retain(self.repo, self.candidate(content="Conflicting repository conclusion"),
            project_key=server.PROJECT_KEY, source_entry_id=source, source={})
        result = server.migrate_project_knowledge()
        self.assertEqual((result["migrated"], result["failed"]), (0, 1))
        self.assertNotIn("repositoryKnowledge", task["knowledge"]["candidates"][0])
        path = self.repo / existing["repository"]["path"]
        path.unlink()
        self.assertEqual(server.migrate_project_knowledge()["migrated"], 1)
        path.write_text(path.read_text().replace("Check adapter configuration", "New repository guidance"))
        edited = path.read_bytes()
        result = server.migrate_project_knowledge()
        self.assertEqual((result["migrated"], result["failed"]), (0, 0))
        self.assertEqual(path.read_bytes(), edited)

    def test_combined_real_repository_and_hub_search_share_one_item_and_character_budget(self):
        class ClosingMemoryStore(MemoryStore):
            @contextlib.contextmanager
            def connect(self):
                connection = super().connect()
                try:
                    with connection:
                        yield connection
                finally:
                    connection.close()
        store = ClosingMemoryStore(self.root / "memory.db")
        for index in range(3):
            store.create({"teamId": "fixture", "scope": "team", "title": f"Adapter team {index}", "content": "r" * 60})
        client = mock.Mock()
        client.search.side_effect = lambda **kwargs: store.search({"teamId": "fixture", "projectKey": kwargs["project_key"],
                                                                   "query": kwargs["query"], "limit": 8, "maxChars": 6000})
        repo_items = []
        for index in range(2):
            item = repository_knowledge.retain(self.repo, self.candidate(id=f"rule-{index}"), project_key=server.PROJECT_KEY,
                source_entry_id=f"fixture:{index}", source={})
            repo_items.append(repository_knowledge.update(self.repo, item["entryId"], "publish",
                expected_hash=item["repository"]["fileHash"], project_key=server.PROJECT_KEY))
        task = self.task()
        with mock.patch.object(server, "MemoryClient", return_value=client), mock.patch.object(server, "MEMORY_SETTINGS", {"enabled": True, "maxItems": 3, "maxChars": 6000}):
            server.shared_memory_context(task, "execution", "Adapter")
        memories = [snapshot["memory"] for snapshot in task["knowledgeUsage"]["snapshots"].values()]
        self.assertEqual(len(memories), 3)
        self.assertEqual([memory["scope"] for memory in memories], ["project", "project", "team"])
        for item in repo_items:
            (self.repo / item["repository"]["path"]).unlink()
        long_conditions = self.candidate(title="Adapter rule", content="a" * 40, appliesTo=["Adapter " + "x" * 160], nonScope=["y" * 34])
        item = repository_knowledge.retain(self.repo, long_conditions, project_key=server.PROJECT_KEY, source_entry_id="fixture:long", source={})
        repository_knowledge.update(self.repo, item["entryId"], "publish", expected_hash=item["repository"]["fileHash"], project_key=server.PROJECT_KEY)
        task.pop("knowledgeUsage")
        with mock.patch.object(server, "MemoryClient", return_value=client), mock.patch.object(server, "MEMORY_SETTINGS", {"enabled": True, "maxItems": 8, "maxChars": 300}):
            server.shared_memory_context(task, "execution", "Adapter")
        memories = [snapshot["memory"] for snapshot in task["knowledgeUsage"]["snapshots"].values()]
        self.assertEqual([memory["id"] for memory in memories], [item["entryId"]])
        size = sum(len(memory["title"]) + len(memory["content"]) + sum(len(json.dumps(memory[key], ensure_ascii=False))
                   for key in ("appliesTo", "nonScope") if memory.get(key)) for memory in memories)
        self.assertLessEqual(size, 300)

    def test_task_branch_controls_retention_and_recall_without_fallback(self):
        main_task = self.task()
        item = self.update(self.keep(main_task), "publish")
        old_task = self.task(task_id="00000000-0000-0000-0000-000000000002", worktree=self.other)
        server.shared_memory_context(old_task, "execution", "Adapter")
        self.assertEqual(old_task["knowledgeUsage"]["recalls"][-1]["status"], "empty")
        self.assertFalse(old_task["knowledgeUsage"]["snapshots"])
        old_task["worktree"]["path"] = str(self.root / "missing")
        server.shared_memory_context(old_task, "execution", "Adapter")
        self.assertEqual(old_task["knowledgeUsage"]["recalls"][-1]["status"], "unavailable")
        with self.assertRaisesRegex(server.WorkflowError, "不会改读"):
            self.keep(old_task)
        old_task["worktree"]["path"] = str(self.other)
        retained = self.keep(old_task)
        self.assertEqual(retained["repository"]["worktree"], str(self.other))
        self.assertEqual(repository_knowledge.read(self.repo, item["entryId"])["repository"]["publication"], "published")

    def test_reserved_worktree_recalls_selected_commit_and_preserves_live_files(self):
        item = self.update(self.keep(self.task()), "publish")
        self.git("add", "Doc/knowledge")
        self.git("commit", "-m", "published adapter rule")
        commit = self.git("rev-parse", "HEAD")
        path = self.repo / item["repository"]["path"]
        path.write_text(path.read_text().replace("Check adapter configuration", "Unrelated current configuration"))
        dirty = path.read_bytes()
        task = self.task(task_id="00000000-0000-0000-0000-000000000002", worktree=self.root / "reserved")
        task["worktree"].update(status="idle", base=commit, dispatchCommit=commit)
        task["discussion"] = {"codeContext": None}
        context = server.planning_code_context(task)
        server.shared_memory_context(task, "discussion", "Adapter", context)
        self.assertEqual(task["knowledgeUsage"]["recalls"][-1]["status"], "matched")
        snapshot = next(iter(task["knowledgeUsage"]["snapshots"].values()))["memory"]
        self.assertIn("Check adapter configuration", snapshot["content"])
        self.assertEqual(snapshot["repository"]["commit"], commit)
        self.assertEqual(server.repository_source_state(task, item["entryId"])["status"], "active")
        self.assertFalse(Path(task["worktree"]["path"]).exists())
        self.assertEqual(path.read_bytes(), dirty)
        with mock.patch.object(server, "PROJECT_PROFILE", {"knowledgeRepository": {"enabled": False}}):
            self.assertEqual(server.repository_source_state(task, item["entryId"])["status"], "missing")

    def test_precreation_discovers_selected_commit_without_current_checkout_manifest(self):
        item = self.update(self.keep(self.task()), "publish")
        self.git("add", "Doc/knowledge")
        self.git("commit", "-m", "published adapter rule")
        commit = self.git("rev-parse", "HEAD")
        self.git("checkout", "--detach", "HEAD~1")
        self.assertFalse((self.repo / "Doc/knowledge/manifest.json").exists())
        task = self.task(task_id="00000000-0000-0000-0000-000000000002", worktree=self.root / "reserved")
        task["worktree"].update(status="idle", base=commit)
        client = mock.Mock()
        client.search.return_value = [{"id": "shared-project", "scope": "project", "content": "wrong branch"}]
        with mock.patch.object(server, "PROJECT_PROFILE", {}), \
                mock.patch.object(server, "MEMORY_SETTINGS", {"enabled": True}), \
                mock.patch.object(server, "MemoryClient", return_value=client):
            server.shared_memory_context(task, "discussion", "Adapter")
        self.assertEqual(task["knowledgeUsage"]["recalls"][-1]["status"], "matched")
        memories = [snapshot["memory"]["id"] for snapshot in task["knowledgeUsage"]["snapshots"].values()]
        self.assertEqual(memories, [item["entryId"]])

    def test_precreation_empty_commit_and_invalid_base_never_read_current_checkout(self):
        empty_commit = self.git("rev-parse", "HEAD")
        self.update(self.keep(self.task()), "publish")
        task = self.task(task_id="00000000-0000-0000-0000-000000000002", worktree=self.root / "reserved")
        task["worktree"].update(status="validated", base=empty_commit)
        server.shared_memory_context(task, "plan", "Adapter")
        self.assertEqual(task["knowledgeUsage"]["recalls"][-1]["status"], "empty")
        self.assertFalse(task["knowledgeUsage"]["snapshots"])
        task["worktree"]["base"] = "missing-branch"
        server.shared_memory_context(task, "plan", "Adapter")
        self.assertEqual(task["knowledgeUsage"]["recalls"][-1]["status"], "unavailable")

    def test_missing_established_checkout_never_recalls_base_commit(self):
        item = self.update(self.keep(self.task()), "publish")
        self.git("add", "Doc/knowledge")
        self.git("commit", "-m", "published adapter rule")
        commit = self.git("rev-parse", "HEAD")
        for case in ("ready", "imported", "executed", "previous-context"):
            with self.subTest(case=case):
                task = self.task(task_id="00000000-0000-0000-0000-000000000002", worktree=self.root / "lost")
                task["worktree"].update(status="idle", base=commit)
                if case == "ready":
                    task["worktree"]["status"] = "ready"
                elif case == "imported":
                    task["worktree"]["imported"] = True
                elif case == "executed":
                    task["maxStageIndex"] = server.STAGE_INDEX["execute"]
                else:
                    task["discussion"] = {"codeContext": {"mode": "worktree"}}
                server.shared_memory_context(task, "discussion", "Adapter")
                self.assertEqual(task["knowledgeUsage"]["recalls"][-1]["status"], "unavailable")
                self.assertFalse(task["knowledgeUsage"]["snapshots"])
                self.assertEqual(server.repository_source_state(task, item["entryId"])["status"], "missing")

    def test_publish_recall_unpublish_never_write_memory_hub_and_preserve_history(self):
        task = self.task()
        item = self.keep(task)
        with mock.patch.object(server, "MemoryClient") as client:
            server.shared_memory_context(task, "execution", "Adapter")
            self.assertFalse(task["knowledgeUsage"]["snapshots"])
            published = self.update(item, "publish")
            server.shared_memory_context(task, "execution", "Adapter")
            self.assertEqual(len(task["knowledgeUsage"]["snapshots"]), 1)
            usage = next(iter(task["knowledgeUsage"]["items"].values()))
            usage["decision"] = "action"
            snapshots = copy.deepcopy(task["knowledgeUsage"]["snapshots"])
            self.update(published, "unpublish")
            server.shared_memory_context(task, "review", "Adapter")
            self.assertEqual(task["knowledgeUsage"]["sources"][item["entryId"]]["status"], "deprecated")
            self.assertEqual(task["knowledgeUsage"]["snapshots"], snapshots)
            client.assert_not_called()

    def test_modification_and_deletion_invalidate_source_without_erasing_snapshot(self):
        task = self.task()
        item = self.update(self.keep(task), "publish")
        server.shared_memory_context(task, "execution", "Adapter")
        snapshots = copy.deepcopy(task["knowledgeUsage"]["snapshots"])
        path = self.repo / item["repository"]["path"]
        path.write_text(path.read_text().replace("Check adapter configuration", "Inspect adapter configuration"))
        copied = server.get_task_copy(task["id"])
        self.assertEqual(copied["knowledgeUsage"]["sources"][item["entryId"]]["status"], "deprecated")
        path.unlink()
        copied = server.get_task_copy(task["id"])
        self.assertEqual(copied["knowledgeUsage"]["sources"][item["entryId"]]["status"], "missing")
        self.assertEqual(copied["knowledgeUsage"]["snapshots"], snapshots)

    def test_manual_confirmation_rejects_historical_digest_after_repository_content_changes(self):
        task = self.task()
        item = self.update(self.keep(task), "publish")
        prompt = server.shared_memory_context(task, "execution", "Adapter")
        usage_id = next(iter(task["knowledgeUsage"]["items"]))
        run_id = server.knowledge_usage.begin_run(task, "execution", prompt, "cli", self.repo)
        server.knowledge_usage.mark_run(task, run_id, "completed")
        server.knowledge_usage.apply_output(task, run_id, {"knowledge_usage": [{
            "usage_id": usage_id, "decision": "action", "reason": "Inspect adapter evidence", "action": "Read README evidence",
            "required": True, "plan_ref": "", "code_refs": ["README.md:1"], "check_ids": [], "manual_case_ids": [],
        }]}, self.repo, "execution")
        usage = task["knowledgeUsage"]["items"][usage_id]
        self.assertTrue(usage["canConfirm"])
        previous_digest = usage["evidenceDigest"]
        snapshots = copy.deepcopy(task["knowledgeUsage"]["snapshots"])
        path = self.repo / item["repository"]["path"]
        path.write_text(path.read_text().replace("Check adapter configuration", "New adapter requirements"))
        # No GET or new recall has refreshed the persistent source state yet.
        self.assertEqual(task["knowledgeUsage"]["sources"][item["entryId"]]["status"], "active")
        with self.assertRaisesRegex(server.WorkflowError, "证据已经变化"):
            server.confirm_knowledge_usage(task["id"], usage_id, {"evidenceDigest": previous_digest, "note": "Old page confirmation"})
        self.assertNotIn("manualConfirmation", usage)
        self.assertEqual(task["knowledgeUsage"]["sources"][item["entryId"]]["status"], "deprecated")
        self.assertEqual(task["knowledgeUsage"]["snapshots"], snapshots)

    def test_hub_project_memories_are_filtered_but_team_memories_remain(self):
        task = self.task()
        self.update(self.keep(task), "publish")
        client = mock.Mock()
        client.search.return_value = [{"id": "old-project", "scope": "project", "status": "active", "title": "Old project", "content": "Wrong branch"},
                                     {"id": "team-rule", "scope": "team", "status": "active", "title": "Team rule", "content": "Reusable rule"}]
        with mock.patch.object(server, "MemoryClient", return_value=client), mock.patch.object(server, "MEMORY_SETTINGS", {"enabled": True}):
            server.shared_memory_context(task, "execution", "Adapter")
        ids = {snapshot["memory"]["id"] for snapshot in task["knowledgeUsage"]["snapshots"].values()}
        self.assertNotIn("old-project", ids)
        self.assertIn("team-rule", ids)
        self.assertTrue(any(value.startswith("repo:") for value in ids))

    def test_project_manifest_discovery_isolates_old_branch_without_breaking_legacy_hub_projects(self):
        task = self.task(worktree=self.other)
        client = mock.Mock()
        client.search.return_value = [{"id": "legacy-project", "scope": "project", "status": "active", "title": "Adapter old shared rule", "content": "Unversioned project rule"},
                                     {"id": "team-rule", "scope": "team", "status": "active", "title": "Team rule", "content": "Reusable rule"}]
        with mock.patch.object(server, "PROJECT_PROFILE", {}), mock.patch.object(server, "MEMORY_SETTINGS", {"enabled": True}), \
                mock.patch.object(server, "MemoryClient", return_value=client):
            self.assertFalse(server.knowledge_repository_mode(task))
            server.shared_memory_context(task, "execution", "Adapter")
            ids = {snapshot["memory"]["id"] for snapshot in task["knowledgeUsage"]["snapshots"].values()}
            self.assertEqual(ids, {"legacy-project", "team-rule"})
            task.pop("knowledgeUsage")
            item = repository_knowledge.retain(self.repo, self.candidate(), project_key=server.PROJECT_KEY,
                                               source_entry_id="fixture:main-only", source={})
            repository_knowledge.update(self.repo, item["entryId"], "publish", expected_hash=item["repository"]["fileHash"], project_key=server.PROJECT_KEY)
            self.assertTrue(server.knowledge_repository_mode(task))
            self.assertEqual(server.knowledge_repository_root(task), self.other)
            self.assertFalse((self.other / "Doc/knowledge/manifest.json").exists())
            server.shared_memory_context(task, "execution", "Adapter")
            ids = {snapshot["memory"]["id"] for snapshot in task["knowledgeUsage"]["snapshots"].values()}
            self.assertEqual(ids, {"team-rule"})

    def test_explicit_checkout_and_hash_are_required_and_same_id_on_other_branch_is_independent(self):
        item = self.keep(self.task())
        self.git("add", "Doc/knowledge")
        self.git("commit", "-m", "knowledge")
        self.git("merge", "main", cwd=self.other)
        for payload in ({}, {"repositoryWorktree": str(self.repo)}, {"repositoryWorktree": str(self.root), "expectedHash": "bad"}):
            with self.subTest(payload=payload), self.assertRaises(server.WorkflowError):
                server.manage_knowledge_entry(item["entryId"], "publish", payload)
        self.update(item, "publish")
        self.assertEqual(repository_knowledge.read(self.other, item["entryId"])["repository"]["publication"], "unpublished")
        with self.assertRaises(repository_knowledge.RepositoryKnowledgeError):
            self.update(item, "unpublish")
        with self.assertRaisesRegex(server.WorkflowError, "跨项目"):
            self.update(item, "scope", scope="cross-project")

    def test_manifest_discovery_and_post_routes_are_explicit(self):
        task = self.task()
        item = self.keep(task)
        with mock.patch.object(server, "PROJECT_PROFILE", {}):
            self.assertTrue(server.knowledge_repository_mode())
            self.assertTrue(server.knowledge_repository_mode({"worktree": {"path": str(self.other)}}))
            self.assertEqual(server.knowledge_repository_root({"worktree": {"path": str(self.other)}}), self.other)
        handler = server.WorkflowHandler.__new__(server.WorkflowHandler)
        handler.host_allowed = lambda: True
        handler.token_allowed = lambda: True
        handler.send_json = mock.Mock()
        handler.send_error_json = mock.Mock()
        handler.path = f"/api/knowledge/{quote(item['entryId'], safe='')}/publish"
        handler.read_json = lambda: {"repositoryWorktree": str(self.repo), "expectedHash": item["repository"]["fileHash"]}
        handler.do_POST()
        self.assertEqual(handler.send_json.call_args.args[0]["candidate"]["repository"]["publication"], "published")
        handler.path = "/api/knowledge/migrate-project-knowledge"
        handler.read_json = lambda: {"worktree": str(self.other)}
        handler.do_POST()
        handler.send_error_json.assert_called_once()


if __name__ == "__main__":
    unittest.main()
