import copy
import json
import unittest
import uuid
from pathlib import Path
from unittest import mock

import device_acceptance
import director_acceptance
import director_device_acceptance
import director_execution
import director_scheduler
import server
import test_director_execution as execution_fixture
import test_director_scheduler as scheduler_fixture
from test_post_commit_acceptance import SCREENSHOT_PNG


class DirectorDeviceAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.flow = execution_fixture.DirectorExecutionTests()
        self.flow.setUp()
        self.addCleanup(self.flow.doCleanups)
        self.profile = server.PROJECT_PROFILE
        self.profile["verification"]["directorAcceptanceMode"] = device_acceptance.DEVICE

    def test_configured_project_creates_native_device_task_and_manual_creation_keeps_default(self):
        configured = json.loads((Path(__file__).resolve().parents[1] / "profiles/example.json").read_text())
        self.assertNotIn("directorAcceptanceMode", server.validate_project_profile(configured, require_repo=False)["verification"])
        configured["verification"]["directorAcceptanceMode"] = device_acceptance.DEVICE
        profile = server.validate_project_profile(configured, require_repo=False)
        self.assertEqual(profile["verification"]["directorAcceptanceMode"], device_acceptance.DEVICE)
        configured["verification"]["directorAcceptanceMode"] = "other"
        with self.assertRaises(server.WorkflowError):
            server.validate_project_profile(configured, require_repo=False)
        self.flow.req["title"] = "Delay 【仅 iOS】插页"
        self.flow.advance()
        task = server.TASKS[self.flow.task_id]
        self.assertEqual((task["acceptanceMode"], task["acceptancePlatforms"]), (device_acceptance.DEVICE, ["ios"]))
        self.assertFalse(task["git"]["committed"])
        self.assertFalse(task["verification"]["approved"])
        instruction = director_acceptance.planning_instruction(task, self.profile["verification"])
        self.assertIn("iOS", instruction)
        self.assertNotIn("unittest", instruction)
        ordinary = server.create_task({"title": self.flow.req["title"], "baseBranch": "main", "sourceType": "paste",
                                       "sourceText": "An ordinary user-created task."})
        self.assertEqual(ordinary["acceptanceMode"], device_acceptance.MANUAL)
        self.assertEqual(ordinary["acceptancePlatforms"], ["android", "ios"])
        self.flow.task_id = str(uuid.uuid4())
        self.profile["verification"].pop("directorAcceptanceMode")
        self.flow.advance()
        self.assertEqual(server.TASKS[self.flow.task_id]["acceptanceMode"], device_acceptance.MANUAL)

    def test_idle_bound_task_uses_native_transition_once_and_preserves_selected_platform(self):
        self.flow.advance()
        task = self.flow.idle("verify")
        task.pop("directorRequirementId")
        task.update(acceptanceMode=device_acceptance.MANUAL, acceptancePlatforms=["android"])
        task["execution"].update(status="complete", review={"verdict": "pass"},
                                 result={"manual_cases": [{"title": "设备用例", "required": True}]})
        task["verification"].update(approved=True, checks=[True])
        old_revision = task["verification"]["revision"]
        with mock.patch.object(server, "set_acceptance_mode", wraps=server.set_acceptance_mode) as apply:
            self.assertEqual(self.flow.advance(create=False)["status"], "waiting")
            self.assertEqual(task["stage"], "commit")
            self.assertFalse(task["verification"]["approved"])
            self.assertEqual(task["deviceAcceptance"]["requiredPlatforms"], ["android"])
            self.assertEqual(task["deviceAcceptance"]["runs"], [])
            self.assertFalse(task["git"]["committed"])
            self.assertEqual(self.flow.advance(create=False)["status"], "waiting")
            apply.assert_called_once_with(task["id"], device_acceptance.DEVICE, ["android"], return_task=False)
            self.assertEqual(task["verification"]["revision"], old_revision + 1)

    def test_director_changes_saved_mode_without_building_dashboard_view_under_project_lock(self):
        self.flow.advance()
        task = self.flow.idle("plan")
        task["acceptanceMode"] = device_acceptance.MANUAL
        with mock.patch.object(server, "get_task_copy", return_value={"projected": True}) as view:
            director_device_acceptance.adopt(server, self.flow.req, task["id"], lambda: True)
            self.assertEqual(task["acceptanceMode"], device_acceptance.DEVICE)
            view.assert_not_called()
            result = server.set_acceptance_mode(task["id"], device_acceptance.MANUAL)
            self.assertEqual(result, {"projected": True})
            view.assert_called_once_with(task["id"])

    def test_migrating_empty_cases_after_review_exposes_native_blocker_until_device_cases_exist(self):
        self.flow.advance()
        task = self.flow.idle("verify")
        task["acceptanceMode"] = device_acceptance.MANUAL
        task["execution"].update(status="complete", review={"verdict": "pass"}, result={"manual_cases": []})
        jobs_before = len(self.flow.jobs)
        blocked = self.flow.advance()
        self.assertEqual(task["stage"], "commit")
        self.assertEqual(blocked["status"], "blocked")
        self.assertIn("缺少测试用例", blocked["reason"])
        with self.assertRaises(server.WorkflowError) as native:
            server.require_commit_readiness(copy.deepcopy(task))
        self.assertEqual(blocked["reason"], str(native.exception))
        self.assertEqual(self.flow.advance()["reason"], blocked["reason"])
        self.assertEqual(task["execution"]["result"]["manual_cases"], [])
        self.assertFalse(task["git"]["committed"] or task["verification"]["approved"])
        task["execution"]["result"]["manual_cases"] = [{"title": "在目标设备核实启动状态", "required": True}]
        self.assertEqual(self.flow.advance()["status"], "waiting")
        self.assertEqual(len(self.flow.jobs), jobs_before)

    def test_closed_committed_running_historical_and_other_requirements_are_never_reconfigured(self):
        self.flow.advance()
        task = self.flow.idle("plan")
        task["acceptanceMode"] = device_acceptance.MANUAL
        unchanged = copy.deepcopy(task["verification"])
        for change in [{"activeJob": "execution"}, {"jobState": "queued"}, {"archivedAt": "yesterday"},
                       {"git": {"committed": True}}, {"deviceAcceptance": {"runs": [{"platform": "ios"}]}},
                       {"directorRequirementId": "other"}]:
            with self.subTest(change=change), mock.patch.dict(task, change):
                director_device_acceptance.adopt(server, self.flow.req, task["id"], lambda: True)
                self.assertEqual(task["acceptanceMode"], device_acceptance.MANUAL)
        director_device_acceptance.adopt(server, self.flow.req, task["id"], lambda: False)
        self.assertEqual(task["acceptanceMode"], device_acceptance.MANUAL)
        self.assertEqual(task["verification"], unchanged)

    def test_scope_uses_explicit_declarations_and_leaves_unscoped_work_on_native_default(self):
        for title, description, expected in [
                ("【仅安卓，iOSdelay】通关时间分层插页cap", "", ["android"]),
                ("Delay 【仅iOS】优化", "", ["ios"]),
                ("【双端】广告", "旧版 iOS 曾有不同策略", ["android", "ios"]),
                ("用户领取奖励", "验收平台：Android", ["android"]),
                ("用户领取奖励", "历史 iOS SDK 曾导致问题", ["android", "ios"]),
                ("平台准入", "适用平台：仅 iOS 和 Android", ["android", "ios"])]:
            with self.subTest(title=title, description=description):
                value = director_device_acceptance.creation_fields(server, {"title": title, "description": description})
                self.assertEqual(value["acceptancePlatforms"], expected)
        task = {"discussion": {"result": {"confirmed_facts": ["本需求仅支持 Android。"]}}}
        self.assertEqual(director_device_acceptance._target({"title": "领取奖励"}, task), ["android"])
        task = {"deviceAcceptance": {"requiredPlatforms": ["ios"], "runs": []}}
        self.assertEqual(director_device_acceptance._target({"title": "领取奖励"}, task), ["ios"])

    def test_only_current_commit_full_real_runs_for_every_required_platform_complete_the_director_item(self):
        self.flow.advance()
        task = self.flow.idle("verify")
        task["execution"].update(status="complete", review={"verdict": "pass"},
                                 result={"manual_cases": [{"title": "Open app", "required": True}]})
        task["git"].update(committed=True, commitId="abc")
        task["verification"].update(approved=True, source="device_acceptance", runIds=["a", "i"])
        self.assertEqual(self.flow.advance()["status"], "waiting")
        run = {"commitId": "abc", "caseDigest": device_acceptance.case_digest(task), "deviceKind": "real",
               "status": "passed", "finishedAt": "now",
               "cases": [{"index": 0, "status": "passed", "evidence": [{"type": "screenshot"}]}]}
        runs = [{**run, "id": "a", "platform": "android"}, {**run, "id": "i", "platform": "ios"}]
        task["deviceAcceptance"] = {"status": "passed", "runs": runs}
        self.assertEqual(self.flow.advance()["status"], "completed")
        self.assertEqual(server.get_task_state_copy(task["id"])["verification"]["checks"], [True])
        for change in [{"deviceKind": "emulator"}, {"commitId": "old"}, {"caseScope": "subset"}, {"caseDigest": "old"}]:
            saved_ios = server.TASKS[task["id"]]["deviceAcceptance"]["runs"][1]
            with self.subTest(change=change), mock.patch.dict(saved_ios, change):
                self.assertEqual(self.flow.advance()["status"], "waiting")

    def handoff_queue(self):
        queue = scheduler_fixture.VersionDispatchTests()
        queue.setUp()
        self.addCleanup(queue.doCleanups)
        self.profile["repoRoot"] = str(self.flow.repo)
        self.flow.git("branch", "feature/" + queue.version)
        queue.dispatch_commit = self.flow.git("rev-parse", "HEAD")
        queue.settings(enabled=True, autoEnroll=True, owner="我")

        def tick():
            director_scheduler.dispatch_version(server.DEVICE_CONTROLLER, queue.store, queue.manager, queue.project,
                                                queue.version, lambda: queue.analysis, director_execution.advance)
            return {row["requirementId"]: row for row in queue.snapshot()["items"]}

        return queue, tick

    def test_overlapping_work_uses_reviewed_commit_while_device_acceptance_is_pending(self):
        queue, tick = self.handoff_queue()
        # B needs A's accepted behavior. C only edits the same code as A.
        queue.report["findings"] = [
            {"kind": "code_overlap", "certainty": "confirmed", "requirementIds": [queue.a, key]}
            for key in (queue.b, queue.c, queue.d)]
        rows = tick()
        self.assertTrue(rows[queue.a]["started"], rows[queue.a]["reason"])
        self.assertFalse(rows[queue.c]["started"])
        predecessor = server.TASKS[rows[queue.a]["taskId"]]
        predecessor.update(stage="commit", activeJob=None, jobState="idle")
        predecessor["execution"].update(status="complete", review={"verdict": "pass"},
                                        result={"manual_cases": [{"title": "设备用例", "required": True}]})
        rows = tick()
        self.assertFalse(rows[queue.c]["started"])

        self.flow.git("checkout", "-qb", "delivered")
        (self.flow.repo / "game.txt").write_text("reviewed implementation")
        self.flow.git("add", "game.txt")
        self.flow.git("commit", "-qm", "deliver A")
        commit = self.flow.git("rev-parse", "HEAD")
        predecessor.update(stage="verify")
        predecessor["git"].update(committed=True, commitId=commit)
        with mock.patch.dict(predecessor, activeJob="execution", jobState="running"):
            self.assertFalse(tick()[queue.c]["started"])
        with mock.patch.dict(predecessor["execution"]["review"], verdict="needs_fix"):
            self.assertFalse(tick()[queue.c]["started"])
        queue.store = scheduler_fixture.DirectorStore(queue.store.manager.root)
        rows = tick()
        self.assertEqual(rows[queue.a]["status"], "waiting")
        self.assertFalse(predecessor["verification"]["approved"])
        self.assertFalse(rows[queue.b]["started"], rows[queue.b]["reason"])
        self.assertTrue(rows[queue.c]["started"], rows[queue.c]["reason"])
        successor = server.TASKS[rows[queue.c]["taskId"]]
        self.assertEqual(successor["worktree"]["dispatchCommit"], queue.dispatch_commit)
        context = server.planning_code_context(successor)
        server.ensure_dispatch_planning_view(context)
        self.assertEqual(self.flow.git("-C", context["cwd"], "show", "HEAD:game.txt"), "reviewed implementation")
        # Resume from the saved checkpoint all the way to the normal execution entry.
        successor.update(stage="plan", activeJob=None, jobState="idle")
        draft = self.flow.root / "overlap-plan.md"
        draft.write_text("# 修改现有关卡逻辑\n")
        successor["plan"].update(status="ready", result={"blocking_issues": []},
                                 markdown=draft.read_text(), draftPath=str(draft))
        with mock.patch.dict(predecessor["git"], commitId=queue.dispatch_commit):
            blocked = tick()[queue.c]
            self.assertEqual(blocked["status"], "blocked")
            self.assertIn("提交", blocked["reason"])
            self.assertFalse(successor["plan"]["approved"])
        tick()
        self.assertEqual(successor["stage"], "worktree")
        tick()
        self.assertEqual(self.flow.jobs[-1][0], "worktree")
        self.flow.jobs[-1][1]()
        checkout = Path(successor["worktree"]["path"])
        self.assertEqual((checkout / "game.txt").read_text(), "reviewed implementation")
        successor.update(activeJob=None, jobState="idle")

        # A reviewed follow-up commit must reach the real checkout before C can edit it.
        (self.flow.repo / "game.txt").write_text("reviewed follow-up")
        self.flow.git("commit", "-qam", "amend the implementation")
        followup = self.flow.git("rev-parse", "HEAD")
        predecessor["git"]["commitId"] = followup
        self.assertEqual(tick()[queue.c]["status"], "blocked")
        self.flow.git("-C", str(checkout), "merge", "--ff-only", followup)
        self.assertEqual((checkout / "game.txt").read_text(), "reviewed follow-up")
        # Even a reachable side commit cannot supersede A's original delivery by itself.
        fork = self.flow.git("commit-tree", queue.dispatch_commit + "^{tree}", "-p", queue.dispatch_commit,
                             "-m", "separate history from the same version")
        self.flow.git("-C", str(checkout), "merge", "--no-edit", fork)
        with mock.patch.dict(predecessor["git"], commitId=fork):
            self.assertEqual(tick()[queue.c]["status"], "blocked")
        next_step = tick()[queue.c]
        self.assertEqual(next_step["status"], "running", next_step["reason"])
        self.assertEqual(successor["activeJob"], "execution")

        # A real device job reads the commit. New overlapping work may also start during that run.
        predecessor.update(activeJob="deviceAcceptance", jobState="running",
                           deviceAcceptance={"status": "running", "runs": []})
        queue.select(queue.d, True)
        rows = tick()
        self.assertTrue(rows[queue.d]["started"], rows[queue.d]["reason"])
        self.assertFalse(rows[queue.b]["started"], rows[queue.b]["reason"])
        self.assertFalse(predecessor["verification"]["approved"])

    def test_failed_case_holds_overlap_and_explicit_release_until_its_own_real_retest(self):
        queue, tick = self.handoff_queue()
        queue.report["findings"] = [{"kind": "code_overlap", "certainty": "confirmed",
                                     "requirementIds": [queue.a, queue.c]}]
        queue.report["dependencies"].append({**queue.report["dependencies"][0], "dependentId": queue.d})
        queue.select(queue.d, True)
        rows = tick()
        task = server.TASKS[rows[queue.a]["taskId"]]
        task.update(stage="verify", activeJob=None, jobState="idle")
        cases = [{"title": "打开首页", "required": True}, {"title": "升级后继续关卡", "required": True}]
        task["execution"].update(status="complete", review={"verdict": "pass"}, result={"manual_cases": cases})
        head = queue.dispatch_commit
        task["git"].update(committed=True, commitId=head)
        queue.store.release_dependency(queue.project, queue.version, queue.b, queue.a, task["id"], head)
        screenshot = [{"type": "screenshot"}]
        base = {"commitId": head, "caseDigest": device_acceptance.case_digest(task), "platform": "ios",
                "deviceKind": "real", "deviceId": "phone-one", "finishedAt": "now"}
        runs = [{**base, "id": "original", "status": "needs_review",
                 "cases": [{"index": 0, "status": "passed", "evidence": screenshot},
                           {"index": 1, "status": "failed", "evidence": screenshot}]}]
        task["deviceAcceptance"] = {"status": "needs_review", "runs": runs}
        runs.append({**base, "id": "partial", "status": "partial", "caseScope": "subset", "selectedCaseIndexes": [0],
                     "cases": [{"index": 0, "status": "passed", "evidence": screenshot},
                               {"index": 1, "status": "not_run", "evidence": []}]})
        device_acceptance.recompute(server.DEVICE_CONTROLLER, task)
        rows = tick()
        self.assertIn("iOS 「升级后继续关卡」", rows[queue.a]["reason"])
        self.assertIn("Android", rows[queue.a]["reason"])
        for key in (queue.b, queue.c, queue.d):
            self.assertFalse(rows[key]["started"], rows[key])

        retest = {**base, "id": "retest", "status": "partial", "deviceId": "phone-two",
                  "caseScope": "subset", "selectedCaseIndexes": [1],
                  "cases": [{"index": 0, "status": "not_run", "evidence": []},
                            {"index": 1, "status": "passed", "evidence": screenshot}]}
        for change in ({"deviceKind": "emulator"}, {"platform": "android"}, {"commitId": "1" * 40},
                       {"caseDigest": "old"}, {"status": "interrupted"}, {"status": "cancelled"},
                       {"finishedAt": ""}, {"cleanupError": "log session open"}, {"selectedCaseIndexes": [0]},
                       {"cases": [{"index": 1, "status": "passed", "evidence": []}]}):
            with self.subTest(change=change), mock.patch.dict(task["deviceAcceptance"], runs=[*runs, {**retest, **change}]):
                self.assertFalse(director_execution.overlap_commit(task))

        runs.append(retest)
        device_acceptance.recompute(server.DEVICE_CONTROLLER, task)
        self.assertFalse(task["verification"]["approved"])
        # The release and the overlap both need an implementation that still passes the current business checks.
        failed_check = {"check_id": "CODE-02", "scope": "current task", "check": "Compilation", "status": "failed",
                        "result": "CS1002", "evidence": "Current task compilation failed"}
        with mock.patch.dict(task["execution"]["result"], verification=[failed_check]):
            rows = tick()
            for key in (queue.b, queue.c):
                self.assertFalse(rows[key]["started"], rows[key])
                self.assertIn("CODE-02", rows[key]["reason"])
        rows = tick()
        for key in (queue.b, queue.c):
            self.assertTrue(rows[key]["started"], rows[key])
        self.assertFalse(rows[queue.d]["started"])
        self.assertFalse(task["verification"]["approved"])

    def test_completed_required_suite_still_delivers_when_an_optional_case_failed(self):
        self.flow.advance()
        task = self.flow.idle("verify")
        cases = [{"title": "打开首页", "required": True}, {"title": "Android：可选动画", "required": False}]
        task["execution"].update(status="complete", review={"verdict": "pass"}, result={"manual_cases": cases})
        head = self.flow.git("rev-parse", "HEAD")
        task["git"].update(committed=True, commitId=head)
        run = {"status": "passed", "commitId": head, "caseDigest": device_acceptance.case_digest(task), "finishedAt": "now",
               "cases": [{"index": 0, "status": "passed", "evidence": [{"type": "screenshot"}]},
                         {"index": 1, "status": "failed", "evidence": [{"type": "screenshot"}]}]}
        task["deviceAcceptance"] = {"runs": [{**run, "id": platform, "platform": platform} for platform in ("android", "ios")]}
        with mock.patch.dict(task["deviceAcceptance"]["runs"][1], status="failed"):
            self.assertEqual(device_acceptance.unresolved_device_failures(task), {("android", 1): "Android：可选动画"})
        device_acceptance.recompute(server.DEVICE_CONTROLLER, task)
        self.assertTrue(task["verification"]["approved"])
        receipt = {"taskId": task["id"], "commitId": head}
        self.assertEqual(director_execution._overlap_revision(server.DEVICE_CONTROLLER, receipt, first_dispatch=True), head)

    def test_manual_case_review_resolves_only_its_case_and_unknown_failure_needs_a_full_retest(self):
        self.flow.advance()
        task = self.flow.idle("verify")
        cases = [{"title": title, "required": True} for title in ("打开首页", "继续关卡")]
        task["execution"].update(status="complete", review={"verdict": "pass"}, result={"manual_cases": cases})
        task["git"].update(committed=True, commitId="a" * 40)
        base = {"commitId": "a" * 40, "caseDigest": device_acceptance.case_digest(task),
                "platform": "ios", "finishedAt": "today"}
        original = {**base, "id": "original", "status": "failed",
                    "cases": [{"index": i, "status": "failed"} for i in (0, 1)]}
        evidence = [{"type": "screenshot", "path": "case-001/screen.png"}]
        retest = {**base, "id": "retest", "status": "needs_review", "caseScope": "subset", "selectedCaseIndexes": [1],
                  "cases": [{"index": 0, "status": "not_run"},
                            {"index": 1, "suiteIndex": 0, "status": "needs_review", "evidence": evidence}]}
        task["deviceAcceptance"] = {"status": "needs_review", "runs": [original, retest]}
        screen = server.task_dir(task["id"]) / "device-acceptance" / "retest" / evidence[0]["path"]
        screen.parent.mkdir(parents=True)
        screen.write_bytes(SCREENSHOT_PNG)
        payload = {"runId": "retest", "caseIndex": 1, "decision": "passed", "note": "已核对截图中的关卡进度"}
        with self.assertRaisesRegex(server.WorkflowError, "未选择"):
            server.review_device_acceptance(task["id"], {**payload, "caseIndex": 0})
        server.review_device_acceptance(task["id"], payload)
        self.assertEqual(device_acceptance.unresolved_device_failures(task), {("ios", 0): "打开首页"})
        self.assertFalse(director_execution.overlap_commit(task))

        original["cases"] = []  # Historical receipt without per-case detail.
        self.assertEqual(set(device_acceptance.unresolved_device_failures(task)), {("ios", None)})
        task["deviceAcceptance"]["runs"].append({**base, "id": "full", "status": "passed",
            "cases": [{"index": i, "status": "passed", "evidence": [{"type": "screenshot"}]} for i in (0, 1)]})
        self.assertEqual(director_execution.overlap_commit(task), "a" * 40)
        self.assertFalse(task["verification"]["approved"])  # Android still has no acceptance run.

    def test_idle_bound_dependency_wait_adopts_mode_without_dispatch_or_touching_unselected_peer(self):
        fixture = scheduler_fixture.VersionDispatchTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.settings(enabled=True)
        fixture.select(fixture.b, True)
        bound = str(uuid.uuid4())
        peer = str(uuid.uuid4())
        fixture.manager.bind(fixture.b, fixture.project, bound)
        fixture.manager.bind(fixture.c, fixture.project, peer)
        fixture.profile["verification"] = {"directorAcceptanceMode": device_acceptance.DEVICE}
        fixture.controller.TASKS = {key: {"id": key, "acceptanceMode": device_acceptance.MANUAL} for key in (bound, peer)}
        fixture.controller.manual_completion_active = lambda task: False
        def apply(task_id, mode, platforms, *, return_task):
            self.assertFalse(return_task)
            fixture.controller.TASKS[task_id].update(acceptanceMode=mode, acceptancePlatforms=platforms)
        fixture.controller.set_acceptance_mode = mock.Mock(side_effect=apply)
        result = fixture.tick()
        self.assertEqual(result[fixture.b]["status"], "waiting")
        self.assertFalse(fixture.calls)
        fixture.tick()
        fixture.controller.set_acceptance_mode.assert_called_once_with(bound, device_acceptance.DEVICE, ["android", "ios"], return_task=False)
        self.assertEqual(fixture.controller.TASKS[peer]["acceptanceMode"], device_acceptance.MANUAL)
