from __future__ import annotations

import re
import unittest

import test_commit_business_recheck_ui as existing


@unittest.skipUnless(existing.existing.NODE, "Node.js required")
class CommitBusinessRepairUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        existing.CommitBusinessRecheckUiTests.setUpClass.__func__(cls)
        cls.functions += "\n" + re.search(
            r"^  async function repairCommitBusiness\([^\n]*\) \{.*?^  \}", cls.source, re.M | re.S
        ).group()

    def task(self):
        task = existing.CommitBusinessRecheckUiTests.task(self)
        task["ruleContract"] = {"checks": [
            {"check_id": "PREDICATE", "scope": "道具资格", "required": True, "phase": "implementation"},
            {"check_id": "DEVICE", "scope": "真机", "required": True, "phase": "acceptance"},
        ]}
        task["execution"]["commitBusinessRecheck"] = {
            "status": "needs_attention", "phase": "checks", "runId": "failed-run", "current": False,
            "basis": {"head": task["git"]["head"], "code_digest": task["git"]["digest"]},
            "checksReport": {"verification": [
                {"check_id": "PREDICATE", "scope": "道具资格", "status": "failed",
                 "check": "金币交叉", "result": "金币被计作库存 <错误>", "evidence": "Coordinator.cs:60"},
                {"check_id": "DEVICE", "scope": "真机", "status": "skipped", "result": "尚未验收"},
            ]},
        }
        return task

    def run_ui(self, expression, setup="", task=None, fields=None):
        return existing.CommitBusinessRecheckUiTests.run_ui(
            self, expression, setup="health.capabilities.commitBusinessRepair=true;\n" + setup,
            task=task, fields=fields)

    QUEUED = """
post=async(url,payload)=>{
  requests.push({url,payload});
  const next=structuredClone(task);
  next.stage='execute';next.activeJob='execution';next.jobState='queued';
  next.execution.commitBusinessRepair={status:'pending',sourceRunId:next.execution.commitBusinessRecheck.runId};
  next.execution.commitBusinessRecheckHistory=[next.execution.commitBusinessRecheck];
  delete next.execution.commitBusinessRecheck;
  return {task:next};
};
"""

    def test_current_failure_offers_repair_at_report_and_commit_without_unlocking_commit(self):
        result = self.run_ui("({html:renderCommit(),requests,ui})")
        for button in ("repairCommitBusiness", "repairCommitBusinessAtCommit"):
            self.assertRegex(result["html"], rf'id="{button}"(?![^>]*disabled)[^>]*>按本轮问题修复并 Review')
            self.assertIn(f'on("{button}", "click", repairCommitBusiness)', self.source)
        self.assertIn("不会自动提交或批准验收", result["html"])
        self.assertIn("金币被计作库存 &lt;错误&gt;", result["html"])
        self.assertIn('id="recheckCommitBusinessAtCommit"', result["html"])
        self.assertRegex(result["html"], r'id="confirmManualCommit"[^>]*disabled')
        self.assertFalse(result["ui"]["commitConfirmed"])
        self.assertEqual(result["requests"], [])

    def test_start_binds_original_report_and_git_then_follows_execution_without_git_write(self):
        result = self.run_ui("repairCommitBusiness().then(()=>({requests,gitRefreshes,updates,task,ui,saved,toasts,busy}))",
                             self.QUEUED, fields={"commitMessage": {"value": "retained draft"}})
        self.assertEqual(result["gitRefreshes"], ["/api/tasks/commit-task/git-status"])
        self.assertEqual(result["requests"], [{"url": "/api/tasks/commit-task/commit/repair",
                                             "payload": {"runId": "failed-run", "digest": "digest-before"}}])
        self.assertEqual(result["updates"][-1], {"id": "commit-task", "follow": True})
        self.assertEqual(result["task"]["stage"], "execute")
        self.assertEqual(result["ui"]["commitMessage"], "retained draft")
        self.assertFalse(result["ui"]["commitConfirmed"])
        self.assertIsNone(result["ui"]["commitSelectedPaths"])
        self.assertFalse(result["task"]["git"]["committed"])
        self.assertFalse(result["task"]["verification"]["approved"])
        self.assertEqual(result["task"]["execution"]["commitBusinessRecheckHistory"][0]["status"], "needs_attention")
        self.assertFalse(result["busy"])

    def test_review_findings_allow_repair_even_when_checks_passed(self):
        result = self.run_ui("({state:commitBusinessRepairState(),html:renderCommit()})", """
task.execution.commitBusinessRecheck.checksReport.verification[0].status='passed';
task.execution.commitBusinessRecheck.phase='review';
task.execution.commitBusinessRecheck.review={verdict:'needs_fix',findings:[{title:'缺少入口',body:'请求未接通'}]};
""")
        self.assertTrue(result["state"]["available"])
        self.assertIn("缺少入口", result["html"])

    def test_stale_pass_and_acceptance_only_do_not_offer_or_start_repair(self):
        for change in ("task.git.head='new-head';", "task.git.digest='new-digest';",
                       "task.execution.commitBusinessRecheck.status='complete';",
                       "task.execution.commitBusinessRecheck.checksReport.verification[0].status='passed';",
                       "task.execution.commitBusinessRecheck.checksReport.verification[0].scope='unknown';"):
            with self.subTest(change=change):
                result = self.run_ui("repairCommitBusiness().then(()=>({html:renderCommit(),requests}))", change)
                self.assertNotIn('id="repairCommitBusiness"', result["html"])
                self.assertNotIn('id="repairCommitBusinessAtCommit"', result["html"])
                self.assertEqual(result["requests"], [])

    def test_busy_and_closed_states_do_not_start_repair(self):
        for change in ("busy=true;", "task.activeJob='execution';", "task.jobState='queued';",
                       "task.archivedAt='today';", "task.git.committed=true;", "task.stage='verify';",
                       "task.manualCompletion={at:'today'};"):
            with self.subTest(change=change):
                result = self.run_ui("repairCommitBusiness().then(()=>({requests,state:commitBusinessRepairState()}))", change)
                self.assertEqual(result["requests"], [])
                self.assertFalse(result["state"]["available"])

    def test_old_backend_keeps_report_and_disables_both_repair_buttons(self):
        result = self.run_ui("repairCommitBusiness().then(()=>({html:renderCommit(),requests,toasts,task}))",
                             "health.capabilities.commitBusinessRepair=false;")
        for button in ("repairCommitBusiness", "repairCommitBusinessAtCommit"):
            self.assertRegex(result["html"], rf'id="{button}" disabled')
        self.assertIn("服务需空闲后更新并重启", result["html"])
        self.assertEqual(result["requests"], [])
        self.assertEqual(result["task"], self.task())

    def test_refresh_changes_do_not_apply_stale_report(self):
        for change in ("next.git.digest='changed';", "next.git.head='changed';",
                       "next.execution.commitBusinessRecheck.runId='new-run';",
                       "next.activeJob='execution';", "next.git.committed=true;", "next.archivedAt='today';"):
            with self.subTest(change=change):
                result = self.run_ui("repairCommitBusiness().then(()=>({requests,updates,toasts,task}))", """
api=async()=>{const next=structuredClone(task);
""" + change + "return {task:next};};")
                self.assertEqual(result["requests"], [])
                self.assertTrue(result["toasts"])
                self.assertFalse(result["updates"][-1]["follow"])

    def test_rejected_request_retains_report_and_draft(self):
        result = self.run_ui("repairCommitBusiness().then(()=>({requests,task,ui,toasts,updates,busy}))",
                             "post=async()=>{throw Error('报告依据已过期，请重新复核');};",
                             fields={"commitMessage": {"value": "draft after failure"}})
        self.assertEqual(result["task"], self.task())
        self.assertEqual(result["ui"]["commitMessage"], "draft after failure")
        self.assertIn("报告依据已过期", result["toasts"][0][0])
        self.assertFalse(result["busy"])
        self.assertTrue(all(not row["follow"] for row in result["updates"]))

    def test_navigation_during_refresh_or_post_never_replaces_new_task_or_project(self):
        for phase in ("api", "post"):
            for change in ("task={...task,id:'other-task'};", "currentProjectId='other-project';"):
                with self.subTest(phase=phase, change=change):
                    setup = self.QUEUED + f"""
const originalRequest={phase};
{phase}=async(...args)=>{{const response=await originalRequest(...args);{change}
ui.commitMessage='other task draft';return response;}};
"""
                    result = self.run_ui("repairCommitBusiness().then(()=>({requests,updates,toasts,ui}))", setup)
                    self.assertTrue(all(not row["follow"] for row in result["updates"]))
                    self.assertEqual(result["toasts"], [])
                    self.assertEqual(result["ui"]["commitMessage"], "other task draft")
                    self.assertEqual(len(result["requests"]), 0 if phase == "api" else 1)

    def test_double_click_starts_only_one_repair(self):
        result = self.run_ui("Promise.all([repairCommitBusiness(),repairCommitBusiness()]).then(()=>({requests,task}))", self.QUEUED)
        self.assertEqual(len(result["requests"]), 1)
        self.assertEqual(result["task"]["stage"], "execute")

    def test_wrong_response_cannot_advance_task(self):
        for change in ("next.id='wrong';", "next.execution.commitBusinessRepair.sourceRunId='other-run';",
                       "next.git.committed=true;", "next.stage='discuss';"):
            with self.subTest(change=change):
                setup = self.QUEUED.replace("return {task:next};", change + "return {task:next};")
                result = self.run_ui("repairCommitBusiness().then(()=>({updates,task,toasts}))", setup)
                self.assertEqual(result["task"]["stage"], "commit")
                self.assertTrue(all(not row["follow"] for row in result["updates"]))
                self.assertIn("服务未确认本轮修复已启动", result["toasts"][0][0])


if __name__ == "__main__":
    unittest.main()
