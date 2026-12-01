from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "Node.js required")
class ManualCompletionUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = (Path(__file__).resolve().parents[1] / "app.js").read_text()
        names = ("escapeHTML", "formatDateTime", "summaryFromTask", "queueStateFor", "taskStateLabel", "hubTaskStateLabel",
                 "taskNotificationKey", "taskNotificationSnapshot", "taskNotificationMessage", "renderManualCompletion")
        cls.functions = "\n".join(re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", source, re.M | re.S).group() for name in names)

    def run_js(self, task, expression):
        script = """
const task = JSON.parse(require('node:fs').readFileSync(0,'utf8'));
const currentProjectId='pawdoku',busy=false;
const stages=[{id:'verify',label:'真机自动验收'},{id:'discuss',label:'讨论澄清'}];
const flowStages=()=>stages;
""" + self.functions + f"\nconsole.log(JSON.stringify({expression}));"
        result = subprocess.run([shutil.which("node"), "-e", script], input=json.dumps(task), text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_manual_done_does_not_invent_commit_or_device_acceptance(self):
        for committed, stage in ((False, "discuss"), (True, "verify")):
            with self.subTest(stage=stage):
                task = {"id": "task-a", "title": "任务", "stage": stage, "acceptanceMode": "device_after_commit",
                        "git": {"committed": committed}, "verification": {"approved": False},
                        "manualCompletion": {"at": "2026-10-30", "reason": "按用户要求", "by": "user"}}
                result = self.run_js(task, "(()=>{const before=JSON.stringify(task),summary=summaryFromTask(task),current=taskNotificationSnapshot(summary);return {summary,label:taskStateLabel(summary),hub:hubTaskStateLabel(summary),notification:taskNotificationMessage({...current,state:'attention'},current),unchanged:before===JSON.stringify(task)};})()")
                self.assertEqual(result["summary"]["state"], "done")
                self.assertEqual(result["summary"]["committed"], committed)
                self.assertFalse(result["summary"]["verificationApproved"])
                self.assertEqual(result["label"], "已完成（人工标记）")
                self.assertEqual(result["hub"], "已完成（人工标记）")
                self.assertTrue(result["unchanged"])
                self.assertIn("按用户要求", result["notification"]["body"])
                self.assertNotIn("真机验收已通过", result["notification"]["body"])
                self.assertNotIn("Commit 已完成", result["notification"]["body"])

    def test_reopened_task_returns_to_original_unverified_state(self):
        task = {"id": "task-a", "stage": "verify", "acceptanceMode": "device_after_commit",
                "git": {"committed": True}, "verification": {"approved": False}}
        result = self.run_js(task, "(()=>{const summary=summaryFromTask(task);return {state:summary.state,label:taskStateLabel(summary)};})()")
        self.assertEqual(result, {"state": "attention", "label": "待真机验收"})

    def test_completion_view_keeps_missing_evidence_and_escapes_reason(self):
        task = {"id": "task-a", "stage": "discuss", "git": {"committed": False}, "verification": {"approved": False},
                "manualCompletion": {"at": "2026-10-30", "reason": "<script>test</script>"}}
        html = self.run_js(task, "renderManualCompletion()")
        self.assertIn("没有已确认的提交记录", html)
        self.assertIn("原记录尚未确认通过", html)
        self.assertIn("重新打开任务", html)
        self.assertNotIn("<script>", html)


if __name__ == "__main__":
    unittest.main()
