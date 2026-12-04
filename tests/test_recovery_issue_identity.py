"""Recovery aliases cannot erase a real failure or borrow another scope's pass."""
from __future__ import annotations

import copy
import unittest

import blocker_recovery
import check_results
import recovery_issue_identity as identities


class RecoveryIssueIdentityTests(unittest.TestCase):
    def setUp(self):
        self.row = {
            "check_id": "CHK-COUNTER", "scope": "Main", "check": "主线计数",
            "status": "skipped", "route": "blocking", "source": "required_contract",
            "reason": "已确认的必需检查尚无结果；未执行不代表通过。",
            "next_action": "实际核对主线计数边界", "evidence": [],
            "freshness": {"status": "missing", "reasons": ["missing"]},
            "binding": {"required": True, "phase": "implementation"},
            "record_id": "record-one",
        }

    def issue(self, identity=None, **changes):
        return {"id": identity or identities.check_identity("CHK-COUNTER", "Main"),
                "status": "actionable", "finding": "此前缺少主线计数证据", "evidence": [],
                "next_action": "补齐当前检查", **changes}

    def passed(self, **changes):
        return {**self.row, "status": "passed", "route": "passed", "source": "reported",
                "record_id": "actual-passed-record", "evidence": ["actual runner run-2: all assertions passed"],
                "freshness": {"status": "current", "reasons": []}, **changes}

    def test_exact_server_legacy_and_check_gap_aliases_coalesce_without_mutation(self):
        legacy = blocker_recovery.normalize_blockers([check_results.blocker_message(self.row)])[0]
        legacy.update(status="actionable", evidence=["original failure reference"])
        supplied = [legacy, self.issue()]
        original = copy.deepcopy((supplied, self.row))
        merged = blocker_recovery.reconcile_check_issues(supplied, [self.row])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["id"], identities.check_identity("CHK-COUNTER", "Main"))
        self.assertEqual(merged[0]["status"], "actionable")
        self.assertIn("original failure reference", merged[0]["evidence"])
        self.assertEqual((supplied, self.row), original)
        normalized = blocker_recovery.normalize_blockers(
            [check_results.blocker_message(self.row), self.issue()], check_rows=[self.row])
        self.assertEqual(len(normalized), 1)

    def test_raw_check_id_only_maps_when_server_finding_is_exact(self):
        matching = self.issue("CHK-COUNTER", finding=check_results.blocker_message(self.row))
        unrelated = self.issue("CHK-COUNTER", finding="计数实现还有新的真实缺陷")
        self.assertEqual(identities.reconcile([matching], [self.row])[0]["id"],
                         identities.check_identity("CHK-COUNTER", "Main"))
        self.assertEqual(identities.reconcile([unrelated], [self.row])[0]["id"], "CHK-COUNTER")
        duplicate_scope = {**self.row, "scope": "Daily"}
        self.assertEqual(identities.reconcile([matching], [self.row, duplicate_scope])[0]["id"],
                         identities.check_identity("CHK-COUNTER", "Main"))

    def test_reason_only_raw_id_cannot_borrow_another_historical_scopes_pass(self):
        old = self.issue("CHK-COUNTER", finding=self.row["reason"])
        for rows in ([self.row], [self.passed()], [self.passed(scope="Daily")],
                     [self.row, self.passed(scope="Daily")]):
            with self.subTest(rows=rows):
                normalized = identities.reconcile([old], rows, close_current=True)
                self.assertEqual(normalized, [old])

    def test_forged_model_resolution_cannot_close_current_failure(self):
        failure = {**self.row, "status": "failed", "source": "reported", "evidence": ["actual failure"]}
        forged = self.issue(status="resolved", evidence=["model claims everything passed"])
        result = identities.reconcile([forged], [failure], close_current=True)
        self.assertEqual(result[0]["status"], "actionable")
        self.assertEqual(failure["status"], "failed")

    def test_current_pass_closes_only_bound_check_issue_and_keeps_history_input(self):
        old = [self.issue(), self.issue("unrelated-defect", finding="真实运行缺陷仍需修复")]
        original = copy.deepcopy(old)
        result = identities.reconcile(old, [self.passed()], close_current=True)
        self.assertEqual([item["status"] for item in result], ["resolved", "actionable"])
        self.assertTrue(any("actual-passed-record" in value for value in result[0]["evidence"]))
        self.assertEqual(old, original)

    def test_old_scoped_server_message_does_not_guess_changed_reason_boundary(self):
        old = blocker_recovery.normalize_blockers([check_results.blocker_message(self.row)])[0]
        old["status"] = "actionable"
        result = identities.reconcile([old], [self.passed(reason="当前证据有效")], close_current=True)
        self.assertEqual(result[0]["id"], old["id"])
        self.assertEqual(result[0]["status"], "actionable")
        # A string already bound against its original ledger keeps that proof.
        bound = identities.reconcile([old], [self.row])
        result = identities.reconcile(bound, [self.passed(reason="当前证据有效")], close_current=True)
        self.assertEqual(result[0]["id"], identities.check_identity("CHK-COUNTER", "Main"))
        self.assertEqual(result[0]["status"], "resolved")
        # Similar wording with an extra scope component is a separate issue.
        other = blocker_recovery.normalize_blockers([
            check_results.blocker_message({**self.row, "scope": "Main and Daily"})])[0]
        other["status"] = "actionable"
        self.assertEqual(identities.reconcile([other], [self.passed()], close_current=True)[0]["status"], "actionable")

    def test_server_scope_prefix_with_reason_delimiter_cannot_close_another_scope(self):
        finding = check_results.blocker_message({**self.row, "scope": "Main；原因：Additional"})
        original = blocker_recovery.normalize_blockers([finding])
        self.assertEqual(blocker_recovery.normalize_blockers([finding], check_rows=[self.passed()]), original)
        issue = {**original[0], "status": "actionable"}
        self.assertEqual(identities.reconcile([issue], [self.passed()], close_current=True)[0], issue)

    def test_historical_explicit_check_scope_envelopes_use_exact_pair(self):
        for finding in ("CHK-COUNTER；scope=Main", "CHK-COUNTER；scope：Main；原因：" + self.row["reason"]):
            with self.subTest(finding=finding):
                issue = self.issue("legacy-original-id", finding=finding)
                mapped = identities.reconcile([issue], [self.row])
                self.assertEqual(mapped[0]["id"], identities.check_identity("CHK-COUNTER", "Main"))
                self.assertEqual(mapped[0]["status"], "actionable")
                # A historical mixed string can normalize even before it had an issue record.
                plain = blocker_recovery.normalize_blockers([finding], check_rows=[self.row])
                self.assertEqual(plain[0]["id"], mapped[0]["id"])

    def test_explicit_scope_alias_never_guesses_other_scope_or_independent_failure(self):
        finding = "CHK-COUNTER；scope=Main；原因：" + self.row["reason"]
        for rows in ([{**self.row, "scope": "Daily"}],
                     [self.row, {**self.row, "record_id": "independent-failure", "status": "failed"}]):
            with self.subTest(rows=rows):
                old = self.issue("legacy-original", finding=finding)
                self.assertEqual(identities.reconcile([old], rows)[0]["id"], old["id"])
        for old in (self.issue("BUG-UNRELATED", finding=finding),
                    self.issue("legacy-original", finding="发现另一个问题，参考 " + finding),
                    self.issue("legacy-original", finding="CHK-COUNTER；scope=MainExtended：不同完整范围")):
            with self.subTest(issue=old):
                self.assertEqual(identities.reconcile([old], [self.row], close_current=True)[0]["id"], old["id"])

    def test_scope_prefix_cannot_close_a_longer_historical_scope(self):
        for longer_scope in ("Main：Additional", "Main:Additional", "Main。Additional"):
            with self.subTest(scope=longer_scope):
                old = self.issue("legacy-original", finding=f"CHK-COUNTER；scope={longer_scope}：当前缺口仍存在。")
                result = identities.reconcile([old], [self.passed()], close_current=True)
                self.assertEqual(result[0]["id"], old["id"])
                self.assertEqual(result[0]["status"], "actionable")

    def test_unquoted_scope_and_free_reason_are_ambiguous_even_during_normalization(self):
        for finding in ("CHK-COUNTER；scope=Main：Additional", "CHK-COUNTER；scope=Main：当前证据仍为stale。",
                        "CHK-COUNTER；scope：Main。完整检查尚未完成。"):
            with self.subTest(finding=finding):
                original = blocker_recovery.normalize_blockers([finding])
                normalized = blocker_recovery.normalize_blockers([finding], check_rows=[self.passed()])
                self.assertEqual(normalized, original)
                issue = {**original[0], "status": "actionable"}
                result = identities.reconcile([issue], [self.passed()], close_current=True)
                self.assertEqual(result[0]["id"], issue["id"])
                self.assertEqual(result[0]["status"], "actionable")

    def test_skipped_and_stale_pass_share_obligation_but_real_failure_keeps_identity(self):
        stale = self.passed(route="blocking", record_id="old-pass", reason_category="stale_evidence",
                            freshness={"status": "stale"})
        rows = identities.annotate_rows([self.row, stale])
        expected = identities.check_identity("CHK-COUNTER", "Main")
        self.assertEqual([row["recovery_issue_id"] for row in rows], [expected, expected])
        self.assertEqual(len(rows), 2)
        failure = {**self.row, "status": "failed", "source": "reported", "record_id": "actual-failure",
                   "reason_category": "failed", "evidence": ["real failed assertion"]}
        mixed = identities.annotate_rows([*rows, failure])
        self.assertEqual(len({row["recovery_issue_id"] for row in mixed}), 2)
        self.assertNotEqual(mixed[2]["recovery_issue_id"], expected)
        claimed = self.issue(expected, status="resolved", evidence=["model claimed new pass"])
        mapped = identities.reconcile([claimed], mixed, close_current=True)
        self.assertEqual(mapped[0]["status"], "actionable")
        self.assertEqual(failure["status"], "failed")

    def test_stale_missing_or_unverified_pass_does_not_close(self):
        for row in [self.passed(freshness={"status": "stale"}), self.passed(evidence=[]),
                    self.passed(freshness={"status": "unknown"}), self.row,
                    self.passed(status="failed", source="reported", route="notice")]:
            with self.subTest(row=row):
                self.assertEqual(identities.reconcile([self.issue()], [row], close_current=True)[0]["status"],
                                 "actionable")

    def test_same_id_other_scope_and_scope_whitespace_cannot_supply_closure(self):
        for scope in ["Daily", " Main "]:
            with self.subTest(scope=scope):
                self.assertEqual(identities.reconcile([self.issue()], [self.passed(scope=scope)],
                                                     close_current=True)[0]["status"], "actionable")

    def test_independent_same_pair_failures_remain_separate_and_pass_cannot_cover_them(self):
        first = {**self.row, "status": "failed", "source": "reported", "evidence": ["failure 1"]}
        second = {**first, "record_id": "record-two", "evidence": ["failure 2"]}
        rows = identities.annotate_rows([first, second, self.passed()])
        self.assertEqual(len({row["recovery_issue_id"] for row in rows}), 3)
        issues = [self.issue(row["recovery_issue_id"], status="resolved", evidence=["forged"])
                  for row in rows]
        reconciled = identities.reconcile(issues, rows, close_current=True)
        self.assertEqual(len(reconciled), 3)
        self.assertEqual([item["status"] for item in reconciled[:2]], ["actionable", "actionable"])
        self.assertEqual([row["status"] for row in rows], ["failed", "failed", "passed"])

    def test_long_independent_record_ids_survive_completion_message_roundtrip(self):
        failure = {**self.row, "status": "failed", "source": "reported", "evidence": ["real failure"]}
        rows = identities.annotate_rows([failure, {**failure, "record_id": "second-failure-record"}])
        expected = [row["recovery_issue_id"] for row in rows]
        self.assertTrue(all(len(identity) > 100 for identity in expected))
        messages = [f"{identity}: independent failure {index}" for index, identity in enumerate(expected)]
        normalized = blocker_recovery.normalize_blockers(messages, check_rows=rows)
        self.assertEqual([item["id"] for item in normalized], expected)
        self.assertEqual(len(normalized), 2)
        self.assertEqual([row["status"] for row in rows], ["failed", "failed"])

    def test_unscoped_legacy_failure_only_maps_if_exact_unique_record(self):
        failure = {**self.row, "status": "failed", "source": "reported"}
        issue = blocker_recovery.normalize_blockers(["自动检查未通过：主线计数"])[0]
        self.assertEqual(identities.reconcile([issue], [failure])[0]["id"],
                         identities.check_identity("CHK-COUNTER", "Main"))
        scoped = {**failure, "scope": "Daily"}
        self.assertEqual(identities.reconcile([issue], [failure, scoped])[0]["id"], issue["id"])

    def test_orphan_suffixed_identity_closes_only_against_one_closeable_current_row(self):
        base = identities.check_identity("CHK-COUNTER", "Main")
        orphan = base + "-" + "a" * 64
        stale = self.issue(orphan, finding="此前缺少主线计数证据")
        # The exact historical record is gone, but one current row still owns
        # this check+scope and is closeable: bind the orphan to it, not guess.
        result = identities.reconcile([stale], [self.passed()], close_current=True)[0]
        self.assertEqual(result["id"], base)
        self.assertEqual(result["status"], "resolved")
        # Two current rows share the base identity: ambiguity is never resolved.
        blocked = {**self.row, "reason_category": "missing_result"}
        stale_pass = self.passed(freshness={"status": "stale"}, route="blocking",
                                 reason_category="stale_evidence")
        shared = identities.annotate_rows([blocked, stale_pass])
        self.assertEqual({row["recovery_issue_id"] for row in shared}, {base})
        ambiguous = identities.reconcile([stale], shared, close_current=True)[0]
        self.assertEqual(ambiguous["id"], orphan)
        self.assertNotEqual(ambiguous["status"], "resolved")
        # One unresolved row cannot be marked resolved by an orphan label.
        failure = {**self.row, "status": "failed", "source": "reported", "record_id": "record-two"}
        unresolved = identities.reconcile([stale], [failure], close_current=True)[0]
        self.assertNotEqual(unresolved["status"], "resolved")
        self.assertEqual(failure["status"], "failed")

    def test_suffixed_identity_is_not_rebound_to_a_different_check(self):
        orphan = identities.check_identity("CHK-OTHER", "Main") + "-" + "b" * 64
        stale = self.issue(orphan)
        result = identities.reconcile([stale], [self.passed()], close_current=True)[0]
        self.assertEqual(result["id"], orphan)
        self.assertNotEqual(result["status"], "resolved")

    def test_pending_acceptance_is_not_fabricated_as_check_closure(self):
        waiting = {**self.row, "route": "verification", "binding": {"phase": "acceptance"}}
        self.assertEqual(identities.reconcile([self.issue()], [waiting], close_current=True)[0]["status"], "actionable")

    def test_observed_failed_diagnostic_defers_only_the_exact_check_to_acceptance(self):
        row = self.passed(status="failed", route="verification", source="observed",
                          reason_category="pending_acceptance", next_action="真包覆盖升级并验证原进度。")
        message = identities.blocker_message(row)
        issue = self.issue(finding=message)
        original = copy.deepcopy((row, issue))
        routed = identities.reconcile([issue], [row], close_current=True)[0]
        self.assertEqual((routed["status"], routed["next_action"]), ("pending_verification", row["next_action"]))
        self.assertIn(row["evidence"][0], routed["evidence"])
        self.assertEqual((row, issue), original)
        for rows, finding in (([row], message + "；原存档已实测丢失"), ([dict(row, source="reported")], message),
                              ([dict(row, freshness={"status": "stale"})], message),
                              ([row, dict(row, route="blocking", record_id="other")], message)):
            with self.subTest(rows=rows, finding=finding):
                result = identities.reconcile([self.issue(finding=finding)], rows, close_current=True)
                self.assertEqual(result[0]["status"], "actionable")

    def test_server_observed_scope_notice_closes_only_recovery_issue_not_failed_record(self):
        notice = self.passed(status="failed", source="observed", route="notice")
        original = copy.deepcopy(notice)
        result = identities.reconcile([self.issue()], [notice], close_current=True)
        self.assertEqual(result[0]["status"], "resolved")
        self.assertEqual(notice, original)
        self.assertEqual(notice["status"], "failed")


if __name__ == "__main__":
    unittest.main()
