from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
NODE_BIN = shutil.which("node")


@unittest.skipUnless(NODE_BIN, "Node.js is required to execute frontend regression tests")
class CodexRepairUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        source = (ROOT / "app.js").read_text(encoding="utf-8")
        parts = []
        for name in (
            "projectApiPath", "assertTaskWriteReady", "api", "refreshSessionToken", "applyHealth", "setServiceState",
            "renderServiceControls", "repairCodexConnection", "stopLocalService",
        ):
            match = re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", source, re.MULTILINE | re.DOTALL)
            if match is None:
                raise AssertionError(f"Missing app function: {name}")
            parts.append(match.group())
        cls.source = "\n".join(parts)

    def run_ui(self, body: str, *, hub: bool = False) -> dict:
        script = """
const input = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const requests = [], toasts = [], extra = {};
const element = () => ({disabled: false, dataset: {}, style: {}, attributes: {}, setAttribute(key, value) {this.attributes[key] = value;}});
const serviceBadgeEl = element(), repairCodexButtonEl = element(), stopServiceButtonEl = element();
const document = {querySelector: () => null};
const window = {clearTimeout() {}, confirm: () => true};
let hubMode = input.hub, hubToken = "hub-secret", currentProjectId = hubMode ? "project-a" : "";
let projectSelectionVersion = 0, serviceState = "connecting", codexRepairPending = false, busy = false;
let scheduler = {runningJobs: 0, queuedJobs: 0}, hubScheduler = {runningJobs: 0, queuedJobs: 0};
let health = null, token = "", pollTimer = null, renders = 0, captures = 0, polls = 0;
const defaultUi = {baseBranch: "main"};
const ui = {taskId: "task-one", baseBranch: "main", discussionNote: "未发送的草稿", viewStage: "discuss"};
const task = {id: "task-one", activeJob: null, sourceRead: {status: "ready"}, discussion: {status: "error"}};
const showToast = (message, error = false) => toasts.push({message, error});
const render = () => {renders++; renderServiceControls();};
const captureVisibleFields = () => {captures++;};
const schedulePoll = () => {polls++;};
const refreshHubProjects = async () => true;
const failedHealth = {ok: false, token: "project-secret", project: {id: currentProjectId, name: "测试项目"},
  codex: {ready: false, repairSupported: true}, warnings: ["找不到 Codex CLI"]};
const readyHealth = {...failedHealth, ok: true, codex: {ready: true, repairSupported: true, version: "codex 1.0"}, warnings: []};
const response = (payload, status = 200) => ({ok: status >= 200 && status < 300, status, json: async () => payload});
let fetchHandler = async path => response(path.endsWith("/health") ? readyHealth : {ok: true, ready: true, message: "连接已修复"});
const fetch = async (path, options = {}) => {requests.push({path, options}); return fetchHandler(path, options);};
""" + self.source + "\n" + """
(async () => {
  applyHealth(failedHealth);
""" + body + """
  process.stdout.write(JSON.stringify({requests, toasts, extra, health, ui, task, token, serviceState,
    repair: repairCodexButtonEl, stop: stopServiceButtonEl, badge: serviceBadgeEl,
    codexRepairPending, renders, captures, polls}));
})().catch(error => {console.error(error); process.exitCode = 1;});
"""
        result = subprocess.run([NODE_BIN, "-e", script], input=json.dumps({"hub": hub}),
                                text=True, capture_output=True, check=True, timeout=10)
        return json.loads(result.stdout)

    def test_preflight_failure_can_repair_and_stop_with_red_status(self) -> None:
        result = self.run_ui("")
        self.assertFalse(result["repair"]["disabled"])
        self.assertFalse(result["stop"]["disabled"])
        self.assertEqual(result["badge"]["dataset"]["state"], "error")

    def test_success_rechecks_health_and_preserves_task_and_draft(self) -> None:
        result = self.run_ui("await repairCodexConnection();")
        self.assertEqual([r["path"] for r in result["requests"]], ["/api/codex/repair", "/api/health"])
        post = result["requests"][0]["options"]
        self.assertEqual(post["method"], "POST")
        self.assertEqual(json.loads(post["body"]), {})
        self.assertEqual(post["headers"]["X-Requirement-Flow-Token"], "project-secret")
        self.assertEqual(result["badge"]["dataset"]["state"], "ready")
        self.assertEqual(result["task"]["discussion"]["status"], "error")
        self.assertEqual(result["task"]["sourceRead"]["status"], "ready")
        self.assertEqual(result["ui"]["discussionNote"], "未发送的草稿")
        self.assertEqual(result["ui"]["viewStage"], "discuss")
        self.assertEqual(result["captures"], 1)
        self.assertEqual(result["toasts"], [{"message": "连接已修复", "error": False}])

    def test_healthy_connection_can_be_rechecked(self) -> None:
        result = self.run_ui("applyHealth(readyHealth); await repairCodexConnection();")
        self.assertEqual(len(result["requests"]), 2)
        self.assertFalse(result["repair"]["disabled"])

    def test_hub_uses_fixed_project_route_and_hub_token(self) -> None:
        result = self.run_ui("await repairCodexConnection();", hub=True)
        self.assertEqual([r["path"] for r in result["requests"]],
                         ["/api/projects/project-a/codex/repair", "/api/projects/project-a/health"])
        self.assertEqual(result["requests"][0]["options"]["headers"]["X-Requirement-Flow-Token"], "hub-secret")
        self.assertEqual(result["token"], "hub-secret")

    def test_unresolved_repair_uses_backend_message_and_remains_failed(self) -> None:
        result = self.run_ui("""
fetchHandler = async path => response(path.endsWith("/health") ? failedHealth
  : {ok: true, ready: false, message: "已重新查找，但没有找到可执行的 Codex"});
await repairCodexConnection();
""")
        self.assertEqual(result["toasts"], [{"message": "已重新查找，但没有找到可执行的 Codex", "error": True}])
        self.assertEqual(result["badge"]["dataset"]["state"], "error")
        self.assertFalse(result["repair"]["disabled"])

    def test_repair_response_alone_cannot_claim_recovery(self) -> None:
        result = self.run_ui("""
fetchHandler = async path => response(path.endsWith("/health") ? failedHealth
  : {ok: true, ready: true, message: "修复成功"});
await repairCodexConnection();
""")
        self.assertEqual(result["toasts"], [{"message": "找不到 Codex CLI", "error": True}])
        self.assertEqual(result["serviceState"], "error")

    def test_pending_repair_disables_duplicate_and_stop_then_restores_controls(self) -> None:
        result = self.run_ui("""
let resolveRepair;
fetchHandler = async path => path.endsWith("/health") ? response(readyHealth)
  : new Promise(resolve => {resolveRepair = resolve;});
const pending = repairCodexConnection();
extra.pending = {repairDisabled: repairCodexButtonEl.disabled, stopDisabled: stopServiceButtonEl.disabled,
  text: repairCodexButtonEl.textContent, ariaBusy: repairCodexButtonEl.attributes["aria-busy"]};
await repairCodexConnection();
await stopLocalService();
extra.pendingRequests = requests.length;
resolveRepair(response({ok: true, ready: true, message: "连接已修复"}));
await pending;
""")
        self.assertEqual(result["extra"]["pending"], {"repairDisabled": True, "stopDisabled": True,
                                                       "text": "正在修复…", "ariaBusy": "true"})
        self.assertEqual(result["extra"]["pendingRequests"], 1)
        self.assertFalse(result["codexRepairPending"])
        self.assertFalse(result["repair"]["disabled"])
        self.assertFalse(result["stop"]["disabled"])

    def test_backend_refusal_is_shown_and_pending_cleared(self) -> None:
        result = self.run_ui("""
fetchHandler = async () => response({ok: false, error: "有任务运行，请稍后修复"}, 409);
await repairCodexConnection();
""")
        self.assertEqual(result["toasts"], [{"message": "有任务运行，请稍后修复", "error": True}])
        self.assertFalse(result["codexRepairPending"])
        self.assertFalse(result["repair"]["disabled"])

    def test_service_restart_refreshes_session_token_before_retry(self) -> None:
        result = self.run_ui("""
let posts = 0;
fetchHandler = async path => path.endsWith("/health") ? response({...readyHealth, token: "new-session"})
  : ++posts === 1 ? response({ok: false, error: "会话已失效"}, 403)
  : response({ok: true, ready: true, message: "连接已修复"});
await repairCodexConnection();
""")
        self.assertEqual([r["path"] for r in result["requests"]],
                         ["/api/codex/repair", "/api/health", "/api/codex/repair", "/api/health"])
        self.assertEqual(result["requests"][2]["options"]["headers"]["X-Requirement-Flow-Token"], "new-session")
        self.assertFalse(result["toasts"][0]["error"])

    def test_project_switch_during_token_refresh_does_not_apply_old_health(self) -> None:
        result = self.run_ui("""
let resolveHealth;
fetchHandler = async path => path.endsWith("/health")
  ? new Promise(resolve => {resolveHealth = resolve;})
  : response({ok: false, error: "会话已失效"}, 403);
const pending = repairCodexConnection();
await new Promise(resolve => setImmediate(resolve));
if (!resolveHealth) throw new Error("Token refresh did not request health");
currentProjectId = "project-b"; projectSelectionVersion++;
applyHealth({...readyHealth, codex: {...readyHealth.codex, version: "project-b version"}});
resolveHealth(response(readyHealth));
await pending;
""", hub=True)
        self.assertEqual(result["health"]["codex"]["version"], "project-b version")
        self.assertEqual(result["toasts"], [])
        self.assertEqual(len(result["requests"]), 2)

    def test_project_switch_discards_previous_repair_health_even_when_switching_back(self) -> None:
        result = self.run_ui("""
let resolveRepair;
fetchHandler = async path => path.endsWith("/health") ? response(readyHealth)
  : new Promise(resolve => {resolveRepair = resolve;});
const pending = repairCodexConnection();
currentProjectId = "project-b"; projectSelectionVersion++;
currentProjectId = "project-a"; projectSelectionVersion++;
applyHealth({...readyHealth, codex: {...readyHealth.codex, version: "new selection"}});
resolveRepair(response({ok: true, ready: true, message: "旧项目修复完成"}));
await pending;
""", hub=True)
        self.assertEqual(result["health"]["codex"]["version"], "new selection")
        self.assertEqual(result["toasts"], [])
        self.assertEqual(result["renders"], 0)
        self.assertFalse(result["codexRepairPending"])

    def test_disconnected_empty_hub_and_busy_states_do_not_send_repair(self) -> None:
        for setup in ('setServiceState("disconnected", "本地服务未连接");',
                      'hubMode = true; currentProjectId = "";',
                      'scheduler.runningJobs = 1;', 'scheduler.queuedJobs = 1;'):
            with self.subTest(setup=setup):
                result = self.run_ui(setup + "await repairCodexConnection();")
                self.assertEqual(result["requests"], [])
                self.assertTrue(result["repair"]["disabled"])

    def test_legacy_service_explains_one_time_restart(self) -> None:
        result = self.run_ui("delete health.codex.repairSupported; await repairCodexConnection();")
        self.assertEqual(result["requests"], [])
        self.assertIn("重启一次", result["toasts"][0]["message"])
        self.assertTrue(result["toasts"][0]["error"])
        self.assertFalse(result["stop"]["disabled"])

    def test_preflight_failure_can_stop_service_and_disables_repair(self) -> None:
        result = self.run_ui("await stopLocalService(); await repairCodexConnection();")
        self.assertEqual([r["path"] for r in result["requests"]], ["/api/shutdown"])
        self.assertEqual(result["serviceState"], "stopped")
        self.assertEqual(result["badge"]["dataset"]["state"], "stopped")
        self.assertTrue(result["repair"]["disabled"])
        self.assertTrue(result["stop"]["disabled"])

    def test_status_dot_is_scoped_to_real_state_in_styles(self) -> None:
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('.prototype-badge[data-state="ready"]::before', html)
        self.assertIn('.prototype-badge[data-state="error"]::before', html)
        self.assertIn('id="serviceBadge" data-state="connecting"', html)
        self.assertIn('id="repairCodexButton"', html)


if __name__ == "__main__":
    unittest.main()
