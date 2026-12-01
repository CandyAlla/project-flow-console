import json
import threading
import unittest
import subprocess
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

import server
import repository_knowledge
import task_manager
import test_repository_knowledge_flow as fixtures
from test_task_manager import MAPPING, result as catalog_source


class RepositoryKnowledgeHttpTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.RepositoryKnowledgeFlowTests("runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.WorkflowHandler)
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = "http://127.0.0.1:" + str(self.httpd.server_port)

    def request(self, path, payload=None):
        headers = {"X-Requirement-Flow-Token": server.SESSION_TOKEN}
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode()
        with urlopen(Request(self.base + path, data=data, headers=headers), timeout=20) as response:
            return json.load(response)

    def enable_version_following(self):
        root = task_manager.manager_root(server.RUNTIME_BASE)
        root.mkdir(parents=True)
        (root / "settings.json").write_text('{"enabled":true}', encoding="utf-8")
        server.PROJECT_PROFILE = {"knowledgeRepository": {"enabled": True, "followTaskManagerVersion": True}}
        self.fixture.git("branch", "-m", "worktree/feature-2.2.0", cwd=self.fixture.other)

    def select_manager_version(self, version, status="current"):
        state = self.request("/api/task-manager/version", {
            "projectId": server.PROJECT_ID, "version": version, "status": status,
        })
        self.assertEqual(state["versionPrefs"][version], status)

    def test_picker_combines_catalog_and_checkout_versions_and_updates_the_manager(self):
        self.enable_version_following()
        manager = task_manager.Manager(task_manager.manager_root(server.RUNTIME_BASE))
        manager.connect_source(server.PROJECT_ID, catalog_source([{"key": "planned", "version": "2.3.0"}]), MAPPING, {})
        manager.set_version("other-project", "8.0.0", "current")
        self.fixture.git("branch", "-m", "feature/2.1.0")
        self.select_manager_version("2.1.0")
        task = self.fixture.task(worktree=self.fixture.repo)
        before = self.request("/api/task-manager/state?project=fixture")
        picker = self.request("/api/knowledge/versions")
        self.assertTrue(picker["ok"])
        self.assertTrue(picker["enabled"])
        self.assertEqual(picker["currentVersion"], "2.1.0")
        choices = {row["version"]: row for row in picker["versions"]}
        self.assertEqual(set(choices), {"2.1.0", "2.2.0", "2.3.0"})
        self.assertEqual(len(choices), len(picker["versions"]))
        self.assertEqual(choices["2.1.0"]["worktree"], str(self.fixture.repo))
        self.assertTrue(choices["2.2.0"]["available"])
        self.assertEqual(choices["2.2.0"]["worktree"], str(self.fixture.other))
        self.assertFalse(choices["2.3.0"]["available"])
        self.assertTrue(choices["2.3.0"]["reason"])
        self.assertEqual(self.request("/api/task-manager/state?project=fixture"), before)

        saved = self.request("/api/knowledge/versions", {"version": "2.2.0"})
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["currentVersion"], "2.2.0")
        self.assertEqual(self.request("/api/task-manager/state?project=fixture")["versionPrefs"],
                         {"2.1.0": "planned", "2.2.0": "current"})
        self.assertEqual(self.request("/api/knowledge")["knowledgeRepository"]["worktree"], str(self.fixture.other))
        self.assertEqual(server.knowledge_repository_root(task), self.fixture.repo)
        self.assertEqual(manager.state("other-project")["versionPrefs"], {"8.0.0": "current"})
        self.select_manager_version("2.1.0")
        self.assertEqual(self.request("/api/knowledge/versions")["currentVersion"], "2.1.0")

    def test_picker_accepts_known_versions_without_a_unique_checkout_and_rejects_unknown_versions(self):
        self.enable_version_following()
        self.fixture.git("branch", "-m", "feature/2.1.0")
        self.select_manager_version("2.1.0")
        self.select_manager_version("2.4.0", "planned")
        self.fixture.git("worktree", "add", "-b", "feature/2.4.0_Android", str(self.fixture.root / "android"))
        route = "/api/knowledge/versions"
        choices = {row["version"]: row for row in self.request(route)["versions"]}
        self.assertTrue(choices["2.2.0"]["available"])
        self.assertFalse(choices["2.4.0"]["available"])
        self.assertNotIn("2.4.0_Android", choices)

        self.fixture.git("worktree", "add", "-b", "feature/2.2.0", str(self.fixture.root / "duplicate"))
        ambiguous = next(row for row in self.request(route)["versions"] if row["version"] == "2.2.0")
        self.assertFalse(ambiguous["available"])
        self.assertTrue(ambiguous["reason"])
        for version in ("2.2.0", "2.4.0"):
            with self.subTest(version=version):
                saved = self.request(route, {"version": version})
                self.assertEqual(saved["currentVersion"], version)
                self.assertFalse(next(row["available"] for row in saved["versions"] if row["version"] == version))
                state = self.request("/api/task-manager/state?project=fixture")
                self.assertEqual(state["versionPrefs"][version], "current")
                for path, payload in (("/api/knowledge", None), ("/api/knowledge/migrate-project-knowledge", {})):
                    with self.assertRaises(HTTPError) as error:
                        self.request(path, payload)
                    with error.exception as response:
                        self.assertIn(version, json.load(response)["error"])
                self.assertEqual(server.knowledge_repository_root({"worktree": {"path": str(self.fixture.repo)}}),
                                 self.fixture.repo)
        before = self.request("/api/task-manager/state?project=fixture")
        for choice in ({"version": "9.9.9"}, {"version": str(self.fixture.repo)}, {"version": None}, {}):
            with self.subTest(choice=choice):
                with self.assertRaises(HTTPError) as error:
                    self.request(route, choice)
                with error.exception as response:
                    self.assertTrue(400 <= response.code < 500)
        self.assertEqual(self.request("/api/task-manager/state?project=fixture"), before)

    def test_picker_for_a_project_without_version_following_cannot_change_the_manager(self):
        self.enable_version_following()
        self.select_manager_version("2.1.0")
        server.PROJECT_PROFILE = {"knowledgeRepository": {"enabled": True}}
        before = self.request("/api/task-manager/state?project=fixture")
        self.assertFalse(self.request("/api/knowledge/versions")["enabled"])
        with self.assertRaises(HTTPError) as error:
            self.request("/api/knowledge/versions", {"version": "2.2.0"})
        with error.exception as response:
            self.assertTrue(400 <= response.code < 500)
        self.assertEqual(self.request("/api/task-manager/state?project=fixture"), before)

    def test_manager_current_version_controls_project_knowledge_without_rebinding_tasks(self):
        self.enable_version_following()
        main, release = self.fixture.repo, self.fixture.other
        self.fixture.git("branch", "-m", "feature/2.1.0")
        self.fixture.keep(self.fixture.task(worktree=release))
        server.TASKS.clear()
        self.assertEqual(self.request("/api/knowledge")["candidates"], [])
        self.select_manager_version("2.2.0")
        items = self.request("/api/knowledge")["candidates"]
        self.assertEqual([item["repository"]["worktree"] for item in items], [str(release)])
        self.assertEqual(server.knowledge_repository_root({"worktree": {"path": str(main)}}), main)
        moved = self.fixture.root / "moved-release"
        self.fixture.git("worktree", "move", str(release), str(moved))
        self.assertEqual(server.knowledge_repository_root(), moved)
        self.select_manager_version("2.1.0")
        self.assertEqual(self.request("/api/knowledge")["candidates"], [])
        self.assertEqual(server.knowledge_repository_root(), main)

    def test_removed_version_checkout_keeps_tasks_available_and_can_be_deselected(self):
        self.enable_version_following()
        self.select_manager_version("2.2.0")
        self.fixture.git("worktree", "remove", str(self.fixture.other))
        self.fixture.git("worktree", "add", "-b", "feature/2.2.0_Android", str(self.fixture.other))
        with self.assertRaises(HTTPError) as error:
            self.request("/api/knowledge")
        with error.exception as response:
            self.assertIn("2.2.0", json.load(response)["error"])
        bound = {"worktree": {"path": str(self.fixture.repo)}}
        self.assertEqual(server.knowledge_repository_root(bound), self.fixture.repo)
        self.select_manager_version("2.2.0", "archived")
        self.assertEqual(server.knowledge_repository_root(), self.fixture.repo)
        self.assertEqual(self.request("/api/knowledge")["candidates"], [])

    def test_http_migration_and_publication_preserve_separate_states(self):
        task = self.fixture.task(status="approved", reviewedAt="2026-10-30T12:00:00+08:00")
        result = self.request("/api/knowledge/migrate-project-knowledge", {})
        self.assertTrue(result["ok"])
        self.assertEqual(result["migrated"], 1)
        item = self.request("/api/knowledge")["candidates"][0]
        self.assertEqual(item["repository"]["publication"], "unpublished")
        self.assertEqual(item["repository"]["git"]["state"], "untracked")
        self.assertEqual(item["reviewedAt"], "2026-10-30T12:00:00+08:00")
        route = "/api/knowledge/" + quote(item["entryId"], safe="")
        payload = {"repositoryWorktree": item["repository"]["worktree"], "expectedHash": item["repository"]["fileHash"]}
        published = self.request(route + "/publish", payload)["candidate"]
        self.assertEqual(published["repository"]["publication"], "published")
        self.assertEqual(published["repository"]["git"]["state"], "untracked")
        with self.assertRaises(HTTPError) as error:
            self.request(route + "/unpublish", payload)
        self.assertEqual(error.exception.code, 400)
        self.assertEqual(self.request("/api/knowledge")["candidates"][0]["repository"]["publication"], "published")
        payload["expectedHash"] = published["repository"]["fileHash"]
        withdrawn = self.request(route + "/unpublish", payload)["candidate"]
        self.assertEqual(withdrawn["repository"]["publication"], "unpublished")
        self.assertFalse(task["git"]["committed"])
        self.assertFalse(task["verification"]["approved"])

    def test_http_discovers_files_after_git_update_without_original_task(self):
        task = self.fixture.task()
        self.fixture.keep(task)
        self.fixture.git("add", "Doc/knowledge")
        self.fixture.git("commit", "-m", "retained knowledge")
        self.fixture.git("merge", "--ff-only", "main", cwd=self.fixture.other)
        server.TASKS.clear()
        server.PROJECT_PROFILE = {"knowledgeRepository": {"enabled": True, "worktree": str(self.fixture.other)}}
        items = self.request("/api/knowledge")["candidates"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["origin"], "repository")
        self.assertEqual(items[0]["taskId"], "")
        self.assertEqual(items[0]["repository"]["git"]["state"], "committed")
        self.assertEqual(items[0]["repository"]["publication"], "unpublished")
        self.assertEqual(self.fixture.git("status", "--porcelain", cwd=self.fixture.other), "")

    def test_fresh_clone_and_later_pull_discover_retained_and_published_versions(self):
        task = self.fixture.task()
        item = self.fixture.keep(task)
        self.fixture.git("add", "Doc/knowledge")
        self.fixture.git("commit", "-m", "retain project experience")
        remote = self.fixture.root / "shared.git"
        subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
        self.fixture.git("remote", "add", "origin", str(remote))
        self.fixture.git("push", "--set-upstream", "origin", "main")
        clone = self.fixture.root / "receiver"
        subprocess.run(["git", "clone", "--branch", "main", str(remote), str(clone)], check=True, capture_output=True)
        server.TASKS.clear()
        server.REPO_ROOT = clone
        server.PROJECT_PROFILE = {}  # No explicit knowledge configuration or original task data.
        found = self.request("/api/knowledge")["candidates"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["taskId"], "")
        self.assertEqual(found[0]["repository"]["publication"], "unpublished")
        self.assertEqual(found[0]["repository"]["git"]["state"], "shared")
        repository_knowledge.update(self.fixture.repo, item["entryId"], "publish",
                                    expected_hash=item["repository"]["fileHash"], project_key=server.PROJECT_KEY)
        renamed = "Doc/knowledge/entries/广告适配器验收要点.md"
        (self.fixture.repo / item["repository"]["path"]).rename(self.fixture.repo / renamed)
        self.fixture.git("add", "Doc/knowledge")
        self.fixture.git("commit", "-m", "publish reviewed experience")
        self.fixture.git("push", "origin", "main")
        self.assertEqual(self.request("/api/knowledge")["candidates"][0]["repository"]["publication"], "unpublished")
        self.fixture.git("pull", "--ff-only", cwd=clone)
        published = self.request("/api/knowledge")["candidates"][0]
        self.assertEqual(published["repository"]["publication"], "published")
        self.assertEqual(published["repository"]["git"]["state"], "shared")
        self.assertEqual(published["repository"]["path"], renamed)
        self.assertEqual(published["entryId"], item["entryId"])
        consumer = {"id": "new-receiver-task", "worktree": {"path": str(clone)}}
        context = server.shared_memory_context(consumer, "discussion", "Adapter configuration")
        self.assertIn("Check adapter configuration", context)
        snapshot = next(iter(consumer["knowledgeUsage"]["snapshots"].values()))["memory"]
        self.assertEqual(snapshot["repository"]["worktree"], str(clone))
        self.assertEqual(snapshot["repository"]["head"], self.fixture.git("rev-parse", "HEAD", cwd=clone))
        self.assertEqual(self.fixture.git("status", "--porcelain", cwd=clone), "")


if __name__ == "__main__":
    unittest.main()
