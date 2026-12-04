"""Run the commit-chain panel and its scoped button actions with a mocked HTTP boundary."""
import json
import re
import subprocess
import unittest

import test_blocker_recovery_ui as harness


@unittest.skipUnless(harness.NODE_BIN, "Node.js required")
class ExternalChainUiTests(unittest.TestCase):
    def test_inspect_review_separate_registration_and_foreign_paths(self):
        source = harness.APP_PATH.read_text()
        functions = [
            re.search(rf"^  (?:async )?function {name}\([^\n]*\) \{{.*?^  \}}", source, re.M | re.S).group()
            for name in ("renderExternalChain", "externalChainAction")]
        script = r"""
let currentProjectId="p", taskSelectionVersion=1, busy=false, externalChainCheck=null;
let task={id:"id",stage:"commit",execution:{},git:{head:"old",digest:"old"}};
const packet={taskId:"id",head:"head123",base:"base123",gitDigest:"git123",digest:"packet123",
  commits:[{sha:"commit1"},{sha:"head123"}],files:[{path:"thing",change:"modified"},
  {path:"plan.md",change:"modified",role:"approved_plan_evidence"}],unowned:{}};
const calls=[];
const escapeHTML = s => String(s).replaceAll("<","&lt;").replaceAll(">","&gt;");
const withAction = action => action();
const setTask = t => {task=t};
const render=()=>{};
const api=async url=>{calls.push(url);return url.endsWith("git-status")?{task:{...task,git:{head:"head123",digest:"git123"}}}:{chain:packet}};
const post=async(url,body)=>{calls.push({url,body});return {task}};
"""
        action = r"""
(async()=>{
 await externalChainAction("inspect");const before=renderExternalChain();
 await externalChainAction("review"); const distinct=calls.length;
 task.execution.commitBusinessRecheck={externalChain:packet,reviewRun:{runId:"review123"},status:"complete",current:true,
  review:{verdict:"pass",external_chain_review:{chain_impact:"affected",impacts:[{path:"thing",impact:"runtime",evidence:"real bytes"}]}}};
 const passed=renderExternalChain();await externalChainAction("register");
 packet.unowned={"<foreign>":["commit1"]};const foreign=renderExternalChain();
 console.log(JSON.stringify({before,passed,foreign,calls,distinct}));
})().catch(e=>{console.error(e);process.exit(1)});
"""
        outcome = subprocess.run([harness.NODE_BIN, "-e", script + "\n".join(functions) + action],
                                 check=True, text=True, capture_output=True)
        result = json.loads(outcome.stdout)
        self.assertIn('id="reviewExternalChain"', result["before"])
        self.assertIn("批准方案副本，仅作审查资料", result["before"])
        self.assertNotIn('id="registerExternalChain"', result["before"])
        self.assertIn("real bytes", result["passed"])
        self.assertIn('id="registerExternalChain"', result["passed"])
        self.assertNotIn('id="reviewExternalChain"', result["foreign"])
        self.assertNotIn('id="registerExternalChain"', result["foreign"])
        self.assertIn("&lt;foreign&gt;", result["foreign"])
        self.assertEqual(result["distinct"], 3)
        self.assertEqual(result["calls"][2], {"url": "/api/tasks/id/commit/recheck-business",
                                              "body": {"head": "head123", "digest": "git123", "chainDigest": "packet123"}})
        self.assertEqual(result["calls"][3], {"url": "/api/tasks/id/commit/register-reviewed-chain",
            "body": {"digest": "git123", "chainReview": {"digest": "packet123", "head": "head123", "runId": "review123"}}})
