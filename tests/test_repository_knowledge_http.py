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
import test_repository_knowledge_flow as fixtures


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
