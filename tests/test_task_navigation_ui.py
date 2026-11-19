from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


APP_PATH = Path(__file__).resolve().parents[1] / "app.js"
NODE_BIN = shutil.which("node")


@unittest.skipUnless(NODE_BIN, "Node.js is required to execute frontend regression tests")
class TaskNavigationUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        source = APP_PATH.read_text(encoding="utf-8")
        parts = []
        for name in ("defaultUi", "taskViewKeys"):
            match = re.search(rf"^  const {name} = .*?^  [\}}\]];", source, re.MULTILINE | re.DOTALL)
            if match is None:
                raise AssertionError(f"Missing app constant: {name}")
            parts.append(match.group())
        for name in (
            "taskViewSnapshot", "uiStorageKey", "saveUi", "activateTaskView", "setTask",
            "switchTask", "cancelTaskNavigation", "cancelTaskDetailRefresh", "taskOpenPath", "bootProject", "openKnowledgeTask", "showHubHome", "withAction",
        ):
            match = re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", source, re.MULTILINE | re.DOTALL)
            if match is None:
                raise AssertionError(f"Missing app function: {name}")
            parts.append(match.group())
        for name in ("commitOperationActive", "pollCommitOperation", "schedulePoll", "refreshTaskSummaries"):
            match = re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", source, re.MULTILINE | re.DOTALL)
            parts.append(match.group().replace(f"function {name}(", f"function {name}Actual(") if name in {"schedulePoll", "refreshTaskSummaries"} else match.group())
        cls.source = "\n".join(parts)

    def run_ui(self, body: str, *, task: dict | None = None, ui: dict | None = None, tasks: dict | None = None) -> dict:
        script = """
const input = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const assert = require("node:assert/strict");
const requests = [], refreshes = [], toasts = [], storage = new Map();
const UI_KEY_BASE = "task-navigation-test";
let currentProjectId = "target-project";
let projectSelectionVersion = 0, taskSelectionVersion = 0, taskNavigation = null, busy = false, pollTimer;
let taskDetailRefresh = null, taskDetailTimer;
const updateTaskDetailNotice = () => {}, lockPendingTaskActions = () => {}, scheduleTaskDetailRefresh = () => {};
let taskSummaries = [], scheduler = {}, nextPoll;
let hubMode = false, hubView = "project", hubSection = "projects", workspaceRefreshPending = false;
let knowledgeLoading = false, knowledgeCandidates = [], knowledgeLoaded = false;
const token = "token";
const window = {clearTimeout() {}, setTimeout(callback) { nextPoll = callback; return 1; }};
const renderServiceControls = () => {}, observeTaskSummaryChanges = () => {};
const loadHubSection = async section => { refreshes.push(section); };
const stageEditorFocused = () => false, renderShell = () => {};
const stageContentEl = {setAttribute() {}, removeAttribute() {}}, stepsEl = {};
const stageTitleEl = {}, stageDescriptionEl = {};
const renderTaskConsole = () => {};
let task = input.task;
let health = null;
let selectedFile = null, selectedPlanFile = null;
let renderCount = 0, pollCount = 0, captureCount = 0;
const localStorage = { setItem: (key, value) => storage.set(key, value), getItem: key => storage.get(key) || null };
const stages = ["input", "discuss", "plan", "worktree", "execute", "verify", "commit", "bugfix", "knowledge"].map(id => ({id}));
const activeFlowStageId = () => task?.stage || "input";
const captureVisibleFields = () => { captureCount++; };
const render = () => { renderCount++; };
const schedulePoll = () => { pollCount++; };
const upsertTaskSummary = () => {};
const projectApiPath = path => `/api/projects/${currentProjectId}${path.slice(4)}`;
const fetch = async path => { requests.push(path); return {json: async () => ({ok: true})}; };
const applyHealth = next => { health = next; };
const refreshProjectBranches = async () => { refreshes.push("branches"); };
const refreshProjectWorktrees = async () => { refreshes.push("worktrees"); };
let refreshTaskSummaries = async () => { refreshes.push("tasks"); };
const refreshKnowledgeCenter = async () => { refreshes.push("knowledge-center"); };
const showToast = (...args) => toasts.push(args);
const serviceBadgeEl = {style: {}};
const stopServiceButtonEl = {};
let api = async path => {
  requests.push(path);
  const id = path.slice("/api/tasks/".length);
  if (!input.tasks[id]) throw new Error(`Missing task ${id}`);
  return {task: structuredClone(input.tasks[id])};
};
""" + self.source + "\nlet ui = {...structuredClone(defaultUi), ...input.ui};\n" + """
(async () => {
""" + body + """
  process.stdout.write(JSON.stringify({task, ui, requests, refreshes, toasts, renderCount, pollCount, captureCount,
    stored: JSON.parse(storage.get(uiStorageKey()) || "null")}));
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        result = subprocess.run(
            [NODE_BIN, "-e", script],
            input=json.dumps({"task": task, "ui": ui or {}, "tasks": tasks or {}}),
            text=True, capture_output=True, check=True, timeout=15,
        )
        return json.loads(result.stdout)

    def task(self, task_id: str = "color", stage: str = "discuss") -> dict:
        return {"id": task_id, "title": "颜色需求", "stage": stage, "maxStageIndex": 8, "activeJob": None}

    def test_clicking_current_task_leaves_center_and_preserves_its_draft(self) -> None:
        result = self.run_ui(
            'await switchTask("color");', task=self.task(),
            ui={"taskId": "color", "module": "knowledge-center", "viewStage": "knowledge",
                "discussionNote": "尚未发送的补充", "answers": {"q1": "保留选择"}},
        )
        self.assertEqual(result["ui"]["module"], "flow")
        self.assertEqual(result["ui"]["viewStage"], "discuss")
        self.assertEqual(result["ui"]["discussionNote"], "尚未发送的补充")
        self.assertEqual(result["ui"]["answers"], {"q1": "保留选择"})
        self.assertGreater(result["renderCount"], 0)
        self.assertEqual(result["requests"], [])
        self.assertEqual(result["stored"]["module"], "flow")

    def test_clicking_another_task_overrides_stored_center_without_losing_either_draft(self) -> None:
        result = self.run_ui(
            'await switchTask("color");', task=self.task("old-task", "execute"), tasks={"color": self.task()},
            ui={"taskId": "old-task", "module": "knowledge-center", "discussionNote": "离开任务的草稿",
                "taskViews": {"color": {"module": "knowledge-center", "viewStage": "knowledge",
                                        "discussionNote": "颜色任务草稿", "answers": {"q2": "颜色选择"}}}},
        )
        self.assertEqual(result["task"]["id"], "color")
        self.assertEqual(result["ui"]["taskId"], "color")
        self.assertEqual(result["ui"]["module"], "flow")
        self.assertEqual(result["ui"]["viewStage"], "discuss")
        self.assertEqual(result["ui"]["discussionNote"], "颜色任务草稿")
        self.assertEqual(result["ui"]["answers"], {"q2": "颜色选择"})
        self.assertEqual(result["ui"]["taskViews"]["old-task"]["discussionNote"], "离开任务的草稿")
        self.assertEqual(result["requests"], ["/api/tasks/color"])
        self.assertEqual(result["stored"]["taskViews"]["color"]["module"], "flow")

    def test_explicit_project_boot_opens_requested_task_and_restores_its_own_draft(self) -> None:
        result = self.run_ui(
            'await bootProject("color");', tasks={"color": self.task("color", "plan")},
            ui={"taskId": "last-opened", "module": "knowledge-center", "viewStage": "knowledge",
                "discussionNote": "项目上次打开任务的草稿", "answers": {"wrong": "不应带入"},
                "taskViews": {"color": {"module": "knowledge-center", "viewStage": "knowledge",
                                        "discussionNote": "指定任务的草稿", "answers": {"right": "正确选择"},
                                        "checks": [True, False], "planView": "markdown"}}},
        )
        self.assertEqual(result["task"]["id"], "color")
        self.assertEqual(result["ui"]["module"], "flow")
        self.assertEqual(result["ui"]["viewStage"], "plan")
        self.assertEqual(result["ui"]["discussionNote"], "指定任务的草稿")
        self.assertEqual(result["ui"]["answers"], {"right": "正确选择"})
        self.assertEqual(result["ui"]["checks"], [True, False])
        self.assertEqual(result["ui"]["planView"], "markdown")
        self.assertNotIn("knowledge-center", result["refreshes"])
        self.assertEqual(result["requests"][-1], "/api/tasks/color")
        self.assertEqual(result["stored"]["module"], "flow")

    def test_normal_project_boot_preserves_center_and_existing_draft(self) -> None:
        result = self.run_ui(
            "await bootProject();", tasks={"color": self.task()},
            ui={"taskId": "color", "module": "knowledge-center", "viewStage": "knowledge",
                "discussionNote": "恢复时保留的草稿", "knowledgeFilter": "approved"},
        )
        self.assertEqual(result["task"]["id"], "color")
        self.assertEqual(result["ui"]["module"], "knowledge-center")
        self.assertEqual(result["ui"]["viewStage"], "knowledge")
        self.assertEqual(result["ui"]["discussionNote"], "恢复时保留的草稿")
        self.assertEqual(result["ui"]["knowledgeFilter"], "approved")
        self.assertIn("knowledge-center", result["refreshes"])

    def test_knowledge_card_task_link_still_opens_task_flow(self) -> None:
        for already_selected in (False, True):
            with self.subTest(already_selected=already_selected):
                result = self.run_ui(
                    'await openKnowledgeTask("color");',
                    task=self.task() if already_selected else self.task("old-task"), tasks={"color": self.task()},
                    ui={"taskId": "color" if already_selected else "old-task", "module": "knowledge-center",
                        "taskViews": {"color": {"module": "knowledge-center", "discussionNote": "颜色草稿"}}},
                )
                self.assertEqual(result["task"]["id"], "color")
                self.assertEqual(result["ui"]["module"], "flow")
                self.assertEqual(result["ui"]["viewStage"], "discuss")

    def test_loading_keeps_detail_dom_until_fresh_response_and_renders_once(self) -> None:
        result = self.run_ui('''
let resolve;
api = () => new Promise(done => { resolve = done; });
const loading = switchTask("next");
assert.equal(task.id, "old");
assert.equal(renderCount, 0);
assert.equal(busy, true);
assert.equal(stageContentEl.inert, true);
assert.equal(stepsEl.inert, true);
assert.match(stageTitleEl.textContent, /正在打开/);
let writes = 0;
await withAction(async () => { writes++; });
assert.equal(writes, 0);
resolve({task: {id: "next", stage: "verify"}});
await loading;
assert.equal(renderCount, 1);
assert.equal(busy, false);
assert.equal(stageContentEl.inert, false);
assert.equal(stepsEl.inert, false);
''', task=self.task("old"))
        self.assertEqual(result["task"]["id"], "next")

    def test_latest_click_wins_even_if_aborted_response_completes_later(self) -> None:
        result = self.run_ui('''
const pending = new Map();
api = (path, options) => new Promise(resolve => pending.set(path, {resolve, signal: options.signal}));
const first = switchTask("first");
const second = switchTask("second");
assert.equal(pending.get("/api/tasks/first").signal.aborted, true);
pending.get("/api/tasks/second").resolve({task: {id: "second", stage: "verify"}});
await second;
pending.get("/api/tasks/first").resolve({task: {id: "first", stage: "plan"}});
await first;
assert.equal(renderCount, 1);
assert.equal(busy, false);
''', task=self.task("old"), ui={"discussionNote": "old unsent note", "taskViews": {
            "first": {"discussionNote": "first draft"}, "second": {"discussionNote": "second draft"}}})
        self.assertEqual(result["task"]["id"], "second")
        self.assertEqual(result["ui"]["discussionNote"], "second draft")
        self.assertEqual(result["ui"]["taskViews"]["old"]["discussionNote"], "old unsent note")
        self.assertEqual(result["ui"]["taskViews"]["first"]["discussionNote"], "first draft")

    def test_current_task_click_cancels_pending_switch(self) -> None:
        result = self.run_ui('''
let reject, signal;
api = (path, options) => { signal = options.signal; return new Promise((_, fail) => { reject = fail; }); };
const loading = switchTask("next");
await switchTask("old");
assert.equal(signal.aborted, true);
reject(new Error("late aborted request"));
await loading;
assert.equal(toasts.length, 0);
assert.equal(renderCount, 1);
assert.equal(busy, false);
''', task=self.task("old"), ui={"discussionNote": "keep draft"})
        self.assertEqual(result["task"]["id"], "old")
        self.assertEqual(result["ui"]["discussionNote"], "keep draft")

    def test_failed_or_mismatched_response_restores_old_task_and_allows_retry(self) -> None:
        for response in ('throw new Error("offline");', 'return {task: {id: "wrong", stage: "verify"}};'):
            with self.subTest(response=response):
                result = self.run_ui('''
api = async () => { RESPONSE };
await switchTask("next");
assert.equal(task.id, "old");
assert.equal(busy, false);
assert.equal(stageContentEl.inert, false);
assert.equal(renderCount, 1);
assert.equal(toasts.length, 1);
assert.equal(ui.discussionNote, "keep draft");
api = async () => ({task: {id: "next", stage: "verify"}});
await switchTask("next");
assert.equal(renderCount, 2);
'''.replace("RESPONSE", response), task=self.task("old"), ui={"discussionNote": "keep draft"})
                self.assertEqual(result["task"]["id"], "next")

    def test_task_navigation_never_interrupts_an_inflight_write(self) -> None:
        result = self.run_ui('''
busy = true;
await switchTask("next");
assert.equal(busy, true);
assert.equal(captureCount, 0);
assert.equal(renderCount, 0);
''', task=self.task("old"))
        self.assertEqual(result["task"]["id"], "old")
        self.assertEqual(result["requests"], [])

    def test_old_poll_detail_cannot_overwrite_a_new_selection(self) -> None:
        result = self.run_ui('''
taskSummaries = [{id: "old", updatedAt: "new", stage: "verify"}];
let resolvePoll;
api = async path => path === "/api/tasks/old"
  ? new Promise(resolve => { resolvePoll = resolve; })
  : {task: {id: "next", stage: "plan"}};
schedulePollActual();
const polling = nextPoll();
while (!resolvePoll) await Promise.resolve();
await switchTask("next");
const pollsAfterSwitch = pollCount;
resolvePoll({task: {id: "old", stage: "verify", updatedAt: "new"}});
await polling;
assert.equal(task.id, "next");
assert.equal(ui.viewStage, "plan");
assert.equal(renderCount, 1);
assert.equal(pollCount, pollsAfterSwitch);
''', task=self.task("old", "verify"))
        self.assertEqual(result["task"]["id"], "next")

    def test_completed_independent_review_follows_both_delivery_routes(self) -> None:
        for destination in ("verify", "commit"):
            with self.subTest(destination=destination):
                result = self.run_ui('''
const completed = {id:"old", updatedAt:"new", stage:DESTINATION,
  execution:{status:"complete", phase:"complete", review:{verdict:"pass"},
    automaticRecovery:{enabled:true, policy:"until_review_v1", status:"ready_for_verification"}}};
taskSummaries = [completed];
api = async () => ({task:completed});
schedulePollActual();
await nextPoll();
assert.equal(ui.viewStage, DESTINATION);
assert.equal(ui.discussionNote, "unsent draft");
'''.replace("DESTINATION", json.dumps(destination)), task=self.task("old", "execute"),
                    ui={"module": "flow", "viewStage": "plan", "discussionNote": "unsent draft"})
                self.assertEqual(result["ui"]["module"], "flow")
                self.assertEqual(result["requests"], [])

    def test_delivery_does_not_force_navigation_for_paused_archived_or_unreviewed_tasks(self) -> None:
        for guard in ("completed.archivedAt='now';", "completed.id='another-task';", "completed.execution.review.verdict='skipped';",
                      "completed.execution.reviewBindingErrors=['stale rules'];",
                      "completed.execution.automaticRecovery.status='paused';",
                      "task.execution={automaticRecovery:{status:'paused'}};"):
            with self.subTest(guard=guard):
                result = self.run_ui('''
const completed = {id:"old", updatedAt:"new", stage:"commit",
  execution:{status:"complete", review:{verdict:"pass"}, automaticRecovery:{status:"ready_for_verification"}}};
GUARD
taskSummaries = [{...completed,id:"old"}];
api = async () => ({task:completed});
schedulePollActual();
await nextPoll();
assert.equal(ui.viewStage, "plan");
'''.replace("GUARD", guard), task=self.task("old", "execute"),
                    ui={"module": "flow", "viewStage": "plan"})
                self.assertEqual(result["ui"]["viewStage"], "plan")

    def test_late_poll_summaries_cannot_replace_a_new_projects_list(self) -> None:
        self.run_ui('''
let resolvePoll;
api = () => new Promise(resolve => { resolvePoll = resolve; });
refreshTaskSummaries = refreshTaskSummariesActual;
schedulePollActual();
const polling = nextPoll();
cancelTaskNavigation();
currentProjectId = "another-project";
projectSelectionVersion++;
taskSummaries = [{id: "new-project-task"}];
resolvePoll({tasks: [{id: "old"}], scheduler: {runningJobs: 99}});
await polling;
assert.deepEqual(taskSummaries, [{id: "new-project-task"}]);
assert.deepEqual(scheduler, {});
assert.equal(renderCount, 0);
assert.equal(pollCount, 0);
''', task=self.task("old"))

    def test_opening_home_during_task_load_cancels_it_and_resumes_polling(self) -> None:
        result = self.run_ui('''
hubMode = true;
let resolve, signal;
api = (path, options) => { signal = options.signal; return new Promise(done => { resolve = done; }); };
const loading = switchTask("next");
showHubHome("tasks");
assert.equal(hubView, "home");
assert.equal(signal.aborted, true);
assert.equal(pollCount, 1);
assert.equal(stageContentEl.inert, false);
resolve({task: {id: "next", stage: "plan"}});
await loading;
assert.equal(task.id, "old");
assert.equal(pollCount, 1);
''', task=self.task("old"))
        self.assertEqual(result["task"]["id"], "old")

    def test_home_navigation_replaces_inflight_poll_instead_of_stopping_updates(self) -> None:
        self.run_ui('''
taskSummaries = [{id: "old", updatedAt: "new", stage: "verify"}];
let resolvePoll;
api = () => new Promise(resolve => { resolvePoll = resolve; });
schedulePollActual();
const polling = nextPoll();
while (!resolvePoll) await Promise.resolve();
hubMode = true;
showHubHome("tasks");
assert.equal(pollCount, 1);
resolvePoll({task: {id: "old", stage: "execute", updatedAt: "new"}});
await polling;
assert.equal(task.stage, "verify");
assert.equal(hubView, "home");
assert.equal(pollCount, 1);
''', task=self.task("old", "verify"))

    def test_poll_started_before_a_write_keeps_polling_without_overwriting_it(self) -> None:
        self.run_ui('''
taskSummaries = [{id: "old", updatedAt: "new", stage: "verify"}];
let resolvePoll;
api = () => new Promise(resolve => { resolvePoll = resolve; });
schedulePollActual();
const polling = nextPoll();
while (!resolvePoll) await Promise.resolve();
busy = true;
resolvePoll({task: {id: "old", stage: "execute", updatedAt: "new"}});
await polling;
assert.equal(task.stage, "verify");
assert.equal(renderCount, 0);
assert.equal(pollCount, 1);
''', task=self.task("old", "verify"))


if __name__ == "__main__":
    unittest.main()
