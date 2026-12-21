from pathlib import Path
import json
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, RLock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import device_acceptance
import director_scheduler
import task_manager_http
from director_store import DirectorStore
from task_manager import Manager, ManagerError, manager_root
from test_task_manager import MAPPING, result
from test_task_manager_routes import FakeHandler


class VersionDispatchTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        root = manager_root(self.base)
        root.mkdir(parents=True)
        (root / "settings.json").write_text('{"enabled":true}')
        self.manager = Manager(root)
        self.version = "2.0"
        self.project = "sample"
        self.state = self.manager.connect_source(self.project, result([
            {"key": title, "title": title, "version": self.version, "owner": "我" if title != "D" else "同事"}
            for title in "ABCD"]), MAPPING, {})
        self.store = DirectorStore(root)
        self.a, self.b, self.c, self.d = [r["id"] for r in self.state["requirements"]]
        self.profile = {"id": self.project, "name": "Sample"}
        baseline_repo = self.base / "release"
        subprocess.run(["git", "init", "-q", "-b", "feature/2.0", str(baseline_repo)], check=True)
        subprocess.run(["git", "-C", str(baseline_repo), "-c", "user.name=Test", "-c", "user.email=test@example.org",
                        "commit", "-q", "--allow-empty", "-m", "release", "--no-gpg-sign"], check=True)
        self.profile["repoRoot"] = str(baseline_repo)
        self.dispatch_commit = subprocess.check_output(["git", "-C", str(baseline_repo), "rev-parse", "HEAD"], text=True).strip()
        self.controller = SimpleNamespace(LOCK=RLock(), TASKS={}, SERVER_SHUTTING_DOWN=Event(),
                                          task_dir=lambda key: self.base / "tasks" / key,
                                          PROJECT_PROFILE=self.profile, WorkflowError=RuntimeError, safe_log=lambda s, n: s[:n])
        self.report = {"dependencies": [{"prerequisiteId": self.a, "dependentId": self.b,
                                        "strength": "hard", "certainty": "confirmed"}],
                       "executionBatches": [[self.a, self.c, self.d], [self.b]]}
        self.analysis = Mock()
        self.analysis.last_dispatch_report.return_value = None
        self.analysis.get.return_value = {"status": "completed", "report": self.report}
        def snapshot(*args):
            run = self.analysis.get.return_value
            if run is None:
                return None
            return {"codeContext": {"commit": self.dispatch_commit, "dispatchCommit": self.dispatch_commit}, **run}
        self.analysis.get.side_effect = snapshot
        self.calls = []
        self.outcomes = {}
        self.ids = {}
        self.commits = []
        self.refused = set()

    def request(self, suffix, body=None, authorized=True):
        handler = FakeHandler("/api/task-manager/" + suffix, body, authorized)
        task_manager_http.handle(handler, runtime_base=self.base, method="POST" if body is not None else "GET",
                                 mode="hub", token="test", projects=lambda: [self.profile], task_lookup=Mock())
        return handler

    def settings(self, **fields):
        return self.request("director/settings", {"projectId": self.project, "version": self.version, **fields})

    def snapshot(self):
        return self.request("director?projectId=sample&version=2.0").result

    def select(self, key, selected):
        return self.request("director/select", {"projectId": self.project, "version": self.version,
                                                "requirementId": key, "selected": selected})

    def tick(self, observations=None):
        def advance(c, row, task_id, *, create, version, prerequisites, authorized, dispatch_commit=None):
            self.assertTrue(authorized())
            self.assertEqual(version, self.version)
            key = row["id"]
            if create:
                self.assertNotIn(key, self.ids)
                self.ids[key] = task_id
            self.assertEqual(self.ids[key], task_id)
            self.calls.append((row["title"], create, prerequisites))
            self.commits.append((row["title"], dispatch_commit))
            if key in self.refused:
                return {"taskId": task_id, "exists": True, "admitted": False, "status": "blocked", "reason": "基准不匹配"}
            return {"taskId": task_id, "exists": True, "status": self.outcomes.get(key, "running"), "reason": ""}
        director_scheduler.dispatch_version(self.controller, self.store, self.manager, self.project, self.version,
                                            lambda: self.analysis, advance, observations)
        return {item["requirementId"]: item for item in self.snapshot()["items"]}

    def test_queue_update_during_dispatch_wakes_idle_observation_and_respects_dependencies(self):
        self.settings(enabled=True)
        self.select(self.a, True)
        cache = {}
        self.tick(cache)
        self.tick(cache)
        count = len(self.calls)
        self.tick(cache)
        self.assertEqual(len(self.calls), count)
        first_id = self.ids[self.a]
        request = {"projectId": self.project, "version": self.version,
                   "changes": [{"requirementId": key, "selected": True} for key in (self.b, self.c)]}
        response = self.request("director/queue", request)
        self.assertEqual(response.status, 200)
        self.assertTrue(response.result["enabled"])
        self.assertEqual((response.result["projectId"], response.result["version"]), (self.project, self.version))
        saved = {item["requirementId"]: item for item in response.result["items"] if item["selected"]}
        self.assertEqual(set(saved), {self.a, self.b, self.c})
        self.assertEqual((saved[self.a]["taskId"], saved[self.b]["status"], saved[self.c]["status"]),
                         (first_id, "queued", "queued"))
        rows = self.tick(cache)
        self.assertEqual(rows[self.a]["taskId"], first_id)
        self.assertEqual(rows[self.b]["status"], "waiting")
        self.assertIn("A", rows[self.b]["reason"])
        self.assertEqual(rows[self.c]["status"], "running")
        self.assertEqual(self.request("director/queue", request).status, 200)
        self.outcomes[self.a] = "completed"
        self.tick(cache)
        self.assertEqual([(name, prerequisites) for name, create, prerequisites in self.calls if create],
                         [("A", []), ("C", []), ("B", [first_id])])

    def test_archived_predecessor_waits_without_repeated_dispatch_and_resumes_when_reopened(self):
        self.settings(enabled=True)
        self.select(self.a, True)
        self.select(self.b, True)
        self.outcomes[self.a] = "archived_unverified"
        self.tick()
        task = {"archivedAt": "2026-01-01", "updatedAt": "2026-01-01T00:00:00Z"}
        self.controller.TASKS[self.ids[self.a]] = task
        self.calls.clear()
        self.store = DirectorStore(self.store.manager.root)
        rows = self.tick()
        self.assertEqual(self.calls, [])
        self.assertFalse(rows[self.b]["started"])
        self.assertIn("已归档", rows[self.b]["reason"])
        task.pop("archivedAt")
        self.outcomes[self.a] = "running"
        self.assertEqual(self.tick()[self.a]["status"], "running")
        self.assertNotIn(self.b, self.ids)
        self.outcomes[self.a] = "completed"
        self.assertTrue(self.tick()[self.b]["started"])

    def test_hold_does_not_hide_an_archived_evidence_gap(self):
        self.settings(enabled=True)
        self.select(self.a, True)
        self.tick()
        task_id = self.ids[self.a]
        self.controller.TASKS[task_id] = {"id": task_id, "archivedAt": "2026-01-01"}
        self.controller.get_task_state_copy = lambda key: dict(self.controller.TASKS[key])
        self.resolve([self.a, self.c], "hold")
        self.calls.clear()
        rows = self.tick()
        self.assertEqual(rows[self.a]["status"], "archived_unverified")
        self.assertFalse(self.calls)

    def test_selection_to_dispatch_repair_and_dependency_release_after_restart(self):
        self.settings(autoEnroll=True, owner="我")
        self.tick()
        self.assertFalse(self.calls)
        self.settings(enabled=True)
        self.assertEqual(self.tick()[self.b]["status"], "waiting")
        self.assertEqual(self.calls, [("A", True, []), ("C", True, [])])
        self.outcomes.update({self.a: "repair", self.c: "completed"})
        self.assertEqual(self.tick()[self.c]["status"], "completed")
        self.assertTrue(all(name in "AC" for name, _, _ in self.calls))
        self.settings(enabled=False)
        self.outcomes[self.a] = "completed"
        self.store = DirectorStore(self.store.manager.root)
        self.assertEqual(self.tick()[self.a]["status"], "repair")
        self.settings(enabled=True)
        rows = self.tick()
        self.assertTrue(rows[self.b]["selected"])
        self.assertFalse(rows[self.d]["selected"])
        self.assertIn(("B", True, [self.ids[self.a]]), self.calls)
        self.assertEqual(set(self.ids), {self.a, self.b, self.c})
        self.assertEqual(rows[self.b]["taskId"], self.ids[self.b])

    def test_missing_report_automatically_requests_analysis_and_unselected_owner_is_never_dispatched(self):
        self.settings(enabled=True)
        self.select(self.b, True)
        self.analysis.get.return_value = None
        self.analysis.start.return_value = {"status": "queued"}
        rows = self.tick()
        self.assertEqual(rows[self.b]["status"], "waiting")
        self.assertFalse(self.calls)
        self.analysis.start.assert_called_once()
        self.analysis.get.return_value = {"status": "partial", "report": self.report}
        rows = self.tick()
        self.assertEqual(rows[self.b]["status"], "waiting")
        self.assertIn("A", rows[self.b]["reason"])
        self.assertFalse(self.calls)
        self.assertEqual(self.select(self.b, False).status, 200)
        self.tick()
        self.assertFalse(self.calls)

    def test_waiting_rows_follow_the_exact_analysis_attempt_then_release_the_progress_link(self):
        self.settings(enabled=True)
        self.select(self.b, True)
        first = "ff9c0e23-1def-43bc-bbf3-970e246a7ab4"
        second = "aacb1f69-8c3e-4012-a601-ade597888253"
        for run_id in (first, second):
            self.analysis.get.return_value = {"status": "reading", "runId": run_id}
            rows = self.tick()
            self.assertEqual(rows[self.b]["analysisRunId"], run_id)
            self.assertFalse(rows[self.a]["analysisRunId"])
        self.analysis.get.return_value = {"status": "completed", "runId": second, "report": self.report}
        rows = self.tick()
        self.assertEqual(rows[self.b]["status"], "waiting")
        self.assertIn("A", rows[self.b]["reason"])
        self.assertFalse(rows[self.b]["analysisRunId"])
        self.assertFalse(self.calls)

    def test_started_tasks_resume_during_refresh_but_new_and_only_manually_linked_tasks_wait(self):
        self.settings(enabled=True)
        self.select(self.a, True)
        self.select(self.c, True)
        self.tick()
        # These rows predate admission receipts. The acceptance workflow only needs
        # its task, while the older discussion restores its known prerequisite check.
        with self.manager._connection() as db:
            db.execute("UPDATE director_entries SET prerequisites=NULL")
        self.controller.TASKS[self.ids[self.a]] = {"stage": "verify"}
        self.controller.TASKS[self.ids[self.c]] = {"stage": "discuss", "directorRequirementId": self.c}
        self.analysis.last_dispatch_report.return_value = self.report
        self.select(self.b, True)
        self.select(self.d, True)
        self.manager.bind(self.d, self.project, "manually-linked-task")
        self.controller.TASKS["manually-linked-task"] = {"stage": "execute", "activeJob": "execution"}
        run_id = "aacb1f69-8c3e-4012-a601-ade597888253"
        self.analysis.get.return_value = {"status": "analyzing", "runId": run_id}
        self.calls.clear()
        self.outcomes.update({self.a: "waiting", self.c: "blocked"})
        rows = self.tick()
        self.assertEqual(self.calls, [("A", False, []), ("C", False, [])])
        self.assertEqual((rows[self.a]["analysisRunId"], rows[self.c]["analysisRunId"]), ("", ""))
        self.assertEqual((rows[self.a]["status"], rows[self.c]["status"]), ("waiting", "blocked"))
        self.assertEqual(rows[self.b]["analysisRunId"], run_id)
        self.assertEqual((rows[self.d]["status"], rows[self.d]["started"]), ("running", False))
        self.controller.TASKS["manually-linked-task"].pop("activeJob")
        self.assertEqual(self.tick()[self.d]["analysisRunId"], run_id)
        self.analysis.last_dispatch_report.assert_called_once()

    def test_admitted_hard_dependency_still_reaches_the_worker_after_restart_and_user_hold_is_live(self):
        self.settings(enabled=True)
        self.select(self.a, True)
        self.select(self.b, True)
        self.outcomes[self.a] = "completed"
        self.tick()
        self.assertIn(("B", True, [self.ids[self.a]]), self.calls)
        self.store = DirectorStore(self.store.manager.root)
        self.controller.TASKS[self.ids[self.b]] = {"stage": "execute"}
        self.analysis.reset_mock()
        self.analysis.get.return_value = {"status": "error", "error": "分析服务不可用"}
        self.calls.clear()
        self.tick()
        self.assertEqual(self.calls, [("B", False, [self.ids[self.a]])])
        self.resolve([self.b, self.c], "hold")
        self.calls.clear()
        self.assertIn("你选择了暂不派发", self.tick()[self.b]["reason"])
        self.assertFalse(self.calls)
        self.resolve([self.b, self.c], "parallel")
        self.tick()
        self.assertEqual(self.calls, [("B", False, [self.ids[self.a]])])
        self.analysis.get.assert_not_called()
        self.analysis.last_dispatch_report.assert_called_once()

    def test_saved_hold_is_kept_for_a_new_task_even_if_the_next_report_omits_the_original_finding(self):
        self.settings(enabled=True)
        self.select(self.c, True)
        self.resolve([self.a, self.c], "hold")
        rows = self.tick()
        self.assertIn("你选择了暂不派发", rows[self.c]["reason"])
        self.assertFalse(self.calls)
        self.resolve([self.a, self.c], "parallel")
        self.assertTrue(self.tick()[self.c]["started"])

    def test_legacy_checkout_restores_prerequisite_and_never_treats_missing_history_as_free_to_start(self):
        self.settings(enabled=True)
        self.select(self.a, True)
        self.select(self.b, True)
        self.outcomes[self.a] = "completed"
        self.tick()
        with self.manager._connection() as db:
            db.execute("UPDATE director_entries SET prerequisites=NULL WHERE requirement_id=?", (self.b,))
        self.controller.TASKS[self.ids[self.b]] = {"stage": "worktree", "directorRequirementId": self.b}
        self.analysis.last_dispatch_report.return_value = None
        self.analysis.get.return_value = {"status": "reading", "runId": "missing-history"}
        self.calls.clear()
        self.assertEqual(self.tick()[self.b]["analysisRunId"], "missing-history")
        self.assertFalse(self.calls)
        self.analysis.last_dispatch_report.return_value = self.report
        rows = self.tick()
        self.assertEqual(self.calls, [("B", False, [self.ids[self.a]])])
        self.assertEqual(rows[self.b]["analysisRunId"], "")

    def test_first_dispatch_pins_new_and_prebound_work_and_rechecks_an_unadmitted_binding(self):
        self.settings(enabled=True)
        self.select(self.a, True)
        self.select(self.d, True)
        self.ids[self.d] = "manually-bound"
        self.manager.bind(self.d, self.project, self.ids[self.d])
        self.refused.add(self.d)
        rows = self.tick()
        self.assertEqual(self.commits, [("A", self.dispatch_commit), ("D", self.dispatch_commit)])
        self.assertFalse(rows[self.d]["started"])
        self.commits.clear()
        self.refused.clear()
        self.assertTrue(self.tick()[self.d]["started"])
        self.assertEqual(self.commits, [("A", None), ("D", self.dispatch_commit)])

    def test_single_requirement_waits_for_a_resolvable_revision_then_dispatches_without_version_analysis(self):
        self.manager.refresh_source(self.state["sources"][0]["id"], result([
            {"key": title, "title": title, "version": self.version if title == "A" else "next"}
            for title in "ABCD"]), apply_changes=True)
        self.settings(enabled=True)
        self.select(self.a, True)
        repo = self.profile["repoRoot"]
        subprocess.run(["git", "-C", repo, "branch", "-m", "main"], check=True)
        rows = self.tick()
        self.assertEqual((rows[self.a]["started"], rows[self.a]["status"]), (False, "waiting"))
        self.assertIn("版本", rows[self.a]["reason"])
        self.assertFalse(self.calls)
        subprocess.run(["git", "-C", repo, "branch", "-m", "feature/2.0"], check=True)
        self.assertTrue(self.tick()[self.a]["started"])
        self.assertEqual(self.commits, [("A", self.dispatch_commit)])
        self.analysis.get.assert_not_called()
        self.analysis.start.assert_not_called()

    def test_legacy_checkout_retains_its_actual_handoff_even_without_a_hard_edge_in_the_report(self):
        self.settings(enabled=True)
        self.select(self.c, True)
        self.tick()
        successor = self.ids[self.c]
        predecessor = "previous-handoff"
        self.controller.TASKS.update({successor: {"stage": "execute", "directorRequirementId": self.c},
                                      predecessor: {"stage": "verify"}})
        directory = self.controller.task_dir(successor)
        directory.mkdir(parents=True)
        path = directory / "director-handoff.json"
        with self.manager._connection() as db:
            db.execute("UPDATE director_entries SET prerequisites=NULL")
        self.analysis.last_dispatch_report.return_value = self.report
        self.calls.clear()
        path.write_text(json.dumps({"taskId": "unrelated", "predecessor": predecessor}))
        self.assertEqual(self.tick()[self.c]["status"], "blocked")
        self.assertFalse(self.calls)
        path.write_text(json.dumps({"taskId": successor, "predecessor": predecessor}))
        self.tick()
        self.assertEqual(self.calls, [("C", False, [predecessor])])

    def test_legacy_manually_linked_job_cannot_bypass_its_first_admission_by_having_been_observed(self):
        self.settings(enabled=True)
        self.select(self.a, True)
        self.select(self.c, True)
        self.tick()
        with self.manager._connection() as db:
            db.execute("UPDATE director_entries SET prerequisites=NULL WHERE requirement_id=?", (self.c,))
        # Pre-upgrade, observing a linked running job persisted started=True.
        # The task has no director ownership and has only just become idle.
        self.controller.TASKS[self.ids[self.c]] = {"stage": "execute", "jobState": "idle"}
        self.report["findings"] = [{"kind": "code_overlap", "certainty": "confirmed",
                                     "requirementIds": [self.a, self.c]}]
        self.calls.clear()
        rows = self.tick()
        self.assertIn("等待涉及同一段代码的需求「A」", rows[self.c]["reason"])
        self.assertEqual(self.calls, [("A", False, [])])
        self.analysis.last_dispatch_report.assert_not_called()

    def test_verified_report_failure_retries_when_selected_and_links_to_new_run(self):
        self.settings(enabled=True)
        self.select(self.b, True)
        old = "ff9c0e23-1def-43bc-bbf3-970e246a7ab4"
        new = "aacb1f69-8c3e-4012-a601-ade597888253"
        failure = {"status": "error", "runId": old, "error": "文档引文无效"}
        self.analysis.get.return_value = failure
        self.assertEqual(self.tick()[self.b]["analysisRunId"], old)
        self.analysis.start.assert_not_called()
        self.analysis.get.return_value = {**failure, "canRetryRejectedReport": True}
        self.analysis.start.return_value = {"status": "queued", "runId": new}
        self.assertEqual(self.tick()[self.b]["analysisRunId"], new)
        arguments = self.analysis.start.call_args.kwargs
        self.assertEqual(arguments["rejected_run_id"], old)
        self.assertTrue(arguments["authorized"]())
        self.select(self.b, False)
        self.assertFalse(arguments["authorized"]())
        self.select(self.b, True)
        self.settings(enabled=False)
        self.assertFalse(arguments["authorized"]())
        self.tick()
        self.analysis.start.assert_called_once()
        self.assertFalse(self.calls)

    def test_overlap_serializes_only_affected_work_and_rule_conflict_blocks_affected_rows(self):
        self.settings(enabled=True, autoEnroll=True, owner="我")
        self.report.update(dependencies=[], executionBatches=[[self.a, self.b, self.c, self.d]], findings=[
            {"kind": "code_overlap", "certainty": "confirmed", "requirementIds": [self.a, self.b]},
        ])
        rows = self.tick()
        self.assertEqual(rows[self.b]["reason"], "等待涉及同一段代码的需求「A」结束当前开发。")
        self.assertEqual([r[0] for r in self.calls], ["A", "C"])
        self.outcomes[self.a] = "completed"
        self.report["findings"].append({"kind": "rule_conflict", "certainty": "confirmed",
                                       "requirementIds": [self.b, self.d], "title": "相反的入组条件"})
        self.assertIn("规则有冲突", self.tick()[self.b]["reason"])

    def test_wait_target_follows_actual_gate_and_release_not_the_title(self):
        self.settings(enabled=True, autoEnroll=True, owner="我")
        self.report.update(dependencies=[], executionBatches=[[self.a, self.b, self.c]], findings=[
            {"kind": "code_overlap", "certainty": "confirmed", "requirementIds": [self.a, self.b]},
        ])
        self.outcomes[self.a] = "blocked"
        rows = self.tick()
        self.assertEqual([r[0] for r in self.calls], ["A", "C"])
        self.assertEqual(rows[self.b]["waitForRequirementId"], self.a)
        since = rows[self.b]["waitSince"]
        self.assertTrue(since)
        self.assertIn("解决当前阻塞", rows[self.b]["reason"])
        self.outcomes[self.a] = "running"
        self.store = DirectorStore(self.store.manager.root)
        row = self.tick()[self.b]
        self.assertEqual((row["waitForRequirementId"], row["waitSince"]), (self.a, since))
        self.assertIn("结束当前开发", row["reason"])
        self.outcomes[self.a] = "completed"
        row = self.tick()[self.b]
        self.assertTrue(row["started"])
        self.assertEqual((row["waitForRequirementId"], row["waitSince"]), ("", ""))
        self.assertEqual(sum(1 for name, create, _ in self.calls if name == "B" and create), 1)

    def test_dependency_and_explicit_order_waits_are_superseded_by_analysis(self):
        self.settings(enabled=True, autoEnroll=True, owner="我")
        self.assertEqual(self.tick()[self.b]["waitForRequirementId"], self.a)
        self.report.update(dependencies=[])
        self.resolve([self.c, self.b], "serial", [self.c, self.b])
        row = self.tick()[self.b]
        self.assertEqual(row["waitForRequirementId"], self.c)
        self.analysis.get.return_value = {"status": "analyzing", "runId": "new-analysis"}
        row = self.tick()[self.b]
        self.assertEqual((row["waitForRequirementId"], row["analysisRunId"]), ("", "new-analysis"))

    def test_overlap_wait_shows_the_peers_next_step_without_copying_task_details(self):
        requirements = {row["id"]: row for row in self.state["requirements"]}
        peer = {"started": True, "taskId": "task-a"}
        items = {self.a: peer, self.b: {"started": False}}
        report = {"findings": [{"kind": "code_overlap", "certainty": "confirmed", "requirementIds": [self.a, self.b]}]}
        detail = "https://test.invalid/?token=private\n" * 100
        for status, reason, expected in [
            ("waiting", "等待核对并提交当前实现，提交后按目标平台运行真机验收。", "核对并提交当前实现。"),
            ("waiting", "独立审查后等待实际人工验收记录。", "完成人工验收。"),
            ("blocked", "等待产品决定：" + detail, "确认待定的产品问题。"),
            ("blocked", director_scheduler.DISCUSSION_RULE_REVIEW, "核对原规则或补充变更依据。"),
            ("blocked", "子模块 工具库 准备失败。" + detail, "核对子模块并重试创建工作树。"),
            ("blocked", "方案仍有实施前阻塞：" + detail, "解决方案中的实施前阻塞。"),
            ("blocked", "缺少测试用例，请先补齐提交后的真机验收范围。", "补齐真机验收用例。"),
            ("blocked", detail, "解决当前阻塞，详情见该需求的执行记录。"),
            ("waiting", "同一工作树已有其他执行任务，等待可用。", "结束当前开发。"),
            ("running", "等待提交后绑定的目标平台真机验收结果。", "结束当前开发。"),
        ]:
            with self.subTest(status=status, expected=expected):
                peer.update(status=status, reason=reason)
                self.assertEqual(director_scheduler._conditions(self.b, requirements, items, report),
                                 ("等待涉及同一段代码的需求「A」" + expected, []))
        peer.update(status="waiting", reason="等待提交后绑定的目标平台真机验收结果。")
        wait, receipts = director_scheduler._conditions(self.b, requirements, items, report)
        self.assertIn("需求「A」", wait)
        self.assertEqual(receipts, [])
        peer["status"] = "completed"
        self.assertEqual(director_scheduler._conditions(self.b, requirements, items, report), ("", ["task-a"]))

    def resolve(self, ids, choice, order=None):
        payload = {"projectId": self.project, "version": self.version,
                   "requirementIds": ids, "choice": choice, "orderIds": order or []}
        if any(set(finding["requirementIds"]) == set(ids) for finding in self.report.get("findings", [])):
            run = {"projectId": self.project, "version": self.version, "status": "completed", "report": self.report,
                   "runId": "00000000-0000-4000-8000-000000000001"}
            payload["runId"] = run["runId"]
            service = Mock()
            service.get.return_value = run
            with patch("task_manager_analysis.get_service", return_value=service):
                return self.request("director/resolve", payload)
        return self.request("director/resolve", payload)

    def test_unbound_completion_requires_a_specific_code_delivery(self):
        self.settings(enabled=True)
        self.select(self.b, True)
        def completed(evidence):
            self.manager.set_progress(self.a, self.project, "completed", evidence=evidence,
                                      expected_revision=self.manager.state(self.project)["revision"])
        completed("另一工作树已经验收通过，尚未合入版本分支")
        self.assertIn("交接提交", self.tick()[self.b]["reason"])
        self.assertEqual(self.calls, [])
        completed("交接提交：" + self.dispatch_commit)
        self.assertTrue(self.tick()[self.b]["started"])
        self.assertIn(("B", True, [{"requirementId": self.a, "externalCommit": self.dispatch_commit}]), self.calls)
        self.controller.TASKS[self.ids[self.b]] = {"stage": "execute"}
        self.calls.clear()
        completed("旧交接提交已撤回，等待重新登记。")
        self.assertIn("交接提交", self.tick()[self.b]["reason"])
        self.assertEqual(self.calls, [])
        self.analysis.last_dispatch_report.return_value = self.report
        completed("交接提交：" + "d" * 40)
        self.tick()
        self.assertIn(("B", False, [{"requirementId": self.a, "externalCommit": "d" * 40}]), self.calls)

    def test_confirmed_material_and_exact_product_answer_can_release_without_code(self):
        items = self.snapshot()["items"]
        items = {row["requirementId"]: row for row in items}
        requirements = {row["id"]: row for row in self.state["requirements"]}
        edge = self.report["dependencies"][0]
        edge.update(handoffKind="material", handoffReference="交付格式为整数秒",
                    evidence=[{"kind": "document", "sourceId": "D001", "quote": "交付格式为整数秒"}])
        self.report["_documentOwners"] = {"D001": [self.a]}
        reason, receipts = director_scheduler._conditions(self.b, requirements, items, self.report)
        self.assertEqual((reason, receipts[0]["material"]), ("", "交付格式为整数秒"))
        self.report["_documentOwners"]["D001"] = [self.c]
        self.assertIn("补齐", director_scheduler._conditions(self.b, requirements, items, self.report)[0])
        edge.update(handoffKind="decision", handoffReference="使用什么口径？")
        self.report["decisionBrief"] = {"agenda": [{"title": "分组", "discussionStage": "first",
                                                    "requirementIds": [self.a, self.b], "decisions": [edge["handoffReference"]]}]}
        answer = {"requirementIds": [self.a, self.b], "question": edge["handoffReference"], "answer": "保留累计值", "choice": "custom"}
        def conditions(row):
            return director_scheduler._conditions(self.b, requirements, items, self.report, publication={"answers": {"1": row}})
        self.assertEqual(conditions(answer), ("", []))
        for changes in ({"choice": "defer"}, {"requirementIds": [self.b]}, {"question": "其他问题"}, {"scenario": "另一批人"}):
            self.assertIn("同步答案", conditions({**answer, **changes})[0])

    def test_new_conflict_between_same_pair_preserves_only_confirmed_choices(self):
        self.settings(enabled=True)
        self.select(self.a, True)
        first = {"id": "F1", "kind": "code_overlap", "certainty": "confirmed", "requirementIds": [self.a, self.b],
                 "title": "共用入口", "explanation": "两个功能共用入口", "impact": "同一方法会同时修改",
                 "evidence": [{"kind": "code", "sourceId": "entry.py", "quote": "def enter():"}]}
        self.report.update(findings=[first], dependencies=[])
        self.resolve([self.a, self.b], "parallel")
        self.report["findings"] = [{**first, "id": "new-id", "title": "入口共用"}]
        self.assertTrue(self.tick()[self.a]["started"])
        self.controller.TASKS[self.ids[self.a]] = {"stage": "plan"}
        self.report["findings"].append({**first, "id": "F2", "kind": "rule_conflict", "title": "入组条件互斥"})
        self.analysis.last_dispatch_report.return_value = self.report
        self.calls.clear()
        self.assertIn("入组条件互斥", self.tick()[self.a]["reason"])
        self.assertEqual(self.calls, [])
        self.resolve([self.a, self.b], "parallel")
        self.assertEqual(self.tick()[self.a]["status"], "running")

    def test_reopened_predecessor_blocks_an_already_admitted_successor_in_reverse_visit_order(self):
        self.settings(enabled=True)
        self.select(self.a, True)
        self.select(self.b, True)
        self.outcomes[self.a] = "completed"
        self.tick()
        self.controller.TASKS[self.ids[self.b]] = {"stage": "execute"}
        self.controller.TASKS[self.ids[self.a]] = {"stage": "verify", "directorRequirementId": self.a}
        answers = {"q": {"requirementIds": [self.a], "question": "哪组？", "answer": "新用户", "choice": "custom"}}
        self.store.publish_decisions(self.project, self.version, "v2", answers, expected_revision="",
                                     catalog_revision=self.manager.state(self.project)["revision"])
        real_state = self.store.state
        def reversed_state(*args, **kwargs):
            snapshot = real_state(*args, **kwargs)
            snapshot["items"].reverse()
            return snapshot
        self.calls.clear()
        with patch.object(self.store, "state", side_effect=reversed_state):
            self.assertIn("业务决定已变更", self.tick()[self.b]["reason"])
        self.assertNotIn("B", [call[0] for call in self.calls])

    def test_dependency_release_is_scoped_to_a_bound_reviewed_commit_and_preserves_other_gates(self):
        self.settings(enabled=True, autoEnroll=True, owner="我")
        hard = self.report["dependencies"][0]
        self.report["dependencies"].append({**hard, "dependentId": self.c})
        self.outcomes[self.a] = "waiting"
        rows = self.tick()
        task_id = rows[self.a]["taskId"]
        commit = self.dispatch_commit
        predecessor = {"id": task_id, "directorRequirementId": self.a, "stage": "verify",
                       "acceptanceMode": device_acceptance.DEVICE, "verification": {"approved": False},
                       "git": {"committed": True, "commitId": commit},
                       "execution": {"status": "complete", "review": {"verdict": "pass"}}}
        self.controller.TASKS[task_id] = predecessor
        self.assertFalse(self.tick()[self.b]["started"])
        for project, version in [("another-project", self.version), (self.project, "another-version")]:
            with self.subTest(project=project, version=version), self.assertRaises(ManagerError):
                self.store.release_dependency(project, version, self.b, self.a, task_id, commit)
        self.store.release_dependency(self.project, self.version, self.b, self.a, task_id, commit)
        self.store = DirectorStore(self.store.manager.root)

        # The real handoff revalidates the implementation, including the
        # post-commit case list. A scoped release cannot waive that gate.
        self.assertFalse(self.tick()[self.b]["started"])
        predecessor["execution"]["result"] = {"manual_cases": [{"title": "设备用例", "required": True}]}

        for value in [{"committed": False}, {"commitId": "f" * 40}]:
            with self.subTest(changed=value), patch.dict(predecessor["git"], value):
                self.assertFalse(self.tick()[self.b]["started"])
        self.manager.bind(self.a, self.project, "different-task")
        self.controller.TASKS["different-task"] = {**predecessor, "id": "different-task"}
        self.assertFalse(self.tick()[self.b]["started"])
        self.manager.bind(self.a, self.project, task_id)

        self.report["dependencies"].append({**hard, "prerequisiteId": self.d})
        self.assertIn("「D」", self.tick()[self.b]["reason"])
        self.report["dependencies"].pop()
        self.report["findings"] = [{"kind": "rule_conflict", "certainty": "confirmed",
                                    "requirementIds": [self.a, self.b], "title": "相反的入组条件"}]
        self.assertIn("规则有冲突", self.tick()[self.b]["reason"])
        self.resolve([self.a, self.b], "serial", [self.a, self.b])
        self.assertIn("按你选定的顺序", self.tick()[self.b]["reason"])
        self.resolve([self.a, self.b], "hold")
        self.assertIn("暂不派发", self.tick()[self.b]["reason"])
        self.resolve([self.a, self.b], "parallel")
        rows = self.tick()
        self.assertTrue(rows[self.b]["started"], rows[self.b]["reason"])
        self.assertIn(("B", True, [{"taskId": task_id, "commitId": commit}]), self.calls)
        self.assertFalse(rows[self.c]["started"], rows[self.c]["reason"])
        self.assertEqual(rows[self.a]["status"], "waiting")
        self.assertFalse(predecessor["verification"]["approved"])

    def test_saved_conflict_choice_controls_dispatch_order(self):
        self.settings(enabled=True, autoEnroll=True, owner="我")
        self.report.update(dependencies=[], executionBatches=[[self.a, self.b, self.c, self.d]], findings=[
            {"kind": "rule_conflict", "certainty": "confirmed", "requirementIds": [self.a, self.b], "title": "相反的入组条件"},
        ])
        rows = self.tick()
        self.assertIn("请在版本分析页选择", rows[self.a]["reason"])
        self.assertEqual([r[0] for r in self.calls], ["C"])
        self.assertEqual(self.resolve([self.a], "serial", [self.a]).status, 400)
        self.assertEqual(self.resolve([self.a, self.b], "serial", [self.a]).status, 400)
        self.assertEqual(self.resolve([self.a, self.b], "later").status, 400)
        saved = self.resolve([self.a, self.b], "serial", [self.a, self.b])
        self.assertEqual(saved.status, 200)
        self.assertEqual(self.request("director/resolutions?projectId=sample&version=2.0").result["resolutions"][0]["orderIds"],
                         [self.a, self.b])
        rows = self.tick()
        self.assertIn("按你选定的顺序", rows[self.b]["reason"])
        self.assertIn("A", [r[0] for r in self.calls])
        self.assertNotIn("B", [r[0] for r in self.calls])
        self.outcomes[self.a] = "completed"
        self.tick()
        self.tick()
        self.assertIn(("B", True, [self.ids[self.a]]), self.calls)

    def test_saved_hold_and_parallel_choices(self):
        self.settings(enabled=True, autoEnroll=True, owner="我")
        self.report.update(dependencies=[], executionBatches=[[self.a, self.b, self.c, self.d]], findings=[
            {"kind": "rule_conflict", "certainty": "confirmed", "requirementIds": [self.a, self.b], "title": "相反的入组条件"},
        ])
        self.resolve([self.a, self.b], "hold")
        self.assertIn("暂不派发", self.tick()[self.a]["reason"])
        self.assertEqual([r[0] for r in self.calls], ["C"])
        self.resolve([self.b, self.a], "parallel")
        self.tick()
        self.assertEqual(sorted({r[0] for r in self.calls}), ["A", "B", "C"])

    def test_routes_reject_invalid_selection_unknown_project_and_unsigned_requests(self):
        self.assertTrue(self.request("context", authorized=False).result["versionDirector"])
        self.assertEqual(self.request("director?projectId=sample&version=2.0", authorized=False).status, 403)
        self.assertEqual(self.request("director?projectId=other&version=2.0").status, 404)
        self.assertEqual(self.request("director?projectId=sample&version=2.0&version=3").status, 400)
        self.assertEqual(self.settings(enabled=1).status, 400)
        self.assertEqual(self.select(self.a, "false").status, 400)
        queue = {"projectId": self.project, "version": self.version,
                 "changes": [{"requirementId": self.a, "selected": True}]}
        self.assertEqual(self.request("director/queue", queue, authorized=False).status, 403)
        self.assertEqual(self.request("director/queue", {**queue, "projectId": "other"}).status, 404)
        self.assertEqual(self.request("director/queue", {**queue, "version": "another-version"}).status, 404)
        self.assertEqual(self.request("director/queue", {**queue, "changes": "all"}).status, 400)
        self.assertFalse(any(item["selected"] for item in self.snapshot()["items"]))
        self.assertFalse(self.snapshot()["enabled"])

    def test_analysis_uses_target_checkout_and_an_input_change_during_planning_prevents_dispatch(self):
        repo = self.base / "repo"
        checkout = self.base / "version checkout"
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.org",
                        "commit", "-q", "--allow-empty", "-m", "initial"], check=True)
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "feature/2.0", str(checkout)], check=True)
        self.profile["repoRoot"] = str(repo)
        self.settings(enabled=True)
        self.select(self.a, True)

        def change_during_analysis(project, version, catalog, profile):
            self.assertEqual(Path(profile["repoRoot"]).resolve(), checkout.resolve())
            self.manager.set_progress(self.a, project, "deferred", expected_revision=catalog["revision"])
            return {"status": "completed", "report": self.report, "codeContext": {
                "commit": self.dispatch_commit, "dispatchCommit": self.dispatch_commit}}

        self.analysis.get.side_effect = change_during_analysis
        self.tick()
        self.assertFalse(self.calls)
