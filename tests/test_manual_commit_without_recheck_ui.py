"""Manual commit registration is independent of optional business review.

The production JS runs against isolated HTTP fixtures. Real Git write controls
remain locked while manual registration preserves reports and pending acceptance.
"""
import re
import unittest

import test_commit_business_recheck_ui as business
import test_commit_recheck_ui as existing


@unittest.skipUnless(existing.NODE, "Node.js required")
class ManualCommitWithoutRecheckUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        business.CommitBusinessRecheckUiTests.setUpClass.__func__(cls)
        for name in ("summaryFromTask", "queueStateFor", "statusText", "hubTaskStateLabel", "activeFlowStageId", "isReadOnlyStageView",
                     "isCompletedStage", "renderPendingTaskContent", "lockPendingTaskActions", "approveVerification",
                     "effectiveManualCases", "requiredManualIndexes", "isRequiredManualCase", "allManualCasesAreGate"):
            cls.functions += "\n" + re.search(
                rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", cls.source, re.M | re.S
            ).group()

    task = business.CommitBusinessRecheckUiTests.task

    def run_ui(self, expression, setup="", task=None):
        return business.CommitBusinessRecheckUiTests.run_ui(
            self, expression, setup="health.capabilities.manualCommitWithoutRecheck=true;const cancelTaskDetailRefresh=()=>{};\n" + setup, task=task)

    SUCCESS = """
post=async(url,payload)=>{
  requests.push({url,payload});
  const next=structuredClone(task);
  Object.assign(next.git,{committed:true,commitId:next.git.head,commitSource:'manual',confirmedAt:'now'});
  return {task:next,commitId:next.git.head};
};
"""
    FAILED = """
task.execution.commitBusinessRecheck={status:'needs_attention',phase:'review',current:false,
  basis:{head:'old-head',code_digest:'old-digest'},error:'原问题未关闭 <保留>',
  checksReport:{verification:[{check_id:'BUSINESS-1',scope:'ad',status:'failed',result:'恢复回调遗漏',evidence:'Ads.cs:9'}]},
  review:{verdict:'needs_fix',summary:'原 Review 失败',findings:[
    {severity:'P1',title:'恢复时丢失回调',file:'Ads.cs',line:9,detail:'回调未调用'}],verification_gaps:['待真机验收']}};
"""

    def test_stale_business_evidence_enables_manual_registration_only(self):
        result = self.run_ui("({html:renderCommit(),ui,requests})")
        self.assertRegex(result["html"], r'id="confirmManualCommit"(?![^>]*disabled)[^>]*>')
        self.assertRegex(result["html"], r'id="commitConfirmed"(?![^>]*disabled)[^>]*>')
        for name in ("stageChanges", "commitChanges"):
            self.assertRegex(result["html"], rf'id="{name}"[^>]*disabled')
        self.assertTrue(result["ui"]["commitConfirmed"])
        self.assertIn("无需重新 Review", result["html"])
        self.assertIn("源码版本已变化", result["html"])
        self.assertNotIn("暂不能确认人工提交", result["html"])
        self.assertEqual(result["requests"], [])

    def test_failed_review_registers_with_one_request_and_preserves_every_report(self):
        result = self.run_ui("""(async()=>{
          const before=structuredClone(task.execution);const html=renderCommit();
          await confirmManualCommit();return {before,html,task,requests};
        })()""", self.FAILED + self.SUCCESS)
        self.assertEqual(result["requests"], [{"url": "/api/tasks/commit-task/commit/confirm-manual",
                                              "payload": {"digest": "digest-before"}}])
        self.assertEqual(result["before"], result["task"]["execution"])
        self.assertTrue(result["task"]["git"]["committed"])
        self.assertFalse(result["task"]["verification"]["approved"])
        self.assertIn("原问题未关闭 &lt;保留&gt;", result["html"])

    def test_no_maintenance_recheck_even_when_only_maintenance_is_blocking(self):
        result = self.run_ui("confirmManualCommit().then(()=>({requests,task}))", self.SUCCESS,
                             task=existing.CommitRecheckUiTests.manual_task(self))
        self.assertEqual(len(result["requests"]), 1)
        self.assertTrue(result["requests"][0]["url"].endswith("/confirm-manual"))
        self.assertFalse(result["task"]["verification"]["approved"])

    def test_pending_detail_projection_does_not_delay_registration(self):
        result = self.run_ui("""(async()=>{
          const html=renderCommit();await confirmManualCommit();return {html,requests,task};
        })()""", "task.detailState={status:'pending'};delete task.execution.checkResults;" + self.SUCCESS)
        self.assertRegex(result["html"], r'id="confirmManualCommit"(?![^>]*disabled)[^>]*>')
        self.assertRegex(result["html"], r'id="commitChanges"[^>]*disabled')
        self.assertEqual(len(result["requests"]), 1)
        self.assertTrue(result["task"]["git"]["committed"])

    def test_clean_external_submission_of_working_repairs_can_register(self):
        result = self.run_ui("""(async()=>{
          const html=renderCommit();await confirmManualCommit();return {html,requests,task};
        })()""", self.FAILED + "task.execution.commitBusinessRecheck.mode='working_tree';" + self.SUCCESS)
        self.assertRegex(result["html"], r'id="confirmManualCommit"(?![^>]*disabled)[^>]*>')
        self.assertIn("已无未提交修复", result["html"])
        self.assertEqual(len(result["requests"]), 1)
        self.assertTrue(result["task"]["git"]["committed"])

    def test_dirty_working_repairs_cannot_register_old_head(self):
        result = self.run_ui("""(async()=>{
          const html=renderCommit();await confirmManualCommit();return {html,requests,toasts};
        })()""", self.FAILED + "task.execution.commitBusinessRecheck.mode='working_tree';task.git.entries=[{path:'feature.cs',code:' M'}];")
        self.assertRegex(result["html"], r'id="confirmManualCommit"[^>]*disabled')
        self.assertEqual(result["requests"], [])
        self.assertIn("不能确认旧 HEAD", result["toasts"][0][0])

    def test_registration_preserves_reports_after_confirmation_without_dead_buttons(self):
        result = self.run_ui("confirmManualCommit().then(()=>({html:renderCommit(),task}))", self.FAILED + self.SUCCESS)
        html = result["html"]
        for text in ("原问题未关闭 &lt;保留&gt;", "恢复回调遗漏", "恢复时丢失回调", "待真机验收", "原始结果：failed"):
            self.assertIn(text, html)
        self.assertIn("不代表检查或验收通过", html)
        for name in ("recheckCommitBusiness", "recheckCommitWorkingTree", "repairCommitBusiness", "cancelCommitBusinessRecheck"):
            self.assertNotIn(f'id="{name}"', html)
        self.assertFalse(result["task"]["verification"]["approved"])

    def test_live_operations_archival_missing_git_and_unchecked_consent_still_block(self):
        for setup in ("busy=true;", "task.activeJob='execution';", "task.jobState='queued';",
                      "task.archivedAt='now';", "delete task.git.head;", "delete task.git.digest;",
                      "ui.commitConfirmed=false;", "task.execution.commitBusinessRecheck={status:'running'};"):
            with self.subTest(setup=setup):
                result = self.run_ui("""(async()=>{
                  const html=renderCommit();await confirmManualCommit();return {html,requests};
                })()""", setup)
                self.assertRegex(result["html"], r'id="confirmManualCommit"[^>]*disabled')
                self.assertEqual(result["requests"], [])

    def test_old_worker_explains_restart_and_keeps_legacy_gate(self):
        result = self.run_ui("confirmManualCommit().then(()=>({html:renderCommit(),requests}))",
                             "delete health.capabilities.manualCommitWithoutRecheck;")
        self.assertIn("空闲后更新并重启服务", result["html"])
        self.assertRegex(result["html"], r'id="confirmManualCommit"[^>]*disabled')
        self.assertEqual(result["requests"], [])

    def test_manual_registration_is_pending_acceptance_in_summary_and_navigation(self):
        result = self.run_ui("confirmManualCommit().then(()=>({summary:summaryFromTask(task),hub:hubTaskStateLabel(summaryFromTask(task)),label:statusText(),html:renderCommit()}))",
                             "health.ok=true;task.acceptanceMode='manual_before_commit';" + self.SUCCESS)
        self.assertEqual(result["summary"]["state"], "attention")
        self.assertFalse(result["summary"]["verificationApproved"])
        self.assertEqual(result["label"], "人工提交已登记 · 等待人工验收")
        self.assertEqual(result["hub"], "待人工验收")
        self.assertIn('id="backToVerify"', result["html"])
        self.assertNotIn('id="newTaskButton"', result["html"])

    def test_manual_registration_with_completed_acceptance_can_still_be_done(self):
        result = self.run_ui("confirmManualCommit().then(()=>({summary:summaryFromTask(task),html:renderCommit()}))",
                             "task.acceptanceMode='manual_before_commit';task.verification.approved=true;" + self.SUCCESS)
        self.assertEqual(result["summary"]["state"], "done")
        self.assertIn('id="newTaskButton"', result["html"])

    def test_manual_registered_verification_is_current_and_editable(self):
        result = self.run_ui("({active:activeFlowStageId(),readonly:isReadOnlyStageView('verify'),completed:isCompletedStage('verify')})", """
task.acceptanceMode='manual_before_commit';task.stage='verify';task.maxStageIndex=7;
Object.assign(task.git,{committed:true,commitSource:'manual'});
ui.module='flow';const stages=['input','discuss','plan','worktree','execute','verify','commit','bugfix'].map(id=>({id}));
""")
        self.assertEqual(result, {"active": "verify", "readonly": False, "completed": False})

    def test_pending_page_and_global_action_lock_allow_only_manual_registration(self):
        result = self.run_ui("""(()=>{
          const html=renderPendingTaskContent('commit');lockPendingTaskActions();return {html,buttons,controls};
        })()""", """
task.detailState={status:'pending'};
const buttons=['confirmManualCommit','refreshGit','stageChanges','commitChanges','recheckCommitBusiness'].map(id=>({id,disabled:false,matches:()=>false}));
const controls=['commitConfirmed','taskAcceptanceMode','path'].map(id=>({id,disabled:false}));
const stageContentEl={querySelectorAll:selector=>selector==='button'?buttons:controls};
""")
        self.assertIn('id="confirmManualCommit"', result["html"])
        flags = {button["id"]: button["disabled"] for button in result["buttons"]}
        self.assertFalse(flags.pop("confirmManualCommit"))
        self.assertFalse(flags.pop("refreshGit"))
        self.assertTrue(all(flags.values()))
        controls = {control["id"]: control["disabled"] for control in result["controls"]}
        self.assertFalse(controls.pop("commitConfirmed"))
        self.assertTrue(all(controls.values()))

    def test_registered_manual_commit_can_submit_actual_acceptance_without_another_commit(self):
        result = self.run_ui("approveVerification().then(()=>({requests,task,toasts}))", """
task.acceptanceMode='manual_before_commit';task.stage='verify';
Object.assign(task.git,{committed:true,commitSource:'manual'});
task.execution.result={manual_cases:[{title:'恢复后广告回调',required:true}]};ui.checks=[true];
task.execution.manualCaseRouting={approvalBasis:'round1'};ui.verificationBasis='round1';
post=async(url,payload)=>{requests.push({url,payload});const next=structuredClone(task);
  next.verification.approved=true;next.stage='bugfix';return {task:next};};
""")
        self.assertEqual(result["requests"], [{"url": "/api/tasks/commit-task/verification",
                                              "payload": {"checks": [True], "note": "manual draft", "approvalBasis": "round1"}}])
        self.assertTrue(result["task"]["git"]["committed"])
        self.assertTrue(result["task"]["verification"]["approved"])
        self.assertEqual(result["task"]["stage"], "bugfix")

    def test_new_acceptance_round_cannot_reuse_previous_tab_checks(self):
        result = self.run_ui("approveVerification().then(()=>({requests,task,toasts,ui}))", """
task.stage='verify'; task.execution.result={manual_cases:[{title:'主流程',expected:'旧预期',required:true}]};
task.execution.manualCaseRouting={approvalBasis:'round1'};ui.verificationBasis='round1';ui.checks=[true];
api=async()=>{const next=structuredClone(task);next.execution.result.manual_cases[0].expected='新预期';
    next.execution.manualCaseRouting.approvalBasis='round2';return {task:next};};
""")
        self.assertEqual(result["requests"], [])
        self.assertEqual(result["ui"]["checks"], [])
        self.assertIn("验收轮次", result["toasts"][0][0])


if __name__ == "__main__":
    unittest.main()
