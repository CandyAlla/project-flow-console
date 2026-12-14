"""Regression cases for the failed historical checks observed on the iOS country floor task."""

import copy
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import baseline_country_floor_checks as baseline
import check_results
import task_rules
from test_recheck_evidence_partition import approved_task, server


SCANNER = "Tools/verify_ios_rewarded_priced_tier_gating.py"
ENV = "env PATH=/Library/Developer/CommandLineTools/usr/bin:/opt/homebrew/bin:/usr/bin:/bin GIT_OPTIONAL_LOCKS=0"
HISTORICAL = {
    "CK-ADD-LEGACY-DYNAMIC": ("历史动态层级数据、源码及Debug顺序检查。", "check_enrollment", 146),
    "CHK-NOMH-AB": ("历史NOMH校验器的入组顺序检查。", "ab_checks", 298),
    "CHK-NOMH-INITIAL": ("历史NOMH校验器的首次派发检查。", "initial", 329),
    "CHK-NOMH-WAND": ("历史NOMH校验器的魔棒资格检查。", "wand_wiring", 416),
    "CHK-NOMH-PREDICATE": ("历史NOMH校验器的资源与库存检查。", "predicate", 476),
    "CHK-NOMH-ASYNC": ("历史NOMH校验器的激励加载检查。", "asynchronous", 517),
    "CHK-NOMH-CROSS": ("历史NOMH校验器的动态队列回归。", "unchanged", 126),
    "CHK-NOMH-OWNERS": ("历史NOMH校验器的状态提供者检查。", "owners", 615),
}
FEATURES = ("CK-ADD-ENROLL", "CK-ADD-CROSS", "CK-ADD-DEBUG")
BUSINESS_SCOPES = {
    "CK-ADD-ENROLL": "新实验正式入组、持久化、曝光及业务启用；iOS MAX/非MAX、Android、首次安装/后续启动/升级、无组/A/B/非法组。",
    "CK-ADD-ID-MATRIX": "OLD/NEW × ATT ON/OFF × Interstitial/Reward × 中/高档，以及 Banner、无底价、动态及Higher负例。",
    "CK-ADD-FREEZE-SDK": "配置解析到SDK显式初始化列表、广告实例、实际加载及回调；延迟初始化和调试切组；新ID的B2B/自动重试参数覆盖。",
    "CK-ADD-CROSS": "新组别×ATT×七国无底价组×激励请求限制；普通/双队列、动态广告开启条件、旧实验关闭策略及插页替代激励路径。",
    "CK-ADD-DEBUG": "本实验Key、事件常量、单实验入组方法及DebugPanel对应版本组。",
    "CK-ADD-REVIEW": "本任务改动、专用检查器与夹具、受影响历史校验器、需求到检查的覆盖关系。",
}


def failed_row(check_id):
    scope, _, line = HISTORICAL[check_id]
    command = ("Tools/verify_ios_dynamic_floor_tiers.py" if check_id == "CK-ADD-LEGACY-DYNAMIC"
               else f"{SCANNER} --check {check_id}")
    return {"check_id": check_id, "scope": scope, "check": "保留历史检查结论", "status": "failed",
            "result": f"historical failure at line {line}", "evidence": f"exit 1, first assertion at line {line}",
            "command": f"{ENV} python3 -B {command}", "supersedes": []}


def observations():
    messages = {"CHK-NOMH-AB": "existing random order changed", "CHK-NOMH-CROSS":
                "Assets/Scripts/GameFoundation/SdkAdapter/Ads/StrategyMaxAdapter/IosMax3DynamicRewardQueue.cs"}
    first = {key: [function, line, messages.get(key, "")] for key, (_, function, line) in HISTORICAL.items()}
    return {"task_start": copy.deepcopy(first), "current": copy.deepcopy(first), "feature_passes": list(FEATURES)}


class CountryFloorHistoricalChecksTests(unittest.TestCase):
    def setUp(self):
        self.task = approved_task([{"check_id": check_id, "scope": scope, "phase": "implementation"}
                                   for check_id, scope in BUSINESS_SCOPES.items()])
        self.failures = [failed_row(check_id) for check_id in HISTORICAL]
        self.passing = [{"check_id": check_id, "scope": scope, "status": "passed",
                         "check": check_id, "command": "python3 -B Tools/verify_ios_max_country_floor_ids.py",
                         "evidence": "Observed checkout output", "result": "passed", "supersedes": []}
                        for check_id, scope in BUSINESS_SCOPES.items()]
        self.result = {"verification": self.failures + self.passing}

    def test_only_real_failed_id_scope_and_exact_command_are_candidates(self):
        for check_id in HISTORICAL:
            row = failed_row(check_id)
            with self.subTest(check_id=check_id):
                self.assertTrue(baseline._candidate(row))
                for changes in ({"scope": row["scope"] + " "}, {"check_id": "CK-ADD-CROSS"},
                                {"status": "passed"}, {"status": "skipped"},
                                {"command": row["command"] + " && true"},
                                {"command": row["command"] + " 2>/dev/null"}):
                    self.assertFalse(baseline._candidate({**row, **changes}), changes)
        row = failed_row("CHK-NOMH-AB")
        self.assertFalse(baseline._candidate({**row, "command": failed_row("CHK-NOMH-OWNERS")["command"]}))

    def test_both_candidates_reproduce_the_same_historical_first_error_and_new_feature_controls_pass(self):
        observed = observations()
        self.assertTrue(baseline._verified_observations(observed))
        for side in ("task_start", "current"):
            for index, value in enumerate(("other_assertion", 147, "different exception")):
                broken = copy.deepcopy(observed)
                broken[side]["CK-ADD-LEGACY-DYNAMIC"][index] = value
                self.assertFalse(baseline._verified_observations(broken))
            missing = copy.deepcopy(observed)
            del missing[side]["CHK-NOMH-CROSS"]
            self.assertFalse(baseline._verified_observations(missing))
        for feature in FEATURES:
            missing = copy.deepcopy(observed)
            missing["feature_passes"].remove(feature)
            self.assertFalse(baseline._verified_observations(missing))

    def test_each_business_check_still_needs_its_own_scoped_passing_record(self):
        before = copy.deepcopy(self.result)
        self.assertEqual(len(baseline._receipt_rows(self.task, self.result)), 8)
        self.assertEqual(self.result, before)
        for index, row in enumerate(self.passing):
            with self.subTest(check_id=row["check_id"]):
                others = self.failures + self.passing[:index] + self.passing[index + 1:]
                for replacements in ([], [{**row, "status": "skipped"}], [{**row, "status": "failed"}],
                                     [{**row, "evidence": " \t "}], [{**row, "scope": row["scope"] + "other"}],
                                     [row, copy.deepcopy(row)]):
                    self.assertFalse(baseline._receipt_rows(self.task, {"verification": [*others, *replacements]}))
        with mock.patch.dict(self.failures[0], evidence="   "):
            self.assertFalse(baseline._receipt_rows(self.task, self.result))

    def test_new_plan_new_rule_or_an_actual_user_answer_invalidates_the_approved_scope(self):
        with mock.patch.object(baseline.approved_plan, "context", return_value={
                "status": "approved_saved_body", "sha256": baseline.PLAN}) as saved, \
                mock.patch.object(baseline.task_rules, "validate_binding", return_value=[]) as binding, \
                mock.patch.object(baseline.task_rules, "current_digest", return_value=baseline.CONTRACT) as rules:
            self.assertFalse(baseline.scope_requires_legacy_checks(self.task))
            saved.return_value = {"status": "approved_saved_body", "sha256": "different approved body"}
            self.assertTrue(baseline.scope_requires_legacy_checks(self.task))
            saved.return_value = {"status": "approved_saved_body", "sha256": baseline.PLAN}
            rules.return_value = "changed rule contract"
            self.assertTrue(baseline.scope_requires_legacy_checks(self.task))
            rules.return_value = baseline.CONTRACT
            binding.return_value = ["stale binding"]
            self.assertTrue(baseline.scope_requires_legacy_checks(self.task))
            binding.return_value = []
            self.task["execution"] = {"feedback": "", "attachments": []}
            self.assertFalse(baseline.scope_requires_legacy_checks(self.task))
            label = "这是正常情况，核对适用范围"
            selection = {"id": "scope_check", "label": label, "note": "", "revision": "recovery-v1-snapshot"}
            event = {"role": "user", "source": "execution", "note": "", "time": "2026-11-26",
                     "answers": {"recovery_choice": label}}
            self.task["userInputHistory"] = [event]
            self.assertTrue(baseline.scope_requires_legacy_checks(self.task))
            self.task["execution"]["lastRecoveryChoice"] = selection
            self.assertFalse(baseline.scope_requires_legacy_checks(self.task))
            with mock.patch.dict(selection, note="新增产品决定"):
                self.assertTrue(baseline.scope_requires_legacy_checks(self.task))
            with mock.patch.dict(event, note="新增执行范围"):
                self.assertTrue(baseline.scope_requires_legacy_checks(self.task))
            with mock.patch.dict(self.task["execution"], attachments=[{"path": "new-evidence.png"}]):
                self.assertTrue(baseline.scope_requires_legacy_checks(self.task))
            self.task["userInputHistory"] = [{"role": "user", "source": "execution", "note": "历史校验器必须修复",
                                              "answers": {}, "time": "2026-11-26"}]
            self.assertTrue(baseline.scope_requires_legacy_checks(self.task))

    def test_recovery_fingerprint_changes_only_for_the_eight_exact_historical_failures(self):
        context = {"head": "unchanged", "code_digest": "same", "worktree": "/fixture"}
        self.task["worktree"] = {"path": context["worktree"]}
        self.task["execution"] = {"result": self.result}
        # Isolate the eight-failure scope from changes to the global policy.
        old_basis = {"context": context, "inputs": [], "policy": server.RECOVERY_POLICY_VERSION}

        def digest(basis):
            return hashlib.sha256(json.dumps(basis, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

        with (mock.patch.object(server, "git_status"), mock.patch.object(server, "execution_recheck_context", return_value=context),
              mock.patch.object(baseline.approved_plan, "context", return_value={"status": "approved_saved_body", "sha256": baseline.PLAN}),
              mock.patch.object(baseline.task_rules, "validate_binding", return_value=[]),
              mock.patch.object(baseline.task_rules, "current_digest", return_value=baseline.CONTRACT)):
            self.assertEqual(server.automatic_recovery_fingerprint(self.task), digest(old_basis))
            self.task["plan"]["ruleContractDigest"] = baseline.CONTRACT
            for omit in self.failures:
                with self.subTest(omitted=omit["check_id"]), mock.patch.dict(
                        self.result, verification=[r for r in self.result["verification"] if r is not omit]):
                    self.assertEqual(server.automatic_recovery_fingerprint(self.task), digest(old_basis))
            expected = digest({**old_basis, "scope_policy": "ios-country-floor-historical-diagnostics-v1"})
            self.assertEqual(server.automatic_recovery_fingerprint(self.task), expected)
            with mock.patch.dict(self.result, verification=self.passing, verification_history=[
                    {"item": {**row, "evidence": "same failure, refreshed wording"}} for row in self.failures]):
                self.assertEqual(server.automatic_recovery_fingerprint(self.task), expected)

    def test_policy_change_requires_two_samples_and_survives_neither_pause_nor_a_completed_cycle(self):
        identity = self.task["id"]
        with tempfile.TemporaryDirectory() as checkout:
            self.task.update(stage="execute", events=[], worktree={"path": checkout, "status": "ready"})
            self.task["execution"] = {"status": "needs_attention", "phase": "implementation",
                                      "completionBlockers": ["eight failed checks"], "result": self.result}
            execution = self.task["execution"]
            with (mock.patch.object(server, "TASKS", {identity: self.task}), mock.patch.object(server, "save_task_locked"),
                  mock.patch.object(server, "get_task_copy", server.get_task_state_copy),
                  mock.patch.object(server, "AUTO_RECOVERY_OBSERVATIONS", {}), mock.patch.object(server, "CANCEL_REQUESTED", set()),
                  mock.patch.object(server, "poll_transport_recovery"), mock.patch.object(server.execution_continuation, "poll"),
                  mock.patch.object(server, "task_plan_blocking_issues", return_value=[]), mock.patch.object(server, "git_status"),
                  mock.patch.object(server, "execution_recheck_context", return_value={"head": "unchanged"}),
                  mock.patch.object(baseline.approved_plan, "context", return_value={"status": "approved_saved_body", "sha256": baseline.PLAN}),
                  mock.patch.object(baseline.task_rules, "validate_binding", return_value=[]),
                  mock.patch.object(baseline.task_rules, "current_digest", return_value=baseline.CONTRACT),
                  mock.patch.object(server, "launch_job") as launch):
                old = server.automatic_recovery_fingerprint(self.task)
                self.task["plan"]["ruleContractDigest"] = baseline.CONTRACT
                current = server.automatic_recovery_fingerprint(self.task)
                self.assertNotEqual(current, old)
                server.arm_automatic_recovery(execution)
                execution["automaticRecovery"].update(status="waiting_for_change", fingerprint=old)
                server.poll_automatic_execution_recovery()
                launch.assert_not_called()
                self.assertIn(identity, server.AUTO_RECOVERY_OBSERVATIONS)
                server.cancel_task(identity)
                for _ in range(2):
                    server.poll_automatic_execution_recovery()
                launch.assert_not_called()
                self.assertEqual(execution["automaticRecovery"]["status"], "paused")
                self.assertNotIn(identity, server.AUTO_RECOVERY_OBSERVATIONS)
                server.arm_automatic_recovery(execution)
                execution["automaticRecovery"].update(status="waiting_for_change", fingerprint=old)
                server.poll_automatic_execution_recovery()
                launch.assert_not_called()
                server.poll_automatic_execution_recovery()
                launch.assert_called_once()
                self.assertEqual(launch.call_args.args[:2], (identity, "execution"))
                self.assertTrue(execution["forceBlockerRecheck"])
                execution["automaticRecovery"].update(status="waiting_for_change", fingerprint=current)
                for _ in range(2):
                    server.poll_automatic_execution_recovery()
                launch.assert_called_once()

    def test_snapshot_can_follow_the_same_reviewed_change_into_a_descendant_commit_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            def git(*args):
                return subprocess.run(["git", *args], cwd=root, text=True, capture_output=True, check=True).stdout.strip()

            git("init", "-q")
            git("config", "user.name", "Country floor test")
            git("config", "user.email", "fixture@example.invalid")
            path = "Tools/feature.py"
            source = root / path
            config_path = "floor.json"
            config = root / config_path
            source.parent.mkdir()
            source.write_text("old source\n")
            config.write_text("old config\n")
            git("add", path, config_path)
            git("commit", "-qm", "common ancestor")
            common_ancestor = git("rev-parse", "HEAD")
            git("commit", "--allow-empty", "-qm", "approved start on this branch")
            start = git("rev-parse", "HEAD")
            source.write_text("reviewed source\n")
            config.write_text("reviewed config\n")
            hashes = {key: hashlib.sha256((root / key).read_bytes()).hexdigest() for key in (path, config_path)}
            delta = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
            with mock.patch.multiple(baseline, START=start, FEATURE=path, DELTA=delta, LIBS=(), _GROUPS={}):
                before_commit = baseline._snapshot(root, head=start)
                git("add", path, config_path)
                self.assertEqual(baseline._snapshot(root, head=start), before_commit)
                git("commit", "-qm", "complete reviewed change")
                full_head = git("rev-parse", "HEAD")
                self.assertEqual(baseline._snapshot(root, head=full_head), before_commit)
                with self.assertRaises(ValueError):
                    baseline._snapshot(root, head=start)

                git("switch", "--quiet", "-c", "complete-on-another-branch", full_head)
                git("commit", "--allow-empty", "-qm", "same reviewed bytes, approved start is an ancestor")
                self.assertEqual(baseline._snapshot(root, head=git("rev-parse", "HEAD")), before_commit)

                git("switch", "--quiet", "-c", "incorrect-commit", start)
                source.write_text("wrong committed implementation\n")
                config.write_text("reviewed config\n")
                git("add", path, config_path)
                git("commit", "-qm", "incorrect release candidate")
                source.write_text("reviewed source\n")
                with self.assertRaisesRegex(ValueError, "Committed candidate"):
                    baseline._snapshot(root, head=git("rev-parse", "HEAD"))
                git("add", path)
                git("commit", "-qm", "restore correct source in commit")
                self.assertEqual(baseline._snapshot(root, head=git("rev-parse", "HEAD")), before_commit)

                git("switch", "--quiet", "-c", "partial-commit", start)
                source.write_text("reviewed source\n")
                git("add", path)
                git("commit", "-qm", "only the source is included")
                config.write_text("reviewed config\n")
                with self.assertRaisesRegex(ValueError, "Committed candidate"):
                    baseline._snapshot(root, head=git("rev-parse", "HEAD"))
                git("add", config_path)
                with self.assertRaisesRegex(ValueError, "Committed candidate"):
                    baseline._snapshot(root, head=git("rev-parse", "HEAD"))
                git("commit", "-qm", "finish including the approved change")
                self.assertEqual(baseline._snapshot(root, head=git("rev-parse", "HEAD")), before_commit)

                git("switch", "--quiet", "-c", "diverged-before-approval", common_ancestor)
                source.write_text("reviewed source\n")
                config.write_text("reviewed config\n")
                git("add", path, config_path)
                git("commit", "-qm", "same bytes reached without the approved start")
                self.assertEqual(git("rev-parse", "HEAD^{tree}"), git("rev-parse", full_head + "^{tree}"))
                with self.assertRaises(ValueError):
                    baseline._snapshot(root, head=git("rev-parse", "HEAD"))

    def add_business_run_receipts(self, checkout, plan_digest):
        context = {"worktree": checkout, "source_revision": "content-v1:source", "plan_revision": plan_digest,
                   "rule_contract_digest": task_rules.current_digest(self.task)}
        self.task["knowledgeUsage"] = {"runs": [{"id": run_id, "cwd": checkout, "status": "completed", "outputApplied": True}
                                               for run_id in ("implementation", "blocker-recheck")]}
        for row in self.passing:
            run_id = "blocker-recheck" if row["check_id"] == "CK-ADD-CROSS" else "implementation"
            row["verification_context"] = {**context, "run_id": run_id}
        return context

    def test_compares_every_business_receipt_to_its_native_run_and_current_checkout_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            basis = {"plan_digest": "plan"}
            context = self.add_business_run_receipts(str(root), basis["plan_digest"])
            with mock.patch.object(baseline, "_current_context", return_value=context):
                matched = baseline._business_receipts(self.task, self.result, root, basis)
                self.assertEqual({r["check_id"]: r["run_id"] for r in matched},
                                 {row["check_id"]: row["verification_context"]["run_id"] for row in self.passing})
                for change in ({"status": "running"}, {"outputApplied": False}, {"cwd": str(root / "other")}):
                    with mock.patch.dict(self.task["knowledgeUsage"]["runs"][1], change), self.assertRaises(ValueError):
                        baseline._business_receipts(self.task, self.result, root, basis)
                for key in ("source_revision", "plan_revision", "worktree", "rule_contract_digest", "run_id"):
                    with mock.patch.dict(self.passing[0]["verification_context"], {key: "changed"}), self.assertRaises(ValueError):
                        baseline._business_receipts(self.task, self.result, root, basis)
                del self.task["knowledgeUsage"]["runs"][0]
                with self.assertRaises(ValueError):
                    baseline._business_receipts(self.task, self.result, root, basis)

    def test_projection_preserves_original_failures_and_only_the_exact_observed_rows_are_notices(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = str(Path(directory).resolve())
            basis = {"worktree": checkout, "head": baseline.START, "code_digest": "same code", "plan_digest": "same plan",
                     "attachment_digest": "same attachments"}
            plan_path = "Doc/plans/active/country-floor.md"
            self.task["plan"]["finalPath"] = str(Path(checkout) / plan_path)
            self.task.update(worktree={"path": checkout}, execution={"result": self.result, "implementationAttempt": {
                "id": "implementation-1", "finishedAt": "recorded", "worktree": checkout,
                "beforeSnapshot": {plan_path: "approved"}, "afterSnapshot": {}}})
            unrelated = {**self.failures[0], "check_id": "unrelated-business-failure", "scope": "New scope"}
            self.result["verification"].append(unrelated)
            context = self.add_business_run_receipts(checkout, basis["plan_digest"])
            original = copy.deepcopy(self.result)
            with mock.patch.object(baseline, "scope_requires_legacy_checks", return_value=False), \
                 mock.patch.object(baseline, "_current_context", return_value=context), \
                 mock.patch.object(baseline, "_snapshot", return_value=(baseline.MANIFEST, [])), \
                 mock.patch.object(baseline, "_checked_observation", return_value=observations()) as observe:
                assessment = baseline.classify(self.task, self.result, basis)
                self.assertIsNotNone(assessment)
                observe.assert_called_once_with(Path(checkout), baseline.MANIFEST, (), basis["head"])
                self.assertTrue(baseline.current_inputs_match(assessment, checkout))
                self.assertTrue(baseline.current_task_matches(self.task, assessment))
                for change in [{"status": "failed"}, {"outputApplied": False}, {"cwd": "/different/checkout"}]:
                    with mock.patch.dict(self.task["knowledgeUsage"]["runs"][0], change):
                        self.assertFalse(baseline.current_task_matches(self.task, assessment))
                        self.assertIsNone(baseline.classify(self.task, self.result, basis))
                for change in [{"status": "failed"}, {"evidence": "new supporting evidence"}, {"scope": "different scope"}]:
                    with mock.patch.dict(self.passing[-1], change):
                        self.assertFalse(baseline.current_task_matches(self.task, assessment))
                with mock.patch.dict(self.task["execution"]["implementationAttempt"], id="new implementation"):
                    self.assertFalse(baseline.current_task_matches(self.task, assessment))
                with mock.patch.dict(self.task["execution"], taskUnattributedChangedFiles=["owned-by-other.cs"]):
                    self.assertFalse(baseline.current_task_matches(self.task, assessment))
                    self.assertIsNone(baseline.classify(self.task, self.result, basis))
            self.assertEqual(self.result, original)
            projection = check_results.build(self.task, self.result, basis, assessments=[assessment])
            by_id = {row["check_id"]: row for row in projection["items"]}
            for check_id in HISTORICAL:
                self.assertEqual((by_id[check_id]["status"], by_id[check_id]["route"]), ("failed", "notice"))
            self.assertEqual((by_id[unrelated["check_id"]]["status"], by_id[unrelated["check_id"]]["route"]),
                             ("failed", "blocking"))
            self.assertEqual(self.result, original)
            for field in ("head", "worktree", "code_digest", "plan_digest", "attachment_digest"):
                self.assertFalse(baseline.matches(self.failures[0], assessment, {**basis, field: "changed"}))
            self.assertFalse(baseline.matches({**self.failures[0], "evidence": "new finding"}, assessment, basis))
            with mock.patch.object(baseline, "_snapshot", return_value=("new manifest", [])):
                self.assertFalse(baseline.current_inputs_match(assessment, checkout))
