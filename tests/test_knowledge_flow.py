from __future__ import annotations

import base64
import copy
import io
import json
import tempfile
import threading
import unittest
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import quote
from urllib.request import Request, urlopen

import hub
import knowledge_portability as packages
import server


class KnowledgeFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="knowledge-flow-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        values = {
            "TASK_ROOT": self.root / "recipient" / "tasks", "PROJECT_ID": "recipient",
            "PROJECT_NAME": "Recipient", "PROJECT_KEY": "github.com/team/recipient",
            "REPOSITORY_URL": "https://github.com/team/recipient.git",
            "REPO_ROOT": self.root / "repo", "DOCS_ROOT": self.root / "docs", "WORKSPACE_ROOT": self.root,
            "MEMORY_SETTINGS": {"enabled": True, "teamId": "recipient-team"}, "TASKS": {},
        }
        patcher = mock.patch.multiple(server, **values)
        patcher.start()
        self.addCleanup(patcher.stop)
        saver = mock.patch.object(server, "save_task_locked")
        saver.start()
        self.addCleanup(saver.stop)

    def candidate(self, **overrides):
        return {
            "id": "candidate-one", "type": "runbook", "title": "Review merge parents",
            "content": "Check each parent before attributing a change.", "scope": "project",
            "appliesTo": ["Merge commits"], "nonScope": ["Do not infer device acceptance"],
            "evidence": [{"source": "file", "reference": "src/example.py:12", "detail": "Verified source"}],
            "suggestedTarget": "Engineering handbook", "novelty": "Useful evidence rule",
            "status": "approved", "reviewedAt": "2026-09-16T12:00:00+08:00",
            "publishedMemoryId": "old-sender-memory", "publishedAt": "2026-09-16",
            **overrides,
        }

    def seed_task(self, **candidate_overrides):
        task_id = "00000000-0000-0000-0000-000000000071"
        server.TASKS[task_id] = {
            "id": task_id, "title": "Delivered feature", "archivedAt": "2026-09-16", "activeJob": None,
            "knowledge": {"generatedAt": "2026-09-16", "candidates": [self.candidate(**candidate_overrides)]},
            "events": [], "worktree": {"path": str(self.root / "worktree")}, "git": {"commitId": "abc123"},
        }
        return f"task:{task_id}:candidate-one"

    def package(self, **overrides):
        item = self.candidate(**overrides)
        item["source"] = {
            "projectKey": "github.com/team/sender", "repositoryUrl": "https://github.com/team/sender.git",
            "projectName": "Sender", "taskId": "sender-task", "taskTitle": "Sender delivery", "generatedAt": "2026-09-15",
        }
        return packages.build_package([item], exported_at="2026-09-16")

    def import_package(self, package=None, *, zipped=False):
        value = package if package is not None else self.package()
        data = packages.encode_zip(value) if zipped else json.dumps(value).encode()
        return server.import_knowledge_package({"filename": "knowledge.zip" if zipped else "knowledge.json", "base64": base64.b64encode(data).decode()})

    def test_archived_export_is_read_only_and_keeps_boundaries_without_local_paths(self):
        entry = self.seed_task(scope="global-candidate", content="Read /Users/alice/private/log.txt and C:\\Work\\secret.log", evidence=[{
            "source": "file", "reference": str(self.root / "worktree" / "src" / "test.py") + ":8", "detail": "Proof",
        }])
        before = copy.deepcopy(server.TASKS)
        response = server.knowledge_package_response(server.export_knowledge_items([entry]))
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(response["base64"]))) as archive:
            self.assertEqual(set(archive.namelist()), {"knowledge.json", "knowledge.md"})
            package = json.loads(archive.read("knowledge.json"))
            text = archive.read("knowledge.md").decode()
        item = packages.validate_package(package)[0]
        self.assertEqual(item["scope"], "cross-project")
        self.assertEqual(item["nonScope"], ["Do not infer device acceptance"])
        serialized = json.dumps(package)
        self.assertNotIn("/Users/alice", serialized)
        self.assertNotIn("C:\\\\Work", serialized)
        self.assertNotIn(str(self.root), serialized)
        self.assertNotIn("publishedMemoryId", serialized)
        self.assertIn("Do not infer device acceptance", text)
        self.assertEqual(server.TASKS, before)
        self.assertFalse(server.imported_knowledge_path().exists())

    def test_import_into_selected_project_requires_review_and_preserves_provenance(self):
        result = self.import_package(zipped=True)
        self.assertEqual((result["imported"], result["skipped"]), (1, 0))
        item = result["candidates"][0]
        self.assertEqual(item["scope"], "project")
        self.assertEqual(item["source"]["projectKey"], "github.com/team/sender")
        self.assertEqual(item["boundProjectKey"], server.PROJECT_KEY)
        self.assertEqual(item["status"], "pending")
        self.assertEqual(item["publishedMemoryId"], "")
        self.assertEqual(item["taskId"], "")
        self.assertEqual(item["origin"], "imported")
        self.assertEqual(server.TASKS, {})
        with self.assertRaisesRegex(server.WorkflowError, "人工保留"):
            server.manage_knowledge_entry(item["entryId"], "publish", {})
        with self.assertRaisesRegex(server.WorkflowError, "人工保留"):
            server.export_knowledge_items([item["entryId"]])

    def test_duplicate_import_preserves_local_decision_and_changed_version_is_new(self):
        original = self.package()
        item = self.import_package(original)["candidates"][0]
        server.manage_knowledge_entry(item["entryId"], "review", {"decision": "approved"})
        server.manage_knowledge_entry(item["entryId"], "scope", {"scope": "cross-project"})
        repeat = self.import_package(original)
        self.assertEqual((repeat["imported"], repeat["skipped"]), (0, 1))
        self.assertEqual(repeat["candidates"][0]["status"], "approved")
        self.assertEqual(repeat["candidates"][0]["scope"], "cross-project")
        changed = self.import_package(self.package(content="New evidence and a different conclusion."))
        self.assertEqual(changed["imported"], 1)
        self.assertEqual(len(changed["candidates"]), 2)
        self.assertEqual({item["status"] for item in changed["candidates"]}, {"approved", "pending"})
        reexport = server.knowledge_package_response(server.export_knowledge_items([item["entryId"]]))
        reparsed = packages.decode_upload(reexport["filename"], base64.b64decode(reexport["base64"]))
        self.assertEqual(reparsed["items"][0]["scope"], "cross-project")
        self.assertEqual(reparsed["items"][0]["source"]["projectName"], "Sender")

    def test_archived_scope_management_and_published_lock(self):
        entry = self.seed_task(publishedMemoryId="", scope="global-candidate")
        self.assertEqual(server.list_knowledge_candidates()[0]["scope"], "cross-project")
        response = server.manage_knowledge_entry(entry, "scope", {"scope": "project"})
        self.assertTrue(response["task"]["archivedAt"])
        self.assertEqual(response["candidate"]["scope"], "project")
        task = next(iter(server.TASKS.values()))
        task["knowledge"]["candidates"][0]["publishedMemoryId"] = "shared"
        with self.assertRaisesRegex(server.WorkflowError, "取消共享"):
            server.manage_knowledge_entry(entry, "scope", {"scope": "cross-project"})
        task["activeJob"] = "execution"
        with self.assertRaisesRegex(server.WorkflowError, "正在执行"):
            server.manage_knowledge_entry(entry, "review", {"decision": "approved"})

    def test_scope_alias_upgrade_and_manual_scope_survive_regeneration(self):
        entry = self.seed_task(scope="global-candidate", publishedMemoryId="")
        task = next(iter(server.TASKS.values()))
        raw = self.candidate(scope="cross-project")
        _, candidates = server.normalize_knowledge_payload(task, {"summary": "same knowledge", "candidates": [raw]})
        self.assertEqual(candidates[0]["id"], "candidate-one")
        self.assertEqual(candidates[0]["status"], "approved")
        self.assertEqual(candidates[0]["scope"], "cross-project")
        server.manage_knowledge_entry(entry, "scope", {"scope": "project"})
        _, candidates = server.normalize_knowledge_payload(task, {"summary": "same knowledge", "candidates": [raw]})
        self.assertEqual(candidates[0]["scope"], "project")
        self.assertEqual(candidates[0]["id"], "candidate-one")

    def test_imported_publication_uses_recipient_team_and_scope_and_unpublish_is_atomic(self):
        item = self.import_package(self.package(scope="cross-project"))["candidates"][0]
        entry = item["entryId"]
        server.manage_knowledge_entry(entry, "review", {"decision": "approved"})
        client = mock.Mock()
        client.create.return_value = {"id": "recipient-memory"}
        client.set_status.side_effect = server.MemoryClientError("offline")
        with mock.patch.object(server, "MemoryClient", return_value=client):
            published = server.manage_knowledge_entry(entry, "publish", {})
            with self.assertRaisesRegex(server.WorkflowError, "取消共享失败"):
                server.manage_knowledge_entry(entry, "unpublish", {})
        payload = client.create.call_args.args[0]
        self.assertEqual(payload["teamId"], "recipient-team")
        self.assertEqual(payload["projectKey"], "github.com/team/recipient")
        self.assertEqual(payload["scope"], "team")
        self.assertIn("不适用", payload["content"])
        self.assertEqual(published["candidate"]["publishedMemoryId"], "recipient-memory")
        self.assertEqual(server.read_imported_knowledge()[0]["publishedMemoryId"], "recipient-memory")

    def test_bad_import_does_not_partially_write_and_corrupt_library_is_preserved(self):
        package = self.package()
        package["items"][0]["content"] = "tampered"
        with self.assertRaises(packages.KnowledgePackageError):
            self.import_package(package)
        self.assertFalse(server.imported_knowledge_path().exists())
        path = server.imported_knowledge_path()
        path.parent.mkdir(parents=True)
        path.write_text("broken existing library")
        with self.assertRaisesRegex(server.WorkflowError, "保留原文件"):
            self.import_package()
        self.assertEqual(path.read_text(), "broken existing library")

    def test_no_origin_or_hub_is_required_to_export_or_import(self):
        entry = self.seed_task(publishedMemoryId="")
        with mock.patch.multiple(server, PROJECT_KEY="", REPOSITORY_URL="", MEMORY_SETTINGS={"enabled": False}):
            package = packages.build_package(server.export_knowledge_items([entry]), exported_at="2026-09-16")
            result = self.import_package(package)
        self.assertEqual(result["imported"], 1)

    def test_portable_text_removes_local_volume_paths_but_keeps_api_routes(self):
        text = server.portable_knowledge_text({}, "Read /Volumes/Backup/client/log.txt /opt/local/cache.txt file:///Volumes/Backup/other.txt; keep https://example.com/api/routes /api/routes Assets/foo.cs")
        self.assertNotIn("/Volumes", text)
        self.assertNotIn("/opt/local", text)
        self.assertNotIn("file://", text)
        self.assertIn("https://example.com/api/routes /api/routes Assets/foo.cs", text)

    def test_combined_export_deduplicates_same_version_and_preserves_different_versions(self):
        first = self.package()["items"][0]
        duplicate = {**first, "reviewedAt": "2026-09-17"}
        changed = self.package(content="An updated conclusion.")["items"][0]
        result = server.knowledge_package_response([first, duplicate, changed])
        package = packages.decode_upload(result["filename"], base64.b64decode(result["base64"]))
        self.assertEqual(len(package["items"]), 2)
        self.assertEqual({item["content"] for item in package["items"]}, {first["content"], changed["content"]})

    def test_hub_pending_count_includes_imported_knowledge(self):
        self.import_package()
        summary = hub.runtime_summary("recipient", self.root)
        self.assertEqual(summary["knowledgePending"], 1)

    def test_encoded_entry_api_and_invalid_package_return_structured_response(self):
        entry = self.seed_task(publishedMemoryId="")
        handler = server.WorkflowHandler.__new__(server.WorkflowHandler)
        handler.host_allowed = lambda: True
        handler.token_allowed = lambda: True
        handler.send_json = mock.Mock()
        handler.send_error_json = mock.Mock()
        handler.path = f"/api/knowledge/{quote(entry, safe='')}/scope"
        handler.read_json = lambda: {"scope": "cross-project"}
        handler.do_POST()
        self.assertEqual(handler.send_json.call_args.args[0]["candidate"]["scope"], "cross-project")
        handler.path = "/api/knowledge/import"
        handler.read_json = lambda: {"filename": "bad.json", "base64": base64.b64encode(b"{}").decode()}
        handler.do_POST()
        handler.send_error_json.assert_called_once()

    def test_hub_export_groups_sources_and_fails_whole_export_on_worker_failure(self):
        first = self.package()["items"][0]
        second = self.package(id="second-source", scope="cross-project")["items"][0]
        with mock.patch.object(hub, "worker_json", side_effect=[(200, {"ok": True, "items": [first]}), (200, {"ok": True, "items": [second]})]) as workers:
            result = hub.export_hub_knowledge({"items": [{"projectId": "a", "entryId": "imported:1"}, {"projectId": "b", "entryId": "imported:2"}]})
        bundle = packages.decode_upload(result["filename"], base64.b64decode(result["base64"]))
        self.assertEqual(len(bundle["items"]), 2)
        self.assertEqual(workers.call_args_list[0].args[:3], ("a", "POST", "/api/knowledge/export-items"))
        with mock.patch.object(hub, "worker_json", return_value=(400, {"ok": False, "error": "unapproved"})):
            with self.assertRaisesRegex(server.WorkflowError, "unapproved"):
                hub.export_hub_knowledge({"items": [{"projectId": "a", "entryId": "imported:1"}]})

    def test_http_export_import_review_and_reexport_round_trip(self):
        entry = self.seed_task(publishedMemoryId="")
        http = ThreadingHTTPServer(("127.0.0.1", 0), server.WorkflowHandler)
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{http.server_address[1]}"

        def request(path, payload=None):
            data = json.dumps(payload).encode() if payload is not None else None
            req = Request(origin + path, data=data, headers={"Content-Type": "application/json", "X-Requirement-Flow-Token": server.SESSION_TOKEN})
            with urlopen(req, timeout=5) as response:
                return json.load(response)

        try:
            with mock.patch.object(server.WorkflowHandler, "log_message"):
                archive = request("/api/knowledge/export", {"entryIds": [entry]})
                imported = request("/api/knowledge/import", {"filename": archive["filename"], "base64": archive["base64"]})
                self.assertEqual(imported["imported"], 1)
                item = next(value for value in request("/api/knowledge")["candidates"] if value["origin"] == "imported")
                self.assertEqual(item["status"], "pending")
                updated = request(f"/api/knowledge/{quote(item['entryId'], safe='')}/review", {"decision": "approved"})
                self.assertEqual(updated["candidate"]["status"], "approved")
                exported = request("/api/knowledge/export", {"entryIds": [item["entryId"]]})
                package = packages.decode_upload(exported["filename"], base64.b64decode(exported["base64"]))
                self.assertEqual(package["items"][0]["nonScope"], ["Do not infer device acceptance"])
        finally:
            http.shutdown()
            thread.join(timeout=5)
            http.server_close()


if __name__ == "__main__":
    unittest.main()
