"""A one-time Commit exception preserves reports and requires a current view."""
import unittest

import test_commit_business_recheck_ui as business
import test_commit_recheck_ui as existing


@unittest.skipUnless(existing.NODE, "Node.js required")
class BatchCommitOverrideUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        business.CommitBusinessRecheckUiTests.setUpClass.__func__(cls)

    def task(self):
        value = business.CommitBusinessRecheckUiTests.task(self)
        value["id"] = "24e06fef-590c-4e20-88ec-144cbe18edc7"
        value["detailState"] = {"status": "ready"}
        value["git"]["entries"] = [{"path": "feature.cs", "code": " M"}]
        value["userCommitOverride"] = {"taskId": value["id"], "reason": "仅当前这批任务"}
        value["userCommitOverrideView"] = {"active": True, "valid": True, "reason": ""}
        value["execution"].update(status="needs_attention", review={
            "verdict": "needs_fix", "summary": "审核问题仍保留",
            "findings": [{"severity": "P2", "title": "恢复时可能漏记", "file": "feature.cs",
                          "line": 12, "detail": "原问题未关闭"}],
            "verification_gaps": ["待双端真机验收"],
        })
        value["execution"]["checkResults"]["task_id"] = value["id"]
        return value

    def run_ui(self, expression, setup="", task=None):
        return business.CommitBusinessRecheckUiTests.run_ui(
            self, expression, setup="health.capabilities.manualCommitWithoutRecheck=true;" + setup,
            task=task or self.task())

    def test_current_exception_enables_commit_and_keeps_failed_review_visible(self):
        original = self.task()
        result = self.run_ui("({html:renderCommit(),task,state:commitBusinessRecheckState()})", task=original)
        self.assertFalse(result["state"]["blocked"])
        for name in ("stageChanges", "commitChanges"):
            self.assertRegex(result["html"], rf'id="{name}"(?![^>]*disabled)[^>]*>')
        for text in ("审核问题仍保留", "恢复时可能漏记", "原问题未关闭", "待双端真机验收", "本次已按你的要求直接进入 Commit"):
            self.assertIn(text, result["html"])
        self.assertEqual(result["task"]["execution"], original["execution"])
        self.assertFalse(result["task"]["verification"]["approved"])

    def test_current_exception_posts_commit_without_recheck_or_repair(self):
        result = self.run_ui("commitChanges().then(()=>({requests,task,toasts}))", setup="""
post=async(url,payload)=>{
  requests.push({url,payload});
  return {task:structuredClone(task),commitId:task.git.head};
};
""")
        self.assertEqual(len(result["requests"]), 1)
        self.assertEqual(result["requests"][0]["url"], f'/api/tasks/{self.task()["id"]}/commit')
        self.assertEqual(result["requests"][0]["payload"]["paths"], ["feature.cs"])
        self.assertEqual(result["task"]["execution"]["review"]["verdict"], "needs_fix")

    def test_previous_review_is_visible_when_latest_review_was_interrupted(self):
        result = self.run_ui("({html:renderCommit(),task})", setup="""
task.execution.previousReview=task.execution.review;task.execution.review=null;
""")
        self.assertIn("审核问题仍保留", result["html"])
        self.assertIn("恢复时可能漏记", result["html"])
        self.assertEqual(result["task"]["execution"]["previousReview"]["verdict"], "needs_fix")

    def test_expired_exception_locks_commit_and_displays_reason(self):
        result = self.run_ui("""(async()=>{
          const html=renderCommit();await commitChanges();await stageChanges();return {html,requests};
        })()""", setup="task.userCommitOverrideView={active:true,valid:false,reason:'代码变化，放行已失效 <保留>'};")
        self.assertIn("代码变化，放行已失效 &lt;保留&gt;", result["html"])
        for name in ("stageChanges", "commitChanges"):
            self.assertRegex(result["html"], rf'id="{name}"[^>]*disabled')
        self.assertEqual(result["requests"], [])

    def test_unloaded_exception_never_uses_missing_check_projection_as_permission(self):
        result = self.run_ui("({html:renderCommit()})", setup="""
delete task.userCommitOverrideView;delete task.execution.checkResults;
task.detailState={status:'pending'};
""")
        for name in ("stageChanges", "commitChanges"):
            self.assertRegex(result["html"], rf'id="{name}"[^>]*disabled')

    def test_busy_running_queued_and_archived_exception_cannot_write(self):
        for setup in ("busy=true;", "task.activeJob='execution';", "task.jobState='queued';", "task.archivedAt='now';"):
            with self.subTest(setup=setup):
                result = self.run_ui("""(async()=>{
                  const html=renderCommit();await commitChanges();await stageChanges();return {html,requests};
                })()""", setup=setup)
                for name in ("stageChanges", "commitChanges"):
                    self.assertRegex(result["html"], rf'id="{name}"[^>]*disabled')
                self.assertEqual(result["requests"], [])

    def test_ordinary_task_keeps_its_existing_review_gate(self):
        result = self.run_ui("""(async()=>{
          const html=renderCommit();await commitChanges();await stageChanges();return {html,requests};
        })()""", setup="delete task.userCommitOverride;delete task.userCommitOverrideView;")
        for name in ("stageChanges", "commitChanges"):
            self.assertRegex(result["html"], rf'id="{name}"[^>]*disabled')
        self.assertEqual(result["requests"], [])


if __name__ == "__main__":
    unittest.main()
