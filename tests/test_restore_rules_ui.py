"""Exercise discussion recovery choices without a live task or a model."""
from pathlib import Path
import re
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "requires Node.js")
class RestoreRulesUiTests(unittest.TestCase):
    def test_review_cancel_change_project_and_supplement(self):
        source = (Path(__file__).resolve().parents[1] / "app.js").read_text()

        def function(name):
            start = re.search(rf"^  (?:async )?function {name}\(", source, re.M).start()
            return source[start:source.index("\n  }", start) + 4]

        actions = "\n".join(map(function, (
            "escapeHTML", "renderDiscussionContent", "confirmOriginalRules",
            "reviewOriginalRules", "supplementRuleEvidence")))
        script = actions + r"""
const assert = require('node:assert/strict');
let task = {id: 'abc', discussion: {status: 'error'}};
let busy = false, ui = {discussionNote: '</textarea><img>'}, projectSelectionVersion = 0, taskSelectionVersion = 0;
let note = '', choose = 'cancel', markup, shown = 0, removed = 0, updates = 0, switchOnRead = false;
const writes = [], path = '/api/tasks/abc/discussion/restore-rules';
const preview = {revision: 'a', ruleIds: ['R1'], conflicts: [
  {rule_id: 'R1', fields: {statement: {old: '<img>', new: '新规则'}, excludes: {old: [], new: ['A','B']}}}
]};
const eventLogDetails = () => '', callout = value => value, sectionError = () => '<error>';
const withAction = fn => fn(), showToast = () => {}, setTask = () => updates++;
const api = async url => {
  assert.equal(url, path);
  if (switchOnRead) projectSelectionVersion++;
  return {preview};
};
const post = async (...args) => { writes.push(args); return {task} };
const document = {
  body: {append() {}}, querySelector: () => ({value: note}),
  createElement: () => ({
    setAttribute() {}, addEventListener(type, callback) {this.close = callback},
    remove() {removed++},
    showModal() {
      shown++; markup = this.innerHTML;
      if (choose === 'switch') taskSelectionVersion++;
      this.returnValue = choose === 'cancel' ? 'cancel' : 'retain';
      this.close();
    }
  })
};
(async () => {
  assert.match(renderDiscussionContent(), /id="retryDiscussion"/);
  task.canRestoreDiscussionRules = true;
  const html = renderDiscussionContent();
  assert.match(html, /id="reviewOriginalRules"/);
  assert.match(html, /id="supplementRuleEvidence"/);
  assert.doesNotMatch(html, /<img>|<error>/);
  await reviewOriginalRules();
  assert.match(markup, /&lt;img&gt;/);
  assert.match(markup, /A\nB/);
  choose = 'switch';
  await reviewOriginalRules();
  choose = 'retain';
  switchOnRead = true;
  await reviewOriginalRules();
  assert.deepEqual([shown, removed, writes.length, updates], [2, 2, 0, 0]);
  switchOnRead = false;
  await reviewOriginalRules();
  assert.deepEqual(writes, [[path, {revision:'a', ruleIds:['R1']}, {retryToken:false}]]);
  assert.equal(updates, 1);
  note = '  ';
  await supplementRuleEvidence();
  assert.equal(writes.length, 1);
  note = '  新依据 ';
  await supplementRuleEvidence();
  assert.deepEqual(writes[1], ['/api/tasks/abc/discussion', {answers:{}, note:'新依据'}]);
  assert.equal(updates, 2);
})().catch(error => {console.error(error); process.exitCode = 1});
"""
        result = subprocess.run(["node", "-"], input=script, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
