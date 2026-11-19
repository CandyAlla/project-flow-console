import json
import unittest
from unittest import mock

import hub


class RepositoryKnowledgeHubTests(unittest.TestCase):
    def test_export_keeps_the_selected_branch_for_equal_entry_ids(self):
        items = [
            {"projectId": "game", "entryId": "repo:" + "a" * 64, "repositoryWorktree": "/tmp/game/old"},
            {"projectId": "game", "entryId": "repo:" + "a" * 64, "repositoryWorktree": "/tmp/game/new"},
            {"projectId": "other", "entryId": "imported:example"},
        ]
        with mock.patch.object(hub, "worker_json", return_value=(200, {"ok": True, "items": []})) as worker, \
                mock.patch.object(hub.controller, "knowledge_package_response", return_value={"ok": True}):
            hub.export_hub_knowledge({"items": items})
        first, second = worker.call_args_list
        self.assertEqual(first.args[:3], ("game", "POST", "/api/knowledge/export-items"))
        self.assertEqual(json.loads(first.args[3])["entryIds"], [
            {"entryId": items[0]["entryId"], "repositoryWorktree": "/tmp/game/old"},
            {"entryId": items[1]["entryId"], "repositoryWorktree": "/tmp/game/new"},
        ])
        self.assertEqual(json.loads(second.args[3])["entryIds"], ["imported:example"])

    def test_repository_export_without_branch_fails_before_forwarding(self):
        with mock.patch.object(hub, "worker_json") as worker:
            with self.assertRaisesRegex(hub.controller.WorkflowError, "Worktree"):
                hub.export_hub_knowledge({"items": [{"projectId": "game", "entryId": "repo:" + "a" * 64}]})
        worker.assert_not_called()


if __name__ == "__main__":
    unittest.main()
