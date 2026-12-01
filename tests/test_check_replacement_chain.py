"""A passing endpoint cannot retire failures through an unproved approval chain."""
import copy
import unittest

import task_rules
import test_check_replacement_results as fixtures


class CheckReplacementChainTests(unittest.TestCase):
    for _name in ("approve", "receipt", "result", "build", "assert_old_blocks"):
        locals()[_name] = getattr(fixtures.CheckReplacementResultsTests, _name)

    def setUp(self):
        fixtures.CheckReplacementResultsTests.setUp(self)
        self.latest = {**self.new, "check_id": "price.latest", "scope": "最新价格口径",
                       "supersedes": [{"check_id": self.new["check_id"], "scope": self.new["scope"]}],
                       "change_reason": "用户批准第二次价格口径替代"}
        self.approve([self.latest])

    def chain_result(self):
        result = self.result(new=self.receipt(self.latest))
        result["verification"].insert(1, self.receipt(self.new, "failed", evidence="中间口径检查失败"))
        result["manual_cases"] = [{"title": "真实设备验收", "required": True, "rule_ids": ["R-price"]}]
        return result

    def rehash(self, snapshot):
        snapshot["digest"] = task_rules._content_digest(snapshot["rules"], snapshot["checks"])
        self.task["plan"]["ruleContractDigest"] = self.task["ruleContract"]["digest"]

    def assert_chain_blocks(self):
        projection = self.build(self.chain_result())
        self.assertEqual([row["route"] for row in projection["items"][:2]], ["blocking", "blocking"])
        self.assertFalse(projection["can_continue"])
        self.assertTrue(all("superseded_by" not in row for row in projection["items"][:2]))

    def test_complete_chain_retains_each_original_record_and_all_manual_obligations(self):
        result = self.chain_result()
        self.task["verification"] = {"approved": False, "checks": [False], "note": "等待设备"}
        projection = self.build(result)
        self.assertEqual([row["route"] for row in projection["items"]], ["notice", "notice", "passed"])
        self.assertEqual([row["status"] for row in projection["items"]], ["failed", "failed", "passed"])
        self.assertEqual([row["evidence"] for row in projection["items"][:2]],
                         [["原价格断言失败"], ["中间口径检查失败"]])
        chain = projection["items"][0]["superseded_by"]["approval_chain"]
        self.assertEqual([(edge["source_revision"], edge["approved_revision"]) for edge in chain], [(1, 2), (2, 3)])
        self.assertEqual([edge["from"]["check_id"] for edge in chain], ["price.original", "price.current"])
        self.assertEqual([edge["to"]["check_id"] for edge in chain], ["price.current", "price.latest"])
        self.assertEqual(projection["items"][1]["superseded_by"]["approval_chain"], chain[1:])
        self.assertEqual(projection["items"][0]["superseded_by"]["record_id"], projection["items"][2]["record_id"])
        self.assertFalse(self.task["verification"]["approved"])

    def test_every_edge_needs_approved_source_and_destination(self):
        before = copy.deepcopy(self.task)
        for index in (0, 1, 2):
            with self.subTest(draft_revision=index + 1):
                self.task = copy.deepcopy(before)
                snapshots = [*self.task["ruleContract"]["history"], self.task["ruleContract"]]
                snapshots[index]["status"] = "draft"
                snapshots[index].pop("confirmed_at", None)
                self.assert_chain_blocks()

    def test_missing_history_and_revision_gaps_cannot_be_reconstructed_from_names(self):
        before = copy.deepcopy(self.task)
        for index in (0, 1, None):
            with self.subTest(missing_revision=index):
                self.task = copy.deepcopy(before)
                if index is None:
                    self.task["ruleContract"]["history"] = []
                else:
                    self.task["ruleContract"]["history"].pop(index)
                self.assert_chain_blocks()

    def test_removed_middle_snapshot_with_renumbered_revision_still_lacks_source(self):
        self.task["ruleContract"]["history"].pop(1)
        self.task["ruleContract"]["revision"] = 2
        self.assertEqual(task_rules.validate_binding(self.task), [])
        self.assert_chain_blocks()

    def test_implausible_revision_does_not_allocate_or_infer_missing_history(self):
        self.task["ruleContract"]["revision"] = 10**20
        self.assert_chain_blocks()

    def test_missing_approval_timestamp_and_changed_digest_cannot_prove_history(self):
        before = copy.deepcopy(self.task)
        for revision in (0, 1, 2):
            for kind in ("timestamp", "digest"):
                with self.subTest(revision=revision, kind=kind):
                    self.task = copy.deepcopy(before)
                    snapshot = [*self.task["ruleContract"]["history"], self.task["ruleContract"]][revision]
                    if kind == "timestamp":
                        snapshot.pop("confirmed_at", None)
                    else:
                        snapshot["digest"] = "forged-content-digest"
                    self.assert_chain_blocks()

    def test_rehashed_phase_required_or_rule_coverage_downgrade_stays_blocking(self):
        before = copy.deepcopy(self.task)
        for revision in (1, 2):
            for field, value in (("phase", "acceptance"), ("required", False), ("rule_ids", ["R-other"])):
                with self.subTest(revision=revision, field=field):
                    self.task = copy.deepcopy(before)
                    snapshot = [*self.task["ruleContract"]["history"], self.task["ruleContract"]][revision]
                    snapshot["checks"][0][field] = value
                    if field == "rule_ids":
                        # Retain this extra rule in all subsequent snapshots so
                        # the ordinary rule loader remains valid. The new guard
                        # must catch lost check coverage even with valid digests.
                        for current in [*self.task["ruleContract"]["history"], self.task["ruleContract"]][revision:]:
                            current["rules"].append({**self.rule, "id": "R-other"})
                            self.rehash(current)
                    self.rehash(snapshot)
                    self.task["plan"]["ruleContractDigest"] = self.task["ruleContract"]["digest"]
                    self.assertEqual(task_rules.validate_binding(self.task), [])
                    self.assert_chain_blocks()

    def test_rehashed_branch_cycle_and_active_retired_identity_stay_blocking(self):
        before = copy.deepcopy(self.task)
        for kind in ("branch", "cycle", "active"):
            with self.subTest(kind=kind):
                self.task = copy.deepcopy(before)
                current = self.task["ruleContract"]
                if kind == "branch":
                    current["checks"][0]["supersedes"].append({"check_id": self.old["check_id"], "scope": self.old["scope"]})
                elif kind == "cycle":
                    current["checks"][0].update(check_id=self.old["check_id"], scope=self.old["scope"])
                else:
                    current["checks"].append(copy.deepcopy(self.old))
                self.rehash(current)
                self.assertEqual(task_rules.validate_binding(self.task), [])
                self.assert_chain_blocks()

    def test_later_approved_changes_cannot_weaken_an_existing_chain_endpoint(self):
        before = copy.deepcopy(self.task)
        for field, value in (("phase", "acceptance"), ("required", False), ("rule_ids", ["R-other"])):
            with self.subTest(field=field):
                self.task = copy.deepcopy(before)
                proposal = {"rules": [{**self.rule, "id": "R-other"}] if field == "rule_ids" else [],
                            "checks": [{**self.latest, field: value}]}
                task_rules.update_from_discussion(self.task, {"rule_contract": proposal}, "later")
                self.task["plan"]["ruleContractDigest"] = task_rules.plan_binding(self.task)
                task_rules.confirm(self.task, "later approval")
                self.assertEqual(task_rules.validate_binding(self.task), [])
                self.assert_chain_blocks()

    def test_history_cannot_drop_previously_approved_lineage_even_with_new_digests(self):
        middle = self.task["ruleContract"]["history"][1]
        middle["checks"][0].pop("supersedes")
        middle["checks"][0].pop("change_reason")
        self.rehash(middle)
        self.assertEqual(task_rules.validate_binding(self.task), [])
        self.assert_chain_blocks()

    def test_latest_evidence_must_be_current_and_unambiguous(self):
        for kind in ("source", "materials", "rules", "run", "failed", "missing", "duplicate", "scope"):
            with self.subTest(kind=kind):
                result = self.chain_result()
                latest = result["verification"][2]
                if kind in {"source", "materials", "rules", "run"}:
                    field = {"source": "source_revision", "materials": "reuse_context_revision",
                             "rules": "rule_contract_digest", "run": "run_id"}[kind]
                    latest["verification_context"][field] = "" if kind == "run" else "old-version"
                elif kind == "failed":
                    latest["status"] = "failed"
                elif kind == "missing":
                    result["verification"].pop()
                elif kind == "duplicate":
                    result["verification"].append(copy.deepcopy(latest))
                else:
                    latest["scope"] += " "
                projection = self.build(result)
                self.assertEqual([row["route"] for row in projection["items"][:2]], ["blocking", "blocking"])

    def test_draft_edits_do_not_replace_the_later_explicit_approval(self):
        self.task = {"id": "draft-before-approval"}
        self.approve([self.old])
        task_rules.update_from_discussion(self.task,
            {"rule_contract": {"rules": [self.rule], "checks": [self.new]}}, "draft")
        refined = {**self.new, "pass_criteria": "用户确认精确价格口径"}
        self.approve([refined])
        self.approve([self.latest])
        projection = self.build(self.chain_result())
        self.assertEqual([row["route"] for row in projection["items"]], ["notice", "notice", "passed"])
        chain = projection["items"][0]["superseded_by"]["approval_chain"]
        self.assertEqual([(edge["source_revision"], edge["approved_revision"]) for edge in chain], [(1, 3), (3, 4)])

    def test_repeated_same_id_scope_changes_remain_exact_and_do_not_merge_other_scopes(self):
        self.task = {"id": "same-id-chain"}
        self.new["check_id"] = self.latest["check_id"] = self.old["check_id"]
        self.latest["supersedes"][0]["check_id"] = self.old["check_id"]
        self.approve([self.old])
        self.approve([self.new])
        self.approve([self.latest])
        result = self.chain_result()
        result["verification"].append(self.receipt(self.old, "failed", scope=self.old["scope"] + " "))
        projection = self.build(result)
        self.assertEqual([row["route"] for row in projection["items"]],
                         ["notice", "notice", "passed", "blocking"])

    def test_approved_rule_rename_preserves_coverage_through_existing_rule_lineage(self):
        self.task = {"id": "rule-rename-during-replacement"}
        self.approve([self.old])
        self.rule = {**self.rule, "id": "R-price-new", "supersedes": ["R-price"], "source": "用户批准规则更名"}
        self.new["rule_ids"] = self.latest["rule_ids"] = ["R-price-new"]
        self.approve([self.new])
        self.approve([self.latest])
        projection = self.build(self.chain_result())
        self.assertEqual([row["route"] for row in projection["items"]], ["notice", "notice", "passed"])


if __name__ == "__main__":
    unittest.main()
