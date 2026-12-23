"""A local evidence dispute can require real Review before a required check can finish."""
import copy
import unittest
from unittest import mock

import recovery_issue_identity
import test_recovery_routing as routing


server = routing.server

LEGACY_REVIEW_SCOPE = (
    "方案批准后的最终改动相对b5153b48b5381fd67cc538f5c519e181ae741934，含新增文件、受影响消费者、规则映射和范围内返修；"
    "独立Review属于人工语义检查，依赖为null。")
LEGACY_REVIEW_CRITERIA = (
    "从原需求、已确认答案和任务起点重新推导预期，逐条对应实现及检查证据。"
    "覆盖两端基线差异、重开/续局、共享复活余额、广告查询和存档失败恢复；列明覆盖与排除范围。"
    "新状态和策略不堆入界面宿主；本范围缺陷修复后复测复审，未关闭问题不能以Review结束代替解决。")
AUTOMATIC_REVIEW_ACTION = "系统自动安排独立审查。你无需操作。"


class DirectorRequiredReviewTests(unittest.TestCase):
    def setUp(self):
        self.fixture = routing.RecoveryRoutingTests(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.addCleanup(self.fixture.tearDown)
        self.identity = self.fixture.seed_recovery("resolved")
        self.task = server.TASKS[self.identity]
        self.task["source"] = {"type": "text", "text": "Keep old progress during upgrade"}
        self.task["directorRequirementId"] = "requirements-row"
        self.seed_review_gap()

    def seed_review_gap(self, scope="candidate save paths",
                        criteria="核对多版本链路；完成独立Review并关闭范围内发现。",
                        action="系统安排独立审查并补齐完整检查结果。", **check_fields):
        # Build a fresh isolated contract for each routing scenario, never a
        # replacement or migration of a production task's approved contract.
        self.task.pop("ruleContract", None)
        proposal = {"rules": [{"id": "save", "statement": "Keep old saves",
                    "applies_to": ["local changes"], "excludes": [], "expected_behavior": "Keep progress",
                    "source": "approved application behavior"}],
                    "checks": [{"check_id": "storage", "scope": scope, "phase": "implementation",
                    "required": True, "rule_ids": ["save"], "pass_criteria": criteria, **check_fields}]}
        server.task_rules.update_from_discussion(self.task, {"rule_contract": proposal}, "draft")
        server.task_rules.confirm(self.task, "now")
        digest = server.task_rules.current_digest(self.task)
        self.task["plan"]["ruleContractDigest"] = digest
        e = self.task["execution"]
        self.task["activeJob"] = "execution"
        self.task["jobState"] = "running"
        e["automaticRecovery"] = {"enabled": True, "status": "checking", "generation": "round",
                                  "policy": "until_review_v1"}
        e["mode"] = "standard"
        e["completionBlockers"] = []
        e["result"].update(rule_contract_digest=digest, blockers=[], issues=[], verification=[
            {"check_id": "storage", "scope": scope, "check": "Save Review",
             "status": "skipped", "command": "", "evidence": "Review still required"},
            {"check_id": "prior_script", "scope": "full old integration check", "check": "Historical script",
             "status": "failed", "command": "python3 checker.py", "evidence": "Original full command failed"}])
        server.blocking_verification_checks(self.task, e["result"])
        rows = [r for r in e["checkResults"]["items"] if r["route"] == "blocking"]
        self.assertEqual({r["check_id"] for r in rows}, {"storage", "prior_script"})
        self.checks = [self.fixture.issue("open" if r["check_id"] == "storage" else "actionable",
                       identity=r["recovery_issue_id"]) for r in rows]
        next(i for i in self.checks if i["status"] == "open")["next_action"] = action
        report = [{**row, "status": "pending_verification" if row["status"] == "open" else "actionable"}
                  for row in self.checks]
        e["completionBlockers"] = [server.check_results.blocker_message(r) for r in rows]
        e["recovery"] = {"issues": self.checks}
        e["directorCheckRecovery"] = {"attempted": True, "basis": "accepted-claim", "generation": "round", "runId": "recheck",
                                     "issues": sorted(r["id"] for r in self.checks)}
        e["blockerRecheck"] = {"status": "complete", "baseline": e["checkResults"]["basis"],
            "blockers": [{"id": row["id"], "finding": row["finding"]} for row in self.checks],
            "run": {"sessionSlot": "blockerRecheck", "runId": "recheck", "finishedAt": "now",
                    "commandExecutions": [{"command": "python3 checker.py", "exitCode": 1}]},
            "reportedResult": {"can_continue": True, "rule_contract_digest": digest,
                               "checks": report, "summary": "Follow up"},
            "result": {"can_continue": False, "rule_contract_digest": digest, "summary": "Open local checks",
                       "checks": self.checks}}

    def test_independent_review_runs_without_clearing_checks_or_acceptance(self):
        e = self.task["execution"]
        original = copy.deepcopy(e["result"]["verification"])
        result = {"verdict": "pass", "findings": [], "rule_contract_digest": server.task_rules.current_digest(self.task)}
        with mock.patch.object(server, "run_review", return_value=result) as review:
            self.assertTrue(server.resume_rechecked_verification(self.identity))
        review.assert_called_once()
        self.assertIn("candidate save paths", review.call_args.kwargs["acceptance_feedback"])
        audit = e["reviewBeforeRequiredCheck"]
        self.assertTrue(audit["passed"])
        self.assertEqual(audit["directorReviewRequirements"][0]["check_id"], "storage")
        self.assertEqual(audit["requiredChecksRemainBlocking"][0]["id"], "storage")
        self.assertEqual(e["result"]["verification"], original)
        self.assertEqual(len(e["completionBlockers"]), 2)
        self.assertEqual(self.task["stage"], "execute")
        self.assertFalse(self.task["verification"]["approved"])
        self.assertFalse(self.task["git"]["committed"])

    def test_stale_claim_or_unrelated_decision_does_not_get_the_director_route(self):
        match = server.workflow_review_gate.director_review_requirements
        self.assertTrue(match(self.task, self.checks))
        claim = self.task["execution"]["directorCheckRecovery"]
        for change in ({"attempted": False}, {"issues": ["another-check"]}, {"basis": ""}):
            with self.subTest(change=change), mock.patch.dict(claim, change):
                self.assertFalse(match(self.task, self.checks))
        extra = self.fixture.issue("open", identity="needs-product-decision")
        self.assertFalse(match(self.task, [*self.checks, extra]))
        with mock.patch.dict(self.task["plan"], approved=False):
            self.assertFalse(match(self.task, self.checks))

    def test_cancelled_claim_cannot_adopt_a_late_review(self):
        e = self.task["execution"]
        def change_claim(*args, **kwargs):
            e["directorCheckRecovery"]["attempted"] = False
            return {"verdict": "pass", "findings": [],
                    "rule_contract_digest": server.task_rules.current_digest(self.task)}
        with mock.patch.object(server, "run_review", side_effect=change_claim):
            with self.assertRaisesRegex(server.WorkflowError, "Review 期间"):
                server.resume_rechecked_verification(self.identity)
        self.assertFalse(e["reviewBeforeRequiredCheck"].get("passed"))
        self.assertEqual(len(e["completionBlockers"]), 2)
        self.assertFalse(self.task["verification"]["approved"])

    def test_only_an_affirmative_review_obligation_triggers_the_new_route(self):
        requirement = server.director_check_recovery.REQUIRED_REVIEW
        for text in ("完成独立审查", "核实源码。必须执行一次独立代码评审。", "Complete an independent code review",
                     "必须先完成独立审查，才能提交。", "完成独立 Code Review 并解决问题。"):
            self.assertRegex(text, requirement)
        for text in ("无需完成独立审查", "记录独立审查是否执行", "Do not complete an independent code review",
                     "先等待产品回答，再进行独立审查", "完成独立审查不是本轮要求。",
                     "完成独立审查并非本轮要求。", "完成独立审查并解决问题只是建议。",
                     "Complete an independent code review only if QA agrees"):
            self.assertNotRegex(text, requirement)

    def test_legacy_scope_declaration_runs_review_and_preserves_old_failure_and_manual_gates(self):
        self.seed_review_gap(LEGACY_REVIEW_SCOPE, LEGACY_REVIEW_CRITERIA, AUTOMATIC_REVIEW_ACTION)
        e = self.task["execution"]
        contract = copy.deepcopy(self.task["ruleContract"])
        original = copy.deepcopy((e["result"], e["completionBlockers"], self.task["verification"], self.task["git"]))
        row = next(r for r in e["checkResults"]["items"] if r["check_id"] == "storage")
        self.assertNotIn("executor", row["binding"])
        self.assertNotRegex(LEGACY_REVIEW_CRITERIA, server.director_check_recovery.REQUIRED_REVIEW)
        self.assertTrue(server.director_check_recovery.bound_review_check(self.task, row))
        with mock.patch.object(server, "run_review", return_value={
                "verdict": "pass", "findings": [], "rule_contract_digest": server.task_rules.current_digest(self.task)}) as review:
            self.assertTrue(server.resume_rechecked_verification(self.identity))
        review.assert_called_once()
        self.assertIn(LEGACY_REVIEW_SCOPE, review.call_args.kwargs["acceptance_feedback"])
        self.assertEqual(e["result"]["verification"][0]["status"], "skipped")
        self.assertEqual(e["result"]["verification"][1]["status"], "failed")
        self.assertEqual((e["result"], e["completionBlockers"], self.task["verification"], self.task["git"]), original)
        self.assertEqual(self.task["ruleContract"], contract)
        self.assertEqual(self.task["stage"], "execute")
        self.assertTrue(e["reviewBeforeRequiredCheck"]["passed"])

    def test_legacy_scope_declaration_also_dispatches_a_sole_review_gap(self):
        self.seed_review_gap(LEGACY_REVIEW_SCOPE, LEGACY_REVIEW_CRITERIA, AUTOMATIC_REVIEW_ACTION)
        e = self.prepare_sole_check("open")
        for source in (e["blockerRecheck"]["reportedResult"], e["blockerRecheck"]["result"]):
            source["checks"][0]["next_action"] = AUTOMATIC_REVIEW_ACTION
        e["recovery"]["issues"][0]["next_action"] = AUTOMATIC_REVIEW_ACTION
        with mock.patch.object(server, "run_review", return_value={
                "verdict": "pass", "findings": [], "rule_contract_digest": server.task_rules.current_digest(self.task)}) as review:
            self.assertTrue(server.resume_rechecked_verification(self.identity))
        review.assert_called_once()
        self.assertEqual(e["result"]["verification"][0]["status"], "skipped")
        self.assertEqual(len(e["completionBlockers"]), 1)
        self.assertFalse(self.task["verification"]["approved"])
        self.assertFalse(self.task["git"]["committed"])

    def test_review_wording_is_not_an_executor_declaration(self):
        for scope in ("Review模块的资源读取路径。",
                      "无需独立Review属于人工语义检查，依赖为null。",
                      "若产品批准，独立Review属于人工语义检查，依赖为null。",
                      "独立Review属于人工语义检查，依赖为null时才执行。",
                      "独立Review属于人工语义检查，依赖为null，仅供参考。"):
            with self.subTest(scope=scope):
                self.seed_review_gap(scope, LEGACY_REVIEW_CRITERIA, AUTOMATIC_REVIEW_ACTION)
                row = next(r for r in self.task["execution"]["checkResults"]["items"] if r["check_id"] == "storage")
                self.assertFalse(server.director_check_recovery.bound_review_check(self.task, row))
                self.assertFalse(server.workflow_review_gate.director_review_requirements(self.task, self.checks))

    def test_legacy_declaration_cannot_override_explicit_executor_or_changed_binding(self):
        self.seed_review_gap(LEGACY_REVIEW_SCOPE, LEGACY_REVIEW_CRITERIA, AUTOMATIC_REVIEW_ACTION, executor="local_check")
        row = next(r for r in self.task["execution"]["checkResults"]["items"] if r["check_id"] == "storage")
        self.assertFalse(server.director_check_recovery.bound_review_check(self.task, row))
        self.assertFalse(server.workflow_review_gate.director_review_requirements(self.task, self.checks))
        self.seed_review_gap(LEGACY_REVIEW_SCOPE, LEGACY_REVIEW_CRITERIA, AUTOMATIC_REVIEW_ACTION)
        row = next(r for r in self.task["execution"]["checkResults"]["items"] if r["check_id"] == "storage")
        with mock.patch.dict(row["binding"], pass_criteria="完成独立Review"):
            self.assertFalse(server.director_check_recovery.bound_review_check(self.task, row))
        with mock.patch.dict(self.task["ruleContract"], status="draft"):
            self.assertFalse(server.workflow_review_gate.director_review_requirements(self.task, self.checks))
        with mock.patch.dict(self.task["plan"], approved=False):
            self.assertFalse(server.workflow_review_gate.director_review_requirements(self.task, self.checks))

    def test_automatic_dispatch_reassurance_cannot_hide_a_prerequisite_or_extra_work(self):
        self.seed_review_gap(LEGACY_REVIEW_SCOPE, LEGACY_REVIEW_CRITERIA, AUTOMATIC_REVIEW_ACTION)
        issue = next(i for i in self.task["execution"]["blockerRecheck"]["reportedResult"]["checks"]
                     if i["status"] == "pending_verification")
        for action in ("系统不自动安排独立审查。你无需操作。",
                       "系统自动安排独立审查。你无需操作，但需要先取得产品批准。",
                       "系统自动安排独立审查。你无需操作。先取得真机结果。",
                       "系统自动安排独立审查。你无需操作。修复玩家进度丢失。",
                       "产品批准后系统自动安排独立审查。你无需操作。"):
            with self.subTest(action=action), mock.patch.dict(issue, next_action=action):
                self.assertFalse(server.director_check_recovery.requests_review_now(issue))
                self.assertFalse(server.workflow_review_gate.director_review_requirements(self.task, self.checks))
        with mock.patch.dict(issue, finding="仍需先取得产品批准。"):
            self.assertFalse(server.director_check_recovery.requests_review_now(issue))
            self.assertFalse(server.workflow_review_gate.director_review_requirements(self.task, self.checks))

    def prepare_sole_check(self, status):
        e = self.task["execution"]
        e["result"]["verification"] = [e["result"]["verification"][0]]
        server.blocking_verification_checks(self.task, e["result"])
        row, = [r for r in e["checkResults"]["items"] if r["route"] == "blocking"]
        issue = self.fixture.issue(status, identity=row["recovery_issue_id"], next_action="完成独立审查并记录多版本检查证据。")
        self.checks = [issue]
        e["completionBlockers"] = [server.check_results.blocker_message(row)]
        e["recovery"] = {"issues": [issue]}
        e["directorCheckRecovery"]["issues"] = [issue["id"]]
        recheck = e["blockerRecheck"]
        recheck["blockers"] = [{"id": issue["id"], "finding": issue["finding"]}]
        recheck["reportedResult"] = {**recheck["result"], "can_continue": status == "actionable", "checks": [issue]}
        recheck["result"] = copy.deepcopy(recheck["reportedResult"])
        recheck["acceptedResultFingerprint"] = server.execution_result_fingerprint(self.task)
        return e

    def test_sole_open_review_is_dispatched_without_waiving_the_implementation_check(self):
        e = self.prepare_sole_check("open")
        with mock.patch.object(server, "run_review", return_value={
                "verdict": "pass", "findings": [], "rule_contract_digest": server.task_rules.current_digest(self.task)}):
            self.assertTrue(server.resume_rechecked_verification(self.identity))
        self.assertTrue(e["reviewBeforeRequiredCheck"]["passed"])
        self.assertEqual(e["result"]["verification"][0]["status"], "skipped")
        self.assertFalse(self.task["verification"]["approved"])
        self.assertEqual(len(e["completionBlockers"]), 1)

    def test_actionable_review_waits_for_director_before_direct_implementation_consumes_recheck(self):
        e = self.prepare_sole_check("actionable")
        recheck = copy.deepcopy(e["blockerRecheck"])
        with mock.patch.object(server, "automatic_recovery_authorized", return_value=True):
            self.assertFalse(server.prepare_direct_check_recovery(self.identity, "round"))
            with mock.patch.object(server, "automatic_recovery_eligible", return_value=True), \
                    mock.patch.object(server, "automatic_rule_review_recovery_eligible", return_value=False), \
                    mock.patch.object(server, "automatic_review_recovery_eligible", return_value=False), \
                    mock.patch.object(server, "prepare_direct_check_recovery") as direct:
                server.execution_continuation.run(server.DEVICE_CONTROLLER, self.identity)
            direct.assert_not_called()
        self.assertEqual(e["blockerRecheck"], recheck)
        self.assertEqual(e["automaticRecovery"]["status"], "waiting_for_change")
        self.assertEqual(e["automaticRecovery"]["stopReason"], "local_check_evidence")

    def test_same_check_identity_cannot_hide_a_device_or_product_prerequisite(self):
        e = self.prepare_sole_check("open")
        for action in ("完成独立审查，并等待产品确认适用平台", "真机运行后再做独立审查", "跳过独立审查",
                       "暂缓独立审查，等候负责人答复。", "先取得策划同意，再安排独立审查。",
                       "等 QA 同意上线后再做独立审查。", "独立审查不需要执行，继续等人确认。",
                       "安排独立审查；须先获 QA 授权。"):
            with self.subTest(action=action), mock.patch.dict(e["blockerRecheck"]["reportedResult"]["checks"][0], next_action=action):
                self.assertFalse(server.workflow_review_gate.director_review_requirements(self.task, self.checks))

    def test_current_candidate_recheck_handoff_preserves_original_issue_and_prerequisites(self):
        self.seed_review_gap(executor="independent_review")
        e = self.prepare_sole_check("actionable")
        action = "由控制台对当前候选执行独立复审，并按原检查身份登记结果。"
        issue = {**self.checks[0], "status": "pending_verification", "next_action": action,
                 "finding": "已完成修复和实施自检，当前候选仍待独立复审。"}
        e["result"]["issues"] = [issue]
        server.reconcile_current_check_issues(self.task, e["result"])
        blockers = [f"{issue['id']}: {issue['finding']}"]
        pending = server.workflow_review_gate.pending_review_checks
        self.assertEqual([row["check_id"] for row in pending(self.task, blockers)], ["storage"])
        self.assertEqual(e["result"]["verification"][0]["status"], "skipped")
        self.assertFalse(self.task["verification"]["approved"])
        saved, = e["recoveryIssueHistory"][-1]["original"]["issues"]
        scoped = "控制台接续 storage 的完整批准范围，核对两种通知顺序及保存失败后的重启行为。"
        with mock.patch.dict(saved, next_action=scoped):
            self.assertEqual([row["check_id"] for row in pending(self.task, blockers)], ["storage"])
            with mock.patch.dict(saved, evidence=[]):
                self.assertFalse(pending(self.task, blockers))
            with mock.patch.dict(saved, status="resolved"):
                self.assertFalse(pending(self.task, blockers))
        for text in (scoped.replace("storage", "unrelated"), scoped.replace("完整", "部分"),
                     scoped.replace("核对", "先修复问题，再核对"), scoped.replace("保存失败", "产品批准"),
                     scoped.replace("重启行为", "真机验收行为"), scoped + "提前提交。"):
            with self.subTest(action=text), mock.patch.dict(saved, next_action=text):
                self.assertFalse(pending(self.task, blockers))
        for text in ("先取得产品批准，再" + action, action + "仍需补测试。", action + "先取得真机结果。",
                     action.replace("当前候选", "历史候选"), action.replace("登记结果", "登记通过")):
            with self.subTest(action=text), mock.patch.dict(saved, next_action=text):
                self.assertFalse(pending(self.task, blockers))
        for finding in ("暂缓独立复审。", "必须先获得权限。", "等待真机结果。", "产品批准后再执行独立复审。"):
            with self.subTest(finding=finding):
                self.assertFalse(server.director_check_recovery.requests_review_now(
                    {"next_action": action, "finding": finding}))

    def test_dispatch_allows_explicit_post_review_acceptance_without_consuming_it(self):
        match = server.director_check_recovery.requests_review_now
        for action in ("先安排独立审查；真机升级按原计划留在提交后验收。",
                       "系统安排独立审查并补齐完整检查结果；后续按既定验收流程验证双端真实覆盖升级，无需再次决定平台或玩家范围。",
                       "独立 Reviewer 按批准范围复核选题、恢复和多版本兼容；验收执行者随后用 Android 与 iOS 真实旧包完成覆盖升级并留存证据。",
                       "系统接续既定独立审查，并处理审查发现；完整检查通过前保留交付门禁。",
                       "Perform an independent code review.",
                       "Schedule an independent code review; device testing remains for post-commit acceptance."):
            with self.subTest(action=action):
                self.assertTrue(match({"next_action": action}))
        self.assertFalse(match({"next_action": "安排独立审查", "finding": "仍需先取得策划批准。"}))
        self.assertTrue(match({"next_action": "安排独立审查。", "finding": "无需等待设备，真机升级保留到提交后验收。"}))

    def test_server_correction_does_not_erase_prior_approval_or_device_precondition(self):
        for count in (2, 1):
            e = self.task["execution"] if count == 2 else self.prepare_sole_check("open")
            raw = e["blockerRecheck"]["reportedResult"]
            identity = next(r["recovery_issue_id"] for r in e["checkResults"]["items"] if r["check_id"] == "storage")
            target = next(i for i in raw["checks"] if i["id"] == identity)
            raw["can_continue"] = True
            target.update(status="pending_verification", next_action="等候负责人答复，再安排独立审查。")
            with self.subTest(count=count):
                self.assertFalse(server.workflow_review_gate.director_review_requirements(self.task, self.checks))

    def test_open_report_is_claimed_once_and_never_dispatches_implementation_after_refused_review(self):
        e = self.prepare_sole_check("open")
        e["automaticRecovery"].update(status="waiting_for_change", stopReason="external_input")
        self.task["activeJob"] = None
        e.pop("directorCheckRecovery")
        def launch(c, task, authorized, job, callback, prepare):
            prepare()
            self.task["activeJob"] = job
            callback()
            self.task["activeJob"] = None
        with mock.patch.object(server, "automatic_recovery_authorized", return_value=True), \
                mock.patch.object(server, "resume_rechecked_verification", return_value=False) as review, \
                mock.patch.object(server, "execution_job") as worker:
            self.assertEqual(server.director_check_recovery.handle(
                server.DEVICE_CONTROLLER, self.task, lambda: True, launch)[0], "running")
            self.assertEqual(server.director_check_recovery.handle(
                server.DEVICE_CONTROLLER, self.task, lambda: True, launch)[0], "blocked")
        review.assert_called_once()
        worker.assert_not_called()
        self.assertEqual(e["automaticRecovery"]["stopReason"], "local_check_evidence")

    def test_duplicate_review_description_is_scoped_but_cannot_hide_extra_business_text_or_stale_rows(self):
        e = self.prepare_sole_check("open")
        issue = e["blockerRecheck"]["reportedResult"]["checks"][0]
        issue["next_action"] = "由控制台安排既定独立Review，按原完整范围审查并关闭范围内发现后补齐该检查结果。无需先取得编译、设备或真实包升级结果，也无需因此再次修改业务代码。"
        content = ("storage尚缺原通过标准要求的独立Review结果。已核实控制台execution.review=null；"
                   "本轮本地实现检查已完成，没有因此新增业务代码修复要求，需控制台接续既定独立审查。")
        e["completionBlockers"].extend(["Agent 尚未完成全部实施。", content])
        e["result"]["blockers"] = [content]
        classify = lambda: server.director_check_recovery.local_checks(e, review_task=self.task)
        self.assertEqual(len(classify()), 1)
        with mock.patch.dict(e["result"], blockers=[content + "另有玩家进度丢失，先定位保存。"]):
            self.assertFalse(classify())
        rows = e["checkResults"]["items"]
        extra = {**rows[0], "check_id": "wiring", "status": "passed", "route": "blocking",
                 "reason_category": "stale_evidence", "recovery_issue_id": "stale-check"}
        with mock.patch.dict(e["checkResults"], items=[*rows, extra]):
            self.assertFalse(classify())

    def test_a_legacy_alias_with_its_own_active_finding_is_a_separate_blocker(self):
        e = self.prepare_sole_check("open")
        statement = ("storage尚缺原通过标准要求的独立Review结果。已核实控制台execution.review=null；"
                     "本轮本地实现检查已完成，没有因此新增业务代码修复要求，需控制台接续既定独立审查。")
        e["completionBlockers"].append(statement)
        alias = server.blocker_recovery.normalize_blockers([statement])[0]["id"]
        raw = e["blockerRecheck"]["reportedResult"]["checks"]
        accepted = e["blockerRecheck"]["result"]["checks"]
        for group in (raw, accepted, e["recovery"]["issues"]):
            group.append({**group[0], "id": alias})
        classify = lambda: server.director_check_recovery.local_checks(e, review_task=self.task)
        self.assertEqual(len(classify()), 1)
        for group in (raw, accepted):
            with mock.patch.dict(group[-1], finding="另发现已发布存档的玩家进度丢失，需要修复。"):
                self.assertFalse(classify())
            with mock.patch.dict(group[-1], evidence=["仍须先取得产品授权。"]):
                self.assertFalse(classify())
        checks = copy.deepcopy(accepted)
        checks[-1]["finding"] = "另有待修复缺陷。"
        self.assertFalse(server.workflow_review_gate.director_review_requirements(self.task, checks))

    def test_prior_stale_completion_messages_require_fresh_receipts_and_same_id_resolution(self):
        e = self.prepare_sole_check("actionable")
        row = {**e["checkResults"]["items"][0], "check_id": "wire", "scope": "join point",
               "status": "passed", "route": "blocking", "reason_category": "stale_evidence",
               "reason": "源码已变化", "evidence": ["current probe output"]}
        row["recovery_issue_id"] = recovery_issue_identity.check_identity("wire", "join point")
        e["checkResults"]["items"].append(row)
        e["completionBlockers"].append(server.check_results.blocker_message(row))
        recheck = e["blockerRecheck"]
        closed = self.fixture.issue("resolved", identity=row["recovery_issue_id"])
        recheck["reportedResult"]["checks"].append(closed)
        recheck["result"]["checks"].append(copy.deepcopy(closed))
        e["recovery"]["issues"] = copy.deepcopy(recheck["result"]["checks"])
        classify = lambda: server.director_check_recovery.local_checks(e, review_task=self.task)
        self.assertFalse(classify())
        row.update(route="passed", reason_category="passed", freshness={"status": "current"})
        self.assertEqual(len(classify()), 1)
        with mock.patch.dict(row, freshness={"status": "stale"}):
            self.assertFalse(classify())
