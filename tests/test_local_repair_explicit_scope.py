"""Explicit subsets use the normal HTTP controller and isolated checkout."""
import copy
import hashlib
import json
import unittest
from unittest import mock

import local_repair_dispatch as dispatch
import test_local_repair_dispatch as legacy
import test_review_before_required_reuse as contracts
import test_review_evidence_dispatch as review_fixture

server = legacy.server


class ExplicitLocalScopeTests(unittest.TestCase):
    setUp = legacy.LocalRepairDispatchTests.setUp
    issue = staticmethod(legacy.LocalRepairDispatchTests.issue)
    legacy_seed = legacy.LocalRepairDispatchTests.seed

    def bind(self, task):
        recheck = task["execution"]["blockerRecheck"]
        recheck["baseline"] = server.execution_recheck_context(task, server.git_status(self.fixture.repo))
        recheck["acceptedResultFingerprint"] = server.execution_result_fingerprint(task)
        dispatch.accept_binding(server.DEVICE_CONTROLLER, task,
            evidence=server.verification_evidence_context(task, self.fixture.repo, recheck["baseline"]),
            requirement=server.commit_business_recheck.requirement_revision(server.DEVICE_CONTROLLER, task))

    def seed(self, *, stopped=False):
        identity = self.legacy_seed(stopped=stopped)
        task = server.TASKS[identity]
        task["plan"]["markdown"] = "# Plan\n## Boundary Gate\nPASS\n"
        execution = task["execution"]
        if not stopped:
            execution["automaticRecovery"] = {"enabled": True, "generation": "source-generation",
                                               "status": "waiting_for_change"}
        recheck = execution["blockerRecheck"]
        recheck["requestFingerprint"] = "accepted-request"
        actions = {"owner": "控制台维护者按现有 PVP、Daily 业务 owner 实施最小 receipt 衔接，并复测立即退出、换局、重开和延后领取。",
                   "fixture": "控制台维护者先完成已批准范围内的 PVP、Daily 和主线 A 类 owner 衔接，再在同一候选重跑生存奖励恢复、双端广告和受影响旧回归。"}
        for field in ("result", "reportedResult"):
            for item in recheck[field]["checks"]:
                if item["id"] in actions:
                    item["next_action"] = actions[item["id"]]
                if item["id"] == "owner":
                    item["finding"] = "DailyMode.cs:120 仍缺已受理免播操作的持久化回执，进程退出后无法恢复该次选择。"
            recheck[field]["checks"].append(self.issue("device", "pending_verification", "真机覆盖升级后验收。"))
        recheck["blockers"] = [{"id": i["id"], "finding": i["finding"]} for i in recheck["result"]["checks"]]
        self.bind(task)
        if stopped:
            execution["evidenceReviewRuns"][-1]["candidate"]["context"] = copy.deepcopy(recheck["baseline"])
        return identity

    def choice(self, identity, ids=None):
        return {**self.fixture.choice(identity, "repair_local"), "issueIds": ["owner"] if ids is None else ids}

    def test_get_post_subset_reaches_writer_and_preserves_all_excluded_obligations(self):
        identity = self.seed()
        task = server.TASKS[identity]
        before, files = copy.deepcopy(task), self.fixture.disk_state()
        choices = server.get_task_copy(identity)["execution"]["recoveryChoices"]
        option = next(i for i in choices["options"] if i["id"] == "repair_local")
        self.assertEqual([i["id"] for i in option["candidates"]], ["owner", "fixture", "exception"])
        self.assertEqual(option["recommendedIssueIds"], ["exception"])
        self.assertEqual(task, before)
        self.assertEqual(self.fixture.disk_state(), files)
        note = "按既有修复授权只处理 owner；没有新增产品决定。"
        response = self.fixture.post(identity, {"recoveryChoice": self.choice(identity), "feedback": note})
        response.send_error_json.assert_not_called()
        execution = task["execution"]
        record = execution["localRepairDispatch"]
        self.assertEqual(record["issueIds"], ["owner"])
        self.assertEqual(record["sourceBinding"]["sourceGeneration"], "source-generation")
        self.assertNotEqual(record["generation"], "source-generation")
        self.assertEqual(record["generation"], execution["automaticRecovery"]["generation"])
        self.assertEqual(execution["localRepairDispatchHistory"][-1], record)
        event = task["userInputHistory"][-1]
        self.assertEqual((event["role"], event["source"], event["note"]), ("operator", "authorized_local_repair", note))
        self.assertEqual(json.loads(event["answers"]["repair_issue_ids"]), ["owner"])
        self.assertNotIn(note, [row["note"] for row in server.blocker_recovery.latest_user_inputs(task)])
        self.fixture.assert_failed_and_unapproved(identity, before)
        payload = self.fixture.quick_result()
        payload.update(outcome="completed", issues=[self.issue("fixture", "resolved", "Claimed done")])
        with mock.patch.object(server, "run_tracked_implementation", return_value=(payload, None,
                server.worktree_change_snapshot(self.fixture.repo), None)) as writer, \
                mock.patch.object(server, "run_review") as review:
            self.fixture.launch.call_args.args[2]()
        writer.assert_called_once()
        review.assert_not_called()
        expected = {i["id"]: i for i in before["execution"]["blockerRecheck"]["result"]["checks"] if i["id"] != "owner"}
        actual = {i["id"]: i for i in execution["result"]["issues"]}
        for key, value in expected.items():
            self.assertEqual(actual[key], value)
        self.assertFalse(task["verification"]["approved"])
        self.assertFalse(task["git"]["committed"])

    def test_no_automatic_matches_requires_explicit_ids_and_preserves_legacy_behavior(self):
        identity = self.seed()
        task = server.TASKS[identity]
        for key in ("result", "reportedResult"):
            task["execution"]["blockerRecheck"][key]["checks"][3]["next_action"] = "控制台维护者按当前 owner 落实衔接。"
        self.bind(task)
        self.assertIsNone(dispatch.scope(task))
        self.fixture.assert_rejected_without_mutation(identity, {"recoveryChoice": self.fixture.choice(identity, "repair_local"), "feedback": "继续"})
        response = self.fixture.post(identity, {"recoveryChoice": self.choice(identity, ["owner", "fixture"]), "feedback": "落实两项已授权缺陷。"})
        response.send_error_json.assert_not_called()
        self.assertEqual([i["id"] for i in task["execution"]["localRepairDispatch"]["issues"]], ["owner", "fixture"])

    def test_malformed_unknown_and_ineligible_ids_reject_atomically(self):
        identity = self.seed()
        for ids in ([], None, "owner", ["owner", "owner"], [" owner"], [1], [False], [""], ["missing"],
                    ["owner", "sdk-receipt"], ["device"], ["review-gap"]):
            with self.subTest(ids=ids):
                choice = {**self.fixture.choice(identity, "repair_local"), "issueIds": ids}
                self.fixture.assert_rejected_without_mutation(identity, {"recoveryChoice": choice, "feedback": "选择不等于通过"})
        for name in ("repair", "verify", "scope_check", "supplement"):
            self.fixture.assert_rejected_without_mutation(identity, {"recoveryChoice": {**self.fixture.choice(identity, name), "issueIds": ["owner"]}, "feedback": "继续"})

    def test_negative_classification_and_evidence_never_become_writable(self):
        identity = self.seed()
        original = copy.deepcopy(server.TASKS[identity])
        variants = [("status", "resolved"), ("status", "pending_verification"), ("status", "open"),
            ("evidence", []), ("evidence", ["仅待收集证据"]),
            ("next_action", "安排独立审查。"), ("next_action", "只读核对代码。"),
            ("next_action", "核实已有保存结果并记录证据。"), ("next_action", "控制台维护者接续返修的独立审查。"),
            ("next_action", "等待产品决定后实施衔接。"),
            ("next_action", "控制台维护者完成 owner 衔接，需要先 Review 通过。"),
            ("finding", "禁止修改原存档。"), ("finding", "等待外部资料。"),
            ("finding", "先处理 sdk-receipt 才可修改。"),
            ("finding", "Owner.cs:21 需要外部权限批准才可继续。"),
            ("finding", "Owner.cs:21 本地实现已完成，当前仅缺独立 Review 回执。")]
        for field, value in variants:
            for report_field in ("result", "reportedResult"):
                with self.subTest(field=field, value=value, report=report_field):
                    task = server.TASKS[identity] = copy.deepcopy(original)
                    task["execution"]["blockerRecheck"][report_field]["checks"][1][field] = value
                    self.bind(task)
                    self.fixture.assert_rejected_without_mutation(identity, {"recoveryChoice": self.choice(identity), "feedback": "继续"})

    def test_legacy_missing_binding_and_drift_reject_even_with_fresh_revision(self):
        identity = self.seed()
        original = copy.deepcopy(server.TASKS[identity])
        for drift in ("binding", "generation", "task", "run", "report", "dispatch", "consumed", "input", "result", "checks"):
            with self.subTest(drift=drift):
                task = server.TASKS[identity] = copy.deepcopy(original)
                recheck = task["execution"]["blockerRecheck"]
                if drift == "binding": recheck.pop("acceptanceBinding")
                elif drift == "generation": task["execution"]["automaticRecovery"]["generation"] = "another"
                elif drift == "task": task["id"] = "another-task"
                elif drift == "run": recheck["run"]["runId"] = "another-run"
                elif drift == "report": recheck["reportedResult"]["checks"][1]["evidence"] = ["different.cs:5"]
                elif drift == "dispatch": recheck["dispatch"] = {"issues": []}
                elif drift == "consumed": recheck["consumedAt"] = "already"
                elif drift == "input": task["userInputHistory"] = [{"role": "user", "note": "new rule", "time": "now"}]
                elif drift == "result": task["execution"]["result"]["summary"] = "other"
                elif drift == "checks": task["execution"].setdefault("checkResults", {})["items"] = [{"check_id": "new"}]
                choice = {"id": "repair_local", "revision": server.recovery_choices._revision(task), "issueIds": ["owner"]}
                self.fixture.assert_rejected_without_mutation(identity, {"recoveryChoice": choice, "feedback": "继续"})
                self.assertEqual(task.get("execution", {}).get("blockerRecheck", {}).get("acceptanceBinding"), recheck.get("acceptanceBinding"))

    def test_file_plan_and_external_material_drift_reject_before_recording_input(self):
        for kind in ("source", "plan", "material"):
            with self.subTest(kind=kind):
                identity = self.seed()
                task = server.TASKS[identity]
                material = self.fixture.root / "requirement.txt"
                material.write_text("approved requirement")
                task["source"] = {"type": "existing_file", "filePath": str(material)}
                self.bind(task)
                choice = self.choice(identity)
                path = {"source": self.fixture.repo / "feature.cs", "plan": self.fixture.repo / "plan.md", "material": material}[kind]
                path.write_text(path.read_text() + "\nchanged")
                self.fixture.assert_rejected_without_mutation(identity, {"recoveryChoice": choice, "feedback": "继续"})

    def test_current_state_and_cross_generation_stopping_review_remain_guarded(self):
        identity = self.seed(stopped=True)
        original = copy.deepcopy(server.TASKS[identity])
        for change in ("active", "queued", "committed", "approved", "archived", "plan", "worktree", "review"):
            task = server.TASKS[identity] = copy.deepcopy(original)
            choice = self.choice(identity)
            if change == "active": task["activeJob"] = "execution"
            elif change == "queued": task["jobState"] = "queued"
            elif change == "committed": task["git"]["committed"] = True
            elif change == "approved": task["verification"]["approved"] = True
            elif change == "archived": task["archivedAt"] = "now"
            elif change == "plan": task["plan"]["approved"] = False
            elif change == "worktree": task["worktree"]["status"] = "preparing"
            elif change == "review": task["execution"]["evidenceReviewRuns"][-1]["generation"] = "another"
            self.fixture.assert_rejected_without_mutation(identity, {"recoveryChoice": choice, "feedback": "继续"})
        task = server.TASKS[identity] = copy.deepcopy(original)
        response = self.fixture.post(identity, {"recoveryChoice": self.choice(identity), "feedback": "恢复明确本地修复"})
        response.send_error_json.assert_not_called()

    def test_later_accepted_independent_recheck_can_close_retained_issue(self):
        identity = self.seed()
        task = server.TASKS[identity]
        scope = dispatch.select(task, ["owner"])
        execution = task["execution"]
        execution["localRepairDispatch"] = {**scope, "generation": "source-generation"}
        recheck = execution["blockerRecheck"]
        for key in ("reportedResult", "result"):
            next(i for i in recheck[key]["checks"] if i["id"] == "fixture")["status"] = "resolved"
        dispatch.reconcile_retained(task)
        result = {"issues": []}
        dispatch.retain_open(task, result, c=server.DEVICE_CONTROLLER)
        self.assertEqual(next(i for i in result["issues"] if i["id"] == "fixture")["status"], "actionable")
        recheck["run"]["runId"] = "independent-new-recheck"
        self.bind(task)
        dispatch.reconcile_retained(task)
        result = {"issues": []}
        dispatch.retain_open(task, result, c=server.DEVICE_CONTROLLER)
        self.assertEqual(next(i for i in result["issues"] if i["id"] == "fixture")["status"], "resolved")
        self.assertEqual(next(i for i in result["issues"] if i["id"] == "sdk-receipt")["status"], "open")
        source = self.fixture.repo / "feature.cs"
        prior_source = source.read_text()
        source.write_text(prior_source + "// changed candidate\n")
        stale = {"issues": []}
        dispatch.retain_open(task, stale, c=server.DEVICE_CONTROLLER)
        self.assertEqual(next(i for i in stale["issues"] if i["id"] == "fixture")["status"], "actionable")
        source.write_text(prior_source)
        # New accepted negative evidence defeats the older resolved receipt.
        recheck["run"]["runId"] = "newer-negative-recheck"
        for key in ("reportedResult", "result"):
            next(i for i in recheck[key]["checks"] if i["id"] == "fixture")["status"] = "actionable"
        self.bind(task)
        dispatch.reconcile_retained(task)
        result = {"issues": []}
        dispatch.retain_open(task, result, c=server.DEVICE_CONTROLLER)
        self.assertEqual(next(i for i in result["issues"] if i["id"] == "fixture")["status"], "actionable")
        execution["automaticRecovery"]["generation"] = "another-generation"
        other = {"issues": []}
        dispatch.retain_open(task, other)
        self.assertEqual(other, {"issues": []})

    def configure_check(self, task, executor="local_check", status="failed"):
        task["source"] = {"type": "text", "text": "Preserve the saved operation"}
        proposal = contracts.ReviewBeforeRequiredReuseTests.proposal()
        proposal["checks"][0]["executor"] = executor
        server.task_rules.update_from_discussion(task, {"rule_contract": proposal}, "draft")
        server.task_rules.confirm(task, "approved")
        digest = server.task_rules.current_digest(task)
        task["plan"]["ruleContractDigest"] = digest
        execution = task["execution"]
        execution["result"].update(rule_contract_digest=digest, verification=[{
            "check_id": "save.recovery", "scope": "persistent journal and cursor",
            "check": "Required save behavior", "status": status, "command": "fixture-check",
            "evidence": "feature.cs:1 loses receipt", "result": "missing receipt"}])
        server.blocking_verification_checks(task, execution["result"])
        row = next(row for row in execution["checkResults"]["items"] if row.get("check_id") == "save.recovery")
        identity = row["recovery_issue_id"]
        recheck = execution["blockerRecheck"]
        for key in ("reportedResult", "result"):
            recheck[key]["rule_contract_digest"] = digest
            recheck[key]["checks"][1]["id"] = identity
        recheck["blockers"] = [{"id": i["id"], "finding": i["finding"]} for i in recheck["result"]["checks"]]
        recheck["dispatch"] = {"issues": [{"issueId": identity, "responsibility": "implementation",
            "nextStep": "repair", "check": {"check_id": "save.recovery", "scope": "persistent journal and cursor"}}]}
        self.bind(task)
        return identity

    def test_structured_check_owner_defeats_repair_wording_and_failed_local_check_is_eligible(self):
        for executor, status, allowed in (("local_check", "failed", True),
                                           ("local_check", "skipped", False),
                                           ("independent_review", "failed", False)):
            with self.subTest(executor=executor, status=status):
                identity = self.seed()
                task = server.TASKS[identity]
                issue_id = self.configure_check(task, executor, status)
                ids = [i["id"] for i in dispatch.explicit_candidates(task)]
                self.assertEqual(issue_id in ids, allowed)
                payload = {"recoveryChoice": self.choice(identity, [issue_id]), "feedback": "落实已授权缺陷"}
                if allowed:
                    self.fixture.post(identity, payload).send_error_json.assert_not_called()
                else:
                    self.fixture.assert_rejected_without_mutation(identity, payload)

    def test_scope_cannot_bypass_contract_drift_or_execution_entry_restrictions(self):
        identity = self.seed()
        task = server.TASKS[identity]
        issue_id = self.configure_check(task)
        choice = self.choice(identity, [issue_id])
        for extra in ({"resetSession": True}, {"connectionMode": "account"}, {"acceptanceFix": True},
                      {"images": [{"dataUrl": "invalid"}]}):
            self.fixture.assert_rejected_without_mutation(identity, {"recoveryChoice": choice, "feedback": "继续", **extra})
        with mock.patch.object(server, "checkout_execution_owner", return_value="another-task"):
            self.fixture.assert_rejected_without_mutation(identity, {"recoveryChoice": choice, "feedback": "继续"})
        task["ruleContract"]["checks"][0]["pass_criteria"] += " new rule"
        choice["revision"] = server.recovery_choices._revision(task)
        self.fixture.assert_rejected_without_mutation(identity, {"recoveryChoice": choice, "feedback": "继续"})

    def test_report_added_raw_and_legacy_review_aliases_cannot_be_selected(self):
        for alias_kind in ("raw", "legacy"):
            with self.subTest(alias=alias_kind):
                identity = self.seed()
                task = server.TASKS[identity]
                self.configure_check(task, "independent_review")
                row = next(row for row in task["execution"]["checkResults"]["items"] if row.get("check_id") == "save.recovery")
                finding = server.check_results.blocker_message(row)
                alias = "save.recovery" if alias_kind == "raw" else "legacy-" + hashlib.sha256(finding.encode()).hexdigest()[:20]
                issue = self.issue(alias, "actionable", "控制台维护者按现有 owner 实施最小衔接。")
                issue["finding"] = finding
                for field in ("reportedResult", "result"):
                    task["execution"]["blockerRecheck"][field]["checks"].append(copy.deepcopy(issue))
                self.bind(task)
                self.fixture.assert_rejected_without_mutation(identity, {"recoveryChoice": self.choice(identity, [alias]), "feedback": "继续"})

    def test_invalid_approved_saved_plan_cannot_get_explicit_authority(self):
        identity = self.seed()
        original = copy.deepcopy(server.TASKS[identity])
        for kind in ("missing", "conflicting", "invalid"):
            task = server.TASKS[identity] = copy.deepcopy(original)
            if kind == "missing": task["plan"].pop("markdown")
            elif kind == "conflicting": task["plan"]["result"]["markdown"] = "# Different approved scope"
            else: task["plan"]["markdown"] = 42
            self.bind(task)
            choice = {"id": "repair_local", "revision": server.recovery_choices._revision(task), "issueIds": ["owner"]}
            self.fixture.assert_rejected_without_mutation(identity, {"recoveryChoice": choice, "feedback": "继续"})

    def test_operator_selection_does_not_withdraw_a_user_scope_decision(self):
        identity = self.seed()
        task = server.TASKS[identity]
        task["execution"]["skillWarningScopeChoice"] = {"skillWarningDecision": {"user_input_id": "prior-user"}}
        self.bind(task)
        response = self.fixture.post(identity, {"recoveryChoice": self.choice(identity),
            "feedback": "维护者记录：先治理技能告警；本轮仅修复所选代码。"})
        response.send_error_json.assert_not_called()
        self.assertNotIn("withdrawnBy", task["execution"]["skillWarningScopeChoice"])
        self.assertEqual(task["userInputHistory"][-1]["role"], "operator")

    def test_real_recheck_acceptance_mints_binding_then_normal_post_uses_it(self):
        identity = self.fixture.seed()
        task = server.TASKS[identity]
        task["plan"]["markdown"] = "# Plan\n## Boundary Gate\nPASS\n"
        execution = task["execution"]
        execution.update(recheckBlockers=True, forceBlockerRecheck=True)
        execution["automaticRecovery"] = {"generation": "fresh-real-generation", "enabled": True, "status": "armed"}
        task["activeJob"] = "execution"
        task["jobState"] = "running"
        def model(*args, **kwargs):
            recheck = server.TASKS[identity]["execution"]["blockerRecheck"]
            checks = [self.issue(item["id"], "open", "保留外部验收条件。") for item in recheck["blockers"]]
            checks.append(self.issue("owner", "actionable", "控制台维护者按原业务 owner 实施 receipt 衔接。"))
            recheck["run"] = {"sessionSlot": "blockerRecheck", "runId": "real-fixture-run",
                              "threadId": "real-fixture-thread", "finishedAt": "now", "toolCompletions": 1}
            return {"can_continue": False, "summary": "One local defect and external obligations", "checks": checks}, "real-fixture-thread"
        with mock.patch.object(server, "CODEX_BIN", "/mock/codex"), \
                mock.patch.object(server, "run_codex_structured", side_effect=model):
            self.assertFalse(server.recheck_execution_blockers(identity, "保持原门禁并核对缺陷"))
        recheck = execution["blockerRecheck"]
        binding = recheck["acceptanceBinding"]
        self.assertEqual((binding["taskId"], binding["sourceGeneration"], binding["run"]["runId"]),
                         (identity, "fresh-real-generation", "real-fixture-run"))
        self.assertEqual(binding["acceptedResultFingerprint"], server.execution_result_fingerprint(task))
        task.update(activeJob=None, jobState="idle")
        choice = self.choice(identity)
        response = self.fixture.post(identity, {"recoveryChoice": choice, "feedback": "仅修复 owner"})
        response.send_error_json.assert_not_called()
        self.assertEqual(execution["localRepairDispatch"]["issueIds"], ["owner"])


class ExplicitRetentionReviewTests(unittest.TestCase):
    setUp = review_fixture.ReviewEvidenceTests.setUp
    tearDown = review_fixture.ReviewEvidenceTests.tearDown
    seed_execution_task = review_fixture.ReviewEvidenceTests.seed_execution_task
    quick_result = review_fixture.ReviewEvidenceTests.quick_result
    seed_gap = review_fixture.ReviewEvidenceTests.seed_gap
    seed = review_fixture.ReviewEvidenceTests.seed
    reviewer = review_fixture.ReviewEvidenceTests.reviewer

    def test_real_independent_receipt_closes_retained_review_but_not_external_issue(self):
        task, digest, scope = self.seed()
        execution = task["execution"]
        row = next(row for row in execution["checkResults"]["items"] if row.get("check_id") == "source-review")
        issue = legacy.LocalRepairDispatchTests.issue(row["recovery_issue_id"], "actionable", "安排独立审查。")
        external = legacy.LocalRepairDispatchTests.issue("external", "open", "等待外部收件凭证。")
        execution["result"]["issues"] = [copy.deepcopy(issue), copy.deepcopy(external)]
        execution["localRepairDispatch"] = {"selectionMode": "explicit",
            "generation": execution["automaticRecovery"]["generation"], "retainedIssues": [issue, external]}
        with mock.patch.object(server, "run_codex_structured", side_effect=self.reviewer(task, digest, scope)):
            self.assertTrue(review_fixture.dispatch.run(server, task["id"], execution["automaticRecovery"]["generation"]))
        result = {i["id"]: i for i in execution["result"]["issues"]}
        self.assertEqual(result[issue["id"]]["status"], "resolved")
        self.assertEqual(result["external"], external)
        source = self.repo / "feature.cs"
        previous = source.read_text()
        source.write_text(previous + "// new candidate\n")
        stale = {"issues": []}
        dispatch.retain_open(task, stale, c=server.DEVICE_CONTROLLER)
        self.assertEqual(next(i for i in stale["issues"] if i["id"] == issue["id"])["status"], "actionable")
        source.write_text(previous)
        server.execution_completion_blockers(task, execution["result"], server.worktree_change_snapshot(self.repo), [])
        self.assertEqual(next(i for i in execution["result"]["issues"] if i["id"] == issue["id"])["status"], "resolved")
        # A mismatched receipt must not release an author-supplied closure.
        execution["evidenceReviewRuns"][-1]["generation"] = "another-generation"
        dispatch.retain_open(task, execution["result"], c=server.DEVICE_CONTROLLER)
        self.assertEqual(next(i for i in execution["result"]["issues"] if i["id"] == issue["id"])["status"], "actionable")


if __name__ == "__main__":
    unittest.main()
