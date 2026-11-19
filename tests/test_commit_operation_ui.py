"""Background Commit acknowledgement, lightweight progress and lost responses."""
import unittest

import test_commit_working_tree_recheck_ui as existing


@unittest.skipUnless(existing.business.existing.NODE, "Node.js required")
class CommitOperationUiTests(unittest.TestCase):
    setUpClass = classmethod(existing.business.CommitBusinessRecheckUiTests.setUpClass.__func__)
    task = existing.CommitWorkingTreeRecheckUiTests.task
    run_ui = existing.business.CommitBusinessRecheckUiTests.run_ui
    PASSED = existing.CommitWorkingTreeRecheckUiTests.PASSED
    SETUP = """
const cancelTaskDetailRefresh=()=>events.push('cancel-details');
const operation={id:'operation-1',requestId:'request-1',status:'running',phase:'validating',
  phaseLabel:'核对提交门禁',createdAt:new Date(Date.now()-7000).toISOString()};
post=async(url,payload,options)=>{requests.push({url,payload,retryToken:options.retryToken});
  return {operation:{...operation,requestId:payload.requestId},task:{...task,activeJob:'commitOperation'}};};
"""

    def run_case(self, expression, setup=""):
        return self.run_ui(expression, self.PASSED + self.SETUP + setup)

    def test_acknowledgement_releases_ui_and_renders_real_stage(self):
        result = self.run_case("commitChanges().then(()=>({busy,task,requests,html:renderCommit(),toasts}))")
        self.assertFalse(result["busy"])
        self.assertEqual(len(result["requests"]), 1)
        self.assertFalse(result["requests"][0]["retryToken"])
        self.assertTrue(result["requests"][0]["payload"]["requestId"])
        self.assertIn("后台执行", result["html"])
        self.assertIn("已用时 7 秒", result["html"])
        self.assertIn('aria-current="step"', result["html"])
        self.assertNotIn('id="commitChanges"', result["html"])
        self.assertFalse(result["task"]["verification"]["approved"])

    def test_progress_poll_does_not_refresh_full_task_or_post(self):
        result = self.run_case("pollCommitOperation().then(()=>({task,requests,gitRefreshes,renders}))", """
task.commitOperation=operation;
api=async url=>{gitRefreshes.push(url);return {operation:{...operation,phase:'committing',phaseLabel:'创建 Git 提交'}};};
""")
        self.assertEqual(result["gitRefreshes"], ["/api/tasks/commit-task/commit-operation/operation-1"])
        self.assertEqual(result["requests"], [])
        self.assertEqual(result["task"]["commitOperation"]["phase"], "committing")

    def test_finished_operation_fetches_snapshot_and_preserves_acceptance(self):
        result = self.run_case("pollCommitOperation().then(()=>({task,gitRefreshes,updates,toasts}))", """
task.commitOperation=operation;
api=async url=>{gitRefreshes.push(url);if(url.endsWith('/snapshot'))return {task:{...task,
  stage:'verify',detailState:{status:'pending'},git:{...task.git,committed:true,commitId:'a'.repeat(40)}}};
  return {operation:{...operation,status:'succeeded',commitId:'a'.repeat(40)}};};
""")
        self.assertEqual(len(result["gitRefreshes"]), 2)
        self.assertTrue(result["gitRefreshes"][1].endswith("/snapshot"))
        self.assertFalse(result["task"]["verification"]["approved"])
        self.assertEqual(result["task"]["stage"], "verify")

    def test_lost_acknowledgement_queries_request_without_reposting(self):
        result = self.run_case("commitChanges().then(()=>({requests,gitRefreshes,task,busy}))", """
let sent;
post=async(url,payload)=>{requests.push({url,payload});sent=payload.requestId;throw new TypeError('Failed to fetch');};
api=async url=>{gitRefreshes.push(url);return {operation:{...operation,requestId:sent}};};
""")
        self.assertEqual(len(result["requests"]), 1)
        self.assertEqual(result["gitRefreshes"], ["/api/tasks/commit-task/commit-operation"])
        self.assertEqual(result["task"]["commitOperation"]["id"], "operation-1")
        self.assertFalse(result["busy"])

    def test_unrelated_operation_does_not_acknowledge_lost_request(self):
        result = self.run_case("commitChanges().then(()=>({requests,task,toasts}))", """
post=async(url,payload)=>{requests.push({url,payload});throw new TypeError('Failed to fetch');};
api=async()=>({operation});
""")
        self.assertEqual(len(result["requests"]), 1)
        self.assertNotIn("commitOperation", result["task"])
        self.assertIn("尚未查到本次", result["toasts"][0][0])

    def test_late_progress_cannot_overwrite_different_task(self):
        result = self.run_case("pollCommitOperation().then(()=>({task,updates}))", """
task.commitOperation=operation;
api=async()=>{task={...task,id:'other-task'};return {operation:{...operation,status:'succeeded'}};};
""")
        self.assertEqual(result["task"]["id"], "other-task")
        self.assertEqual(result["updates"], [])

    def test_failed_created_commit_is_not_displayed_as_success(self):
        result = self.run_case("({html:renderCommit(),task})", """
task.commitOperation={...operation,status:'needs_attention',phase:'verifying',
  error:'提交后的内容发生变化',createdCommitId:'b'.repeat(40)};
""")
        self.assertIn("任务尚未确认提交", result["html"])
        self.assertIn("提交后的内容发生变化", result["html"])
        self.assertFalse(result["task"]["git"]["committed"])

    def test_interruption_can_be_explicitly_reconciled_without_reposting_commit(self):
        result = self.run_case("reconcileCommitOperation().then(()=>({requests,task,ui}))", """
task.commitOperation={...operation,status:'interrupted'};
post=async(url,payload)=>{requests.push({url,payload});return {operation:{...operation,status:'failed'},
  task:{...task,commitOperation:{...operation,status:'failed'},detailState:{status:'pending'}}};};
""")
        self.assertEqual(result["requests"], [{"url":"/api/tasks/commit-task/commit-operation/operation-1/reconcile", "payload":{}}])
        self.assertEqual(result["task"]["commitOperation"]["status"],"failed")
        self.assertFalse(result["task"]["verification"]["approved"])
        self.assertFalse(result["ui"]["commitConfirmed"])


if __name__ == "__main__":
    unittest.main()
