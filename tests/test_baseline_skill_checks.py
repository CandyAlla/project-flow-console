from __future__ import annotations

import copy
import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import baseline_skill_checks as baseline
import blocker_recovery


SCANNER_FIXTURE = '''import argparse
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('--project-root');p.add_argument('--strict',action='store_true');a=p.parse_args()
root=Path(a.project_root); shared=root/'Doc/Skills'; findings=[]
names=sorted(d.name for d in shared.iterdir() if d.is_dir() and (d/'SKILL.md').is_file())
for name in names:
 if 'BROKEN' in (shared/name/'SKILL.md').read_text(): findings.append(('ERROR','frontmatter',name+': invalid'))
for tool,folder in [('codex','.agents/skills'),('claude','.claude/skills'),('cursor','.cursor/skills')]:
 for name in names:
  path=root/folder/name
  if not path.exists() and not path.is_symlink(): findings.append(('WARN',tool,name+': not linked'))
  elif not path.is_symlink(): findings.append(('WARN',tool,name+': path is not a symlink'))
  elif path.resolve() != (shared/name).resolve(): findings.append(('WARN',tool,name+': points to '+str(path.resolve())))
  else: findings.append(('OK',tool,name+': linked to shared source'))
for path in sorted(shared.rglob('*')):
 if path.name=='__pycache__': findings.append(('WARN','generated','Cache directory: '+str(path.relative_to(shared))))
 elif path.suffix=='.pyc' or path.name=='.DS_Store': findings.append(('WARN','generated','Generated file: '+str(path.relative_to(shared))))
for level,area,message in sorted(findings,key=lambda item: ({'ERROR':0,'WARN':1,'OK':2}[item[0]],item[1],item[2])): print('['+level+'] '+area+': '+message)
counts={level:sum(v[0]==level for v in findings) for level in ['ERROR','WARN','OK']}
print('Summary: errors='+str(counts['ERROR'])+' warnings='+str(counts['WARN'])+' ok='+str(counts['OK']))
raise SystemExit(1 if counts['ERROR'] or a.strict and counts['WARN'] else 0)
'''


def seed_skill_inputs(root: Path) -> str:
    """Independent scanner fixture; callers explicitly trust its hash in tests."""
    def write(path, content):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    write(baseline.SCANNER, SCANNER_FIXTURE)
    write("Doc/Skills/README.md", "Skill metadata fixture\n")
    for name in ("feature-helper", "skill-health-check"):
        write(f"Doc/Skills/{name}/SKILL.md", f"name: {name}\n")
        write(f"Doc/Skills/{name}/agents/openai.yaml", "name: fixture\n")
        for tool in (".agents", ".claude"):
            link = root / tool / "skills" / name
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to("../../Doc/Skills/" + name)
    write("Doc/Skills/feature-helper/scripts/tool.py", "print('old')\n")
    write("Doc/Skills/feature-helper/scripts/__pycache__/tool.pyc", "tracked historical cache")
    write(".cursor/skills/feature-helper/SKILL.md", "legacy copy\n")
    return hashlib.sha256(SCANNER_FIXTURE.encode()).hexdigest()


class BaselineSkillChecksTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="pfc-skill-test-")
        self.root = Path(self.temp.name).resolve()
        trusted = seed_skill_inputs(self.root)
        self.trust = mock.patch.object(baseline, "TRUSTED_SCANNER_SHA256", {trusted})
        self.trust.start()
        self.code = "Assets/feature.cs"
        self.write(self.code, "class Old {}")
        for args in (("init", "-q"), ("config", "user.name", "Fixture"),
                     ("config", "user.email", "fixture@example.invalid"), ("add", "."), ("commit", "-qm", "baseline")):
            self.git(*args)
        self.write(self.code, "class Feature {}")
        self.check = {"check_id": "skill.health", "check": "Skill health", "scope": "project skills",
                      "status": "failed", "command": f"python3 -B {baseline.SCANNER} --project-root . --strict",
                      "evidence": "strict exit1 warnings", "result": "unchanged warnings"}
        self.result = {"verification": [self.check], "changed_files": [self.code]}
        self.task = {"title": "Ad feature", "worktree": {"path": str(self.root)},
                     "plan": {"approved": True, "markdown": "# Plan\n## 12. 实施核对\n技能治理不构成继续本任务的硬门禁，另行维护。\n",
                              "result": {"delivery_kind": "implementation", "scope": ["Implement ad feature"], "acceptance": ["Verify ads"]}},
                     "execution": {"taskChangedFiles": [self.code], "taskChangedFileFingerprints": {self.code: self.fingerprint(self.code)}}}
        self.context = {"worktree": str(self.root), "head": self.git("rev-parse", "HEAD").strip(),
                        "code_digest": "current-code", "plan_digest": "approved-plan", "attachment_digest": "none"}

    def tearDown(self):
        self.trust.stop()
        self.temp.cleanup()

    def write(self, path, content):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True, stderr=subprocess.DEVNULL)

    def fingerprint(self, path):
        target = self.root / path
        return hashlib.sha256(str(target.lstat().st_mode).encode("ascii") + target.read_bytes()).hexdigest()

    def classify(self):
        return baseline.classify(self.task, self.result, self.context)

    def test_actual_current_head_comparison_preserves_failure(self):
        original = copy.deepcopy((self.task, self.result, self.context))
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(assessment["kind"], baseline.KIND)
        self.assertEqual(len(assessment["warnings"]), 4)
        self.assertTrue(baseline.matches(self.check, assessment, self.context))
        self.assertEqual((self.task, self.result, self.context), original)
        self.assertEqual(self.check["status"], "failed")

    def test_feature_owned_script_content_not_read_by_checker_does_not_create_warning(self):
        path = "Doc/Skills/feature-helper/scripts/tool.py"
        self.write(path, "print('new enrollment scanner')\n")
        self.task["execution"]["taskChangedFiles"].append(path)
        self.task["execution"]["taskChangedFileFingerprints"][path] = self.fingerprint(path)
        self.result["changed_files"].append(path)
        self.assertIsNotNone(self.classify())

    def test_typed_request_repeats_actual_current_and_head_scans(self):
        self.check.update(command='', spec={"type": "skill_health", "args": {}})
        original = copy.deepcopy(self.check)
        with mock.patch.object(baseline, '_scan', wraps=baseline._scan) as scan:
            assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(scan.call_count, 2)
        self.assertTrue(baseline.matches(self.check, assessment, self.context))
        self.assertEqual(assessment['checks'][0]['spec'], {"type": "skill_health", "args": {"strict": True}})
        self.assertEqual(self.check, original)

    def test_identical_skill_inputs_reuse_scan_but_new_generated_input_blocks(self):
        with mock.patch.object(baseline, '_scan', wraps=baseline._scan) as scan:
            first = self.classify()
            self.assertIsNotNone(first)
            self.assertEqual(self.classify(), first)
            self.assertEqual(scan.call_count, 2)
            self.write('Doc/Skills/feature-helper/scripts/__pycache__/new.pyc', 'new cache')
            self.assertIsNone(self.classify())

    def test_invalid_spec_and_contradictory_business_command_cannot_trigger_scanner(self):
        command = self.check['command']
        for spec in (None, {"type": "unknown", "args": {}}, {"type": "skill_health", "args": {"strict": False}},
                     {"type": "maintenance_log_scan", "args": {}}):
            with self.subTest(spec=spec):
                self.check.update(command=command, spec=spec)
                with mock.patch.object(baseline, '_scan') as scan:
                    self.assertIsNone(self.classify())
                    scan.assert_not_called()
        self.check.update(command='dotnet build', spec={"type": "skill_health", "args": {}})
        with mock.patch.object(baseline, '_scan') as scan:
            self.assertIsNone(self.classify())
            scan.assert_not_called()

    def test_typed_request_still_requires_unchanged_input_manifest(self):
        self.check.update(command='', spec={"type": "skill_health", "args": {}})
        self.write('Doc/Skills/feature-helper/scripts/__pycache__/new.pyc', 'new cache')
        self.assertIsNone(self.classify())

    def test_health_input_and_generated_file_changes_fail_closed(self):
        for path in ("Doc/Skills/feature-helper/SKILL.md", "Doc/Skills/README.md",
                     "Doc/Skills/feature-helper/agents/openai.yaml", ".cursor/skills/feature-helper/SKILL.md",
                     "Doc/Skills/feature-helper/scripts/__pycache__/tool.pyc"):
            with self.subTest(path=path):
                original = (self.root / path).read_text()
                self.write(path, original + " changed")
                self.assertIsNone(self.classify())
                self.write(path, original)

    def test_new_untracked_generated_file_is_not_historical_evidence(self):
        self.write("Doc/Skills/feature-helper/scripts/__pycache__/new.pyc", "new cache")
        self.assertIsNone(self.classify())

    def test_missing_or_changed_tool_link_is_not_excluded(self):
        path = self.root / ".agents/skills/feature-helper"
        path.unlink()
        self.assertIsNone(self.classify())
        path.symlink_to("../../Doc/Skills/skill-health-check")
        self.assertIsNone(self.classify())

    def test_task_owned_or_round_or_mixed_warning_paths_remain_blocking(self):
        path = ".cursor/skills/feature-helper"
        for field in ("taskChangedFiles", "taskMixedChangedFiles", "roundChangedFiles"):
            task = copy.deepcopy(self.task)
            task["execution"].setdefault(field, []).append(path)
            self.assertIsNone(baseline.classify(task, self.result, self.context))
        self.assertIsNone(baseline.classify(self.task, self.result, self.context, [path]))
        self.result["changed_files"].append(path + "/SKILL.md")
        self.assertIsNone(self.classify())

    def test_unknown_or_changed_checker_is_not_executed(self):
        with mock.patch.object(baseline, "TRUSTED_SCANNER_SHA256", set()), mock.patch.object(baseline, "_scan") as scan:
            self.assertIsNone(self.classify())
            scan.assert_not_called()
        self.write(baseline.SCANNER, SCANNER_FIXTURE + "\nprint('modified')\n")
        with mock.patch.object(baseline, "_scan") as scan:
            self.assertIsNone(self.classify())
            scan.assert_not_called()

    def test_unrecognized_commands_cannot_trigger_scanner(self):
        original = self.check["command"]
        for command in (original + "; touch /tmp/no", original + " && echo no", original + " --unknown",
                        original.replace("--strict", ""), original.replace("--project-root .", "--project-root /tmp"),
                        "python3 -c 'print(1)'", "env " + original, original + "\necho no"):
            with self.subTest(command=command):
                self.check["command"] = command
                with mock.patch.object(baseline, "_scan") as scan:
                    self.assertIsNone(self.classify())
                    scan.assert_not_called()

    def test_explicit_plan_exclusion_is_required_not_inferred(self):
        self.task["plan"]["markdown"] = "# Plan\n## 风险\n技能健康检查已有警告。\n"
        self.assertTrue(baseline.scope_requires_global_skills(self.task))
        self.assertIsNone(self.classify())

    def test_exact_user_warning_scope_decision_binds_the_run_without_overriding_plan_requirements(self):
        original = self.classify()
        self.task["id"] = "skill-test"
        self.task["plan"]["markdown"] = "# Plan\n## 验收\n运行严格技能检查并保留实际结果。"
        self.task["execution"]["result"] = self.result
        self.assertIsNone(self.classify())
        selection = {"id": "scope_check", "revision": "revision", "label": "核对适用范围", "note": "接受本次核对的告警。"}
        event = blocker_recovery.record_user_input(self.task, source="execution", note=selection["note"],
            context={"worktree": str(self.root), "head": self.context["head"]},
            answers={"recovery_choice": selection["label"]}, created_at="2026-11-25T00:00:00+08:00")
        decision = {"task_id": self.task["id"], "user_input_id": event["id"],
                    "head": self.context["head"],
                    "plan_sha256": baseline.approved_plan.context(self.task)["sha256"],
                    "rule_digest": baseline.task_rules.current_digest(self.task), "check_id": self.check["check_id"],
                    "scope": self.check["scope"], "count": len(original["warnings"]),
                    "warnings_sha256": baseline.logs._signature(sorted(original["warnings"]))}
        selection["skillWarningDecision"] = decision
        self.task["execution"]["lastRecoveryChoice"] = selection
        self.assertIsNone(self.classify())  # A note or recovery audit alone is not a user decision.
        selected = {**selection, "userInput": copy.deepcopy(event)}
        self.task["execution"]["skillWarningScopeChoice"] = selected
        assessment = self.classify()
        self.assertEqual(assessment["user_scope_decision"], decision)
        self.assertTrue(baseline.current_task_matches(self.task, assessment))
        self.assertEqual(self.check["status"], "failed")
        for field, value in (("user_input_id", "other"), ("plan_sha256", "different"), ("rule_digest", "new"),
                             ("scope", "different"), ("task_id", "other"), ("count", 400), ("warnings_sha256", "0" * 64)):
            with self.subTest(field=field), mock.patch.dict(decision, {field: value}):
                self.assertIsNone(self.classify())
        with mock.patch.dict(selected, userInput={}):
            self.assertIsNone(self.classify())
            self.assertFalse(baseline.current_task_matches(self.task, assessment))
        with mock.patch.dict(self.task["plan"]["result"], acceptance=["技能严格检查必须通过，不得保留警告。"]):
            self.assertIsNone(self.classify())
        self.task["execution"]["lastRecoveryChoice"] = {"id": "verify"}
        self.assertIsNone(blocker_recovery.record_user_input(self.task, source="execution"))
        for index in range(45):
            blocker_recovery.record_user_input(self.task, source="execution", note=f"核实第 {index} 关的正常概率。")
        self.assertNotIn(event["id"], [r["id"] for r in self.task["userInputHistory"]])
        self.assertTrue(baseline.current_task_matches(self.task, assessment))
        self.assertIsNotNone(self.classify())
        disputed = copy.deepcopy(self.task)
        blocker_recovery.record_user_input(disputed, source="discussion", note="这组 Skill 告警与基线不一致，附上复查材料。")
        self.assertFalse(baseline.current_task_matches(disputed, assessment))
        blocker_recovery.record_user_input(self.task, source="execution", note="暂不接受这批历史告警，请先治理。",
                                           created_at="2026-11-26T00:00:00+08:00")
        self.assertIsNone(self.classify())
        self.assertFalse(baseline.current_task_matches(self.task, assessment))

    def test_actual_plan_and_latest_scope_override_old_exclusion(self):
        path = self.root / "Plan.md"
        path.write_text(self.task["plan"]["markdown"] + "\n## 验收\n必须完成技能治理，strict必须通过。\n")
        self.task["plan"]["finalPath"] = str(path)
        self.assertTrue(baseline.scope_requires_global_skills(self.task))
        path.unlink()
        self.assertTrue(baseline.scope_requires_global_skills(self.task))
        self.task["plan"].pop("finalPath")
        self.task["userInputHistory"] = [{"role": "user", "note": "把技能治理纳入当前任务，修复全部Cursor链接"}]
        self.assertTrue(baseline.scope_requires_global_skills(self.task))
        self.task["userInputHistory"] = [{"role": "user", "note": "按推荐修改"}]
        self.assertFalse(baseline.scope_requires_global_skills(self.task))

    def test_mixed_directive_strict_requirement_takes_precedence(self):
        statement = "技能治理不阻塞当前业务，但严格检查必须通过"
        self.task["plan"]["result"]["acceptance"] = [statement]
        self.assertTrue(baseline.scope_requires_global_skills(self.task))
        self.task["plan"]["result"]["acceptance"] = []
        self.task["userInputHistory"] = [{"role": "user", "note": statement}]
        self.assertTrue(baseline.scope_requires_global_skills(self.task))

    def test_observed_error_warning_counts_are_not_zero_warning_requirements(self):
        for summary in ("errors0/warnings19/ok61", "errors=0 / warnings=19 / ok=61",
                        "errors=0 warnings=19 ok=61", "errors 0 warnings 19 ok 61",
                        "errors=20 warnings=19 ok=61", "errors=0 warnings=0 ok=61"):
            with self.subTest(summary=summary):
                line = "skill_health_strict 实际 exit1，" + summary + "；原失败记录保留。"
                self.task["plan"]["result"]["acceptance"] = [line]
                self.task["userInputHistory"] = [{"role": "user", "note": line}]
                self.assertIsNone(baseline._STRICT.search(line))
                self.assertFalse(baseline.scope_requires_global_skills(self.task))
        self.assertIsNotNone(self.classify())
        self.assertEqual(self.check["status"], "failed")

    def test_current_plan_underscored_health_check_and_explicit_exclusion_are_recognized(self):
        path = self.root / "Plan.md"
        path.write_text(
            "# Plan\n## 14. 检查后恢复验收\n"
            "- 三项旧失败均未关闭：`skill_health_strict` exit1，errors0/warnings19/ok61；原 failed 保留。\n"
            "## 15. 定向修复与后续失败\n"
            "- `skill_health_strict`本轮实际exit1，errors=0/warnings=19/ok=61；"
            "原基线治理事项仍保留，阻塞不适用结论不变。\n", encoding="utf-8")
        self.task["plan"]["finalPath"] = str(path)
        self.task["plan"]["markdown"] = "# Stale copy without exclusions\n"
        self.assertFalse(baseline.scope_requires_global_skills(self.task))
        self.assertIsNotNone(self.classify())
        self.assertEqual(self.check["status"], "failed")

    def test_observed_counts_alone_never_authorize_exclusion(self):
        self.task["plan"]["markdown"] = (
            "# Plan\n## 验收\nskill_health_strict exit1，errors0/warnings19/ok61；原失败保留。\n")
        self.assertTrue(baseline.scope_requires_global_skills(self.task))
        self.assertIsNone(self.classify())

    def test_true_zero_warning_or_strict_pass_requirements_still_block(self):
        statements = (
            "技能健康验收必须零警告。", "Skill health 验收要求 0 warnings。",
            "技能健康必须0警告。", "skill_health_strict 必须通过，全库治理纳入本任务。",
            "技能治理不阻塞业务，但 strict 必须通过；当前 errors0/warnings19/ok61。",
            "全库技能健康检查必须通过。",
            "技能健康检查必须达到 warnings=0 才能验收。",
            "必须将技能健康 warnings 降到 0 后继续。",
            "Skill health 检查要求警告数为0。",
        )
        for statement in statements:
            with self.subTest(statement=statement):
                self.task["plan"]["result"]["acceptance"] = [statement]
                self.assertTrue(baseline.scope_requires_global_skills(self.task))
                self.assertIsNone(self.classify())
                self.task["plan"]["result"]["acceptance"] = []
                self.task["userInputHistory"] = [{"role": "user", "note": statement}]
                self.assertTrue(baseline.scope_requires_global_skills(self.task))
                self.assertIsNone(self.classify())
                self.task.pop("userInputHistory")

    def test_observed_pass_or_unrelated_pass_requirement_does_not_expand_skill_scope(self):
        for statement in ("技能健康检查已通过。", "skill_health_strict 检查已通过。",
                          "严格Skill 已通过，0警告。", "技能健康检查已有结果。业务检查必须通过。"):
            with self.subTest(statement=statement):
                self.task["plan"]["result"]["acceptance"] = [statement]
                self.task["userInputHistory"] = [{"role": "user", "note": statement}]
                self.assertFalse(baseline.scope_requires_global_skills(self.task))
                self.assertIsNotNone(self.classify())

    def test_unconfirmed_denied_or_historical_exclusion_is_not_scope_authority(self):
        for statement in (
            "skill_health_strict 是否阻塞不适用？",
            "skill_health_strict 阻塞不适用？",
            "skill_health_strict 不能认定阻塞不适用。",
            "不要把skill_health_strict判为阻塞不适用。",
            "skill_health_strict 阻塞不适用尚未确认。",
            "skill_health_strict 阻塞不适用结论待核实。",
            "> skill_health_strict 阻塞不适用。",
            "## 历史记录\nskill_health_strict 阻塞不适用。",
            "```text\nskill_health_strict 阻塞不适用。\n```",
        ):
            with self.subTest(statement=statement):
                self.task["plan"]["markdown"] = "# Plan\n## 当前核实\n" + statement
                self.assertTrue(baseline.scope_requires_global_skills(self.task))
                self.assertIsNone(self.classify())

    def test_ignored_generated_input_changes_invalidate_without_rescan(self):
        assessment = self.classify()
        self.assertTrue(baseline.current_inputs_match(assessment, self.root))
        self.write("Doc/Skills/feature-helper/scripts/__pycache__/new.pyc", "new ignored cache")
        with mock.patch.object(baseline, "_scan") as scan:
            self.assertFalse(baseline.current_inputs_match(assessment, self.root))
            scan.assert_not_called()

    def test_historical_or_quoted_plan_exclusion_does_not_authorize_exemption(self):
        for source in ("## 历史记录\n技能治理不构成门禁。", "> 技能治理不构成门禁。",
                       "```text\n技能治理不构成门禁。\n```", "    技能治理不构成门禁。",
                       "## 当前验收\n旧结论：技能治理不构成门禁。"):
            self.task["plan"]["markdown"] = source
            self.assertTrue(baseline.scope_requires_global_skills(self.task))

    def test_real_error_or_unknown_warning_is_never_excluded_even_in_head(self):
        for path, content in (("Doc/Skills/feature-helper/SKILL.md", "BROKEN"),
                              ("Doc/Skills/.DS_Store", "unrecognized generated file")):
            with self.subTest(path=path):
                self.write(path, content)
                self.git("add", path)
                self.git("commit", "-qm", "bad baseline")
                self.context["head"] = self.git("rev-parse", "HEAD").strip()
                self.assertIsNone(self.classify())

    def test_no_delivery_or_stale_delivery_is_not_ready(self):
        self.task["execution"]["taskChangedFileFingerprints"][self.code] = "stale"
        self.assertIsNone(self.classify())

    def test_context_and_check_drift_invalidate_assessment(self):
        assessment = self.classify()
        for key in baseline.logs.BASIS_KEYS:
            self.assertFalse(baseline.matches(self.check, assessment, {**self.context, key: "changed"}))
        for key in ("check_id", "scope", "command", "evidence", "status"):
            self.assertFalse(baseline.matches({**self.check, key: "changed"}, assessment, self.context))

    def test_change_during_scan_prevents_adoption(self):
        original = baseline._scan
        calls = 0
        def scan(*args):
            nonlocal calls
            result = original(*args)
            calls += 1
            if calls == 2:
                self.write("Doc/Skills/feature-helper/scripts/__pycache__/tool.pyc", "raced edit")
            return result
        with mock.patch.object(baseline, "_scan", side_effect=scan):
            self.assertIsNone(self.classify())


if __name__ == "__main__":
    unittest.main()
