from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


NODE_BIN = shutil.which("node")
APP_PATH = Path(__file__).resolve().parents[1] / "app.js"


@unittest.skipUnless(NODE_BIN, "Node.js is required for frontend behavior tests")
class WorktreeBaseUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = APP_PATH.read_text(encoding="utf-8")
        functions = []
        for name in ("escapeHTML", "renderBaseBranchField", "renderInput", "renderWorktree", "selectWorktreeBaseBranch", "refreshProjectBranches", "withAction"):
            match = re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", source, re.MULTILINE | re.DOTALL)
            assert match is not None, name
            functions.append(match.group())
        cls.functions = "\n".join(functions)

    def evaluate(self, body, overrides=None, setup=""):
        task = {
            "id": "task-a", "stage": "worktree", "activeJob": None,
            "plan": {"approved": True}, "paths": {"planRelative": "Docs/Plan.md"},
            "worktree": {"status": "validated", "base": "release/next", "name": "feature",
                         "branch": "worktree/feature", "path": "/worktrees/feature", "preview": "Base: release/next"},
        }
        for key, value in (overrides or {}).items():
            if isinstance(value, dict):
                task[key].update(value)
            else:
                task[key] = value
        script = """
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
let task = input.task, busy = false, currentProjectId = 'project-a';
const health = {paths: {repo: '/repo'}};
const ui = {baseBranch: 'main', intakeMode: 'new', workflowMode: 'standard'};
const selectedFile = null, selectedPlanFile = null;
const renderSourceInputOptions = () => '';
let api;
let projectBranches = [
  {name: 'main', kind: 'local', current: true, default: true},
  {name: 'release/next', kind: 'local'},
  {name: 'origin/develop', kind: 'remote'},
];
const projectWorktrees = [];
let branchLoadError = '', worktreeLoadError = '';
const toasts = [], requests = [], renders = [];
const showToast = (...args) => toasts.push(args);
const callout = text => text, eventLogDetails = () => '';
const renderProgress = () => '创建中';
const render = () => renders.push(renderWorktree());
const setTask = next => { task = next; render(); };
let post = async (url, payload) => {
  requests.push({url, payload});
  return {task: {...task, worktree: {...task.worktree, base: payload.baseBranch, preview: `Base: ${payload.baseBranch}`}}};
};
""" + self.functions + "\n" + setup + "\n(async () => {\n" + body + """
process.stdout.write(JSON.stringify({task, html: renderWorktree(), toasts, requests, renders}));
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        result = subprocess.run([NODE_BIN, "-e", script], input=json.dumps({"task": task}), text=True, capture_output=True, check=True)
        return json.loads(result.stdout)

    def test_stage_uses_saved_task_base_and_lists_local_and_remote_branches(self):
        html = self.evaluate("")["html"]
        self.assertIn('<option value="release/next" selected>', html)
        self.assertNotIn('<option value="main" selected>', html)
        self.assertIn('optgroup label="本地分支"', html)
        self.assertIn('optgroup label="远端跟踪分支（未 Fetch）"', html)
        self.assertIn('value="origin/develop"', html)
        self.assertNotRegex(html, r'<select[^>]+id="worktreeBaseBranch"[^>]*disabled')

    def test_input_stage_still_renders_its_branch_dropdown(self):
        result = self.evaluate('renders.push(renderInput());')
        html = result["renders"][0]
        self.assertIn('<select id="baseBranch"', html)
        self.assertIn('<option value="main" selected>', html)
        self.assertIn('optgroup label="远端跟踪分支（未 Fetch）"', html)

    def test_change_persists_and_updates_preview_without_creating_worktree(self):
        result = self.evaluate('await selectWorktreeBaseBranch("origin/develop");')
        self.assertEqual(result["requests"], [{"url": "/api/tasks/task-a/worktree/base-branch", "payload": {"baseBranch": "origin/develop"}}])
        self.assertEqual(result["task"]["worktree"]["base"], "origin/develop")
        self.assertIn("Base: origin/develop", result["html"])
        pending = result["renders"][0]
        for control in ("worktreeBaseBranch", "createWorktree"):
            self.assertRegex(pending, rf'<(?:select|button)[^>]+id="{control}"[^>]*disabled')

    def test_failed_preflight_restores_saved_selection_and_preview(self):
        result = self.evaluate('await selectWorktreeBaseBranch("origin/develop");', setup='post = async () => { throw new Error("预检失败"); };')
        self.assertEqual(result["task"]["worktree"]["base"], "release/next")
        self.assertIn('<option value="release/next" selected>', result["html"])
        self.assertIn("Base: release/next", result["html"])
        self.assertEqual(result["toasts"], [["预检失败", True]])

    def test_branch_list_failure_preserves_saved_value_and_escapes_error(self):
        result = self.evaluate('', {"worktree": {"base": "feature/<saved>"}}, 'projectBranches.length = 0; branchLoadError = "<读取失败>";')
        self.assertIn('<option value="feature/&lt;saved&gt;" selected>', result["html"])
        self.assertIn("&lt;读取失败&gt;", result["html"])
        self.assertNotIn("保留 Profile 默认值", result["html"])

    def test_existing_worktree_does_not_offer_base_change(self):
        html = self.evaluate('', {"worktree": {"imported": True, "base": "existing"}})["html"]
        self.assertNotIn('id="worktreeBaseBranch"', html)
        self.assertIn("绑定 Plan 到已有 Worktree", html)

    def test_partial_ready_and_noncurrent_stages_lock_base(self):
        for overrides in ({"worktree": {"status": "partial"}}, {"worktree": {"status": "ready"}}, {"stage": "execute"}, {"activeJob": "ask"}, {"archivedAt": "now"}):
            with self.subTest(overrides=overrides):
                html = self.evaluate('', overrides)["html"]
                self.assertRegex(html, r'<select[^>]+id="worktreeBaseBranch"[^>]*disabled')

    def test_reselecting_current_base_does_not_send_a_request(self):
        self.assertEqual(self.evaluate('await selectWorktreeBaseBranch("release/next");')["requests"], [])

    def test_late_response_does_not_reopen_another_task(self):
        result = self.evaluate('await selectWorktreeBaseBranch("origin/develop");', setup="""
const originalPost = post;
post = async (...args) => {
  const response = await originalPost(...args);
  task = {...task, id: 'task-b'};
  return response;
};
""")
        self.assertEqual(result["task"]["id"], "task-b")
        self.assertEqual(result["task"]["worktree"]["base"], "release/next")
        self.assertEqual(result["toasts"], [])

    def test_branch_refresh_from_previous_project_cannot_replace_current_list(self):
        for failed in (False, True):
            with self.subTest(failed=failed):
                setup = """
api = async () => {
  currentProjectId = 'project-b';
  projectBranches = [{name: 'project-b-base', kind: 'local'}];
  branchLoadError = '';
""" + ('throw new Error("old project error");' if failed else 'return {branches: [{name: "project-a-base", kind: "local"}]};') + "\n};"
                result = self.evaluate('await refreshProjectBranches();', setup=setup)
                self.assertIn('value="project-b-base"', result["html"])
                self.assertNotIn('value="project-a-base"', result["html"])
                self.assertNotIn('old project error', result["html"])


if __name__ == "__main__":
    unittest.main()
