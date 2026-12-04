import re
import unittest

import test_blocker_recovery_ui as recovery_ui


@unittest.skipUnless(recovery_ui.NODE_BIN, "Node.js required")
class WorktreeAdoptionUiTests(unittest.TestCase):
    evaluate = recovery_ui.BlockerRecoveryUiTests.evaluate

    @classmethod
    def setUpClass(cls):
        recovery_ui.BlockerRecoveryUiTests.setUpClass()
        cls.source = recovery_ui.APP_PATH.read_text()
        names = ("worktreeAdoptionScope", "worktreeFilesReady", "renderWorktreeAdoption", "editWorktreeAdoption",
                 "previewWorktreeAdoption", "confirmWorktreeAdoption")
        functions = [recovery_ui.BlockerRecoveryUiTests.functions]
        for name in names:
            functions.append(re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", cls.source,
                                       re.MULTILINE | re.DOTALL).group())
        cls.functions = "\n".join(functions)

    def run_ui(self, action):
        task = {"id": "task", "stage": "execute", "updatedAt": "before", "jobState": "idle",
                "execution": {"status": "needs_attention", "result": {}},
                "worktree": {"status": "ready", "branch": "task-branch"}, "git": {"committed": False}}
        setup = """
let worktreeAdoption = null, projectSelectionVersion = 1, taskSelectionVersion = 1, token = 'service';
health.capabilities.reviewedWorktreeAdoption = true;
const candidate = {taskId: 'task', head: 'a'.repeat(40), branch: 'task-branch', digest: 'b'.repeat(64), files: [
  {path:'<Owned>.py', kind:'owned_revision', sha256:'c'.repeat(64)},
  {path:'fixture.json', kind:'new_evidence', sha256:'d'.repeat(64), references:[{path:'<Owned>.py'}]}]};
let queried = candidate, hook = () => {}, onPost = () => {}, reviewQueued = true;
const api = async url => {requests.push(url); hook(); return {candidate: queried};};
const button = {disabled:true};
document.getElementById = id => button;
const edit = (field, digest = candidate.digest) => editWorktreeAdoption({
   target: field, currentTarget: {dataset: {digest}}
});
const choose = (index, checked=true) => edit({type:'checkbox',dataset:{adoptionFile:String(index)},checked});
const reason = text => edit({id:'worktreeAdoptionReason',value:text});
const evidence = text => edit({id:'worktreeAdoptionEvidence',value:text});
post = async (url, body, options) => {
  requests.push({url,body,options}); onPost(); return {task:{...task,id:'task',updatedAt:'after'},reviewQueued};
};
setTask = next => {task = next;};
"""
        return self.evaluate(f"(async () => {{ {action} }})()", task, setup)

    def test_normal_entry_points_wired_and_no_automatic_lookup(self):
        self.assertIn("renderWorktreeAdoption() + renderExecute()", self.source)
        for element, event, handler in (("previewWorktreeAdoption", "click", "previewWorktreeAdoption"),
                                        ("worktreeAdoptionFields", "input", "editWorktreeAdoption"),
                                        ("confirmWorktreeAdoption", "click", "confirmWorktreeAdoption")):
            self.assertIn(f'on("{element}", "{event}", {handler})', self.source)
        result = self.run_ui("""
const before = renderWorktreeAdoption(); const reads = requests.length;
await previewWorktreeAdoption();
return {before, reads, preview:renderWorktreeAdoption(), selected:worktreeAdoption.selected.size};
""")
        self.assertEqual((result["reads"], result["selected"]), (0, 0))
        self.assertIn('id="previewWorktreeAdoption"', result["before"])
        self.assertIn("&lt;Owned&gt;.py", result["preview"])
        self.assertIn("d" * 64, result["preview"])
        self.assertIn("a" * 40, result["preview"])
        self.assertRegex(result["preview"], r'id="confirmWorktreeAdoption" disabled')

    def test_explicit_subset_reason_evidence_and_queued_status(self):
        result = self.run_ui("""
await previewWorktreeAdoption(); await confirmWorktreeAdoption();
choose(0); choose(1); choose(1,false); await confirmWorktreeAdoption();
reason('  修订  '); await confirmWorktreeAdoption();
edit({id:'worktreeAdoptionEvidence',value:'错误版本'},'obsolete');
const wasDisabled = button.disabled; evidence('  外部核验记录  '); const ready = !button.disabled;
await confirmWorktreeAdoption(); await confirmWorktreeAdoption();
const queued = toasts.pop()[0]; reviewQueued=false;
await previewWorktreeAdoption(); choose(1); reason('来源'); evidence('证据'); const needsReference=button.disabled;
await confirmWorktreeAdoption(); choose(0); await confirmWorktreeAdoption();
return {requests,wasDisabled,ready,queued,needsReference,manual:toasts.pop()[0],stage:task.stage,git:task.git};
""")
        self.assertTrue(result["wasDisabled"])
        self.assertTrue(result["ready"])
        self.assertTrue(result["needsReference"])
        self.assertEqual(len(result["requests"]), 4)
        self.assertEqual(result["requests"][1], {
            "url": "/api/tasks/task/execution/adopt-worktree-candidate", "body": {"digest": "b" * 64,
                "confirmCandidateScope": True, "reason": "修订", "evidence": "外部核验记录",
                "files": [{"path": "<Owned>.py", "sha256": "c" * 64}]}, "options": {"retryToken": False}})
        self.assertIn("独立审查已排队", result["queued"])
        self.assertIn("按当前执行阶段继续", result["manual"])
        self.assertEqual(result["stage"], "execute")
        self.assertFalse(result["git"]["committed"])

    def test_stale_or_foreign_preview_never_enables_post(self):
        result = self.run_ui("""
hook=()=>{taskSelectionVersion++}; await previewWorktreeAdoption();
const changedDuringRead=worktreeAdoption===null; hook=()=>{};
for (const bad of [{...candidate,taskId:'other'}, {...candidate,branch:'other'},
     {...candidate,files:[candidate.files[0],candidate.files[0]]},
     {...candidate,files:[{...candidate.files[0],sha256:'bad'}]}]) {
  queried=bad; await previewWorktreeAdoption(); await confirmWorktreeAdoption();
}
queried=null; await previewWorktreeAdoption(); const empty=renderWorktreeAdoption();
queried=candidate; await previewWorktreeAdoption(); choose(0); reason('x'); evidence('y');
token='rotated'; await confirmWorktreeAdoption(); const stale=renderWorktreeAdoption();
health.capabilities.reviewedWorktreeAdoption=false; await previewWorktreeAdoption();
return {changedDuringRead,empty,stale,hidden:renderWorktreeAdoption(),requests,toasts};
""")
        self.assertTrue(result["changedDuringRead"])
        self.assertIn("没有可登记", result["empty"])
        self.assertNotIn('id="confirmWorktreeAdoption"', result["stale"])
        self.assertEqual(result["hidden"], "")
        self.assertEqual(len(result["toasts"]), 4)
        self.assertTrue(all(isinstance(item, str) for item in result["requests"]))

    def test_stale_response_cannot_replace_current_task_and_failed_post_requires_new_lookup(self):
        result = self.run_ui("""
await previewWorktreeAdoption(); choose(0); reason('x'); evidence('y');
onPost=()=>{task={...task,id:'other'}; taskSelectionVersion++;}; await confirmWorktreeAdoption();
const other=task.id; task={...task,id:'task'}; taskSelectionVersion++;
await previewWorktreeAdoption(); choose(0); reason('x'); evidence('y');
post = async()=>{requests.push('POST failed'); throw new Error('工作区已变化');};
await confirmWorktreeAdoption(); await confirmWorktreeAdoption();
return {other,toasts,errors:requests.filter(x=>x==='POST failed').length,cleared:worktreeAdoption===null};
""")
        self.assertEqual(result["other"], "other")
        self.assertTrue(result["cleared"])
        self.assertEqual(result["errors"], 1)
        self.assertIn("工作区已变化", result["toasts"][0][0])
