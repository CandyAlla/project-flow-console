from __future__ import annotations

import re
import unittest

import test_commit_recheck_ui as existing


@unittest.skipUnless(existing.NODE, "Node.js required")
class CommitBusinessRecheckUiTests(unittest.TestCase):
    """Run the production UI functions against isolated task/HTTP fixtures."""

    @classmethod
    def setUpClass(cls):
        existing.CommitRecheckUiTests.setUpClass.__func__(cls)
        for name in ("recheckCommitBusiness", "recheckCommitWorkingTree", "updateCommitRepairSelection", "selectAllCommitRepairs", "cancelCommitBusinessRecheck", "taskCommitEntries",
                     "stageChanges", "commitChanges", "reviewPanel", "challengeReviewDetails"):
            cls.functions += "\n" + re.search(
                rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", cls.source, re.M | re.S
            ).group()

    def task(self):
        task = existing.CommitRecheckUiTests.task(self)
        task["acceptanceMode"] = "device_after_commit"
        task["git"]["head"] = "a" * 40
        task["execution"].update(status="complete", flowMode="standard",
                                  review={"verdict": "pass", "summary": "合并前 Review，不得作本轮结论"})
        row = task["execution"]["checkResults"]["items"][0]
        row.update(check_id="CHECK-BUSINESS", check="价格传递", status="passed", reason="源码版本已变化",
                   binding={"required": True, "phase": "implementation"})
        task["execution"]["checkResults"]["can_continue"] = False
        return task

    def run_ui(self, expression, setup="", task=None, fields=None):
        return existing.CommitRecheckUiTests.run_ui(self, expression, task=task or self.task(),
            setup="""
health.capabilities.commitBusinessRecheck=true;
const gitRefreshes=[];
let api=async url=>{gitRefreshes.push(url);events.push('git-refresh');return {task:structuredClone(task)};};
""" + setup, fields=fields)

    QUEUED_RESPONSE = """
post=async(url,payload)=>{
  requests.push({url,payload});
  const next=structuredClone(task);
  next.activeJob='commit_business_recheck'; next.jobState='queued';
  next.execution.commitBusinessRecheck={status:'queued',phase:'checks',runId:'run-1',current:false,
    basis:{head:next.git.head,code_digest:next.git.digest}};
  return {task:next};
};
"""

    COMPLETE = """
task.execution.commitBusinessRecheck={status:'complete',phase:'complete',runId:'run-1',current:true,
  basis:{head:task.git.head,code_digest:task.git.digest},
  review:{verdict:'pass',summary:'合并后的独立 Review 通过'}};
task.execution.checkResults.items[0].route='passed';
task.execution.checkResults.can_continue=true;
"""

    def test_business_and_maintenance_are_separate_and_stale_pass_cannot_confirm(self):
        result = self.run_ui("({html:renderCommit(),ui})")
        self.assertRegex(result["html"], r'id="recheckCommitBusiness" >重新检查业务并 Review')
        self.assertRegex(result["html"], r'id="recheckCommitChecks" >重新核实维护检查')
        self.assertIn("源码版本已变化", result["html"])
        self.assertRegex(result["html"], r'id="commitConfirmed"[^>]*disabled')
        for button in ("confirmManualCommit", "stageChanges", "commitChanges"):
            self.assertRegex(result["html"], rf'id="{button}" disabled')
        self.assertFalse(result["ui"]["commitConfirmed"])
        self.assertIn('on("recheckCommitBusiness", "click", recheckCommitBusiness)', self.source)

    def commit_action_status(self, html):
        self.assertIn('id="commitActionStatus"', html)
        return html.split('id="commitActionStatus"', 1)[1]

    def test_stale_checks_without_recheck_record_explain_the_lock_at_both_entry_points(self):
        task = self.task()
        task["execution"]["checkResults"]["items"][0]["reason"] = "源码版本已变化 <当前提交>"
        result = self.run_ui("({section:renderCommitBusinessRecheck(),html:renderCommit(),ui,requests})", task=task)
        self.assertIn("暂不能确认人工提交", result["section"])
        self.assertIn("复核", result["section"])
        bottom = self.commit_action_status(result["html"])
        self.assertIn("源码版本已变化 &lt;当前提交&gt;", bottom)
        self.assertNotIn("<当前提交>", bottom)
        self.assertRegex(bottom, r'id="recheckCommitBusinessAtCommit"(?![^>]*disabled)[^>]*>')
        self.assertRegex(result["html"], r'id="commitConfirmed"[^>]*disabled')
        self.assertRegex(bottom, r'id="confirmManualCommit"[^>]*disabled')
        self.assertFalse(result["ui"]["commitConfirmed"])
        self.assertEqual(result["requests"], [])

    def test_failed_recheck_keeps_its_actual_error_next_to_manual_commit(self):
        setup = self.COMPLETE + """
task.execution.commitBusinessRecheck.status='needs_attention';
task.execution.commitBusinessRecheck.current=false;
task.execution.commitBusinessRecheck.error='业务检查仍有 7 项未通过 <保留失败>';
"""
        result = self.run_ui("({html:renderCommit(),ui,requests})", setup)
        bottom = self.commit_action_status(result["html"])
        self.assertIn("业务检查仍有 7 项未通过 &lt;保留失败&gt;", bottom)
        self.assertNotIn("<保留失败>", bottom)
        self.assertRegex(bottom, r'id="recheckCommitBusinessAtCommit"(?![^>]*disabled)[^>]*>')
        self.assertRegex(bottom, r'id="confirmManualCommit"[^>]*disabled')
        self.assertFalse(result["ui"]["commitConfirmed"])
        self.assertEqual(result["requests"], [])

    def test_latest_failed_check_details_replace_stale_ledger_reasons_at_commit_actions(self):
        setup = """
task.ruleContract={checks:[{check_id:'ACCEPT-DEVICE',scope:'手机验收',phase:'acceptance'}]};
task.execution.commitBusinessRecheck={status:'needs_attention',phase:'checks',current:false,
  basis:{head:task.git.head,code_digest:task.git.digest},error:'业务检查仍未全部通过',
  checksReport:{verification:[
    {check_id:'ACCEPT-DEVICE',scope:'手机验收',status:'skipped',result:'手机测试尚未执行'},
    ...[1,2,3,4].map(index=>({check_id:'CHECK-'+index,check:'检查'+index,scope:'范围'+index,status:'failed',
      result:'实际失败'+index+' <当前报告>',evidence:'Current.cs:'+index}))]}};
"""
        result = self.run_ui("({html:renderCommit(),ui,requests,task})", setup)
        bottom = self.commit_action_status(result["html"])
        self.assertIn("最近复核报告的未通过项", bottom)
        self.assertIn("实际失败1 &lt;当前报告&gt;", bottom)
        self.assertIn("实际失败3 &lt;当前报告&gt;", bottom)
        self.assertNotIn("实际失败4", bottom)
        self.assertNotIn("手机测试尚未执行", bottom)
        self.assertNotIn("源码版本已变化", bottom)
        self.assertIn('href="#commitBusinessRecheckReport"', bottom)
        self.assertIn('id="commitBusinessRecheckReport"', result["html"])
        self.assertRegex(bottom, r'id="confirmManualCommit"[^>]*disabled')
        self.assertFalse(result["ui"]["commitConfirmed"])
        self.assertFalse(result["task"]["git"]["committed"])
        self.assertEqual(result["requests"], [])

    def test_recent_review_findings_are_labeled_and_not_reused_during_run_or_after_git_changes(self):
        setup = self.COMPLETE + """
const state=task.execution.commitBusinessRecheck;
state.status='needs_attention';state.phase='review';state.current=false;
state.review={verdict:'needs_fix',summary:'本轮独立 Review 发现问题',findings:[
  {title:'请求入口缺失',body:'当前回调没有补请求 <定位>'}]};
"""
        for change, expected in (("", "最近复核报告的未通过项"),
                                 ("state.status='running';task.activeJob='commit_business_recheck';", "正在进行"),
                                 ("task.git.head='changed-head';", "Git 版本已变化")):
            with self.subTest(change=change):
                result = self.run_ui("({html:renderCommit(),ui,requests,task})", setup + change)
                bottom = self.commit_action_status(result["html"])
                self.assertIn(expected, bottom)
                if change:
                    self.assertNotIn("当前回调没有补请求", bottom)
                else:
                    self.assertIn("请求入口缺失：当前回调没有补请求 &lt;定位&gt;", bottom)
                    self.assertIn('href="#commitBusinessRecheckReport"', bottom)
                self.assertRegex(bottom, r'id="confirmManualCommit"[^>]*disabled')
                self.assertFalse(result["ui"]["commitConfirmed"])
                self.assertFalse(result["task"]["git"]["committed"])
                self.assertEqual(result["requests"], [])

    def test_bottom_recheck_button_uses_the_existing_read_only_recovery_action(self):
        binding = re.search(
            r'on\("recheckCommitBusinessAtCommit",\s*"click",\s*recheckCommitBusiness\);', self.source)
        self.assertIsNotNone(binding, "The recovery button must use the existing guarded recheck handler")
        setup = self.QUEUED_RESPONSE + """
const handlers={};
const on=(id,event,handler)=>{handlers[id+':'+event]=handler;};
""" + binding.group()
        result = self.run_ui("handlers['recheckCommitBusinessAtCommit:click']().then(()=>({requests,task,ui,html:renderCommit()}))", setup)
        self.assertEqual(result["requests"], [{"url": "/api/tasks/commit-task/commit/recheck-business",
                                               "payload": {"digest": "digest-before", "head": "a" * 40}}])
        self.assertEqual(result["task"]["activeJob"], "commit_business_recheck")
        self.assertFalse(result["task"]["git"]["committed"])
        self.assertFalse(result["task"]["verification"]["approved"])
        self.assertFalse(result["ui"]["commitConfirmed"])
        self.assertIn("等待", self.commit_action_status(result["html"]))

    def test_queued_or_running_recheck_cannot_be_started_again_from_commit_actions(self):
        for status in ("queued", "running"):
            with self.subTest(status=status):
                setup = self.COMPLETE + f"""
task.execution.commitBusinessRecheck.status='{status}';
task.execution.commitBusinessRecheck.phase='checks';
task.activeJob='commit_business_recheck';task.jobState='{status}';
"""
                result = self.run_ui("recheckCommitBusiness().then(()=>({requests,html:renderCommit(),ui}))", setup)
                bottom = self.commit_action_status(result["html"])
                button = re.search(r'<button[^>]*id="recheckCommitBusinessAtCommit"[^>]*>', bottom)
                if button:
                    self.assertIn("disabled", button.group())
                self.assertRegex(bottom, r'id="confirmManualCommit"[^>]*disabled')
                self.assertEqual(result["requests"], [])
                self.assertFalse(result["ui"]["commitConfirmed"])

    def test_passing_recheck_requires_a_new_explicit_confirmation_at_commit_actions(self):
        result = self.run_ui("""(()=>{
const blocked=renderCommit();
""" + self.COMPLETE + """
const passed=renderCommit();
return {blocked,passed,ui,requests,task};
})()""")
        bottom = self.commit_action_status(result["passed"])
        self.assertIn("勾选", bottom)
        self.assertFalse(result["ui"]["commitConfirmed"])
        self.assertNotRegex(result["passed"], r'id="commitConfirmed"[^>]*disabled')
        self.assertRegex(bottom, r'id="confirmManualCommit"[^>]*disabled')
        self.assertFalse(result["task"]["git"]["committed"])
        self.assertFalse(result["task"]["verification"]["approved"])
        self.assertEqual(result["requests"], [])

    def test_bottom_recheck_respects_service_task_and_git_readiness(self):
        changes = ("health.capabilities.commitBusinessRecheck=false;", "busy=true;",
                   "task.activeJob='ask';", "task.archivedAt='today';", "task.stage='execute';",
                   "delete task.git.head;", "delete task.git.digest;")
        for change in changes:
            with self.subTest(change=change):
                setup = self.COMPLETE + "task.execution.commitBusinessRecheck.status='needs_attention';" + change
                result = self.run_ui("recheckCommitBusiness().then(()=>({requests,html:renderCommit()}))", setup)
                bottom = self.commit_action_status(result["html"])
                button = re.search(r'<button[^>]*id="recheckCommitBusinessAtCommit"[^>]*>', bottom)
                if button:
                    self.assertIn("disabled", button.group())
                self.assertEqual(result["requests"], [])

    def test_starts_one_read_only_job_preserves_drafts_and_never_confirms(self):
        result = self.run_ui("recheckCommitBusiness().then(()=>({requests,updates,task,ui,toasts,saved,html:renderCommit()}))",
                             self.QUEUED_RESPONSE, fields={"commitMessage": {"value": "提交备注草稿"},
                                                          "verificationNote": {"value": "仍待设备验证"}})
        self.assertEqual(result["requests"], [{"url": "/api/tasks/commit-task/commit/recheck-business",
                                               "payload": {"digest": "digest-before", "head": "a" * 40}}])
        self.assertEqual(result["updates"], [{"id": "commit-task", "follow": False}] * 2)
        self.assertEqual(result["task"]["stage"], "commit")
        self.assertFalse(result["task"]["git"]["committed"])
        self.assertFalse(result["task"]["verification"]["approved"])
        self.assertFalse(result["ui"]["commitConfirmed"])
        self.assertEqual(result["ui"]["commitMessage"], "提交备注草稿")
        self.assertEqual(result["ui"]["verificationNote"], "仍待设备验证")
        self.assertEqual(result["ui"]["commitSelectedPaths"], ["feature.cs"])
        self.assertIn("等待执行业务复核", result["html"])
        self.assertIn('id="cancelCommitBusinessRecheck"', result["html"])
        self.assertNotIn("合并前 Review", result["html"])

    def test_external_commit_refreshes_stale_thirteen_file_snapshot_before_recheck(self):
        task = self.task()
        task["git"]["entries"] = [{"path": f"file-{index}.cs", "code": "M "} for index in range(13)]
        task["git"]["taskEntries"] = task["git"]["entries"]
        setup = self.QUEUED_RESPONSE + """
api=async url=>{
  gitRefreshes.push(url);
  const next=structuredClone(task);
  next.git={...next.git,head:'b'.repeat(40),digest:'fresh-clean',entries:[],taskEntries:[]};
  return {task:next};
};
"""
        result = self.run_ui("recheckCommitBusiness().then(()=>({gitRefreshes,requests,updates,task,ui}))", setup,
                             task=task, fields={"commitMessage": {"value": "外部提交备注草稿"},
                                                "verificationNote": {"value": "待真机测试"}})
        self.assertEqual(result["gitRefreshes"], ["/api/tasks/commit-task/git-status"])
        self.assertEqual(result["requests"], [{"url": "/api/tasks/commit-task/commit/recheck-business",
                                               "payload": {"digest": "fresh-clean", "head": "b" * 40}}])
        self.assertEqual(result["task"]["git"]["entries"], [])
        self.assertEqual(result["task"]["git"]["taskEntries"], [])
        self.assertEqual(result["ui"]["commitMessage"], "外部提交备注草稿")
        self.assertEqual(result["ui"]["verificationNote"], "待真机测试")
        self.assertFalse(result["ui"]["commitConfirmed"])
        self.assertFalse(result["task"]["git"]["committed"])
        self.assertFalse(result["task"]["verification"]["approved"])

    def test_fresh_uncommitted_changes_are_displayed_without_starting_recheck(self):
        setup = self.QUEUED_RESPONSE + """
api=async url=>{
  gitRefreshes.push(url);
  const next=structuredClone(task);
  next.git={...next.git,digest:'fresh-dirty',entries:[{path:'actual.cs',code:' M'}]};
  return {task:next};
};
"""
        result = self.run_ui("recheckCommitBusiness().then(()=>({requests,task,ui,toasts,updates}))", setup)
        self.assertEqual(result["requests"], [])
        self.assertEqual(result["task"]["git"]["digest"], "fresh-dirty")
        self.assertEqual(result["task"]["git"]["entries"][0]["path"], "actual.cs")
        self.assertIn("仍有 1 项未提交改动", result["toasts"][0][0])
        self.assertFalse(result["ui"]["commitConfirmed"])
        self.assertFalse(result["task"]["git"]["committed"])

    def test_task_project_or_version_change_during_git_refresh_cannot_start_or_apply(self):
        changes = ("task={...task,id:'other-task'};ui.commitMessage='另一任务草稿';",
                   "currentProjectId='other-project';ui.commitMessage='另一项目草稿';",
                   "task.git.head='new-head';", "task.git.digest='new-digest';")
        for change in changes:
            with self.subTest(change=change):
                setup = self.QUEUED_RESPONSE + "api=async()=>{const next=structuredClone(task);" + change + "return {task:next};};"
                result = self.run_ui("recheckCommitBusiness().then(()=>({requests,updates,ui,toasts}))", setup)
                self.assertEqual(result["requests"], [])
                self.assertEqual(result["updates"], [])
                if "另一" in change:
                    self.assertIn("另一", result["ui"]["commitMessage"])
                    self.assertEqual(result["toasts"], [])
                else:
                    self.assertIn("刷新期间页面的 Git 版本已变化", result["toasts"][0][0])

    def test_invalid_git_refresh_cannot_replace_current_task_or_start_recheck(self):
        for change in ("next.id='wrong-task';", "delete next.git.head;", "delete next.git.digest;",
                       "delete next.git.entries;", "next.git.entries={};"):
            with self.subTest(change=change):
                setup = self.QUEUED_RESPONSE + "api=async()=>{const next=structuredClone(task);" + change + "return {task:next};};"
                result = self.run_ui("recheckCommitBusiness().then(()=>({requests,updates,ui,toasts}))", setup)
                self.assertEqual(result["requests"], [])
                self.assertEqual(result["updates"], [])
                self.assertFalse(result["ui"]["commitConfirmed"])
                self.assertTrue(result["toasts"][0][1])

    def test_fresh_task_state_is_respected_before_starting_recheck(self):
        changes = ("next.stage='execute';", "next.archivedAt='today';", "next.manualCompletion={at:'today'};",
                   "next.git.committed=true;", "next.activeJob='ask';", "next.jobState='queued';",
                   "next.execution.commitBusinessRecheck={status:'running'};")
        for change in changes:
            with self.subTest(change=change):
                setup = self.QUEUED_RESPONSE + "api=async()=>{const next=structuredClone(task);" + change + "return {task:next};};"
                result = self.run_ui("recheckCommitBusiness().then(()=>({requests,updates,ui,toasts}))", setup)
                self.assertEqual(result["requests"], [])
                self.assertEqual(result["updates"], [{"id": "commit-task", "follow": False}])
                self.assertFalse(result["ui"]["commitConfirmed"])
                self.assertIn("任务状态已更新", result["toasts"][0][0])

    def test_git_refresh_failure_keeps_drafts_and_does_not_start_recheck(self):
        result = self.run_ui("recheckCommitBusiness().then(()=>({requests,updates,ui,toasts,busy}))",
                             "api=async()=>{throw Error('Git 读取失败');};",
                             fields={"commitMessage": {"value": "保留提交备注"},
                                     "verificationNote": {"value": "保留验收草稿"}})
        self.assertEqual(result["requests"], [])
        self.assertEqual(result["updates"], [])
        self.assertFalse(result["ui"]["commitConfirmed"])
        self.assertEqual(result["ui"]["commitMessage"], "保留提交备注")
        self.assertEqual(result["ui"]["verificationNote"], "保留验收草稿")
        self.assertIn("Git 读取失败", result["toasts"][0][0])
        self.assertFalse(result["busy"])

    def test_running_checks_and_review_show_actual_phase_and_lock_writes(self):
        for phase, label in (("checks", "正在重新检查业务"), ("review", "正在进行独立 Review")):
            setup = self.COMPLETE + f"task.execution.commitBusinessRecheck.status='running';task.execution.commitBusinessRecheck.phase='{phase}';"
            setup += "task.activeJob='commit_business_recheck';task.jobState='running';delete task.execution.commitBusinessRecheck.review;"
            result = self.run_ui("Promise.all([recheckCommitBusiness(),confirmManualCommit(),commitChanges(),stageChanges()]).then(()=>({requests,html:renderCommit()}))", setup)
            self.assertEqual(result["requests"], [])
            self.assertIn(label, result["html"])
            for button in ("recheckCommitBusiness", "recheckCommitChecks", "confirmManualCommit", "stageChanges", "commitChanges"):
                self.assertRegex(result["html"], rf'id="{button}" disabled')

    def test_complete_requires_fresh_evidence_and_independent_pass(self):
        for change in ("state.current=false;", "state.basis.head='new-head';", "state.basis.code_digest='new-digest';",
                       "delete state.current;", "delete state.review;", "state.review.verdict='fail';",
                       "state.review.verdict='skipped';", "state.status='needs_attention';"):
            with self.subTest(change=change):
                result = self.run_ui("confirmManualCommit().then(()=>({requests,html:renderCommit(),ui}))",
                                     self.COMPLETE + "const state=task.execution.commitBusinessRecheck;" + change)
                self.assertEqual(result["requests"], [])
                self.assertFalse(result["ui"]["commitConfirmed"])
                self.assertRegex(result["html"], r'id="confirmManualCommit" disabled')

    def test_complete_result_does_not_auto_confirm_and_keeps_current_review(self):
        result = self.run_ui("({requests,html:renderCommit(),ui})", self.COMPLETE + "ui.commitConfirmed=false;")
        self.assertEqual(result["requests"], [])
        self.assertIn("当前版本的业务检查与 Review 已通过", result["html"])
        self.assertIn("合并后的独立 Review 通过", result["html"])
        self.assertNotIn("合并前 Review", result["html"])
        self.assertRegex(result["html"], r'id="confirmManualCommit" disabled')
        self.assertNotRegex(result["html"], r'id="commitConfirmed"[^>]*disabled')

    def test_passing_current_result_allows_explicit_manual_confirmation(self):
        setup = self.COMPLETE + """
post=async(url,payload)=>{requests.push({url,payload});return {task:{...task,git:{...task.git,committed:true}},commitId:task.git.head};};
"""
        result = self.run_ui("confirmManualCommit().then(()=>({requests,task,ui}))", setup)
        self.assertEqual([row["url"] for row in result["requests"]], ["/api/tasks/commit-task/commit/confirm-manual"])
        self.assertTrue(result["task"]["git"]["committed"])
        self.assertFalse(result["ui"]["commitConfirmed"])

    def test_failed_review_is_visible_instead_of_historical_pass(self):
        setup = self.COMPLETE + """
const state=task.execution.commitBusinessRecheck;
state.status='needs_attention'; state.current=false;
state.review={verdict:'fail',summary:'当前合并存在遗漏 <检查>',findings:[{severity:'P1',title:'关闭重选错误',file:'Queue.cs',line:20,detail:'需补齐当前入口'}]};
"""
        result = self.run_ui("({html:renderCommit()})", setup)
        self.assertIn("当前合并存在遗漏 &lt;检查&gt;", result["html"])
        self.assertIn("关闭重选错误", result["html"])
        self.assertNotIn("合并前 Review", result["html"])
        self.assertRegex(result["html"], r'id="recheckCommitBusiness" >')

    def test_current_check_failure_details_are_visible_beside_preserved_old_ledger(self):
        setup = self.COMPLETE + """
const state=task.execution.commitBusinessRecheck;
state.status='needs_attention';state.current=false;delete state.review;
state.checksReport={verification:[{check_id:'CHECK-PRICE',check:'价格传递',scope:'合并后的队列',status:'failed',
  result:'倍率未应用 <当前结果>',evidence:'Queue.cs:25 实际观察缺少倍率'}]};
"""
        result = self.run_ui("({html:renderCommit()})", setup)
        self.assertIn('<details open><summary><strong>本轮业务检查报告（1 项）', result["html"])
        self.assertIn("倍率未应用 &lt;当前结果&gt;", result["html"])
        self.assertIn("Queue.cs:25 实际观察缺少倍率", result["html"])
        self.assertIn("合并后的队列", result["html"])
        self.assertIn('class="section unified-check-results"', result["html"])
        self.assertNotIn("合并前 Review", result["html"])

    def test_old_service_and_non_commit_states_cannot_start(self):
        changes = ("delete health.capabilities.commitBusinessRecheck;", "task.stage='execute';", "task.git.committed=true;",
                   "busy=true;", "task.activeJob='ask';", "task.jobState='queued';", "task.archivedAt='today';",
                   "delete task.git.digest;", "delete task.git.head;")
        for change in changes:
            with self.subTest(change=change):
                result = self.run_ui("recheckCommitBusiness().then(()=>({requests,html:renderCommitBusinessRecheck()}))", change)
                self.assertEqual(result["requests"], [])
                if "committed=true" not in change:
                    self.assertRegex(result["html"], r'id="recheckCommitBusiness" disabled')
        old = self.run_ui("renderCommitBusinessRecheck()", changes[0])
        self.assertIn("服务需空闲后更新并重启", old)

    def test_task_project_and_local_git_changes_do_not_apply_stale_response(self):
        for change in ("task={...task,id:'other-task'};ui.commitMessage='另一任务草稿';",
                       "currentProjectId='other-project';ui.commitMessage='另一项目草稿';",
                       "task.git.head='new-head';", "task.git.digest='new-digest';"):
            with self.subTest(change=change):
                setup = self.QUEUED_RESPONSE.replace("return {task:next};", change + "return {task:next};")
                result = self.run_ui("recheckCommitBusiness().then(()=>({requests,updates,ui,toasts}))", setup)
                self.assertEqual(len(result["requests"]), 1)
                self.assertEqual(result["updates"], [{"id": "commit-task", "follow": False}])
                if "另一" in change:
                    self.assertIn("另一", result["ui"]["commitMessage"])
                    self.assertEqual(result["toasts"], [])

    def test_wrong_task_version_or_missing_receipt_is_rejected(self):
        for change in ("next.id='other-task';", "next.git.head='new-head';", "next.git.digest='new-digest';",
                       "delete next.execution.commitBusinessRecheck;", "next.git.committed=true;"):
            with self.subTest(change=change):
                setup = self.QUEUED_RESPONSE.replace("return {task:next};", change + "return {task:next};")
                result = self.run_ui("recheckCommitBusiness().then(()=>({updates,ui,toasts}))", setup)
                self.assertEqual(result["updates"], [{"id": "commit-task", "follow": False}])
                self.assertFalse(result["ui"]["commitConfirmed"])
                self.assertTrue(result["toasts"][0][1])

    def test_error_retains_drafts_and_clears_old_confirmation(self):
        result = self.run_ui("recheckCommitBusiness().then(()=>({updates,ui,toasts,busy}))",
            "post=async()=>{throw Error('当前版本发生变化，请刷新');};", fields={"verificationNote": {"value": "尚未提交的验收备注"}})
        self.assertEqual(result["updates"], [{"id": "commit-task", "follow": False}])
        self.assertFalse(result["ui"]["commitConfirmed"])
        self.assertEqual(result["ui"]["verificationNote"], "尚未提交的验收备注")
        self.assertIn("当前版本发生变化", result["toasts"][0][0])
        self.assertFalse(result["busy"])

    def test_stop_is_scoped_to_this_task_and_preserves_evidence(self):
        setup = self.COMPLETE + """
task.activeJob='commit_business_recheck';task.jobState='running';task.execution.commitBusinessRecheck.status='running';
post=async(url,payload)=>{requests.push({url,payload});const next=structuredClone(task);next.activeJob=null;next.jobState='idle';next.execution.commitBusinessRecheck.status='interrupted';return {task:next};};
"""
        result = self.run_ui("cancelCommitBusinessRecheck().then(()=>({requests,task,ui,html:renderCommit()}))", setup)
        self.assertEqual(result["requests"], [{"url": "/api/tasks/commit-task/cancel", "payload": {}}])
        self.assertEqual(result["task"]["execution"]["commitBusinessRecheck"]["review"]["verdict"], "pass")
        self.assertFalse(result["ui"]["commitConfirmed"])
        self.assertIn("业务复核已停止", result["html"])
        for change in ("task={...task,id:'other-task'};", "currentProjectId='other-project';",
                       "task.execution.commitBusinessRecheck.runId='new-run';"):
            result = self.run_ui("cancelCommitBusinessRecheck().then(()=>({updates,toasts}))",
                                 setup.replace("return {task:next};", change + "return {task:next};"))
            self.assertEqual(result["updates"], [])
            self.assertEqual(result["toasts"], [])


if __name__ == "__main__":
    unittest.main()
