"""Manager and director, using local task files and actual temporary Git branches."""
import copy
import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import delivery_console
import director_decision_revision as revision
import director_execution
import director_scheduler
import manager_delivery
import test_manager_delivery as manager_fixture


class ManagerHandoffTests(unittest.TestCase):
    def setUp(self):
        f = self.f = manager_fixture.SharedVersionTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.profile["name"] = "Local"
        f.git("branch", "work/small", f.head)
        f.task.update(stage="execute", acceptanceMode="device_after_commit", git={"committed":False},
                      verification={"approved":False}, updatedAt="2026-10-01T09:00:00Z")
        f.task["worktree"].update(branch="work/small", base=f.task["worktree"]["preparedCommit"])
        f.task["execution"].update(status="interrupted", automaticRecovery={"enabled":False,"status":"paused"})
        f.write_task()
        self.original = f.path.read_bytes()
        f.store.configure("one", "2.0", enabled=True)
        f.store.select("one", "2.0", f.first, True)

    def get(self, path):
        from test_task_manager_routes import FakeHandler
        from task_manager_http import handle
        handler = FakeHandler("/api/task-manager/" + path)
        handle(handler, runtime_base=self.f.base, method="GET", mode="hub", token="token",
               projects=lambda:[self.f.profile], task_lookup=Mock(side_effect=AssertionError("worker access")))
        self.assertEqual(handler.status, 200)
        return handler.result

    def views(self):
        f = self.f
        return [self.get("tasks?project=one")["tasks"][0]["deliveryStatus"],
                self.get("director?projectId=one&version=2.0")["items"][0]["deliveryStatus"],
                delivery_console.inbox(f.base, [f.profile])["groups"][0]["deliveryStatus"],
                delivery_console.board(f.base, "one", f.repo, "2.0")["tasks"][0]["deliveryStatus"]]

    def test_reads_current_git_even_when_task_did_not_change(self):
        f = self.f
        f.git("branch", "-f", "work/small", f.task["worktree"]["base"])
        for status in self.views():
            self.assertEqual((status["action"], status["category"]), ("pause", "mine"))
        f.git("branch", "-f", "work/small", f.head)
        for status in self.views():
            self.assertEqual((status["action"], status["category"], status["commit"]), ("reconcile", "mine", f.head))
            self.assertIs(status["included"], True)
            self.assertTrue(status["hold"])
        self.assertEqual(self.original, f.path.read_bytes())
        self.assertFalse(f.store.state("one", "2.0")["items"][0]["started"])
        f.path.write_text("{")
        self.assertEqual(self.get("tasks?project=one")["unreadable"], [f.key])
        self.assertIn("deliveryError", self.get("director?projectId=one&version=2.0")["items"][0])

    def controller(self):
        from types import SimpleNamespace
        from threading import RLock, Event
        f = self.f
        return SimpleNamespace(LOCK=RLock(), TASKS={f.key:f.task}, SERVER_SHUTTING_DOWN=Event(),
                               PROJECT_PROFILE=f.profile, WorkflowError=RuntimeError,
                               get_task_state_copy=lambda key:copy.deepcopy(f.task))

    def test_prior_wait_does_not_hide_a_result_or_admit_or_rewrite_it(self):
        f = self.f
        lease = f.store.claim("one", "2.0", f.first)
        f.store.finish("one", "2.0", f.first, lease["token"], "waiting", "等待旧条件")
        row = self.get("director?projectId=one&version=2.0")["items"][0]
        self.assertEqual(row["reason"], row["deliveryStatus"]["next"])
        self.assertEqual(row["queueReason"], "等待旧条件")
        self.assertEqual(f.store.state("one", "2.0")["items"][0]["reason"], "等待旧条件")
        controller = self.controller()
        no_dispatch = Mock(side_effect=AssertionError("unexpected dispatch"))
        original = copy.deepcopy(f.task)
        def references(*args, **kwargs):
            self.assertFalse(controller.LOCK._is_owned())
            return read_refs(*args, **kwargs)
        read_refs = delivery_console.references
        with patch("delivery_console.references", side_effect=references):
            for _ in range(2):
                director_scheduler.dispatch_version(controller, f.store, f.manager, "one", "2.0",
                                                    no_dispatch, no_dispatch)
            held = director_execution.advance(controller, {"id":f.first}, f.key, version="2.0",
                                              dispatch_commit="1"*40)
        self.assertFalse(held["admitted"])
        self.assertEqual(held["reason"], row["reason"])
        self.assertEqual(f.store.state("one", "2.0")["items"][0]["reason"], row["reason"])
        self.assertFalse(f.store.state("one", "2.0")["items"][0]["started"])
        self.assertEqual(original, f.task)
        self.assertEqual(self.original, f.path.read_bytes())

    def test_pending_package_cannot_release_nonreviewed_or_moved_revision(self):
        f = self.f
        f.task.update(stage="verify", git={"committed":True, "commitId":f.head, "commitSource":"controller"},
                      deviceAcceptance={"status":"waiting_build","runs":[]}, userCommitOverride={"status":"active"})
        f.write_task()
        c = self.controller()
        for s in self.views():
            self.assertEqual((s["action"], s["category"]), ("preflight","mine"))
            self.assertFalse(s["preflight"]["ready"])
        self.assertTrue(director_execution.delivery_hold(c, f.task, "2.0"))
        self.assertFalse(director_execution.overlap_commit(f.task))
        f.task["execution"]["status"] = "complete"
        f.write_task()
        for s in self.views():
            self.assertEqual((s["action"],s["category"]), ("device","external"))
            self.assertFalse(s["hold"])
            self.assertTrue(s["risks"])
        self.assertIsNone(director_execution.delivery_hold(c, f.task, "2.0"))
        for phase in ("interrupted", "error"):
            with patch.dict(f.task["deviceAcceptance"], status=phase):
                self.assertTrue(director_execution.delivery_hold(c, f.task, "2.0"))
                self.assertFalse(director_execution.overlap_commit(f.task))
        f.git("checkout", "-q", "work/small")
        f.git("commit", "-q", "--allow-empty", "-m", "Unreviewed follow-up")
        for s in self.views():
            self.assertEqual(s["action"],"preflight")
        self.assertTrue(director_execution.delivery_hold(c, f.task, "2.0"))
        with self.assertRaisesRegex(RuntimeError, "前置需求"):
            director_execution._overlap_revision(c, {"taskId":f.key,"commitId":f.head}, first_dispatch=True)
        self.assertFalse(f.task["verification"]["approved"])

    def test_decision_change_cannot_reset_a_paused_or_unregistered_implementation(self):
        f = self.f
        f.task["directorDecisionPending"] = {}
        c = self.controller()
        for head in (f.head, f.task["worktree"]["base"]):
            f.git("branch", "-f", "work/small", head)
            with self.subTest(head=head):
                original = copy.deepcopy(f.task)
                result = director_execution.advance(c, {"id": f.first}, f.key, version="2.0")
                self.assertFalse(result["admitted"])
                self.assertEqual(result["status"], "waiting")
                self.assertEqual(original, f.task)

    def test_held_vote_keeps_work_then_requires_explicit_current_checkout_confirmation(self):
        import server
        f = self.f
        tree = f.base / "existing"
        f.git("worktree", "add", "-q", str(tree), "work/small")
        f.task["worktree"].update(path=str(tree), status="ready")
        f.task.update(directorRequirementId=f.first, commitAuthorization={"enabled":True})
        original = copy.deepcopy(f.task)
        with patch.multiple(server, PROJECT_ID="one", RUNTIME_BASE=f.base, TASK_ROOT=f.path.parents[1],
                            PROJECT_PROFILE=f.profile, REPO_ROOT=f.repo, TASKS={f.key:f.task}), \
                patch.object(server, "save_task_locked"), patch.object(server, "launch_job") as launch:
            def publish(answer):
                f.store.publish_decisions("one", "2.0", "run", {"q": {
                    "requirementIds":[f.first], "question":"计时多久", "answer":answer}},
                    expected_revision=f.store.publication("one","2.0")["revision"],
                    catalog_revision=f.manager.state("one")["revision"])

            def tick():
                director_scheduler.dispatch_version(server, f.store, f.manager, "one", "2.0",
                                                    Mock(), Mock(side_effect=AssertionError("unexpected dispatch")))
                return f.store.state("one","2.0")["items"][0]

            def confirm(run_id):
                revision.control(server, f.key, "retry", run_id)

            publish("一秒")
            row = tick()
            self.assertEqual(row["reason"], revision.DELIVERY_WAIT)
            self.assertFalse(row["started"])
            first = f.task[revision.JOB]["id"]
            self.assertIn("一秒", f.task[revision.JOB]["error"])
            tick()
            self.assertEqual(f.task[revision.JOB]["id"], first)
            self.assertEqual(f.task["execution"], original["execution"])
            self.assertNotIn("commitAuthorization", f.task)
            archive = json.loads(Path(f.task["directorDecisionSnapshot"]).read_text())
            self.assertEqual(archive["execution"], original["execution"])
            self.assertEqual(archive["worktree"], original["worktree"])
            self.assertEqual(archive["commitAuthorization"], original["commitAuthorization"])
            publish("两秒")
            with self.assertRaisesRegex(server.WorkflowError, "业务决定"):
                confirm(first)
            tick()
            second = f.task[revision.JOB]["id"]
            self.assertNotEqual(first, second)
            with self.assertRaisesRegex(server.WorkflowError, "业务决定"):
                confirm(first)
            f.git("-C", str(tree), "commit", "-qm", "new work", "--allow-empty")
            confirm(second)
            self.assertEqual(f.task["execution"], original["execution"])
            self.assertNotEqual(second, f.task[revision.JOB]["id"])
            confirm(f.task[revision.JOB]["id"])
            self.assertEqual(f.task["stage"], "discuss")
            self.assertEqual(f.task["worktree"]["preparedCommit"], f.git("rev-parse", "work/small"))
            self.assertFalse(f.task["verification"]["approved"])
            self.assertFalse(f.task["git"]["committed"])
            self.assertNotIn("directorDecisionPending", f.task)
            self.assertEqual((tree / "feature").read_text(), "implemented")
            launch.assert_not_called()

    def test_director_rechecks_checkout_after_waiting_for_a_job_slot(self):
        import server
        import test_director_execution
        workflow = test_director_execution.DirectorExecutionTests()
        workflow.setUp()
        self.addCleanup(workflow.doCleanups)
        task, _ = workflow.local_change_discussion()
        workflow.advance()
        workflow.advance()
        workflow.jobs[-1][1]()
        workflow.idle("execute")
        self.assertEqual(workflow.advance()["status"], "running")
        callback = workflow.jobs[-1][1]
        with patch.object(server, "execution_job") as execute:
            callback()
            execute.assert_called_once()
            workflow.git("-C", task["worktree"]["path"], "commit", "-qm", "outside work", "--allow-empty")
            with self.assertRaisesRegex(server.WorkflowError, "排队期间任务提交已变化"):
                callback()
            execute.assert_called_once()

    def test_recheck_can_only_reuse_finished_runs_bound_to_the_same_commit(self):
        import server
        import test_post_commit_acceptance
        evidence = test_post_commit_acceptance.PostCommitAcceptanceTests()
        evidence.setUp()
        self.addCleanup(evidence.doCleanups)
        task = evidence.seed_committed()
        with patch.object(server, "REPO_ROOT", evidence.repo), patch.object(server, "launch_job") as launch:
            task["deviceAcceptance"]["status"] = "waiting_implementation"
            evidence.add_run(task, "android")
            self.assertTrue(director_execution.delivery_hold(server, task, ""))
            evidence.add_run(task, "ios")
            self.assertFalse(director_execution.overlap_commit(task))
            self.assertIsNone(director_execution.delivery_hold(server, task, ""))
            evidence.git("commit", "-qm", "new work", "--allow-empty")
            self.assertTrue(director_execution.delivery_hold(server, task, ""))
            self.assertFalse(task["verification"]["approved"])
            launch.assert_not_called()

    def test_dependency_and_overlap_hold_without_a_started_checkout(self):
        f = self.f
        f.store.select("one", "2.0", f.second, True)
        c = self.controller()
        no_dispatch = Mock(side_effect=AssertionError("unexpected dispatch"))
        for relation in ({"findings":[{"kind":"code_overlap","certainty":"confirmed","requirementIds":[f.first,f.second]}]},
                         {"dependencies":[{"prerequisiteId":f.first,"dependentId":f.second,
                                            "strength":"hard","certainty":"confirmed"}]}):
            with patch.object(director_scheduler, "_planning", return_value=(relation, "", "")):
                director_scheduler.dispatch_version(c, f.store, f.manager, "one", "2.0", Mock(), no_dispatch)
            row = f.store.state("one","2.0")["items"][1]
            self.assertFalse(row["started"])
            self.assertIn("核对", row["reason"])

    def test_only_a_bound_current_predecessor_can_explain_a_fresh_checkout(self):
        f = self.f
        f.store.select("one", "2.0", f.second, True)
        before = f.task["worktree"]["base"]
        first = f.store.claim("one", "2.0", f.first)
        f.store.finish("one", "2.0", f.first, first["token"], "waiting", "等待出包", task_id=f.key)
        f.task.update(stage="verify", directorRequirementId=f.first, git={"committed": True, "commitId": f.head},
                      deviceAcceptance={"status": "waiting_build", "runs": []})
        f.task["execution"]["status"] = "complete"
        f.write_task()
        second = f.store.claim("one", "2.0", f.second)
        key = second["taskId"]
        f.store.finish("one", "2.0", f.second, second["token"], "waiting", "等待工作树", task_id=key,
                       prerequisites=[{"taskId": f.key, "commitId": before}])
        path = f.path.parents[1] / key / "task.json"
        path.parent.mkdir()
        checkout = f.base / "checkout"
        f.git("worktree", "add", "-q", "-b", "work/next", str(checkout), f.head)
        task = {"id": key, "stage": "execute", "directorRequirementId": f.second, "execution": {"status": "idle"},
                "worktree": {"status": "ready", "branch": "work/next", "path": str(checkout), "base": before,
                             "preparedCommit": before, "dispatchCommit": before}}
        path.write_text(json.dumps(task))

        def current():
            return [next(t for t in data if t.get("taskId", t.get("id")) == key)["deliveryStatus"]["action"]
                    for data in (self.get("tasks?project=one")["tasks"],
                                 self.get("director?projectId=one&version=2.0")["items"],
                                 delivery_console.inbox(f.base, [f.profile])["groups"],
                                 delivery_console.board(f.base, "one", f.repo, "2.0")["tasks"])]

        self.assertEqual(current(), ["upstream"] * 4)
        self.assertEqual(manager_delivery.upstream(f.base, "one", key, "1.0"), [])
        f.git("branch", "-f", "work/small", before)
        self.assertEqual(current(), ["reconcile"] * 4)
        f.git("branch", "-f", "work/small", f.head)
        with patch.dict(task["execution"], automaticRecovery={"status": "paused", "enabled": False}):
            path.write_text(json.dumps(task))
            self.assertEqual(current(), ["reconcile"] * 4)
        path.write_text(json.dumps(task))
        (checkout / "feature").write_text("unregistered changes")
        f.git("-C", str(checkout), "commit", "-qam", "additional work")
        self.assertEqual(current(), ["reconcile"] * 4)
        f.store.configure("one", "2.0", enabled=False)
        self.assertEqual(manager_delivery.upstream(f.base, "one", key, "2.0"), [])

    def test_manual_note_and_old_queue_do_not_replace_the_current_action(self):
        subprocess.run(["node","-e", """
const assert = require("node:assert/strict"), m = require("./task-manager.js");
const r={id:"r",version:"1",binding:{projectId:"p",taskId:"t"},title:"one",
    progress:{status:"completed",note:"<旧说明>",updatedAt:"2026-01-01T00:00:00Z"}};
const model={projectId:"p",selectedVersion:"1",state:{requirements:[r],revision:3}};
const handoff={action:"reconcile",progress:"已有代码，需核对",category:"mine",hold:true,
    next:"核对现有提交",owner:"开发",risks:["待核对范围"],preflight:{ready:false,blockers:["补审<检查>"]}};
const queue={snapshot:{enabled:true}, drafts:new Map(), items:new Map([["r",
    {selected:true,taskId:"t",reason:"等待旧条件",status:"waiting"}]])};
const task={id:"t",stage:"execute",deliveryStatus:handoff, verification:{approved:false}, acceptanceMode:"device_after_commit"};
const entries=new Map([["t",{task}]]);
m.attachDelivery(model,"p","1",{revision:3,requirements:[r],tasks:[task]});
const current=m.requirementStatus(r,entries,"p");
assert.equal(current.progress,"已有代码，需核对");
assert.equal(current.attention,true);
assert.equal(current.accepted,false);
assert.equal(current.next,"核对现有提交");
const row=m.renderRows([{requirement:r,status:current}],"","p",false,queue);
assert.ok(row.indexOf("核对现有提交") < row.indexOf("等待旧条件"));
for(const part of ["我能处理","开发","补审&lt;检查&gt;","手填快照 · 已完成","&lt;旧说明&gt;"])assert.ok(row.includes(part),part);
const detail=m.renderDetail(r,current,entries.get("t"),"p",{},false);
for(const part of ["真机验收","待核对范围","核对现有提交","&lt;旧说明&gt;"])assert.ok(detail.includes(part));
assert.ok(!detail.includes("<检查>"));
const wait={...task,stage:"verify",deliveryStatus:{category:"external",progress:"已提交 · 待出包",next:"等待候选包"}};
m.attachDelivery(model,"p","1",{revision:3,requirements:[r],tasks:[wait]});
const waiting=m.requirementStatus(r,new Map([["t",{task:wait}]]),"p");
assert.equal(waiting.progress,"已提交 · 待出包");
assert.equal(waiting.stale,false);
assert.equal(waiting.attention,false);
assert.equal(waiting.blocked,false);
assert.equal(waiting.accepted,false);
const failed=m.requirementStatus(r,new Map([["t",{task:{...wait,deliveryStatus:{...handoff,category:"exception"}}}]]),"p");
assert.equal(failed.blocked,true);
assert.equal(failed.attention,true);
model.entries=new Map([["t",{task:{...wait,deliveryStatus:{...wait.deliveryStatus,taskHead:"new"}}}]]);
m.attachDelivery(model,"p","1",{revision:3,requirements:[r],tasks:[wait]});
assert.equal(r.delivery,null);
assert.ok(r.deliveryError);
m.attachDelivery(model,"p","1",{revision:2,requirements:[r],tasks:[task]});
assert.equal(r.delivery,null);
assert.ok(r.deliveryError);
const broken=m.requirementStatus(r,new Map([["t",{error:"断开",task:{...task,verification:{approved:true}}}]]),"p");
assert.equal(broken.accepted,false);
assert.equal(broken.next,"刷新任务状态");
assert.equal(broken.stale,true);
"""],check=True)
