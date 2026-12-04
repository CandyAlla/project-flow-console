import copy
import hashlib
import tempfile
import unittest
from unittest import mock

import approved_plan
import check_results
import check_scope_correction as correction
import task_rules
from test_recheck_evidence_partition import server


def fixture(example="85选142、110、85"):
    rule = {"id": "selection", "statement": "原来使用缓存价格", "applies_to": ["插页"], "excludes": [],
            "expected_behavior": "已就绪广告仍独立比价", "source": "原讨论"}
    old = {"check_id": "ANCHOR", "scope": "核实启动，缓存提高锚点，展示比价", "pass_criteria": "达到门槛；按缓存定档；展示取高",
           "rule_ids": ["selection"], "required": True, "phase": "implementation"}
    other = {**old, "scope": "同 ID 下另一项有效的缓存过期检查"}
    device = {**old, "check_id": "DEVICE", "scope": "实际设备验收", "phase": "acceptance"}
    backend = {**device, "check_id": "BACKEND", "scope": "实际后台事件验收"}
    new = {**old, "scope": "核实启动，按展示选档，展示比价", "pass_criteria": "达到门槛；按展示选最近三层；展示取高"}
    new_rule = {**rule, "statement": "仅按展示价格选择基准及上方两档", "expected_behavior": example + "。已就绪广告仍独立比价", "source": "PRD 正文"}
    task = {"id": "scope-task", "directorRequirementId": "managed", "stage": "execute"}
    task_rules.update_from_discussion(task, {"rule_contract": {"rules": [rule], "checks": [old, other, device, backend]}}, "one")
    proposal = {"rules": [new_rule], "checks": [new, other, device, backend]}
    task_rules.update_from_discussion(task, {"rule_contract": proposal}, "two")
    task_rules.confirm(task, "approved")
    rc = task["ruleContract"]
    plan = f"启动达到门槛。按缓存定档：不采用。仅按展示价格选择基准及上方两档。{example}。已就绪广告仍独立比价。展示时继续比价。"
    task["plan"] = {"approved": True, "markdown": plan, "ruleContractDigest": rc["digest"]}
    source = "展示选档、保留展示比价。"
    snap = {"body": source, "url": "source-document", "coverage": "complete", "missingSections": [], "missingAttachments": [],
            "digest": hashlib.sha256(source.encode()).hexdigest()}
    task["sourceRead"] = {"status": "ready", "revision": 2, "snapshot": snap}
    task["source"] = {"url": snap["url"]}
    task["discussion"] = {"status": "ready", "sourceRevision": 2, "result": {"ready_for_plan": True, "questions": [],
                          "blocking_issues": [], "rule_contract": proposal}}
    user = {"id": "real-user", "role": "user", "source": "discussion", "note": "按 PRD 做", "answers": {}, "time": "2026-11-25",
            "context": {"worktree": "", "head": "", "code_digest": ""}}
    task["userInputHistory"] = [user]
    context = {"run_id": "run", "rule_contract_digest": rc["digest"], "worktree": "/isolated",
               "source_revision": "source", "plan_revision": "plan"}
    failed = {"check_id": "ANCHOR", "scope": old["scope"], "check": "旧标准检查", "command": "python3 check.py",
              "evidence": "已确认按最近展示选层", "status": "failed", "verification_context": context}
    passed = {**failed, "status": "passed", "scope": new["scope"]}
    report = {"can_continue": False, "checks": [{"id": "ANCHOR-CONTRACT-CONFLICT", "status": "open",
               "finding": "selection 与旧标准冲突：" + old["scope"]}]}
    task["execution"] = {"status": "needs_attention", "phase": "implementation", "flowMode": "standard",
                         "automaticRecovery": {"enabled": True, "status": "waiting_for_change", "generation": "generation"},
                         "completionBlockers": ["冲突仍未解决"],
                         "blockerRecheck": {"status": "complete", "run": {"runId": "run"}, "result": report,
                                          "baseline": {"worktree": "/isolated", "head": "head", "code_digest": "code"}},
                         "result": {"outcome": "blocked", "rule_contract_digest": rc["digest"],
                                    "verification": [failed, passed, {**failed, "scope": other["scope"]}], "manual_cases": []}}
    def ref(check):
        return {k: check[k] for k in ("check_id", "scope", "pass_criteria")}
    req = {"task_id": "scope-task", "contract_digest": rc["digest"], "source_digest": snap["digest"],
           "plan_digest": hashlib.sha256(plan.encode()).hexdigest(), "previous": ref(old), "replacement": ref(new),
           "user_input_id": user["id"], "user_quote": user["note"], "recheck_run_id": "run",
           "issue_id": "ANCHOR-CONTRACT-CONFLICT", "failure_digest": correction._digest(failed),
           "decision_quote": "按缓存定档：不采用。", "coverage": [],
           "clarification": {"fragment": "按展示选最近三层", "wording": new_rule["statement"], "example_quote": "85选142、110、85",
                             "plan_quote": "仅按展示价格选择基准及上方两档", "prd_quote": "展示选档"}}
    for field, original, replacement, disposition in [
        ("scope", "核实启动", "核实启动", "preserved"), ("scope", "缓存提高锚点", "按展示选档", "corrected"),
        ("scope", "展示比价", "展示比价", "preserved"), ("pass_criteria", "达到门槛", "达到门槛", "preserved"),
        ("pass_criteria", "按缓存定档", "按展示选最近三层", "corrected"), ("pass_criteria", "展示取高", "展示取高", "preserved"),
    ]:
        req["coverage"].append(dict(field=field, original=original, replacement=replacement, disposition=disposition,
                                    rule_id="selection", rule_quote=new_rule["statement"], prd_quote="展示选档",
                                    plan_quote="仅按展示价格选择基准及上方两档"))
    return task, req


class CheckScopeCorrectionTests(unittest.TestCase):
    def test_versioned_scope_never_closes_new_or_other_checks_without_new_evidence(self):
        task, req = fixture()
        before = copy.deepcopy(task)
        changed, audit = correction.prepare(task, req, "now")
        self.assertEqual(task, before)
        self.assertEqual(task_rules.validate_binding(changed), [])
        current = task_rules.view(changed)
        self.assertEqual(current["revision"], 3)
        self.assertEqual(changed["ruleContract"]["history"][-1]["checks"], task["ruleContract"]["checks"])
        self.assertEqual(changed["plan"]["markdown"], task["plan"]["markdown"])
        self.assertEqual(audit["original_failure"]["status"], "failed")
        self.assertEqual(audit["user_input"], task["userInputHistory"][0])
        self.assertIn("基准及上方两档", audit["binding_after"]["pass_criteria"])
        self.assertNotIn("最近三层", audit["binding_after"]["pass_criteria"])
        self.assertIn("85选142、110、85", audit["binding_after"]["pass_criteria"])
        self.assertEqual([r for r in current["checks"] if r["phase"] == "acceptance"],
                         [r for r in task["ruleContract"]["checks"] if r["phase"] == "acceptance"])
        self.assertEqual(changed["execution"]["blockerRecheck"], task["execution"]["blockerRecheck"])
        result = changed["execution"]["result"]
        self.assertEqual(result["outcome"], "blocked")
        self.assertEqual(result["verification_history"][0]["item"], before["execution"]["result"]["verification"][0])
        self.assertEqual([r["status"] for r in result["verification"]], ["passed", "failed"])
        self.assertTrue(task_rules.review_binding(changed, {"verdict": "pass", "rule_contract_digest": req["contract_digest"]}))
        current_context = {**result["verification"][0]["verification_context"], "rule_contract_digest": current["digest"]}
        snapshot = check_results.build(changed, result, {}, verification_context=current_context)
        routes = {(r["scope"], r["route"]) for r in snapshot["items"]}
        self.assertIn((req["replacement"]["scope"], "blocking"), routes)
        self.assertIn(("同 ID 下另一项有效的缓存过期检查", "blocking"), routes)
        self.assertFalse(task_rules.check_binding(changed, "ANCHOR", req["previous"]["scope"]))
        self.assertIn("原失败未被判为通过", approved_plan.prompt(changed, rule_digest=current["digest"]))

    def test_missing_coverage_wrong_id_source_or_approval_are_rejected_atomically(self):
        changes = [
            lambda t, r: r["coverage"].pop(), lambda t, r: r["previous"].update(scope="同 ID 下另一项有效的缓存过期检查"),
            lambda t, r: r.update(decision_quote="展示时继续比价。"),
            lambda t, r: r.update(failure_digest="other"), lambda t, r: r.update(plan_digest="other"),
            lambda t, r: r["coverage"][0].update(prd_quote="不在原文"), lambda t, r: r["clarification"].update(wording="选三层更低档"),
            lambda t, r: t["sourceRead"]["snapshot"].update(body="更改的源文"), lambda t, r: r.update(user_quote="助手的意见"),
            lambda t, r: t["execution"]["blockerRecheck"]["result"]["checks"][0].update(finding="独立有效的范围：" + r["previous"]["scope"]),
            lambda t, r: t["discussion"]["result"]["rule_contract"]["checks"].append(t["ruleContract"]["checks"][0]),
            lambda t, r: t["execution"]["result"]["verification"].append(t["execution"]["result"]["verification"][0]),
            lambda t, r: t["execution"]["automaticRecovery"].update(status="paused"),
            lambda t, r: t.update(git={"committed": True}), lambda t, r: t.update(activeJob="execution"),
        ]
        for index, change in enumerate(changes):
            with self.subTest(index=index):
                task, req = fixture()
                change(task, req)
                before = copy.deepcopy(task)
                with self.assertRaises(ValueError):
                    correction.prepare(task, req, "now")
                self.assertEqual(task, before)

    def test_native_entry_is_idempotent_and_defers_dispatch_to_the_existing_observer(self):
        task, req = fixture()
        with tempfile.TemporaryDirectory() as checkout:
            task["worktree"] = {"path": checkout, "status": "ready"}
            observed = task["execution"]["blockerRecheck"]["baseline"]
            observed["worktree"] = checkout
            with (mock.patch.object(server, "TASKS", {task["id"]: task}), mock.patch.object(server, "save_task_locked") as save,
                  mock.patch.object(server, "execution_recheck_context", return_value=observed),
                  mock.patch.object(server, "git_status"), mock.patch.object(server, "task_plan_blocking_issues", return_value=[]),
                  mock.patch.object(server, "launch_job") as launch):
                audit = correction.apply(server.DEVICE_CONTROLLER, task["id"], req)
                self.assertEqual(correction.apply(server.DEVICE_CONTROLLER, task["id"], req), audit)
                save.assert_called_once()
                launch.assert_not_called()
                self.assertEqual(task["execution"]["automaticRecovery"]["status"], "waiting_for_change")
                self.assertFalse((task.get("verification") or {}).get("approved"))
