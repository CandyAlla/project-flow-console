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
class KnowledgeUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        source = APP_PATH.read_text(encoding="utf-8")
        names = (
            "escapeHTML", "formatDateTime", "formatTime", "callout", "knowledgeScope",
            "knowledgeEntryId", "knowledgeSelectionKey", "selectedKnowledgeItems",
            "knowledgePublicationState", "knowledgeCandidateSummary", "renderKnowledgeGuide",
            "repositoryKnowledge", "renderRepositoryKnowledge", "knowledgeMutationContext",
            "filterKnowledgeCandidates", "renderKnowledgeScopeFilters", "renderKnowledgeFilters",
            "renderKnowledgeTransferToolbar", "renderKnowledgeCandidate", "renderKnowledge",
            "renderKnowledgeCenter", "updateKnowledgeEntry", "reviewKnowledge", "changeKnowledgeScope",
            "publishKnowledge", "unpublishKnowledge", "knowledgeCandidatesForExport",
            "exportKnowledge", "importKnowledge", "attachKnowledgeHandlers",
            "commitOperationActive", "pollCommitOperation", "schedulePoll", "lockArchivedTaskControls", "statusText",
            "renderImportedKnowledgeSource", "knowledgeProjectTarget", "isKnowledgeTargetCurrent", "postKnowledgeToProject",
            "hubKnowledgeCategories", "renderHubWorkspace", "decisionInboxHTML", "hubKnowledgeImportProject",
        )
        functions = []
        for name in names:
            match = re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", source, re.MULTILINE | re.DOTALL)
            if match is None:
                raise AssertionError(f"Missing app function: {name}")
            functions.append(match.group())
        refresh = re.search(r"^  async function refreshKnowledgeCenter\([^\n]*\) \{.*?^  \}", source, re.MULTILINE | re.DOTALL)
        functions.append(refresh.group().replace("function refreshKnowledgeCenter(", "function refreshKnowledgeCenterActual(", 1))
        cls.functions = "\n".join(functions)

    def evaluate(self, expression: str, candidates: list | None = None, setup: str = ""):
        script = """
const input = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
let task = { id: "task-a", knowledge: { status: "ready", candidates: input.candidates } };
let currentProjectId = "project-a";
let projectSelectionVersion = 0, taskSelectionVersion = 0;
let taskDetailRefresh = null;
let hubMode = false, hubView = "project";
let hubSection = "knowledge", hubDataLoading = false;
const hubTasks = [];
const hubErrors = [];
const hubDashboardEl = { innerHTML: "", querySelectorAll: () => [] };
const hubProjects = [{id: "project-a", name: "项目 A"}, {id: "project-b", name: "项目 B"}];
const token = "local-token";
let knowledgeCandidates = input.candidates;
let hubKnowledge = input.candidates;
let knowledgeLoading = false, knowledgeLoaded = true, knowledgeError = "";
let hubKnowledgeFilter = "all", hubKnowledgeCategory = "cross-project";
let hubKnowledgeImportProjectId = "";
const knowledgeSelection = new Set();
let ui = { module: "knowledge-center", knowledgeFilter: "pending", knowledgeScopeFilter: "all" };
let busy = false;
let health = { memory: { configured: false } };
const knowledgeTypeLabels = { fact: "稳定事实", pitfall: "踩坑" };
const requests = [], toasts = [], confirmations = [], downloads = [], refreshed = [];
let confirmed = true;
let response = { ok: true };
const window = { confirm: message => { confirmations.push(message); return confirmed; } };
let withAction = async action => action();
const post = async (url, payload) => { requests.push({ url, payload }); return response; };
let apiForProject = async (projectId, url, options) => { requests.push({ projectId, url, payload: options?.body ? JSON.parse(options.body) : null }); return response; };
const showToast = (...args) => toasts.push(args);
let refreshKnowledgeCenter = async () => { refreshed.push("center"); };
const loadHubSection = async section => { refreshed.push(section); };
const upsertTaskSummary = () => {};
const saveUi = () => {};
const render = () => {};
const eventLogDetails = () => "";
const downloadKnowledgeArchive = result => downloads.push(result);
let fileBase64 = async file => "encoded-import";
const openKnowledgeTask = () => {};
const switchProject = () => {};
const transportRecoveryState = () => null;
""" + self.functions + "\n" + setup + f"\n(async () => {{ process.stdout.write(JSON.stringify(await ({expression}))); }})().catch(error => {{ console.error(error); process.exitCode = 1; }});\n"
        result = subprocess.run(
            [NODE_BIN, "-e", script], input=json.dumps({"candidates": candidates or []}),
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def candidate(self, **updates) -> dict:
        return {
            "id": "candidate-a", "entryId": "task:task-a:candidate-a", "taskId": "task-a",
            "origin": "task", "taskTitle": "来源任务", "type": "fact", "status": "approved",
            "scope": "project", "title": "可复用事实", "content": "已经核实的内容",
            "appliesTo": ["适用条件"], "nonScope": ["排除条件"], "suggestedTarget": "知识文档",
            "novelty": "新发现", "evidence": [{"source": "commit", "reference": "abc123", "detail": "测试记录"}],
            **updates,
        }

    def test_legacy_global_scope_and_status_filters_compose(self) -> None:
        candidates = [self.candidate(scope="global-candidate"), self.candidate(id="other", status="pending"), self.candidate(id="third", scope="cross-project", status="ignored")]
        result = self.evaluate('filterKnowledgeCandidates(knowledgeCandidates, "approved", "cross-project").map(item => item.id)', candidates)
        self.assertEqual(result, ["candidate-a"])
        html = self.evaluate('renderKnowledgeScopeFilters(knowledgeCandidates)', candidates)
        self.assertIn("跨项目通用 2", html)
        self.assertNotIn("跨项目候选", html)

    def test_publication_filters_separate_local_published_and_withdrawn_experience(self) -> None:
        candidates = [
            self.candidate(id="waiting", status="pending"),
            self.candidate(id="local"),
            self.candidate(id="published", publishedMemoryId="memory-live"),
            self.candidate(id="ignored", status="ignored"),
            self.candidate(id="withdrawn", lastUnsharedMemoryId="memory-old", scope="cross-project"),
        ]
        result = self.evaluate('({local:filterKnowledgeCandidates(knowledgeCandidates,"local").map(x=>x.id),published:filterKnowledgeCandidates(knowledgeCandidates,"published").map(x=>x.id),crossLocal:filterKnowledgeCandidates(knowledgeCandidates,"local","cross-project").map(x=>x.id),summary:knowledgeCandidateSummary(knowledgeCandidates)})', candidates)
        self.assertEqual(result["local"], ["local", "withdrawn"])
        self.assertEqual(result["published"], ["published"])
        self.assertEqual(result["crossLocal"], ["withdrawn"])
        self.assertEqual(result["summary"], "1 条待审核 · 2 条已保留未发布 · 1 条已发布可检索 · 1 条已忽略")

    def test_saved_approved_filter_keeps_both_local_and_published_entries(self) -> None:
        candidates = [self.candidate(id="local"), self.candidate(id="published", publishedMemoryId="memory-live"), self.candidate(id="ignored", status="ignored")]
        result = self.evaluate('({ids:filterKnowledgeCandidates(knowledgeCandidates,ui.knowledgeFilter).map(x=>x.id),html:renderKnowledgeFilters(knowledgeCandidates)})', candidates, 'ui.knowledgeFilter="approved";')
        self.assertEqual(result["ids"], ["local", "published"])
        self.assertRegex(result["html"], r'data-knowledge-filter="approved"[^>]*aria-pressed="true"[^>]*>全部已保留（含已发布） 2')
        default_html = self.evaluate('renderKnowledgeFilters(knowledgeCandidates)', candidates, 'ui.knowledgeFilter="all";')
        self.assertNotIn('data-knowledge-filter="approved"', default_html)
        self.assertIn("已保留未发布 1", default_html)
        self.assertIn("已发布可检索 1", default_html)

    def test_empty_and_fully_reviewed_task_summaries_do_not_claim_pending_review(self) -> None:
        cases = [([], "本次没有新增可复用经验"), ([self.candidate()], "1 条已保留未发布"),
                 ([self.candidate(status="ignored")], "1 条已忽略"),
                 ([self.candidate(publishedMemoryId="live")], "1 条已发布可检索")]
        for candidates, expected in cases:
            with self.subTest(summary=expected):
                actual = self.evaluate('({summary:knowledgeCandidateSummary(knowledgeCandidates),taskStatus:statusText()})', candidates, 'health.ok=true;ui.module="flow";task.stage="knowledge";')
                self.assertEqual(actual, {"summary": expected, "taskStatus": expected})
                self.assertNotIn("待审核", actual["taskStatus"])

    def test_archived_experience_status_does_not_require_restoring_task(self) -> None:
        setup = 'health.ok=true;ui.module="flow";task.archivedAt="2026-10-30";'
        self.assertEqual(self.evaluate('statusText()', setup=setup + 'task.stage="knowledge";'), "任务已归档 · 经验仍可管理")
        self.assertEqual(self.evaluate('statusText()', setup=setup + 'task.stage="execute";'), "任务已归档 · 恢复后可继续")

    def test_task_project_and_hub_cards_show_same_state_and_next_step(self) -> None:
        cases = [
            (self.candidate(status="pending"), "pending", "待审核", "保留到本地"),
            (self.candidate(), "local", "仅本地保存", "发布供后续任务使用"),
            (self.candidate(publishedMemoryId="memory-live"), "published", "已发布可检索", "取消共享"),
            (self.candidate(status="ignored"), "ignored", "已忽略", "重新保留到本地"),
            (self.candidate(lastUnsharedMemoryId="memory-old", unsharedAt="2026-10-30"), "local", "仅本地保存", "发布供后续任务使用"),
        ]
        for candidate, state, label, next_step in cases:
            for args in ("false,false", "true,false", "true,true"):
                with self.subTest(state=state, view=args):
                    html = self.evaluate(f'renderKnowledgeCandidate(knowledgeCandidates[0],{args})', [candidate], 'health.memory.configured=true;')
                    self.assertIn(f'data-publication="{state}"', html)
                    self.assertIn(f'>{label}</span>', html)
                    self.assertIn(f'>{next_step}</button>', html)
                    if state == "local":
                        self.assertIn("后续任务不会自动检索", html)
                    elif state == "published":
                        self.assertIn("是否采用、是否落实", html)

    def test_running_source_locks_review_scope_and_sharing_in_all_card_views(self) -> None:
        for candidate in (self.candidate(status="pending", taskActiveJob="execution"), self.candidate(taskActiveJob="execution"), self.candidate(taskActiveJob="execution", publishedMemoryId="live")):
            for args in ("false,false", "true,false", "true,true"):
                with self.subTest(status=candidate["status"], view=args, published=bool(candidate.get("publishedMemoryId"))):
                    html = self.evaluate(f'renderKnowledgeCandidate(knowledgeCandidates[0],{args})', [candidate], 'health.memory.configured=true;')
                    controls = re.findall(r'<(?:button|select)[^>]*data-knowledge-(?:review|scope|publish|unpublish)[^>]*>', html)
                    self.assertTrue(controls)
                    self.assertTrue(all("disabled" in control for control in controls), controls)

    def test_skill_and_automation_suggestions_stay_in_details_without_execution_action(self) -> None:
        for kind in ("skill", "automation"):
            html = self.evaluate('renderKnowledgeCandidate(knowledgeCandidates[0],true)', [self.candidate(type=kind, suggestedTarget="<script>example</script>")])
            more = re.search(r'<details class="knowledge-more">(.*?)</details>', html, re.DOTALL).group(1)
            self.assertIn("不会创建、安装或执行 Skill / 自动化", more)
            self.assertIn("&lt;script&gt;example&lt;/script&gt;", more)
            self.assertNotIn("<script>", html)
            self.assertNotIn("<button", more)
            self.assertIn("data-knowledge-select", more)

    def test_hub_categories_separate_reuse_scope_and_receiving_project(self) -> None:
        candidates = [
            self.candidate(id="general", projectId="project-a", scope="cross-project"),
            self.candidate(id="legacy", projectId="project-b", scope="global-candidate"),
            self.candidate(id="only-a", projectId="project-a"),
            self.candidate(id="imported-b", projectId="project-b", origin="imported", source={"projectName": "项目 A"}),
        ]
        result = self.evaluate('hubKnowledgeCategories().map(item => ({id:item.id, ids:item.items.map(value => value.id)}))', candidates)
        self.assertEqual(result, [
            {"id": "cross-project", "ids": ["general", "legacy"]},
            {"id": "project:project-a", "ids": ["only-a"]},
            {"id": "project:project-b", "ids": ["imported-b"]},
        ])

    def test_hub_renders_dynamic_project_tabs_and_filters_category_before_status(self) -> None:
        candidates = [
            self.candidate(projectId="project-a", scope="cross-project", title="通用知识"),
            self.candidate(id="only-a", projectId="project-a", title="A 项目知识", status="pending"),
        ]
        setup = 'hubMode = true; hubView = "home"; hubProjects.push({id:"empty",name:"<Empty>"});'
        html = self.evaluate('(renderHubWorkspace(), hubDashboardEl.innerHTML)', candidates, setup)
        self.assertIn("经验库 2", html)
        self.assertIn("跨项目通用 <span>1</span>", html)
        self.assertIn("项目 A 专属 <span>1</span>", html)
        self.assertIn("项目 B 专属 <span>0</span>", html)
        self.assertIn("&lt;Empty&gt; 专属", html)
        self.assertIn("通用知识</h3>", html)
        self.assertNotIn("A 项目知识</h3>", html)
        self.assertNotIn("data-knowledge-scope-filter", html)
        html = self.evaluate('(renderHubWorkspace(), hubDashboardEl.innerHTML)', candidates, setup + 'hubKnowledgeCategory="project:project-a";hubKnowledgeFilter="pending";')
        self.assertIn("A 项目知识</h3>", html)
        self.assertNotIn("通用知识</h3>", html)

    def test_hub_category_switch_keeps_cross_category_export_selection(self) -> None:
        candidates = [self.candidate(projectId="project-a"), self.candidate(id="general", entryId="imported:general", projectId="project-b", scope="cross-project")]
        setup = '''
hubMode = true;
hubKnowledge.forEach(item => knowledgeSelection.add(knowledgeSelectionKey(item, true)));
let click;
const button = {dataset:{knowledgeCategory:"project:project-a"},addEventListener:(_, fn) => {click=fn;}};
const container = {querySelectorAll: selector => selector === "[data-knowledge-category]" ? [button] : []};
attachKnowledgeHandlers(container, true);
click();
'''
        result = self.evaluate('({category:hubKnowledgeCategory, selected:selectedKnowledgeItems(hubKnowledge,true).map(item=>item.id)})', candidates, setup)
        self.assertEqual(result, {"category": "project:project-a", "selected": ["candidate-a", "general"]})

    def test_all_card_views_include_scope_and_evidence(self) -> None:
        candidate = self.candidate(projectId="project-a", projectName="项目 A")
        for args in ("false, false", "true, false", "true, true"):
            with self.subTest(view=args):
                html = self.evaluate(f"renderKnowledgeCandidate(knowledgeCandidates[0], {args})", [candidate])
                for value in ("适用条件", "排除条件", "知识文档", "新发现", "abc123", "测试记录", "data-knowledge-scope"):
                    self.assertIn(value, html)

    def test_archived_retained_candidate_can_be_reviewed_classified_and_exported_without_memory(self) -> None:
        html = self.evaluate('renderKnowledgeCandidate(knowledgeCandidates[0], true)', [self.candidate(taskArchivedAt="2026-09-16")])
        for selector in (r'<input[^>]*data-knowledge-select[^>]*>', r'<select[^>]*data-knowledge-scope[^>]*>', r'<button[^>]*data-knowledge-review="ignored"[^>]*>'):
            self.assertNotIn("disabled", re.search(selector, html).group())
        self.assertIn("disabled", re.search(r'<button[^>]*data-knowledge-publish[^>]*>', html).group())

    def test_published_scope_is_locked_but_export_still_enabled(self) -> None:
        html = self.evaluate('renderKnowledgeCandidate(knowledgeCandidates[0], true)', [self.candidate(publishedMemoryId="memory-a")])
        self.assertIn("disabled", re.search(r'<select[^>]*data-knowledge-scope[^>]*>', html).group())
        self.assertNotIn("disabled", re.search(r'<input[^>]*data-knowledge-select[^>]*>', html).group())
        self.assertIn("先取消共享", html)

    def test_pending_candidate_cannot_be_selected_for_export(self) -> None:
        html = self.evaluate('renderKnowledgeCandidate(knowledgeCandidates[0], true)', [self.candidate(status="pending")])
        self.assertIn("disabled", re.search(r'<input[^>]*data-knowledge-select[^>]*>', html).group())

    def test_imported_candidate_has_no_task_link_or_task_identity_fallback(self) -> None:
        candidate = self.candidate(origin="imported", entryId="imported:entry-a", taskId="", taskTitle="")
        html = self.evaluate('renderKnowledgeCandidate(knowledgeCandidates[0], true, true)', [candidate])
        self.assertIn("文件导入", html)
        self.assertNotIn("data-knowledge-task=", html)
        self.assertIn('data-knowledge-entry-id="imported:entry-a"', html)

    def test_task_export_revalidates_status_and_constructs_legacy_entry_ids(self) -> None:
        candidates = [self.candidate(entryId=""), self.candidate(id="pending-a", entryId="", status="pending")]
        result = self.evaluate('exportKnowledge("task").then(() => ({ requests, downloads }))', candidates,
                                'knowledgeCandidates.forEach(item => knowledgeSelection.add(knowledgeSelectionKey(item))); response = { filename: "shared.zip", base64: "AAAA" };')
        self.assertEqual(result["requests"], [{"url": "/api/knowledge/export", "payload": {"entryIds": ["task:task-a:candidate-a"]}}])
        self.assertEqual(result["downloads"][0]["filename"], "shared.zip")

    def test_hub_export_preserves_multiple_source_projects(self) -> None:
        candidates = [self.candidate(projectId="project-a"), self.candidate(projectId="project-b")]
        result = self.evaluate('exportKnowledge("hub").then(() => requests)', candidates,
                                'hubKnowledge.forEach(item => knowledgeSelection.add(knowledgeSelectionKey(item, true)));')
        self.assertEqual(result[0]["url"], "/api/hub/knowledge/export")
        self.assertEqual(result[0]["payload"]["items"], [{"projectId": name, "entryId": "task:task-a:candidate-a"} for name in ("project-a", "project-b")])

    def test_unselected_or_no_longer_approved_candidates_do_not_export(self) -> None:
        for status in ("pending", "ignored"):
            result = self.evaluate('exportKnowledge("center").then(() => ({requests, toasts}))', [self.candidate(status=status)],
                                    'knowledgeSelection.add(knowledgeSelectionKey(knowledgeCandidates[0]));')
            self.assertEqual(result["requests"], [])
            self.assertTrue(result["toasts"][0][1])

    def test_unified_scope_and_review_routes_encode_entry_ids_and_route_project(self) -> None:
        result = self.evaluate('changeKnowledgeScope("imported:id /a", "cross-project", "project-b").then(() => reviewKnowledge("task:a:b", "approved")).then(() => requests)')
        self.assertEqual(result[0], {"projectId": "project-b", "url": "/api/knowledge/imported%3Aid%20%2Fa/scope", "payload": {"scope": "cross-project"}})
        self.assertEqual(result[1], {"url": "/api/knowledge/task%3Aa%3Ab/review", "payload": {"decision": "approved"}})

    def test_hub_and_project_publish_both_require_confirmation(self) -> None:
        for project in ("", "project-b"):
            with self.subTest(project=project):
                expression = f'publishKnowledge("imported:a", {json.dumps(project)}).then(() => ({{requests, confirmations}}))'
                denied = self.evaluate(expression, setup="confirmed = false;")
                self.assertEqual(denied["requests"], [])
                self.assertEqual(len(denied["confirmations"]), 1)
                allowed = self.evaluate(expression)
                self.assertEqual(allowed["requests"][0]["url"], "/api/knowledge/imported%3Aa/publish")
                self.assertEqual(len(allowed["requests"]), 1)
                self.assertIn("保留只保存到本地", allowed["confirmations"][0])
                self.assertIn("不代表已经落实或验证", allowed["confirmations"][0])

    def test_retaining_only_reviews_locally_and_never_publishes(self) -> None:
        result = self.evaluate('reviewKnowledge("task:a:b","approved").then(()=>({requests,confirmations,toasts}))')
        self.assertEqual(result["requests"], [{"url": "/api/knowledge/task%3Aa%3Ab/review", "payload": {"decision": "approved"}}])
        self.assertEqual(result["confirmations"], [])
        self.assertIn("已保留到本地", result["toasts"][0][0])
        self.assertIn("不会自动检索", result["toasts"][0][0])

    def test_unpublish_confirmation_preserves_local_copy_and_history(self) -> None:
        denied = self.evaluate('unpublishKnowledge("task:a:b").then(()=>({requests,confirmations}))', setup='confirmed=false;')
        self.assertEqual(denied["requests"], [])
        self.assertEqual(len(denied["confirmations"]), 1)
        self.assertIn("仅本地保存", denied["confirmations"][0])
        self.assertIn("历史使用记录保留", denied["confirmations"][0])
        accepted = self.evaluate('unpublishKnowledge("task:a:b").then(()=>({requests,toasts}))')
        self.assertEqual(accepted["requests"], [{"url": "/api/knowledge/task%3Aa%3Ab/unpublish", "payload": {}}])
        self.assertIn("回到仅本地保存", accepted["toasts"][0][0])

    def test_import_goes_to_current_project_then_shows_pending_and_duplicate_counts(self) -> None:
        result = self.evaluate('importKnowledge({name: "knowledge.zip"}).then(() => ({requests, ui, refreshed, toasts}))',
                               setup='response = { imported: 2, skipped: 1 }; ui.knowledgeFilter = "approved"; ui.knowledgeScopeFilter = "project";')
        self.assertEqual(result["requests"], [{"url": "/api/knowledge/import", "payload": {"filename": "knowledge.zip", "base64": "encoded-import"}}])
        self.assertEqual(result["ui"]["knowledgeFilter"], "pending")
        self.assertEqual(result["ui"]["knowledgeScopeFilter"], "all")
        self.assertEqual(result["refreshed"], ["center"])
        self.assertIn("2 条待审核，1 条完全重复已跳过", result["toasts"][0][0])
        self.assertIn("未自动发布", result["toasts"][0][0])

    def test_published_task_summary_does_not_claim_everything_is_unpublished(self) -> None:
        html = self.evaluate("renderKnowledge()", [self.candidate(publishedMemoryId="memory-a")])
        self.assertIn("1 条已发布可检索", html)
        self.assertNotIn("但尚未发布", html)

    def test_export_controls_do_not_require_memory_hub_and_hub_offers_import_target(self) -> None:
        candidate = self.candidate(projectId="project-a")
        html = self.evaluate('renderKnowledgeTransferToolbar(knowledgeCandidates, "center")', [candidate],
                             'knowledgeSelection.add(knowledgeSelectionKey(knowledgeCandidates[0]));')
        self.assertNotIn("disabled", re.search(r'<button[^>]*data-knowledge-export[^>]*>', html).group())
        self.assertIn('data-knowledge-import', html)
        hub_html = self.evaluate('renderKnowledgeTransferToolbar(hubKnowledge, "hub")', [candidate])
        self.assertIn('data-knowledge-import-project', hub_html)
        self.assertIn('data-knowledge-import accept=', hub_html)
        self.assertIn("请选择目标项目", hub_html)
        self.assertIn("disabled", re.search(r'<input[^>]*data-knowledge-import[^>]*>', hub_html).group())

    def test_hub_import_destination_defaults_follow_project_category_and_explicit_selection(self) -> None:
        result = self.evaluate('({empty:hubKnowledgeImportProject(), selected:(hubKnowledgeCategory="project:project-b",hubKnowledgeImportProject()), explicit:(hubKnowledgeImportProjectId="project-a",hubKnowledgeImportProject())})')
        self.assertEqual(result, {"empty": "", "selected": "project-b", "explicit": "project-a"})
        for project_count, expected in ((0, ""), (1, "project-a")):
            value = self.evaluate('hubKnowledgeImportProject()', setup=f'hubProjects.splice({project_count});')
            self.assertEqual(value, expected)

    def test_hub_import_picker_preserves_target_and_refreshes_without_changing_new_category(self) -> None:
        setup = '''
hubMode=true; hubView="home"; hubKnowledgeCategory="project:project-b"; hubKnowledgeFilter="approved";
const handlers={};
const picker={value:"old-file",files:[{name:"knowledge.zip"}],addEventListener:(event, callback)=>{handlers[event]=callback;}};
const container={querySelectorAll:selector=>selector==="[data-knowledge-import]"?[picker]:[]};
attachKnowledgeHandlers(container,true);
handlers.click();
hubKnowledgeCategory="cross-project";
hubKnowledgeImportProjectId="project-a";
response={imported:2,skipped:1};
'''
        result = self.evaluate('handlers.change().then(()=>({requests,refreshed,toasts,category:hubKnowledgeCategory,filter:hubKnowledgeFilter,pickerValue:picker.value}))', setup=setup)
        self.assertEqual(result["requests"][0]["projectId"], "project-b")
        self.assertEqual(result["requests"][0]["url"], "/api/knowledge/import")
        self.assertEqual(result["refreshed"], ["knowledge"])
        self.assertEqual(result["category"], "cross-project")
        self.assertEqual(result["filter"], "approved")
        self.assertEqual(result["pickerValue"], "")
        self.assertIn("已导入到“项目 B”", result["toasts"][0][0])

    def test_hub_import_on_current_category_shows_pending_and_no_destination_sends_nothing(self) -> None:
        result = self.evaluate('importKnowledge({name:"knowledge.json"},{...knowledgeProjectTarget("project-b"),fromHub:true,category:hubKnowledgeCategory}).then(()=>({requests,refreshed,filter:hubKnowledgeFilter}))', setup='hubMode=true;hubView="home";hubKnowledgeFilter="approved";response={imported:1,skipped:0};')
        self.assertEqual(result["requests"][0]["projectId"], "project-b")
        self.assertEqual(result["refreshed"], ["knowledge"])
        self.assertEqual(result["filter"], "pending")
        rejected = self.evaluate('importKnowledge({name:"knowledge.zip"},null).then(()=>({requests,toasts}))')
        self.assertEqual(rejected["requests"], [])
        self.assertIn("请先选择", rejected["toasts"][0][0])

    def test_scope_select_event_uses_the_entry_and_source_project(self) -> None:
        setup = '''
let changed;
const scopeSelect = { dataset: { knowledgeEntryId: "imported:a", knowledgeProjectId: "project-b" }, value: "cross-project", addEventListener: (name, handler) => { changed = handler; } };
const container = { querySelectorAll: selector => selector === "[data-knowledge-scope]" ? [scopeSelect] : [] };
attachKnowledgeHandlers(container, true);
'''
        result = self.evaluate('Promise.resolve(changed()).then(() => new Promise(resolve => setImmediate(resolve))).then(() => requests)', setup=setup)
        self.assertEqual(result[0], {"projectId": "project-b", "url": "/api/knowledge/imported%3Aa/scope", "payload": {"scope": "cross-project"}})

    def test_hub_poll_refreshes_knowledge_only_when_viewing_knowledge(self) -> None:
        for section in ("knowledge", "tasks"):
            with self.subTest(section=section):
                setup = '''
let pollTimer, nextPoll;
const taskSummaries = [];
hubMode = true; hubView = "home";
const refreshHubProjects = async () => {};
const renderProjectRail = () => {};
window.clearTimeout = () => {};
window.setTimeout = handler => { nextPoll = handler; return 1; };
''' + f'hubSection = {json.dumps(section)}; schedulePoll(); const runPoll = nextPoll;'
                result = self.evaluate('runPoll().then(() => ({refreshed, toasts}))', setup=setup)
                self.assertEqual(result["refreshed"], ["tasks", "knowledge"] if section == "knowledge" else ["tasks"])
                self.assertEqual(result["toasts"], [])

    def test_archiving_locks_workflow_but_preserves_knowledge_control_permissions(self) -> None:
        setup = '''
const controls = [
  { disabled: false, closest: () => null },
  { disabled: false, closest: () => ({}) },
  { disabled: true, closest: () => ({}) }
];
const container = { querySelectorAll: () => controls };
lockArchivedTaskControls(container);
'''
        self.assertEqual(self.evaluate('controls.map(item => item.disabled)', setup=setup), [True, False, True])

    def test_import_file_picker_pins_destination_before_project_switch(self) -> None:
        setup = '''
hubMode = true;
const handlers = {};
const picker = { files: [{name: "knowledge.zip"}], addEventListener: (event, callback) => { handlers[event] = callback; } };
const container = { querySelectorAll: selector => selector === "[data-knowledge-import]" ? [picker] : [] };
attachKnowledgeHandlers(container);
handlers.click();
currentProjectId = "project-b";
ui.knowledgeFilter = "approved";
ui.knowledgeScopeFilter = "project";
response = { imported: 2, skipped: 1 };
'''
        result = self.evaluate('handlers.change().then(() => ({requests, ui, refreshed, toasts}))', setup=setup)
        self.assertEqual(result["requests"][0]["projectId"], "project-a")
        self.assertEqual(result["requests"][0]["url"], "/api/knowledge/import")
        self.assertEqual(result["ui"]["knowledgeFilter"], "approved")
        self.assertEqual(result["ui"]["knowledgeScopeFilter"], "project")
        self.assertEqual(result["refreshed"], [])
        self.assertIn("已导入到“项目 A”", result["toasts"][0][0])

    def test_import_encoding_await_cannot_retarget_destination(self) -> None:
        setup = '''
hubMode = true;
fileBase64 = async () => { await Promise.resolve(); currentProjectId = "project-b"; return "encoded-import"; };
ui.knowledgeFilter = "approved";
'''
        result = self.evaluate('importKnowledge({name: "knowledge.json"}).then(() => ({requests, ui, refreshed, toasts}))', setup=setup)
        self.assertEqual(result["requests"][0]["projectId"], "project-a")
        self.assertEqual(result["ui"]["knowledgeFilter"], "approved")
        self.assertEqual(result["refreshed"], [])
        self.assertIn("项目 A", result["toasts"][0][0])

    def test_management_response_after_switch_cannot_replace_new_project_task(self) -> None:
        setup = '''
hubMode = true;
let resolveRequest;
apiForProject = async (projectId, url, options) => { requests.push({projectId, url}); return new Promise(resolve => { resolveRequest = resolve; }); };
const pending = reviewKnowledge("task:task-a:candidate-a", "approved");
currentProjectId = "project-b";
task = {id: "task-a", title: "项目 B 的同名任务"};
resolveRequest({task: {id: "task-a", title: "项目 A 的原任务"}});
'''
        result = self.evaluate('pending.then(() => ({requests, task, refreshed, toasts}))', setup=setup)
        self.assertEqual(result["requests"][0]["projectId"], "project-a")
        self.assertEqual(result["task"]["title"], "项目 B 的同名任务")
        self.assertEqual(result["refreshed"], [])
        self.assertIn("项目 A", result["toasts"][0][0])

    def test_export_pins_project_and_legacy_task_ids_before_action_await(self) -> None:
        setup = '''
hubMode = true;
knowledgeSelection.add(knowledgeSelectionKey(knowledgeCandidates[0]));
withAction = async action => { await Promise.resolve(); currentProjectId = "project-b"; task = {id: "task-b"}; return action(); };
'''
        result = self.evaluate('exportKnowledge("task").then(() => ({requests, toasts}))', [self.candidate(entryId="", taskId="")], setup)
        self.assertEqual(result["requests"][0]["projectId"], "project-a")
        self.assertEqual(result["requests"][0]["payload"], {"entryIds": ["task:task-a:candidate-a"]})
        self.assertIn("项目 A", result["toasts"][0][0])

    def test_project_center_response_does_not_overwrite_another_project_after_switch(self) -> None:
        setup = '''
hubMode = true;
let resolveRequest;
apiForProject = async (projectId, url) => { requests.push({projectId, url}); return new Promise(resolve => { resolveRequest = resolve; }); };
const pending = refreshKnowledgeCenterActual();
currentProjectId = "project-b";
knowledgeCandidates = [{id: "project-b-entry"}];
knowledgeLoading = false;
resolveRequest({candidates: [{id: "project-a-entry"}]});
'''
        result = self.evaluate('pending.then(() => ({requests, knowledgeCandidates, knowledgeLoading}))', setup=setup)
        self.assertEqual(result["requests"][0]["projectId"], "project-a")
        self.assertEqual(result["knowledgeCandidates"], [{"id": "project-b-entry"}])
        self.assertFalse(result["knowledgeLoading"])

    def test_version_switch_refreshes_location_through_poll_and_recovers_from_missing_checkout(self) -> None:
        setup = '''
let pollTimer, nextPoll, workspaceRefreshPending = false, taskSummaries = [], summaryReads = 0;
const refreshTaskSummaries = async () => { summaryReads++; };
const renderShell = () => {}, stageEditorFocused = () => false;
window.clearTimeout = () => {};
window.setTimeout = fn => { nextPoll = fn; return 1; };
const initial = {enabled:true,path:"Doc/knowledge",branch:"release-old",worktree:"/repo/old"};
const next = {...initial,branch:"release-new",worktree:"/repo/new"};
const candidates = knowledgeCandidates;
health.knowledgeRepository = initial;
const replies = [{candidates,knowledgeRepository:next}, Error("指定版本缺少工作树"), {candidates,knowledgeRepository:next}, {candidates}];
const api = async () => { const result = replies.shift(); if(result instanceof Error) throw result; return result; };
refreshKnowledgeCenter = refreshKnowledgeCenterActual;
schedulePoll();
'''
        exercise = '''(async () => {
const views = [];
for(let i=0;i<4;i++) {
  workspaceRefreshPending = false;
  await nextPoll();
  views.push({html:renderKnowledgeCenter(),changed:workspaceRefreshPending,count:knowledgeCandidates.length});
}
return {views,summaryReads,toasts};
})()'''
        result = self.evaluate(exercise, [self.candidate(status="pending")], setup)
        switched, missing, recovered, legacy = result["views"]
        self.assertTrue(switched["changed"])
        self.assertIn("release-new", switched["html"])
        self.assertNotIn("release-old", switched["html"])
        self.assertIn("指定版本缺少工作树", missing["html"])
        self.assertNotIn("release-new", missing["html"])
        self.assertEqual(missing["count"], 0)
        self.assertIn("release-new", recovered["html"])
        self.assertNotIn("经验库读取失败", recovered["html"])
        self.assertEqual(recovered["count"], 1)
        self.assertFalse(legacy["changed"])
        self.assertIn("release-new", legacy["html"])
        self.assertEqual(result["summaryReads"], 4)
        self.assertEqual(result["toasts"], [])

    def test_imported_source_metadata_is_visible_escaped_and_checked_for_project_scope(self) -> None:
        candidate = self.candidate(origin="imported", source={
            "projectName": "原项目 <img>", "repositoryUrl": "https://example.com/repo?x=1&y=2",
            "taskTitle": "原任务 <script>", "commitId": "commit <tag>",
        })
        html = self.evaluate('renderKnowledgeCandidate(knowledgeCandidates[0], true)', [candidate])
        for value in ("原项目 &lt;img&gt;", "原任务 &lt;script&gt;", "commit &lt;tag&gt;", 'href="https://example.com/repo?x=1&amp;y=2"', "版本、依赖、配置与适用条件"):
            self.assertIn(value, html)
        self.assertNotIn("<img>", html)
        self.assertNotIn("<script>", html)

    def test_imported_repository_non_http_schemes_are_plain_text(self) -> None:
        for repository in ("javascript:alert(1)", "data:text/html,<script>", "file:///tmp/local", "git@example.com:repo.git"):
            with self.subTest(repository=repository):
                html = self.evaluate('renderImportedKnowledgeSource(knowledgeCandidates[0])', [self.candidate(origin="imported", source={"repositoryUrl": repository})])
                self.assertNotIn("<a ", html)
                self.assertNotIn("<script>", html)


if __name__ == "__main__":
    unittest.main()
