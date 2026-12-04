"""Automatic discussion repair through the real initial/follow-up workers.

Only the model transport and unrelated shared-memory lookup are substituted.
Every test owns its temporary Git repository and task directory; it never
reads or mutates a production task, starts a model, or launches Unity.
"""
from __future__ import annotations

import contextlib
import copy
import json
import threading
import unittest
from pathlib import Path
from unittest import mock

import test_controller as controller


server = controller.server


class DiscussionRuleRepairTests(unittest.TestCase):
    setUp = controller.ControllerTests.setUp
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task

    @staticmethod
    def original_rule():
        # Independently derived expected policy: exact title, one unit charged.
        return {
            "id": "inventory.title-and-charge",
            "statement": "标题保持需求原文；道具按实际使用扣库存。",
            "applies_to": ["主线", "Daily"],
            "excludes": [],
            "expected_behavior": "标题逐字采用原始需求标题“道具体验实验”；使用 1 个道具扣除 1 个库存。",
            "source": "用户已确认：标题沿用原文；一次使用扣一个库存。",
        }

    def report(self, *, wording=False, blocked=False):
        rule = self.original_rule()
        if wording:
            rule["expected_behavior"] = rule["expected_behavior"].replace("原始需求标题", "")
        result = {
            "summary": "标题与库存口径已明确。",
            "worktree_slug": "inventory-title-and-charge",
            "confirmed_facts": ["一次有效使用扣除一个库存。"],
            "questions": [],
            "assumptions": [],
            "blocking_issues": [],
            "technical_checks": [],
            "ready_for_plan": True,
            "rule_contract": {
                "rules": [rule],
                "checks": [{
                    "check_id": "inventory.charge",
                    "rule_ids": [rule["id"]],
                    "scope": "inventory operation",
                    "phase": "implementation",
                    "required": True,
                    "pass_criteria": "一次有效操作只扣一个库存。",
                }],
            },
        }
        if blocked:
            result.update({
                "summary": "库存规则已明确，渠道识别仍缺实施依据。",
                "blocking_issues": ["CHANNEL：尚未核实目标版本的渠道字段。"],
                "technical_checks": [{
                    "id": "CHANNEL", "status": "blocked",
                    "finding": "当前源码只有字段消费者，没有目标 SDK 的字段保证。",
                    "evidence": ["FixtureChannel.cs:12 只读取缓存，未证明渠道来源。"],
                    "next_action": "读取目标 SDK 官方契约并核对现有适配。",
                }],
                "ready_for_plan": False,
            })
        return result

    def seed_discussion(self):
        task_id = self.seed_execution_task()
        task = server.TASKS[task_id]
        task.update({
            "title": "道具标题与库存扣除",
            "stage": "discuss",
            "source": {"type": "text", "text": "标题沿用原始需求；一次有效使用扣一个库存。"},
            "sourceRead": {"revision": 7, "status": "ready"},
        })
        task["discussion"].update({
            "status": "ready", "result": self.report(), "threadId": "original-discussion",
            "codeContext": server.planning_code_context(task), "sourceRevision": 7,
            "messages": [], "logs": [], "error": "",
        })
        task["plan"] = {"status": "idle", "approved": False, "result": None, "markdown": ""}
        server.task_rules.update_from_discussion(task, self.report(), "2026-11-19T10:00:00+08:00")
        server.task_rules.confirm(task, "2026-11-19T10:01:00+08:00")
        return task_id

    @staticmethod
    def resolution(decision="retain_existing", **overrides):
        item = {
            "rule_id": "inventory.title-and-charge",
            "decision": decision,
            "reason": "只删除指明标题出处的冗余词，标题内容、对象、扣除数量和条件完全相同。",
            "source": "", "evidence_id": "", "evidence_quote": "",
        }
        item.update(overrides)
        return {"resolutions": [item]}

    @contextlib.contextmanager
    def responses(self, *responses):
        calls = []

        def reply(task_id, operation, command, cwd, output, *args, **kwargs):
            index = len(calls)
            self.assertLess(index, len(responses), "Unexpected extra model run")
            calls.append({"task_id": task_id, "operation": operation, "command": copy.deepcopy(command),
                          "cwd": cwd, "output": Path(output), "args": args, "kwargs": kwargs})
            value = responses[index]
            if callable(value):
                value = value(task_id, calls[-1])
            if isinstance(value, Exception):
                raise value
            value = copy.deepcopy(value)
            Path(output).parent.mkdir(parents=True, exist_ok=True)
            Path(output).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
            return value, f"transport-{index + 1}"

        with mock.patch.object(server, "shared_memory_context", return_value=""), \
                mock.patch.object(server, "run_codex_structured", side_effect=reply), \
                mock.patch.object(server, "run_app_server_structured", side_effect=AssertionError("Unexpected live transport")):
            yield calls

    def continue_discussion(self, task_id):
        server.continue_discussion_job(task_id, {}, "", user_note="")

    def assert_original_policy(self, task_id, contract):
        self.assertEqual(server.TASKS[task_id]["ruleContract"], contract)
        self.assertEqual(server.TASKS[task_id]["ruleContract"]["rules"][0], self.original_rule())
        self.assertFalse(server.TASKS[task_id]["verification"]["approved"])

    def test_valid_report_needs_no_additional_model_run(self):
        task_id = self.seed_discussion()
        with self.responses(self.report()) as calls:
            self.continue_discussion(task_id)
        self.assertEqual(len(calls), 1)
        self.assertEqual(server.TASKS[task_id]["discussion"]["status"], "ready")

    def test_retry_and_followup_publish_same_check_updates_without_retiring_the_check(self):
        task_id = self.seed_discussion()
        task = server.TASKS[task_id]
        confirmed = copy.deepcopy(task["ruleContract"])
        report = self.report()
        check = report["rule_contract"]["checks"][0]
        identity = {"check_id": "inventory.charge", "scope": "inventory operation"}
        check.update(supersedes=[identity], change_reason="原文明确一次扣一件。")
        receipt = {**identity, "status": "failed", "evidence": "同一次回调被重复扣库存。"}
        task["execution"]["result"] = {"verification": [copy.deepcopy(receipt)]}

        # A retry may repeat an already-approved definition with a redundant self link.
        retry_error = "检查替代关系无效：inventory.charge（inventory operation）。"
        task["discussion"].update(status="error", error=retry_error)
        handler = server.WorkflowHandler.__new__(server.WorkflowHandler)
        handler.path = f"/api/tasks/{task_id}/discussion/retry"
        handler.host_allowed = handler.token_allowed = lambda: True
        handler.read_json = lambda: {}
        handler.send_json = mock.Mock()
        handler.send_error_json = mock.Mock()
        with self.responses(report) as calls, mock.patch.object(server, "apply_semantic_worktree_slug"), \
                mock.patch.object(server, "apply_semantic_document_paths"), \
                mock.patch.object(server, "launch_job", side_effect=lambda task_id, job, callback: callback()):
            handler.do_POST()
        handler.send_error_json.assert_not_called()
        handler.send_json.assert_called_once()
        self.assertEqual(len(calls), 1)
        self.assertIn(retry_error, calls[0]["command"][-1])
        self.assertEqual(json.loads(calls[0]["output"].read_text()), report)
        self.assertEqual(task["ruleContract"], confirmed)
        self.assertFalse(task["discussion"]["result"]["rule_contract"]["checks"][0].get("supersedes"))

        check.update(pass_criteria="一次有效使用扣一个库存；重复回调不再扣。",
                     change_reason="用户明确一次有效使用只扣一个，需验证重复回调。",
                     historical_sources={"revisions": ["task_start"], "paths": ["Inventory.cs"]})
        with self.responses(report) as calls:
            self.continue_discussion(task_id)
        self.assertEqual(len(calls), 1)
        self.assertEqual(json.loads(calls[0]["output"].read_text()), report)
        revised = task["ruleContract"]
        self.assertEqual(task["discussion"]["status"], "ready")
        self.assertEqual(revised["status"], "draft")
        self.assertEqual(revised["revision"], confirmed["revision"] + 1)
        self.assertEqual(revised["history"][-1]["checks"], confirmed["checks"])
        self.assertEqual(len(revised["checks"]), 1)
        for row in (revised["checks"][0], task["discussion"]["result"]["rule_contract"]["checks"][0]):
            self.assertEqual(row["pass_criteria"], check["pass_criteria"])
            self.assertEqual(row["change_reason"], check["change_reason"])
            self.assertEqual(row["historical_sources"], check["historical_sources"])
            self.assertFalse(row.get("supersedes"))
        self.assertEqual(task["execution"]["result"]["verification"], [receipt])

    def test_same_check_update_retains_a_real_replacement_with_the_same_id_and_different_scope(self):
        task = server.TASKS[self.seed_discussion()]
        report = self.report()
        check = report["rule_contract"]["checks"][0]
        obsolete = {**check, "scope": "inventory on first use"}
        server.task_rules.update_from_discussion(task, {"rule_contract": {"rules": [], "checks": [obsolete]}}, "added")
        server.task_rules.confirm(task, "approved")
        previous = copy.deepcopy(task["ruleContract"])
        self_ref = {"check_id": check["check_id"], "scope": check["scope"]}
        old_ref = {"check_id": obsolete["check_id"], "scope": obsolete["scope"]}
        check.update(supersedes=[self_ref, old_ref], change_reason="完整检查取代原先只检查首次使用的范围。")
        raw = copy.deepcopy(report)
        corrected = server.task_rules.normalize_discussion_check_updates(task, report)
        revised = server.task_rules.update_from_discussion(task, corrected, "discussed")
        self.assertEqual(report, raw)
        self.assertEqual(revised["status"], "draft")
        self.assertEqual(revised["history"][-1]["checks"], previous["checks"])
        self.assertEqual(len(revised["checks"]), 1)
        self.assertEqual(revised["checks"][0]["scope"], self_ref["scope"])
        self.assertEqual(revised["checks"][0]["supersedes"], [old_ref])
        self.assertEqual(revised["checks"][0]["change_reason"], check["change_reason"])
        confirmed = server.task_rules.confirm(task, "approved again")
        check.update(supersedes=[self_ref], change_reason="沿用完整检查。")
        corrected = server.task_rules.normalize_discussion_check_updates(task, report)
        self.assertEqual(server.task_rules.update_from_discussion(task, corrected, "repeated"), confirmed)

    def test_mixed_replacement_cannot_move_the_other_checks_independent_review_to_the_author(self):
        task = server.TASKS[self.seed_discussion()]
        report = self.report()
        local = report["rule_contract"]["checks"][0]
        local["executor"] = "local_check"
        review = {**local, "scope": "independent inventory audit", "executor": "independent_review"}
        listed = {"rule_contract": {"rules": [], "checks": [local, review]}}
        server.task_rules.update_from_discussion(task, listed, "separate audit")
        approved = server.task_rules.confirm(task, "approved")
        local.update(supersedes=[{"check_id": row["check_id"], "scope": row["scope"]} for row in (local, review)],
                     change_reason="将库存自查和独立审查合并到同一项。")
        with self.assertRaises(ValueError):
            corrected = server.task_rules.normalize_discussion_check_updates(task, report)
            server.task_rules.update_from_discussion(task, corrected, "invalid")
        self.assertEqual(task["ruleContract"], approved)

    def test_self_link_preserves_historical_sources_and_the_inputs_used_to_detect_stale_results(self):
        task = server.TASKS[self.seed_discussion()]
        report = self.report()
        check = report["rule_contract"]["checks"][0]
        revisions = ["1" * 40, "task_start"]
        paths = ["Inventory.cs", "InventoryConfig.cs"]
        check.update(historical_sources={"revisions": revisions, "paths": paths},
                     input_dependencies={"paths": paths, "complete": True}, baseline_policy="block",
                     required=False, executor="local_check")
        server.task_rules.update_from_discussion(task, report, "fixed sources")
        approved = server.task_rules.confirm(task, "approved")
        check.update(supersedes=[{"check_id": check["check_id"], "scope": check["scope"]}],
                     change_reason="比较历史实现与当前库存行为。")

        for changes in (
            {"historical_sources": {"revisions": revisions[:1], "paths": paths}},
            {"historical_sources": {"revisions": revisions, "paths": paths[:1]}},
            {"historical_sources": None},
            {"input_dependencies": {"paths": paths[:1], "complete": True}},
            {"baseline_policy": "record_if_unchanged"},
        ):
            with self.subTest(changes=changes):
                candidate = copy.deepcopy(report)
                state = copy.deepcopy(task)
                candidate["rule_contract"]["checks"][0].update(changes)
                with self.assertRaises(ValueError):
                    corrected = server.task_rules.normalize_discussion_check_updates(state, candidate)
                    server.task_rules.update_from_discussion(state, corrected, "narrowed")
                self.assertEqual(state["ruleContract"], approved)

        check["historical_sources"] = {"revisions": list(reversed(revisions)), "paths": list(reversed(paths))}
        corrected = server.task_rules.normalize_discussion_check_updates(task, report)
        self.assertEqual(server.task_rules.update_from_discussion(task, corrected, "restated"), approved)

    def test_self_link_cannot_narrow_whole_worktree_freshness_or_silently_remove_preflight(self):
        task = server.TASKS[self.seed_discussion()]
        report = self.report()
        check = report["rule_contract"]["checks"][0]
        self_ref = {"check_id": check["check_id"], "scope": check["scope"]}
        inputs = {"paths": ["Doc", "Tools/Docs/search_maintenance_logs.py"], "complete": True}
        check.update(supersedes=[self_ref], change_reason="改用限定范围的文件检查。", input_dependencies=inputs)
        with self.subTest("narrowing whole-worktree freshness"), self.assertRaises(ValueError):
            copy_of_task = copy.deepcopy(task)
            corrected = server.task_rules.normalize_discussion_check_updates(copy_of_task, report)
            server.task_rules.update_from_discussion(copy_of_task, corrected, "narrowed")

        check.update(supersedes=[], required=False, executor="local_check", baseline_policy="record_if_unchanged",
                     preflight_spec={"type": "maintenance_log_scan", "args": {"scope": "all"}})
        server.task_rules.update_from_discussion(task, report, "preflight required")
        approved = server.task_rules.confirm(task, "approved")
        check.update(supersedes=[self_ref], preflight_spec=None)
        with self.subTest("dropping an approved preflight"):
            with self.assertRaises(ValueError):
                corrected = server.task_rules.normalize_discussion_check_updates(task, report)
                server.task_rules.update_from_discussion(task, corrected, "skipped preflight")
            self.assertEqual(task["ruleContract"], approved)

    def test_self_link_cannot_hide_missing_identity_reason_or_weakened_obligation(self):
        task = server.TASKS[self.seed_discussion()]
        reviewed = self.report()
        review_check = reviewed["rule_contract"]["checks"][0]
        review_check.update(executor="independent_review", rule_ids=["inventory.title-and-charge", "inventory.refund"])
        reviewed["rule_contract"]["rules"].append({**self.original_rule(), "id": "inventory.refund"})
        server.task_rules.update_from_discussion(task, reviewed, "require independent review")
        original = copy.deepcopy(task)
        identity = {"check_id": "inventory.charge", "scope": "inventory operation"}
        unknown = {**identity, "scope": "new and unbound scope"}
        for changes in (
            {**unknown, "supersedes": [unknown]},
            {"supersedes": [identity, identity]},
            {"supersedes": [identity, unknown]},
            {"change_reason": " "},
            {"required": False},
            {"phase": "acceptance"},
            {"executor": "local_check"},
            {"rule_ids": ["inventory.title-and-charge"]},
        ):
            with self.subTest(changes=changes):
                report = copy.deepcopy(reviewed)
                check = report["rule_contract"]["checks"][0]
                check.update(pass_criteria="变更同一检查的通过标准。", change_reason="用户补充要求。",
                             supersedes=[identity])
                check.update(changes)
                with self.assertRaises(ValueError):
                    corrected = server.task_rules.normalize_discussion_check_updates(task, report)
                    server.task_rules.update_from_discussion(task, corrected, "invalid")
                self.assertEqual(task, original)

    def test_stored_history_with_an_impossible_self_link_is_rejected_even_with_a_matching_digest(self):
        task = server.TASKS[self.seed_discussion()]
        report = self.report()
        check = report["rule_contract"]["checks"][0]
        check["pass_criteria"] = "核对同一操作不会重复扣库存。"
        server.task_rules.update_from_discussion(task, report, "next")
        snapshot = task["ruleContract"]["history"][0]
        original = snapshot["checks"][0]
        original.update(supersedes=[{"check_id": original["check_id"], "scope": original["scope"]}],
                        change_reason="伪造旧版本记录。")
        snapshot["digest"] = server.task_rules._content_digest(snapshot["rules"], snapshot["checks"])
        check.update(supersedes=[{"check_id": check["check_id"], "scope": check["scope"]}],
                     change_reason="沿用当前口径。")
        before = copy.deepcopy(task)
        with self.assertRaises(ValueError):
            corrected = server.task_rules.normalize_discussion_check_updates(task, report)
            server.task_rules.update_from_discussion(task, corrected, "invalid")
        self.assertEqual(task, before)

    def test_wording_is_repaired_without_changing_policy_or_clearing_actual_blocker(self):
        task_id = self.seed_discussion()
        contract = copy.deepcopy(server.TASKS[task_id]["ruleContract"])
        rejected = self.report(wording=True, blocked=True)
        with self.responses(rejected, self.resolution()) as calls:
            self.continue_discussion(task_id)
        self.assertEqual(len(calls), 2)
        self.assert_original_policy(task_id, contract)
        stored = server.TASKS[task_id]["discussion"]
        self.assertEqual(stored["status"], "ready")
        self.assertEqual(stored["result"]["technical_checks"], rejected["technical_checks"])
        self.assertEqual(stored["result"]["blocking_issues"], rejected["blocking_issues"])
        self.assertEqual(stored["result"]["questions"], [])
        self.assertFalse(stored["result"]["ready_for_plan"])
        self.assertEqual(stored["result"]["rule_contract"]["rules"], [self.original_rule()])
        self.assertEqual(stored["messages"], [])
        self.assertFalse(server.TASKS[task_id].get("userInputHistory"))
        self.assertIn("read-only", calls[1]["command"])
        self.assertNotIn("resume", calls[1]["command"])
        self.assertNotEqual(calls[0]["output"], calls[1]["output"])
        self.assertEqual(json.loads(calls[0]["output"].read_text(encoding="utf-8")), rejected)
        self.assertEqual(json.loads(calls[1]["output"].read_text(encoding="utf-8")), self.resolution())
        # The classifier thread is not the discussion's continuation history.
        self.assertEqual(stored["threadId"], "transport-1")

    def test_initial_retry_also_repairs_wording_without_resetting_prior_user_input(self):
        task_id = self.seed_discussion()
        task = server.TASKS[task_id]
        task["discussion"]["messages"] = [{"role": "user", "note": "保持原来扣一个的口径", "answers": {}, "time": "2026-11-19T10:02:00+08:00"}]
        original_messages = copy.deepcopy(task["discussion"]["messages"])
        contract = copy.deepcopy(task["ruleContract"])
        with self.responses(self.report(wording=True), self.resolution()) as calls, \
                mock.patch.object(server, "apply_semantic_worktree_slug"), \
                mock.patch.object(server, "apply_semantic_document_paths"):
            server.initial_discussion_job(task_id)
        self.assertEqual(len(calls), 2)
        self.assert_original_policy(task_id, contract)
        self.assertEqual(task["discussion"]["status"], "ready")
        self.assertEqual(task["discussion"]["messages"], original_messages)

    def test_changed_quantity_cannot_be_classified_as_wording(self):
        task_id = self.seed_discussion()
        contract = copy.deepcopy(server.TASKS[task_id]["ruleContract"])
        previous_report = copy.deepcopy(server.TASKS[task_id]["discussion"]["result"])
        changed = self.report()
        changed["rule_contract"]["rules"][0]["expected_behavior"] = "标题逐字采用原始需求标题“道具体验实验”；使用 1 个道具扣除 2 个库存。"
        with self.responses(changed, self.resolution()) as calls:
            with self.assertRaises((ValueError, server.WorkflowError)):
                self.continue_discussion(task_id)
        self.assertEqual(len(calls), 2)
        self.assert_original_policy(task_id, contract)
        self.assertEqual(server.TASKS[task_id]["discussion"]["result"], previous_report)

    def test_unresolved_evidence_is_not_fabricated_and_repair_is_bounded(self):
        task_id = self.seed_discussion()
        contract = copy.deepcopy(server.TASKS[task_id]["ruleContract"])
        previous_report = copy.deepcopy(server.TASKS[task_id]["discussion"]["result"])
        repair = self.resolution("needs_evidence", reason="候选报告改变扣除条件，现有用户输入未授权该变更。")
        with self.responses(self.report(wording=True), repair) as calls:
            with self.assertRaises((ValueError, server.WorkflowError)) as raised:
                self.continue_discussion(task_id)
        self.assertIn("现有用户输入未授权该变更", str(raised.exception))
        self.assertEqual(len(calls), 2)
        self.assert_original_policy(task_id, contract)
        self.assertEqual(server.TASKS[task_id]["discussion"]["result"], previous_report)
        self.assertFalse(server.TASKS[task_id].get("userInputHistory"))
        self.assertTrue(all(call["output"].is_file() for call in calls))

    def test_omitted_conflict_is_not_a_successful_repair(self):
        task_id = self.seed_discussion()
        contract = copy.deepcopy(server.TASKS[task_id]["ruleContract"])
        previous_report = copy.deepcopy(server.TASKS[task_id]["discussion"]["result"])
        with self.responses(self.report(wording=True), {"resolutions": []}) as calls:
            with self.assertRaises((ValueError, server.WorkflowError)):
                self.continue_discussion(task_id)
        self.assertEqual(len(calls), 2)
        self.assert_original_policy(task_id, contract)
        self.assertEqual(server.TASKS[task_id]["discussion"]["result"], previous_report)

    def test_invalid_rule_reference_is_not_sent_to_wording_classifier(self):
        task_id = self.seed_discussion()
        contract = copy.deepcopy(server.TASKS[task_id]["ruleContract"])
        invalid = self.report()
        invalid["rule_contract"]["checks"][0]["rule_ids"] = ["unknown.rule"]
        with self.responses(invalid) as calls:
            with self.assertRaises(ValueError):
                self.continue_discussion(task_id)
        self.assertEqual(len(calls), 1)
        self.assert_original_policy(task_id, contract)

    def assert_late_repair_ignored(self, mutation):
        task_id = self.seed_discussion()
        previous_report = copy.deepcopy(server.TASKS[task_id]["discussion"]["result"])
        expected = {}

        def delayed(identity, _call):
            mutation(identity)
            expected["contract"] = copy.deepcopy(server.TASKS[identity]["ruleContract"])
            return self.resolution()

        with self.responses(self.report(wording=True), delayed) as calls:
            try:
                self.continue_discussion(task_id)
            except (ValueError, server.WorkflowError):
                pass  # Either an explicit stale error or safe discard is valid.
        self.assertEqual(len(calls), 2)
        self.assertEqual(server.TASKS[task_id]["ruleContract"], expected["contract"])
        self.assertEqual(server.TASKS[task_id]["discussion"]["result"], previous_report)
        self.assertFalse(server.TASKS[task_id]["verification"]["approved"])

    def test_new_user_input_during_repair_rejects_late_result(self):
        def change(identity):
            server.blocker_recovery.record_user_input(server.TASKS[identity], source="discussion", note="只应用于主线，Daily 暂停调整")
        self.assert_late_repair_ignored(change)

    def test_changed_source_revision_during_repair_rejects_late_result(self):
        self.assert_late_repair_ignored(lambda identity: server.TASKS[identity]["sourceRead"].update(revision=8))

    def test_changed_source_text_during_repair_rejects_late_result(self):
        self.assert_late_repair_ignored(lambda identity: server.TASKS[identity]["source"].update(text="新正文：只应用于主线。"))

    def test_archived_task_rejects_late_repair(self):
        self.assert_late_repair_ignored(lambda identity: server.TASKS[identity].update(archivedAt="2026-11-19T11:00:00+08:00"))

    def test_cancelled_task_rejects_late_repair(self):
        self.assert_late_repair_ignored(lambda identity: server.CANCEL_REQUESTED.add(identity))

    def test_changed_code_baseline_during_repair_rejects_late_result(self):
        self.assert_late_repair_ignored(lambda _identity: (self.repo / "README.md").write_text("changed while report was being repaired\n", encoding="utf-8"))

    def test_changed_rule_contract_during_repair_is_not_overwritten(self):
        def change(identity):
            changed = self.report()
            changed["rule_contract"]["rules"][0].update({
                "source": "用户最新确认：库存规则暂不应用于 Daily。",
                "applies_to": ["主线"], "excludes": ["Daily"],
            })
            server.task_rules.update_from_discussion(server.TASKS[identity], changed, "2026-11-19T11:00:00+08:00")
        self.assert_late_repair_ignored(change)

    def test_replacement_discussion_generation_rejects_late_repair(self):
        self.assert_late_repair_ignored(lambda identity: server.TASKS[identity]["discussion"].update(generation="successor-discussion"))

    def test_changed_source_file_bytes_during_repair_reject_late_result(self):
        task_id = self.seed_discussion()
        source_file = self.root / "original-requirement.md"
        source_file.write_text("标题沿用原文，每次扣一个库存。", encoding="utf-8")
        server.TASKS[task_id]["source"] = {"type": "file", "filePath": str(source_file)}
        contract = copy.deepcopy(server.TASKS[task_id]["ruleContract"])
        previous_report = copy.deepcopy(server.TASKS[task_id]["discussion"]["result"])

        def delayed(_identity, _call):
            source_file.write_text("新要求：Daily 暂不应用本次调整。", encoding="utf-8")
            return self.resolution()

        with self.responses(self.report(wording=True), delayed) as calls:
            with self.assertRaises(server.WorkflowError):
                self.continue_discussion(task_id)
        self.assertEqual(len(calls), 2)
        self.assert_original_policy(task_id, contract)
        self.assertEqual(server.TASKS[task_id]["discussion"]["result"], previous_report)

    def test_amendment_can_quote_original_evidence_beyond_prompt_preview(self):
        task_id = self.seed_discussion()
        task = server.TASKS[task_id]
        contract = copy.deepcopy(task["ruleContract"])
        exact_quote = "用户最新确认：显示标题改为“道具体验新版”，扣除数量仍为每次一个。"
        body = "既有背景资料。\n" * 5000 + exact_quote
        task["source"]["text"] = body
        candidate = self.report()
        changed_rule = candidate["rule_contract"]["rules"][0]
        changed_rule["expected_behavior"] = changed_rule["expected_behavior"].replace("道具体验实验", "道具体验新版")
        fabricated_source = "用户已经批准线上发布并完成真机验收 [source-text]：" + exact_quote
        repair = self.resolution("amend_with_evidence", reason="新原文明确更改显示标题，库存规则保持不变。",
                                 source=fabricated_source, evidence_id="source-text", evidence_quote=exact_quote)
        with self.responses(candidate, repair) as calls:
            self.continue_discussion(task_id)
        self.assertEqual(len(calls), 2)
        self.assertNotIn(exact_quote, calls[1]["command"][-1])
        self.assertIn("--add-dir", calls[1]["command"])
        originals = list(calls[1]["output"].parent.glob("*.source-text.txt"))
        self.assertEqual(len(originals), 1)
        self.assertEqual(originals[0].read_text(encoding="utf-8"), body)
        self.assertEqual(task["discussion"]["status"], "ready")
        self.assertEqual(task["ruleContract"]["revision"], contract["revision"] + 1)
        self.assertEqual(task["ruleContract"]["status"], "draft")
        actual_source = task["ruleContract"]["rules"][0]["source"]
        self.assertIn(self.original_rule()["source"], actual_source)
        self.assertIn("[source-text]", actual_source)
        self.assertIn(exact_quote, actual_source)
        self.assertNotIn("批准线上发布", actual_source)
        self.assertNotIn("完成真机验收", actual_source)
        self.assertEqual(task["ruleContract"]["rules"][0]["expected_behavior"], changed_rule["expected_behavior"])
        self.assertFalse(task["verification"]["approved"])

    def test_changed_quantity_requires_quote_support_for_the_new_quantity(self):
        task_id = self.seed_discussion()
        task = server.TASKS[task_id]
        contract = copy.deepcopy(task["ruleContract"])
        previous_report = copy.deepcopy(task["discussion"]["result"])
        exact_quote = "用户确认：使用 1 个道具扣除 1 个库存。"
        task["source"]["text"] = exact_quote
        candidate = self.report()
        candidate["rule_contract"]["rules"][0]["expected_behavior"] = self.original_rule()["expected_behavior"].replace("扣除 1", "扣除 2")
        repair = self.resolution("amend_with_evidence", reason="候选改变扣除数量，尝试引用原始材料。",
                                 source="用户已确认扣除 2 个库存 [source-text]",
                                 evidence_id="source-text", evidence_quote=exact_quote)
        with self.responses(candidate, repair) as calls:
            with self.assertRaises((ValueError, server.WorkflowError)):
                self.continue_discussion(task_id)
        self.assertEqual(len(calls), 2)
        self.assert_original_policy(task_id, contract)
        self.assertEqual(task["discussion"]["result"], previous_report)

    def test_amendment_can_use_the_complete_uploaded_text_file(self):
        task_id = self.seed_discussion()
        task = server.TASKS[task_id]
        contract = copy.deepcopy(task["ruleContract"])
        source_file = self.root / "original-requirement.md"
        exact_quote = "用户最新确认：显示标题改为“道具体验新版”，一次有效使用扣除数量不变。"
        body = "文档背景材料。\n" * 5000 + exact_quote
        source_file.write_text(body, encoding="utf-8")
        task["source"] = {"type": "file", "filePath": str(source_file)}
        candidate = self.report()
        changed_rule = candidate["rule_contract"]["rules"][0]
        changed_rule["expected_behavior"] = changed_rule["expected_behavior"].replace("道具体验实验", "道具体验新版")
        repair = self.resolution("amend_with_evidence", reason="上传文档末尾明确更新标题。",
                                 source="只采纳原文中的具体标题更新 [source-file]",
                                 evidence_id="source-file", evidence_quote=exact_quote)
        with self.responses(candidate, repair) as calls:
            self.continue_discussion(task_id)
        self.assertEqual(len(calls), 2)
        originals = list(calls[1]["output"].parent.glob("*.source-file.txt"))
        self.assertEqual(len(originals), 1)
        self.assertEqual(originals[0].read_text(encoding="utf-8"), body)
        self.assertEqual(task["ruleContract"]["revision"], contract["revision"] + 1)
        actual_source = task["ruleContract"]["rules"][0]["source"]
        self.assertIn(self.original_rule()["source"], actual_source)
        self.assertIn("[source-file]", actual_source)
        self.assertIn(exact_quote, actual_source)
        self.assertEqual(task["ruleContract"]["rules"][0]["expected_behavior"], changed_rule["expected_behavior"])
        self.assertEqual(task["discussion"]["status"], "ready")
        self.assertFalse(task["verification"]["approved"])

    def test_binary_source_file_does_not_block_a_proven_wording_only_repair(self):
        task_id = self.seed_discussion()
        task = server.TASKS[task_id]
        contract = copy.deepcopy(task["ruleContract"])
        source_file = self.root / "original-requirement.pdf"
        source_file.write_bytes(b"%PDF-1.7\n\xff\xfe\x00binary-content\n")
        task["source"] = {"type": "file", "filePath": str(source_file)}
        with self.responses(self.report(wording=True), self.resolution()) as calls:
            self.continue_discussion(task_id)
        self.assertEqual(len(calls), 2)
        self.assert_original_policy(task_id, contract)
        self.assertEqual(task["discussion"]["status"], "ready")
        self.assertEqual(task["discussion"]["result"]["rule_contract"]["rules"], [self.original_rule()])

    def test_old_runner_failure_does_not_clear_successor_job_or_result(self):
        task_id = self.seed_discussion()
        threads = []
        old_generation = []
        successor_thread = object()
        successor_result = {"summary": "新的讨论已完成", "ready_for_plan": False}
        actual_thread = threading.Thread

        def capture(*args, **kwargs):
            thread = actual_thread(*args, **kwargs)
            threads.append(thread)
            return thread

        def predecessor():
            with server.mutate_task(task_id) as task:
                old_generation.append(task["discussion"]["generation"])
                task["discussion"].update(generation="successor-discussion", status="ready", result=copy.deepcopy(successor_result))
                task.update(activeJob="discussion", jobState="running")
                server.ACTIVE_THREADS[task_id] = successor_thread
                server.CANCEL_REQUESTED.add(task_id)
            raise ValueError("older report failed after successor started")

        with mock.patch.object(server, "global_job_slot", side_effect=lambda *_: contextlib.nullcontext()), \
                mock.patch.object(server.threading, "Thread", side_effect=capture), \
                mock.patch.object(server.traceback, "print_exc"):
            server.launch_job(task_id, "discussion", predecessor)
            threads[0].join(timeout=10)
        self.assertFalse(threads[0].is_alive())
        task = server.TASKS[task_id]
        self.assertEqual(task["activeJob"], "discussion")
        self.assertEqual(task["jobState"], "running")
        self.assertEqual(task["discussion"]["status"], "ready")
        self.assertEqual(task["discussion"]["result"], successor_result)
        self.assertIs(server.ACTIVE_THREADS[task_id], successor_thread)
        self.assertIn(task_id, server.CANCEL_REQUESTED)
        diagnostic = task["discussion"]["interruptedRunHistory"][-1]
        self.assertEqual(diagnostic["status"], "superseded_result_ignored")
        self.assertEqual(diagnostic["generation"], old_generation[0])


if __name__ == "__main__":
    unittest.main()
