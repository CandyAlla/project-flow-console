from __future__ import annotations

import re
import unittest

from tests import test_knowledge_ui as knowledge_ui


@unittest.skipUnless(knowledge_ui.NODE_BIN, "Node.js is required for frontend regression checks")
class RepositoryKnowledgeUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        knowledge_ui.KnowledgeUiTests.setUpClass.__func__(cls)

    evaluate = knowledge_ui.KnowledgeUiTests.evaluate
    candidate = knowledge_ui.KnowledgeUiTests.candidate

    def repository_candidate(self, *, publication="unpublished", git_state="untracked", repository=None, **updates):
        return self.candidate(
            id="experience-a", entryId="repo:experience-a", origin="repository", repositoryEnabled=True,
            repository={
                "path": "Doc/knowledge/experience-a.json", "worktree": "/project/worktree-a",
                "branch": "feature-a", "head": "abc123", "fileHash": "file-version-a",
                "contentHash": "content-version-a", "retention": "retained", "publication": publication,
                "git": {"state": git_state, "detail": ""}, **(repository or {}),
            }, **updates,
        )

    def test_published_uncommitted_repository_entry_keeps_three_states_independent_in_all_views(self):
        candidate = self.repository_candidate(publication="published", projectId="project-a")
        for arguments in ("false, false", "true, false", "true, true"):
            with self.subTest(view=arguments):
                html = self.evaluate(f"renderKnowledgeCandidate(knowledgeCandidates[0], {arguments})", [candidate])
                self.assertIn("已保留到项目仓库", html)
                self.assertIn("未提交（新文件）", html)
                self.assertIn("已发布可检索", html)
                self.assertNotIn("本地已提交", html)
                self.assertNotIn("远端跟踪引用已包含", html)
                self.assertNotIn("共享记忆尚未配置", html)
                self.assertNotIn("disabled", re.search(r'<button[^>]*data-knowledge-unpublish[^>]*>', html).group())
                self.assertNotIn("undefined", html)

    def test_git_commit_without_publication_does_not_make_entry_retrievable(self):
        candidate = self.repository_candidate(git_state="committed")
        result = self.evaluate('({html:renderKnowledgeCandidate(knowledgeCandidates[0]),local:filterKnowledgeCandidates(knowledgeCandidates,"local").length,published:filterKnowledgeCandidates(knowledgeCandidates,"published").length})', [candidate])
        self.assertIn("本地已提交", result["html"])
        self.assertIn("已保留未发布", result["html"])
        self.assertIn("后续任务不会自动检索到", result["html"])
        self.assertEqual((result["local"], result["published"]), (1, 0))
        self.assertNotIn("disabled", re.search(r'<button[^>]*data-knowledge-publish[^>]*>', result["html"]).group())

    def test_stale_repository_content_ignores_legacy_memory_id_and_is_not_published(self):
        candidate = self.repository_candidate(publication="stale", git_state="shared", publishedMemoryId="legacy-live")
        result = self.evaluate('({state:knowledgePublicationState(knowledgeCandidates[0]),summary:knowledgeCandidateSummary(knowledgeCandidates),html:renderKnowledgeCandidate(knowledgeCandidates[0]),published:filterKnowledgeCandidates(knowledgeCandidates,"published")})', [candidate])
        self.assertEqual(result["state"], "local")
        self.assertEqual(result["published"], [])
        self.assertEqual(result["summary"], "1 条已保留未发布")
        self.assertIn("内容已修改，需重新发布", result["html"])
        self.assertIn("重新发布当前内容", result["html"])
        self.assertNotIn("disabled", re.search(r'<button[^>]*data-knowledge-review="ignored"[^>]*>', result["html"]).group())
        self.assertNotIn("legacy-live", result["html"])

    def test_shared_git_state_is_explicitly_a_local_observation_and_unknown_stays_unknown(self):
        shared = self.evaluate("renderKnowledgeCandidate(knowledgeCandidates[0])", [self.repository_candidate(git_state="shared")])
        self.assertIn("远端跟踪引用已包含", shared)
        self.assertIn("依据本地远端跟踪引用观测", shared)
        self.assertIn("未实时查询远端", shared)
        self.assertIn("不代表其他设备已拉取", shared)
        unknown = self.evaluate("renderKnowledgeCandidate(knowledgeCandidates[0])", [self.repository_candidate(git_state="unknown", publication="published")])
        self.assertIn("状态未知", unknown)
        self.assertNotIn("本地已提交", unknown)
        self.assertNotIn("远端跟踪引用已包含", unknown)

    def test_project_pending_retains_to_repository_and_cross_project_preserves_local_workflow(self):
        project = self.candidate(status="pending", repositoryEnabled=True)
        cross = self.candidate(status="pending", repositoryEnabled=True, scope="cross-project")
        project_html = self.evaluate("renderKnowledgeCandidate(knowledgeCandidates[0])", [project])
        cross_html = self.evaluate("renderKnowledgeCandidate(knowledgeCandidates[0])", [cross])
        self.assertRegex(project_html, r'data-knowledge-review="approved"[^>]*>保留到项目仓库</button>')
        self.assertIn("不会自动 Git 提交或推送", project_html)
        self.assertRegex(cross_html, r'data-knowledge-review="approved"[^>]*>保留到本地</button>')
        self.assertNotIn("保留到项目仓库", cross_html)
        self.assertNotIn("data-knowledge-publish", project_html)
        self.assertNotIn("data-knowledge-publish", cross_html)

    def test_repository_scope_is_locked_and_missing_local_task_has_no_fabricated_link(self):
        candidate = self.repository_candidate(taskId="", sourceTaskId="", taskTitle="", source={"taskTitle": "另一设备的来源任务", "taskId": "remote-only"})
        html = self.evaluate("renderKnowledgeCandidate(knowledgeCandidates[0],true,true)", [candidate])
        self.assertIn("另一设备的来源任务", html)
        self.assertNotIn("data-knowledge-task=", html)
        self.assertIn("disabled", re.search(r'<select[^>]*data-knowledge-scope[^>]*>', html).group())
        self.assertIn("不能直接改为跨项目通用", html)
        result = self.evaluate('changeKnowledgeScope("repo:experience-a","cross-project").then(()=>({requests,toasts}))', [candidate])
        self.assertEqual(result["requests"], [])
        self.assertTrue(result["toasts"][0][1])

    def test_repository_location_branch_and_details_are_shown_and_escaped(self):
        candidate = self.repository_candidate(repository={"path": "Doc/knowledge/<entry>.json", "branch": "<branch>", "worktree": "/root/<worktree>", "git": {"state": "modified", "detail": "<script>bad</script>"}})
        html = self.evaluate("renderKnowledgeCandidate(knowledgeCandidates[0])", [candidate])
        self.assertIn("Doc/knowledge/&lt;entry&gt;.json", html)
        self.assertIn("&lt;branch&gt;", html)
        self.assertIn("/root/&lt;worktree&gt;", html)
        self.assertIn("未提交（有修改）", html)
        self.assertNotIn("<script>", html)

    def test_repository_publish_and_withdraw_capture_hash_and_destination_before_project_switch(self):
        for operation in ("publishKnowledge", "unpublishKnowledge"):
            with self.subTest(operation=operation):
                candidate = self.repository_candidate(publication="published", projectId="project-a")
                setup = '''hubMode=true;
withAction=async action=>{currentProjectId="project-b";task={id:"task-b",knowledge:{candidates:[]}};knowledgeCandidates=[];await action();};
response={ok:true,task:{id:"task-a"},candidate:{entryId:"repo:experience-a",repository:{fileHash:"new-hash"}}};'''
                result = self.evaluate(f'{operation}("repo:experience-a").then(()=>({{requests,task,toasts,confirmations}}))', [candidate], setup)
                self.assertEqual(result["requests"][0]["projectId"], "project-a")
                self.assertEqual(result["requests"][0]["payload"], {"expectedHash": "file-version-a", "repositoryWorktree": "/project/worktree-a"})
                self.assertEqual(result["task"]["id"], "task-b")
                self.assertIn("Git 提交、推送", result["confirmations"][0])
                self.assertIn("项目仓库", result["confirmations"][0])
                self.assertIn("内容", result["confirmations"][0])
                self.assertNotIn("仅本地保存", result["toasts"][0][0])

    def test_confirmation_itself_cannot_retarget_the_requested_project_or_version(self):
        setup = '''hubMode=true;
window.confirm=message=>{confirmations.push(message);currentProjectId="project-b";knowledgeCandidates=[];task={id:"task-b"};return true;};'''
        result = self.evaluate('publishKnowledge("repo:experience-a").then(()=>({requests,task}))', [self.repository_candidate(projectId="project-a")], setup)
        self.assertEqual(result["requests"][0]["projectId"], "project-a")
        self.assertEqual(result["requests"][0]["payload"]["expectedHash"], "file-version-a")
        self.assertEqual(result["task"]["id"], "task-b")

    def test_missing_or_disappeared_repository_snapshot_never_sends_unversioned_mutation(self):
        for candidates in ([], [self.repository_candidate(repository={"fileHash": ""})], [self.repository_candidate(repository={"worktree": ""})]):
            for operation in ('publishKnowledge("repo:experience-a")', 'unpublishKnowledge("repo:experience-a")', 'reviewKnowledge("repo:experience-a","ignored")'):
                with self.subTest(operation=operation, candidates=bool(candidates)):
                    result = self.evaluate(f'{operation}.then(()=>({{requests,toasts}}))', candidates)
                    self.assertEqual(result["requests"], [])
                    self.assertTrue(result["toasts"][0][1])

    def test_repository_review_and_pending_retention_report_the_actual_storage_target(self):
        reviewed = self.evaluate('reviewKnowledge("repo:experience-a","ignored").then(()=>({requests,toasts}))', [self.repository_candidate()])
        self.assertEqual(reviewed["requests"][0]["payload"], {"decision": "ignored", "expectedHash": "file-version-a", "repositoryWorktree": "/project/worktree-a"})
        self.assertIn("文件和历史记录保留", reviewed["toasts"][0][0])
        retained = self.evaluate('reviewKnowledge("task:task-a:candidate-a","approved").then(()=>({requests,toasts}))', [self.candidate(status="pending", repositoryEnabled=True)])
        self.assertEqual(retained["requests"][0]["payload"], {"decision": "approved"})
        self.assertIn("已保留到项目仓库，尚未发布", retained["toasts"][0][0])
        self.assertNotIn("已保留到本地", retained["toasts"][0][0])

    def test_same_repository_id_in_two_worktrees_has_separate_selection_export_and_write_target(self):
        first = self.repository_candidate(projectId="project-a")
        second = self.repository_candidate(projectId="project-a", repository={"worktree": "/project/worktree-b", "fileHash": "file-version-b"})
        setup = 'knowledgeSelection.add(knowledgeSelectionKey(knowledgeCandidates[1]));'
        export = self.evaluate('exportKnowledge("center").then(()=>requests)', [first, second], setup)
        self.assertEqual(export[0]["payload"], {"entryIds": [{"entryId": "repo:experience-a", "repositoryWorktree": "/project/worktree-b"}]})
        hub_export = self.evaluate('exportKnowledge("hub").then(()=>requests)', [first, second], 'knowledgeSelection.add(knowledgeSelectionKey(hubKnowledge[1],true));')
        self.assertEqual(hub_export[0]["payload"], {"items": [{"projectId": "project-a", "entryId": "repo:experience-a", "repositoryWorktree": "/project/worktree-b"}]})
        mutation = self.evaluate('publishKnowledge("repo:experience-a","","/project/worktree-b").then(()=>requests)', [first, second])
        self.assertEqual(mutation[0]["payload"], {"expectedHash": "file-version-b", "repositoryWorktree": "/project/worktree-b"})

    def test_card_click_preserves_the_worktree_and_result_only_updates_that_copy(self):
        first = self.repository_candidate(projectId="project-a")
        second = self.repository_candidate(projectId="project-a", repository={"worktree": "/project/worktree-b", "fileHash": "file-version-b"})
        setup = '''let click;
const button={dataset:{knowledgeEntryId:"repo:experience-a",knowledgeProjectId:"project-a",knowledgeRepositoryWorktree:"/project/worktree-b"},addEventListener:(_,handler)=>{click=handler;}};
const container={querySelectorAll:selector=>selector==="[data-knowledge-publish]"?[button]:[]};
attachKnowledgeHandlers(container,true);
response={ok:true,candidate:{entryId:"repo:experience-a",repository:{...knowledgeCandidates[1].repository,fileHash:"file-version-new",publication:"published"}}};'''
        result = self.evaluate('Promise.resolve(click()).then(()=>new Promise(resolve=>setImmediate(resolve))).then(()=>({requests,hashes:knowledgeCandidates.map(x=>x.repository.fileHash)}))', [first, second], setup)
        self.assertEqual(result["requests"][0]["payload"]["expectedHash"], "file-version-b")
        self.assertEqual(result["hashes"], ["file-version-a", "file-version-new"])

    def test_guide_separates_git_and_publication_and_uses_configured_repository_location(self):
        html = self.evaluate("renderKnowledgeGuide()", setup='health.knowledgeRepository={enabled:true,path:"Doc/knowledge",worktree:"/project/feature-1.19.0",branch:"feature/1.19.0"};')
        self.assertIn("Git 提交、推送与发布分别进行", html)
        self.assertIn("跨项目通用经验仍保留到本地", html)
        self.assertIn("/project/feature-1.19.0", html)
        self.assertIn("feature/1.19.0", html)
        self.assertIn("每条经验的实际写入位置以卡片为准", html)

    def test_repository_read_failure_never_reports_old_publication_as_current(self):
        for candidate in (
            self.candidate(repositoryEnabled=True, repositoryError="关联 Worktree 已失效 <details>", publishedMemoryId="old-published"),
            self.repository_candidate(publication="published", git_state="shared", repositoryError="仓库经验文件已损坏"),
        ):
            with self.subTest(origin=candidate["origin"]):
                result = self.evaluate('({html:renderKnowledgeCandidate(knowledgeCandidates[0]),summary:knowledgeCandidateSummary(knowledgeCandidates),published:filterKnowledgeCandidates(knowledgeCandidates,"published").length,local:filterKnowledgeCandidates(knowledgeCandidates,"local").length})', [candidate])
                self.assertEqual(result["published"], 0)
                self.assertEqual(result["local"], 0)
                self.assertEqual(result["summary"], "1 条仓库状态待核对")
                self.assertIn("仓库状态待核对", result["html"])
                self.assertIn("以下仅保留旧内容供查看", result["html"])
                self.assertNotIn("已发布可检索", result["html"])
                self.assertNotIn("远端跟踪引用已包含", result["html"])
                self.assertNotIn("共享记忆尚未配置", result["html"])
                for selector in (r'<select[^>]*data-knowledge-scope[^>]*>', r'<button[^>]*data-knowledge-publish[^>]*>', r'<button[^>]*data-knowledge-review="ignored"[^>]*>', r'<input[^>]*data-knowledge-select[^>]*>'):
                    self.assertIn("disabled", re.search(selector, result["html"]).group())

    def test_repository_read_failure_blocks_all_writes_and_stale_export_selection(self):
        candidate = self.repository_candidate(repositoryError="仓库经验文件已删除")
        expressions = ('publishKnowledge("repo:experience-a")', 'unpublishKnowledge("repo:experience-a")',
                       'reviewKnowledge("repo:experience-a","ignored")', 'changeKnowledgeScope("repo:experience-a","cross-project")',
                       'exportKnowledge("center")')
        for expression in expressions:
            with self.subTest(operation=expression):
                result = self.evaluate(f'{expression}.then(()=>({{requests,toasts}}))', [candidate], 'knowledgeSelection.add(knowledgeSelectionKey(knowledgeCandidates[0]));')
                self.assertEqual(result["requests"], [])
                self.assertTrue(result["toasts"][0][1])

    def test_unavailable_source_preserves_pending_and_ignored_instead_of_retaining_them(self):
        error = "项目经验所在 Worktree 已不存在或不属于当前 Git 仓库"
        candidates = [{**self.repository_candidate(), "id": f"retained-{index}", "entryId": f"repo:retained-{index}"} for index in range(7)]
        candidates += [self.candidate(id=f"pending-{index}", status="pending", repositoryEnabled=True, repositoryError=error) for index in range(10)]
        candidates += [self.candidate(id=f"ignored-{index}", status="ignored", repositoryEnabled=True, repositoryError=error) for index in range(3)]
        result = self.evaluate('({counts:Object.fromEntries(["all","local","pending","ignored","published","unavailable"].map(state=>[state,filterKnowledgeCandidates(knowledgeCandidates,state,"project").length])),summary:knowledgeCandidateSummary(knowledgeCandidates),filters:renderKnowledgeFilters(knowledgeCandidates),pending:renderKnowledgeCandidate(knowledgeCandidates[7]),ignored:renderKnowledgeCandidate(knowledgeCandidates[17])})', candidates)
        self.assertEqual(result["counts"], {"all": 20, "local": 7, "pending": 10, "ignored": 3, "published": 0, "unavailable": 0})
        self.assertEqual(result["summary"], "10 条待审核 · 7 条已保留未发布 · 3 条已忽略")
        self.assertNotIn('data-knowledge-filter="unavailable"', result["filters"])
        for state in ("pending", "ignored"):
            self.assertIn(f'data-publication="{state}"', result[state])
            self.assertIn("仓库状态待核对", result[state])
            self.assertNotIn("已保留未发布", result[state])
            self.assertIn("disabled", re.search(r'<button[^>]*data-knowledge-review="approved"[^>]*>', result[state]).group())

    def test_unavailable_retained_entry_has_its_own_filter_and_never_inherits_old_publication(self):
        candidate = self.candidate(status="approved", repositoryEnabled=True, repositoryError="仓库文件损坏", publishedMemoryId="historically-published")
        result = self.evaluate('({state:knowledgePublicationState(knowledgeCandidates[0]),unavailable:filterKnowledgeCandidates(knowledgeCandidates,"unavailable").length,local:filterKnowledgeCandidates(knowledgeCandidates,"local").length,filters:renderKnowledgeFilters(knowledgeCandidates)})', [candidate])
        self.assertEqual(result["state"], "unavailable")
        self.assertEqual(result["unavailable"], 1)
        self.assertEqual(result["local"], 0)
        self.assertIn('data-knowledge-filter="unavailable"', result["filters"])
        self.assertIn("仓库状态待核对 1", result["filters"])

    def test_repository_withdrawal_is_named_publication_not_git_sharing(self):
        for publication in ("published", "stale"):
            with self.subTest(publication=publication):
                candidate = self.repository_candidate(publication=publication, git_state="shared")
                html = self.evaluate("renderKnowledgeCandidate(knowledgeCandidates[0])", [candidate])
                self.assertRegex(html, r'data-knowledge-unpublish[^>]*>撤回发布</button>')
                self.assertNotIn("取消共享", html)
                result = self.evaluate('unpublishKnowledge("repo:experience-a").then(()=>({confirmations,toasts}))', [candidate])
                self.assertIn("撤回这条仓库经验的发布", result["confirmations"][0])
                self.assertIn("本机后续任务不再检索", result["confirmations"][0])
                self.assertIn("Git 提交、推送仍需另行操作", result["confirmations"][0])
                self.assertIn("其他设备须拉取更新", result["confirmations"][0])
                self.assertIn("已撤回发布", result["toasts"][0][0])
        legacy = self.candidate(scope="cross-project", publishedMemoryId="shared-memory")
        html = self.evaluate("renderKnowledgeCandidate(knowledgeCandidates[0])", [legacy], 'health.memory.configured=true;')
        self.assertRegex(html, r'data-knowledge-unpublish[^>]*>取消共享</button>')


if __name__ == "__main__":
    unittest.main()
