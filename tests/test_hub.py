from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock


TOOL_DIR = Path(__file__).resolve().parents[1]
HUB_PATH = TOOL_DIR / "hub.py"
SPEC = importlib.util.spec_from_file_location("dev_conductor_hub", HUB_PATH)
assert SPEC and SPEC.loader
hub = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hub)


def run(command: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, text=True, capture_output=True, check=False)


@mock.patch.object(hub.sys, "platform", "darwin")
class ProjectDirectoryPickerTests(unittest.TestCase):
    def test_picks_one_absolute_directory_and_cancel_returns_none(self):
        with tempfile.TemporaryDirectory(prefix="项目 A ") as folder, mock.patch.object(hub.subprocess, "run") as run_picker:
            run_picker.return_value.stdout = folder + "\n"
            self.assertEqual(hub.pick_project_directory(), folder)
            self.assertEqual(run_picker.call_args.args[0], ["/usr/bin/osascript", "-l", "JavaScript", "-"])
            self.assertNotIn(folder, run_picker.call_args.kwargs["input"])
            run_picker.return_value.stdout = "\n"
            self.assertIsNone(hub.pick_project_directory())

    def test_invalid_selection_and_failures_allow_retry(self):
        with mock.patch.object(hub.subprocess, "run") as run_picker:
            for output in ("relative", str(HUB_PATH), str(TOOL_DIR) + "\n/"):
                run_picker.return_value.stdout = output + "\n"
                with self.assertRaises(hub.controller.WorkflowError):
                    hub.pick_project_directory()
            run_picker.side_effect = subprocess.TimeoutExpired("osascript", 300)
            with self.assertRaisesRegex(hub.controller.WorkflowError, "超时"):
                hub.pick_project_directory()
            run_picker.side_effect = OSError("private")
            with self.assertRaisesRegex(hub.controller.WorkflowError, "手动输入"):
                hub.pick_project_directory()
            run_picker.side_effect = None
            run_picker.return_value.stdout = str(TOOL_DIR) + "\n"
            self.assertEqual(hub.pick_project_directory(), str(TOOL_DIR))

    def test_unsupported_platform_and_duplicate_requests_never_launch_panel(self):
        with mock.patch.object(hub.subprocess, "run") as run_picker:
            with mock.patch.object(hub.sys, "platform", "linux"), self.assertRaisesRegex(hub.controller.WorkflowError, "macOS"):
                hub.pick_project_directory()
            with hub._PICKER_LOCK, self.assertRaisesRegex(hub.controller.WorkflowError, "已有"):
                hub.pick_project_directory()
            run_picker.assert_not_called()

    def test_only_authenticated_local_post_can_pick_and_does_not_register(self):
        handler = object.__new__(hub.HubHandler)
        handler.path = "/api/hub/projects/pick-directory"
        handler.headers = {"Host": "localhost", "Content-Length": "2"}
        handler.rfile = io.BytesIO(b"{}")
        handler.send_json = mock.Mock()
        with mock.patch.object(hub, "pick_project_directory", return_value=None) as pick:
            handler.do_POST()
            self.assertEqual(handler.send_json.call_args.args[1], 403)
            handler.headers.update({"Host": "example.org", "X-Requirement-Flow-Token": hub.HUB_TOKEN})
            handler.do_POST()
            self.assertEqual(handler.send_json.call_args.args[1], 403)
            pick.assert_not_called()
            handler.headers["Host"] = "127.0.0.1:4318"
            handler.do_POST()
            pick.assert_called_once_with()
            handler.send_json.assert_called_with({"ok": True, "repoRoot": None})


class ProjectHubTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="dev-conductor-hub-")
        self.root = Path(self.temp.name)
        self.repo = self.root / "sample-repo"
        self.repo.mkdir()
        self.assertEqual(run(["git", "init", "-b", "main"], self.repo).returncode, 0)
        (self.repo / "README.md").write_text("sample\n", encoding="utf-8")
        self.assertEqual(run(["git", "add", "README.md"], self.repo).returncode, 0)
        commit = run(
            ["git", "-c", "user.name=Hub Test", "-c", "user.email=hub@example.test", "commit", "-m", "initial"],
            self.repo,
        )
        self.assertEqual(commit.returncode, 0, commit.stderr)
        self.profiles = self.root / "profiles"
        self.profiles.mkdir()
        self.profile_path = self.profiles / "sample.json"
        self.profile_path.write_text(json.dumps(self.profile()), encoding="utf-8")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def profile(self) -> dict[str, object]:
        docs = self.root / "SampleDocs"
        return {
            "schemaVersion": 1,
            "id": "sample",
            "name": "Sample Project",
            "workspaceRoot": str(self.root),
            "repoRoot": str(self.repo),
            "docsRoot": str(docs),
            "worktreesRoot": str(self.root / "worktrees"),
            "htmlTaskRoot": str(docs / "tasks" / "active"),
            "defaultBaseBranch": "main",
            "worktreeNamePrefix": "Sample",
            "planRelativeDir": "Docs/plans/active",
            "projectFacts": ["README.md"],
            "planTemplate": "",
            "skills": {"discussion": [], "plan": [], "execution": [], "acceptanceFix": [], "review": []},
            "verification": {"sources": ["test output"], "policy": "Run tests."},
            "capabilities": {"initializeSubmodules": False},
            "port": 4320,
        }

    def registry(self) -> object:
        return hub.ProjectRegistry(
            self.profiles,
            self.root / "runtime" / "projects.json",
            self.root / ".runtime",
        )

    def test_discovery_loads_profiles_and_runtime_counts_without_starting_workers(self) -> None:
        task_root = self.root / ".runtime" / "sample" / "tasks" / "task-1"
        task_root.mkdir(parents=True)
        task_root.joinpath("task.json").write_text(json.dumps({
            "id": "task-1", "activeJob": "execution", "jobState": "running", "archivedAt": "",
            "git": {"committed": False}, "knowledge": {"candidates": [{"status": "pending"}]},
        }), encoding="utf-8")
        projects, errors = self.registry().discover()
        self.assertEqual(errors, [])
        self.assertEqual(projects[0]["id"], "sample")
        self.assertEqual(projects[0]["counts"]["running"], 1)
        self.assertEqual(projects[0]["counts"]["knowledgePending"], 1)

    def test_external_profile_registration_persists_only_its_absolute_reference(self) -> None:
        external = self.root / "external" / "sample.json"
        external.parent.mkdir()
        external.write_text(json.dumps(self.profile()), encoding="utf-8")
        registry = self.registry()
        result = registry.register_profile(external)
        saved = json.loads(registry.registry_path.read_text(encoding="utf-8"))
        self.assertEqual(result["id"], "sample")
        self.assertEqual(saved["profiles"], [str(external.resolve())])

    def test_existing_profile_preview_is_read_only_then_confirmation_registers(self) -> None:
        external = self.root / "external" / "sample.json"
        external.parent.mkdir()
        external.write_text(json.dumps(self.profile()), encoding="utf-8")
        registry = self.registry()
        preview = registry.setup_project({"profilePath": str(external)}, dry_run=True)
        self.assertEqual(preview["profile"]["name"], "Sample Project")
        self.assertFalse(registry.registry_path.exists())
        registry.setup_project({"profilePath": str(external)}, dry_run=False)
        self.assertTrue(registry.registry_path.is_file())

    def test_worker_response_urls_are_scoped_to_the_owning_project(self) -> None:
        value = {"htmlUrl": "/task-html/plan.html", "nested": ["/task-html/check.html", "/api/tasks"]}
        rewritten = hub.rewrite_project_urls(value, "sample")
        self.assertEqual(rewritten["htmlUrl"], "/projects/sample/task-html/plan.html")
        self.assertEqual(rewritten["nested"][0], "/projects/sample/task-html/check.html")
        self.assertEqual(rewritten["nested"][1], "/api/tasks")

    def test_project_config_update_is_validated_and_keeps_project_id(self) -> None:
        registry = self.registry()
        result = registry.update_project("sample", {
            "name": "Renamed Sample",
            "repositoryUrl": "git@github.com:Example/Sample.git",
            "defaultBaseBranch": "develop",
        })
        self.assertEqual(result["id"], "sample")
        self.assertEqual(result["name"], "Renamed Sample")
        self.assertEqual(result["repositoryUrl"], "https://github.com/Example/Sample.git")
        saved = json.loads(self.profile_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["id"], "sample")
        self.assertEqual(saved["defaultBaseBranch"], "develop")

    def test_invalid_project_config_does_not_overwrite_profile(self) -> None:
        registry = self.registry()
        before = self.profile_path.read_text(encoding="utf-8")
        with self.assertRaises(hub.controller.WorkflowError):
            registry.update_project("sample", {"repoRoot": str(self.root / "missing")})
        self.assertEqual(self.profile_path.read_text(encoding="utf-8"), before)

    def test_discovery_exposes_paths_for_project_card(self) -> None:
        project = self.registry().discover()[0][0]
        for field in ("workspaceRoot", "repoRoot", "repositoryUrl", "docsRoot", "worktreesRoot", "htmlTaskRoot", "worktreeNamePrefix"):
            self.assertIn(field, project)

    def test_open_project_directory_uses_registered_repo_path_only(self) -> None:
        registry = self.registry()
        project = registry.get("sample")
        with mock.patch.object(registry, "get", return_value=project), mock.patch.object(hub.subprocess, "Popen") as opener:
            opened = registry.open_project_directory("sample", "repo")
        self.assertEqual(opened, self.repo.resolve())
        self.assertEqual(opener.call_args.args[0], ["open", str(self.repo.resolve())])
        with self.assertRaises(hub.controller.WorkflowError):
            registry.open_project_directory("sample", str(self.root))

    def test_frontend_and_startup_expose_multi_project_entrypoints(self) -> None:
        app = (TOOL_DIR / "app.js").read_text(encoding="utf-8")
        html = (TOOL_DIR / "index.html").read_text(encoding="utf-8")
        start = (TOOL_DIR / "start.command").read_text(encoding="utf-8")
        self.assertIn('fetch("/api/hub/projects"', app)
        self.assertIn('id="projectRail"', html)
        self.assertIn('id="hubDashboard"', html)
        self.assertIn('id="addProjectDialog"', html)
        self.assertIn('id="pickProjectDirectoryButton" type="button"', html)
        self.assertIn('post("/api/hub/projects/pick-directory")', app)
        self.assertIn('id="addProjectRepositoryUrl"', html)
        self.assertIn('id="projectConfigDialog"', html)
        self.assertIn('id="stopServiceButton"', html)
        self.assertIn('"/api/hub/shutdown"', app)
        self.assertIn('"/api/shutdown"', app)
        self.assertIn('data-hub-open-local', app)
        self.assertIn('data-hub-config', app)
        self.assertIn('/config', app)
        self.assertIn('/open', app)
        self.assertIn('data-knowledge-publish', app)
        self.assertIn('"$SCRIPT_DIR/hub.py"', start)
        self.assertIn('"/assets/favicon.ico": TOOL_DIR / "assets" / "favicon.ico"', (TOOL_DIR / "hub.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
