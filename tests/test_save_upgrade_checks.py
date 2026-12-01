"""Independent repository fixtures for diagnostic-to-manual routing only."""
from __future__ import annotations

import copy
import hashlib
import itertools
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import check_results
import save_upgrade_checks as upgrade
import task_rules


# The fixture really reads source and runs in a child interpreter. Tests trust
# only this fixture's hash; production accepts only the reviewed real scanner.
SCANNER_FIXTURE = '''import argparse,json,subprocess
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('--repo-root');p.add_argument('--base');p.add_argument('--head');p.add_argument('--json',action='store_true');a=p.parse_args()
root=Path(a.repo_root);settings=json.loads((root/'fixture.json').read_text());source=(root/'Assets/State.cs').read_text()
settings.update(settings.get('by_base',{}).get(a.base,{}))
settings.update(settings.get('by_range',{}).get(a.base+('..'+a.head if a.head else ''),{}))
if a.head: source=subprocess.check_output(['git','show',a.head+':Assets/State.cs'],cwd=root,text=True)
baseline=subprocess.check_output(['git','show',a.base+':Assets/State.cs'],cwd=root,text=True)
findings=[{'path':'Assets/State.cs','rules':['CONTRACT']}] if 'PlayerPrefs' in source and 'PlayerPrefs' not in baseline else []
report={'status':'MANUAL_UPGRADE_REQUIRED' if findings else 'NO_KNOWN_RULE_MATCH','severity':'RED' if findings else None,
'required_artifacts':{'detailed_test_cases':'Detailed cases','multi_version_upgrade_review':'Multi-version review','manual_upgrade_evidence':'Actual candidate upgrade evidence'} if findings else {},
'repo':str(root),'base':a.base,'head':a.head,'scope':'commits_only' if a.head else 'base_to_worktree_including_untracked','changed_files':1,'findings':findings,'limit':'Risk discovery only, never acceptance'}
report.update(settings.get('report',{}))
if settings.get('mutate'): (root/'Assets/State.cs').write_text(source+'\\n// changed while scanning')
if settings.get('stderr'):
 import sys
 print('scan error',file=sys.stderr)
print(settings['raw'] if 'raw' in settings else json.dumps(report))
raise SystemExit(settings.get('exit',2 if findings else 0))
'''


class SaveUpgradeChecksTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="pfc-save-routing-test-")
        self.root = Path(self.temp.name).resolve()
        self.write(upgrade.SCANNER, SCANNER_FIXTURE)
        self.write("Assets/State.cs", "class State {}")
        self.settings({})
        for args in (("init", "-q"), ("config", "user.name", "Fixture"),
                     ("config", "user.email", "fixture@example.invalid"), ("add", "."),
                     ("commit", "-qm", "baseline")):
            self.git(*args)
        self.head = self.git("rev-parse", "HEAD").strip()
        self.write("Assets/State.cs", "class State { void Save() { PlayerPrefs.SetInt(); } }")
        self.trust = mock.patch.object(upgrade, "TRUSTED_SCANNER_SHA256",
                                       {hashlib.sha256(SCANNER_FIXTURE.encode()).hexdigest()})
        self.trust.start()
        self.check = {"check_id": "SAVE-RISK", "scope": "基线至当前工作区，包括未跟踪文件",
                      "check": "存档风险扫描", "status": "failed",
                      "command": f"python3 -B {upgrade.SCANNER} --base HEAD --json",
                      "evidence": "exit 2; MANUAL_UPGRADE_REQUIRED, RED", "result": "人工升级待验收"}
        self.case = {"case_id": "manual-upgrade", "title": "旧包覆盖升级与存档保持", "required": True,
                     "precondition": "准备真实旧包、候选包及旧档，记录版本和源码身份。",
                     "steps": ["保留数据直接跳版本升级。", "再从中间版本连续升级，退出并冷启动。"],
                     "expected": "原题、盘面和进度保持，旧存档正常恢复。",
                     "failure_signals": ["原题变化、存档丢失或进度回退即失败。"]}
        self.result = {"verification": [self.check], "manual_cases": [self.case],
                       "changed_files": ["Assets/State.cs"],
                       "verification_history": [{"status": "failed", "result": "Original diagnostic"}]}
        self.task = {"id": "save-fixture", "plan": {"approved": True},
                     "worktree": {"path": str(self.root)}, "execution": {"result": self.result},
                     "verification": {"approved": False, "checks": [False]}}
        self.context = {"worktree": str(self.root), "head": self.head, "code_digest": "recorded-source",
                        "plan_digest": "approved-plan", "attachment_digest": "attachments"}

    def tearDown(self):
        self.trust.stop()
        self.temp.cleanup()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True, stderr=subprocess.DEVNULL)

    def write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def settings(self, value):
        self.write("fixture.json", json.dumps(value))

    def classify(self):
        return upgrade.classify(self.task, self.result, self.context)

    def multi_base(self):
        historical = self.head
        self.git("add", "Assets/State.cs")
        self.git("commit", "-qm", "historical save change already in repair base")
        self.head = self.git("rev-parse", "HEAD").strip()
        self.context["head"] = self.head
        self.write("Assets/State.cs", "class State { void Save() { PlayerPrefs.SetInt(); } }\n// local repair")
        self.check["command"] = (f"python3 -B {upgrade.SCANNER} --base {historical} --json\n"
                                 f"python3 -B {upgrade.SCANNER} --base HEAD --json")
        self.check["evidence"] = ("Historical exit 2; MANUAL_UPGRADE_REQUIRED, RED. "
                                  "Repair-only exit 0; NO_KNOWN_RULE_MATCH.")
        return historical

    def multi_head(self):
        historical = self.multi_base()
        lines = self.check["command"].splitlines()
        lines.insert(1, f"python3 -B {upgrade.SCANNER} --base {historical} --head HEAD --json")
        self.check["command"] = "\n".join(lines)
        self.check["evidence"] = ("批准基线扫描exit2/190项，历史扫描exit2/193项，均RED/MANUAL_UPGRADE_REQUIRED；"
                                  "本轮增量扫描exit0/无命中。增量不能清除人工升级义务。")
        return historical

    def test_safe_historical_environment_prefixes_keep_fixed_scan_and_original_failure(self):
        original = self.check["command"]
        prefixes = (
            "PATH=/Applications/Xcode.app/Contents/Developer/usr/bin:$PATH ",
            "GIT_OPTIONAL_LOCKS=0 ",
            "PATH=/Library/Developer/CommandLineTools/usr/bin:$PATH GIT_OPTIONAL_LOCKS=0 ",
            "env PATH=/Applications/Xcode.app/Contents/Developer/usr/bin:/usr/bin:/bin GIT_OPTIONAL_LOCKS=0 ",
        )
        for prefix in prefixes:
            with self.subTest(prefix=prefix):
                self.check["command"] = prefix + original
                before = copy.deepcopy((self.task, self.result))
                with mock.patch.object(upgrade, "_report", wraps=upgrade._report) as report:
                    assessment = self.classify()
                self.assertIsNotNone(assessment)
                report.assert_called_once()
                self.assertEqual(report.call_args.args[1:], (self.root, self.head, None))
                self.assertEqual(assessment["checks"][0]["command"], prefix + original)
                self.assertEqual(assessment["report_exit_codes"], {self.head: 2})
                self.assertTrue(upgrade.current_inputs_match(assessment, self.root))
                self.assertEqual(upgrade.route(self.check, assessment), "verification")
                self.assertEqual((self.task, self.result), before)
                self.assertFalse(self.task["verification"]["approved"])

    def test_environment_adapter_does_not_allow_shell_or_unknown_environment(self):
        original = self.check["command"]
        commands = [
            "PYTHONPATH=/tmp " + original,
            "GIT_OPTIONAL_LOCKS=1 " + original,
            "PATH=relative:/usr/bin " + original,
            "PATH=/usr/bin:$PATH:/bin " + original,
            "PATH=/usr/bin:$(pwd) " + original,
            "PATH=/usr/bin:`pwd` " + original,
            "PATH=/usr/bin PATH=/bin " + original,
            "env -i PATH=/usr/bin " + original,
            "env " + original,
            "PATH=/usr/bin " + original + " > /tmp/save-diagnostic.json",
            "PATH=/usr/bin " + original + " 2>/tmp/save-diagnostic.err",
            "PATH=/usr/bin " + original + " | cat",
            "PATH=/usr/bin " + original + "; true",
            "PATH=/usr/bin " + original + " && true",
        ]
        for command in commands:
            with self.subTest(command=command), mock.patch.object(upgrade, "_report") as report:
                self.check["command"] = command
                self.assertIsNone(self.classify())
                report.assert_not_called()

    def test_explicit_installation_sources_and_recorded_package_pairs_are_upgrade_cases(self):
        variants = (
            {
                "title": "资格、异常存储及覆盖升级",
                "precondition": "双端准备旧安装、旧1102资格、无journal旧残局及问题用户样本。",
                "steps": ["旧安装样本分别连续或跳版本覆盖候选包。",
                          "升级前记录题目与盘面，覆盖后继续一步、重启并核对保存。"],
                "expected": "升级不补入新实验；原题与有效进度保留。",
            },
            {
                "title": "资格与覆盖升级",
                "precondition": "准备1.17.1、1.18.0、1.19.0历史安装与原题截图。",
                "steps": ["执行直接升级和连续升级，禁止清档重装替代。",
                          "记录旧/新包、执行者、组值及原题/进度前后证据。"],
                "expected": "升级缺组保持缺组，原组、原题与进度保持。",
            },
            {
                "title": "旧残局覆盖升级",
                "precondition": "准备可恢复的旧残局和候选包。",
                "steps": ["执行直接升级和连续升级，保留数据并冷启动。"],
                "expected": "原题与进度保持，残局正常恢复。",
            },
            {
                "title": "UG-05/06、EC-10：历史路线与版本链",
                "precondition": "准备有进度历史但无残局的旧档，以及关键格式边界包。",
                "steps": ["保留数据直接跳版本安装候选包，继续旧题、完成并进入下一关。",
                          "另用副本经关键中间版本启动读写，再连续升级候选包。"],
                "expected": "原路线保持，原有进度不清零。",
            },
            {
                "title": "历史包升级后进度保持",
                "precondition": "准备真实旧包及 2.2.0 候选版本。",
                "steps": ["保留数据直接覆盖到 2.2.0。",
                          "用另一副本经中间版本连续覆盖到候选版本。"],
                "expected": "原题与进度保持。",
            },
        )
        original = copy.deepcopy(self.case)
        for variant in variants:
            with self.subTest(title=variant["title"]):
                self.case.clear()
                self.case.update({**original, **variant})
                before = copy.deepcopy((self.task, self.result))
                assessment = self.classify()
                self.assertIsNotNone(assessment)
                self.assertEqual(upgrade.route(self.check, assessment), "verification")
                self.assertEqual((self.task, self.result), before)
                self.assertFalse(self.task["verification"]["approved"])

    def test_distinct_old_package_and_intermediate_routes_only_request_device_verification(self):
        self.case.update(title="多版本直接与连续升级", precondition="双端准备真实历史包、中间包、候选包及基线 A 的副本。")
        old = "先在旧包重新加载，确认基线 A 有效。"
        install = "不卸载覆盖候选，继续原局并逐项核对。"
        indirect = "另从 A 执行经中间包启动保存后再升级的路径。"
        self.case["steps"] = [old, install, indirect]
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(upgrade.route(self.check, assessment), "verification")
        self.assertEqual(self.check["status"], "failed")
        self.assertFalse(self.task["verification"]["approved"])

        for steps in ([old, indirect], [old, install], [install, indirect],
                      [old, "先升级到中间包。", install, indirect], [old, "先清档。", install, indirect],
                      [old, install, "只查看中间包的版本号。"],
                      [old, "跳过不卸载覆盖候选，仅查看该项。", indirect],
                      [old, "仅讨论是否可以不卸载覆盖候选。", indirect],
                      [old, install, "无需另从 A 执行经中间包启动保存后再升级的路径。"]):
            with self.subTest(steps=steps), mock.patch.object(upgrade, "_report") as report:
                self.case["steps"] = steps
                self.assertIsNone(self.classify())
                report.assert_not_called()

    def test_upgrade_case_aliases_still_require_every_necessary_semantic_part(self):
        complete = {
            **self.case,
            "title": "资格与覆盖升级",
            "precondition": "准备1.17.1历史安装与原题截图。",
            "steps": ["执行直接升级和连续升级，保留数据。",
                      "记录旧/新包、执行者及原题/进度前后证据。"],
            "expected": "原题与进度保持。",
        }
        variants = {
            "missing_source": {"precondition": "准备测试设备。",
                               "steps": ["执行直接升级和连续升级至候选包。"]},
            "missing_destination": {"steps": ["执行直接升级和连续升级，记录实际结果。"]},
            "unrecorded_package_pair": {"steps": ["执行直接升级和连续升级。", "参考旧/新包命名示例。"]},
            "negated_package_record": {"steps": ["执行直接升级和连续升级。", "无需记录旧/新包。"]},
            "reinstall_only": {"steps": ["清档并重新安装。", "记录旧/新包及实际结果。"]},
            "missing_direct": {"steps": ["执行连续升级。", "记录旧/新包及实际结果。"]},
            "missing_sequential": {"steps": ["执行直接升级。", "记录旧/新包及实际结果。"]},
            "save_overwrite_only": {"title": "存档恢复",
                                    "steps": ["直接覆盖存档，连续冷启动。", "记录旧/新包及实际结果。"]},
            "missing_preservation": {"expected": "安装后成功启动。"},
            "not_required": {"required": False},
        }
        for title, (name, changes) in itertools.product(("资格与覆盖升级", "历史路线与版本链"), variants.items()):
            with self.subTest(title=title, case=name), mock.patch.object(upgrade, "_report") as report:
                self.case.clear()
                self.case.update({**complete, "title": title, **changes})
                self.assertIsNone(self.classify())
                report.assert_not_called()

    def test_three_commands_keep_current_and_committed_ranges_separate(self):
        historical = self.multi_head()
        before = copy.deepcopy((self.task, self.result, self.context))
        with mock.patch.object(upgrade, "_report", wraps=upgrade._report) as report:
            assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(report.call_count, 3)
        pair = historical + ".." + self.head
        self.assertEqual(assessment["report_exit_codes"], {historical: 2, pair: 2, self.head: 0})
        self.assertEqual(assessment["reports"][historical]["head"], None)
        self.assertEqual(assessment["reports"][historical]["scope"], "base_to_worktree_including_untracked")
        self.assertEqual(assessment["reports"][pair]["head"], self.head)
        self.assertEqual(assessment["reports"][pair]["scope"], "commits_only")
        self.assertEqual(assessment["checks"][1]["head_ref"], "HEAD")
        self.assertEqual(assessment["checks"][1]["head"], self.head)
        self.assertEqual([row["exit_code"] for row in assessment["checks"]], [2, 2, 0])
        self.assertTrue(upgrade.current_inputs_match(assessment, self.root))
        projection = check_results.build(self.task, self.result, self.context, assessments=[assessment])
        self.assertEqual((projection["items"][0]["status"], projection["items"][0]["route"]),
                         ("failed", "verification"))
        self.assertEqual((self.task, self.result, self.context), before)
        self.assertFalse(self.task["verification"]["approved"])

    def test_same_base_with_two_committed_endpoints_never_reuses_another_range(self):
        historical = self.multi_head()
        self.check["command"] = (f"python3 -B {upgrade.SCANNER} --base {historical} --json\n"
                                 f"python3 -B {upgrade.SCANNER} --base {historical} --head {historical} --json\n"
                                 f"python3 -B {upgrade.SCANNER} --base {historical} --head HEAD --json")
        with mock.patch.object(upgrade, "_report", wraps=upgrade._report) as report:
            assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(report.call_count, 3)
        self.assertEqual(assessment["report_exit_codes"],
                         {historical: 2, historical + ".." + historical: 0, historical + ".." + self.head: 2})

    def test_single_red_command_can_quote_clean_supplement_without_losing_manual_gate(self):
        self.check["evidence"] = ("exit 2；RED / MANUAL_UPGRADE_REQUIRED，933路径193发现。"
                                  "另按返修HEAD扫描exit 0仅覆盖本轮，不能抵消此结果。")
        before = copy.deepcopy((self.task, self.result))
        with mock.patch.object(upgrade, "_report", wraps=upgrade._report) as report:
            assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(report.call_count, 1)
        self.assertEqual(assessment["report_exit_codes"], {self.head: 2})
        self.assertEqual(upgrade.route(self.check, assessment), "verification")
        self.assertEqual((self.task, self.result), before)
        self.write("Assets/State.cs", "class State { /* current real scan is clean */ }")
        self.assertIsNone(self.classify())  # Textual RED never substitutes for an actual RED scan.
        for evidence in ("exit 0; MANUAL_UPGRADE_REQUIRED", "exit 2; exit 0; exit 1; MANUAL_UPGRADE_REQUIRED",
                         "exit 2; exit 0; SCAN_ERROR; MANUAL_UPGRADE_REQUIRED"):
            with self.subTest(evidence=evidence), mock.patch.object(upgrade, "_report", wraps=upgrade._report) as report:
                self.check["evidence"] = evidence
                self.assertIsNone(self.classify())
                report.assert_called_once()  # The actual current scan is clean.

    def test_auxiliary_exit_in_narrative_never_replaces_three_actual_scan_results(self):
        historical = self.multi_head()
        self.check["evidence"] = ("本轮分别exit2/190项、exit2/193项、exit0/无命中。"
                                  "首次输出汇总器误对整数changed_files取len而exit1；"
                                  "扫描原输出已保留，修正临时汇总后重跑结果逐字一致，未改扫描器。")
        self.check["result"] = "failed和RED原样保留；不代表兼容通过。多版本Review及人工覆盖升级仍必需。"
        self.result["issues"] = [{"id": "unresolved-upgrade-material", "status": "actionable",
                                  "finding": "多版本材料仍待补齐", "evidence": ["original evidence"]}]
        before = copy.deepcopy((self.task, self.result))
        with mock.patch.object(upgrade, "_report", wraps=upgrade._report) as report:
            assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(report.call_count, 3)
        self.assertEqual([row["exit_code"] for row in assessment["checks"]], [2, 2, 0])
        self.assertEqual(upgrade.route(self.check, assessment), "verification")
        self.assertEqual((self.task, self.result), before)
        self.assertEqual(self.check["status"], "failed")
        self.assertFalse(self.task["verification"]["approved"])
        pair = historical + ".." + self.head
        for error in ({"exit": 1}, {"report": {"status": "SCAN_ERROR"}},
                      {"report": {"scope": "base_to_worktree_including_untracked"}},
                      {"stderr": True}, {"raw": "not JSON"}):
            with self.subTest(error=error):
                self.settings({"by_range": {pair: error}})
                self.assertIsNone(self.classify())

    def test_history_text_is_preserved_but_only_fresh_fixed_diagnostic_is_authority(self):
        for evidence in ("exit 1; SCAN_ERROR", "other helper exit137; scan RED",
                         "exit 0; no previous diagnostic", "exit 2; MANUAL_UPGRADE_REQUIRED"):
            with self.subTest(evidence=evidence):
                self.check["evidence"] = evidence
                before = copy.deepcopy((self.task, self.result))
                assessment = self.classify()
                self.assertIsNotNone(assessment)
                self.assertEqual(assessment["report_exit_codes"], {self.head: 2})
                self.assertEqual((self.task, self.result), before)
        # Claimed RED must not hide a real current error or complete clean scan.
        self.check["evidence"] = "exit 2; RED / MANUAL_UPGRADE_REQUIRED"
        for error in ({"exit": 1}, {"report": {"status": "SCAN_ERROR"}},
                      {"report": {"scope": "commits_only"}}):
            with self.subTest(error=error):
                self.settings(error)
                self.assertIsNone(self.classify())
        self.settings({})
        self.write("Assets/State.cs", "class State { /* actual current scan is clean */ }")
        self.assertIsNone(self.classify())

    def test_committed_supplement_requires_its_own_current_scan_and_actual_red(self):
        self.multi_head()
        valid = self.check["command"]
        historical_only = valid.splitlines()[1]
        self.check["command"] = historical_only
        with mock.patch.object(upgrade, "_report") as report:
            self.assertIsNone(self.classify())
            report.assert_not_called()
        self.check["command"] = valid.replace(valid.splitlines()[0], valid.splitlines()[-1]).replace(
            historical_only, f"python3 -B {upgrade.SCANNER} --base HEAD --head HEAD --json")
        self.assertIsNone(self.classify())
        # An all-clean row cannot borrow RED from another accepted row.
        red = {**self.check, "check_id": "OTHER-RED", "command": valid}
        self.result["verification"].insert(0, red)
        self.assertIsNone(self.classify())

    def test_committed_supplement_rejects_incomplete_or_misbound_reports(self):
        historical = self.multi_head()
        pair = historical + ".." + self.head
        variants = [{"exit": 1}, {"exit": 0}, {"stderr": True}, {"raw": "not JSON"},
                    {"report": {"head": None}}, {"report": {"head": historical}},
                    {"report": {"scope": "base_to_worktree_including_untracked"}},
                    {"report": {"repo": "/elsewhere"}}, {"report": {"base": self.head}},
                    {"report": {"status": "SCAN_ERROR"}}, {"report": {"findings": []}},
                    {"report": {"required_artifacts": {}}}]
        for settings in variants:
            with self.subTest(settings=settings):
                self.settings({"by_range": {pair: settings}})
                self.assertIsNone(self.classify())

    def test_head_argument_cannot_expand_the_fixed_command_allowlist(self):
        historical = self.multi_head()
        current = self.check["command"].splitlines()[0]
        invalid = ["--head", "--head --json", "--head HEAD --head HEAD", "--head HEAD~1",
                   "--head HEAD^", "--head HEAD:path", "--head HEAD@{1}", "--head ../other",
                   "--head --help", "--head $(touch_PWNED)", "--head HEAD; touch PWNED",
                   "--head HEAD > output.json"]
        for args in invalid:
            with self.subTest(args=args), mock.patch.object(upgrade, "_report") as report:
                self.check["command"] = current + f"\npython3 -B {upgrade.SCANNER} --base {historical} {args} --json"
                self.assertIsNone(self.classify())
                report.assert_not_called()
        self.assertFalse((self.root / "PWNED").exists())

    def test_fixed_flags_accept_equivalent_order_but_never_duplicates_or_unknowns(self):
        historical = self.multi_head()
        current = f"python3 -B {upgrade.SCANNER} --json --base {historical}"
        for flags in itertools.permutations(("--base " + historical, "--head HEAD", "--json")):
            with self.subTest(flags=flags):
                self.check["command"] = current + f"\npython3 -B {upgrade.SCANNER} " + " ".join(flags)
                assessment = self.classify()
                self.assertIsNotNone(assessment)
                self.assertTrue(upgrade.current_inputs_match(assessment, self.root))
        for flags in ("--base HEAD --base HEAD --json", "--head HEAD --head HEAD --json",
                      "--base HEAD --json --json", "--base HEAD --unknown HEAD --json",
                      "--base HEAD --json --repo-root /tmp", "--base HEAD --json extra"):
            with self.subTest(flags=flags), mock.patch.object(upgrade, "_report") as report:
                self.check["command"] = current + f"\npython3 -B {upgrade.SCANNER} " + flags
                self.assertIsNone(self.classify())
                report.assert_not_called()

    def test_cached_head_and_complete_command_coverage_cannot_be_dropped(self):
        self.multi_head()
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        for case in ("head", "head_ref", "both", "row", "duplicate", "all_rows"):
            with self.subTest(case=case):
                candidate = copy.deepcopy(assessment)
                rows = candidate["checks"]
                if case == "row":
                    rows.pop(1)
                elif case == "duplicate":
                    rows[1] = copy.deepcopy(rows[0])
                elif case == "all_rows":
                    rows.clear()
                else:
                    for key in (("head", "head_ref") if case == "both" else (case,)):
                        rows[1].pop(key)
                self.assertFalse(upgrade.current_inputs_match(candidate, self.root))
                self.assertFalse(upgrade.matches(self.check, candidate, self.context))
        # A shortened cached command must not masquerade as a legacy record
        # while retaining the original multi-command check's signature.
        candidate = copy.deepcopy(assessment)
        candidate["checks"] = [candidate["checks"][0]]
        candidate["checks"][0]["command"] = self.check["command"].splitlines()[0]
        self.assertTrue(upgrade.current_inputs_match(candidate, self.root))
        self.assertFalse(upgrade.matches(self.check, candidate, self.context))

    def test_head_ref_changes_during_or_after_observation_invalidate_it(self):
        historical = self.multi_head()
        self.git("branch", "scan-end", self.head)
        self.check["command"] = self.check["command"].replace("--head HEAD", "--head scan-end")
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertTrue(upgrade.current_inputs_match(assessment, self.root))
        self.git("branch", "-f", "scan-end", historical)
        self.assertFalse(upgrade.current_inputs_match(assessment, self.root))
        self.git("branch", "-f", "scan-end", self.head)
        original_report = upgrade._report
        def moving_ref(script, root, base, head=None):
            output = original_report(script, root, base, head)
            if head is not None:
                self.git("branch", "-f", "scan-end", historical)
            return output
        with mock.patch.object(upgrade, "_report", side_effect=moving_ref):
            self.assertIsNone(self.classify())

    def test_three_commands_preserve_case_and_required_implementation_gates(self):
        self.multi_head()
        self.result["manual_cases"] = []
        with mock.patch.object(upgrade, "_report") as report:
            self.assertIsNone(self.classify())
            report.assert_not_called()
        self.result["manual_cases"] = [self.case]
        task_rules.update_from_discussion(self.task, {"rule_contract": {
            "rules": [{"id": "R-save", "statement": "实施期解决存档风险", "applies_to": ["存档"],
                       "excludes": [], "expected_behavior": "所有风险已修复", "source": "批准要求"}],
            "checks": [{"check_id": self.check["check_id"], "scope": self.check["scope"],
                        "rule_ids": ["R-save"], "required": True, "phase": "implementation",
                        "pass_criteria": "全部风险解决"}]}}, "now")
        self.task["plan"]["ruleContractDigest"] = task_rules.plan_binding(self.task)
        task_rules.confirm(self.task, "approved")
        with mock.patch.object(upgrade, "_report") as report:
            self.assertIsNone(self.classify())
            report.assert_not_called()

    def test_actual_exit_two_diagnostic_routes_only_to_manual_verification(self):
        other = {**self.check, "check_id": "REAL-FAILURE", "scope": "actual behavior",
                 "command": "python3 Tools/check_actual_behavior.py", "evidence": "exit 1; data lost"}
        self.result["verification"].append(other)
        before = copy.deepcopy((self.task, self.result, self.context))
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(assessment["check_ids"], ["SAVE-RISK"])
        self.assertEqual(assessment["reports"][self.head]["findings"],
                         [{"path": "Assets/State.cs", "rules": ["CONTRACT"]}])
        self.assertEqual(upgrade.route(self.check, assessment), "verification")
        self.assertEqual(upgrade.route(other, assessment), "blocking")
        self.assertTrue(upgrade.matches(self.check, assessment, self.context))
        self.assertTrue(upgrade.current_inputs_match(assessment, self.root))
        self.assertTrue(upgrade.manual_cases_match(self.task, assessment))
        self.assertEqual((self.task, self.result, self.context), before)
        self.assertEqual(self.check["status"], "failed")
        self.assertFalse(self.task["verification"]["approved"])
        self.assertIn("多版本升级 Review", " ".join(assessment["evidence"]))
        guidance = " ".join(assessment["evidence"])
        for text in ("pending_verification", "本阶段 required 实施检查和控制台后续独立 Review 仍须实际完成",
                     "真实缺陷及明确要求在实施阶段完成的义务不能豁免", "审查资料已完整",
                     "不得仅因这些运行验收准备未完成", "不自动改写问题状态", "不标记 passed、兼容已验收或可发布"):
            self.assertIn(text, guidance)

    def test_plain_python_and_full_sha_share_fixed_execution(self):
        self.check["command"] = f"python3 {upgrade.SCANNER} --base {self.head} --json"
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(assessment["checks"][0]["base"], self.head)

    def test_historical_red_and_local_clean_are_both_verified_and_retained(self):
        historical = self.multi_base()
        before = copy.deepcopy((self.task, self.result, self.context))
        with mock.patch.object(upgrade, "_report", wraps=upgrade._report) as report:
            assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(report.call_count, 2)
        self.assertEqual(assessment["check_ids"], ["SAVE-RISK"])
        self.assertEqual(assessment["report_exit_codes"], {historical: 2, self.head: 0})
        self.assertEqual(assessment["reports"][historical]["status"], "MANUAL_UPGRADE_REQUIRED")
        self.assertEqual(assessment["reports"][historical]["severity"], "RED")
        self.assertEqual(assessment["reports"][self.head]["status"], "NO_KNOWN_RULE_MATCH")
        self.assertEqual(assessment["reports"][self.head]["findings"], [])
        self.assertEqual([row["base_ref"] for row in assessment["checks"]], [historical, "HEAD"])
        self.assertEqual([row["exit_code"] for row in assessment["checks"]], [2, 0])
        self.assertTrue(upgrade.current_inputs_match(assessment, self.root))
        self.assertTrue(upgrade.manual_cases_match(self.task, assessment))
        self.assertEqual(upgrade.route(self.check, assessment), "verification")
        projection = check_results.build(self.task, self.result, self.context, assessments=[assessment])
        self.assertEqual((projection["items"][0]["status"], projection["items"][0]["route"],
                          projection["items"][0]["source"]), ("failed", "verification", "observed"))
        self.assertTrue(projection["can_continue"])
        self.assertIn("不抵消历史 RED", " ".join(assessment["evidence"]))
        self.assertIn("真实候选包覆盖升级证据", " ".join(assessment["evidence"]))
        self.assertEqual((self.task, self.result, self.context), before)
        self.assertEqual(self.check["status"], "failed")
        self.assertFalse(self.task["verification"]["approved"])

    def test_every_base_must_have_complete_consistent_child_process_evidence(self):
        historical = self.multi_base()
        variants = [
            (historical, {"exit": 0}), (self.head, {"exit": 2}),
            (self.head, {"exit": 1}), (historical, {"exit": 1}),
            (historical, {"report": {"changed_files": 0}}),
            (self.head, {"stderr": True}), (self.head, {"raw": "not JSON"}),
            (self.head, {"report": {"status": "UNKNOWN"}}),
            (self.head, {"report": {"status": "MANUAL_UPGRADE_REQUIRED"}}),
            (self.head, {"report": {"severity": "GREEN"}}),
            (self.head, {"report": {"findings": [{"path": "Assets/State.cs", "rules": ["CONTRACT"]}]}}),
            (self.head, {"report": {"required_artifacts": {"manual_upgrade_evidence": "claimed"}}}),
            (self.head, {"report": {"changed_files": -1}}),
            (self.head, {"report": {"base": historical}}),
            (self.head, {"report": {"scope": "commits_only"}}),
        ]
        for base, settings in variants:
            with self.subTest(base=base, settings=settings):
                self.settings({"by_base": {base: settings}})
                self.assertIsNone(self.classify())

    def test_all_clean_bases_cannot_reclassify_a_failed_row_or_borrow_other_red(self):
        historical = self.multi_base()
        red = copy.deepcopy(self.check)
        red["check_id"] = "OTHER-RED"
        red["command"] = f"python3 -B {upgrade.SCANNER} --base {historical} --json"
        red["evidence"] = "exit 2; MANUAL_UPGRADE_REQUIRED, RED"
        self.check["command"] = (f"python3 -B {upgrade.SCANNER} --base HEAD --json\n"
                                 f"python3 -B {upgrade.SCANNER} --base {self.head} --json")
        self.assertIsNone(self.classify())
        self.result["verification"].insert(0, red)
        self.assertIsNone(self.classify())

    def test_clean_single_scan_does_not_reclassify_a_failed_row(self):
        self.write("Assets/State.cs", "class State { /* no save change */ }")
        self.assertIsNone(self.classify())
        self.check["evidence"] = "exit 0; NO_KNOWN_RULE_MATCH; prior MANUAL_UPGRADE_REQUIRED"
        with mock.patch.object(upgrade, "_report", wraps=upgrade._report) as report:
            self.assertIsNone(self.classify())
            report.assert_called_once()

    def test_multi_command_parser_rejects_mixed_shell_unknown_or_unbounded_input(self):
        self.multi_base()
        valid = self.check["command"]
        variants = [valid + "\ntouch PWNED", valid + "\npython3 Tools/other.py --base HEAD --json",
                    valid.replace(" --base HEAD", " --base $(touch_PWNED)"),
                    valid + "\n" + valid.splitlines()[0] + "; touch PWNED",
                    valid + "\n" + valid.splitlines()[0] + " > output.json",
                    valid.replace("\n", " && "), valid.replace("\n", " \\\n"),
                    "\n".join([valid.splitlines()[0]] * 9), valid + " " * 8192 + "x"]
        for command in variants:
            with self.subTest(command=command[:160]), mock.patch.object(upgrade, "_report") as report:
                self.check["command"] = command
                self.assertIsNone(self.classify())
                report.assert_not_called()
        self.assertFalse((self.root / "PWNED").exists())

    def test_multi_base_preserves_required_implementation_binding_and_manual_cases(self):
        self.multi_base()
        self.result["manual_cases"] = []
        with mock.patch.object(upgrade, "_report") as report:
            self.assertIsNone(self.classify())
            report.assert_not_called()
        self.result["manual_cases"] = [self.case]
        task_rules.update_from_discussion(self.task, {"rule_contract": {
            "rules": [{"id": "R-save", "statement": "实施期解决全部存档风险", "applies_to": ["存档"],
                       "excludes": [], "expected_behavior": "全部风险解决", "source": "任务要求"}],
            "checks": [{"check_id": self.check["check_id"], "scope": self.check["scope"],
                        "rule_ids": ["R-save"], "required": True, "phase": "implementation",
                        "pass_criteria": "解决全部 RED 风险"}]}}, "now")
        self.task["plan"]["ruleContractDigest"] = task_rules.plan_binding(self.task)
        task_rules.confirm(self.task, "approved")
        with mock.patch.object(upgrade, "_report") as report:
            self.assertIsNone(self.classify())
            report.assert_not_called()

    def test_every_base_ref_and_full_original_row_remain_bound_to_current_state(self):
        historical = self.multi_base()
        self.git("branch", "historical", historical)
        self.check["command"] = self.check["command"].replace(historical, "historical")
        assessment = self.classify()
        self.assertTrue(upgrade.current_inputs_match(assessment, self.root))
        self.assertFalse(upgrade.matches({**self.check, "command": self.check["command"].splitlines()[0]},
                                         assessment, self.context))
        self.git("branch", "-f", "historical", "HEAD")
        self.assertFalse(upgrade.current_inputs_match(assessment, self.root))

    def test_exact_required_implementation_binding_cannot_be_rerouted(self):
        original = copy.deepcopy(self.task)
        rule = {"id": "R-save", "statement": "实施期完成存档自检", "applies_to": ["存档"],
                "excludes": [], "expected_behavior": "达到已批准的检查通过标准", "source": "批准的任务要求"}
        binding = {"check_id": self.check["check_id"], "scope": self.check["scope"],
                   "rule_ids": ["R-save"], "required": True, "phase": "implementation",
                   "pass_criteria": "完成实际扫描并解决全部 RED 风险"}
        variants = [({}, False), ({"scope": "同一 ID 的其他范围"}, True),
                    ({"phase": "acceptance"}, True), ({"required": False}, True)]
        for changes, allowed in variants:
            with self.subTest(changes=changes):
                self.task = copy.deepcopy(original)
                task_rules.update_from_discussion(self.task, {"rule_contract": {
                    "rules": [rule], "checks": [{**binding, **changes}]}}, "now")
                self.task["plan"]["ruleContractDigest"] = task_rules.plan_binding(self.task)
                task_rules.confirm(self.task, "approved")
                before = copy.deepcopy(self.task)
                if allowed:
                    self.assertIsNotNone(self.classify())
                else:
                    with mock.patch.object(upgrade, "_report") as report:
                        self.assertIsNone(self.classify())
                        report.assert_not_called()
                self.assertEqual(self.task, before)
        self.task["plan"]["ruleContractDigest"] = "stale"
        self.assertIsNone(self.classify())

    def test_no_reset_upgrade_expectation_routes_risk_to_required_acceptance(self):
        self.case.update(
            title="MC-RV2-02 首装、持久组与多版本覆盖升级",
            precondition="准备真实旧包、候选包和无 journal 旧残局独立副本，记录版本与样本身份。",
            steps=["不卸载直接覆盖候选。", "另执行旧包至各中间版本再到候选，每次实际启动保存。"],
            expected="合资格首装独立50/50且首次标签准确；升级和Debug不补正式曝光。"
                     "父允许时缺/非法V2为两层尾部；原题、操作、进度不重置，通关只推进一次。",
        )
        before = copy.deepcopy((self.task, self.result, self.context))
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertTrue(upgrade.manual_cases_match(self.task, assessment))
        projection = check_results.build(self.task, self.result, self.context, assessments=[assessment])
        self.assertEqual((projection["items"][0]["status"], projection["items"][0]["route"]),
                         ("failed", "verification"))
        self.assertFalse(self.task["verification"]["approved"])
        self.assertEqual((self.task, self.result, self.context), before)

    def test_no_reset_wording_does_not_replace_required_upgrade_coverage(self):
        self.case["expected"] = "原题、操作、进度不重置，通关只推进一次。"
        variants = [
            {**self.case, "precondition": "准备真实旧包及旧档，记录版本与源码身份。"},
            {**self.case, "steps": ["不卸载直接覆盖候选。"]},
            {**self.case, "expected": "升级后记录存档、盘面和进度。"},
            {**self.case, "expected": "广告分组不重置。"},
        ]
        for case in variants:
            with self.subTest(case=case), mock.patch.object(upgrade, "_report") as report:
                self.result["manual_cases"] = [case]
                self.assertIsNone(self.classify())
                self.assertTrue(upgrade.missing_required_upgrade_case(self.task))
                report.assert_not_called()

    def test_no_or_incomplete_required_upgrade_case_stays_blocking(self):
        variants = [None, {**self.case, "required": False}, {**self.case, "required": 1},
                    {**self.case, "precondition": "仅当前新安装"}, {**self.case, "steps": []},
                    {**self.case, "steps": ["直接覆盖升级当前候选包。"]},
                    {**self.case, "expected": "广告展示成功"}, {**self.case, "failure_signals": []}]
        for case in variants:
            with self.subTest(case=case), mock.patch.object(upgrade, "_report") as report:
                self.result["manual_cases"] = [] if case is None else [case]
                self.assertIsNone(self.classify())
                self.assertTrue(upgrade.missing_required_upgrade_case(self.task))
                report.assert_not_called()

    def test_command_allowlist_does_not_execute_shell_or_other_scanners(self):
        commands = [
            f"python3 {upgrade.SCANNER} --base HEAD --json; touch PWNED",
            f"python3 {upgrade.SCANNER} --base $(touch_PWNED) --json",
            f"python3 {upgrade.SCANNER} --base HEAD --json > output.json",
            f"python3 {upgrade.SCANNER} --base HEAD --head HEAD --json",
            f"python3 {upgrade.SCANNER} --repo-root /other --base HEAD --json",
            f"python3 {upgrade.SCANNER} --base HEAD~1 --json",
            f"python3 {upgrade.SCANNER} --base --help --json",
            f"env python3 {upgrade.SCANNER} --base HEAD --json",
            "python3 Tools/other.py --base HEAD --json",
        ]
        for command in commands:
            with self.subTest(command=command), mock.patch.object(upgrade, "_report") as report:
                self.check["command"] = command
                self.assertIsNone(self.classify())
                report.assert_not_called()
        self.assertFalse((self.root / "PWNED").exists())

    def test_nonfailed_or_unscoped_records_are_not_reclassified(self):
        original = copy.deepcopy(self.check)
        for changes in ({"status": "passed"}, {"status": "skipped"}, {"scope": ""},
                        {"check_id": ""}, {"spec": None}):
            with self.subTest(changes=changes):
                self.check.clear()
                self.check.update({**original, **changes})
                self.assertIsNone(self.classify())

    def test_real_scan_errors_unknown_reports_and_absent_findings_are_rejected(self):
        variants = [{"exit": 1}, {"exit": 0}, {"stderr": True}, {"raw": "not JSON"},
                    {"report": {"status": "SCAN_ERROR"}}, {"report": {"status": "UNKNOWN"}},
                    {"report": {"severity": "GREEN"}}, {"report": {"findings": []}},
                    {"report": {"required_artifacts": {}}}, {"report": {"repo": "/different"}},
                    {"report": {"base": "a" * 40}}, {"report": {"head": self.head}},
                    {"report": {"scope": "commits_only"}}, {"report": {"changed_files": True}},
                    {"report": {"error": "mixed error status"}},
                    {"report": {"findings": [{"path": "../outside", "rules": ["CONTRACT"]}]}},
                    {"report": {"findings": [{"path": "Assets/State.cs", "rules": ["ACTUAL_DATA_LOSS"]}]}}]
        for settings in variants:
            with self.subTest(settings=settings):
                self.settings(settings)
                self.assertIsNone(self.classify())

    def test_scanner_changes_untrusted_commits_and_declared_scanner_edits_fail_closed(self):
        self.write(upgrade.SCANNER, SCANNER_FIXTURE + "\n# changed scanner")
        with mock.patch.object(upgrade, "_report") as report:
            self.assertIsNone(self.classify())
            report.assert_not_called()
        self.git("add", upgrade.SCANNER)
        self.git("commit", "-qm", "unreviewed scanner")
        self.context["head"] = self.git("rev-parse", "HEAD").strip()
        with mock.patch.object(upgrade, "_report") as report:
            self.assertIsNone(self.classify())
            report.assert_not_called()

    def test_symlink_scanner_or_task_owned_scanner_is_not_executed(self):
        self.result["changed_files"].append(upgrade.SCANNER)
        self.assertIsNone(self.classify())
        self.result["changed_files"].remove(upgrade.SCANNER)
        original = self.root / upgrade.SCANNER
        original.unlink()
        self.write("scanner-copy.py", SCANNER_FIXTURE)
        original.symlink_to(self.root / "scanner-copy.py")
        self.assertIsNone(self.classify())

    def test_source_changes_during_scan_reject_observation(self):
        self.settings({"mutate": True})
        self.assertIsNone(self.classify())
        self.assertIn("changed while scanning", (self.root / "Assets/State.cs").read_text())

    def test_full_check_signature_and_basis_are_required_for_reuse(self):
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        for changes in ({"check_id": "different"}, {"scope": "different scope"},
                        {"evidence": "new evidence MANUAL_UPGRADE_REQUIRED"}, {"result": "changed result"}):
            self.assertFalse(upgrade.matches({**self.check, **changes}, assessment, self.context))
        for key in upgrade.BASIS_KEYS:
            self.assertFalse(upgrade.matches(self.check, assessment, {**self.context, key: "different"}))
        self.write("Assets/State.cs", "class Changed { void Save() { PlayerPrefs.DeleteAll(); } }")
        self.assertFalse(upgrade.current_inputs_match(assessment, self.root))

    def test_removing_or_weakening_manual_case_invalidates_cached_manual_gate(self):
        assessment = self.classify()
        self.assertTrue(upgrade.manual_cases_match(self.task, assessment))
        self.case["required"] = False
        self.assertFalse(upgrade.manual_cases_match(self.task, assessment))
        self.assertTrue(upgrade.missing_required_upgrade_case(self.task))


if __name__ == "__main__":
    unittest.main()
