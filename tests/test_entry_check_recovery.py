"""User-requested worker entry must route known check work before a model recheck."""
from __future__ import annotations

import json
import unittest
from unittest import mock

import test_progressive_recovery_flow as fixtures

server = fixtures.server


class EntryCheckRecoveryTests(unittest.TestCase):
    setUp = fixtures.ProgressiveRecoveryFlowTests.setUp
    tearDown = fixtures.ProgressiveRecoveryFlowTests.tearDown
    seed = fixtures.ProgressiveRecoveryFlowTests.seed
    check = fixtures.ProgressiveRecoveryFlowTests.check
    payload = fixtures.ProgressiveRecoveryFlowTests.payload

    def finish(self, task_id):
        for name in ("a", "b"):
            (self.repo / (name + ".cs")).write_text("return true;\n")
        return self.payload(task_id, ("a", "b")), None

    def execute(self, task_id, fast=False):
        worker = server.quick_execution_job if fast else server.execution_job
        worker(task_id, "继续已批准范围内的检查补证")

    def test_user_continue_enters_real_implementation_before_any_model_classification(self):
        for fast in (False, True):
            with self.subTest(fast=fast):
                task_id = self.seed()
                partial = server.TASKS[task_id]["execution"]
                self.assertEqual(partial["result"]["outcome"], "partial")
                self.assertIn("Agent 尚未完成全部实施。", partial["completionBlockers"])
                server.prepare_execution_request(task_id, False, feedback="继续已批准范围内的检查补证",
                                                 flow_mode="fast" if fast else "standard")
                self.assertTrue(server.TASKS[task_id]["execution"]["recheckBlockers"])
                digest = server.task_rules.current_digest(server.TASKS[task_id])
                with mock.patch.object(server, "run_implementation", side_effect=lambda *a, **kw: self.finish(task_id)) as standard, \
                        mock.patch.object(server, "run_app_server_structured", side_effect=lambda *a, **kw: self.finish(task_id)) as quick, \
                        mock.patch.object(server, "run_codex_structured") as classify, \
                        mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": [],
                            "rule_contract_digest": digest}) as review:
                    self.execute(task_id, fast)
                classify.assert_not_called()
                self.assertEqual(standard.call_count, 0 if fast else 1)
                self.assertEqual(quick.call_count, 1 if fast else 0)
                review.assert_called_once()
                task = server.get_task_copy(task_id)
                self.assertEqual((task["stage"], task["execution"]["status"]), ("verify", "complete"))
                self.assertFalse(task["verification"]["approved"])
                self.assertFalse(task["git"]["committed"])
                self.assertTrue(any(row.get("item", {}).get("status") == "failed"
                                    for row in task["execution"]["result"]["verification_history"]))

    def test_legacy_explicit_scope_text_on_user_continue_does_not_force_classification(self):
        task_id = self.seed()
        task = server.TASKS[task_id]
        task["execution"]["result"]["blockers"] = [
            f"{row['check_id']}；scope={row['scope']}；原因：{row['reason']}"
            for row in task["execution"]["checkResults"]["items"]]
        task["execution"]["completionBlockers"] = list(task["execution"]["result"]["blockers"])
        server.prepare_execution_request(task_id, False)
        with mock.patch.object(server, "run_implementation", side_effect=lambda *a, **kw: self.finish(task_id)) as implement, \
                mock.patch.object(server, "run_codex_structured") as classify, \
                mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": [],
                    "rule_contract_digest": server.task_rules.current_digest(task)}):
            self.execute(task_id)
        implement.assert_called_once()
        classify.assert_not_called()

    def test_skipped_plus_stale_pass_is_one_check_job_per_scope_on_user_continue(self):
        task_id = self.seed()
        task = server.TASKS[task_id]
        payload = self.payload(task_id, ())
        payload["verification"] = [self.check(name, "passed") for name in ("a", "b")]
        result = server.merge_acceptance_fix_result({}, payload,
                    context=server.execution_verification_context(self.repo, task_id))
        for row in result["verification"]:
            if row["status"] == "passed":
                row["verification_context"]["dependency_revision"] = "historical-source"
        # Make the receipt stale before the next non-run arrives. Current
        # passes deliberately take precedence over a same-round skip.
        update = self.payload(task_id, ())
        update["verification"] = [self.check(name, "skipped") for name in ("a", "b")]
        result = server.merge_acceptance_fix_result(result, update,
                    context=server.execution_verification_context(self.repo, task_id))
        task["execution"]["result"] = result
        server.hold_incomplete_execution(task, result, server.worktree_change_snapshot(self.repo), [], False)
        raw_rows = task["execution"]["checkResults"]["items"]
        self.assertEqual(len(raw_rows), 4)
        self.assertEqual(len({row["recovery_issue_id"] for row in raw_rows}), 2)
        text = server.check_results.recovery_prompt(task)
        gaps = json.loads(text[text.index("\n[") + 1:])
        self.assertEqual(len(gaps), 2)
        self.assertTrue(all(len(gap["ledger_records"]) == 2 for gap in gaps))
        server.prepare_execution_request(task_id, False)
        with mock.patch.object(server, "run_implementation", side_effect=lambda *a, **kw: self.finish(task_id)) as implement, \
                mock.patch.object(server, "run_codex_structured") as classify, \
                mock.patch.object(server, "run_review", return_value={"verdict": "pass", "findings": [],
                    "rule_contract_digest": server.task_rules.current_digest(task)}):
            self.execute(task_id)
        implement.assert_called_once()
        classify.assert_not_called()
        self.assertEqual(server.get_task_copy(task_id)["execution"]["status"], "complete")

    def test_unknown_open_or_unarmed_work_still_uses_read_only_recheck(self):
        for fast in (False, True):
            for kind in ("unknown", "open", "unarmed"):
                with self.subTest(fast=fast, kind=kind):
                    task_id = self.seed()
                    task = server.TASKS[task_id]
                    if kind == "unknown":
                        task["execution"]["result"]["blockers"].append("尚缺新的产品选择，不能猜测")
                    elif kind == "open":
                        task["execution"]["result"]["issues"] = [{
                            "id": "external-fixture", "status": "open", "finding": "缺少必要外部样本",
                            "evidence": ["sample unavailable"], "next_action": "提供已授权样本后继续"}]
                    server.prepare_execution_request(task_id, False, flow_mode="fast" if fast else "standard")
                    if kind == "unarmed":
                        task["execution"]["automaticRecovery"]["enabled"] = False
                    def classify(*args, **kwargs):
                        blockers = server.TASKS[task_id]["execution"]["blockerRecheck"]["blockers"]
                        return {"can_continue": False, "summary": "retain external or unknown prerequisite",
                                "checks": [{"id": item["id"], "status": "open", "finding": item["finding"],
                                            "evidence": ["still requires evidence"], "next_action": "补齐必要事实"}
                                           for item in blockers],
                                "rule_contract_digest": server.task_rules.current_digest(task)}, None
                    with mock.patch.object(server, "run_codex_structured", side_effect=classify) as recheck, \
                            mock.patch.object(server, "run_implementation") as standard, \
                            mock.patch.object(server, "run_app_server_structured") as quick, \
                            mock.patch.object(server, "run_review") as review:
                        self.execute(task_id, fast)
                    recheck.assert_called_once()
                    standard.assert_not_called()
                    quick.assert_not_called()
                    review.assert_not_called()
                    self.assertFalse(server.get_task_copy(task_id)["verification"]["approved"])


if __name__ == "__main__":
    unittest.main()
