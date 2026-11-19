from __future__ import annotations

import unittest

import test_commit_business_recheck_ui as business


@unittest.skipUnless(business.existing.NODE, "Node.js required")
class CommitWorkingTreeRecheckUiTests(unittest.TestCase):
    """Exercise working repair authorization and the actual frontend handlers."""

    @classmethod
    def setUpClass(cls):
        business.CommitBusinessRecheckUiTests.setUpClass.__func__(cls)

    def task(self):
        task = business.CommitBusinessRecheckUiTests.task(self)
        task["git"]["entries"] = [{"path": "feature.cs", "code": " M"}]
        return task

    def run_ui(self, expression, setup="", task=None, fields=None):
        return business.CommitBusinessRecheckUiTests.run_ui(
            self, expression, setup="health.capabilities.commitWorkingTreeRecheck=true;\n" + setup,
            task=task or self.task(), fields=fields)

    QUEUED = business.CommitBusinessRecheckUiTests.QUEUED_RESPONSE.replace(
        "status:'queued',phase:'checks'", "mode:'working_tree',status:'queued',phase:'checks'")
    PASSED = business.CommitBusinessRecheckUiTests.COMPLETE + """
task.execution.commitBusinessRecheck.mode='working_tree';
task.execution.commitBusinessRecheck.repairScope={paths:task.git.entries.map(row=>row.path)};
task.execution.commitBusinessRecheck.basis.code_digest='source-content-fingerprint';
"""

    def test_selection_defaults_to_known_task_files_and_excludes_mixed_and_foreign(self):
        setup = """
task.git.entries.push({path:'mixed.cs',code:'MM'},{path:'foreign.cs',code:'M '});
task.execution.taskChangedFiles=['feature.cs','mixed.cs','foreign.cs'];
task.git.mixedEntries=[task.git.entries[1]];task.git.foreignEntries=[task.git.entries[2]];
"""
        result = self.run_ui("({selection:commitWorkingTreeSelection(),html:renderCommit(),requests})", setup)
        self.assertEqual(result["selection"]["selected"], ["feature.cs"])
        self.assertFalse(result["selection"]["complete"])
        self.assertRegex(result["html"], r'id="recheckCommitWorkingTree" disabled')
        self.assertIn("不会自动 Stage 或 Commit", result["html"])
        self.assertEqual(result["requests"], [])

    def test_user_can_authorize_all_files_without_writing_git_or_losing_drafts(self):
        setup = """
task.git.entries.push({path:'foreign.cs',code:' M'});
task.git.foreignEntries=[task.git.entries[1]];
updateCommitRepairSelection('foreign.cs',true);
""" + self.QUEUED
        result = self.run_ui("recheckCommitWorkingTree().then(()=>({requests,gitRefreshes,task,ui,confirmations,selection:commitWorkingTreeSelection()}))", setup,
                             fields={"commitMessage": {"value": "修复提交草稿"}, "verificationNote": {"value": "设备仍未验证"}})
        self.assertEqual(result["requests"], [{"url": "/api/tasks/commit-task/commit/recheck-working-tree",
            "payload": {"head": "a" * 40, "digest": "digest-before", "repairPaths": ["feature.cs", "foreign.cs"]}}])
        self.assertEqual(result["gitRefreshes"], ["/api/tasks/commit-task/git-status"])
        self.assertEqual(result["confirmations"], [])
        self.assertEqual(result["ui"]["commitMessage"], "修复提交草稿")
        self.assertEqual(result["ui"]["verificationNote"], "设备仍未验证")
        self.assertFalse(result["ui"]["commitConfirmed"])
        self.assertFalse(result["task"]["git"]["committed"])
        self.assertFalse(result["task"]["verification"]["approved"])
        self.assertTrue(result["selection"]["complete"])
        self.assertIn('on("recheckCommitWorkingTree", "click", recheckCommitWorkingTree)', self.source)
        self.assertIn('updateCommitRepairSelection(event.currentTarget.dataset.commitRepairPath', self.source)

    def test_incomplete_or_unsupported_scope_never_starts_a_job(self):
        for change in (
            "task.git.entries.push({path:'foreign.cs',code:' M'});",
            "updateCommitRepairSelection('feature.cs',false);",
            *[f"task.git.entries[0].code='{code}';" for code in ("??", "A ", "AM", " D", "D ", "R ", "UU", " T")],
            "task.git.entries[0].originalPath='old.cs';",
        ):
            with self.subTest(change=change):
                result = self.run_ui("recheckCommitWorkingTree().then(()=>({requests,gitRefreshes,html:renderCommit()}))", change)
                self.assertEqual(result["requests"], [])
                self.assertEqual(result["gitRefreshes"], [])
                self.assertRegex(result["html"], r'id="recheckCommitWorkingTree" disabled')

    def test_scope_authorization_does_not_cross_task_project_head_or_content(self):
        for change in ("task.id='another-task';", "currentProjectId='another-project';",
                       "task.git.head='b'.repeat(40);", "task.git.digest='changed-content';"):
            with self.subTest(change=change):
                setup = """
task.git.entries.push({path:'foreign.cs',code:' M'});
task.git.foreignEntries=[task.git.entries[1]];
updateCommitRepairSelection('foreign.cs',true);
""" + change
                result = self.run_ui("({selection:commitWorkingTreeSelection(),requests})", setup)
                self.assertEqual(result["selection"]["selected"], ["feature.cs"])
                self.assertFalse(result["selection"]["complete"])
                self.assertEqual(result["requests"], [])

    def test_fresh_changed_content_head_or_file_list_requires_new_selection(self):
        for change in ("next.git.digest='changed-content';", "next.git.head='b'.repeat(40);",
                       "next.git.entries.push({path:'new.cs',code:' M'});",
                       "next.git.entries=[];", "next.git.entries[0].code='A ';"):
            with self.subTest(change=change):
                setup = "api=async()=>{const next=structuredClone(task);" + change + "return {task:next};};"
                result = self.run_ui("recheckCommitWorkingTree().then(()=>({requests,toasts,ui}))", setup)
                self.assertEqual(result["requests"], [])
                self.assertIn("工作区内容或文件清单已变化", result["toasts"][0][0])
                self.assertFalse(result["ui"]["commitConfirmed"])

    def test_old_backend_and_unavailable_task_states_cannot_start(self):
        for change in ("health.capabilities.commitWorkingTreeRecheck=false;",
                       "health.capabilities.commitBusinessRecheck=false;", "busy=true;",
                       "task.activeJob='ask';", "task.jobState='queued';", "task.archivedAt='today';",
                       "task.stage='execute';", "delete task.git.head;", "delete task.git.digest;"):
            with self.subTest(change=change):
                result = self.run_ui("recheckCommitWorkingTree().then(()=>({requests,gitRefreshes,html:renderCommit()}))", change)
                self.assertEqual(result["requests"], [])
                self.assertEqual(result["gitRefreshes"], [])
                self.assertRegex(result["html"], r'id="recheckCommitWorkingTree" disabled')

    def test_pending_snapshot_stays_read_only(self):
        setup = "task.detailState={status:'pending'};const hubView='project';ui.module='flow';"
        result = self.run_ui("recheckCommitWorkingTree().then(()=>({requests,gitRefreshes,toasts}))", setup)
        self.assertEqual(result["requests"], [])
        self.assertEqual(result["gitRefreshes"], [])
        self.assertIn("最新检查结果尚未就绪", result["toasts"][0][0])

    def test_refresh_target_races_cannot_post_or_replace_another_task(self):
        for switch in ("task={...task,id:'other'};", "currentProjectId='other';"):
            with self.subTest(switch=switch):
                setup = "api=async()=>{const next=structuredClone(task);" + switch + "ui.commitMessage='other draft';return {task:next};};"
                result = self.run_ui("recheckCommitWorkingTree().then(()=>({requests,updates,toasts,ui}))", setup)
                self.assertEqual(result["requests"], [])
                self.assertEqual(result["updates"], [])
                self.assertEqual(result["toasts"], [])
                self.assertEqual(result["ui"]["commitMessage"], "other draft")

    def test_queued_response_cannot_replace_another_target_or_wrong_mode(self):
        for change in ("task={...task,id:'other'};", "currentProjectId='other';",
                       "delete next.execution.commitBusinessRecheck.mode;"):
            with self.subTest(change=change):
                setup = self.QUEUED.replace("return {task:next};", change + "return {task:next};")
                result = self.run_ui("recheckCommitWorkingTree().then(()=>({requests,updates,toasts,task}))", setup)
                self.assertEqual(len(result["requests"]), 1)
                self.assertEqual(len(result["updates"]), 1)  # Only the earlier fresh Git response.
                self.assertNotIn("commitBusinessRecheck", result["task"]["execution"])
                if change.startswith("delete"):
                    self.assertIn("服务未确认业务复核已启动", result["toasts"][0][0])
                else:
                    self.assertEqual(result["toasts"], [])

    def test_working_pass_uses_server_content_freshness_and_survives_index_changes(self):
        setup = self.PASSED + """
task.git.digest='digest-after-stage';task.git.entries[0].code='M ';
"""
        result = self.run_ui("({state:commitBusinessRecheckState(),html:renderCommit(),requests})", setup)
        self.assertTrue(result["state"]["passed"])
        self.assertFalse(result["state"]["blocked"])
        self.assertNotRegex(result["html"], r'id="stageChanges"[^>]*disabled')
        self.assertNotRegex(result["html"], r'id="commitChanges"[^>]*disabled')
        self.assertRegex(result["html"], r'id="confirmManualCommit" disabled')
        self.assertIn("若在外部提交，刷新并重新复核后再确认人工提交", result["html"])
        self.assertEqual(result["requests"], [])

    def test_passed_receipt_never_hides_a_current_business_blocker(self):
        for change in ("task.execution.checkResults.items[0].route='blocking';",
                       "task.execution.checkResults.items.push({check_id:'NEW',scope:'new requirement',route:'blocking',status:'failed',reason:'新业务阻塞仍需处理'});"):
            with self.subTest(change=change):
                result = self.run_ui("Promise.all([stageChanges(),commitChanges(),confirmManualCommit()]).then(()=>({state:commitBusinessRecheckState(),html:renderCommit(),requests}))", self.PASSED + change)
                self.assertTrue(result["state"]["current"])
                self.assertTrue(result["state"]["blocked"])
                self.assertEqual(result["requests"], [])
                self.assertIn("当前仍有业务阻塞", result["html"])
                bottom = result["html"].split('id="commitActionStatus"', 1)[1]
                self.assertNotIn("可点击 Commit", bottom)
                self.assertNotIn("无需重复复核", bottom)
                for button in ("stageChanges", "commitChanges", "confirmManualCommit"):
                    self.assertRegex(result["html"], rf'id="{button}" disabled')

    def test_working_pass_requires_server_current_and_matching_head(self):
        for change in ("task.execution.commitBusinessRecheck.current=false;", "task.git.head='b'.repeat(40);",
                       "delete task.execution.commitBusinessRecheck.current;"):
            with self.subTest(change=change):
                result = self.run_ui("({state:commitBusinessRecheckState(),html:renderCommit()})", self.PASSED + change)
                self.assertFalse(result["state"]["passed"])
                self.assertTrue(result["state"]["blocked"])
                for button in ("stageChanges", "commitChanges", "confirmManualCommit"):
                    self.assertRegex(result["html"], rf'id="{button}" disabled')

    def test_working_pass_allows_explicit_stage_and_commit_but_never_manual_confirm(self):
        stage = self.run_ui("stageChanges().then(()=>({requests,task,confirmations,state:commitBusinessRecheckState()}))", self.PASSED)
        self.assertEqual(stage["requests"], [{"url": "/api/tasks/commit-task/stage",
            "payload": {"digest": "digest-before", "paths": ["feature.cs"]}}])
        self.assertTrue(stage["state"]["passed"])
        self.assertEqual(len(stage["confirmations"]), 1)
        commit = self.run_ui("commitChanges().then(()=>({requests,confirmations}))", self.PASSED + """
post=async(url,payload)=>{requests.push({url,payload});return {task,commitId:'b'.repeat(40)};};
""")
        self.assertTrue(commit["requests"][0]["payload"].pop("requestId"))
        self.assertEqual(commit["requests"], [{"url": "/api/tasks/commit-task/commit",
            "payload": {"message": "old message", "digest": "digest-before", "paths": ["feature.cs"]}}])
        manual = self.run_ui("confirmManualCommit().then(()=>({requests,confirmations,toasts}))", self.PASSED)
        self.assertEqual(manual["requests"], [])
        self.assertEqual(manual["confirmations"], [])
        self.assertIn("先完成真实提交", manual["toasts"][0][0])

    def test_partial_reviewed_scope_can_stage_but_cannot_commit(self):
        setup = self.PASSED + """
task.git.entries.push({path:'second.cs',code:' M'});
task.git.taskEntries=structuredClone(task.git.entries);
task.execution.commitBusinessRecheck.repairScope.paths.push('second.cs');
"""
        result = self.run_ui("commitChanges().then(()=>({requests,confirmations,toasts,html:renderCommit()}))", setup)
        self.assertEqual(result["requests"], [])
        self.assertEqual(result["confirmations"], [])
        self.assertIn("全部受审文件", result["toasts"][0][0])
        self.assertNotRegex(result["html"], r'id="stageChanges"[^>]*disabled')
        self.assertRegex(result["html"], r'id="commitChanges" disabled')
        self.assertIn("可以分批 Stage", result["html"])

    def test_full_reviewed_scope_enables_commit_with_exact_paths(self):
        setup = self.PASSED + """
task.git.entries.push({path:'second.cs',code:' M'});
task.git.taskEntries=structuredClone(task.git.entries);
task.execution.commitBusinessRecheck.repairScope.paths.push('second.cs');
ui.commitSelectedPaths=['second.cs','feature.cs'];
post=async(url,payload)=>{requests.push({url,payload});return {task,commitId:'b'.repeat(40)};};
"""
        result = self.run_ui("(async()=>{const html=renderCommit();await commitChanges();return {html,requests,confirmations};})()", setup)
        self.assertNotRegex(result["html"], r'id="commitChanges"[^>]*disabled')
        self.assertEqual(result["requests"][0]["url"], "/api/tasks/commit-task/commit")
        self.assertEqual(result["requests"][0]["payload"]["paths"], ["second.cs", "feature.cs"])
        self.assertEqual(len(result["confirmations"]), 1)

    def test_zero_selected_screenshot_recovers_by_explicit_select_all_then_confirmation(self):
        setup = self.PASSED + """
task.git.entries=['feature.cs','second.cs','plan.md','validator.py'].map(path=>({path,code:' M'}));
task.git.taskEntries=structuredClone(task.git.entries);
task.execution.commitBusinessRecheck.repairScope.paths=task.git.entries.map(item=>item.path);
ui.commitSelectedPaths=[];ui.commitConfirmed=true;
"""
        result = self.run_ui("""(()=>{const before=renderCommit();selectAllCommitRepairs();
const selected=structuredClone(ui),after=renderCommit();ui.commitConfirmed=true;
return {before,selected,after,confirmed:renderCommit(),requests,gitRefreshes,confirmations};})()""", setup,
                             fields={"commitMessage": {"value": "未保存的提交说明"}, "verificationNote": {"value": "真机验收仍待执行"}})
        self.assertIn("尚未提交到 Git；已选 0 / 4", result["before"])
        self.assertIn("不是审核失败", result["before"])
        self.assertNotIn("data-commit-repair-path=", result["before"])
        self.assertNotIn('id="recheckCommitWorkingTree"', result["before"])
        self.assertNotRegex(result["before"], r'id="selectAllCommitRepairs"[^>]*disabled')
        self.assertRegex(result["before"], r'id="commitChanges" disabled')
        self.assertEqual(result["selected"]["commitSelectedPaths"], ["feature.cs", "second.cs", "plan.md", "validator.py"])
        self.assertFalse(result["selected"]["commitConfirmed"])
        self.assertEqual(result["selected"]["commitMessage"], "未保存的提交说明")
        self.assertEqual(result["selected"]["verificationNote"], "真机验收仍待执行")
        self.assertRegex(result["after"], r'id="commitChanges" disabled')
        self.assertNotRegex(result["confirmed"], r'id="commitChanges"[^>]*disabled')
        self.assertRegex(result["confirmed"], r'id="confirmManualCommit" disabled')
        self.assertLess(result["confirmed"].index('id="commitChanges"'), result["confirmed"].index('id="stageChanges"'))
        self.assertLess(result["confirmed"].index('id="stageChanges"'), result["confirmed"].index('id="confirmManualCommit"'))
        self.assertIn('class="actions commit-manual-action"', result["confirmed"])
        self.assertEqual(result["requests"], [])
        self.assertEqual(result["gitRefreshes"], [])
        self.assertEqual(result["confirmations"], [])
        self.assertIn('on("selectAllCommitRepairs", "click", selectAllCommitRepairs)', self.source)

    def test_select_all_never_includes_unreviewed_foreign_or_mixed_files(self):
        result = self.run_ui("(()=>{selectAllCommitRepairs();return {ui,requests,gitRefreshes};})()", self.PASSED + """
task.git.entries.push({path:'foreign.cs',code:' M'},{path:'mixed.cs',code:' M'},{path:'other-owned.cs',code:' M'});
task.git.foreignEntries=[task.git.entries[1]];task.git.mixedEntries=[task.git.entries[2]];
task.git.taskEntries=structuredClone(task.git.entries);ui.commitSelectedPaths=['foreign.cs','mixed.cs','other-owned.cs'];
""")
        self.assertEqual(result["ui"]["commitSelectedPaths"], ["feature.cs"])
        self.assertFalse(result["ui"]["commitConfirmed"])
        self.assertEqual(result["requests"], [])
        self.assertEqual(result["gitRefreshes"], [])

    def test_select_all_requires_current_complete_owned_scope_and_ready_commit_stage(self):
        for change in ("busy=true;", "task.activeJob='ask';", "task.jobState='queued';",
                       "task.archivedAt='today';", "task.stage='execute';", "task.git.committed=true;",
                       "task.detailState={status:'pending'};", "task.detailState={status:'error'};",
                       "task.git.taskChangeOwnershipKnown=false;", "task.git.taskEntries=[];", "task.git.entries=[];",
                       "task.git.mixedEntries=[task.git.entries[0]];", "task.git.foreignEntries=[task.git.entries[0]];",
                       "task.execution.commitBusinessRecheck.current=false;", "task.git.head='b'.repeat(40);",
                       "task.execution.commitBusinessRecheck.review.verdict='fail';",
                       "task.execution.checkResults.items[0].route='blocking';",
                       "task.execution.commitBusinessRecheck.repairScope.taskId='other';",
                       "task.execution.commitBusinessRecheck.repairScope.paths.push('feature.cs');",
                       "health.capabilities.commitWorkingTreeRecheck=false;"):
            with self.subTest(change=change):
                result = self.run_ui("(()=>{selectAllCommitRepairs();return {ui,requests,gitRefreshes};})()", self.PASSED +
                                     "ui.commitSelectedPaths=[];ui.commitConfirmed=true;" + change)
                self.assertEqual(result["ui"]["commitSelectedPaths"], [])
                self.assertTrue(result["ui"]["commitConfirmed"])
                self.assertEqual(result["requests"], [])
                self.assertEqual(result["gitRefreshes"], [])

    def test_stale_working_receipt_restores_recheck_selection_and_hides_select_all(self):
        result = self.run_ui("({html:renderCommit()})", self.PASSED +
                             "task.execution.commitBusinessRecheck.current=false;")
        self.assertIn("data-commit-repair-path=", result["html"])
        self.assertIn('id="recheckCommitWorkingTree"', result["html"])
        self.assertNotIn('id="selectAllCommitRepairs"', result["html"])

    def test_dirty_snapshot_disables_clean_recheck_and_points_to_working_selection(self):
        result = self.run_ui("({html:renderCommitBusinessRecheck(),requests})")
        self.assertRegex(result["html"], r'id="recheckCommitBusiness" disabled>复核已提交版本')
        self.assertIn("使用下方“检查所选工作区修复并 Review”", result["html"])
        self.assertNotRegex(result["html"], r'id="recheckCommitWorkingTree"[^>]*disabled')
        self.assertEqual(result["requests"], [])

    def test_clean_snapshot_keeps_the_existing_committed_recheck_entry(self):
        result = self.run_ui("({html:renderCommitBusinessRecheck(),requests})", "task.git.entries=[];")
        self.assertRegex(result["html"], r'id="recheckCommitBusiness" >重新检查业务并 Review')
        self.assertNotIn('id="recheckCommitWorkingTree"', result["html"])
        self.assertEqual(result["requests"], [])

    def test_long_failure_teaser_is_bounded_while_full_report_is_preserved(self):
        setup = self.PASSED + """
Object.assign(task.execution.commitBusinessRecheck,{status:'needs_attention',current:false,
 checksReport:{verification:[{check_id:'BUSINESS',scope:'current',status:'failed',result:'业务失败'.repeat(90)+'完整证据结尾'}]}});
"""
        result = self.run_ui("({html:renderCommit()})", setup)
        bottom = result["html"].split('id="commitActionStatus"', 1)[1]
        import re
        items = re.findall(r"<li>(.*?)</li>", bottom)
        self.assertEqual(len(items), 1)
        self.assertEqual(len(items[0]), 100)
        self.assertTrue(items[0].endswith("…"))
        self.assertNotIn("完整证据结尾", bottom)
        self.assertIn("完整证据结尾", result["html"].split('id="commitActionStatus"', 1)[0])

    def test_working_pass_explains_external_commit_requires_fresh_recheck(self):
        result = self.run_ui("({html:renderCommit()})", self.PASSED)
        self.assertIn("可核对文件后 Stage／Commit；外部提交后刷新并重新复核，再确认人工提交", result["html"])
        self.assertNotIn("真实提交完成后再确认人工提交", result["html"])

    def test_working_pass_explains_commit_confirmation_and_matching_button_state(self):
        for confirmed in (False, True):
            with self.subTest(confirmed=confirmed):
                result = self.run_ui("({html:renderCommit(),requests})", self.PASSED +
                                     f"ui.commitConfirmed={str(confirmed).lower()};")
                bottom = result["html"].split('id="commitActionStatus"', 1)[1]
                self.assertIn("若在外部提交，刷新并重新复核后再确认人工提交", bottom)
                if confirmed:
                    self.assertIn("已勾选确认，无需重复复核，可点击 Commit", bottom)
                    self.assertNotIn("勾选上方确认框后", bottom)
                    self.assertNotRegex(bottom, r'id="commitChanges"[^>]*disabled')
                else:
                    self.assertIn("已通过；勾选上方确认框后可点击 Commit（也可先 Stage）", bottom)
                    self.assertNotIn("无需重复复核", bottom)
                    self.assertRegex(bottom, r'id="commitChanges" disabled')
                self.assertRegex(bottom, r'id="confirmManualCommit" disabled')
                self.assertEqual(result["requests"], [])

    def test_working_failures_remain_visible_without_false_git_change_claim(self):
        setup = self.PASSED + """
Object.assign(task.execution.commitBusinessRecheck,{status:'needs_attention',current:false,
 checksReport:{verification:[{check_id:'BUSINESS',scope:'current',status:'failed',result:'当前调用链仍缺少入口'}]}});
"""
        result = self.run_ui("({html:renderCommit()})", setup)
        bottom = result["html"].split('id="commitActionStatus"', 1)[1]
        self.assertIn("当前调用链仍缺少入口", bottom)
        self.assertIn("选择当前工作区修复文件", bottom)
        self.assertIn('href="#commitWorkingTreeRepairFiles"', bottom)
        self.assertNotIn('id="recheckCommitBusinessAtCommit"', bottom)
        self.assertNotIn("Git 版本已变化", bottom)
        self.assertNotIn("修复并提交后", result["html"])


if __name__ == "__main__":
    unittest.main()
