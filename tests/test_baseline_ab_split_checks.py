from __future__ import annotations

import copy
import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import baseline_ab_split_checks as baseline
import task_rules


SCANNER = '''import re
LEXER = re.compile('.')
def tokens(source):
    return []
def close_brace(ts, start):
    return 0
def declarations(source):
    if source.startswith('known'):
        raise AssertionError(%r)
    if source.startswith('unknown'):
        raise ValueError('different parser problem')
    return (), []
def collect(sources, symbols=None):
    result = Counter()
    for source in sources.values():
        _, items = declarations(source)
        result.update(items)
    return result
''' % baseline.KNOWN_TOKENS


class BaselineAbSplitChecksTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="pfc-ab-split-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        inputs = {path: (SCANNER if path == baseline.SCANNER else "# dependency is never imported\n")
                  for path in baseline.TRUSTED_INPUTS}
        self.pins = {path: hashlib.sha256(source.encode()).hexdigest() for path, source in inputs.items()}
        patcher = mock.patch.object(baseline, "TRUSTED_INPUTS", self.pins)
        patcher.start()
        self.addCleanup(patcher.stop)
        for path, source in inputs.items():
            self.write(path, source)
        self.write(baseline.MAIN, "normal lifecycle")
        self.write(baseline.FAILURE_SOURCE, "known parser limitation")
        for args in (("init", "-q"), ("config", "user.name", "Fixture"), ("config", "user.email", "fixture@example.invalid"),
                     ("add", "."), ("commit", "-qm", "baseline")):
            self.git(*args)
        self.task = {
            "id": "nomh-fixture", "title": "iOS 激励实验准入", "worktree": {"path": str(self.root)},
            "plan": {"approved": True, "result": {"delivery_kind": "implementation", "scope": ["新增 NOMH 首装分组与准入"]},
                     "markdown": "# Plan\n## 范围\n新增 NOMH 实验。\n"},
            "execution": {"taskChangedFiles": [], "taskMixedChangedFiles": []},
        }
        self.rules = [{"id": "NOMH-AUDIENCE", "statement": "iOS 真正首装参与 NOMH 实验", "applies_to": ["NOMH"],
                       "excludes": [], "expected_behavior": "首装 50/50", "source": "fixture requirement"}]
        self.bindings = [{"check_id": "CHK-NOMH-AB", "scope": "NOMH actual experiment", "required": True,
                          "phase": "implementation", "rule_ids": ["NOMH-AUDIENCE"], "pass_criteria": "all NOMH assertions"}]
        self.bind_contract()
        self.check = {"check_id": baseline.CHECK_ID, "scope": baseline.SCOPE,
                      "command": "python3 -B " + baseline.SCANNER, "status": "failed", "result": "original failure"}
        self.business_check = {"check_id": "CHK-NOMH-AB", "scope": "NOMH actual experiment", "status": "failed",
                               "command": "python3 Tools/verify_nomh.py", "result": "real unresolved business defect"}
        self.result = {"verification": [self.check, self.business_check], "changed_files": []}
        self.context = {"worktree": str(self.root), "head": self.git("rev-parse", "HEAD").strip(),
                        "code_digest": "fixture-code", "plan_digest": "fixture-plan", "attachment_digest": ""}

    def write(self, path, content):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, stderr=subprocess.PIPE, text=True)

    def bind_contract(self):
        self.task.pop("ruleContract", None)
        task_rules.update_from_discussion(self.task, {"rule_contract": {"rules": self.rules, "checks": self.bindings}}, "fixture-time")
        task_rules.confirm(self.task, "fixture-time")
        self.task["plan"]["ruleContractDigest"] = task_rules.current_digest(self.task)

    def classify(self):
        return baseline.classify(self.task, self.result, self.context)

    def test_same_known_failure_is_notice_evidence_without_mutating_any_check(self):
        original = copy.deepcopy(self.result)
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(assessment["observations"]["head"], assessment["observations"]["current"])
        self.assertTrue(baseline.matches(self.check, assessment, self.context))
        self.assertFalse(baseline.matches(self.business_check, assessment, self.context))
        self.assertTrue(baseline.current_inputs_match(assessment, self.root))
        self.assertEqual(self.result, original)
        self.assertEqual(self.business_check["status"], "failed")

    def test_changed_or_untrusted_checker_and_dependencies_cannot_be_observed(self):
        for path in self.pins:
            with self.subTest(path=path):
                old = (self.root / path).read_bytes()
                self.write(path, "raise RuntimeError('must not execute')")
                with mock.patch.object(baseline, "_observe") as observe:
                    self.assertIsNone(self.classify())
                    observe.assert_not_called()
                (self.root / path).write_bytes(old)
        with mock.patch.object(baseline, "TRUSTED_INPUTS", {**self.pins, baseline.SCANNER: "unreviewed"}):
            self.assertIsNone(self.classify())

    def test_required_exact_binding_and_ab_split_scope_close_the_exemption(self):
        self.bindings.append({**self.bindings[0], "check_id": baseline.CHECK_ID, "scope": baseline.SCOPE})
        self.bind_contract()
        self.assertIsNone(self.classify())
        self.bindings.pop()
        self.bind_contract()
        for field, value in (("scope", ["AB 零行为变化拆分"]), ("acceptance", ["完成 AB 拆分检查"])):
            with self.subTest(field=field):
                self.task["plan"]["result"][field] = value
                self.assertTrue(baseline.scope_requires_ab_split(self.task))
                self.task["plan"]["result"].pop(field)

    def test_audited_dependency_versions_are_exact_and_never_imported(self):
        path = "Doc/Skills/pawdoku-abtest-audit/scripts/validate_inventory.py"
        old_hash = self.pins[path]
        source = "raise RuntimeError('dependency must never execute')\n"
        self.write(path, source)
        new_hash = hashlib.sha256(source.encode()).hexdigest()
        self.git("add", path)
        self.git("commit", "-qm", "audited dependency update")
        self.context["head"] = self.git("rev-parse", "HEAD").strip()
        with mock.patch.object(baseline, "_observe") as observe:
            self.assertIsNone(self.classify())
            observe.assert_not_called()
        with mock.patch.dict(self.pins, {path: (old_hash, new_hash)}):
            assessment = self.classify()
            self.assertIsNotNone(assessment)
            self.assertTrue(baseline.current_inputs_match(assessment, self.root))
        # Removing an audited version also expires its previous observation.
        self.assertFalse(baseline.current_inputs_match(assessment, self.root))
        self.assertEqual(self.check["status"], "failed")

    def test_missing_or_stale_approval_and_unreadable_plan_fail_closed(self):
        self.task["plan"]["approved"] = False
        self.assertIsNone(self.classify())
        self.task["plan"]["approved"] = True
        self.task["plan"]["ruleContractDigest"] = "stale"
        self.assertIsNone(self.classify())
        self.bind_contract()
        self.task["plan"]["finalPath"] = str(self.root / "missing.md")
        self.assertTrue(baseline.scope_requires_ab_split(self.task))

    def test_command_and_identity_are_exact_and_shell_text_is_never_run(self):
        for update in ({"command": self.check["command"] + " ; touch marker"},
                       {"command": self.check["command"] + " --baseline HEAD"},
                       {"check_id": "other-check"}, {"scope": "NOMH actual experiment"}, {"spec": {}}, {"status": "passed"}):
            with self.subTest(update=update):
                self.result["verification"] = [{**self.check, **update}]
                with mock.patch.object(baseline, "_observe") as observe:
                    self.assertIsNone(self.classify())
                    observe.assert_not_called()
        self.assertFalse((self.root / "marker").exists())

    def test_new_unknown_current_failure_is_blocking(self):
        self.write(baseline.MAIN, "unknown current parse failure")
        self.assertIsNone(self.classify())

    def test_different_failure_in_head_is_blocking_even_when_current_is_known(self):
        self.write(baseline.MAIN, "unknown HEAD parse failure")
        self.git("add", baseline.MAIN)
        self.git("commit", "-qm", "unknown baseline")
        self.context["head"] = self.git("rev-parse", "HEAD").strip()
        self.write(baseline.MAIN, "normal current lifecycle")
        self.assertIsNone(self.classify())

    def test_changed_or_task_owned_failure_source_is_blocking(self):
        self.task["execution"]["taskChangedFiles"] = [baseline.FAILURE_SOURCE]
        self.assertIsNone(self.classify())
        self.task["execution"]["taskChangedFiles"] = []
        self.write(baseline.FAILURE_SOURCE, "known same failure but modified source")
        self.assertIsNone(self.classify())

    def test_scope_and_check_inputs_cannot_reuse_stale_assessment(self):
        assessment = self.classify()
        self.assertFalse(baseline.matches({**self.check, "result": "changed"}, assessment, self.context))
        self.assertFalse(baseline.matches(self.check, assessment, {**self.context, "plan_digest": "changed"}))
        self.write(baseline.AB_DIRECTORY + "/ABTestMgr.Pawdoku.Nomh.cs", "new source")
        self.assertFalse(baseline.current_inputs_match(assessment, self.root))
        self.task["plan"]["markdown"] += "必须修复 Tools/verify_abtest_partial_split.py 并通过。\n"
        self.assertTrue(baseline.scope_requires_ab_split(self.task))

    def test_changes_during_observation_and_observer_failure_close_the_exemption(self):
        observe = baseline._observe

        def edit_during_observation(*args):
            result = observe(*args)
            self.write(baseline.MAIN, "modified during observation")
            return result

        with mock.patch.object(baseline, "_observe", side_effect=edit_during_observation):
            self.assertIsNone(self.classify())
        with mock.patch.object(baseline, "_observe", side_effect=subprocess.TimeoutExpired("fixed collector", 30)):
            self.assertIsNone(self.classify())

    def test_linked_input_is_not_followed(self):
        target = self.root / baseline.MAIN
        target.unlink()
        target.symlink_to(self.root / baseline.FAILURE_SOURCE)
        self.assertIsNone(self.classify())


if __name__ == "__main__":
    unittest.main()
