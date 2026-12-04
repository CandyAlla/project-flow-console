"""A user timing decision changes scheduling, never old check or Review evidence.

All fixtures are in memory. No live task, model, Git mutation or device is used.
"""
from __future__ import annotations

import copy
import unittest
from unittest import mock

import baseline_log_checks
import check_results
import commit_business_recheck
import device_acceptance
import task_rules
import test_controller as controller
import test_task_rules_ui as rule_ui


server = controller.server


class CheckTimingAmendmentTests(unittest.TestCase):
    def setUp(self):
        self.task = {"id": "isolated-timing-task", "acceptanceMode": "device_after_commit",
                     "verification": {"approved": False}, "git": {"committed": False}}
        self.rule = {"id": "R-recovery", "statement": "消费恢复必须可重放",
                     "applies_to": ["持久化消费状态"], "excludes": [],
                     "expected_behavior": "中断恢复保持消费目标和游标一致", "source": "已批准的恢复要求"}
        self.check = {"check_id": "CHK-R1-CONSUMPTION-RECOVERY",
                      "scope": "LegacySimilaritySelectionStore、OpeningLevelBankStore、消费目标及游标投影",
                      "rule_ids": ["R-recovery"], "phase": "implementation", "required": True,
                      "pass_criteria": "真实持久化写入中断后，两个独立冷启动均恢复同一消费目标及游标"}
        self.context = {"worktree": "/private/tmp/isolated-timing", "head": "head",
                        "code_digest": "source", "plan_digest": "plan", "attachment_digest": ""}
        self.verification_context = {"worktree": self.context["worktree"], "source_revision": "source"}
        self.approve([self.check])
        self.task["execution"] = {"review": {"verdict": "pass", "findings": [],
            "rule_contract_digest": task_rules.current_digest(self.task)}}

    def approve(self, checks):
        task_rules.update_from_discussion(self.task,
            {"rule_contract": {"rules": [self.rule], "checks": checks}}, "2026-11-08T20:00:00+08:00")
        self.task["plan"] = {"ruleContractDigest": task_rules.plan_binding(self.task)}
        task_rules.confirm(self.task, "2026-11-08T20:01:00+08:00")

    def amendment(self, **changes):
        return {"schema_version": 1, "task_id": self.task["id"],
                "check_id": self.check["check_id"], "scope": self.check["scope"],
                "rule_contract_digest": task_rules.current_digest(self.task),
                "pass_criteria": self.check["pass_criteria"],
                "from_phase": "implementation", "to_phase": "acceptance",
                "acceptance_mode": "device_after_commit", "authorized_by": "user",
                "authorized_at": "2026-11-08T21:15:00+08:00",
                "instruction": "把SV05留到提交后验收，保留未验证记录，解除这个任务Commit阻塞，不重复Review。",
                **changes}

    def authorize(self):
        self.task["checkTimingAmendments"] = [self.amendment()]

    def row(self, status="skipped", **changes):
        return {"check_id": self.check["check_id"], "scope": self.check["scope"],
                "check": "SV05真实消费恢复实例", "status": status,
                "command": "" if status == "skipped" else "python3 check_recovery.py",
                "evidence": "" if status == "skipped" else "original recorded evidence",
                "result": "原运行记录，尚未完成真实恢复实例",
                "verification_context": {"run_id": "original", "source_revision": "source",
                    "worktree": self.context["worktree"],
                    "rule_contract_digest": task_rules.current_digest(self.task)}, **changes}

    def result(self, rows):
        return {"verification": copy.deepcopy(rows), "manual_cases": [],
                "rule_contract_digest": task_rules.current_digest(self.task),
                "verification_history": [{"item": {"status": "skipped", "result": "old unrun instance"}}]}

    def project(self, result, **kwargs):
        before = copy.deepcopy((self.task, result, self.context, self.verification_context))
        projection = check_results.build(self.task, result, self.context,
            verification_context=self.verification_context, **kwargs)
        self.assertEqual((self.task, result, self.context, self.verification_context), before)
        return projection

    def test_authorized_skipped_is_pending_acceptance_without_rewriting_evidence_or_review(self):
        result = self.result([self.row()])
        original_contract = copy.deepcopy(self.task["ruleContract"])
        original_review = copy.deepcopy(self.task["execution"]["review"])
        self.assertEqual(self.project(result)["items"][0]["route"], "blocking")
        self.authorize()
        projection = self.project(result)
        row = projection["items"][0]
        self.assertEqual((row["status"], row["route"], row["source"]),
                         ("skipped", "verification", "reported"))
        self.assertEqual(row["binding"]["phase"], "acceptance")
        self.assertEqual(row["binding"]["original_phase"], "implementation")
        self.assertEqual(row["binding"]["timing_amendment"], self.amendment())
        self.assertTrue(row["binding"]["required"])
        self.assertEqual(row["freshness"]["status"], "not_run")
        self.assertEqual(row["evidence"], [])
        self.assertEqual(projection["counts"], {"blocking": 0, "verification": 1, "notice": 0, "passed": 0})
        self.assertTrue(projection["can_continue"])
        self.assertEqual(self.task["ruleContract"], original_contract)
        self.assertEqual(task_rules.current_digest(self.task), original_contract["digest"])
        self.assertEqual(self.task["execution"]["review"], original_review)
        self.assertEqual(task_rules.review_binding(self.task), [])
        self.assertFalse(self.task["verification"]["approved"])
        self.assertFalse(self.task["git"]["committed"])

    def test_missing_or_mismatched_authorization_never_changes_scheduling(self):
        valid = self.amendment()
        variants = [("no authorization", [])]
        variants += [("missing " + key, [{k: v for k, v in valid.items() if k != key}]) for key in valid]
        variants += [(key, [{**valid, key: value}]) for key, value in (
            ("schema_version", 2), ("schema_version", True), ("task_id", "another-task"),
            ("check_id", "another-check"), ("scope", self.check["scope"] + " "),
            ("rule_contract_digest", "old-digest"), ("pass_criteria", "weaker requirement"),
            ("from_phase", "acceptance"), ("to_phase", "implementation"),
            ("acceptance_mode", "manual_before_commit"), ("authorized_by", "agent"),
            ("authorized_at", " "), ("instruction", " "),
        )]
        for label, amendments in variants:
            with self.subTest(label=label, amendments=amendments):
                self.task["checkTimingAmendments"] = amendments
                row = self.project(self.result([self.row()]))["items"][0]
                self.assertEqual(row["binding"]["phase"], "implementation")
                self.assertEqual(row["route"], "blocking")
                self.assertFalse(row["binding"].get("timing_amendment"))

    def test_amendment_requires_current_confirmed_required_contract_and_device_mode(self):
        original = copy.deepcopy(self.task)
        for case in ("manual mode", "draft", "stale plan", "optional"):
            with self.subTest(case=case):
                self.task = copy.deepcopy(original)
                if case == "optional":
                    self.approve([{**self.check, "required": False}])
                self.authorize()
                if case == "manual mode":
                    self.task["acceptanceMode"] = "manual_before_commit"
                elif case == "draft":
                    self.task["ruleContract"]["status"] = "draft"
                elif case == "stale plan":
                    self.task["plan"]["ruleContractDigest"] = "old"
                binding = task_rules.check_binding(self.task, self.check["check_id"], self.check["scope"])
                if binding is not None:
                    self.assertEqual(binding["phase"], "implementation")
                    self.assertFalse(binding.get("timing_amendment"))
                projection = self.project(self.result([self.row()]))
                if case != "optional":
                    self.assertFalse(projection["can_continue"])

    def test_same_check_id_other_scope_is_still_required_implementation(self):
        other = {**self.check, "scope": "另一个独立恢复路径"}
        self.approve([self.check, other])
        self.authorize()
        projection = self.project(self.result([self.row(), self.row(scope=other["scope"])]))
        self.assertEqual([row["route"] for row in projection["items"]], ["verification", "blocking"])
        self.assertEqual(projection["items"][1]["binding"]["phase"], "implementation")
        self.assertFalse(projection["can_continue"])

    def test_failed_stays_blocking_even_with_matching_historical_assessment(self):
        self.authorize()
        failed = self.row("failed", result="实际恢复丢失消费游标")
        assessment = {"kind": baseline_log_checks.KIND, "task_id": self.task["id"],
                      "basis": copy.deepcopy(self.context), "evidence": ["historical baseline observation"],
                      "checks": [{"check_id": failed["check_id"], "scope": failed["scope"],
                                  "signature": baseline_log_checks._signature(failed)}]}
        self.assertTrue(baseline_log_checks.matches(failed, assessment, self.context))
        for observations in ([], [assessment]):
            with self.subTest(observations=bool(observations)):
                projection = self.project(self.result([failed]), assessments=observations)
                row = projection["items"][0]
                self.assertEqual((row["status"], row["route"], row["source"]), ("failed", "blocking", "reported"))
                self.assertFalse(projection["can_continue"])

    def test_other_required_evidence_keeps_source_and_rule_freshness_gates(self):
        other = {**self.check, "check_id": "CHK-STATIC-LOGIC", "scope": "静态消费投影逻辑"}
        self.approve([self.check, other])
        self.authorize()
        current = self.row("passed", check_id=other["check_id"], scope=other["scope"])
        for changed_key, stale_value in (("source_revision", "old-source"),
                                          ("rule_contract_digest", "old-rule")):
            with self.subTest(changed_key=changed_key):
                stale = copy.deepcopy(current)
                stale["verification_context"][changed_key] = stale_value
                projection = self.project(self.result([self.row(), stale]))
                self.assertEqual([row["route"] for row in projection["items"]], ["verification", "blocking"])
                self.assertEqual(projection["items"][1]["status"], "passed")
                self.assertEqual(projection["items"][1]["reason_category"], "stale_evidence")
                self.assertFalse(projection["can_continue"])

    def test_snapshot_and_direct_views_agree_and_remain_private(self):
        self.authorize()
        original = copy.deepcopy(self.task)
        snapshot = task_rules.ReadSnapshot(self.task)
        expected_binding = task_rules.check_binding(self.task, self.check["check_id"], self.check["scope"])
        expected_view = task_rules.view(self.task)
        self.assertEqual(snapshot.check_binding(self.check["check_id"], self.check["scope"]), expected_binding)
        self.assertEqual(snapshot.view(), expected_view)
        self.assertEqual(expected_view["checks"][0]["phase"], "acceptance")
        self.assertEqual(expected_view["checks"][0]["original_phase"], "implementation")
        self.assertEqual(expected_view["checks"][0]["timing_amendment"], self.amendment())
        self.assertEqual(self.task, original)
        self.task["checkTimingAmendments"][0]["scope"] = "changed after snapshot"
        self.task["acceptanceMode"] = "manual_before_commit"
        self.assertEqual(snapshot.check_binding(self.check["check_id"], self.check["scope"]), expected_binding)
        self.assertEqual(snapshot.view(), expected_view)
        self.assertEqual(task_rules.check_binding(self.task, self.check["check_id"], self.check["scope"])["phase"],
                         "implementation")
        exposed = snapshot.view()
        exposed["checks"][0]["timing_amendment"]["instruction"] = "mutated caller copy"
        self.assertEqual(snapshot.view(), expected_view)

    def test_missing_result_still_creates_required_unrun_acceptance_row(self):
        self.authorize()
        result = self.result([])
        row = self.project(result)["items"][0]
        self.assertIsNone(row["verification_index"])
        self.assertEqual((row["status"], row["route"], row["source"]),
                         ("skipped", "verification", "required_contract"))
        self.assertTrue(row["binding"]["required"])
        self.assertEqual(result["verification"], [])

    def test_effective_acceptance_adds_required_case_without_marking_it_done(self):
        self.authorize()
        result = self.result([self.row()])
        existing = {"title": "既有可选观察", "required": False, "rule_ids": ["R-recovery"]}
        result["manual_cases"] = [copy.deepcopy(existing)]
        before = copy.deepcopy((self.task, result))
        enriched = server.ensure_rule_acceptance_cases(self.task, result)
        self.assertEqual((self.task, result), before)
        self.assertEqual(enriched["manual_cases"][0], existing)
        cases = [case for case in enriched["manual_cases"]
                 if case.get("rule_check_id") == self.check["check_id"]
                 and case.get("rule_check_scope") == self.check["scope"]]
        self.assertEqual(len(cases), 1)
        case = cases[0]
        self.assertTrue(case["required"])
        self.assertEqual(case["expected"], self.check["pass_criteria"])
        self.assertNotIn("passed", case)
        self.assertNotIn("evidence", case)
        self.assertEqual(server.ensure_rule_acceptance_cases(self.task, enriched), enriched)
        self.task["execution"]["result"] = enriched
        self.assertIn(case, device_acceptance.cases_for(self.task))
        self.assertFalse(self.task["verification"]["approved"])
        self.assertEqual(enriched["verification"], result["verification"])
        self.assertEqual(enriched["verification_history"], result["verification_history"])

    @unittest.skipUnless(rule_ui.NODE, "Node.js required")
    def test_ui_uses_effective_view_and_displays_unverified_deferral(self):
        self.authorize()
        self.task.update(stage="commit", ruleContractView=task_rules.view(self.task))
        self.task["execution"]["result"] = self.result([self.row()])
        original = copy.deepcopy(self.task)
        rule_ui.TaskRulesUiTests.setUpClass()
        renderer = rule_ui.TaskRulesUiTests()
        observed = renderer.evaluate(
            "(()=>{const before=JSON.stringify(task);render();return "
            "{html:stageContentEl.innerHTML,unchanged:before===JSON.stringify(task),requests};})()",
            task=self.task, stage="commit")
        self.assertIn("<stage-commit>", observed["html"])
        self.assertIn("运行验收", observed["html"])
        self.assertIn("已按用户要求改为提交后必验；未验证记录保留。", observed["html"])
        self.assertIn(self.amendment()["instruction"], observed["html"])
        self.assertIn("<td>必测</td>", observed["html"])
        self.assertNotIn("<td>实施检查", observed["html"])
        self.assertTrue(observed["unchanged"])
        self.assertEqual(observed["requests"], [])
        self.assertEqual(self.task, original)
        self.assertEqual(self.task["ruleContract"]["checks"][0]["phase"], "implementation")

    def test_business_targets_and_signature_follow_exact_timing_amendment(self):
        other = {**self.check, "scope": "另一条必须在提交前核实的路径"}
        self.approve([self.check, other])
        original = copy.deepcopy(self.task)
        original_signature = commit_business_recheck.signature(self.task)
        self.assertEqual(len(commit_business_recheck._targets(self.task)), 2)
        self.assertEqual(self.task, original)
        self.authorize()
        authorized = copy.deepcopy(self.task)
        self.assertEqual(commit_business_recheck._targets(self.task), [other])
        amended_signature = commit_business_recheck.signature(self.task)
        self.assertNotEqual(amended_signature, original_signature)
        self.assertEqual(self.task, authorized)
        self.task["checkTimingAmendments"][0]["instruction"] += " 保留验收证据。"
        self.assertNotEqual(commit_business_recheck.signature(self.task), amended_signature)
        self.task.pop("checkTimingAmendments")
        self.assertEqual(commit_business_recheck.signature(self.task), original_signature)
        self.assertEqual(len(commit_business_recheck._targets(self.task)), 2)

    def test_postcommit_required_case_must_actually_pass_before_acceptance(self):
        self.authorize()
        result = self.result([self.row()])
        result["manual_cases"] = [{"title": "补充观察", "required": False, "rule_ids": ["R-recovery"]}]
        self.task["execution"]["result"] = server.ensure_rule_acceptance_cases(self.task, result)
        self.task["execution"]["status"] = "complete"
        self.task.update(stage="verify", acceptancePlatforms=["ios"])
        self.task["git"].update(committed=True, commitId="a" * 40)
        self.assertEqual(server.required_manual_case_indexes(self.task), [1])
        preserved_result = copy.deepcopy(self.task["execution"]["result"])
        valid_row = {"index": 1, "status": "passed", "evidence": [{"type": "screenshot", "path": "fixture.png"}]}
        for label, required_rows, expected in (
            ("not run", [{**valid_row, "status": "not_run", "evidence": []}], False),
            ("failed", [{**valid_row, "status": "failed"}], False),
            ("missing case", [], False),
            ("no actual evidence", [{**valid_row, "evidence": []}], False),
            ("required case passed with evidence", [valid_row], True),
        ):
            with self.subTest(label=label):
                task = copy.deepcopy(self.task)
                # A claimed top-level pass and previous approval cannot hide an
                # unrun required case. The final row is a positive control only.
                task["verification"]["approved"] = True
                task["deviceAcceptance"] = {"runs": [{
                    "id": "isolated-device-run", "deviceKind": "real", "platform": "ios",
                    "commitId": task["git"]["commitId"], "caseDigest": device_acceptance.case_digest(task),
                    "status": "passed", "finishedAt": "2026-11-08T21:30:00+08:00",
                    "cases": [{"index": 0, "status": "passed", "evidence": []}, *copy.deepcopy(required_rows)],
                }]}
                with mock.patch.object(server, "require_knowledge_usage"), \
                        mock.patch.object(server, "complete_bugfix_cycle"):
                    device_acceptance.recompute(server, task)
                self.assertEqual(task["verification"]["approved"], expected)
                self.assertEqual(task["stage"], "bugfix" if expected else "verify")
                self.assertEqual(task["execution"]["result"], preserved_result)
                self.assertEqual(task["execution"]["result"]["verification"][0]["status"], "skipped")


if __name__ == "__main__":
    unittest.main()
