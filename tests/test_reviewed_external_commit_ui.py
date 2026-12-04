"""Exercise the read-only lookup and revision-bound consent separately from normal commits."""
import re
import unittest

import test_blocker_recovery_ui as recovery_ui


@unittest.skipUnless(recovery_ui.NODE_BIN, "Node.js required")
class ReviewedExternalCommitUiTests(unittest.TestCase):
    evaluate = recovery_ui.BlockerRecoveryUiTests.evaluate

    @classmethod
    def setUpClass(cls):
        recovery_ui.BlockerRecoveryUiTests.setUpClass()
        source = recovery_ui.APP_PATH.read_text()
        functions = [recovery_ui.BlockerRecoveryUiTests.functions]
        for name in ("reviewedExternalScope", "renderReviewedExternalCommit",
                     "checkReviewedExternalCommit", "registerReviewedExternalCommit", "renderReviewedExternalBlockers"):
            functions.append(re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}",
                                       source, re.MULTILINE | re.DOTALL).group())
        cls.functions = "\n".join(functions)

    def run_ui(self, actions):
        task = {"id": "external", "stage": "execute", "acceptanceMode": "device_after_commit",
                "execution": {"status": "needs_attention"}, "git": {"head": "previous"}}
        setup = """
let reviewedExternalCheck = null, projectSelectionVersion = 1, taskSelectionVersion = 1;
health.capabilities.reviewedExternalCommit = true;
const candidate = {head: 'head123', digest: 'digest123', reviewId: 'review123',
  blockerIds: ['inventory'], blockers: [{id: 'inventory', label: '<历史失败>', checkId: 'SCAN',
    scope: '全库扫描', evidence: ['<首错>']}]};
let lookup = candidate;
const api = async url => { requests.push(url); return {candidate: lookup}; };
let approved = false;
const window = {confirm: () => approved};
post = async (url, body) => {requests.push({url, body}); return {task: {...task, stage: 'verify'}};};
setTask = next => {task = next;};
"""
        return self.evaluate(f"(async () => {{ {actions} }})()", task, setup)

    def test_registration_reads_on_request_and_requires_note_and_confirmation(self):
        result = self.run_ui("""
const initial = renderReviewedExternalCommit(), queriesOnRender = requests.length;
await checkReviewedExternalCommit(); const checked = renderReviewedExternalCommit();
approved = true; await registerReviewedExternalCommit();
approved = false; reviewedExternalCheck.reason = '  验收保留  '; await registerReviewedExternalCommit();
const beforeConfirmation = requests.length;
approved = true; await registerReviewedExternalCommit();
return {initial, queriesOnRender, checked, beforeConfirmation, requests, stage: task.stage};
""")
        self.assertEqual(result["queriesOnRender"], 0)
        self.assertNotIn('id="registerReviewedExternalCommit"', result["initial"])
        self.assertIn("&lt;历史失败&gt;", result["checked"])
        self.assertIn("SCAN", result["checked"])
        self.assertIn("全库扫描", result["checked"])
        self.assertIn("&lt;首错&gt;", result["checked"])
        self.assertIn("head123", result["checked"])
        self.assertEqual(result["beforeConfirmation"], 1)
        self.assertEqual(result["requests"], ["/api/tasks/external/reviewed-external-candidate", {
            "url": "/api/tasks/external/commit/register-reviewed-external",
            "body": {"head": "head123", "digest": "digest123", "reviewId": "review123",
                     "blockerIds": ["inventory"], "reason": "验收保留"},
        }])
        self.assertEqual(result["stage"], "verify")

    def test_missing_candidate_capability_or_changed_task_blocks_registration(self):
        result = self.run_ui("""
lookup = null; await checkReviewedExternalCommit(); const missing = renderReviewedExternalCommit();
lookup = candidate; await checkReviewedExternalCommit(); reviewedExternalCheck.reason = '授权';
approved = true; taskSelectionVersion++; await registerReviewedExternalCommit();
const changed = renderReviewedExternalCommit();
health.capabilities.reviewedExternalCommit = false; await checkReviewedExternalCommit();
return {missing, changed, unsupported: renderReviewedExternalCommit(), requests};
""")
        self.assertIn("没有符合登记条件的提交", result["missing"])
        self.assertNotIn("head123", result["changed"])
        self.assertEqual(result["unsupported"], "")
        self.assertEqual(len(result["requests"]), 2)

    def test_incomplete_labels_and_rejected_candidate_require_new_lookup(self):
        result = self.run_ui("""
lookup = {...candidate, blockers: [{id: 'other', label: '另一项'}]};
await checkReviewedExternalCommit(); const incomplete = renderReviewedExternalCommit();
lookup = candidate; await checkReviewedExternalCommit(); approved = true; reviewedExternalCheck.reason = '授权';
post = async url => {requests.push(url); throw new Error('提交或审查已变化');};
await registerReviewedExternalCommit(); await registerReviewedExternalCommit();
return {incomplete, rejected: renderReviewedExternalCommit(), requests, toasts, stage: task.stage};
""")
        self.assertNotIn('id="registerReviewedExternalCommit"', result["incomplete"])
        self.assertNotIn('id="registerReviewedExternalCommit"', result["rejected"])
        self.assertIn("不完整", result["toasts"][0][0])
        self.assertIn("已变化", result["toasts"][1][0])
        self.assertEqual(len(result["requests"]), 3)
        self.assertEqual(result["stage"], "execute")
